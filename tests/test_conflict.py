"""Tests for conflict/update handling (superseded notes)."""

import json
import os
import subprocess
import sys

import pytest

from agent_memory import Memory
from agent_memory import conflict as conflict_mod
from agent_memory import resolve as resolve_mod
from agent_memory import search as search_mod
from agent_memory import store as store_mod


def _run(tmp_path, *args):
    return subprocess.run(
        [sys.executable, "-m", "agent_memory", "--store", str(tmp_path / "memory.jsonl"), *args],
        capture_output=True,
        text=True,
        cwd=".",
        env=dict(os.environ),
        check=False,
    )


def test_plain_note_supersedes_stamps_outdated(tmp_path):
    memory = Memory(tmp_path / "memory.jsonl")
    old = memory.remember("User lives in Colombo", tags=["profile"])
    new = memory.remember("User lives in Kandy", tags=["profile"], supersedes=old["id"][:4])
    assert new["supersedes"] == old["id"]
    stored = {r["id"]: r for r in memory.list()}
    assert stored[old["id"]]["superseded_by"] == new["id"]
    assert stored[old["id"]]["superseded_at"] == new["recorded_at"]


def test_recall_excludes_superseded_by_default(tmp_path):
    memory = Memory(tmp_path / "memory.jsonl")
    old = memory.remember("User lives in Colombo")
    new = memory.remember("User lives in Kandy", supersedes=old["id"])
    assert [h["id"] for h in memory.recall("User lives")] == [new["id"]]
    hits = memory.recall("User lives", include_superseded=True)
    assert {h["id"] for h in hits} == {old["id"], new["id"]}
    # Filtered recall too, even when the successor is in another session.
    other = memory.remember("User lives in Galle", session="other", supersedes=new["id"])
    assert memory.recall("User lives", session="default") == []
    assert [h["id"] for h in memory.recall("User lives")] == [other["id"]]


def test_supersedes_multiple_and_unknown(tmp_path):
    memory = Memory(tmp_path / "memory.jsonl")
    first = memory.remember("Deploy window is Friday")
    second = memory.remember("Deploy window is Saturday")
    merged = memory.remember("Deploy window is Monday", supersedes=[first["id"], second["id"][:5]])
    assert merged["supersedes"] == [first["id"], second["id"]]
    assert [h["id"] for h in memory.recall("Deploy window")] == [merged["id"]]
    with pytest.raises(ValueError, match="no unique note"):
        memory.remember("Deploy window is Tuesday", supersedes="deadbeef")
    assert memory.count() == 3


def test_search_recall_modes_exclude_superseded():
    records = [
        {"id": "aaaa0001", "text": "login limit 5 per minute", "tags": []},
        {
            "id": "aaaa0002",
            "text": "login limit 3 per minute",
            "tags": [],
            "supersedes": "aaaa0001",
        },
    ]
    assert [r["id"] for r in search_mod.recall(records, "login limit")] == ["aaaa0002"]
    assert [r["id"] for r in search_mod.recall(records, "", sort="recency")] == ["aaaa0002"]
    both = search_mod.recall(records, "login limit", include_superseded=True)
    assert {r["id"] for r in both} == {"aaaa0001", "aaaa0002"}


def test_resolve_point_in_time_preserved(tmp_path):
    memory = Memory(tmp_path / "memory.jsonl")
    old = memory.remember(
        "login limit 5 per minute",
        policy_key="login.rate_limit",
        effective_from="2026-01-01",
    )
    memory.remember(
        "login limit 3 per minute",
        policy_key="login.rate_limit",
        effective_from="2026-06-01",
        supersedes=old["id"],
    )
    # Before the successor takes effect, the old decision still applies,
    # even though it is stamped superseded_by in the store.
    past = memory.resolve("login.rate_limit", at="2026-03-01")
    assert past["status"] == "resolved"
    assert past["value"] == "login limit 5 per minute"
    now = memory.resolve("login.rate_limit", at="2026-07-01")
    assert now["value"] == "login limit 3 per minute"
    # List-form supersedes resolves the same way.
    records = [
        {
            "id": "aaaa0001",
            "text": "5",
            "policy_key": "k",
            "recorded_at": "2026-01-01T00:00:00+00:00",
            "effective_from": "2026-01-01T00:00:00+00:00",
        },
        {
            "id": "aaaa0002",
            "text": "3",
            "policy_key": "k",
            "recorded_at": "2026-06-01T00:00:00+00:00",
            "effective_from": "2026-06-01T00:00:00+00:00",
            "supersedes": ["aaaa0001"],
        },
    ]
    assert resolve_mod.resolve(records, "k", at="2026-07-01")["value"] == "3"
    assert resolve_mod.find_conflicts(records, "k") == []


def test_similar_notes_conflict_detection(tmp_path):
    memory = Memory(tmp_path / "memory.jsonl")
    old = memory.remember("User lives in Colombo with family", tags=["profile"])
    memory.remember("Deploy gate uses staging first", tags=["ops"])
    found = memory.similar("User lives in Kandy with family", tags=["profile"])
    assert [item["note"]["id"] for item in found] == [old["id"]]
    assert found[0]["similarity"] >= 0.3
    assert "colombo" not in found[0]["shared_tokens"]
    assert memory.conflicts("completely unrelated words here") == []
    # Superseded notes are not conflict candidates.
    memory.remember("User lives in Kandy with family", supersedes=old["id"])
    found = memory.similar("User lives in Galle with family")
    assert old["id"] not in [item["note"]["id"] for item in found]


def test_conflict_helpers():
    records = [
        {"id": "aaaa0001", "text": "old fact", "tags": []},
        {
            "id": "aaaa0002",
            "text": "new fact",
            "tags": [],
            "supersedes": ["aaaa0001"],
            "recorded_at": "2026-01-02T00:00:00+00:00",
        },
    ]
    assert conflict_mod.superseded_ids(records) == {"aaaa0001"}
    assert [r["id"] for r in conflict_mod.active_records(records)] == ["aaaa0002"]
    marked = conflict_mod.mark_outdated(records)
    assert marked[0]["superseded_by"] == "aaaa0002"
    assert "superseded_by" not in records[0]


def test_cli_supersedes_recall_and_similar(tmp_path):
    first = _run(tmp_path, "remember", "User lives in Colombo with family")
    assert first.returncode == 0, first.stderr
    first_id = json.loads(first.stdout)["id"]
    second = _run(
        tmp_path, "remember", "User lives in Kandy with family", "--supersedes", first_id[:4]
    )
    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["supersedes"] == first_id

    recall = _run(tmp_path, "recall", "User lives")
    assert [r["id"] for r in json.loads(recall.stdout)] == [json.loads(second.stdout)["id"]]
    recall_all = _run(tmp_path, "recall", "User lives", "--include-superseded")
    assert len(json.loads(recall_all.stdout)) == 2

    similar = _run(tmp_path, "similar", "User lives in Galle with family")
    assert similar.returncode == 0, similar.stderr
    out = json.loads(similar.stdout)
    assert out["count"] == 1
    assert out["similar"][0]["id"] == json.loads(second.stdout)["id"]

    unknown = _run(tmp_path, "remember", "x", "--supersedes", "deadbeef")
    assert unknown.returncode == 2


def test_store_append_supersedes_encrypted(tmp_path):
    store_path = tmp_path / "memory.jsonl"
    store_mod.initialize(store_path, passphrase="secret")
    old = store_mod.append(store_path, "old fact here", passphrase="secret")
    new = store_mod.append(store_path, "new fact here", supersedes=old["id"], passphrase="secret")
    records = store_mod.load_all(store_path, passphrase="secret")
    stored = {r["id"]: r for r in records}
    assert stored[old["id"]]["superseded_by"] == new["id"]
