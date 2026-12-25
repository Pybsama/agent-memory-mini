"""Persistent inverted index sidecar for fast BM25 and TF-IDF recall.

The JSONL store stays the source of truth. Next to it, recall keeps a
compact binary ``<store>.index.bin`` sidecar with token postings,
stemmed postings, document lengths and TF-IDF document norms, so a
query only scores candidate notes instead of retokenising every note
and a cold CLI start parses arrays instead of a multi-megabyte JSON
document. The older ``<store>.index.json`` sidecar is still read
once and migrated. The sidecar is keyed by the store file size and
modification time plus the record count; any mismatch, corruption or
write failure silently falls back to the plain full scan in
``search``. Encrypted stores never get an index: callers only pass a
store path for plain stores.
"""

from __future__ import annotations

import bisect
import json
import math
import os
import struct
import sys
from array import array
from pathlib import Path

from . import search as search_mod
from . import store as store_mod

_VERSION = 2
_MAGIC = b"AMMI"
# magic, version, store size, store mtime_ns, record count, avg doc len
_HEADER = struct.Struct("<4sBQqId")
_cache: dict = {}


def index_path(store_path) -> Path:
    path = Path(store_path)
    return path.with_name(path.name + ".index.bin")


def legacy_index_path(store_path) -> Path:
    path = Path(store_path)
    return path.with_name(path.name + ".index.json")


def _fingerprint(store_path, records: list) -> dict | None:
    path = Path(store_path)
    if store_mod.is_sqlite(path):
        # A committed edit can change tokens without changing the row count
        # or the main database file. Scan the loaded records until SQLite
        # checkpoints the WAL and the main file is usable as a cache key.
        try:
            if path.with_name(path.name + "-wal").stat().st_size:
                return None
        except FileNotFoundError:
            pass
        except OSError:
            return None
    try:
        stat = path.stat()
    except OSError:
        return None
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "count": len(records)}


def _build(records: list, fingerprint: dict) -> dict:
    postings: dict = {}
    stem_postings: dict = {}
    doc_lens = array("i")
    stem_docs = []
    for pos, record in enumerate(records):
        doc = search_mod._record_tokens(record)
        doc_lens.append(len(doc))
        counts: dict = {}
        for token in doc:
            counts[token] = counts.get(token, 0) + 1
        for token, tf in counts.items():
            postings.setdefault(token, array("i")).extend((pos, tf))
        stem_counts: dict = {}
        for token in doc:
            stem = search_mod._stem(token)
            stem_counts[stem] = stem_counts.get(stem, 0) + 1
        stem_docs.append(stem_counts)
        for stem, tf in stem_counts.items():
            stem_postings.setdefault(stem, array("i")).extend((pos, tf))
    total = len(records)
    doc_norms = array("d")
    for stem_counts in stem_docs:
        norm_sq = 0.0
        for stem, tf in stem_counts.items():
            df = len(stem_postings[stem]) // 2
            weight = (1 + math.log(tf)) * math.log(1 + total / df)
            norm_sq += weight * weight
        doc_norms.append(math.sqrt(norm_sq))
    return {
        "version": _VERSION,
        "fingerprint": fingerprint,
        "postings": postings,
        "stem_postings": stem_postings,
        "vocab": sorted(postings),
        "doc_lens": doc_lens,
        "doc_norms": doc_norms,
        "avg_len": sum(doc_lens) / len(doc_lens) if doc_lens else 0.0,
        "migrate": False,
    }


def _section_bytes(postings: dict) -> bytes:
    parts = [struct.pack("<I", len(postings))]
    for term in sorted(postings):
        encoded = term.encode("utf-8")
        pairs = postings[term]
        if sys.byteorder == "big":
            pairs = array("i", pairs)
            pairs.byteswap()
        parts.append(struct.pack("<HI", len(encoded), len(pairs) // 2))
        parts.append(encoded)
        parts.append(pairs.tobytes())
    return b"".join(parts)


def _serialise(index: dict) -> bytes:
    fingerprint = index["fingerprint"]
    doc_lens = index["doc_lens"]
    doc_norms = index["doc_norms"]
    if sys.byteorder == "big":
        doc_lens = array("i", doc_lens)
        doc_lens.byteswap()
        doc_norms = array("d", doc_norms)
        doc_norms.byteswap()
    return b"".join(
        [
            _HEADER.pack(
                _MAGIC,
                _VERSION,
                fingerprint["size"],
                fingerprint["mtime_ns"],
                fingerprint["count"],
                index["avg_len"],
            ),
            doc_lens.tobytes(),
            doc_norms.tobytes(),
            _section_bytes(index["postings"]),
            _section_bytes(index["stem_postings"]),
        ]
    )


def _parse_section(raw: bytes, offset: int) -> tuple:
    (term_count,) = struct.unpack_from("<I", raw, offset)
    offset += 4
    postings = {}
    vocab = []
    for _ in range(term_count):
        term_len, pair_count = struct.unpack_from("<HI", raw, offset)
        offset += 6
        term = raw[offset : offset + term_len].decode("utf-8")
        offset += term_len
        pairs = array("i")
        pairs.frombytes(raw[offset : offset + pair_count * 8])
        if len(pairs) != pair_count * 2:
            raise ValueError("truncated postings")
        if sys.byteorder == "big":
            pairs.byteswap()
        offset += pair_count * 8
        postings[term] = pairs
        vocab.append(term)
    return postings, vocab, offset


def _parse_binary(raw: bytes, fingerprint: dict) -> dict | None:
    try:
        magic, version, size, mtime_ns, count, avg_len = _HEADER.unpack_from(raw)
        if magic != _MAGIC or version != _VERSION:
            return None
        if (size, mtime_ns, count) != (
            fingerprint["size"],
            fingerprint["mtime_ns"],
            fingerprint["count"],
        ):
            return None
        offset = _HEADER.size
        doc_lens = array("i")
        doc_lens.frombytes(raw[offset : offset + count * 4])
        offset += count * 4
        doc_norms = array("d")
        doc_norms.frombytes(raw[offset : offset + count * 8])
        offset += count * 8
        if len(doc_lens) != count or len(doc_norms) != count:
            return None
        if sys.byteorder == "big":
            doc_lens.byteswap()
            doc_norms.byteswap()
        postings, vocab, offset = _parse_section(raw, offset)
        stem_postings, _stem_vocab, offset = _parse_section(raw, offset)
        return {
            "version": _VERSION,
            "fingerprint": fingerprint,
            "postings": postings,
            "stem_postings": stem_postings,
            "vocab": vocab,
            "doc_lens": doc_lens,
            "doc_norms": doc_norms,
            "avg_len": avg_len,
            "migrate": False,
        }
    except (struct.error, UnicodeDecodeError, ValueError):
        return None


def _parse_legacy(raw: bytes, fingerprint: dict, total: int) -> dict | None:
    try:
        loaded = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(loaded, dict) or loaded.get("version") != 1:
        return None
    if loaded.get("fingerprint") != fingerprint:
        return None
    if len(loaded.get("doc_lens", [])) != total:
        return None
    try:
        postings = {
            term: array("i", [value for pair in pairs for value in pair])
            for term, pairs in loaded["postings"].items()
        }
        stem_postings = {
            term: array("i", [value for pair in pairs for value in pair])
            for term, pairs in loaded["stem_postings"].items()
        }
        doc_lens = array("i", loaded["doc_lens"])
        doc_norms = array("d", loaded["doc_norms"])
    except (KeyError, TypeError, ValueError):
        return None
    return {
        "version": _VERSION,
        "fingerprint": fingerprint,
        "postings": postings,
        "stem_postings": stem_postings,
        "vocab": sorted(postings),
        "doc_lens": doc_lens,
        "doc_norms": doc_norms,
        "avg_len": sum(doc_lens) / len(doc_lens) if doc_lens else 0.0,
        "migrate": True,
    }


def _save(store_path, index: dict) -> None:
    path = index_path(store_path)
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(_serialise(index))
        os.replace(tmp, path)
        legacy_index_path(store_path).unlink(missing_ok=True)
    except OSError:
        pass


def load_or_build(store_path, records: list) -> dict | None:
    """Return the index for `records`, or None to fall back to full scan."""
    fingerprint = _fingerprint(store_path, records)
    if fingerprint is None or not records:
        return None
    key = (
        str(Path(store_path).resolve()),
        fingerprint["size"],
        fingerprint["mtime_ns"],
        fingerprint["count"],
    )
    cached = _cache.get(key)
    if cached is not None:
        return cached
    data = None
    for path, parser in (
        (index_path(store_path), lambda raw: _parse_binary(raw, fingerprint)),
        (legacy_index_path(store_path), lambda raw: _parse_legacy(raw, fingerprint, len(records))),
    ):
        try:
            data = parser(path.read_bytes())
        except OSError:
            data = None
        if data is not None:
            break
    if data is None:
        data = _build(records, fingerprint)
        _save(store_path, data)
    elif data["migrate"]:
        data["migrate"] = False
        _save(store_path, data)
    _cache.clear()
    _cache[key] = data
    return data


def exact_counts(index: dict, total: int, query_tokens: list) -> list:
    """Exact-token match counts from postings, for ranking tie-breaks."""
    counts = [0] * total
    postings = index["postings"]
    for term in dict.fromkeys(query_tokens):
        pairs = postings.get(term)
        if pairs:
            for j in range(0, len(pairs), 2):
                counts[pairs[j]] += 1
    return counts


def bm25_scores(index: dict, total: int, query_tokens: list) -> list:
    """BM25 scores from postings, identical maths to search.bm25_scores."""
    scores = [0.0] * total
    terms = list(dict.fromkeys(query_tokens))
    doc_lens = index["doc_lens"]
    if not total or not terms or not doc_lens:
        return scores
    avg_len = index["avg_len"]
    if avg_len == 0:
        return scores
    postings = index["postings"]
    vocab = index["vocab"]
    for term in terms:
        frequencies: dict = {}
        if len(term) < 3:
            pairs = postings.get(term)
            if pairs:
                for j in range(0, len(pairs), 2):
                    frequencies[pairs[j]] = pairs[j + 1]
        else:
            start = bisect.bisect_left(vocab, term)
            for token in vocab[start:]:
                if not token.startswith(term):
                    break
                pairs = postings[token]
                for j in range(0, len(pairs), 2):
                    pos = pairs[j]
                    frequencies[pos] = frequencies.get(pos, 0) + pairs[j + 1]
        if not frequencies:
            continue
        df = len(frequencies)
        idf = math.log(1 + (total - df + 0.5) / (df + 0.5))
        for pos, tf in frequencies.items():
            length_norm = 1 - search_mod.BM25_B + search_mod.BM25_B * doc_lens[pos] / avg_len
            scores[pos] += (
                idf * tf * (search_mod.BM25_K1 + 1) / (tf + search_mod.BM25_K1 * length_norm)
            )
    return scores


def tfidf_scores(index: dict, total: int, query_tokens: list) -> list:
    """TF-IDF cosine scores from postings, identical to search.tfidf_scores."""
    scores = [0.0] * total
    if not total or not query_tokens:
        return scores
    stem_postings = index["stem_postings"]
    query_counts: dict = {}
    for token in query_tokens:
        stem = search_mod._stem(token)
        query_counts[stem] = query_counts.get(stem, 0) + 1

    def idf(stem: str) -> float:
        pairs = stem_postings.get(stem)
        df = len(pairs) // 2 if pairs else total
        return math.log(1 + total / df)

    query_vec = {stem: (1 + math.log(count)) * idf(stem) for stem, count in query_counts.items()}
    query_norm = math.sqrt(sum(w * w for w in query_vec.values()))
    if query_norm == 0:
        return scores
    dots: dict = {}
    for stem, q_weight in query_vec.items():
        stem_idf = idf(stem)
        pairs = stem_postings.get(stem)
        if not pairs:
            continue
        for j in range(0, len(pairs), 2):
            pos = pairs[j]
            dots[pos] = dots.get(pos, 0.0) + q_weight * (1 + math.log(pairs[j + 1])) * stem_idf
    doc_norms = index["doc_norms"]
    for pos, dot in dots.items():
        if doc_norms[pos]:
            scores[pos] = dot / (query_norm * doc_norms[pos])
    return scores
