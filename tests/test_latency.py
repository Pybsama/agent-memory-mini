"""Latency work: binary sidecars, legacy migration, tie-break parity."""

import hashlib
import json

from agent_memory import embeddings as embeddings_mod
from agent_memory import index as index_mod
from agent_memory import search as search_mod
from tests.test_embeddings import FakeEmbedder, _records, _store


def test_binary_embedding_cache_is_compact_and_reused(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    embedder = FakeEmbedder()
    search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    sidecar = embeddings_mod.cache_path(store)
    assert sidecar.suffix == ".bin"
    assert sidecar.read_bytes()[:4] == b"AMME"
    # A fresh process view: clear the in-process cache, vectors still
    # come from the binary sidecar without re-embedding the notes.
    embeddings_mod._cache.clear()
    embedder.calls.clear()
    hits = search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    assert hits[0]["id"] == "a"
    assert embedder.calls == [["car"]]


def test_legacy_json_embedding_cache_migrates(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    embedder = FakeEmbedder()
    vectors = {}
    for record, vector in zip(records, embedder([r["text"] for r in records])):
        text = " ".join([record["text"], " ".join(record["tags"])]).strip()
        vectors[record["id"]] = {
            "hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "vector": vector,
        }
    legacy = embeddings_mod.legacy_cache_path(store)
    legacy.write_text(
        json.dumps({"version": 1, "model": "fake-test-model", "vectors": vectors}),
        encoding="utf-8",
    )
    embeddings_mod._cache.clear()
    embedder.calls.clear()
    hits = search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    assert hits[0]["id"] == "a"
    assert embedder.calls == [["car"]]
    # Migrated to binary, legacy file removed, still reusable after.
    assert embeddings_mod.cache_path(store).exists()
    assert not legacy.exists()
    embeddings_mod._cache.clear()
    embedder.calls.clear()
    search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    assert embedder.calls == [["car"]]


def test_edited_note_reuses_cache_row(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    embedder = FakeEmbedder()
    search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    size_before = embeddings_mod.cache_path(store).stat().st_size
    records[0] = dict(records[0], text="the automobile needs new tyres")
    _store(tmp_path, records)
    embeddings_mod._cache.clear()
    hits = search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    assert hits[0]["id"] == "a"
    # Same entry count and dimension, so the sidecar does not grow.
    assert embeddings_mod.cache_path(store).stat().st_size == size_before
    embeddings_mod._cache.clear()
    embedder.calls.clear()
    search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    assert embedder.calls == [["car"]]


def test_binary_index_cache_and_legacy_migration(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    search_mod.recall(records, "deploy", store_path=store)
    sidecar = index_mod.index_path(store)
    assert sidecar.suffix == ".bin"
    assert sidecar.read_bytes()[:4] == b"AMMI"
    # Cold in-process cache still scores identically to the full scan.
    index_mod._cache.clear()
    index = index_mod.load_or_build(store, records)
    assert index_mod.bm25_scores(index, len(records), ["deploy"]) == search_mod.bm25_scores(
        records, ["deploy"]
    )
    assert index_mod.exact_counts(index, len(records), ["vehicle", "deploy"]) == [1, 0, 0]


def test_exact_tie_break_still_ranks_exact_above_prefix():
    stamp = "2026-12-20T00:00:00+00:00"
    records = [
        {"id": "prefix", "text": "login page", "tags": [], "timestamp": stamp},
        {"id": "exact", "text": "log page", "tags": [], "timestamp": stamp},
    ]
    # Equal BM25 and recency; the exact token match must win even
    # though it was stored first (newest-first would pick "exact"
    # anyway, so also check the reversed store order).
    assert search_mod.recall(records, "log")[0]["id"] == "exact"
    assert search_mod.recall(list(reversed(records)), "log")[0]["id"] == "exact"


def test_legacy_json_index_migrates(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    index = index_mod.load_or_build(store, records)

    def pairs(postings):
        return {
            term: [[flat[j], flat[j + 1]] for j in range(0, len(flat), 2)]
            for term, flat in postings.items()
        }

    legacy = index_mod.legacy_index_path(store)
    legacy.write_text(
        json.dumps(
            {
                "version": 1,
                "fingerprint": index["fingerprint"],
                "postings": pairs(index["postings"]),
                "stem_postings": pairs(index["stem_postings"]),
                "doc_lens": list(index["doc_lens"]),
                "doc_norms": list(index["doc_norms"]),
            }
        ),
        encoding="utf-8",
    )
    index_mod.index_path(store).unlink()
    index_mod._cache.clear()
    migrated = index_mod.load_or_build(store, records)
    assert index_mod.bm25_scores(migrated, len(records), ["deploy"]) == search_mod.bm25_scores(
        records, ["deploy"]
    )
    assert index_mod.index_path(store).exists()
    assert not legacy.exists()


def test_corrupt_binary_sidecars_rebuild(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    index_mod.index_path(store).write_bytes(b"AMMI truncated")
    embeddings_mod.cache_path(store).write_bytes(b"AMME truncated")
    index_mod._cache.clear()
    embeddings_mod._cache.clear()
    hits = search_mod.recall(records, "car", embed=True, embedder=FakeEmbedder(), store_path=store)
    assert hits[0]["id"] == "a"
    assert search_mod.recall(records, "deploy", store_path=store)


def test_embedding_cache_dimension_mismatch_reembeds(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    search_mod.recall(records, "car", embed=True, embedder=FakeEmbedder(), store_path=store)

    class SmallerEmbedder:
        model_name = "fake-test-model"

        def __call__(self, texts):
            return [[1.0, 0.0] for _ in texts]

    embeddings_mod._cache.clear()
    scores = embeddings_mod.embedding_scores(
        records, "car", embedder=SmallerEmbedder(), store_path=store
    )
    assert scores == [1.0, 1.0, 1.0]
