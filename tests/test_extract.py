"""Fact extraction: mocked Ollama, rule fallback, dry-run, CLI and API.

No Ollama server is needed: the HTTP call is monkeypatched, and the
rule heuristic plus injected extractors cover the offline paths.
"""

import io
import json
import urllib.error

import pytest

from agent_memory import Memory
from agent_memory import extract as extract_mod
from agent_memory.__main__ import main

CHAT = (
    "User: Hi there, how are you?\n"
    "Assistant: I am well, thanks. What can I do for you?\n"
    "User: I live in Colombo and I work at Xylos Labs. "
    "We decided to use PostgreSQL for the new service. "
    "I prefer dark mode in every editor.\n"
    "Assistant: Noted, anything else?\n"
)


class _FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _mock_ollama(monkeypatch, reply):
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append((request.full_url, json.loads(request.data), timeout))
        return _FakeResponse({"response": reply})

    monkeypatch.setattr(extract_mod.urllib.request, "urlopen", fake_urlopen)
    return calls


def _mock_ollama_down(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(extract_mod.urllib.request, "urlopen", fake_urlopen)


def test_ollama_extraction_parses_json_facts(monkeypatch):
    reply = json.dumps(
        {
            "facts": [
                {"text": "The user lives in Colombo", "tags": ["Location"]},
                {"text": "The team decided to use PostgreSQL", "tags": ["database"]},
                {"text": "The user lives in Colombo", "tags": []},
            ]
        }
    )
    calls = _mock_ollama(monkeypatch, reply)
    result = extract_mod.extract_facts(CHAT, model="test-model")
    assert result["method"] == "ollama"
    assert result["model"] == "test-model"
    assert [f["text"] for f in result["facts"]] == [
        "The user lives in Colombo",
        "The team decided to use PostgreSQL",
    ]
    assert result["facts"][0]["tags"] == ["location"]
    url, payload, _timeout = calls[0]
    assert url.endswith("/api/generate")
    assert payload["model"] == "test-model"
    assert "Colombo" in payload["prompt"]


def test_ollama_reply_with_prose_and_lines(monkeypatch):
    _mock_ollama(monkeypatch, 'Here you go: {"facts": ["The user prefers dark mode"]}')
    result = extract_mod.extract_facts(CHAT)
    assert [f["text"] for f in result["facts"]] == ["The user prefers dark mode"]


def test_ollama_unreachable_falls_back_to_rules(monkeypatch):
    _mock_ollama_down(monkeypatch)
    result = extract_mod.extract_facts(CHAT)
    assert result["method"] == "rules"
    texts = " ".join(f["text"] for f in result["facts"])
    assert "Colombo" in texts
    assert "PostgreSQL" in texts
    assert "how are you" not in texts


def test_no_fallback_raises_with_hint(monkeypatch):
    _mock_ollama_down(monkeypatch)
    with pytest.raises(extract_mod.ExtractionUnavailable, match="--rules"):
        extract_mod.extract_facts(CHAT, fallback=False)


def test_rules_only_skips_ollama(monkeypatch):
    def boom(request, timeout=None):
        raise AssertionError("Ollama must not be called")

    monkeypatch.setattr(extract_mod.urllib.request, "urlopen", boom)
    result = extract_mod.extract_facts(CHAT, use_ollama=False)
    assert result["method"] == "rules"
    assert result["facts"]


def test_rule_facts_drop_questions_and_greetings():
    facts = extract_mod.rule_facts("Hello! What is your name? I live in Kandy now.")
    assert [f["text"] for f in facts] == ["I live in Kandy now"]


def test_empty_text_raises():
    with pytest.raises(ValueError):
        extract_mod.extract_facts("   ")


def test_api_extract_saves_tagged_notes_with_source(tmp_path):
    memory = Memory(store=tmp_path / "memory.jsonl")
    result = memory.extract(
        CHAT,
        extractor=lambda text: [{"text": "The user lives in Colombo", "tags": ["location"]}],
        source="chat-2026-12-22",
        tags=["profile"],
    )
    assert result["method"] == "custom"
    assert len(result["saved"]) == 1
    saved = result["saved"][0]
    assert saved["source"] == "chat-2026-12-22"
    assert saved["extract_method"] == "custom"
    assert set(saved["tags"]) == {"extracted", "profile", "location"}
    assert memory.count() == 1
    assert memory.recall("Colombo")[0]["id"] == saved["id"]


def test_api_extract_dry_run_saves_nothing(tmp_path):
    memory = Memory(store=tmp_path / "memory.jsonl")
    result = memory.extract(CHAT, use_ollama=False, dry_run=True)
    assert result["facts"]
    assert result["saved"] == []
    assert memory.count() == 0


def test_cli_extract_rules_dry_run_json(tmp_path, capsys):
    store = tmp_path / "memory.jsonl"
    code = main(["--store", str(store), "extract", CHAT, "--rules", "--dry-run", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["method"] == "rules"
    assert payload["dry_run"] is True
    assert payload["saved"] == []
    assert any("Colombo" in f["text"] for f in payload["facts"])
    assert not store.exists()


def test_cli_extract_from_file_saves_notes(tmp_path, capsys):
    store = tmp_path / "memory.jsonl"
    chat_file = tmp_path / "chat.txt"
    chat_file.write_text(CHAT, encoding="utf-8")
    code = main(
        ["--store", str(store), "extract", "--from-file", str(chat_file), "--rules", "--json"]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["saved"]
    assert all(n["source"] == str(chat_file) for n in payload["saved"])
    assert all("extracted" in n["tags"] for n in payload["saved"])


def test_cli_extract_limits_preview_and_saved_records(tmp_path, capsys):
    store = tmp_path / "memory.jsonl"
    args = ["--store", str(store), "extract", CHAT, "--rules", "--json"]
    assert main([*args, "--dry-run"]) == 0
    all_facts = json.loads(capsys.readouterr().out)["facts"]
    assert len(all_facts) > 1

    assert main([*args, "--limit", "0"]) == 2
    assert "--limit must be a positive integer" in capsys.readouterr().err
    assert not store.exists()

    assert main([*args, "--limit", "1", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["facts"] == all_facts[:1]
    assert not store.exists()

    assert main([*args, "--limit", "1"]) == 0
    limited = json.loads(capsys.readouterr().out)
    assert limited["facts"] == all_facts[:1]
    assert len(limited["saved"]) == Memory(store=store).count() == 1


def test_cli_extract_stdin(tmp_path, capsys, monkeypatch):
    store = tmp_path / "memory.jsonl"
    monkeypatch.setattr("sys.stdin", io.StringIO(CHAT))
    code = main(["--store", str(store), "extract", "--stdin", "--rules", "--dry-run"])
    assert code == 0
    out = capsys.readouterr().out
    assert "via rules" in out
    assert "Colombo" in out


def test_cli_extract_ollama_down_no_fallback_errors(tmp_path, capsys, monkeypatch):
    _mock_ollama_down(monkeypatch)
    store = tmp_path / "memory.jsonl"
    code = main(["--store", str(store), "extract", CHAT, "--no-fallback"])
    assert code == 2
    assert "Ollama" in capsys.readouterr().err


def test_cli_extract_needs_one_input(tmp_path, capsys):
    store = tmp_path / "memory.jsonl"
    assert main(["--store", str(store), "extract", "--rules"]) == 2
    assert main(["--store", str(store), "extract", CHAT, "--stdin", "--rules"]) == 2
    assert main(["--store", str(store), "extract", "  ", "--rules"]) == 2
