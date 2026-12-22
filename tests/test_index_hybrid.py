"""Index sidecar parity, invalidation, fallback and hybrid recall."""

import json

from agent_memory import Memory
from agent_memory import index as index_mod
from agent_memory import search as search_mod


def _records():
    return [
        {
            "id": "a",
            "text": "deploying the staging gate",
            "tags": ["ops"],
            "timestamp": "2026-12-20T00:00:00+00:00",
        },
        {
            "id": "b",
            "text": "login logout logs",
            "tags": [],
            "timestamp": "2026-12-20T00:00:00+00:00",
        },
        {
            "id": "c",
            "text": "deployment checklist for production",
            "tags": ["ops"],
            "timestamp": "2026-12-20T00:00:00+00:00",
        },
    ]


def _store(tmp_path, records):
    store = tmp_path / "memory.jsonl"
    store.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return store


def test_index_scores_match_full_scan(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    index = index_mod.load_or_build(store, records)
    assert index is not None
    for query in (["deploy"], ["log"], ["staging", "gate"], ["missing"]):
        assert index_mod.bm25_scores(index, len(records), query) == search_mod.bm25_scores(
            records, query
        )
        assert index_mod.tfidf_scores(index, len(records), query) == search_mod.tfidf_scores(
            records, query
        )


def test_index_sidecar_reused_and_invalidated(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    search_mod.recall(records, "deploy", store_path=store)
    sidecar = index_mod.index_path(store)
    assert sidecar.exists()
    first = sidecar.read_bytes()
    search_mod.recall(records, "login", store_path=store)
    assert sidecar.read_bytes() == first
    records.append(
        {"id": "d", "text": "deploy again", "tags": [], "timestamp": "2026-12-21T00:00:00+00:00"}
    )
    _store(tmp_path, records)
    hits = search_mod.recall(records, "deploy", store_path=store)
    assert "d" in [r["id"] for r in hits]
    assert sidecar.read_bytes() != first


def test_corrupt_index_falls_back(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    index_mod.index_path(store).write_bytes(b"not a binary index")
    hits = search_mod.recall(records, "staging", store_path=store)
    assert [r["id"] for r in hits] == ["a"]


def test_hybrid_finds_keyword_and_stemmed(tmp_path):
    memory = Memory(tmp_path / "memory.jsonl")
    memory.remember("deploying the staging gate")
    memory.remember("deployment checklist")
    memory.remember("unrelated cooking notes")
    hits = memory.recall("deploy", hybrid=True)
    texts = [r["text"] for r in hits]
    assert "deploying the staging gate" in texts
    assert "deployment checklist" in texts
    assert "unrelated cooking notes" not in texts


def test_api_cache_invalidates_on_remember(tmp_path):
    memory = Memory(tmp_path / "memory.jsonl")
    memory.remember("first note about apples")
    assert memory.recall("apples")
    memory.remember("second note about bananas")
    assert memory.recall("bananas")
    assert memory.count() == 2
