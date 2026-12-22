"""Optional local embeddings for meaning-based recall (`recall --embed`).

The core stays dependency-free. Installing the optional extra

    pip install "agent-memory-mini[embeddings]"

adds fastembed (ONNX runtime, no torch, no API key), which runs a
small local model - ``BAAI/bge-small-en-v1.5`` by default, override
with ``AGENT_MEMORY_EMBED_MODEL``. The model downloads once on first
use and then works offline. Without the extra, ``--embed`` fails with
a clear install hint and every other recall mode is unchanged;
``--hybrid`` simply includes the embedding ranking when the extra is
installed and skips it when it is not.

Note vectors are cached in a compact binary ``<store>.embed.bin``
sidecar next to a plain store, keyed by note id plus a hash of the
embedded text, so only new or edited notes are embedded again.
Vectors are stored unit-normalised as float32 in one contiguous
block, so a query scores every note with a dot product - through
numpy when it is already imported (fastembed brings it in), never
importing it just for this. The older ``<store>.embed.json`` sidecar
is still read once and migrated to the binary form. The sidecar is
a cache, never the source of truth: any mismatch or corruption
silently re-embeds. Encrypted and filtered recall never write it
(callers only pass a store path for plain unfiltered stores, exactly
like the inverted index), so no plaintext-derived vectors sit next
to an encrypted store.

Tests and embedders in other tools can inject any callable taking a
list of texts and returning one vector per text; no model is loaded
then. Give such a callable a ``model_name`` attribute to keep its
cache separate from other embedders.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import struct
import sys
from array import array
from operator import mul
from pathlib import Path

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
MODEL_ENV = "AGENT_MEMORY_EMBED_MODEL"
INSTALL_HINT = (
    "embeddings need the optional extra: "
    'pip install "agent-memory-mini[embeddings]" '
    "(local model, no API key), or use --semantic / --hybrid instead"
)

_VERSION = 2
_MAGIC = b"AMME"
# magic, version, model length, dimension, entry count, then the
# store fingerprint (size, mtime_ns, record count) the cache was
# built against; a matching fingerprint lets recall trust the cached
# rows without re-hashing every note text on every query.
_HEADER = struct.Struct("<4sBHIIQqI")
_model_cache: dict = {}
_cache: dict = {}


class EmbeddingsUnavailable(RuntimeError):
    """Raised when embedding recall is asked for but cannot run."""


def model_name() -> str:
    return os.environ.get(MODEL_ENV, "").strip() or DEFAULT_MODEL


def available() -> bool:
    """True when the optional fastembed dependency is installed."""
    return importlib.util.find_spec("fastembed") is not None


def _default_embedder():
    """Load (once) the fastembed model and return a texts-to-vectors callable."""
    name = model_name()
    if name not in _model_cache:
        try:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]
        except ImportError as exc:
            raise EmbeddingsUnavailable(INSTALL_HINT) from exc
        try:
            _model_cache[name] = TextEmbedding(model_name=name)
        except Exception as exc:  # model download or load failure
            raise EmbeddingsUnavailable(f"could not load embedding model {name!r}: {exc}") from exc
    model = _model_cache[name]

    def embed(texts: list) -> list:
        # Keep the model's own float32 rows; converting every value to
        # a Python float here was pure overhead on the query path.
        return [array("f", vector) for vector in model.embed(texts)]

    embed.model_name = name  # type: ignore[attr-defined]
    return embed


def _resolve(embedder):
    if embedder is not None:
        return embedder
    if not available():
        raise EmbeddingsUnavailable(INSTALL_HINT)
    return _default_embedder()


def _record_text(record: dict) -> str:
    return " ".join([record.get("text") or "", " ".join(record.get("tags") or [])]).strip()


def _text_hash(text: str) -> bytes:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).digest()


def _legacy_text_hash(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8")).digest()


def cache_path(store_path) -> Path:
    path = Path(store_path)
    return path.with_name(path.name + ".embed.bin")


def legacy_cache_path(store_path) -> Path:
    path = Path(store_path)
    return path.with_name(path.name + ".embed.json")


def _normalised(vector, dim: int | None = None) -> array:
    values = array("f", vector)
    if dim is not None and len(values) != dim:
        values = values[:dim]
        if len(values) < dim:
            values.extend([0.0] * (dim - len(values)))
    norm = math.sqrt(sum(map(mul, values, values)))
    if norm:
        values = array("f", [value / norm for value in values])
    return values


def _empty_cache(name: str) -> dict:
    return {
        "model": name,
        "dim": 0,
        "entries": {},
        "vectors": array("f"),
        "migrate": False,
        "fingerprint": None,
    }


def _store_fingerprint(store_path, count: int) -> tuple | None:
    try:
        stat = Path(store_path).stat()
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns, count)


def _parse_binary(raw: bytes, name: str) -> dict | None:
    try:
        magic, version, model_len, dim, count, size, mtime_ns, store_count = _HEADER.unpack_from(
            raw
        )
        if magic != _MAGIC or version != _VERSION or dim == 0:
            return None
        offset = _HEADER.size
        model = raw[offset : offset + model_len].decode("utf-8")
        if model != name:
            return None
        offset += model_len
        entries: dict = {}
        for row in range(count):
            (id_len,) = struct.unpack_from("<H", raw, offset)
            offset += 2
            note_id = raw[offset : offset + id_len].decode("utf-8")
            offset += id_len
            digest_len = raw[offset]
            offset += 1
            digest = raw[offset : offset + digest_len]
            if digest_len not in (16, 32) or len(digest) != digest_len:
                return None
            offset += digest_len
            entries[note_id] = (digest, row)
        vectors = array("f")
        vectors.frombytes(raw[offset : offset + count * dim * 4])
        if len(vectors) != count * dim:
            return None
        if sys.byteorder == "big":
            vectors.byteswap()
        return {
            "model": name,
            "dim": dim,
            "entries": entries,
            "vectors": vectors,
            "migrate": False,
            "fingerprint": (size, mtime_ns, store_count),
        }
    except (struct.error, UnicodeDecodeError, ValueError):
        return None


def _parse_legacy(raw: bytes, name: str) -> dict | None:
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("version") != 1:
        return None
    if data.get("model") != name or not isinstance(data.get("vectors"), dict):
        return None
    entries: dict = {}
    vectors = array("f")
    dim = 0
    for note_id, entry in data["vectors"].items():
        if not isinstance(entry, dict) or not isinstance(entry.get("vector"), list):
            continue
        if not entry["vector"]:
            continue
        try:
            digest = bytes.fromhex(str(entry.get("hash") or ""))
        except ValueError:
            continue
        vector = _normalised(entry["vector"])
        if dim == 0:
            dim = len(vector)
        elif len(vector) != dim:
            continue
        entries[str(note_id)] = (digest, len(entries))
        vectors.extend(vector)
    if not entries:
        return None
    return {
        "model": name,
        "dim": dim,
        "entries": entries,
        "vectors": vectors,
        "migrate": True,
        "fingerprint": None,
    }


def _load_cache(store_path, name: str) -> dict:
    # In-process cache keyed by sidecar size and mtime, so repeated
    # recall in one process does not re-read the vector block.
    for path, parser in (
        (cache_path(store_path), _parse_binary),
        (legacy_cache_path(store_path), _parse_legacy),
    ):
        try:
            stat = path.stat()
        except OSError:
            continue
        key = (str(path), name, stat.st_size, stat.st_mtime_ns)
        if key in _cache:
            return _cache[key]
        try:
            parsed = parser(path.read_bytes(), name)
        except OSError:
            parsed = None
        if parsed is None:
            continue
        _cache.clear()
        _cache[key] = parsed
        return parsed
    return _empty_cache(name)


def _save_cache(store_path, cache: dict) -> None:
    model = cache["model"].encode("utf-8")
    entries = cache["entries"]
    fingerprint = cache.get("fingerprint") or (0, 0, 0)
    parts = [
        _HEADER.pack(_MAGIC, _VERSION, len(model), cache["dim"], len(entries), *fingerprint),
        model,
    ]
    for note_id, (digest, _row) in entries.items():
        encoded = note_id.encode("utf-8")
        parts.append(struct.pack("<H", len(encoded)))
        parts.append(encoded)
        parts.append(bytes([len(digest)]))
        parts.append(digest)
    vectors = cache["vectors"]
    if sys.byteorder == "big":
        vectors = array("f", vectors)
        vectors.byteswap()
    parts.append(vectors.tobytes())
    try:
        target = cache_path(store_path)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(b"".join(parts))
        os.replace(tmp, target)
    except OSError:
        return  # the cache is an optimisation; recall must not fail on it
    # Keep the parsed cache hot instead of re-reading what we just
    # wrote, and drop the legacy JSON sidecar it replaces.
    try:
        stat = target.stat()
        _cache.clear()
        _cache[(str(target), cache["model"], stat.st_size, stat.st_mtime_ns)] = cache
        legacy_cache_path(store_path).unlink(missing_ok=True)
    except OSError:
        _cache.clear()


def _scores_numpy(cache: dict, rows: list, query: array) -> list | None:
    """Matrix-vector scores when numpy is already imported, else None.

    fastembed imports numpy itself, so the real embedding path gets
    the fast path for free; importing numpy here would cost more
    than the pure-Python dot product saves on a cold CLI start.
    """
    numpy = sys.modules.get("numpy")
    if numpy is None or cache["dim"] == 0:
        return None
    try:
        matrix = numpy.frombuffer(cache["vectors"], dtype=numpy.float32).reshape(-1, cache["dim"])
        query_vec = numpy.frombuffer(query, dtype=numpy.float32)
        if rows == list(range(len(rows))) and len(rows) == matrix.shape[0]:
            scores = matrix @ query_vec
        else:
            scores = matrix[rows] @ query_vec
        return [max(0.0, float(score)) for score in scores.tolist()]
    except Exception:
        return None


def embedding_scores(records: list, query: str, embedder=None, store_path=None) -> list:
    """Cosine similarity of every record to the query, aligned with `records`.

    Scores are clipped at 0.0, so unrelated notes never match. With
    `store_path` (plain unfiltered stores only) note vectors come from
    the sidecar cache and only new or edited notes are embedded.
    Raises EmbeddingsUnavailable when no embedder is injected and the
    optional extra is not installed.
    """
    if not records or not (query or "").strip():
        return [0.0] * len(records)
    embed = _resolve(embedder)
    name = getattr(embed, "model_name", "custom")
    query_vector = _normalised(embed([query])[0])
    dim = len(query_vector)
    if dim == 0:
        return [0.0] * len(records)
    cache = _load_cache(store_path, name) if store_path is not None else _empty_cache(name)
    if cache["dim"] not in (0, dim):
        cache = _empty_cache(name)
    fingerprint = _store_fingerprint(store_path, len(records)) if store_path is not None else None
    trusted = fingerprint is not None and cache.get("fingerprint") == fingerprint
    texts: list = [None] * len(records)
    rows: list = [None] * len(records)
    missing = []
    for i, record in enumerate(records):
        entry = cache["entries"].get(str(record.get("id") or ""))
        if entry is not None:
            digest, row = entry
            if trusted:
                rows[i] = row
                continue
            texts[i] = _record_text(record)
            expected = _text_hash(texts[i]) if len(digest) == 16 else _legacy_text_hash(texts[i])
            if digest == expected:
                rows[i] = row
                continue
        missing.append(i)
    for i in missing:
        if texts[i] is None:
            texts[i] = _record_text(records[i])
    if missing:
        fresh = embed([texts[i] for i in missing])
        entries = dict(cache["entries"])
        vectors = array("f", cache["vectors"])
        for i, vector in zip(missing, fresh):
            normalised = _normalised(vector, dim)
            note_id = str(records[i].get("id") or "")
            if store_path is not None and note_id:
                if note_id in entries:
                    # Edited note: overwrite its row in place so the
                    # vector block stays aligned with the entry count.
                    row = entries[note_id][1]
                    vectors[row * dim : (row + 1) * dim] = normalised
                else:
                    row = len(entries)
                    vectors.extend(normalised)
                entries[note_id] = (_text_hash(texts[i]), row)
                rows[i] = row
            else:
                rows[i] = normalised
        cache = {
            "model": name,
            "dim": dim,
            "entries": entries,
            "vectors": vectors,
            "migrate": False,
            "fingerprint": fingerprint,
        }
        if store_path is not None:
            _save_cache(store_path, cache)
    elif cache["migrate"] and store_path is not None:
        # Rewrite the legacy JSON sidecar in binary form once.
        cache = dict(cache, migrate=False, fingerprint=fingerprint)
        _save_cache(store_path, cache)
    if all(isinstance(row, int) for row in rows):
        fast = _scores_numpy(cache, rows, query_vector)
        if fast is not None:
            return fast
    vectors = cache["vectors"]
    scores = []
    for row in rows:
        if isinstance(row, int):
            start = row * dim
            score = sum(map(mul, query_vector, vectors[start : start + dim]))
        else:
            score = sum(map(mul, query_vector, row))
        scores.append(max(0.0, score))
    return scores
