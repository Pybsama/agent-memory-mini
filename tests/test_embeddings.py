"""Optional embedding recall: mock embedder, cache sidecar, graceful errors.

No model is downloaded: a fake embedder maps synonym groups to the
same vector, so "car" matches a note about a "vehicle" with no shared
words, exactly what real embeddings add over keyword recall.
"""

import json

import pytest

from agent_memory import Memory
from agent_memory import embeddings as embeddings_mod
from agent_memory import search as search_mod
from agent_memory.__main__ import main

_GROUPS = [
    {"car", "vehicle", "automobile"},
    {"deploy", "deployment", "release"},
    {"login", "signin", "authentication"},
]


class FakeEmbedder:
    model_name = "fake-test-model"

    def __init__(self):
        self.calls = []

    def __call__(self, texts):
        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            words = set(search_mod.tokens(text))
            vectors.append([1.0 if words & group else 0.0 for group in _GROUPS])
        return vectors


def _records():
    return [
        {
            "id": "a",
            "text": "the vehicle needs new tyres before winter",
            "tags": [],
            "timestamp": "2026-12-20T00:00:00+00:00",
        },
        {
            "id": "b",
            "text": "deployment checklist for production",
            "tags": ["ops"],
            "timestamp": "2026-12-20T00:00:00+00:00",
        },
        {
            "id": "c",
            "text": "authentication tokens expire after a day",
            "tags": [],
            "timestamp": "2026-12-20T00:00:00+00:00",
        },
    ]


def _store(tmp_path, records):
    store = tmp_path / "memory.jsonl"
    store.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return store


def test_embed_recall_matches_synonyms_without_shared_words():
    hits = search_mod.recall(_records(), "car", embed=True, embedder=FakeEmbedder())
    assert [hit["id"] for hit in hits] == ["a"]
    # Keyword recall cannot make that match.
    assert search_mod.recall(_records(), "car") == []


def test_embed_scores_clip_unrelated_to_zero():
    scores = embeddings_mod.embedding_scores(_records(), "car", embedder=FakeEmbedder())
    assert scores == [1.0, 0.0, 0.0]
    assert embeddings_mod.embedding_scores([], "car", embedder=FakeEmbedder()) == []
    assert embeddings_mod.embedding_scores(_records(), "  ", embedder=FakeEmbedder()) == [0.0] * 3


def test_embed_unavailable_raises_install_hint(monkeypatch):
    monkeypatch.setattr(embeddings_mod, "available", lambda: False)
    with pytest.raises(embeddings_mod.EmbeddingsUnavailable, match=r"\[embeddings\]"):
        search_mod.recall(_records(), "car", embed=True)


def test_hybrid_includes_embeddings_when_embedder_injected():
    hits = search_mod.recall(_records(), "car tyres", hybrid=True, embedder=FakeEmbedder())
    assert hits[0]["id"] == "a"


def test_hybrid_without_extra_still_works(monkeypatch):
    monkeypatch.setattr(embeddings_mod, "available", lambda: False)
    hits = search_mod.recall(_records(), "deployment", hybrid=True)
    assert hits[0]["id"] == "b"


def test_hybrid_scores_fuse_three_rankings():
    fused = search_mod.hybrid_scores([1.0, 0.0], [0.0, 1.0], [1.0, 0.0])
    assert fused[0] > fused[1] > 0


def test_vector_cache_reuse_and_invalidation(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    embedder = FakeEmbedder()
    search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    sidecar = embeddings_mod.cache_path(store)
    assert sidecar.exists()
    first_calls = [call for call in embedder.calls if len(call) > 1]
    assert len(first_calls) == 1 and len(first_calls[0]) == 3

    embedder.calls.clear()
    search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    # Only the query is embedded again; note vectors come from the cache.
    assert embedder.calls == [["car"]]

    records[0] = dict(records[0], text="the automobile needs new tyres")
    _store(tmp_path, records)
    embedder.calls.clear()
    hits = search_mod.recall(records, "car", embed=True, embedder=embedder, store_path=store)
    assert hits[0]["id"] == "a"
    # The edited note is re-embedded, the others stay cached.
    assert ["the automobile needs new tyres"] in embedder.calls


def test_vector_cache_corruption_falls_back(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    embeddings_mod.cache_path(store).write_bytes(b"not a binary cache")
    hits = search_mod.recall(records, "car", embed=True, embedder=FakeEmbedder(), store_path=store)
    assert hits[0]["id"] == "a"


def test_api_embed_with_injected_embedder(tmp_path):
    store = _store(tmp_path, _records())
    memory = Memory(store, embedder=FakeEmbedder())
    assert [hit["id"] for hit in memory.recall("car", embed=True)] == ["a"]
    assert memory.recall("car", hybrid=True)[0]["id"] == "a"


def test_cli_embed_without_extra_is_graceful(tmp_path, monkeypatch, capsys):
    store = _store(tmp_path, _records())
    monkeypatch.setattr(embeddings_mod, "available", lambda: False)
    code = main(["--store", str(store), "recall", "--embed", "car"])
    assert code == 2
    assert "[embeddings]" in capsys.readouterr().err


def test_model_name_env_override(monkeypatch):
    monkeypatch.delenv(embeddings_mod.MODEL_ENV, raising=False)
    assert embeddings_mod.model_name() == embeddings_mod.DEFAULT_MODEL
    monkeypatch.setenv(embeddings_mod.MODEL_ENV, "custom/model")
    assert embeddings_mod.model_name() == "custom/model"


def test_default_embedder_loads_fastembed_lazily(monkeypatch):
    import sys
    import types

    class FakeTextEmbedding:
        def __init__(self, model_name):
            self.model_name = model_name

        def embed(self, texts):
            return FakeEmbedder()(texts)

    fake = types.ModuleType("fastembed")
    fake.TextEmbedding = FakeTextEmbedding
    monkeypatch.setitem(sys.modules, "fastembed", fake)
    monkeypatch.setattr(embeddings_mod, "available", lambda: True)
    embeddings_mod._model_cache.clear()
    try:
        scores = embeddings_mod.embedding_scores(_records(), "car")
        assert scores == [1.0, 0.0, 0.0]
        # Second call reuses the cached model instance.
        assert embeddings_mod.embedding_scores(_records(), "car") == scores
    finally:
        embeddings_mod._model_cache.clear()


def test_default_embedder_load_failure_is_graceful(monkeypatch):
    import sys
    import types

    class BrokenTextEmbedding:
        def __init__(self, model_name):
            raise OSError("download failed")

    fake = types.ModuleType("fastembed")
    fake.TextEmbedding = BrokenTextEmbedding
    monkeypatch.setitem(sys.modules, "fastembed", fake)
    monkeypatch.setattr(embeddings_mod, "available", lambda: True)
    embeddings_mod._model_cache.clear()
    with pytest.raises(embeddings_mod.EmbeddingsUnavailable, match="could not load"):
        embeddings_mod.embedding_scores(_records(), "car")


def test_cache_model_mismatch_and_unwritable_sidecar(tmp_path):
    records = _records()
    store = _store(tmp_path, records)
    embeddings_mod.legacy_cache_path(store).write_text(
        json.dumps({"version": 1, "model": "other", "vectors": {}}), encoding="utf-8"
    )
    hits = search_mod.recall(records, "car", embed=True, embedder=FakeEmbedder(), store_path=store)
    assert hits[0]["id"] == "a"
    # A sidecar that cannot be written never fails recall.
    missing_dir_store = tmp_path / "nope" / "memory.jsonl"
    scores = embeddings_mod.embedding_scores(
        records, "car", embedder=FakeEmbedder(), store_path=missing_dir_store
    )
    assert scores == [1.0, 0.0, 0.0]
    # Records without ids are embedded but not cached.
    no_id = [dict(record, id="") for record in records]
    assert embeddings_mod.embedding_scores(
        no_id, "car", embedder=FakeEmbedder(), store_path=store
    ) == [1.0, 0.0, 0.0]
