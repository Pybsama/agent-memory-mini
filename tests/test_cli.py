"""CLI tests: run as a subprocess exactly as a user would."""

import argparse
import csv
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent_memory import __main__ as main_mod
from agent_memory import __version__
from agent_memory import store as store_mod
from agent_memory.__main__ import build_parser


def _run(tmp_path, *args, store_path=None, input_text=None, extra_env=None):
    store = store_path or tmp_path / "memory.jsonl"
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "agent_memory", "--store", str(store), *args],
        capture_output=True,
        text=True,
        cwd=".",
        input=input_text,
        env=env,
        check=False,
    )


def test_cli_export_limit_applies_after_selection(tmp_path):
    for text, tag in [("ignore", "other"), ("one", "keep"), ("two", "keep")]:
        assert _run(tmp_path, "remember", text, "--tags", tag).returncode == 0
    args = ("export", "--format", "json", "--tag", "keep")
    regular = _run(tmp_path, *args)
    assert [note["text"] for note in json.loads(regular.stdout)] == ["one", "two"]
    limited = _run(tmp_path, *args, "--limit", "1")
    assert limited.returncode == 0, limited.stderr
    assert [note["text"] for note in json.loads(limited.stdout)] == ["one"]
    out = tmp_path / "export.json"
    out.write_text("keep me", encoding="utf-8")
    invalid = _run(tmp_path, *args, "--limit", "-1", "--out", str(out))
    assert invalid.returncode == 2
    assert "positive integer" in invalid.stderr
    assert out.read_text(encoding="utf-8") == "keep me"


def test_cli_edit_quiet_saves_without_printing(tmp_path):
    note = json.loads(_run(tmp_path, "remember", "before").stdout)
    result = _run(tmp_path, "edit", note["id"], "--text", "after", "--quiet")
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    regular = _run(tmp_path, "edit", note["id"], "--append", "another line")
    assert json.loads(regular.stdout)["text"] == "after\nanother line"

    store = tmp_path / "memory.jsonl"
    before = store.read_bytes()
    invalid = _run(tmp_path, "edit", note["id"], "--quiet")
    assert invalid.returncode == 2
    assert "edit requires" in invalid.stderr
    assert store.read_bytes() == before


def test_cli_sessions_limit_follows_the_requested_order(tmp_path):
    for text, session in [("one", "z"), ("two", "a"), ("three", "z")]:
        assert _run(tmp_path, "remember", text, "--session", session).returncode == 0
    regular = _run(tmp_path, "sessions")
    assert json.loads(regular.stdout) == {"z": 2, "a": 1}
    for sort, result in [("count", {"z": 2}), ("name", {"a": 1})]:
        limited = _run(tmp_path, "sessions", "--sort", sort, "--limit", "1", "--json")
        assert limited.returncode == 0, limited.stderr
        assert json.loads(limited.stdout) == result
    failed = _run(tmp_path, "sessions", "--limit", "0")
    assert failed.returncode == 2
    assert "positive integer" in failed.stderr


def test_cli_remember_quiet_saves_without_printing(tmp_path):
    regular = _run(tmp_path, "remember", "regular")
    assert json.loads(regular.stdout)["text"] == "regular"
    result = _run(tmp_path, "remember", "silent", "--quiet")
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    store = tmp_path / "memory.jsonl"
    before = store.read_bytes()
    assert json.loads(before.splitlines()[-1])["text"] == "silent"
    invalid = _run(tmp_path, "remember", "--quiet")
    assert invalid.returncode == 2
    assert "remember requires text" in invalid.stderr
    assert store.read_bytes() == before


def test_cli_count_accepts_inclusive_date_bounds(tmp_path):
    timestamps = (
        "2026-01-03T00:30:00+01:00",  # January 2 in UTC
        "2026-01-03T00:00:00+00:00",
        "2026-01-06T00:30:00+01:00",  # January 5 in UTC
    )
    for i, timestamp in enumerate(timestamps):
        result = _run(tmp_path, "remember", f"note {i}", "--date", timestamp)
        assert result.returncode == 0, result.stderr
    assert json.loads(_run(tmp_path, "count").stdout) == {"count": 3}
    bounded = _run(tmp_path, "count", "--after", "2026-01-03", "--before", "2026-01-05")
    assert bounded.returncode == 0, bounded.stderr
    assert json.loads(bounded.stdout) == {"count": 2}
    for flags in (["--after", "invalid"], ["--after", "2026-01-05", "--before", "2026-01-03"]):
        invalid = _run(tmp_path, "count", *flags)
        assert invalid.returncode == 2
        assert "--after" in invalid.stderr
        assert not invalid.stdout


def test_cli_version_without_subcommand(tmp_path):
    result = _run(tmp_path, "--version")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"agent-memory {__version__}"
    assert not (tmp_path / "memory.jsonl").exists()


@pytest.fixture(params=[False, True], ids=["missing-file", "zero-byte-file"])
def empty_store_dir(tmp_path, request):
    if request.param:
        (tmp_path / "memory.jsonl").touch()
    return tmp_path


def test_cli_recall_min_score(tmp_path):
    _run(tmp_path, "remember", "login bug")
    _run(tmp_path, "remember", "login")
    args = ("recall", "login bug", "--fuzzy", "--json")
    default = _run(tmp_path, *args)
    assert _run(tmp_path, *args, "--min-score", "0").stdout == default.stdout
    result = _run(tmp_path, *args, "--min-score", "1.5")
    assert result.returncode == 0 and not result.stderr
    assert [r["text"] for r in json.loads(result.stdout)] == ["login bug"]


@pytest.mark.parametrize("fmt", ["json", "jsonl", "csv", "markdown"])
def test_cli_recall_min_score_no_matches(tmp_path, fmt):
    _run(tmp_path, "remember", "login")
    args = ("recall", "login", "--exact", "--format", fmt)
    result = _run(tmp_path, *args, "--min-score", "1.1")
    assert result.returncode == 0
    assert "1.1" in result.stderr
    assert result.stdout == _run(tmp_path, "recall", "absent", "--format", fmt).stdout


@pytest.mark.parametrize("value", ["-1", "nan", "inf", "1e500", "bad"])
def test_cli_recall_rejects_invalid_min_score(tmp_path, value):
    result = _run(tmp_path, "recall", "login", "--min-score", value)
    assert result.returncode == 2
    assert "--min-score" in result.stderr and "Traceback" not in result.stderr


def test_cli_recall_format_markdown(tmp_path):
    first = json.loads(
        _run(
            tmp_path,
            "remember",
            "login rate limit",
            "--session",
            "auth",
            "--tags",
            "bug,auth",
            "--date",
            "2026-12-10",
        ).stdout
    )
    second = json.loads(
        _run(
            tmp_path,
            "remember",
            "login cookie",
            "--session",
            "web",
            "--tags",
            "auth",
            "--date",
            "2026-12-11",
        ).stdout
    )
    _run(tmp_path, "remember", "unrelated note", "--tags", "docs")
    result = _run(
        tmp_path, "recall", "login", "--format", "markdown", "--limit", "1", "--sort", "recency"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        f"## Note {second['id']}\n\n"
        f"- Timestamp: {second['timestamp']}\n"
        "- Session: web\n"
        "- Tags: auth\n\n"
        "login cookie\n\n"
    )
    all_matches = _run(tmp_path, "recall", "login", "--format", "markdown")
    assert all_matches.returncode == 0, all_matches.stderr
    assert all_matches.stdout.count("## Note ") == 2
    assert first["id"] in all_matches.stdout and "unrelated note" not in all_matches.stdout
    filtered = _run(
        tmp_path, "recall", "login", "--format", "markdown", "--session", "auth", "--tag", "bug"
    )
    assert filtered.returncode == 0, filtered.stderr
    assert filtered.stdout.count("## Note ") == 1 and first["id"] in filtered.stdout


def test_cli_recall_markdown_out_and_empty(tmp_path, empty_store_dir):
    note = json.loads(_run(tmp_path, "remember", "login check", "--session", "auth").stdout)
    out = tmp_path / "nested" / "recall.md"
    result = _run(tmp_path, "recall", "login", "--format", "markdown", "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert out.read_text(encoding="utf-8") == result.stdout
    assert f"## Note {note['id']}" in result.stdout
    empty = _run(empty_store_dir, "recall", "nothing", "--format", "markdown")
    assert empty.returncode == 0, empty.stderr
    assert empty.stdout == "No matching notes.\n"


def test_cli_recall_csv_matches_ranked_results(tmp_path):
    for text in ('login, "reset"\nsecond line', "login cookie", "unrelated"):
        saved = _run(tmp_path, "remember", text, "--tags", "auth,web")
        assert saved.returncode == 0, saved.stderr
    expected = json.loads(_run(tmp_path, "recall", "login").stdout)
    assert len(expected) == 2
    out = tmp_path / "nested" / "matches.csv"
    result = _run(tmp_path, "recall", "login", "--format", "csv", "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert out.read_text(encoding="utf-8") == result.stdout
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert rows == [
        {
            "id": note["id"],
            "timestamp": note["timestamp"],
            "session": note["session"],
            "text": note["text"],
            "tags": ";".join(note["tags"]),
        }
        for note in expected
    ]


def test_cli_recall_csv_no_matches(tmp_path):
    result = _run(tmp_path, "recall", "missing", "--format", "csv")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "id,timestamp,session,text,tags\n"


def test_cli_recall_jsonl_matches_ranked_results(tmp_path):
    for text in ("login café\nsecond line", "login cookie", "unrelated"):
        saved = _run(tmp_path, "remember", text)
        assert saved.returncode == 0, saved.stderr
    expected = json.loads(_run(tmp_path, "recall", "login").stdout)
    out = tmp_path / "nested" / "matches.jsonl"
    result = _run(tmp_path, "recall", "login", "--format", "jsonl", "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("\n") and result.stdout.count("\n") == 2
    assert [json.loads(line) for line in result.stdout.splitlines()] == expected
    assert out.read_text(encoding="utf-8") == result.stdout


def test_cli_recall_jsonl_no_matches(tmp_path):
    _run(tmp_path, "remember", "unrelated")
    out = tmp_path / "matches.jsonl"
    out.write_text("stale\n", encoding="utf-8")
    result = _run(tmp_path, "recall", "login", "--format", "jsonl", "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert out.read_bytes() == b""


def test_cli_recall_format_errors_and_json_unchanged(tmp_path):
    note = _run(tmp_path, "remember", "login check", "--tags", "auth")
    assert note.returncode == 0, note.stderr
    record = json.loads(note.stdout)
    default = _run(tmp_path, "recall", "login")
    assert default.returncode == 0 and json.loads(default.stdout) == [record]
    as_json = _run(tmp_path, "recall", "login", "--format", "json")
    assert as_json.returncode == 0 and as_json.stdout == default.stdout
    one_line = _run(tmp_path, "recall", "login", "--json")
    assert one_line.returncode == 0 and one_line.stdout.count("\n") == 1
    for fmt in ("markdown", "jsonl", "csv"):
        conflict = _run(tmp_path, "recall", "login", "--format", fmt, "--json")
        assert conflict.returncode == 2
        assert "cannot be combined" in conflict.stderr and conflict.stdout == ""
    invalid = _run(tmp_path, "recall", "login", "--format", "xml")
    assert invalid.returncode == 2 and "invalid choice" in invalid.stderr


@pytest.mark.parametrize("args", [("recall", "x"), ("list",)], ids=["recall", "list"])
def test_cli_empty_store_returns_no_records(empty_store_dir, args):
    r = _run(empty_store_dir, *args)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == []


@pytest.mark.parametrize("args", [("recall", "café"), ("list",), ("summary",)])
def test_cli_json_prints_same_result_on_one_line(tmp_path, args):
    saved = _run(tmp_path, "remember", "café\nsecond line")
    assert saved.returncode == 0, saved.stderr

    pretty = _run(tmp_path, *args)
    compact = _run(tmp_path, *args, "--json")
    assert pretty.returncode == 0, pretty.stderr
    assert compact.returncode == 0, compact.stderr
    assert len(pretty.stdout.splitlines()) > 1
    assert len(compact.stdout.splitlines()) == 1
    assert json.loads(compact.stdout) == json.loads(pretty.stdout)


def test_cli_recall_out_writes_same_json_and_still_prints(tmp_path):
    saved = _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    assert saved.returncode == 0, saved.stderr

    out = tmp_path / "nested" / "results.json"
    r = _run(tmp_path, "recall", "login", "--out", str(out))
    assert r.returncode == 0, r.stderr
    assert out.is_file()
    assert out.read_text(encoding="utf-8") == r.stdout
    assert json.loads(r.stdout)[0]["text"] == "fixed login bug"


def test_cli_summary_out_writes_same_json_and_still_prints(tmp_path):
    saved = _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    assert saved.returncode == 0, saved.stderr

    out = tmp_path / "nested" / "summary.json"
    r = _run(tmp_path, "summary", "--out", str(out))
    assert r.returncode == 0, r.stderr
    assert out.is_file()
    assert out.read_text(encoding="utf-8") == r.stdout
    assert json.loads(r.stdout)["total"] == 1


def test_cli_recall_out_with_json_writes_single_line(tmp_path):
    saved = _run(tmp_path, "remember", "fixed login bug")
    assert saved.returncode == 0, saved.stderr

    out = tmp_path / "results.json"
    r = _run(tmp_path, "recall", "login", "--json", "--out", str(out))
    assert r.returncode == 0, r.stderr
    assert out.read_text(encoding="utf-8") == r.stdout
    assert len(r.stdout.splitlines()) == 1


def test_cli_recall_out_unwritable_path_errors(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    r = _run(tmp_path, "recall", "login", "--out", str(blocker / "results.json"))
    assert r.returncode == 2
    assert "cannot write" in r.stderr
    assert str(blocker / "results.json") in r.stderr


def test_cli_summary_empty_store(empty_store_dir):
    r = _run(empty_store_dir, "summary")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["total"] == 0


@pytest.mark.parametrize("record_id", ["abc12345", "ABC1"])
@pytest.mark.parametrize("command", [("show",), ("forget", "--dry-run")], ids=["show", "preview"])
def test_cli_preview_one_note(tmp_path, command, record_id):
    note = {
        "id": "abc12345",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "session": "work",
        "text": "one note",
        "tags": ["bug"],
    }
    store = tmp_path / "memory.jsonl"
    store.write_text(json.dumps(note) + "\n", encoding="utf-8")
    before = store.read_bytes()

    result = _run(tmp_path, *command, record_id)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == note
    assert store.read_bytes() == before


@pytest.mark.parametrize("record_id", ["deadbeef", "abc"])
@pytest.mark.parametrize("command", [("show",), ("forget", "--dry-run")], ids=["show", "preview"])
def test_cli_preview_requires_a_unique_match(tmp_path, command, record_id):
    store = tmp_path / "memory.jsonl"
    store.write_text('{"id": "abc12345"}\n{"id": "abc23456"}\n', encoding="utf-8")
    before = store.read_bytes()

    result = _run(tmp_path, *command, record_id)
    assert result.returncode == 2
    assert result.stdout == ""
    assert f"no unique note with id {record_id!r}" in result.stderr
    assert store.read_bytes() == before


def test_cli_show_missing_store_does_not_create_it(tmp_path):
    result = _run(tmp_path, "show", "abc12345")
    assert result.returncode == 2
    assert not (tmp_path / "memory.jsonl").exists()


def _write_show_note(tmp_path):
    note = {
        "id": "abc12345",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "session": "work",
        "text": "one note",
        "tags": ["bug"],
    }
    store = tmp_path / "memory.jsonl"
    store.write_text(json.dumps(note) + "\n", encoding="utf-8")
    return note


def test_cli_show_format_text_prints_only_text(tmp_path):
    _write_show_note(tmp_path)
    result = _run(tmp_path, "show", "abc12345", "--format", "text")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "one note\n"


@pytest.mark.parametrize("format_args", [(), ("--format", "json")], ids=["default", "json"])
def test_cli_show_format_json_prints_full_record(tmp_path, format_args):
    note = _write_show_note(tmp_path)
    result = _run(tmp_path, "show", "abc12345", *format_args)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == note


def test_cli_show_format_markdown_includes_extra_fields_and_multiline_text(tmp_path):
    note = _write_show_note(tmp_path)
    note.update(text="first line\n\nsecond line", links=["def12345"], recorded_at=note["timestamp"])
    store = tmp_path / "memory.jsonl"
    store.write_text(json.dumps(note) + "\n", encoding="utf-8")
    result = _run(tmp_path, "show", "abc12345", "--format", "markdown")
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "## Note abc12345\n\n"
        "- Timestamp: 2026-01-01T00:00:00+00:00\n"
        "- Session: work\n"
        "- Tags: bug\n"
        '- links: ["def12345"]\n'
        '- recorded_at: "2026-01-01T00:00:00+00:00"\n\n'
        "first line\n\nsecond line\n\n"
    )


@pytest.mark.parametrize("command", ["show", "open"])
def test_cli_show_yaml_keeps_strings_and_extra_fields(tmp_path, command):
    note = _write_show_note(tmp_path)
    note.update(session="yes", text='one: "line"\n# two', tags=["null", "01"])
    note["extra: field"] = {"active": True, "score": 2, "until": None}
    store = tmp_path / "memory.jsonl"
    store.write_text(json.dumps(note) + "\n", encoding="utf-8")
    before = store.read_bytes()

    result = _run(tmp_path, command, "ABC1", "--format", "yaml")
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        'id: "abc12345"\n'
        'timestamp: "2026-01-01T00:00:00+00:00"\n'
        'session: "yes"\n'
        'text: "one: \\"line\\"\\n# two"\n'
        'tags: ["01", "null"]\n'
        '"extra: field": {"active": true, "score": 2, "until": null}\n'
    )
    assert store.read_bytes() == before


def test_cli_show_yaml_uses_explicit_keys_for_long_names(tmp_path):
    note = _write_show_note(tmp_path)
    key = "x" * 1023  # The quotes put the YAML key over the 1024-character limit.
    note[key] = [{key: "value"}]
    (tmp_path / "memory.jsonl").write_text(json.dumps(note) + "\n", encoding="utf-8")

    result = _run(tmp_path, "show", note["id"], "--format", "yaml")
    assert result.returncode == 0, result.stderr
    assert f'? "{key}"\n: [{{? "{key}" : "value"}}]\n' in result.stdout


def test_cli_show_yaml_handles_exponents_and_rejects_non_finite_values(tmp_path):
    note = _write_show_note(tmp_path)
    store = tmp_path / "memory.jsonl"
    note["score"] = 1e-7
    store.write_text(json.dumps(note) + "\n", encoding="utf-8")

    result = _run(tmp_path, "show", note["id"], "--format", "yaml")
    assert result.returncode == 0, result.stderr
    assert '"score": 1.0e-07\n' in result.stdout

    note["score"] = float("nan")
    store.write_text(json.dumps(note) + "\n", encoding="utf-8")
    invalid = _run(tmp_path, "show", note["id"], "--format", "yaml")
    assert invalid.returncode == 2
    assert invalid.stdout == ""
    assert "non-finite" in invalid.stderr


def test_cli_show_yaml_escapes_line_separators(tmp_path):
    note = _write_show_note(tmp_path)
    note["text"] = "café\u0085next\u2028line\u2029end"
    (tmp_path / "memory.jsonl").write_text(json.dumps(note) + "\n", encoding="utf-8")

    result = _run(tmp_path, "show", note["id"], "--format", "yaml")
    assert result.returncode == 0, result.stderr
    assert 'text: "café\\u0085next\\u2028line\\u2029end"\n' in result.stdout


@pytest.mark.parametrize(
    "format_args",
    [
        (),
        ("--format", "json"),
        ("--format", "text"),
        ("--format", "markdown"),
        ("--format", "yaml"),
    ],
    ids=["default", "json", "text", "markdown", "yaml"],
)
def test_cli_show_unknown_id_fails_with_any_format(tmp_path, format_args):
    _write_show_note(tmp_path)
    result = _run(tmp_path, "show", "deadbeef", *format_args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "no unique note with id 'deadbeef'" in result.stderr


def test_cli_show_format_bogus_fails(tmp_path):
    _write_show_note(tmp_path)
    result = _run(tmp_path, "show", "abc12345", "--format", "bogus")
    assert result.returncode == 2
    assert "invalid choice" in result.stderr


def test_cli_forget_empty_store(empty_store_dir):
    record_id = "a1b2c3d4"
    r = _run(empty_store_dir, "forget", record_id)
    assert r.returncode == 2
    assert "no record" in r.stderr
    assert record_id in r.stderr


def test_cli_export_empty_store(empty_store_dir):
    out = empty_store_dir / "out.csv"
    r = _run(empty_store_dir, "export", "--out", str(out))
    assert r.returncode == 0, r.stderr
    assert out.read_text(encoding="utf-8").splitlines() == [
        "id,timestamp,session,text,tags",
    ]


def test_cli_init_creates_store_and_prints_path(tmp_path):
    store = tmp_path / "new" / "nested" / "memory.jsonl"
    result = _run(tmp_path, "init", store_path=store)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"Store ready at {store}"
    assert store.is_file()
    assert store.read_text(encoding="utf-8") == ""


def test_cli_init_is_idempotent_without_losing_data(tmp_path):
    store = tmp_path / "memory.jsonl"
    first = _run(tmp_path, "init")
    assert first.returncode == 0, first.stderr

    saved = _run(tmp_path, "remember", "keep this note")
    assert saved.returncode == 0, saved.stderr
    content = store.read_bytes()

    second = _run(tmp_path, "init")

    assert second.returncode == 0, second.stderr
    assert second.stdout.strip() == f"Store ready at {store}"
    assert store.read_bytes() == content


def test_cli_backup_copies_exact_store_contents(tmp_path):
    store = tmp_path / "memory.jsonl"
    saved = _run(tmp_path, "remember", "keep this note", "--tags", "ops")
    assert saved.returncode == 0, saved.stderr
    expected = store.read_bytes()

    result = _run(tmp_path, "backup")

    assert result.returncode == 0, result.stderr
    line = result.stdout.strip()
    assert line.startswith("Backed up to ")
    backup_path = Path(line.removeprefix("Backed up to "))
    assert backup_path.parent == tmp_path
    assert re.fullmatch(r"backup-\d{4}-\d{2}-\d{2}T\d{6}\.jsonl", backup_path.name)
    assert backup_path.read_bytes() == expected


def test_cli_backup_custom_output_and_overwrite(tmp_path):
    assert _run(tmp_path, "remember", "keep this note").returncode == 0
    expected = (tmp_path / "memory.jsonl").read_bytes()
    target = tmp_path / "nested" / "backups" / "chosen.jsonl"

    result = _run(tmp_path, "backup", "--out", str(target))

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"Backed up to {target}"
    assert target.read_bytes() == expected

    target.write_bytes(b"existing backup")
    result = _run(tmp_path, "backup", "--out", str(target))
    assert result.returncode == 2
    assert "--force" in result.stderr
    assert target.read_bytes() == b"existing backup"

    result = _run(tmp_path, "backup", "--out", str(target), "--force")
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == expected


def test_cli_backup_rejects_live_store_as_output(tmp_path):
    assert _run(tmp_path, "remember", "keep this note").returncode == 0
    store = tmp_path / "memory.jsonl"
    expected = store.read_bytes()

    result = _run(tmp_path, "backup", "--out", str(store), "--force")

    assert result.returncode == 2
    assert "live store" in result.stderr
    assert store.read_bytes() == expected


def test_cli_backup_missing_store_fails(tmp_path):
    result = _run(tmp_path, "backup")

    assert result.returncode == 2
    assert result.stdout == ""
    assert "store file not found" in result.stderr
    assert list(tmp_path.glob("backup-*.jsonl")) == []


def test_cli_backup_verify_newest_and_out_file(tmp_path):
    assert _run(tmp_path, "remember", "keep this note").returncode == 0
    made = _run(tmp_path, "backup")
    assert made.returncode == 0, made.stderr
    backup_path = Path(made.stdout.strip().removeprefix("Backed up to "))
    store_before = (tmp_path / "memory.jsonl").read_bytes()

    result = _run(tmp_path, "backup", "--verify")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"Backup OK: {backup_path} (1 note)"

    result = _run(tmp_path, "backup", "--verify", "--out", str(backup_path))
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "memory.jsonl").read_bytes() == store_before


def test_cli_backup_verify_detects_corrupt_archive(tmp_path):
    assert _run(tmp_path, "remember", "keep this note").returncode == 0
    corrupt = tmp_path / "backup-2026-01-01T000000.jsonl"
    corrupt.write_text('{"text": "ok"}\nnot json at all\n', encoding="utf-8")
    store_before = (tmp_path / "memory.jsonl").read_bytes()

    result = _run(tmp_path, "backup", "--verify", "--out", str(corrupt))

    assert result.returncode == 2
    assert "corrupt" in result.stderr
    assert (tmp_path / "memory.jsonl").read_bytes() == store_before


def test_cli_backup_verify_missing_and_conflicting_flags(tmp_path):
    result = _run(tmp_path, "backup", "--verify")
    assert result.returncode == 2
    assert "no backups found" in result.stderr

    result = _run(tmp_path, "backup", "--verify", "--out", str(tmp_path / "nope.jsonl"))
    assert result.returncode == 2
    assert "not found" in result.stderr

    result = _run(tmp_path, "backup", "--verify", "--keep", "2")
    assert result.returncode == 2
    assert "--verify" in result.stderr


def test_cli_backups_lists_newest_first_with_dates_and_sizes(tmp_path):
    store = tmp_path / "memory.jsonl"
    saved = _run(tmp_path, "remember", "keep this note")
    assert saved.returncode == 0, saved.stderr
    size = store.stat().st_size

    older = tmp_path / "backup-2000-01-02T120000.jsonl"
    newer = tmp_path / "backup-2000-01-01T120000.jsonl"
    for backup, day in [(older, 1), (newer, 2)]:
        result = _run(tmp_path, "backup")
        assert result.returncode == 0, result.stderr
        Path(result.stdout.strip().removeprefix("Backed up to ")).rename(backup)
        modified = datetime(2026, 12, day, 12, tzinfo=timezone.utc).timestamp()
        os.utime(backup, (modified, modified))
    (tmp_path / "backup-2026-12-03T120000.jsonl").mkdir()
    (tmp_path / "other.jsonl").touch()

    expected = [
        f"{newer.name}  2026-12-02 12:00:00 UTC  {size} bytes",
        f"{older.name}  2026-12-01 12:00:00 UTC  {size} bytes",
    ]
    result = _run(tmp_path, "backups")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected

    store.unlink()
    result = _run(tmp_path, "backups")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected


def test_cli_backups_equal_mtime_lists_newer_filename_first(tmp_path):
    # backup() copies with copy2, so two backups of an unchanged store share
    # one mtime; the later filename timestamp is the newer backup.
    earlier = tmp_path / "backup-2026-12-01T120000.jsonl"
    later = tmp_path / "backup-2026-12-02T120000.jsonl"
    modified = datetime(2026, 12, 1, 12, tzinfo=timezone.utc).timestamp()
    for backup in (earlier, later):
        backup.write_bytes(b"note\n")
        os.utime(backup, (modified, modified))

    result = _run(tmp_path, "backups")

    assert result.returncode == 0, result.stderr
    assert [line.split()[0] for line in result.stdout.splitlines()] == [
        later.name,
        earlier.name,
    ]


@pytest.mark.parametrize("store_name", ["memory.jsonl", "missing/memory.jsonl"])
def test_cli_backups_empty_listing(tmp_path, store_name):
    result = _run(tmp_path, "backups", store_path=tmp_path / store_name)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "No backups found."


@pytest.mark.parametrize("confirm", [False, True], ids=["preview", "confirmed"])
def test_cli_backups_clean_uses_mtime_and_requires_confirmation(tmp_path, confirm):
    store = tmp_path / "memory.jsonl"
    old = tmp_path / "backup-2026-12-06T120000.jsonl"
    recent = tmp_path / "backup-2026-01-01T120000.jsonl"
    now = datetime.now(timezone.utc)
    for path, age in [(store, 40), (old, 40), (recent, 2)]:
        path.touch()
        modified = (now - timedelta(days=age)).timestamp()
        os.utime(path, (modified, modified))

    flags = ("--yes",) if confirm else ()
    result = _run(tmp_path, "backups", "--clean", "--older-than", "30d", *flags)

    assert result.returncode == 0, result.stderr
    if confirm:
        assert result.stdout.strip() == "Deleted 1 backup."
    else:
        assert result.stdout.strip() == (
            "Would delete 1 backup older than 30 days. Re-run with --yes to delete."
        )
    assert old.exists() is (not confirm)
    assert recent.is_file()
    assert store.is_file()


def test_cli_backups_clean_keeps_live_store_with_backup_name(tmp_path):
    store = tmp_path / "backup-2026-10-01T120000.jsonl"
    backup = tmp_path / "backup-2026-10-02T120000.jsonl"
    content = b'{"id":"saved","text":"live memory"}\n'
    store.write_bytes(content)
    backup.write_bytes(content)
    modified = (datetime.now(timezone.utc) - timedelta(days=40)).timestamp()
    for path in (store, backup):
        os.utime(path, (modified, modified))

    result = _run(tmp_path, "backups", "--clean", "--older-than", "30d", "--yes", store_path=store)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Deleted 1 backup."
    assert not backup.exists()
    assert store.read_bytes() == content


def test_cli_backups_clean_reports_no_matches(tmp_path):
    backup = tmp_path / "backup-2026-12-06T120000.jsonl"
    backup.touch()
    modified = (datetime.now(timezone.utc) - timedelta(days=2)).timestamp()
    os.utime(backup, (modified, modified))

    result = _run(tmp_path, "backups", "--clean", "--older-than", "30d", "--yes")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "No backups older than 30 days."
    assert backup.is_file()


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (("--clean", "--older-than", "30"), "--older-than must be"),
        (("--clean", "--older-than", "1.5d"), "--older-than must be"),
        (("--clean", "--older-than", "30d\n"), "--older-than must be"),
        (("--clean",), "--clean requires --older-than"),
        (("--older-than", "30d"), "--older-than requires --clean"),
    ],
)
def test_cli_backups_rejects_invalid_options(tmp_path, flags, message):
    result = _run(tmp_path, "backups", *flags)

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith(f"error: {message}")


def test_cli_doctor_missing_store_reports_zero_and_exits_zero(tmp_path):
    result = _run(tmp_path, "doctor")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Checked 0 lines: 0 valid, 0 bad."
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_doctor_store_size(tmp_path):
    store = tmp_path / "memory.jsonl"
    for content, expected in (
        (None, "missing"),
        (b"", "0 B (empty)"),
        (b"x" * 1536, "1.5 KiB"),
    ):
        if content is not None:
            store.write_bytes(content)
        result = _run(tmp_path, "doctor", "--store-size")
        assert result.returncode == 0, result.stderr
        assert str(store) in result.stdout
        assert expected in result.stdout


def test_cli_doctor_valid_store_exits_zero(tmp_path):
    _run(tmp_path, "remember", "first note")
    _run(tmp_path, "remember", "second note")
    result = _run(tmp_path, "doctor")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Checked 2 lines: 2 valid, 0 bad."


def test_cli_doctor_reports_bad_line_and_exits_two(tmp_path):
    store = tmp_path / "memory.jsonl"
    store.write_text(
        '{"id": "aaaa0001", "text": "valid note"}\nnot json at all\n{"id": "aaaa0002"}\n',
        encoding="utf-8",
    )
    result = _run(tmp_path, "doctor")
    assert result.returncode == 2
    assert result.stdout.splitlines() == [
        "Checked 3 lines: 1 valid, 2 bad.",
        "Line 2: not valid JSON",
        "Line 3: missing text",
    ]


def _make_backup(tmp_path):
    """Save one note, back it up through the CLI, return (store, backup)."""
    store = tmp_path / "memory.jsonl"
    saved = _run(tmp_path, "remember", "old note", "--tags", "ops")
    assert saved.returncode == 0, saved.stderr
    result = _run(tmp_path, "backup")
    assert result.returncode == 0, result.stderr
    backup = Path(result.stdout.strip().removeprefix("Backed up to "))
    return store, backup


def test_cli_restore_happy_path_backs_up_current_store_first(tmp_path):
    store, backup = _make_backup(tmp_path)
    backup_content = backup.read_bytes()
    saved = _run(tmp_path, "remember", "newer note")
    assert saved.returncode == 0, saved.stderr
    current_content = store.read_bytes()

    result = _run(tmp_path, "restore", str(backup), "--yes")

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("Current store backed up to ")
    safety = Path(lines[0].removeprefix("Current store backed up to "))
    assert safety.parent == tmp_path
    assert safety != backup
    # The safety backup holds the pre-restore store, so the restore
    # can itself be undone, and the store now holds the backup exactly.
    assert safety.read_bytes() == current_content
    assert lines[1] == f"Restored 1 note from {backup}."
    assert store.read_bytes() == backup_content
    listed = _run(tmp_path, "list")
    assert [note["text"] for note in json.loads(listed.stdout)] == ["old note"]


def test_cli_restore_without_yes_previews_and_changes_nothing(tmp_path):
    store, backup = _make_backup(tmp_path)
    saved = _run(tmp_path, "remember", "newer note")
    assert saved.returncode == 0, saved.stderr
    current_content = store.read_bytes()
    backups_before = set(tmp_path.glob("backup-*.jsonl"))

    result = _run(tmp_path, "restore", str(backup), input_text="")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == (
        f"Would restore 1 note from {backup} to {store}. "
        "The current store would be backed up first. Re-run with --yes to restore."
    )
    assert store.read_bytes() == current_content
    assert set(tmp_path.glob("backup-*.jsonl")) == backups_before


class _RestoreTtyStdin(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize(
    ("answer", "restored"), [("y", True), ("yes", True), ("n", False), ("", False)]
)
def test_cli_restore_asks_for_confirmation_on_a_terminal(
    tmp_path, monkeypatch, capsys, answer, restored
):
    store, backup = _make_backup(tmp_path)
    backup_content = backup.read_bytes()
    saved = _run(tmp_path, "remember", "newer note")
    assert saved.returncode == 0, saved.stderr
    current_content = store.read_bytes()
    monkeypatch.setattr("sys.stdin", _RestoreTtyStdin())
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or answer)

    rc = main_mod.main(["--store", str(store), "restore", str(backup)])

    assert rc == 0
    assert len(prompts) == 1
    assert "backed up first" in prompts[0]
    assert "[y/N]" in prompts[0]
    out = capsys.readouterr().out
    if restored:
        assert f"Restored 1 note from {backup}." in out
        assert store.read_bytes() == backup_content
    else:
        assert out.strip() == "Restore cancelled."
        assert store.read_bytes() == current_content


@pytest.mark.parametrize(
    "content",
    [
        "not json at all\n",
        '{"id": "aaaa0001", "text": "valid note"}\n{"id": "aaaa0002"}\n',
        "[1, 2, 3]\n",
        '{"text": "no id"}\n',
    ],
    ids=["bad-json", "missing-text", "not-an-object", "missing-id"],
)
@pytest.mark.parametrize("flags", [(), ("--yes",)], ids=["preview", "confirmed"])
def test_cli_restore_refuses_corrupt_backup(tmp_path, content, flags):
    store = tmp_path / "memory.jsonl"
    saved = _run(tmp_path, "remember", "keep this note")
    assert saved.returncode == 0, saved.stderr
    current_content = store.read_bytes()
    corrupt = tmp_path / "backup-corrupt.jsonl"
    corrupt.write_text(content, encoding="utf-8")

    result = _run(tmp_path, "restore", str(corrupt), *flags)

    assert result.returncode == 2
    assert result.stdout == ""
    assert "backup file is corrupt" in result.stderr
    assert str(corrupt) in result.stderr
    assert store.read_bytes() == current_content
    # No safety backup is made for a restore that never runs.
    assert list(tmp_path.glob("backup-*.jsonl")) == [corrupt]


def test_cli_restore_refuses_non_utf8_backup(tmp_path):
    store = tmp_path / "memory.jsonl"
    saved = _run(tmp_path, "remember", "keep this note")
    assert saved.returncode == 0, saved.stderr
    current_content = store.read_bytes()
    corrupt = tmp_path / "backup-corrupt.jsonl"
    corrupt.write_bytes(b"\xff\xfe not utf-8\n")

    result = _run(tmp_path, "restore", str(corrupt), "--yes")

    assert result.returncode == 2
    assert "backup file is corrupt" in result.stderr
    assert "not valid UTF-8" in result.stderr
    assert store.read_bytes() == current_content


def test_cli_restore_missing_backup_fails(tmp_path):
    store = tmp_path / "memory.jsonl"
    saved = _run(tmp_path, "remember", "keep this note")
    assert saved.returncode == 0, saved.stderr
    current_content = store.read_bytes()
    missing = tmp_path / "backup-missing.jsonl"

    result = _run(tmp_path, "restore", str(missing), "--yes")

    assert result.returncode == 2
    assert result.stdout == ""
    assert f"backup file not found: {missing}" in result.stderr
    assert store.read_bytes() == current_content
    assert list(tmp_path.glob("backup-*.jsonl")) == []


def test_cli_restore_to_a_different_store_path(tmp_path):
    store, backup = _make_backup(tmp_path)
    backup_content = backup.read_bytes()
    current_content = store.read_bytes()
    other = tmp_path / "other" / "nested" / "memory.jsonl"

    result = _run(tmp_path, "restore", str(backup), "--yes", store_path=other)

    assert result.returncode == 0, result.stderr
    # No current store at the target, so no safety backup is needed.
    assert result.stdout.strip() == f"Restored 1 note from {backup}."
    assert other.read_bytes() == backup_content
    assert list(other.parent.glob("backup-*.jsonl")) == []
    assert store.read_bytes() == current_content


def test_cli_restore_refuses_to_restore_store_onto_itself(tmp_path):
    store, _backup = _make_backup(tmp_path)
    current_content = store.read_bytes()

    result = _run(tmp_path, "restore", str(store), "--yes")

    assert result.returncode == 2
    assert "refusing to restore it onto itself" in result.stderr
    assert store.read_bytes() == current_content


def _write_cli_records(store, records, trailing_newline=True):
    text = "".join(json.dumps(r) + "\n" for r in records)
    if not trailing_newline:
        text = text[:-1]
    store.write_text(text, encoding="utf-8", newline="\n")
    return text


def test_cli_doctor_fix_missing_newline(tmp_path):
    store = tmp_path / "memory.jsonl"
    before = _write_cli_records(
        store,
        [
            {"id": "aaaa0001", "text": "first note"},
            {"id": "aaaa0002", "text": "second note"},
        ],
        trailing_newline=False,
    )
    result = _run(tmp_path, "doctor", "--fix")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].startswith("Backed up to ")
    assert lines[0].endswith(".jsonl")
    assert lines[1] == "Fixed missing trailing newline"
    assert lines[2] == "Checked 2 lines: 2 valid, 0 bad."
    assert store.read_text(encoding="utf-8") == before + "\n"
    backups = list(tmp_path.glob("backup-*.jsonl"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == before


def test_cli_doctor_fix_duplicate_ids(tmp_path):
    store = tmp_path / "memory.jsonl"
    _write_cli_records(
        store,
        [
            {"id": "aaaa0001", "text": "first note"},
            {"id": "aaaa0001", "text": "second note"},
        ],
    )
    result = _run(tmp_path, "doctor", "--fix")
    assert result.returncode == 0, result.stderr
    assert "Fixed duplicate id aaaa0001 on line 2 " in result.stdout
    assert "Backed up to " in result.stdout
    records = [json.loads(line) for line in store.read_text(encoding="utf-8").splitlines()]
    assert records[0]["id"] == "aaaa0001"
    assert records[1]["id"] != "aaaa0001"
    assert [r["text"] for r in records] == ["first note", "second note"]
    assert _run(tmp_path, "doctor").returncode == 0


def test_cli_doctor_fix_timestamp_fallback_ordering(tmp_path):
    store = tmp_path / "memory.jsonl"
    _write_cli_records(
        store,
        [
            {
                "id": "aaaa0001",
                "text": "first note",
                "timestamp": "2026-11-29T11:30:00+00:00",
                "recorded_at": "2026-11-29T11:30:00+00:00",
            },
            {
                "id": "aaaa0002",
                "text": "second note",
                "timestamp": "not a date",
                "recorded_at": "2026-11-29T11:30:05+00:00",
            },
            {
                "id": "aaaa0003",
                "text": "third note",
                "timestamp": "2026-11-29T11:30:10+00:00",
                "recorded_at": "2026-11-29T11:30:10+00:00",
            },
        ],
    )
    result = _run(tmp_path, "doctor", "--fix")
    assert result.returncode == 0, result.stderr
    assert "Fixed unparseable timestamp on line 2 " in result.stdout
    records = [json.loads(line) for line in store.read_text(encoding="utf-8").splitlines()]
    assert records[1]["timestamp"] == "2026-11-29T11:30:01+00:00"
    assert records[1]["recorded_at"] == "2026-11-29T11:30:05+00:00"


def test_cli_doctor_fix_unfixable_reported_and_exits_two(tmp_path):
    store = tmp_path / "memory.jsonl"
    before = (
        '{"id": "aaaa0001", "text": "valid note"}\n'
        '{"id": "aaaa0002", "text": "second note"}\n'
        "not json at all"
    )
    store.write_text(before, encoding="utf-8", newline="\n")
    result = _run(tmp_path, "doctor", "--fix")
    assert result.returncode == 2
    assert result.stdout.splitlines() == [
        "Line 3: not valid JSON (cannot fix safely)",
        "Checked 3 lines: 2 valid, 1 bad.",
    ]
    assert "Backed up to " not in result.stdout
    assert "Fixed " not in result.stdout
    assert list(tmp_path.glob("backup-*.jsonl")) == []
    assert store.read_text(encoding="utf-8") == before


def test_cli_doctor_without_fix_changes_nothing(tmp_path):
    store = tmp_path / "memory.jsonl"
    before = (
        '{"id": "aaaa0001", "text": "first note"}\n'
        '{"id": "aaaa0001", "text": "second note"}\n'
        "not json at all"
    )
    store.write_text(before, encoding="utf-8", newline="\n")
    result = _run(tmp_path, "doctor")
    assert result.returncode == 2
    assert "Line 3: not valid JSON" in result.stdout
    assert list(tmp_path.glob("backup-*.jsonl")) == []
    assert store.read_text(encoding="utf-8") == before


def test_cli_doctor_fix_clean_store(tmp_path):
    _run(tmp_path, "remember", "first note")
    _run(tmp_path, "remember", "second note")
    result = _run(tmp_path, "doctor", "--fix")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Checked 2 lines: 2 valid, 0 bad.\n"
    assert list(tmp_path.glob("backup-*.jsonl")) == []


def test_cli_doctor_fix_encrypted_store_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("agent_memory.crypto.PBKDF2_ITERATIONS", 1000)
    store = tmp_path / "memory.jsonl"
    store_mod.append(store, "secret note")
    store_mod.encrypt_store(store, "correct horse battery staple")
    before = store.read_bytes()
    assert main_mod.main(["--store", str(store), "doctor", "--fix"]) == 2
    assert "encrypted" in capsys.readouterr().err
    assert store.read_bytes() == before
    assert list(tmp_path.glob("backup-*.jsonl")) == []


def test_cli_doctor_warns_on_future_and_empty_notes_and_exits_zero(tmp_path):
    # Explicit far-future and past dates, so the fixture cannot go stale.
    store = tmp_path / "memory.jsonl"
    _write_cli_records(
        store,
        [
            {
                "id": "aaaa0001",
                "text": "clean note",
                "timestamp": "2020-01-01T00:00:00+00:00",
                "recorded_at": "2020-01-01T00:00:00+00:00",
            },
            {
                "id": "aaaa0002",
                "text": "future note",
                "timestamp": "2999-01-01T00:00:00+00:00",
                "recorded_at": "2020-01-01T00:00:00+00:00",
            },
            {"id": "aaaa0003", "text": ""},
            {"id": "aaaa0004", "text": "   "},
        ],
    )
    result = _run(tmp_path, "doctor")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Checked 4 lines: 4 valid, 0 bad. 3 warnings.",
        "Warning: line 2: note aaaa0002 is future-dated (timestamp 2999-01-01T00:00:00+00:00)",
        "Warning: line 3: note aaaa0003 has empty text",
        "Warning: line 4: note aaaa0004 has empty text",
    ]


def test_cli_doctor_warnings_with_errors_still_exits_two(tmp_path):
    store = tmp_path / "memory.jsonl"
    store.write_text(
        '{"id": "aaaa0001", "text": "future note", '
        '"timestamp": "2999-01-01T00:00:00+00:00"}\n'
        "not json at all\n"
        '{"id": "aaaa0002"}\n',
        encoding="utf-8",
    )
    result = _run(tmp_path, "doctor")
    assert result.returncode == 2
    assert result.stdout.splitlines() == [
        "Checked 3 lines: 1 valid, 2 bad. 1 warning.",
        "Line 2: not valid JSON",
        "Line 3: missing text",
        "Warning: line 1: note aaaa0001 is future-dated (timestamp 2999-01-01T00:00:00+00:00)",
    ]


def test_cli_doctor_clean_store_reports_no_warnings(tmp_path):
    store = tmp_path / "memory.jsonl"
    _write_cli_records(
        store,
        [
            {
                "id": "aaaa0001",
                "text": "clean note",
                "timestamp": "2020-01-01T00:00:00+00:00",
                "recorded_at": "2020-01-01T00:00:00+00:00",
            }
        ],
    )
    result = _run(tmp_path, "doctor")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Checked 1 lines: 1 valid, 0 bad.\n"
    assert "Warning" not in result.stdout


def test_cli_doctor_fix_warns_but_changes_nothing_and_exits_zero(tmp_path):
    store = tmp_path / "memory.jsonl"
    before = _write_cli_records(
        store,
        [
            {
                "id": "aaaa0001",
                "text": "future note",
                "timestamp": "2999-01-01T00:00:00+00:00",
            },
            {"id": "aaaa0002", "text": ""},
        ],
    )
    result = _run(tmp_path, "doctor", "--fix")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Checked 2 lines: 2 valid, 0 bad. 2 warnings.",
        "Warning: line 1: note aaaa0001 is future-dated (timestamp 2999-01-01T00:00:00+00:00)",
        "Warning: line 2: note aaaa0002 has empty text",
    ]
    assert list(tmp_path.glob("backup-*.jsonl")) == []
    assert store.read_text(encoding="utf-8") == before


def test_cli_doctor_fix_repairs_and_still_warns_and_exits_zero(tmp_path):
    store = tmp_path / "memory.jsonl"
    _write_cli_records(
        store,
        [
            {
                "id": "aaaa0001",
                "text": "future note",
                "timestamp": "2999-01-01T00:00:00+00:00",
            }
        ],
        trailing_newline=False,
    )
    result = _run(tmp_path, "doctor", "--fix")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].startswith("Backed up to ")
    assert lines[1:] == [
        "Fixed missing trailing newline",
        "Checked 1 lines: 1 valid, 0 bad. 1 warning.",
        "Warning: line 1: note aaaa0001 is future-dated (timestamp 2999-01-01T00:00:00+00:00)",
    ]
    assert store.read_text(encoding="utf-8").endswith("\n")


def test_cli_init_force_without_yes_previews_and_clears_nothing(tmp_path):
    store = tmp_path / "memory.jsonl"
    _run(tmp_path, "init")
    _run(tmp_path, "remember", "first note")
    _run(tmp_path, "remember", "second note")
    content = store.read_bytes()

    result = _run(tmp_path, "init", "--force")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Would clear 2 notes. Re-run with --yes to clear."
    assert store.read_bytes() == content


def test_cli_init_force_yes_clears_store(tmp_path):
    store = tmp_path / "memory.jsonl"
    _run(tmp_path, "init")
    _run(tmp_path, "remember", "first note")
    _run(tmp_path, "remember", "second note")

    result = _run(tmp_path, "init", "--force", "--yes")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Cleared 2 notes."
    assert store.read_text(encoding="utf-8") == ""
    assert json.loads(_run(tmp_path, "list").stdout) == []


def test_cli_init_force_yes_empty_store_clears_zero(empty_store_dir):
    store = empty_store_dir / "memory.jsonl"

    result = _run(empty_store_dir, "init", "--force", "--yes")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Cleared 0 notes."
    assert store.is_file()
    assert store.read_text(encoding="utf-8") == ""


def test_cli_remember_recall_forget(tmp_path):
    r = _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    assert r.returncode == 0, r.stderr
    record = json.loads(r.stdout)
    assert record["text"] == "fixed login bug"

    r = _run(tmp_path, "recall", "login")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)[0]["id"] == record["id"]

    r = _run(tmp_path, "forget", record["id"])
    assert r.returncode == 0, r.stderr
    r = _run(tmp_path, "recall", "login")
    assert json.loads(r.stdout) == []


def test_cli_remember_duplicate_warns_but_still_saves(tmp_path):
    first = _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    assert first.returncode == 0, first.stderr
    record = json.loads(first.stdout)
    second = _run(tmp_path, "remember", "  Fixed Login Bug  ", "--tags", "bug")
    assert second.returncode == 0, second.stderr
    assert f"warning: duplicate of {record['id']}" in second.stderr
    assert record["recorded_at"] in second.stderr
    assert json.loads(_run(tmp_path, "count").stdout)["count"] == 2


def test_cli_remember_different_text_has_no_duplicate_warning(tmp_path):
    _run(tmp_path, "remember", "fixed login bug")
    r = _run(tmp_path, "remember", "fixed logout bug")
    assert r.returncode == 0, r.stderr
    assert "duplicate" not in r.stderr


def test_cli_remember_duplicate_older_than_24h_has_no_warning(tmp_path):
    r = _run(tmp_path, "remember", "fixed login bug")
    assert r.returncode == 0, r.stderr
    store_file = tmp_path / "memory.jsonl"
    record = json.loads(store_file.read_text(encoding="utf-8").strip())
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    record["recorded_at"] = old
    record["timestamp"] = old
    store_file.write_text(json.dumps(record) + "\n", encoding="utf-8")
    r = _run(tmp_path, "remember", "fixed login bug")
    assert r.returncode == 0, r.stderr
    assert "duplicate" not in r.stderr


def test_cli_remember_no_duplicate_check_skips_warning(tmp_path):
    _run(tmp_path, "remember", "fixed login bug")
    r = _run(tmp_path, "remember", "fixed login bug", "--no-duplicate-check")
    assert r.returncode == 0, r.stderr
    assert "duplicate" not in r.stderr
    assert json.loads(_run(tmp_path, "count").stdout)["count"] == 2


def test_cli_remember_empty_fails(tmp_path):
    r = _run(tmp_path, "remember", "   ")
    assert r.returncode == 2
    assert "empty" in r.stderr


def test_cli_remember_stdin_saves_piped_text(tmp_path):
    r = _run(tmp_path, "remember", "--stdin", "--tags", "bug", input_text="  fixed login bug\n")
    assert r.returncode == 0, r.stderr
    record = json.loads(r.stdout)
    assert record["text"] == "fixed login bug"
    assert record["tags"] == ["bug"]


def test_cli_remember_empty_stdin_fails(tmp_path):
    r = _run(tmp_path, "remember", "--stdin", input_text="   \n")
    assert r.returncode == 2
    assert "empty" in r.stderr


def test_cli_remember_stdin_with_text_fails(tmp_path):
    r = _run(tmp_path, "remember", "fixed login bug", "--stdin", input_text="piped text")
    assert r.returncode == 2
    assert "--stdin cannot be used with a text argument" in r.stderr


@pytest.mark.parametrize(
    ("template", "text", "expected_text", "expected_tags"),
    [
        (
            "decision",
            "use sqlite for the prototype",
            "Decision: use sqlite for the prototype\nContext:\nRationale:",
            ["decision"],
        ),
        (
            "bug",
            "login fails on empty password",
            "Bug: login fails on empty password\nSteps to reproduce:\nExpected:\nActual:",
            ["bug"],
        ),
        (
            "meeting",
            "weekly sync",
            "Meeting: weekly sync\nAttendees:\nDecisions:\nAction items:",
            ["meeting"],
        ),
    ],
)
def test_cli_remember_template_structures_text_and_applies_default_tags(
    tmp_path, template, text, expected_text, expected_tags
):
    r = _run(tmp_path, "remember", "--template", template, text)
    assert r.returncode == 0, r.stderr
    record = json.loads(r.stdout)
    assert record["text"] == expected_text
    assert record["tags"] == expected_tags


def test_cli_remember_template_tags_override_default_tags(tmp_path):
    r = _run(
        tmp_path,
        "remember",
        "--template",
        "decision",
        "use sqlite for the prototype",
        "--tags",
        "db,prototype",
    )
    assert r.returncode == 0, r.stderr
    record = json.loads(r.stdout)
    assert record["text"].startswith("Decision: use sqlite")
    assert record["tags"] == ["db", "prototype"]


def test_cli_remember_template_name_is_case_insensitive(tmp_path):
    r = _run(tmp_path, "remember", "--template", "Bug", "login fails")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["tags"] == ["bug"]


def test_cli_remember_template_list_shows_templates_and_saves_nothing(tmp_path):
    r = _run(tmp_path, "remember", "--template", "list")
    assert r.returncode == 0, r.stderr
    for name in ("decision", "bug", "meeting"):
        assert name in r.stdout
    assert "Decision: <text>" in r.stdout
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_remember_template_list_with_text_fails(tmp_path):
    r = _run(tmp_path, "remember", "--template", "list", "some text")
    assert r.returncode == 2
    assert "--template list" in r.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_remember_unknown_template_fails_listing_valid_names(tmp_path):
    r = _run(tmp_path, "remember", "--template", "diary", "dear diary")
    assert r.returncode == 2
    assert "unknown template 'diary'" in r.stderr
    for name in ("decision", "bug", "meeting"):
        assert name in r.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_remember_template_empty_text_fails(tmp_path):
    r = _run(tmp_path, "remember", "--template", "decision", "   ")
    assert r.returncode == 2
    assert "empty" in r.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_remember_from_file_saves_file_text(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_text("  fixed login bug\nsecond line\n", encoding="utf-8")
    r = _run(
        tmp_path,
        "remember",
        "--from-file",
        str(note),
        "--tags",
        "bug,auth",
        "--session",
        "auth",
        "--policy-key",
        "login.fix",
        "--scope",
        "mobile",
        input_text="",
    )
    assert r.returncode == 0, r.stderr
    record = json.loads(r.stdout)
    assert record["text"] == "fixed login bug\nsecond line"
    assert record["tags"] == ["auth", "bug"]
    assert record["session"] == "auth"
    assert record["policy_key"] == "login.fix"
    assert record["scope"] == "mobile"


def test_cli_remember_from_file_accepts_bom_and_crlf(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_bytes("café note\r\nsecond line\r\n".encode("utf-8-sig"))
    r = _run(tmp_path, "remember", "--from-file", str(note), input_text="")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["text"] == "café note\nsecond line"


def test_cli_remember_from_file_with_text_fails(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_text("from the file", encoding="utf-8")
    r = _run(tmp_path, "remember", "fixed login bug", "--from-file", str(note), input_text="")
    assert r.returncode == 2
    assert "--from-file cannot be used with a text argument" in r.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_remember_from_file_with_stdin_fails(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_text("from the file", encoding="utf-8")
    r = _run(tmp_path, "remember", "--stdin", "--from-file", str(note), input_text="")
    assert r.returncode == 2
    assert "--from-file cannot be used with --stdin" in r.stderr


def test_cli_remember_from_file_missing_fails(tmp_path):
    missing = tmp_path / "missing.txt"
    r = _run(tmp_path, "remember", "--from-file", str(missing), input_text="")
    assert r.returncode == 2
    assert "no such file" in r.stderr
    assert str(missing) in r.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_remember_from_file_empty_fails(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_text("   \n", encoding="utf-8")
    r = _run(tmp_path, "remember", "--from-file", str(note), input_text="")
    assert r.returncode == 2
    assert "--from-file file is empty" in r.stderr
    assert str(note) in r.stderr


def test_cli_remember_from_file_directory_fails(tmp_path):
    r = _run(tmp_path, "remember", "--from-file", str(tmp_path), input_text="")
    assert r.returncode == 2
    assert "cannot read" in r.stderr
    assert str(tmp_path) in r.stderr


def test_cli_remember_from_file_not_utf8_fails(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_bytes(b"\xff\xfe not utf-8")
    r = _run(tmp_path, "remember", "--from-file", str(note), input_text="")
    assert r.returncode == 2
    assert "cannot read" in r.stderr
    assert str(note) in r.stderr


def test_cli_forget_dry_run_leaves_record(tmp_path):
    r = _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    record = json.loads(r.stdout)
    store_file = tmp_path / "memory.jsonl"
    before = store_file.read_text(encoding="utf-8")
    r = _run(tmp_path, "forget", record["id"], "--dry-run")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == record
    assert store_file.read_text(encoding="utf-8") == before
    r = _run(tmp_path, "forget", record["id"])
    assert r.returncode == 0, r.stderr
    assert json.loads(_run(tmp_path, "recall", "login").stdout) == []


def test_cli_forget_dry_run_missing_id_fails(tmp_path):
    r = _run(tmp_path, "forget", "nope1234", "--dry-run")
    assert r.returncode == 2
    assert "no unique note with id 'nope1234'" in r.stderr


def test_cli_edit_text_keeps_id_and_timestamp(tmp_path):
    saved = _run(tmp_path, "remember", "fixed login bug", "--tags", "bug")
    assert saved.returncode == 0, saved.stderr
    record = json.loads(saved.stdout)
    r = _run(tmp_path, "edit", record["id"], "--text", "fixed login bug properly")
    assert r.returncode == 0, r.stderr
    updated = json.loads(r.stdout)
    assert updated["id"] == record["id"]
    assert updated["timestamp"] == record["timestamp"]
    assert updated["text"] == "fixed login bug properly"
    assert updated["tags"] == ["bug"]
    assert json.loads(_run(tmp_path, "show", record["id"]).stdout) == updated


def test_cli_edit_tags_by_unique_prefix(tmp_path):
    saved = _run(tmp_path, "remember", "fixed login bug", "--tags", "bug")
    assert saved.returncode == 0, saved.stderr
    record = json.loads(saved.stdout)
    r = _run(tmp_path, "edit", record["id"][:4], "--tags", "Auth, Fixed")
    assert r.returncode == 0, r.stderr
    updated = json.loads(r.stdout)
    assert updated["id"] == record["id"]
    assert updated["timestamp"] == record["timestamp"]
    assert updated["text"] == "fixed login bug"
    assert updated["tags"] == ["auth", "fixed"]


def test_cli_edit_unknown_id_fails(tmp_path):
    saved = _run(tmp_path, "remember", "fixed login bug")
    assert saved.returncode == 0, saved.stderr
    before = (tmp_path / "memory.jsonl").read_bytes()
    r = _run(tmp_path, "edit", "deadbeef", "--text", "new text")
    assert r.returncode == 2
    assert r.stdout == ""
    assert "no unique note with id 'deadbeef'" in r.stderr
    assert (tmp_path / "memory.jsonl").read_bytes() == before


def test_cli_edit_append_keeps_existing_text_and_metadata(tmp_path):
    saved = _run(tmp_path, "remember", "first line", "--session", "work", "--tags", "bug")
    note = json.loads(saved.stdout)
    result = _run(tmp_path, "edit", note["id"][:5], "--append", "more detail")
    assert result.returncode == 0, result.stderr
    updated = json.loads(result.stdout)
    assert updated["text"] == "first line\nmore detail"
    for key in ("id", "session", "timestamp", "tags"):
        assert updated[key] == note[key]
    assert updated["updated_at"]
    second = _run(tmp_path, "edit", note["id"], "--append", "done", "--tags", "Done,Work")
    assert second.returncode == 0, second.stderr
    shown = json.loads(_run(tmp_path, "show", note["id"]).stdout)
    assert shown == json.loads(second.stdout)
    assert shown["text"] == "first line\nmore detail\ndone"
    assert shown["tags"] == ["done", "work"]


def test_cli_edit_append_rejects_invalid_input_without_writing(tmp_path):
    note = json.loads(_run(tmp_path, "remember", "unchanged").stdout)
    path = tmp_path / "memory.jsonl"
    before = path.read_bytes()
    for args, message in [
        (["--append", ""], "empty"),
        (["--append", "  ", "--tags", "new"], "empty"),
        (["--append", "detail", "--text", "replacement"], "--text"),
    ]:
        result = _run(tmp_path, "edit", note["id"], *args)
        assert result.returncode == 2
        assert message in result.stderr
        assert path.read_bytes() == before


def test_edit_append_redacts_only_new_text_and_keeps_redaction_history(tmp_path):
    path = tmp_path / "memory.jsonl"
    note = {"id": "abcd1234", "text": "  first line  ", "redacted_secrets": ["github-token"]}
    path.write_text(json.dumps(note) + "\n", encoding="utf-8")
    updated = store_mod.update(path, note["id"], append_text="password=hunter2hunter2")
    assert updated["text"].startswith("  first line  \n")
    assert "hunter2hunter2" not in updated["text"]
    assert set(updated["redacted_secrets"]) == {"github-token", "credential-assignment"}


def test_cli_edit_remove_tag_drops_target_and_keeps_remaining(tmp_path):
    saved = _run(tmp_path, "remember", "track deploy", "--session", "ops", "--tags", "Bug,WIP,Auth")
    note = json.loads(saved.stdout)
    res = _run(tmp_path, "edit", note["id"][:5], "--remove-tag", " WIP ")
    assert res.returncode == 0, res.stderr
    updated = json.loads(res.stdout)
    assert updated["tags"] == ["auth", "bug"]
    assert updated["text"] == note["text"]
    assert updated["session"] == note["session"]
    assert updated["updated_at"]

    combined = _run(tmp_path, "edit", note["id"], "--append", "verified", "--remove-tag", "bug")
    assert combined.returncode == 0, combined.stderr
    shown = json.loads(_run(tmp_path, "show", note["id"]).stdout)
    assert shown["text"] == "track deploy\nverified"
    assert shown["tags"] == ["auth"]

    missing_tag = _run(tmp_path, "edit", note["id"], "--remove-tag", "nonexistent")
    assert missing_tag.returncode == 0, missing_tag.stderr
    assert json.loads(missing_tag.stdout)["tags"] == ["auth"]


def test_cli_edit_remove_tag_rejects_invalid_input_without_writing(tmp_path):
    note = json.loads(_run(tmp_path, "remember", "unchanged", "--tags", "bug,auth").stdout)
    path = tmp_path / "memory.jsonl"
    before = path.read_bytes()
    for args, message in [
        (["--remove-tag", ""], "empty"),
        (["--remove-tag", "   "], "empty"),
        (["--remove-tag", "bug", "--tags", "other"], "--tags"),
    ]:
        result = _run(tmp_path, "edit", note["id"], *args)
        assert result.returncode == 2
        assert message in result.stderr
        assert path.read_bytes() == before
    with pytest.raises(ValueError, match="empty"):
        store_mod.update(path, note["id"], remove_tag="   ")
    with pytest.raises(ValueError, match="combine"):
        store_mod.update(path, note["id"], tags=["other"], remove_tag="bug")


def test_cli_edit_add_tag_preserves_tags_and_normalizes_duplicates(tmp_path):
    note = json.loads(_run(tmp_path, "remember", "track deploy", "--tags", "auth").stdout)
    updated = _run(tmp_path, "edit", note["id"], "--add-tag", "  Bug  ")
    assert updated.returncode == 0, updated.stderr
    assert json.loads(updated.stdout)["tags"] == ["auth", "bug"]

    duplicate = _run(tmp_path, "edit", note["id"], "--add-tag", "BUG")
    assert duplicate.returncode == 0, duplicate.stderr
    assert json.loads(duplicate.stdout)["tags"] == ["auth", "bug"]

    path = tmp_path / "memory.jsonl"
    before = path.read_bytes()
    for args in (["--add-tag", " "], ["--add-tag", "release", "--tags", "other"]):
        invalid = _run(tmp_path, "edit", note["id"], *args)
        assert invalid.returncode == 2
        assert "--add-tag" in invalid.stderr or "add-tag must not be empty" in invalid.stderr
        assert path.read_bytes() == before


def test_cli_edit_requires_text_or_tags(tmp_path):
    saved = _run(tmp_path, "remember", "fixed login bug")
    assert saved.returncode == 0, saved.stderr
    record = json.loads(saved.stdout)
    r = _run(tmp_path, "edit", record["id"])
    assert r.returncode == 2
    assert "edit requires --text" in r.stderr
    assert "--add-tag" in r.stderr


def test_cli_edit_empty_text_fails(tmp_path):
    saved = _run(tmp_path, "remember", "fixed login bug")
    assert saved.returncode == 0, saved.stderr
    record = json.loads(saved.stdout)
    r = _run(tmp_path, "edit", record["id"], "--text", "   ")
    assert r.returncode == 2
    assert "empty" in r.stderr


def test_cli_remember_date_backdates_note(tmp_path):
    r = _run(tmp_path, "remember", "met the client", "--date", "2026-11-20T10:00:00+00:00")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["timestamp"] == "2026-11-20T10:00:00+00:00"
    r = _run(tmp_path, "list", "--days", "365")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert [note["text"] for note in out] == ["met the client"]
    assert out[0]["timestamp"] == "2026-11-20T10:00:00+00:00"


def test_cli_remember_invalid_date_fails(tmp_path):
    r = _run(tmp_path, "remember", "met the client", "--date", "not-a-date")
    assert r.returncode == 2
    assert "ISO 8601" in r.stderr


def test_cli_recall_limit_zero_fails(tmp_path):
    r = _run(tmp_path, "recall", "x", "--limit", "0")
    assert r.returncode == 2
    assert "--limit must be a positive integer" in r.stderr


def test_cli_list_limit_negative_fails(tmp_path):
    r = _run(tmp_path, "list", "--limit", "-1")
    assert r.returncode == 2
    assert "--limit must be a positive integer" in r.stderr


def test_cli_list_offset_pages_through_notes(tmp_path):
    now = datetime.now(timezone.utc)
    rows = [
        ("oldest", 5, ["bug"]),
        ("older", 4, ["bug"]),
        ("middle", 3, ["docs"]),
        ("newer", 2, ["bug"]),
        ("newest", 1, ["bug"]),
    ]
    notes = [
        {"text": text, "timestamp": (now - timedelta(days=age)).isoformat(), "tags": tags}
        for text, age, tags in rows
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )
    for args, expected in [
        (["--limit", "2"], ["newest", "newer"]),
        (["--limit", "2", "--offset", "2"], ["middle", "older"]),
        (["--limit", "2", "--offset", "4"], ["oldest"]),
        (["--offset", "0"], ["newest", "newer", "middle", "older", "oldest"]),
        (["--limit", "2", "--offset", "2", "--reverse"], ["older", "middle"]),
        (["--tag", "bug", "--limit", "2", "--offset", "2"], ["older", "oldest"]),
        (["--tags", "bug", "--limit", "1", "--offset", "1"], ["newer"]),
        (["--days", "3", "--limit", "1", "--offset", "1"], ["newer"]),
        (["--limit", "2", "--offset", "5"], []),
        (["--limit", "2", "--offset", "99", "--json"], []),
    ]:
        result = _run(tmp_path, "list", *args)
        assert result.returncode == 0, result.stderr
        assert [note["text"] for note in json.loads(result.stdout)] == expected


def test_cli_list_offset_negative_fails(tmp_path):
    r = _run(tmp_path, "list", "--offset", "-1")
    assert r.returncode == 2
    assert "--offset must be a non-negative integer" in r.stderr


def test_cli_recall_offset_pages_ranked_matches(tmp_path):
    for text in ("login once", "login login twice", "another login", "login again"):
        saved = _run(tmp_path, "remember", text)
        assert saved.returncode == 0, saved.stderr

    def page(*args):
        result = _run(tmp_path, "recall", "login", *args)
        assert result.returncode == 0, result.stderr
        return [r["id"] for r in json.loads(result.stdout)]

    full = page()
    assert len(full) == 4
    assert page("--limit", "2", "--offset", "0") == full[:2]
    assert page("--limit", "2", "--offset", "2") == full[2:]
    assert page("--offset", "4", "--json") == []
    recent = page("--sort", "recency")
    assert page("--sort", "recency", "--offset", "1", "--limit", "2") == recent[1:3]


def test_cli_recall_offset_before_graph_expansion(tmp_path):
    neighbor = json.loads(_run(tmp_path, "remember", "context").stdout)
    _run(tmp_path, "remember", "login one", "--date", "2026-01-01", "--link", neighbor["id"])
    _run(tmp_path, "remember", "login two", "--date", "2026-01-02")
    args = ("recall", "login", "--exact", "--min-score", "0.5", "--limit", "1", "--graph")

    first = _run(tmp_path, *args)
    assert [r["text"] for r in json.loads(first.stdout)] == ["login two"]
    second = _run(tmp_path, *args, "--offset", "1")
    assert [r["text"] for r in json.loads(second.stdout)] == ["login one", "context"]

    # A page can be empty even when earlier matches cleared the threshold.
    past = _run(tmp_path, *args, "--offset", "2")
    assert past.returncode == 0 and json.loads(past.stdout) == [] and not past.stderr


@pytest.mark.parametrize("bad", ["-1", "abc", "1.5"])
def test_cli_recall_offset_invalid(tmp_path, bad):
    result = _run(tmp_path, "recall", "login", "--offset", bad)
    assert result.returncode == 2
    if bad == "-1":
        assert "--offset must be a non-negative integer" in result.stderr
    else:
        assert "argument --offset:" in result.stderr and bad in result.stderr


@pytest.mark.parametrize("days", ["0", "-1"])
def test_cli_list_rejects_non_positive_days(tmp_path, days):
    result = _run(tmp_path, "list", "--days", days)
    assert result.returncode == 2
    assert result.stderr.strip() == "error: --days must be a positive integer"


@pytest.mark.parametrize("days", ["0", "-1"])
def test_cli_summary_rejects_non_positive_days(tmp_path, days):
    result = _run(tmp_path, "summary", "--days", days)
    assert result.returncode == 2
    assert result.stderr.strip() == "error: --days must be a positive integer"


def test_cli_recall_session_filter(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--session", "auth")
    _run(tmp_path, "remember", "fixed login bug", "--session", "billing")
    r = _run(tmp_path, "recall", "login", "--session", "auth")
    out = json.loads(r.stdout)
    assert len(out) == 1 and out[0]["session"] == "auth"


def test_cli_recall_sort_recency(tmp_path):
    _run(tmp_path, "remember", "login bug fixed")
    _run(tmp_path, "remember", "login page style")
    r = _run(tmp_path, "recall", "login bug", "--sort", "recency")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == [
        "login page style",
        "login bug fixed",
    ]
    r = _run(tmp_path, "recall", "login bug", "--sort", "score")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == [
        "login bug fixed",
        "login page style",
    ]
    # --sort relevance is the BM25 alias for the default score order.
    r = _run(tmp_path, "recall", "login bug", "--sort", "relevance")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == [
        "login bug fixed",
        "login page style",
    ]


def test_cli_recall_recency_ranks_newer_note_first(tmp_path):
    old_date = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    _run(tmp_path, "remember", "old login note", "--date", old_date)
    _run(tmp_path, "remember", "new login note")
    r = _run(tmp_path, "recall", "login")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == [
        "new login note",
        "old login note",
    ]
    r = _run(tmp_path, "recall", "login", "--sort", "recency")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == [
        "new login note",
        "old login note",
    ]


def test_cli_recall_sort_invalid_value_fails(tmp_path):
    r = _run(tmp_path, "recall", "login", "--sort", "oldest")
    assert r.returncode == 2
    assert "invalid choice" in r.stderr


@pytest.mark.parametrize("sort", ["score", "recency"])
def test_cli_recall_exact_combines_with_filters(tmp_path, sort):
    now = datetime.now(timezone.utc)
    rows = [
        ("Login Bug first", 5, "work", ["bug", "auth"]),
        ("LOGIN BUG second", 3, "work", ["bug", "auth"]),
        ("login bug before range", 10, "work", ["bug", "auth"]),
        ("login bug outside days", 8, "work", ["bug", "auth"]),
        ("login bug after range", 1, "work", ["bug", "auth"]),
        ("login bug other session", 3, "home", ["bug", "auth"]),
        ("login bug missing tag", 3, "work", ["auth"]),
        ("login bug missing tags", 3, "work", ["bug"]),
        ("bug in login flow", 3, "work", ["bug", "auth"]),
        ("unrelated text", 3, "work", ["bug", "auth", "login bug"]),
    ]
    notes = [
        {
            "text": text,
            "timestamp": (now - timedelta(days=age)).isoformat(),
            "session": session,
            "tags": tags,
        }
        for text, age, session, tags in rows
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )
    filters = [
        "--session",
        "work",
        "--tag",
        "bug",
        "--tags",
        "auth",
        "--days",
        "7",
        "--sort",
        sort,
        "--limit",
        "20",
        "--after",
        (now - timedelta(days=9)).date().isoformat(),
        "--before",
        (now - timedelta(days=2)).date().isoformat(),
    ]

    result = _run(tmp_path, "recall", "--exact", "login bug", *filters)
    assert result.returncode == 0, result.stderr
    assert [note["text"] for note in json.loads(result.stdout)] == [
        "LOGIN BUG second",
        "Login Bug first",
    ]


def test_cli_recall_fuzzy_matches_typo(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    _run(tmp_path, "remember", "login page style")
    r = _run(tmp_path, "recall", "--fuzzy", "logni bug")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == [
        "fixed login bug",
        "login page style",
    ]


def test_cli_recall_regex_matches_pattern(tmp_path):
    _run(tmp_path, "remember", "fixed bug #42 in login", "--tags", "bug")
    _run(tmp_path, "remember", "login page style")
    r = _run(tmp_path, "recall", "--regex", "bug #[0-9]+")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == ["fixed bug #42 in login"]


@pytest.mark.parametrize("sort", ["score", "recency"])
def test_cli_recall_fuzzy_combines_with_filters(tmp_path, sort):
    now = datetime.now(timezone.utc)
    rows = [
        ("Login Bug first", 5, "work", ["bug", "auth"]),
        ("LOGIN BUG second", 3, "work", ["bug", "auth"]),
        ("login bug before range", 10, "work", ["bug", "auth"]),
        ("login bug outside days", 8, "work", ["bug", "auth"]),
        ("login bug after range", 1, "work", ["bug", "auth"]),
        ("login bug other session", 3, "home", ["bug", "auth"]),
        ("login bug missing tag", 3, "work", ["auth"]),
        ("login bug missing tags", 3, "work", ["bug"]),
        ("bug in login flow", 3, "work", ["bug", "auth"]),
        ("unrelated text", 3, "work", ["bug", "auth", "login bug"]),
    ]
    notes = [
        {
            "text": text,
            "timestamp": (now - timedelta(days=age)).isoformat(),
            "session": session,
            "tags": tags,
        }
        for text, age, session, tags in rows
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )
    filters = [
        "--session",
        "work",
        "--tag",
        "bug",
        "--tags",
        "auth",
        "--days",
        "7",
        "--sort",
        sort,
        "--limit",
        "20",
        "--after",
        (now - timedelta(days=9)).date().isoformat(),
        "--before",
        (now - timedelta(days=2)).date().isoformat(),
    ]

    result = _run(tmp_path, "recall", "--fuzzy", "logni bug", *filters)
    assert result.returncode == 0, result.stderr
    # "unrelated text" still matches: its "login bug" tag fuzzy-matches both words.
    assert [note["text"] for note in json.loads(result.stdout)] == [
        "unrelated text",
        "bug in login flow",
        "LOGIN BUG second",
        "Login Bug first",
    ]


@pytest.mark.parametrize("sort", ["score", "recency"])
def test_cli_recall_regex_combines_with_filters(tmp_path, sort):
    now = datetime.now(timezone.utc)
    rows = [
        ("fixed bug #42 first", 5, "work", ["bug", "auth"]),
        ("fixed bug #7 second", 3, "work", ["bug", "auth"]),
        ("fixed bug #99 before range", 10, "work", ["bug", "auth"]),
        ("fixed bug #1 outside days", 8, "work", ["bug", "auth"]),
        ("fixed bug #3 after range", 1, "work", ["bug", "auth"]),
        ("fixed bug #5 other session", 3, "home", ["bug", "auth"]),
        ("fixed bug #8 missing tag", 3, "work", ["auth"]),
        ("fixed bug #9 missing tags", 3, "work", ["bug"]),
        ("bug without number", 3, "work", ["bug", "auth"]),
        ("unrelated text", 3, "work", ["bug", "auth"]),
    ]
    notes = [
        {
            "text": text,
            "timestamp": (now - timedelta(days=age)).isoformat(),
            "session": session,
            "tags": tags,
        }
        for text, age, session, tags in rows
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )
    filters = [
        "--session",
        "work",
        "--tag",
        "bug",
        "--tags",
        "auth",
        "--days",
        "7",
        "--sort",
        sort,
        "--limit",
        "20",
        "--after",
        (now - timedelta(days=9)).date().isoformat(),
        "--before",
        (now - timedelta(days=2)).date().isoformat(),
    ]

    result = _run(tmp_path, "recall", "--regex", "bug #[0-9]+", *filters)
    assert result.returncode == 0, result.stderr
    assert [note["text"] for note in json.loads(result.stdout)] == [
        "fixed bug #7 second",
        "fixed bug #42 first",
    ]


def test_cli_recall_invalid_regex_fails(tmp_path):
    _run(tmp_path, "remember", "fixed login bug")
    r = _run(tmp_path, "recall", "--regex", "bug [")
    assert r.returncode == 2
    assert "error: invalid regex 'bug [': unterminated character set" in r.stderr


@pytest.mark.parametrize("flags", [["--fuzzy", "--regex"], ["--exact", "--fuzzy"]])
def test_cli_recall_search_modes_conflict(tmp_path, flags):
    r = _run(tmp_path, "recall", *flags, "login")
    assert r.returncode == 2
    assert "not allowed with" in r.stderr


def test_cli_recall_tag_filter(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy")
    r = _run(tmp_path, "recall", "login", "--tag", "bug")
    out = json.loads(r.stdout)
    assert len(out) == 1 and "bug" in out[0]["tags"]


def test_cli_search_ranks_best_text_match_first(tmp_path):
    _run(tmp_path, "remember", "login page style")
    _run(tmp_path, "remember", "login bug fixed")
    _run(tmp_path, "remember", "database migration")
    r = _run(tmp_path, "search", "login bug")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == [
        "login bug fixed",
        "login page style",
    ]


def test_cli_search_regex_ranks_by_match_count(tmp_path):
    _run(tmp_path, "remember", "todo: fix the login flow", "--tags", "bug")
    _run(tmp_path, "remember", "FIXME and TODO both listed", "--tags", "bug")
    _run(tmp_path, "remember", "database migration", "--tags", "db")
    r = _run(tmp_path, "search", "TODO|FIXME", "--regex", "--tag", "bug", "--json")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == [
        "FIXME and TODO both listed",
        "todo: fix the login flow",
    ]


def test_cli_search_regex_invalid_pattern_exits_two(tmp_path):
    _run(tmp_path, "remember", "login bug")
    r = _run(tmp_path, "search", "[unclosed", "--regex")
    assert r.returncode == 2
    assert "invalid regex" in r.stderr


def test_cli_search_json_prints_single_line(tmp_path):
    best = _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    latest = _run(tmp_path, "remember", "login page")
    pretty = _run(tmp_path, "search", "login bug")
    compact = _run(tmp_path, "search", "login bug", "--json")
    assert pretty.returncode == 0, pretty.stderr
    assert compact.returncode == 0, compact.stderr
    assert len(pretty.stdout.splitlines()) > 1
    assert len(compact.stdout.splitlines()) == 1
    assert json.loads(compact.stdout) == json.loads(pretty.stdout)
    assert json.loads(compact.stdout) == [json.loads(best.stdout), json.loads(latest.stdout)]


def test_cli_search_session_tag_and_limit_filters(tmp_path):
    _run(tmp_path, "remember", "login bug in auth", "--session", "auth", "--tags", "bug")
    _run(tmp_path, "remember", "login bug in billing", "--session", "billing", "--tags", "bug")
    _run(tmp_path, "remember", "login page copy", "--session", "auth", "--tags", "copy")

    by_session = _run(tmp_path, "search", "login", "--session", "auth")
    assert by_session.returncode == 0, by_session.stderr
    assert [row["session"] for row in json.loads(by_session.stdout)] == ["auth", "auth"]

    by_tag = _run(tmp_path, "search", "login", "--tag", " Bug ")
    assert by_tag.returncode == 0, by_tag.stderr
    assert {row["text"] for row in json.loads(by_tag.stdout)} == {
        "login bug in auth",
        "login bug in billing",
    }

    combined = _run(
        tmp_path, "search", "login bug", "--session", "auth", "--tag", "bug", "--limit", "1"
    )
    assert combined.returncode == 0, combined.stderr
    assert [row["text"] for row in json.loads(combined.stdout)] == ["login bug in auth"]

    limited = _run(tmp_path, "search", "login", "--limit", "2")
    assert limited.returncode == 0, limited.stderr
    assert len(json.loads(limited.stdout)) == 2


@pytest.fixture
def fixed_utc_now(monkeypatch, tmp_path):
    instant = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz):
            assert tz == timezone.utc
            return instant

    monkeypatch.setenv("AGENT_MEMORY_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(main_mod.summary_mod, "datetime", FixedDatetime)
    monkeypatch.setattr(main_mod.search_mod, "datetime", FixedDatetime)
    return instant


def test_cli_search_days_keeps_cutoff_and_future_matches(tmp_path, fixed_utc_now, capsys):
    cutoff = fixed_utc_now - timedelta(days=7)
    rows = [
        ("early", cutoff - timedelta(microseconds=1), "login bug login bug login bug"),
        ("future", fixed_utc_now + timedelta(days=1), "login bug login bug"),
        ("later-today", fixed_utc_now + timedelta(microseconds=1), "login"),
        ("cutoff", cutoff, "login"),
        ("now", fixed_utc_now, "login bug"),
    ]
    store = tmp_path / "memory.jsonl"
    notes = [
        {"id": name, "timestamp": stamp.isoformat(), "text": text} for name, stamp, text in rows
    ]
    store.write_text("".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8")

    def ids(*args):
        assert main_mod.main(["--store", str(store), *args, "--days", "7", "--json"]) == 0
        return [note["id"] for note in json.loads(capsys.readouterr().out)]

    expected = {"cutoff", "now", "later-today", "future"}
    assert set(ids("list")) == expected
    assert set(ids("recall", "login")) == expected
    assert ids("search", "login bug") == ["future", "now", "cutoff", "later-today"]
    assert ids("search", "login bug", "--limit", "1") == ["future"]
    assert ids("search", "login bug", "--before", "2026-11-08") == ["now", "cutoff", "later-today"]
    assert ids("search", "login bug", "--before", "2026-11-08", "--limit", "1") == ["now"]


def test_cli_search_date_filters_before_ranking_and_limit(tmp_path, fixed_utc_now, capsys):
    now = fixed_utc_now
    rows = [
        ("login bug login bug", 8, "work", "auth"),
        ("login bug fixed", 6, "work", "auth"),
        ("bug at login", 5, "work", "auth"),
        ("login bug elsewhere", 4, "home", "auth"),
        ("login bug docs", 4, "work", "docs"),
        ("login page", 3, "work", "auth"),
        ("login bug again", 1, "work", "auth"),
    ]
    notes = [
        {
            "text": text,
            "timestamp": (now - timedelta(days=age)).isoformat(),
            "session": session,
            "tags": [tag],
        }
        for text, age, session, tag in rows
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )

    search = ["--store", str(tmp_path / "memory.jsonl"), "search"]
    assert main_mod.main([*search, "login", "--days", "7"]) == 0
    assert json.loads(capsys.readouterr().out) == list(reversed(notes[1:]))

    args = [
        *search,
        "login bug",
        "--days",
        "7",
        "--before",
        (now - timedelta(days=2)).date().isoformat(),
        "--session",
        "work",
        "--tag",
        "Auth",
        "--limit",
        "2",
        "--json",
    ]
    assert main_mod.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert [row["text"] for row in result] == ["login bug fixed", "bug at login"]
    assert main_mod.main([*args, "--offset", "1"]) == 0
    page = json.loads(capsys.readouterr().out)
    assert [row["text"] for row in page] == ["bug at login", "login page"]


def test_cli_search_offset_pages_regex_matches(tmp_path):
    for text in ["fix fix fix", "fix", "fix fix"]:
        _run(tmp_path, "remember", text)
    args = ["search", "fix", "--regex", "--limit", "1"]
    second = _run(tmp_path, *args, "--offset", "1", "--json")
    assert second.returncode == 0, second.stderr
    assert [row["text"] for row in json.loads(second.stdout)] == ["fix fix"]

    end = _run(tmp_path, *args, "--offset", "3")
    assert end.returncode == 0, end.stderr
    assert json.loads(end.stdout) == []


@pytest.mark.parametrize("offset", ["-1", "1.5"])
def test_cli_search_rejects_invalid_offset(tmp_path, offset):
    result = _run(tmp_path, "search", "login", "--offset", offset)
    assert result.returncode == 2
    assert "--offset" in result.stderr


@pytest.mark.parametrize("days", ["0", "-1"])
def test_cli_search_rejects_non_positive_days(tmp_path, days):
    result = _run(tmp_path, "search", "login", "--days", days)
    assert result.returncode == 2
    assert result.stderr.strip() == "error: --days must be a positive integer"


def test_cli_search_no_match_is_clear_message_exit_zero(tmp_path):
    _run(tmp_path, "remember", "fixed login bug")
    r = _run(tmp_path, "search", "zzz")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "No notes found matching 'zzz'."
    assert r.stderr == ""


def test_cli_search_no_match_json_is_empty_array(tmp_path):
    _run(tmp_path, "remember", "fixed login bug")
    r = _run(tmp_path, "search", "zzz", "--json")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "[]"
    assert json.loads(r.stdout) == []


def test_cli_search_empty_store_is_clear_message_exit_zero(empty_store_dir):
    r = _run(empty_store_dir, "search", "login")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "No notes found matching 'login'."


@pytest.mark.parametrize("limit", ["0", "-1"])
def test_cli_search_rejects_non_positive_limit(tmp_path, limit):
    r = _run(tmp_path, "search", "login", "--limit", limit)
    assert r.returncode == 2
    assert "--limit must be a positive integer" in r.stderr


def test_cli_search_rejects_blank_query(tmp_path):
    r = _run(tmp_path, "search", "  ")
    assert r.returncode == 2
    assert "search query must not be empty" in r.stderr


def test_cli_remember_normalizes_tags(tmp_path):
    saved = _run(tmp_path, "remember", "fixed login bug", "--tags", " Bug , AUTH ,bug, , ")
    assert saved.returncode == 0, saved.stderr
    assert json.loads(saved.stdout)["tags"] == ["auth", "bug"]
    listed = _run(tmp_path, "list")
    assert listed.returncode == 0, listed.stderr
    assert json.loads(listed.stdout)[0]["tags"] == ["auth", "bug"]


def test_cli_tag_filter_matches_legacy_mixed_case_tags(tmp_path):
    store = tmp_path / "memory.jsonl"
    note = {
        "id": "a1b2c3d4",
        "timestamp": "2026-11-29T11:30:00+00:00",
        "recorded_at": "2026-11-29T11:30:00+00:00",
        "session": "default",
        "text": "old login bug",
        "tags": ["Bug", " Auth "],
    }
    store.write_text(json.dumps(note) + "\n", encoding="utf-8")
    recalled = _run(tmp_path, "recall", "login", "--tag", " Bug ")
    assert recalled.returncode == 0, recalled.stderr
    out = json.loads(recalled.stdout)
    assert [row["text"] for row in out] == ["old login bug"]
    assert out[0]["tags"] == ["auth", "bug"]
    counted = _run(tmp_path, "tags")
    assert counted.returncode == 0, counted.stderr
    assert json.loads(counted.stdout) == {"auth": 1, "bug": 1}


def test_cli_list_tags_requires_all_tags(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy,auth")
    _run(tmp_path, "remember", "fixed logout bug", "--tags", "bug")
    r = _run(tmp_path, "list", "--tags", "bug,auth")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == ["fixed login bug"]
    r = _run(tmp_path, "list", "--tags", "Bug, AUTH ")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == ["fixed login bug"]


def test_cli_recall_tags_requires_all_tags(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy,auth")
    r = _run(tmp_path, "recall", "login", "--tags", "bug,auth")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == ["fixed login bug"]


@pytest.mark.parametrize("days", ["0", "-1"])
def test_cli_recall_rejects_non_positive_days(tmp_path, days):
    result = _run(tmp_path, "recall", "login", "--days", days)
    assert result.returncode == 2
    assert result.stderr.strip() == "error: --days must be a positive integer"


def test_cli_recall_before_after_date_filters(tmp_path):
    notes = [
        {
            "id": "aaaa0001",
            "timestamp": "2026-11-01T09:00:00+00:00",
            "session": "work",
            "text": "login on first",
            "tags": ["auth"],
        },
        {
            "id": "aaaa0002",
            "timestamp": "2026-11-15T09:00:00+00:00",
            "session": "work",
            "text": "login mid month",
            "tags": ["auth"],
        },
        {
            "id": "aaaa0003",
            "timestamp": "2026-11-30T09:00:00+00:00",
            "session": "work",
            "text": "login end of month",
            "tags": ["auth"],
        },
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(n) + "\n" for n in notes), encoding="utf-8"
    )
    r = _run(tmp_path, "recall", "login", "--after", "2026-11-01", "--before", "2026-11-30")
    assert r.returncode == 0, r.stderr
    assert {n["id"] for n in json.loads(r.stdout)} == {"aaaa0001", "aaaa0002", "aaaa0003"}
    r = _run(tmp_path, "recall", "login", "--after", "2026-11-15")
    assert {n["id"] for n in json.loads(r.stdout)} == {"aaaa0002", "aaaa0003"}
    r = _run(tmp_path, "recall", "login", "--before", "2026-11-15")
    assert {n["id"] for n in json.loads(r.stdout)} == {"aaaa0001", "aaaa0002"}


def test_cli_recall_invalid_date_fails(tmp_path):
    r = _run(tmp_path, "recall", "login", "--after", "15-11-2026")
    assert r.returncode == 2
    assert "--after must be a YYYY-MM-DD date" in r.stderr


def test_cli_recall_days_keeps_filters_and_ranking(tmp_path):
    now = datetime.now(timezone.utc)
    rows = [
        ("old login token", 20, "work", ["auth"]),
        ("login token", 5, "work", ["auth"]),
        ("login first", 4, "work", ["auth"]),
        ("login token elsewhere", 3, "home", ["auth"]),
        ("login token unrelated tag", 2, "work", ["docs"]),
        ("login newest", 1, "work", ["auth"]),
    ]
    notes = [
        {
            "text": text,
            "timestamp": (now - timedelta(days=age)).isoformat(),
            "session": session,
            "tags": tags,
        }
        for text, age, session, tags in rows
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )

    result = _run(
        tmp_path, "recall", "login token", "--days", "7", "--session", "work", "--tag", "auth"
    )
    assert result.returncode == 0, result.stderr
    assert [r["text"] for r in json.loads(result.stdout)] == [
        "login token",
        "login newest",
        "login first",
    ]


def test_cli_export_csv(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    out = tmp_path / "out.csv"
    r = _run(tmp_path, "export", "--out", str(out))
    assert r.returncode == 0
    rows = out.read_text().strip().splitlines()
    assert rows[0] == "id,timestamp,session,text,tags"
    assert "fixed login bug" in rows[1] and "auth;bug" in rows[1]


def test_cli_export_jsonl(tmp_path):
    expected = []
    for text in ("first\nsecond line", "another note"):
        result = _run(tmp_path, "remember", text, "--tags", "a,b", "--session", "work")
        expected.append(json.loads(result.stdout))
    _run(tmp_path, "remember", "personal note", "--session", "home")
    out = tmp_path / "work.jsonl"
    result = _run(tmp_path, "export", "--format", "jsonl", "--session", "work", "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] == expected


def test_cli_export_json(tmp_path):
    expected = []
    for text in ("first\nsecond line", "another note"):
        result = _run(tmp_path, "remember", text, "--tags", "a,b", "--session", "work")
        expected.append(json.loads(result.stdout))
    _run(tmp_path, "remember", "personal note", "--session", "home")
    out = tmp_path / "work.json"
    result = _run(tmp_path, "export", "--format", "json", "--session", "work", "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert json.loads(out.read_text(encoding="utf-8")) == expected


def test_cli_export_txt_preserves_text_and_order(tmp_path):
    notes = ["café\nsecond line", "next note\n\nsecond paragraph"]
    for note in notes:
        saved = _run(tmp_path, "remember", note, "--session", "work", "--tags", "review")
        assert saved.returncode == 0, saved.stderr

    result = _run(tmp_path, "export", "--format", "txt")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "\n\n".join(notes) + "\n"


def test_cli_export_txt_filtered_file_and_import(tmp_path):
    for text, session in [("one\ntwo", "work"), ("omit", "home"), ("three", "work")]:
        saved = _run(tmp_path, "remember", text, "--session", session)
        assert saved.returncode == 0, saved.stderr

    path = tmp_path / "notes.txt"
    result = _run(tmp_path, "export", "--format", "txt", "--session", "work", "--out", str(path))
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert path.read_text(encoding="utf-8") == "one\ntwo\n\nthree\n"

    target = tmp_path / "copy.jsonl"
    restored = _run(tmp_path, "import", str(path), "--format", "txt", store_path=target)
    assert restored.returncode == 0, restored.stderr
    assert [note["text"] for note in store_mod.load_all(target)] == ["one\ntwo", "three"]


def test_cli_export_txt_empty(tmp_path):
    result = _run(tmp_path, "export", "--format", "txt")
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_cli_export_rejects_unknown_format(tmp_path):
    result = _run(tmp_path, "export", "--format", "unknown")
    assert result.returncode == 2
    assert "invalid choice" in result.stderr and "txt" in result.stderr


def test_cli_export_markdown_contains_note_metadata_and_text(tmp_path):
    saved = _run(
        tmp_path, "remember", "first line\nsecond line", "--session", "work", "--tags", "bug,auth"
    )
    assert saved.returncode == 0, saved.stderr
    note = json.loads(saved.stdout)
    result = _run(tmp_path, "export", "--format", "markdown")
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        f"## Note {note['id']}\n\n"
        f"- Timestamp: {note['timestamp']}\n"
        "- Session: work\n"
        "- Tags: auth, bug\n\n"
        "first line\nsecond line\n\n"
    )


def test_cli_export_markdown_filters_and_out(tmp_path):
    for text, session, tags, date in [
        ("include me", "work", "bug,auth", "2026-12-10"),
        ("wrong tag", "work", "docs", "2026-12-10"),
        ("wrong session", "home", "bug,auth", "2026-12-10"),
        ("too old", "work", "bug,auth", "2026-11-01"),
    ]:
        saved = _run(
            tmp_path, "remember", text, "--session", session, "--tags", tags, "--date", date
        )
        assert saved.returncode == 0, saved.stderr
    out = tmp_path / "notes.md"
    result = _run(
        tmp_path,
        "export",
        "--format",
        "markdown",
        "--session",
        "work",
        "--tag",
        "bug",
        "--tags",
        "auth,bug",
        "--after",
        "2026-12-01",
        "--before",
        "2026-12-31",
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    content = out.read_text(encoding="utf-8")
    assert "include me" in content
    assert all(other not in content for other in ("wrong tag", "wrong session", "too old"))


def test_cli_export_markdown_empty_result(tmp_path):
    result = _run(tmp_path, "export", "--format", "markdown")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "No notes to export.\n"


@pytest.mark.parametrize("fmt", ["csv", "jsonl", "json"])
@pytest.mark.parametrize(
    "filters, expected",
    [
        ([], ["recent work bug", "recent home bug", "recent work idea"]),
        (["--session", "work", "--tag", "bug"], ["recent work bug"]),
    ],
)
def test_cli_export_days(tmp_path, fmt, filters, expected):
    now = datetime.now(timezone.utc)
    for age, session, tag, note in [
        (31, "work", "bug", "old work bug"),
        (29, "work", "bug", "recent work bug"),
        (2, "home", "bug", "recent home bug"),
        (1, "work", "idea", "recent work idea"),
    ]:
        written = _run(
            tmp_path,
            "remember",
            note,
            "--session",
            session,
            "--tags",
            tag,
            "--date",
            (now - timedelta(days=age)).isoformat(),
        )
        assert written.returncode == 0, written.stderr

    result = _run(tmp_path, "export", "--days", "30", "--format", fmt, *filters)
    assert result.returncode == 0, result.stderr
    if fmt == "csv":
        records = list(csv.DictReader(result.stdout.splitlines()))
    elif fmt == "jsonl":
        records = [json.loads(line) for line in result.stdout.splitlines()]
    else:
        records = json.loads(result.stdout)
    assert [r["text"] for r in records] == expected
    if not filters:
        listed = _run(tmp_path, "list", "--days", "30", "--reverse")
        assert listed.returncode == 0, listed.stderr
        assert [r["text"] for r in json.loads(listed.stdout)] == expected


@pytest.mark.parametrize("fmt", ["csv", "jsonl", "json"])
@pytest.mark.parametrize(
    "filters, expected",
    [
        (["--after", "2026-11-01", "--before", "2026-11-30"], ["lower", "upper"]),
        (["--after", "2026-11-15"], ["upper", "after"]),
        (["--before", "2026-11-15"], ["before", "lower"]),
        (["--after", "2026-12-01", "--before", "2026-11-01"], []),
        (["--after", "2026-11-01", "--before", "2026-11-30", "--tag", "bug"], ["lower"]),
    ],
)
def test_cli_export_date_filters_use_inclusive_utc_days(tmp_path, fmt, filters, expected):
    notes = [
        {
            "id": record_id,
            "text": record_id,
            "timestamp": timestamp,
            "session": session,
            "tags": tags,
        }
        for record_id, timestamp, session, tags in [
            ("before", "2026-11-01T00:30:00+01:00", "work", ["bug"]),
            ("lower", "2026-10-31T23:30:00-01:00", "work", ["bug"]),
            ("upper", "2026-12-01T00:30:00+01:00", "home", ["idea"]),
            ("after", "2026-11-30T23:30:00-01:00", "work", ["bug"]),
        ]
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )

    result = _run(tmp_path, "export", "--format", fmt, *filters)
    assert result.returncode == 0, result.stderr
    if fmt == "csv":
        records = list(csv.DictReader(result.stdout.splitlines()))
    elif fmt == "jsonl":
        records = [json.loads(line) for line in result.stdout.splitlines()]
    else:
        records = json.loads(result.stdout)
    assert [r["text"] for r in records] == expected


@pytest.mark.parametrize("fmt", ["csv", "jsonl", "json"])
def test_cli_export_date_filters_combine_with_session_days_and_tag(tmp_path, fmt):
    now = datetime.now(timezone.utc)
    for age, session, tag, note in [
        (40, "work", "bug", "old work bug"),
        (20, "work", "bug", "in range work bug"),
        (10, "home", "bug", "in range home bug"),
        (5, "work", "idea", "in range work idea"),
    ]:
        written = _run(
            tmp_path,
            "remember",
            note,
            "--session",
            session,
            "--tags",
            tag,
            "--date",
            (now - timedelta(days=age)).isoformat(),
        )
        assert written.returncode == 0, written.stderr

    result = _run(
        tmp_path,
        "export",
        "--after",
        (now - timedelta(days=30)).date().isoformat(),
        "--before",
        (now - timedelta(days=7)).date().isoformat(),
        "--days",
        "30",
        "--session",
        "work",
        "--tag",
        "bug",
        "--format",
        fmt,
    )
    assert result.returncode == 0, result.stderr
    if fmt == "csv":
        records = list(csv.DictReader(result.stdout.splitlines()))
    elif fmt == "jsonl":
        records = [json.loads(line) for line in result.stdout.splitlines()]
    else:
        records = json.loads(result.stdout)
    assert [r["text"] for r in records] == ["in range work bug"]


@pytest.mark.parametrize("flag", ["--after", "--before"])
@pytest.mark.parametrize("value", ["banana", "2026-02-30"])
def test_cli_export_invalid_date_fails(tmp_path, flag, value):
    out = tmp_path / "notes.csv"
    out.write_text("keep this", encoding="utf-8")
    result = _run(tmp_path, "export", flag, value, "--out", str(out))
    assert result.returncode == 2
    assert f"{flag} must be a YYYY-MM-DD date" in result.stderr
    assert out.read_text(encoding="utf-8") == "keep this"


@pytest.mark.parametrize("days", ["0", "-1"])
def test_cli_export_days_rejects_nonpositive_values(tmp_path, days):
    out = tmp_path / "notes.json"
    out.write_text("keep this", encoding="utf-8")
    result = _run(tmp_path, "export", "--days", days, "--out", str(out))
    assert result.returncode == 2
    assert result.stderr.strip() == "error: --days must be a positive integer"
    assert out.read_text(encoding="utf-8") == "keep this"


def test_cli_export_xml_preserves_note_content(tmp_path):
    note = {
        "id": "a1",
        "timestamp": "2026-12-20T09:00:00+00:00",
        "session": "R&D",
        "title": "A < B",
        "text": "café 中文 📌\r\n</text><note/>\t& ]]>",
        "tags": ["a&b", "one,two"],
    }
    store_mod.write_all(tmp_path / "memory.jsonl", [note, {"id": "b2", "text": "plain"}])
    result = _run(tmp_path, "export", "--format", "xml", extra_env={"PYTHONIOENCODING": "ascii"})
    assert result.returncode == 0, result.stderr
    root = ET.fromstring(result.stdout)
    assert root.tag == "notes"
    first, second = root.findall("note")
    for field in ("id", "timestamp", "session", "title", "text"):
        assert first.findtext(field) == note[field]
    assert [tag.text for tag in first.findall("tags/tag")] == note["tags"]
    assert second.findtext("id") == "b2"
    assert second.find("title") is None
    assert second.find("tags") is not None
    assert second.findall("tags/tag") == []


def test_cli_export_xml_filters_before_sort_and_limit(tmp_path):
    for text, tag in [("apple", "skip"), ("pear", "keep"), ("banana", "keep")]:
        assert _run(tmp_path, "remember", text, "--tags", tag).returncode == 0
    out = tmp_path / "notes.xml"
    args = ("export", "--format", "xml", "--tag", "keep", "--sort", "title", "--limit", "1")
    result = _run(tmp_path, *args, "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert [node.text for node in ET.parse(out).findall("note/text")] == ["banana"]


def test_cli_export_xml_empty_store(tmp_path):
    result = _run(tmp_path, "export", "--format", "xml")
    assert result.returncode == 0, result.stderr
    root = ET.fromstring(result.stdout)
    assert root.tag == "notes"
    assert len(root) == 0


@pytest.mark.parametrize("bad_char", ["\0", "\ufffe"])
def test_cli_export_xml_rejects_invalid_characters_before_writing(tmp_path, bad_char):
    store_mod.write_all(tmp_path / "memory.jsonl", [{"id": "a1", "text": f"a{bad_char}b"}])
    out = tmp_path / "notes.xml"
    out.write_text("keep me", encoding="utf-8")
    result = _run(tmp_path, "export", "--format", "xml", "--out", str(out))
    assert result.returncode == 2
    assert "XML 1.0" in result.stderr
    assert result.stdout == ""
    assert out.read_text(encoding="utf-8") == "keep me"


@pytest.mark.parametrize("tags", [None, "one,two"])
def test_cli_export_xml_rejects_malformed_tags(tmp_path, tags):
    store_mod.write_all(tmp_path / "memory.jsonl", [{"id": "a1", "text": "test", "tags": tags}])
    result = _run(tmp_path, "export", "--format", "xml")
    assert result.returncode == 2
    assert "tags must be a list" in result.stderr
    assert result.stdout == ""


def test_cli_export_unknown_format(tmp_path):
    result = _run(tmp_path, "export", "--format", "unknown")
    assert result.returncode == 2
    assert "invalid choice" in result.stderr


def test_cli_export_tag_filter(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy,auth")
    out = tmp_path / "bugs.csv"
    r = _run(tmp_path, "export", "--tag", "bug", "--out", str(out))
    assert r.returncode == 0, r.stderr
    rows = out.read_text().strip().splitlines()
    assert len(rows) == 2
    assert "fixed login bug" in rows[1]
    out = tmp_path / "bugs.jsonl"
    r = _run(tmp_path, "export", "--format", "jsonl", "--tag", "Bug", "--out", str(out))
    assert r.returncode == 0, r.stderr
    assert [json.loads(line)["text"] for line in out.read_text().splitlines()] == [
        "fixed login bug",
    ]


def test_cli_export_columns_subset(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth", "--session", "work")
    out = tmp_path / "slim.csv"
    r = _run(tmp_path, "export", "--columns", "text,tags", "--out", str(out))
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(out.read_text(encoding="utf-8").splitlines()))
    assert rows[0] == ["text", "tags"]
    assert rows[1] == ["fixed login bug", "auth;bug"]


def test_cli_export_columns_reordered(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth", "--session", "work")
    out = tmp_path / "reordered.csv"
    r = _run(tmp_path, "export", "--columns", "tags,text,id", "--out", str(out))
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(out.read_text(encoding="utf-8").splitlines()))
    assert rows[0] == ["tags", "text", "id"]
    assert rows[1][0] == "auth;bug"
    assert rows[1][1] == "fixed login bug"
    assert rows[1][2]


def test_cli_export_columns_repeated_written_once(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    out = tmp_path / "deduped.csv"
    r = _run(tmp_path, "export", "--columns", "text,text,id", "--out", str(out))
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(out.read_text(encoding="utf-8").splitlines()))
    assert rows[0] == ["text", "id"]
    assert rows[1][0] == "fixed login bug"


def test_cli_export_columns_unknown(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    result = _run(tmp_path, "export", "--columns", "text,note")
    assert result.returncode == 2
    assert "unknown export column 'note'" in result.stderr
    assert "valid columns: id, timestamp, session, text, tags" in result.stderr


@pytest.mark.parametrize("fmt", ["jsonl", "json"])
def test_cli_export_columns_rejects_non_csv_format(tmp_path, fmt):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    result = _run(tmp_path, "export", "--columns", "text", "--format", fmt)
    assert result.returncode == 2
    assert "--columns only works with --format csv" in result.stderr


def test_cli_export_tags_filter(tmp_path):
    now = datetime.now(timezone.utc)
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy,auth")
    _run(tmp_path, "remember", "auth outage", "--tags", "auth,outage", "--session", "ops")
    _run(
        tmp_path,
        "remember",
        "old auth bug",
        "--tags",
        "bug,auth",
        "--date",
        (now - timedelta(days=40)).isoformat(),
    )
    out = tmp_path / "exported.jsonl"

    # --tags alone: only notes having both tags, case-insensitive.
    r = _run(tmp_path, "export", "--format", "jsonl", "--tags", "Bug,Auth", "--out", str(out))
    assert r.returncode == 0, r.stderr
    assert [json.loads(line)["text"] for line in out.read_text().splitlines()] == [
        "fixed login bug",
        "old auth bug",
    ]

    # --tags combined with --session.
    r = _run(
        tmp_path,
        "export",
        "--format",
        "jsonl",
        "--tags",
        "auth",
        "--session",
        "ops",
        "--out",
        str(out),
    )
    assert r.returncode == 0, r.stderr
    assert [json.loads(line)["text"] for line in out.read_text().splitlines()] == ["auth outage"]

    # --tags combined with --tag: a note must match both.
    r = _run(
        tmp_path,
        "export",
        "--format",
        "jsonl",
        "--tags",
        "bug,auth",
        "--tag",
        "copy",
        "--out",
        str(out),
    )
    assert r.returncode == 0, r.stderr
    assert out.read_text().strip() == ""

    # --tags combined with --days.
    r = _run(
        tmp_path,
        "export",
        "--format",
        "jsonl",
        "--tags",
        "bug,auth",
        "--days",
        "30",
        "--out",
        str(out),
    )
    assert r.returncode == 0, r.stderr
    assert [json.loads(line)["text"] for line in out.read_text().splitlines()] == [
        "fixed login bug",
    ]


def test_cli_summary_counts(tmp_path):
    _run(tmp_path, "remember", "a", "--tags", "bug")
    _run(tmp_path, "remember", "b", "--tags", "bug")
    r = _run(tmp_path, "summary", "--days", "7")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["total"] == 2
    assert out["by_tag"] == {"bug": 2}


def test_cli_summary_session_filter(tmp_path):
    _run(tmp_path, "remember", "a", "--tags", "bug", "--session", "work")
    _run(tmp_path, "remember", "b", "--tags", "bug", "--session", "work")
    _run(tmp_path, "remember", "c", "--tags", "copy", "--session", "home")
    r = _run(tmp_path, "summary", "--session", "work", "--days", "7")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["total"] == 2
    assert out["by_tag"] == {"bug": 2}
    assert out["by_session"] == {"work": 2}
    assert [note["text"] for note in out["latest"]] == ["b", "a"]
    r = _run(tmp_path, "summary", "--days", "7")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["total"] == 3
    assert out["by_session"] == {"work": 2, "home": 1}


def test_cli_summary_top_limits_tag_and_session_lists(tmp_path):
    _run(tmp_path, "remember", "a", "--tags", "bug,auth", "--session", "work")
    _run(tmp_path, "remember", "b", "--tags", "bug", "--session", "work")
    _run(tmp_path, "remember", "c", "--tags", "copy", "--session", "home")
    _run(tmp_path, "remember", "d", "--tags", "docs", "--session", "other")
    r = _run(tmp_path, "summary", "--top", "2")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert list(out["by_tag"].items()) == [("bug", 2), ("auth", 1)]
    assert list(out["by_session"].items()) == [("work", 2), ("home", 1)]


def test_cli_summary_top_zero_fails(tmp_path):
    r = _run(tmp_path, "summary", "--top", "0")
    assert r.returncode == 2
    assert "--top must be a positive integer" in r.stderr


def test_cli_summary_format_markdown(tmp_path):
    _run(tmp_path, "remember", "a", "--tags", "bug", "--session", "work")
    _run(tmp_path, "remember", "b", "--tags", "bug", "--session", "work")
    _run(tmp_path, "remember", "c", "--tags", "copy", "--session", "home")
    r = _run(tmp_path, "summary", "--days", "7", "--format", "markdown")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("# Summary (last 7 days)\n")
    assert "Total: 3" in r.stdout
    assert "## By tag\n\n- bug: 2\n- copy: 1" in r.stdout
    assert "## By session\n\n- work: 2\n- home: 1" in r.stdout
    assert "## Latest" in r.stdout
    assert "(work) b [bug]" in r.stdout
    assert "(home) c [copy]" in r.stdout
    with pytest.raises(json.JSONDecodeError):
        json.loads(r.stdout)


def test_cli_summary_format_markdown_empty_store(empty_store_dir):
    r = _run(empty_store_dir, "summary", "--format", "markdown")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("# Summary (last 7 days)\n")
    assert "Total: 0" in r.stdout
    assert "## By tag\n\n- none" in r.stdout


def test_cli_summary_format_csv_preserves_counts_and_quotes_names(tmp_path):
    _run(tmp_path, "remember", "a", "--session", "ops,review", "--tags", "bug")
    _run(tmp_path, "remember", "b", "--session", "other", "--tags", "release")
    output = tmp_path / "reports" / "summary.csv"
    result = _run(
        tmp_path, "summary", "--session", "ops,review", "--format", "csv", "--out", str(output)
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text(encoding="utf-8") == result.stdout
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert {"section": "total", "name": "total", "count": "1"} in rows
    assert {"section": "by_session", "name": "ops,review", "count": "1"} in rows
    assert {"section": "by_tag", "name": "bug", "count": "1"} in rows
    assert any(row["section"] == "by_day" and row["count"] == "1" for row in rows)

    for flag in ("--smart", "--json"):
        invalid = _run(tmp_path, "summary", "--format", "csv", flag)
        assert invalid.returncode == 2 and "cannot be combined" in invalid.stderr
        assert invalid.stdout == ""


def test_cli_summary_format_invalid(tmp_path):
    r = _run(tmp_path, "summary", "--format", "xml")
    assert r.returncode == 2
    assert "invalid choice" in r.stderr


def test_cli_summary_default_stays_json(tmp_path):
    _run(tmp_path, "remember", "a", "--tags", "bug")
    r = _run(tmp_path, "summary")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["total"] == 1
    assert out["by_tag"] == {"bug": 1}


def test_cli_list_reverse_with_filters_and_limit(tmp_path):
    now = datetime.now(timezone.utc)
    rows = [
        ("too old", 8, "work", ["bug"]),
        ("outside limit", 5, "work", ["bug"]),
        ("older match", 4, "work", ["bug"]),
        ("another session", 3, "home", ["bug"]),
        ("another tag", 2, "work", ["docs"]),
        ("newest match", 1, "work", ["bug"]),
    ]
    notes = [
        {
            "text": text,
            "timestamp": (now - timedelta(days=age)).isoformat(),
            "session": session,
            "tags": tags,
        }
        for text, age, session, tags in rows
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )
    filters = ["--session", "work", "--tag", "bug", "--days", "7"]
    for extra, expected in [
        (["--limit", "2"], ["newest match", "older match"]),
        (["--reverse", "--limit", "2"], ["older match", "newest match"]),
        (["--reverse"], ["outside limit", "older match", "newest match"]),
    ]:
        result = _run(tmp_path, "list", *filters, *extra)
        assert result.returncode == 0, result.stderr
        assert [note["text"] for note in json.loads(result.stdout)] == expected


def test_cli_list_days(tmp_path):
    now = datetime.now(timezone.utc)
    notes = [
        {"text": text, "timestamp": (now - timedelta(days=age)).isoformat()}
        for text, age in [("first", 2), ("second", 1), ("old", 20)]
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )
    for args, expected in [
        ([], ["old", "second", "first"]),
        (["--days", "7"], ["second", "first"]),
        (["--days", "7", "--limit", "1"], ["second"]),
    ]:
        result = _run(tmp_path, "list", *args)
        assert result.returncode == 0, result.stderr
        assert [note["text"] for note in json.loads(result.stdout)] == expected


@pytest.mark.parametrize("command", [("list",), ("search", "note", "--json")])
@pytest.mark.parametrize(
    "args, expected",
    [
        ([], ["after", "upper", "lower", "before"]),
        (["--after", "2026-11-01", "--before", "2026-11-30"], ["upper", "lower"]),
        (["--after", "2026-11-01"], ["after", "upper", "lower"]),
        (["--before", "2026-11-30"], ["upper", "lower", "before"]),
        (["--after", "2026-12-01", "--before", "2026-11-01"], []),
    ],
)
def test_cli_list_and_search_date_filters_use_inclusive_utc_days(tmp_path, command, args, expected):
    notes = [
        {"id": record_id, "text": f"note {record_id}", "timestamp": timestamp}
        for record_id, timestamp in [
            ("before", "2026-11-01T00:30:00+01:00"),
            ("lower", "2026-10-31T23:30:00-01:00"),
            ("upper", "2026-12-01T00:30:00+01:00"),
            ("after", "2026-11-30T23:30:00-01:00"),
        ]
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )

    result = _run(tmp_path, *command, *args)
    assert result.returncode == 0, result.stderr
    assert [note["id"] for note in json.loads(result.stdout)] == expected


@pytest.mark.parametrize("command", [("list",), ("search", "note")])
@pytest.mark.parametrize("flag", ["--after", "--before"])
@pytest.mark.parametrize("value", ["banana", "2026-02-30"])
def test_cli_list_and_search_invalid_date_fails(tmp_path, command, flag, value):
    result = _run(tmp_path, *command, flag, value)
    assert result.returncode == 2
    assert f"{flag} must be a YYYY-MM-DD date" in result.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_list_date_filters_combine_before_limit_and_reverse(tmp_path):
    now = datetime.now(timezone.utc)
    rows = [
        ("before date range", 10, "work", ["bug", "auth"]),
        ("outside days", 8, "work", ["bug", "auth"]),
        ("outside limit", 6, "work", ["bug", "auth"]),
        ("older match", 5, "work", ["bug", "auth"]),
        ("another session", 4, "home", ["bug", "auth"]),
        ("missing auth", 4, "work", ["bug"]),
        ("missing bug", 3, "work", ["auth"]),
        ("newest match", 3, "work", ["bug", "auth"]),
        ("after date range", 1, "work", ["bug", "auth"]),
    ]
    notes = [
        {
            "text": text,
            "timestamp": (now - timedelta(days=age)).isoformat(),
            "session": session,
            "tags": tags,
        }
        for text, age, session, tags in rows
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )
    filters = [
        "--after",
        (now - timedelta(days=9)).date().isoformat(),
        "--before",
        (now - timedelta(days=2)).date().isoformat(),
        "--session",
        "work",
        "--tag",
        "bug",
        "--tags",
        "bug,auth",
        "--days",
        "7",
        "--limit",
        "2",
    ]
    for extra, expected in [
        ([], ["newest match", "older match"]),
        (["--reverse"], ["older match", "newest match"]),
    ]:
        result = _run(tmp_path, "list", *filters, *extra)
        assert result.returncode == 0, result.stderr
        assert [note["text"] for note in json.loads(result.stdout)] == expected


def test_cli_sessions_lists_most_populated_first(tmp_path):
    for note, session in [("one note", "billing"), ("first task", "auth"), ("second task", "auth")]:
        saved = _run(tmp_path, "remember", note, "--session", session)
        assert saved.returncode == 0, saved.stderr

    result = _run(tmp_path, "sessions")
    assert result.returncode == 0, result.stderr
    assert list(json.loads(result.stdout).items()) == [("auth", 2), ("billing", 1)]


def test_cli_sessions_empty_store(empty_store_dir):
    result = _run(empty_store_dir, "sessions")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {}


def test_cli_sessions_sort_options_and_default(tmp_path):
    for note, session in [
        ("first zeta note", "zeta"),
        ("first alpha note", "alpha"),
        ("first mid note", "mid"),
        ("second mid note", "mid"),
    ]:
        saved = _run(tmp_path, "remember", note, "--session", session)
        assert saved.returncode == 0, saved.stderr

    default_res = _run(tmp_path, "sessions")
    assert default_res.returncode == 0, default_res.stderr
    assert list(json.loads(default_res.stdout).items()) == [
        ("mid", 2),
        ("zeta", 1),
        ("alpha", 1),
    ]

    count_res = _run(tmp_path, "sessions", "--sort", "count")
    assert count_res.returncode == 0, count_res.stderr
    assert list(json.loads(count_res.stdout).items()) == [
        ("mid", 2),
        ("alpha", 1),
        ("zeta", 1),
    ]

    name_res = _run(tmp_path, "sessions", "--sort", "name")
    assert name_res.returncode == 0, name_res.stderr
    assert list(json.loads(name_res.stdout).items()) == [
        ("alpha", 1),
        ("mid", 2),
        ("zeta", 1),
    ]


def test_cli_sessions_json_preserves_counts_and_sort_order(tmp_path):
    for note, session in [("one", "zeta"), ("two", "zeta"), ("three", "alpha")]:
        saved = _run(tmp_path, "remember", note, "--session", session)
        assert saved.returncode == 0, saved.stderr

    default = _run(tmp_path, "sessions")
    compact = _run(tmp_path, "sessions", "--json")
    assert compact.returncode == 0, compact.stderr
    assert len(default.stdout.splitlines()) > 1
    assert len(compact.stdout.splitlines()) == 1
    assert json.loads(compact.stdout) == json.loads(default.stdout) == {"zeta": 2, "alpha": 1}

    by_name = _run(tmp_path, "sessions", "--json", "--sort", "name")
    assert by_name.returncode == 0, by_name.stderr
    assert list(json.loads(by_name.stdout).items()) == [("alpha", 1), ("zeta", 2)]


def test_cli_sessions_json_empty_store(empty_store_dir):
    result = _run(empty_store_dir, "sessions", "--json")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "{}"


@pytest.mark.parametrize("command", [("prune", "--empty"), ("rename", "old", "new")])
def test_cli_sessions_json_is_for_listing_only(tmp_path, command):
    result = _run(tmp_path, "sessions", "--json", *command)
    assert result.returncode == 2
    assert "--json" in result.stderr


def test_cli_sessions_sort_invalid_choice_fails(tmp_path):
    result = _run(tmp_path, "sessions", "--sort", "bogus")
    assert result.returncode == 2
    assert "invalid choice" in result.stderr


def _seed_prune_store(tmp_path):
    """Store with a stale, a fresh and a mixed-age session; returns its path."""
    now = datetime.now(timezone.utc)
    rows = [
        ("old1", "spike-auth", 60),
        ("old2", "spike-auth", 45),
        ("new1", "auth", 1),
        ("mix1", "mixed", 90),
        ("mix2", "mixed", 2),
    ]
    store = tmp_path / "memory.jsonl"
    store.write_text(
        "".join(
            json.dumps(
                {
                    "id": record_id,
                    "timestamp": (now - timedelta(days=age)).isoformat(),
                    "session": session,
                    "text": f"note {record_id}",
                    "tags": [],
                }
            )
            + "\n"
            for record_id, session, age in rows
        ),
        encoding="utf-8",
    )
    return store


def _prune_env(tmp_path, session=None):
    config = tmp_path / "config.json"
    if session is not None:
        config.write_text(json.dumps({"session": session}), encoding="utf-8")
    return {"AGENT_MEMORY_CONFIG": str(config)}


def test_cli_sessions_prune_dry_run_lists_and_changes_nothing(tmp_path):
    store = _seed_prune_store(tmp_path)
    before = store.read_bytes()
    result = _run(
        tmp_path,
        "sessions",
        "prune",
        "--older-than",
        "30d",
        "--dry-run",
        extra_env=_prune_env(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ("Would delete 1 session: spike-auth (last note 45 days ago).")
    assert store.read_bytes() == before


def test_cli_sessions_prune_requires_yes_confirmation(tmp_path):
    store = _seed_prune_store(tmp_path)
    before = store.read_bytes()
    preview = _run(
        tmp_path, "sessions", "prune", "--older-than", "30d", extra_env=_prune_env(tmp_path)
    )
    assert preview.returncode == 0, preview.stderr
    assert "Would delete 1 session: spike-auth" in preview.stdout
    assert "Re-run with --yes to delete." in preview.stdout
    assert store.read_bytes() == before

    deleted = _run(
        tmp_path,
        "sessions",
        "prune",
        "--older-than",
        "30d",
        "--yes",
        extra_env=_prune_env(tmp_path),
    )
    assert deleted.returncode == 0, deleted.stderr
    assert deleted.stdout.strip() == "Deleted 1 session: spike-auth."
    remaining = [json.loads(line) for line in store.read_text(encoding="utf-8").splitlines()]
    assert [r["id"] for r in remaining] == ["new1", "mix1", "mix2"]


def test_cli_sessions_prune_empty_keeps_sessions_with_notes(tmp_path):
    store = _seed_prune_store(tmp_path)
    before = store.read_bytes()
    result = _run(tmp_path, "sessions", "prune", "--empty", "--yes", extra_env=_prune_env(tmp_path))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "No sessions to prune."
    assert store.read_bytes() == before


def test_cli_sessions_prune_never_prunes_current_session(tmp_path):
    store = _seed_prune_store(tmp_path)
    result = _run(
        tmp_path,
        "sessions",
        "prune",
        "--older-than",
        "30d",
        "--yes",
        extra_env=_prune_env(tmp_path, session="spike-auth"),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ("No sessions to prune. Kept current session 'spike-auth'.")
    assert "spike-auth" in store.read_text(encoding="utf-8")


def test_cli_sessions_prune_empty_current_session_is_kept(tmp_path):
    _seed_prune_store(tmp_path)
    result = _run(
        tmp_path,
        "sessions",
        "prune",
        "--empty",
        "--dry-run",
        extra_env=_prune_env(tmp_path, session="brand-new"),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ("No sessions to prune. Kept current session 'brand-new'.")


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        ((), "sessions prune requires --older-than Nd or --empty"),
        (("--older-than", "30"), "--older-than must be a number of days"),
        (("--older-than", "1.5d"), "--older-than must be a number of days"),
        (("--older-than", "0d"), "--older-than must be at least 1d"),
        (("--older-than", "30d", "--empty"), "not allowed with"),
    ],
)
def test_cli_sessions_prune_rejects_invalid_options(tmp_path, flags, message):
    _seed_prune_store(tmp_path)
    result = _run(tmp_path, "sessions", "prune", *flags, extra_env=_prune_env(tmp_path))
    assert result.returncode == 2
    assert message in result.stderr


def test_cli_tags_lists_most_used_first(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy,auth")
    _run(tmp_path, "remember", "fixed logout bug", "--tags", "bug")
    result = _run(tmp_path, "tags")
    assert result.returncode == 0, result.stderr
    assert list(json.loads(result.stdout).items()) == [
        ("auth", 2),
        ("bug", 2),
        ("copy", 1),
    ]


def test_cli_tags_empty_store(empty_store_dir):
    result = _run(empty_store_dir, "tags")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {}

    compact_empty = _run(empty_store_dir, "tags", "--json")
    assert compact_empty.returncode == 0, compact_empty.stderr
    assert compact_empty.stdout.strip() == "{}"


def test_cli_tags_json_prints_single_line_json(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth", "--session", "work")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy,auth", "--session", "work")

    pretty = _run(tmp_path, "tags", "--session", "work", "--sort", "count")
    compact = _run(tmp_path, "tags", "--session", "work", "--sort", "count", "--json")
    assert pretty.returncode == 0, pretty.stderr
    assert compact.returncode == 0, compact.stderr
    assert len(pretty.stdout.splitlines()) > 1
    assert len(compact.stdout.splitlines()) == 1
    assert (
        json.loads(compact.stdout) == json.loads(pretty.stdout) == {"auth": 2, "bug": 1, "copy": 1}
    )


def test_cli_tags_session_filter(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth", "--session", "work")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy", "--session", "home")
    result = _run(tmp_path, "tags", "--session", "work")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"auth": 1, "bug": 1}


def test_cli_tags_sort_options_and_default(tmp_path):
    _run(tmp_path, "remember", "note 1", "--tags", "zeta", "--session", "work")
    _run(tmp_path, "remember", "note 2", "--tags", "alpha", "--session", "work")
    _run(tmp_path, "remember", "note 3", "--tags", "mid", "--session", "work")
    _run(tmp_path, "remember", "note 4", "--tags", "mid", "--session", "work")
    _run(tmp_path, "remember", "other", "--tags", "other", "--session", "home")

    default_res = _run(tmp_path, "tags", "--session", "work")
    assert default_res.returncode == 0, default_res.stderr
    assert list(json.loads(default_res.stdout).items()) == [
        ("mid", 2),
        ("zeta", 1),
        ("alpha", 1),
    ]

    count_res = _run(tmp_path, "tags", "--session", "work", "--sort", "count")
    assert count_res.returncode == 0, count_res.stderr
    assert list(json.loads(count_res.stdout).items()) == [
        ("mid", 2),
        ("alpha", 1),
        ("zeta", 1),
    ]

    name_res = _run(tmp_path, "tags", "--session", "work", "--sort", "name")
    assert name_res.returncode == 0, name_res.stderr
    assert list(json.loads(name_res.stdout).items()) == [
        ("alpha", 1),
        ("mid", 2),
        ("zeta", 1),
    ]

    for options, full in [
        ([], default_res),
        (["--sort", "count"], count_res),
        (["--sort", "name"], name_res),
    ]:
        limited = _run(tmp_path, "tags", "--session", "work", *options, "--limit", "2", "--json")
        assert limited.returncode == 0, limited.stderr
        assert len(limited.stdout.splitlines()) == 1
        assert list(json.loads(limited.stdout).items()) == list(json.loads(full.stdout).items())[:2]


def test_cli_tags_min_count_filters_within_session_before_limit(tmp_path):
    _run(tmp_path, "remember", "first", "--tags", "alpha,beta,gamma", "--session", "work")
    _run(tmp_path, "remember", "second", "--tags", "beta,gamma", "--session", "work")
    _run(tmp_path, "remember", "third", "--tags", "gamma", "--session", "work")
    _run(tmp_path, "remember", "elsewhere", "--tags", "alpha", "--session", "home")

    args = ("tags", "--session", "work", "--min-count", "2")
    result = _run(tmp_path, *args)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"gamma": 3, "beta": 2}

    limited = _run(tmp_path, *args, "--sort", "name", "--limit", "1", "--json")
    assert limited.returncode == 0, limited.stderr
    assert json.loads(limited.stdout) == {"beta": 2}

    empty = _run(tmp_path, "tags", "--min-count", "4")
    assert empty.returncode == 0, empty.stderr
    assert json.loads(empty.stdout) == {}


@pytest.mark.parametrize("option", ["--limit", "--min-count"])
@pytest.mark.parametrize(
    "value, message",
    [("0", "positive integer"), ("-1", "positive integer"), ("many", "invalid int value")],
)
def test_cli_tags_rejects_invalid_counts(tmp_path, option, value, message):
    result = _run(tmp_path, "tags", option, value)
    assert result.returncode == 2
    assert option in result.stderr
    assert message in result.stderr


def test_cli_tags_sort_invalid_choice_fails(tmp_path):
    result = _run(tmp_path, "tags", "--sort", "bogus")
    assert result.returncode == 2
    assert "invalid choice" in result.stderr


def test_cli_forget_before_preview_and_delete(tmp_path):
    notes = [
        {
            "id": "old00001",
            "timestamp": "2025-12-31T23:59:00+00:00",
            "session": "default",
            "text": "old note",
            "tags": [],
        },
        {
            "id": "cut00002",
            "timestamp": "2026-01-01T12:00:00+00:00",
            "session": "default",
            "text": "cutoff note",
            "tags": [],
        },
        {
            "id": "new00003",
            "timestamp": "2026-02-01T09:00:00+00:00",
            "session": "default",
            "text": "new note",
            "tags": [],
        },
    ]
    store_file = tmp_path / "memory.jsonl"
    store_file.write_text("".join(json.dumps(n) + "\n" for n in notes), encoding="utf-8")

    preview = _run(tmp_path, "forget", "--before", "2026-01-01")
    assert preview.returncode == 0, preview.stderr
    assert "Would delete 2 notes dated on or before 2026-01-01" in preview.stdout
    assert "--yes" in preview.stdout
    # Preview must not delete anything
    listed = json.loads(_run(tmp_path, "list").stdout)
    assert len(listed) == 3

    deleted = _run(tmp_path, "forget", "--before", "2026-01-01", "--yes")
    assert deleted.returncode == 0, deleted.stderr
    assert "Deleted 2 notes." in deleted.stdout
    remaining = json.loads(_run(tmp_path, "list").stdout)
    assert [n["id"] for n in remaining] == ["new00003"]


def test_cli_forget_before_validation_errors(tmp_path):
    bad_date = _run(tmp_path, "forget", "--before", "banana")
    assert bad_date.returncode == 2
    assert "--before must be a YYYY-MM-DD date" in bad_date.stderr

    both = _run(tmp_path, "forget", "abc12345", "--before", "2026-01-01")
    assert both.returncode == 2
    assert "one target at a time" in both.stderr

    missing = _run(tmp_path, "forget")
    assert missing.returncode == 2


def test_cli_forget_session_preview_and_delete(tmp_path):
    notes = [
        {
            "id": "old00001",
            "timestamp": "2026-01-01T09:00:00+00:00",
            "session": "old",
            "text": "first old note",
            "tags": [],
        },
        {
            "id": "old00002",
            "timestamp": "2026-01-02T09:00:00+00:00",
            "session": "old",
            "text": "second old note",
            "tags": [],
        },
        {
            "id": "new00003",
            "timestamp": "2026-02-01T09:00:00+00:00",
            "session": "current",
            "text": "current note",
            "tags": [],
        },
    ]
    store_file = tmp_path / "memory.jsonl"
    store_file.write_text("".join(json.dumps(n) + "\n" for n in notes), encoding="utf-8")

    preview = _run(tmp_path, "forget", "--session", "old")
    assert preview.returncode == 0, preview.stderr
    assert "Would delete 2 notes in session 'old'" in preview.stdout
    assert "--yes" in preview.stdout
    # Preview must not delete anything
    listed = json.loads(_run(tmp_path, "list").stdout)
    assert len(listed) == 3

    deleted = _run(tmp_path, "forget", "--session", "old", "--yes")
    assert deleted.returncode == 0, deleted.stderr
    assert "Deleted 2 notes." in deleted.stdout
    remaining = json.loads(_run(tmp_path, "list").stdout)
    assert [n["id"] for n in remaining] == ["new00003"]


def test_cli_forget_session_dry_run_and_empty_session(tmp_path):
    record = json.loads(_run(tmp_path, "remember", "solo note", "--session", "old").stdout)
    assert record["session"] == "old"

    preview = _run(tmp_path, "forget", "--session", "old", "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert "Would delete 1 note in session 'old'" in preview.stdout
    assert json.loads(_run(tmp_path, "list").stdout) != []

    deleted = _run(tmp_path, "forget", "--session", "old", "--yes")
    assert deleted.returncode == 0, deleted.stderr
    assert "Deleted 1 note." in deleted.stdout
    assert json.loads(_run(tmp_path, "list").stdout) == []

    empty = _run(tmp_path, "forget", "--session", "old", "--yes")
    assert empty.returncode == 0, empty.stderr
    assert "Deleted 0 notes." in empty.stdout


def test_cli_forget_session_validation_errors(tmp_path):
    both_id = _run(tmp_path, "forget", "abc12345", "--session", "old")
    assert both_id.returncode == 2
    assert "one target at a time" in both_id.stderr

    both_before = _run(tmp_path, "forget", "--before", "2026-01-01", "--session", "old")
    assert both_before.returncode == 2
    assert "one target at a time" in both_before.stderr


def test_cli_count_empty_store(empty_store_dir):
    result = _run(empty_store_dir, "count")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 0}
    assert result.stdout.strip() == '{"count": 0}'


def test_cli_count_store_with_notes(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth", "--session", "work")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy", "--session", "work")
    _run(tmp_path, "remember", "fixed logout bug", "--tags", "bug", "--session", "home")

    result = _run(tmp_path, "count")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 3}


def test_cli_count_session_filter(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth", "--session", "work")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy", "--session", "work")
    _run(tmp_path, "remember", "fixed logout bug", "--tags", "bug", "--session", "home")

    result = _run(tmp_path, "count", "--session", "work")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 2}

    result = _run(tmp_path, "count", "--session", "missing")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 0}


def test_cli_count_tag_filter(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth", "--session", "work")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy", "--session", "work")
    _run(tmp_path, "remember", "fixed logout bug", "--tags", "bug", "--session", "home")

    result = _run(tmp_path, "count", "--tag", "bug")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 2}

    result = _run(tmp_path, "count", "--tag", "Bug")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 2}


def test_cli_count_session_and_tag_filters(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth", "--session", "work")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy", "--session", "work")
    _run(tmp_path, "remember", "fixed logout bug", "--tags", "bug", "--session", "home")

    result = _run(tmp_path, "count", "--session", "work", "--tag", "bug")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 1}

    result = _run(tmp_path, "count", "--session", "work", "--tag", "auth")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 1}

    result = _run(tmp_path, "count", "--session", "home", "--tag", "auth")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 0}


def _count_days_store(tmp_path):
    now = datetime.now(timezone.utc)
    rows = [
        ("recent work bug", 1, "work", ["bug"]),
        ("older work bug", 10, "work", ["bug"]),
        ("recent home note", 3, "home", []),
    ]
    notes = [
        {
            "text": text,
            "timestamp": (now - timedelta(days=age)).isoformat(),
            "session": session,
            "tags": tags,
        }
        for text, age, session, tags in rows
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )


def test_cli_count_days(tmp_path):
    _count_days_store(tmp_path)

    result = _run(tmp_path, "count", "--days", "7")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 2}


def test_cli_count_days_combines_with_session_and_tag(tmp_path):
    _count_days_store(tmp_path)

    result = _run(tmp_path, "count", "--days", "7", "--session", "work", "--tag", "bug")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 1}

    result = _run(tmp_path, "count", "--days", "7", "--session", "home")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 1}

    result = _run(tmp_path, "count", "--days", "30", "--session", "work", "--tag", "bug")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 2}


def test_cli_count_tag_case_insensitive_with_days_and_session(tmp_path):
    now = datetime.now(timezone.utc)
    notes = [
        {
            "text": "recent auth bug",
            "timestamp": (now - timedelta(days=2)).isoformat(),
            "session": "auth-refactor",
            "tags": ["Bug", "Auth"],
        },
        {
            "text": "old auth bug",
            "timestamp": (now - timedelta(days=14)).isoformat(),
            "session": "auth-refactor",
            "tags": ["bug"],
        },
        {
            "text": "recent other session bug",
            "timestamp": (now - timedelta(days=1)).isoformat(),
            "session": "other",
            "tags": ["BUG"],
        },
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8"
    )

    result = _run(tmp_path, "count", "--tag", "BUG", "--days", "7")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 2}

    combined = _run(tmp_path, "count", "--session", "auth-refactor", "--tag", "Bug", "--days", "7")
    assert combined.returncode == 0, combined.stderr
    assert json.loads(combined.stdout) == {"count": 1}


@pytest.mark.parametrize("days", ["0", "-1"])
def test_cli_count_days_rejects_nonpositive_values(tmp_path, days):
    result = _run(tmp_path, "count", "--days", days)
    assert result.returncode == 2
    assert result.stderr.strip() == "error: --days must be a positive integer"


def _login_decision_store(tmp_path):
    """Store file for the login-limit scenarios: limit 5 for all apps, and a
    notice received Dec 10 that makes the mobile limit 3 from Dec 12."""
    original = {
        "id": "aaaa0001",
        "timestamp": "2026-12-01T00:00:00+00:00",
        "recorded_at": "2026-12-01T00:00:00+00:00",
        "session": "default",
        "text": "5",
        "tags": [],
        "policy_key": "login.rate_limit",
        "scope": "all",
        "effective_from": "2026-12-01T00:00:00+00:00",
    }
    notice = {
        "id": "aaaa0002",
        "timestamp": "2026-12-10T00:00:00+00:00",
        "recorded_at": "2026-12-10T00:00:00+00:00",
        "session": "default",
        "text": "3",
        "tags": [],
        "policy_key": "login.rate_limit",
        "scope": "mobile",
        "effective_from": "2026-12-12T00:00:00+00:00",
    }
    store = tmp_path / "memory.jsonl"
    store.write_text("\n".join(json.dumps(r) for r in (original, notice)) + "\n", encoding="utf-8")
    return store


def test_cli_remember_decision_fields(tmp_path):
    result = _run(
        tmp_path,
        "remember",
        "login limit 3 per minute",
        "--policy-key",
        "login.rate_limit",
        "--scope",
        "mobile",
        "--effective-from",
        "2026-12-12",
        "--valid-until",
        "2026-12-31",
    )
    assert result.returncode == 0, result.stderr
    record = json.loads(result.stdout)
    assert record["policy_key"] == "login.rate_limit"
    assert record["scope"] == "mobile"
    assert record["effective_from"] == "2026-12-12T00:00:00+00:00"
    assert record["valid_until"] == "2026-12-31T00:00:00+00:00"
    assert record["recorded_at"]
    assert record["timestamp"] == record["recorded_at"]


def test_cli_remember_date_does_not_change_recorded_at(tmp_path):
    result = _run(tmp_path, "remember", "old login note", "--date", "2026-01-01T00:00:00+00:00")
    assert result.returncode == 0, result.stderr
    record = json.loads(result.stdout)
    assert record["timestamp"] == "2026-01-01T00:00:00+00:00"
    recorded = datetime.fromisoformat(record["recorded_at"])
    assert abs((datetime.now(timezone.utc) - recorded).total_seconds()) < 60


def test_cli_remember_decision_flags_need_policy_key(tmp_path):
    result = _run(tmp_path, "remember", "login limit 3 per minute", "--scope", "mobile")
    assert result.returncode == 2
    assert "need --policy-key" in result.stderr


@pytest.mark.parametrize(
    ("expires", "span"),
    [("12h", timedelta(hours=12)), ("7d", timedelta(days=7)), ("2w", timedelta(weeks=2))],
)
def test_cli_remember_expires_plain_note(tmp_path, expires, span):
    before = datetime.now(timezone.utc)
    result = _run(tmp_path, "remember", "short-lived note", "--expires", expires)
    after = datetime.now(timezone.utc)
    assert result.returncode == 0, result.stderr
    record = json.loads(result.stdout)
    assert "policy_key" not in record
    valid_until = datetime.fromisoformat(record["valid_until"])
    assert before + span <= valid_until <= after + span


def test_cli_remember_expires_decision_note_and_resolve(tmp_path):
    result = _run(
        tmp_path,
        "remember",
        "3",
        "--policy-key",
        "login.rate_limit",
        "--expires",
        "1h",
    )
    assert result.returncode == 0, result.stderr
    record = json.loads(result.stdout)
    assert record["policy_key"] == "login.rate_limit"
    assert record["valid_until"] > record["recorded_at"]

    result = _run(tmp_path, "resolve", "login.rate_limit")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "resolved"

    far_future = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()
    result = _run(tmp_path, "resolve", "login.rate_limit", "--at", far_future)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "insufficient_evidence"


@pytest.mark.parametrize("expires", ["7", "d7", "0d", "-3d", "7m", ""])
def test_cli_remember_expires_invalid_fails(tmp_path, expires):
    result = _run(tmp_path, "remember", "note", f"--expires={expires}")
    assert result.returncode == 2
    assert "--expires must be a positive whole number" in result.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_remember_expires_and_valid_until_conflict(tmp_path):
    result = _run(
        tmp_path,
        "remember",
        "note",
        "--policy-key",
        "login.rate_limit",
        "--expires",
        "7d",
        "--valid-until",
        "2026-12-31",
    )
    assert result.returncode == 2
    assert "--expires cannot be used with --valid-until" in result.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_remember_bad_effective_from_fails(tmp_path):
    result = _run(
        tmp_path,
        "remember",
        "login limit 3 per minute",
        "--policy-key",
        "login.rate_limit",
        "--effective-from",
        "not-a-date",
    )
    assert result.returncode == 2
    assert "--effective-from" in result.stderr


def test_cli_remember_supersedes(tmp_path):
    first = _run(
        tmp_path, "remember", "login limit 5 per minute", "--policy-key", "login.rate_limit"
    )
    assert first.returncode == 0, first.stderr
    first_id = json.loads(first.stdout)["id"]

    unknown = _run(
        tmp_path,
        "remember",
        "login limit 3 per minute",
        "--policy-key",
        "login.rate_limit",
        "--scope",
        "mobile",
        "--supersedes",
        "deadbeef",
    )
    assert unknown.returncode == 2
    assert "no unique note with id" in unknown.stderr

    second = _run(
        tmp_path,
        "remember",
        "login limit 3 per minute",
        "--policy-key",
        "login.rate_limit",
        "--scope",
        "mobile",
        "--supersedes",
        first_id[:4],
    )
    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["supersedes"] == first_id


def test_cli_resolve_login_scenarios(tmp_path):
    _login_decision_store(tmp_path)

    # 1. Mobile at Dec 11: notice received, change not yet effective.
    result = _run(
        tmp_path,
        "resolve",
        "login.rate_limit",
        "--at",
        "2026-12-11",
        "--scope",
        "mobile",
        "--as-of",
        "2026-12-15",
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["status"] == "resolved"
    assert out["value"] == "5"
    assert out["source_id"] == "aaaa0001"

    # 2. Mobile at Dec 12: new notice applies.
    result = _run(
        tmp_path,
        "resolve",
        "login.rate_limit",
        "--at",
        "2026-12-12",
        "--scope",
        "mobile",
        "--as-of",
        "2026-12-15",
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["status"] == "resolved"
    assert out["value"] == "3"
    assert out["source_id"] == "aaaa0002"

    # 3. Web at Dec 12: original note still applies.
    result = _run(
        tmp_path,
        "resolve",
        "login.rate_limit",
        "--at",
        "2026-12-12",
        "--scope",
        "web",
        "--as-of",
        "2026-12-15",
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["status"] == "resolved"
    assert out["value"] == "5"
    assert out["source_id"] == "aaaa0001"

    # 4. As of Dec 9, mobile at Dec 12: only the original note was known.
    result = _run(
        tmp_path,
        "resolve",
        "login.rate_limit",
        "--at",
        "2026-12-12",
        "--scope",
        "mobile",
        "--as-of",
        "2026-12-09",
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["status"] == "resolved"
    assert out["value"] == "5"
    assert out["source_id"] == "aaaa0001"


def test_cli_resolve_insufficient_evidence_and_bad_date(tmp_path):
    _login_decision_store(tmp_path)

    result = _run(
        tmp_path, "resolve", "login.timeout", "--at", "2026-12-12", "--as-of", "2026-12-15"
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "insufficient_evidence"

    result = _run(tmp_path, "resolve", "login.rate_limit", "--at", "not-a-date")
    assert result.returncode == 2
    assert "--at" in result.stderr


def test_cli_resolve_round_trip(tmp_path):
    _run(
        tmp_path,
        "remember",
        "5",
        "--policy-key",
        "login.rate_limit",
        "--effective-from",
        "2026-01-01",
    )
    _run(
        tmp_path,
        "remember",
        "3",
        "--policy-key",
        "login.rate_limit",
        "--scope",
        "mobile",
        "--effective-from",
        "2026-02-01",
    )

    result = _run(
        tmp_path, "resolve", "login.rate_limit", "--at", "2026-06-01", "--scope", "mobile"
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["status"] == "resolved"
    assert out["value"] == "3"

    result = _run(tmp_path, "resolve", "login.rate_limit", "--at", "2026-06-01", "--scope", "web")
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["status"] == "resolved"
    assert out["value"] == "5"


def test_cli_conflicts_lists_both_source_ids(tmp_path):
    _login_decision_store(tmp_path)
    # The stored notice (mobile, 3 from Dec 12) overlaps the original
    # (all, 5 from Dec 1) with a different text, so they conflict.
    result = _run(tmp_path, "conflicts", "login.rate_limit")
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["policy_key"] == "login.rate_limit"
    assert out["count"] == 1
    assert out["conflicts"][0]["source_ids"] == ["aaaa0001", "aaaa0002"]


def test_cli_conflicts_empty_store_has_no_conflicts(tmp_path):
    result = _run(tmp_path, "conflicts", "login.rate_limit")
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["conflicts"] == []
    assert out["count"] == 0


def test_cli_conflicts_ignores_superseded_note(tmp_path):
    first = _run(
        tmp_path,
        "remember",
        "5",
        "--policy-key",
        "login.rate_limit",
        "--effective-from",
        "2026-12-01",
    )
    first_id = json.loads(first.stdout)["id"]
    _run(
        tmp_path,
        "remember",
        "3",
        "--policy-key",
        "login.rate_limit",
        "--scope",
        "mobile",
        "--effective-from",
        "2026-12-01",
        "--supersedes",
        first_id,
    )

    result = _run(tmp_path, "conflicts", "login.rate_limit")
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["conflicts"] == []
    assert out["count"] == 0


def test_cli_conflicts_scope_filter(tmp_path):
    _login_decision_store(tmp_path)

    result = _run(tmp_path, "conflicts", "login.rate_limit", "--scope", "web")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["count"] == 0

    result = _run(tmp_path, "conflicts", "login.rate_limit", "--scope", "mobile")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["count"] == 1


def _parser_commands():
    """Map each subcommand name to its option strings, from the live parser."""
    commands = {}
    for action in build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                flags = set()
                for opt in sub._actions:
                    flags.update(opt.option_strings)
                commands[name] = flags
    return commands


@pytest.mark.parametrize("shell", ["bash", "zsh", "powershell"])
def test_completion_script_contains_commands_and_flags(tmp_path, shell):
    result = _run(tmp_path, "completion", shell)
    assert result.returncode == 0, result.stderr
    assert "agent-memory" in result.stdout
    for name, flags in _parser_commands().items():
        assert name in result.stdout, f"{name} missing from {shell} completion"
        long_flags = [flag for flag in flags if flag.startswith("--")]
        assert long_flags, f"{name} has no long flags to check"
        assert any(flag in result.stdout for flag in long_flags), (
            f"no flag for {name} in {shell} completion"
        )


def test_completion_fish_script(tmp_path):
    result = _run(tmp_path, "completion", "fish")
    assert result.returncode == 0, result.stderr
    assert "complete -c agent-memory" in result.stdout
    for name in _parser_commands():
        assert f" -a {name} " in result.stdout
    assert "-s h -l help" in result.stdout
    assert "-l policy-key" in result.stdout
    assert "-a session-start" in result.stdout
    assert "-a 'bash zsh fish'" in result.stdout
    assert r"session\'s notes" in result.stdout


def test_completion_powershell_script(tmp_path):
    result = _run(tmp_path, "completion", "powershell")
    assert result.returncode == 0, result.stderr
    assert "Register-ArgumentCompleter -Native -CommandName agent-memory" in result.stdout
    assert "CompleteFilename" in result.stdout
    assert "session-start" in result.stdout
    assert "nushell" not in result.stdout


def test_completion_nushell_script(tmp_path):
    result = _run(tmp_path, "completion", "nushell")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert not (tmp_path / "memory.jsonl").exists()
    assert 'export extern "agent-memory"' in result.stdout

    def check_declarations(parser, path):
        body = result.stdout.split(f'export extern "{path}" [\n', 1)[1].split("\n]", 1)[0]
        for action in parser._actions:
            for option in action.option_strings:
                assert option in body, (path, option)
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    check_declarations(child, f"{path} {name}")

    check_declarations(build_parser(), "agent-memory")
    assert "--store: path" in result.stdout
    assert "--from-file: path" in result.stdout
    assert '"nushell"' in result.stdout
    help_result = _run(tmp_path, "completion", "--help")
    assert help_result.returncode == 0
    assert "nushell" in help_result.stdout


@pytest.mark.skipif(not shutil.which("nu"), reason="requires Nushell")
def test_completion_nushell_completes(tmp_path):
    script = tmp_path / "agent-memory-completions.nu"
    script.write_text(_run(tmp_path, "completion", "nushell").stdout, encoding="utf-8")
    (tmp_path / "sample notes.txt").touch()
    # Verify the generated module loads, including on older Nushell versions.
    run = ["nu", "--no-config-file", "-c"]
    loaded = subprocess.run(
        [*run, "use agent-memory-completions.nu *"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert loaded.returncode == 0, loaded.stderr
    available = subprocess.run(
        [*run, "help commandline complete"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if available.returncode != 0:
        pytest.skip("completion inspection requires a newer Nushell")

    check = """
use agent-memory-completions.nu *
[
    "agent-memory rem",
    "agent-memory save --st",
    "agent-memory hooks sess",
    "agent-memory completion nu",
    "agent-memory recall --sort ",
    "agent-memory --store sam",
    "agent-memory import sam",
    "agent-memory recall --out sam",
    "agent-memory remember --from-file sam"
] | each {|line| $line | commandline complete } | to json
"""
    result = subprocess.run(
        [*run, check],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    answers = json.loads(result.stdout)
    assert answers[:5] == [
        ["agent-memory remember"],
        ["--stdin"],
        ["agent-memory hooks session-end", "agent-memory hooks session-start"],
        ["nushell"],
        ["recency", "relevance", "score"],
    ]
    assert len(answers) == 9
    for paths in answers[5:]:
        assert any("sample notes.txt" in path for path in paths)


@pytest.mark.skipif(not shutil.which("pwsh"), reason="requires PowerShell 7")
def test_completion_powershell_completes(tmp_path):
    script = tmp_path / "complete.ps1"
    script.write_text(_run(tmp_path, "completion", "powershell").stdout, encoding="utf-8")
    (tmp_path / "sample notes.txt").touch()
    # Ask PowerShell itself for completions, without invoking the CLI or loading a profile.
    check = """
$ErrorActionPreference = 'Stop'
. ./complete.ps1
foreach ($suffix in @('rem', '--store "my notes" stats --to', 'hooks sess',
    'sessions --sort name prune --old', 'remember list --from', 'completion pow',
    '--store sam', 'recall --out sam', 'remember --from-file sam')) {
    $line = "agent-memory $suffix"
    $results = (TabExpansion2 $line $line.Length).CompletionMatches
    ConvertTo-Json -Compress -InputObject @($results | ForEach-Object CompletionText)
}
"""
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", check],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    answers = [json.loads(line) for line in result.stdout.splitlines()]
    assert answers[:6] == [
        ["remember"],
        ["--top"],
        ["session-start", "session-end"],
        ["--older-than"],
        ["--from-file"],
        ["powershell"],
    ]
    assert len(answers) == 9
    for paths in answers[6:]:
        assert any("sample notes.txt" in path for path in paths)


@pytest.mark.parametrize("shell", ["tcsh", "cmd", ""])
def test_completion_unsupported_shell(tmp_path, shell):
    result = _run(tmp_path, "completion", shell)
    assert result.returncode == 2
    assert result.stdout == ""
    assert f"unsupported shell {shell!r}" in result.stderr
    assert "bash" in result.stderr
    assert "zsh" in result.stderr
    assert "fish" in result.stderr
    assert "powershell" in result.stderr
    assert "nushell" in result.stderr


def test_completion_requires_shell_argument(tmp_path):
    result = _run(tmp_path, "completion")
    assert result.returncode == 2
    assert "shell" in result.stderr


@pytest.fixture
def fish_complete(tmp_path):
    if sys.platform == "win32" or shutil.which("fish") is None:
        pytest.skip("fish completion check requires a POSIX shell with fish")

    script = tmp_path / "agent-memory.fish"
    script.write_text(_run(tmp_path, "completion", "fish").stdout, encoding="utf-8")
    subprocess.run(["fish", "-n", str(script)], check=True)

    def complete(args):
        result = subprocess.run(
            [
                "fish",
                "--no-config",
                "-c",
                'source $argv[1]; and complete -C "$argv[2]"',
                str(script),
                f"agent-memory {args}",
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        )
        return {line.partition("\t")[0] for line in result.stdout.splitlines()}

    return complete


def test_completion_fish_script_completes(fish_complete):
    assert fish_complete("") == set(_parser_commands())
    assert "--store" in fish_complete("--")
    assert fish_complete("completion ") == {"bash", "zsh", "fish"}
    assert fish_complete("recall --sort ") == {"score", "relevance", "recency"}
    assert "--stdin" in fish_complete("--store list remember --")
    assert "--reverse" not in fish_complete("workspace list --")
    assert "--older-than" in fish_complete("sessions prune --")
    assert "--session" in fish_complete("config show --")


def test_completion_fish_paths(tmp_path, fish_complete):
    (tmp_path / "sample.jsonl").touch()
    (tmp_path / "folder").mkdir()
    (tmp_path / "my notes").mkdir()
    (tmp_path / "my notes" / "test file.jsonl").touch()

    for command in (
        "import",
        "restore",
        "config set store",
        "--store",
        "export --out",
        "remember --from-file",
    ):
        assert "sample.jsonl" in fish_complete(f"{command} sam")
        assert "folder/" in fish_complete(f"{command} fol")
        assert "my notes/test file.jsonl" in fish_complete(rf"{command} my\ notes/te")

    assert "sample.jsonl" in fish_complete("--store other.jsonl import --dry-run sam")
    assert "folder/" in fish_complete("--store=other.jsonl restore --yes fol")
    assert "sample.jsonl" in fish_complete("config set store -- sam")
    assert "--dry-run" in fish_complete("import sample.jsonl --")

    for args in (
        "import sample.jsonl",
        "restore --yes sample.jsonl",
        "config set store sample.jsonl",
        "config set",
        "config set session",
        "--store import",
        "remember",
        "remember --session",
    ):
        assert "sample.jsonl" not in fish_complete(f"{args} sam")


def _bash_complete(script_path, words):
    """Run the bash completion function for one fake command line."""
    quoted = " ".join(shlex.quote(word) for word in words)
    snippet = f"""
source {shlex.quote(str(script_path))}
COMP_WORDS=({quoted})
COMP_CWORD=$((${{#COMP_WORDS[@]}} - 1))
COMPREPLY=()
_agent_memory
printf '%s\\n' "${{COMPREPLY[@]}}"
"""
    result = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line]


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="bash completion check requires a POSIX shell",
)
def test_completion_bash_script_completes(tmp_path):
    script = tmp_path / "agent-memory.bash"
    script.write_text(_run(tmp_path, "completion", "bash").stdout, encoding="utf-8")

    first_word = _bash_complete(script, ["agent-memory", ""])
    for name in _parser_commands():
        assert name in first_word, f"{name} not completed as first word"
    assert "--store" in first_word

    remember_flags = _bash_complete(script, ["agent-memory", "remember", "--"])
    for flag in ("--tags", "--session", "--stdin", "--from-file", "--date", "--policy-key"):
        assert flag in remember_flags, f"{flag} not completed for remember"

    recall_flags = _bash_complete(script, ["agent-memory", "recall", "--"])
    for flag in ("--limit", "--sort", "--exact", "--fuzzy", "--regex", "--days"):
        assert flag in recall_flags, f"{flag} not completed for recall"

    shells = _bash_complete(script, ["agent-memory", "completion", ""])
    assert shells == ["bash", "zsh"]

    assert _bash_complete(script, ["agent-memory", "remember", "--tags", ""]) == []
    assert _bash_complete(script, ["agent-memory", "recall", "--sort", ""]) == []


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("zsh") is None,
    reason="zsh completion check requires a POSIX shell",
)
def test_completion_zsh_script_loads(tmp_path):
    script = tmp_path / "_agent-memory"
    script.write_text(_run(tmp_path, "completion", "zsh").stdout, encoding="utf-8")

    syntax = subprocess.run(["zsh", "-n", str(script)], capture_output=True, text=True, check=False)
    assert syntax.returncode == 0, syntax.stderr

    check = subprocess.run(
        [
            "zsh",
            "-fc",
            f"fpath=({tmp_path} $fpath); autoload -Uz compinit; "
            f"compinit -u -d {tmp_path}/.zcompdump; whence -w _agent-memory; "
            "_agent-memory 2>/dev/null; typeset -f _agent-memory",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, check.stderr
    assert "_agent-memory: function" in check.stdout
    assert "_describe -t commands" in check.stdout


# --- Encryption -----------------------------------------------------------

ENCRYPT_PASS = "correct horse battery staple"


def _encrypted_store(tmp_path, monkeypatch):
    """Create an encrypted store with one note; return its path."""
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", ENCRYPT_PASS)
    store = tmp_path / "memory.jsonl"
    result = _run(tmp_path, "init", "--encrypt", input_text="")
    assert result.returncode == 0, result.stderr
    result = _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth", input_text="")
    assert result.returncode == 0, result.stderr
    return store


def test_cli_init_encrypt_creates_encrypted_store(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", ENCRYPT_PASS)
    result = _run(tmp_path, "init", "--encrypt", input_text="")
    assert result.returncode == 0, result.stderr
    assert "Encrypted store ready" in result.stdout
    store = tmp_path / "memory.jsonl"
    raw = store.read_text(encoding="utf-8")
    assert "agent-memory-encrypted-v1" in raw
    result = _run(tmp_path, "list", input_text="")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == []


def test_cli_encrypted_remember_and_recall(tmp_path, monkeypatch):
    _encrypted_store(tmp_path, monkeypatch)
    result = _run(tmp_path, "recall", "login", input_text="")
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout)
    assert [r["text"] for r in found] == ["fixed login bug"]
    result = _run(tmp_path, "count", input_text="")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 1}


def test_cli_encrypted_store_without_passphrase_errors(tmp_path, monkeypatch):
    store = _encrypted_store(tmp_path, monkeypatch)
    before = store.read_bytes()
    monkeypatch.delenv("AGENT_MEMORY_PASSPHRASE")
    result = _run(tmp_path, "recall", "login", input_text="")
    assert result.returncode == 2
    assert "store is encrypted" in result.stderr
    assert store.read_bytes() == before


def test_cli_encrypted_store_wrong_passphrase_errors(tmp_path, monkeypatch):
    store = _encrypted_store(tmp_path, monkeypatch)
    before = store.read_bytes()
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", "wrong passphrase")
    result = _run(tmp_path, "recall", "login", input_text="")
    assert result.returncode == 2
    assert "wrong passphrase" in result.stderr
    assert store.read_bytes() == before


def test_cli_encrypt_and_decrypt_commands(tmp_path, monkeypatch):
    result = _run(tmp_path, "remember", "fixed login bug", input_text="")
    assert result.returncode == 0, result.stderr
    store = tmp_path / "memory.jsonl"
    assert "fixed login bug" in store.read_text(encoding="utf-8")

    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", ENCRYPT_PASS)
    result = _run(tmp_path, "encrypt", input_text="")
    assert result.returncode == 0, result.stderr
    assert "Store encrypted" in result.stdout
    assert "fixed login bug" not in store.read_text(encoding="utf-8")
    result = _run(tmp_path, "recall", "login", input_text="")
    assert result.returncode == 0, result.stderr
    assert [r["text"] for r in json.loads(result.stdout)] == ["fixed login bug"]

    result = _run(tmp_path, "decrypt", input_text="")
    assert result.returncode == 0, result.stderr
    assert "Store decrypted" in result.stdout
    assert "fixed login bug" in store.read_text(encoding="utf-8")
    monkeypatch.delenv("AGENT_MEMORY_PASSPHRASE")
    result = _run(tmp_path, "recall", "login", input_text="")
    assert result.returncode == 0, result.stderr
    assert [r["text"] for r in json.loads(result.stdout)] == ["fixed login bug"]


def test_cli_encrypt_already_encrypted_errors(tmp_path, monkeypatch):
    _encrypted_store(tmp_path, monkeypatch)
    result = _run(tmp_path, "encrypt", input_text="")
    assert result.returncode == 2
    assert "already encrypted" in result.stderr


def test_cli_decrypt_plain_store_errors(tmp_path, monkeypatch):
    result = _run(tmp_path, "remember", "fixed login bug", input_text="")
    assert result.returncode == 0, result.stderr
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", ENCRYPT_PASS)
    result = _run(tmp_path, "decrypt", input_text="")
    assert result.returncode == 2
    assert "not encrypted" in result.stderr


def test_cli_init_encrypt_without_passphrase_and_no_tty_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_MEMORY_PASSPHRASE", raising=False)
    result = _run(tmp_path, "init", "--encrypt", input_text="")
    assert result.returncode == 2
    assert "AGENT_MEMORY_PASSPHRASE" in result.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_cli_init_encrypt_on_existing_plain_store(tmp_path, monkeypatch):
    result = _run(tmp_path, "remember", "fixed login bug", input_text="")
    assert result.returncode == 0, result.stderr
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", ENCRYPT_PASS)
    result = _run(tmp_path, "init", "--encrypt", input_text="")
    assert result.returncode == 0, result.stderr
    assert "Encrypted store ready" in result.stdout
    store = tmp_path / "memory.jsonl"
    assert "fixed login bug" not in store.read_text(encoding="utf-8")
    result = _run(tmp_path, "recall", "login", input_text="")
    assert result.returncode == 0, result.stderr
    assert [r["text"] for r in json.loads(result.stdout)] == ["fixed login bug"]
    result = _run(tmp_path, "init", "--encrypt", input_text="")
    assert result.returncode == 0, result.stderr
    assert "already encrypted" in result.stdout


def test_cli_init_force_yes_encrypt_on_plain_store(tmp_path, monkeypatch):
    result = _run(tmp_path, "remember", "fixed login bug", input_text="")
    assert result.returncode == 0, result.stderr
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", ENCRYPT_PASS)
    result = _run(tmp_path, "init", "--force", "--yes", "--encrypt", input_text="")
    assert result.returncode == 0, result.stderr
    assert "Cleared 1 note." in result.stdout
    assert "Encrypted store ready" in result.stdout
    store = tmp_path / "memory.jsonl"
    assert "agent-memory-encrypted-v1" in store.read_text(encoding="utf-8")
    result = _run(tmp_path, "count", input_text="")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"count": 0}


NEW_ENCRYPT_PASS = "a brand new passphrase"


def test_cli_encrypt_change_passphrase_via_env(tmp_path, monkeypatch):
    store = _encrypted_store(tmp_path, monkeypatch)
    before = store.read_bytes()
    monkeypatch.setenv("AGENT_MEMORY_NEW_PASSPHRASE", NEW_ENCRYPT_PASS)
    result = _run(tmp_path, "encrypt", "--change-passphrase", input_text="")
    assert result.returncode == 0, result.stderr
    assert "Passphrase changed." in result.stdout
    raw = store.read_text(encoding="utf-8")
    assert "agent-memory-encrypted-v1" in raw
    assert "fixed login bug" not in raw
    assert store.read_bytes() != before
    # The new passphrase unlocks the store afterwards.
    monkeypatch.delenv("AGENT_MEMORY_NEW_PASSPHRASE")
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", NEW_ENCRYPT_PASS)
    result = _run(tmp_path, "recall", "login", input_text="")
    assert result.returncode == 0, result.stderr
    assert [r["text"] for r in json.loads(result.stdout)] == ["fixed login bug"]
    # The old passphrase no longer works and changes nothing.
    after_rotation = store.read_bytes()
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", ENCRYPT_PASS)
    result = _run(tmp_path, "recall", "login", input_text="")
    assert result.returncode == 2
    assert "wrong passphrase" in result.stderr
    assert store.read_bytes() == after_rotation


def test_cli_encrypt_change_passphrase_wrong_current_untouched(tmp_path, monkeypatch):
    store = _encrypted_store(tmp_path, monkeypatch)
    before = store.read_bytes()
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", "wrong passphrase")
    monkeypatch.setenv("AGENT_MEMORY_NEW_PASSPHRASE", NEW_ENCRYPT_PASS)
    result = _run(tmp_path, "encrypt", "--change-passphrase", input_text="")
    assert result.returncode == 2
    assert "wrong passphrase" in result.stderr
    assert store.read_bytes() == before
    monkeypatch.delenv("AGENT_MEMORY_NEW_PASSPHRASE")
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", ENCRYPT_PASS)
    result = _run(tmp_path, "recall", "login", input_text="")
    assert result.returncode == 0, result.stderr
    assert [r["text"] for r in json.loads(result.stdout)] == ["fixed login bug"]


def test_cli_encrypt_change_passphrase_plain_store_errors(tmp_path, monkeypatch):
    result = _run(tmp_path, "remember", "fixed login bug", input_text="")
    assert result.returncode == 0, result.stderr
    store = tmp_path / "memory.jsonl"
    before = store.read_bytes()
    monkeypatch.setenv("AGENT_MEMORY_PASSPHRASE", ENCRYPT_PASS)
    monkeypatch.setenv("AGENT_MEMORY_NEW_PASSPHRASE", NEW_ENCRYPT_PASS)
    result = _run(tmp_path, "encrypt", "--change-passphrase", input_text="")
    assert result.returncode == 2
    assert "not encrypted" in result.stderr
    assert store.read_bytes() == before


def test_cli_encrypt_change_passphrase_without_new_passphrase_errors(tmp_path, monkeypatch):
    store = _encrypted_store(tmp_path, monkeypatch)
    before = store.read_bytes()
    monkeypatch.delenv("AGENT_MEMORY_NEW_PASSPHRASE", raising=False)
    result = _run(tmp_path, "encrypt", "--change-passphrase", input_text="")
    assert result.returncode == 2
    assert "AGENT_MEMORY_NEW_PASSPHRASE" in result.stderr
    assert store.read_bytes() == before


def test_cli_export_handoff_content(tmp_path):
    _run(tmp_path, "remember", "use sqlite for the prototype", "--tags", "decision,db")
    _run(
        tmp_path,
        "remember",
        "login limit 5 per minute",
        "--tags",
        "decision,auth",
        "--session",
        "auth",
        "--policy-key",
        "login.rate_limit",
        "--scope",
        "all",
    )
    out = tmp_path / "HANDOFF.md"
    result = _run(tmp_path, "export", "--format", "handoff", "--out", str(out))
    assert result.returncode == 0, result.stderr
    brief = out.read_text(encoding="utf-8")
    assert brief.startswith("# Agent handoff\n")
    assert "Covers the last 7 days: 2 notes from 2 sessions." in brief
    assert "## Recent decisions" in brief
    assert "`login.rate_limit` (all): login limit 5 per minute" in brief
    assert "## Notes by session" in brief
    assert "### auth (1 note)" in brief
    assert "use sqlite for the prototype" in brief
    assert "## Top tags" in brief
    assert "`decision`: 2 notes" in brief
    assert "## Unresolved ambiguities" in brief
    assert "No unresolved ambiguities in the last 7 days." in brief


def test_cli_export_handoff_empty_store(empty_store_dir):
    result = _run(empty_store_dir, "export", "--format", "handoff")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("# Agent handoff\n")
    assert "No notes recorded in the last 7 days." in result.stdout
    assert "## Recent decisions" in result.stdout
    assert "## Top tags" in result.stdout
    assert "## Unresolved ambiguities" in result.stdout


def test_cli_export_handoff_days_window(tmp_path):
    now = datetime.now(timezone.utc)
    _run(
        tmp_path,
        "remember",
        "old note",
        "--date",
        (now - timedelta(days=40)).isoformat(),
    )
    _run(tmp_path, "remember", "recent note")

    default = _run(tmp_path, "export", "--format", "handoff")
    assert default.returncode == 0, default.stderr
    assert "old note" not in default.stdout
    assert "recent note" in default.stdout

    wide = _run(tmp_path, "export", "--format", "handoff", "--days", "60")
    assert wide.returncode == 0, wide.stderr
    assert "old note" in wide.stdout
    assert "Covers the last 60 days: 2 notes from 1 session." in wide.stdout


def test_cli_export_handoff_lists_ambiguities(tmp_path):
    notes = [
        {
            "id": "aaaa0001",
            "timestamp": "2026-12-01T00:00:00+00:00",
            "recorded_at": "2026-12-01T00:00:00+00:00",
            "session": "default",
            "text": "5",
            "tags": [],
            "policy_key": "login.rate_limit",
            "scope": "all",
            "effective_from": "2026-12-01T00:00:00+00:00",
        },
        {
            "id": "aaaa0002",
            "timestamp": "2026-12-02T00:00:00+00:00",
            "recorded_at": "2026-12-02T00:00:00+00:00",
            "session": "default",
            "text": "3",
            "tags": [],
            "policy_key": "login.rate_limit",
            "scope": "mobile",
            "effective_from": "2026-12-01T00:00:00+00:00",
        },
    ]
    (tmp_path / "memory.jsonl").write_text(
        "".join(json.dumps(n) + "\n" for n in notes), encoding="utf-8"
    )
    result = _run(tmp_path, "export", "--format", "handoff", "--days", "365")
    assert result.returncode == 0, result.stderr
    section = result.stdout.split("## Unresolved ambiguities")[1]
    assert "`login.rate_limit`" in section
    assert "aaaa0001" in section
    assert "aaaa0002" in section


@pytest.mark.parametrize("days", ["0", "-1"])
def test_cli_export_handoff_rejects_nonpositive_days(tmp_path, days):
    result = _run(tmp_path, "export", "--format", "handoff", "--days", days)
    assert result.returncode == 2
    assert result.stderr.strip() == "error: --days must be a positive integer"


def test_cli_export_handoff_columns_rejected(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    result = _run(tmp_path, "export", "--format", "handoff", "--columns", "text")
    assert result.returncode == 2
    assert "--columns only works with --format csv" in result.stderr


def _explain_resolve(tmp_path, notes, *flags):
    path = tmp_path / "memory.jsonl"
    path.write_text(
        "".join(
            json.dumps(
                {
                    "id": note_id,
                    "session": "default",
                    "text": text,
                    "tags": [],
                    "timestamp": "2026-12-01T00:00:00+00:00",
                    "recorded_at": "2026-12-01",
                    "policy_key": "login.rate_limit",
                    **fields,
                }
            )
            + "\n"
            for note_id, text, fields in notes
        ),
        encoding="utf-8",
    )
    result = _run(
        tmp_path,
        "resolve",
        "login.rate_limit",
        "--scope",
        "mobile",
        "--at",
        "2026-12-12",
        "--as-of",
        "2026-12-15",
        *flags,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    return result.stdout


def test_resolve_explain_traces_skips_without_changing_default_json(tmp_path):
    notes = [
        ("original", "superseded text", {}),
        ("winner", "3", {"effective_from": "2026-12-12", "supersedes": "original"}),
        ("web-only", "wrong scope text", {"scope": "web"}),
        ("future", "not effective text", {"effective_from": "2026-12-13"}),
        ("expired", "expired text", {"valid_until": "2026-12-12"}),
        ("older", "older text", {"effective_from": "2026-12-10"}),
        ("duplicate", "3", {"effective_from": "2026-12-12", "recorded_at": "2026-11-25"}),
        ("tie", "3", {"effective_from": "2026-12-12"}),
        ("unknown-yet", "future knowledge text", {"recorded_at": "2026-12-16"}),
        ("other-policy", "other policy text", {"policy_key": "login.timeout"}),
    ]
    expected = {
        "policy_key": "login.rate_limit",
        "scope": "mobile",
        "at": "2026-12-12T00:00:00+00:00",
        "as_of": "2026-12-15T00:00:00+00:00",
        "status": "resolved",
        "value": "3",
        "source_id": "winner",
    }
    assert _explain_resolve(tmp_path, notes) == json.dumps(expected, indent=2) + "\n"
    lines = _explain_resolve(tmp_path, notes, "--explain").splitlines()
    assert lines[0] == "Chose winner (effective 2026-12-12T00:00:00+00:00, scope all): '3'"
    assert set(lines[1:]) == {
        "Skipped original: superseded by winner",
        "Skipped web-only: scope web does not match mobile",
        "Skipped future: not yet effective (2026-12-13T00:00:00+00:00)",
        "Skipped expired: expired (2026-12-12T00:00:00+00:00)",
        "Skipped older: older effective date",
        "Skipped duplicate: same value; another note was recorded later",
        "Skipped tie: same value and recording time; first listed note wins",
    }
    assert len(lines) == 8


def test_resolve_explain_ambiguous_lists_candidates_and_skips(tmp_path):
    notes = [
        ("first", "3", {"effective_from": "2026-12-12"}),
        ("second", "5", {"effective_from": "2026-12-12"}),
        ("old", "unselected", {}),
    ]
    assert _explain_resolve(tmp_path, notes, "--explain").splitlines() == [
        "Ambiguous: latest applicable notes disagree.",
        "Skipped old: older effective date",
        "Considered first: tied at the latest effective date",
        "Considered second: tied at the latest effective date",
    ]


@pytest.mark.parametrize(
    "notes, skipped",
    [
        (
            [("wrong", "unselected", {"scope": "web"})],
            ["Skipped wrong: scope web does not match mobile"],
        ),
        ([], []),
    ],
)
def test_resolve_explain_insufficient_evidence(tmp_path, notes, skipped):
    assert _explain_resolve(tmp_path, notes, "--explain").splitlines() == [
        "Insufficient evidence: no applicable notes.",
        *skipped,
    ]


def test_cli_backup_keep_prunes_older_timestamped_backups(tmp_path):
    assert _run(tmp_path, "remember", "keep this note").returncode == 0
    for _ in range(4):
        assert _run(tmp_path, "backup").returncode == 0
    other = tmp_path / "notes.txt"
    other.write_text("unrelated", encoding="utf-8")
    result = _run(tmp_path, "backup", "--keep", "2")
    assert result.returncode == 0, result.stderr
    assert "Pruned 3 old backups" in result.stdout
    left = sorted(p.name for p in tmp_path.glob("backup-*.jsonl"))
    assert len(left) == 2
    assert other.exists(), "only timestamped backups are pruned"


def test_cli_backup_keep_rejects_zero_and_negative_without_writing(tmp_path):
    assert _run(tmp_path, "remember", "keep this note").returncode == 0
    for bad in ("0", "-1"):
        result = _run(tmp_path, "backup", "--keep", bad)
        assert result.returncode == 2
    assert not list(tmp_path.glob("backup-*.jsonl"))


def test_cli_sessions_rename_moves_every_note_and_reports_the_count(tmp_path):
    _run(tmp_path, "remember", "a", "--session", "work")
    _run(tmp_path, "remember", "b", "--session", "work")
    _run(tmp_path, "remember", "c", "--session", "home")
    result = _run(tmp_path, "sessions", "rename", "work", "office")
    assert result.returncode == 0, result.stderr
    assert "Renamed session 'work' to 'office' on 2 notes." in result.stdout
    rows = json.loads(_run(tmp_path, "export", "--format", "json").stdout)
    assert [(r["text"], r["session"]) for r in rows] == [
        ("a", "office"),
        ("b", "office"),
        ("c", "home"),
    ]


def test_cli_sessions_rename_dry_run_and_missing_session(tmp_path):
    _run(tmp_path, "remember", "a", "--session", "work")
    preview = _run(tmp_path, "sessions", "rename", "work", "office", "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert "Would rename session 'work' to 'office' on 1 note." in preview.stdout
    rows = json.loads(_run(tmp_path, "export", "--format", "json").stdout)
    assert rows[0]["session"] == "work"
    missing = _run(tmp_path, "sessions", "rename", "nope", "x")
    assert missing.returncode == 0
    assert "No notes in session 'nope'; nothing renamed." in missing.stdout
    same = _run(tmp_path, "sessions", "rename", "work", "work")
    assert same.returncode == 0
    blank = _run(tmp_path, "sessions", "rename", " ", "x")
    assert blank.returncode == 2


def test_cli_list_tags_any_matches_at_least_one_tag(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy,auth")
    _run(tmp_path, "remember", "fixed logout bug", "--tags", "bug")
    _run(tmp_path, "remember", "unrelated note", "--tags", "docs")
    r = _run(tmp_path, "list", "--tags-any", "bug,copy")
    assert r.returncode == 0, r.stderr
    texts = [row["text"] for row in json.loads(r.stdout)]
    assert sorted(texts) == sorted(["fixed login bug", "login page copy", "fixed logout bug"])
    # normalization matches --tag / --tags: case-insensitive, trimmed
    r = _run(tmp_path, "list", "--tags-any", " BUG , Copy ")
    assert r.returncode == 0, r.stderr
    assert len(json.loads(r.stdout)) == 3
    # each note appears once even when it matches several of the requested tags
    r = _run(tmp_path, "list", "--tags-any", "bug,auth")
    rows = json.loads(r.stdout)
    assert len(rows) == len({row["id"] for row in rows})


def test_cli_list_tags_and_tags_any_apply_both_filters(tmp_path):
    _run(tmp_path, "remember", "fixed login bug", "--tags", "bug,auth")
    _run(tmp_path, "remember", "login page copy", "--tags", "copy,auth")
    _run(tmp_path, "remember", "fixed logout bug", "--tags", "bug")
    r = _run(tmp_path, "list", "--tags", "auth", "--tags-any", "bug,copy")
    assert r.returncode == 0, r.stderr
    assert sorted(row["text"] for row in json.loads(r.stdout)) == sorted(
        ["fixed login bug", "login page copy"]
    )
    r = _run(tmp_path, "list", "--tags", "bug", "--tags-any", "copy")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == []


def test_cli_list_tags_any_combines_with_days_reverse_limit_and_json(tmp_path):
    _run(tmp_path, "remember", "new note", "--tags", "bug", "--date", "2026-12-10")
    _run(tmp_path, "remember", "old note", "--tags", "copy", "--date", "2026-11-01")
    r = _run(tmp_path, "list", "--tags-any", "bug,copy", "--days", "30")
    assert r.returncode == 0, r.stderr
    assert [row["text"] for row in json.loads(r.stdout)] == ["new note"]
    r = _run(tmp_path, "list", "--tags-any", "bug,copy", "--reverse", "--limit", "1", "--json")
    assert r.returncode == 0, r.stderr
    rows = json.loads(r.stdout)
    assert len(rows) == 1 and rows[0]["text"] == "old note"


@pytest.mark.parametrize(
    "target", [("--session", "old"), ("--tag", "old"), ("--before", "2026-01-02")]
)
def test_forget_json_previews_and_deletes_bulk_matches(tmp_path, target):
    assert (
        _run(
            tmp_path,
            "remember",
            "delete me",
            "--session",
            "old",
            "--tags",
            "old",
            "--date",
            "2026-01-01",
        ).returncode
        == 0
    )
    assert _run(tmp_path, "remember", "keep me", "--date", "2026-01-03").returncode == 0

    preview = _run(tmp_path, "forget", *target, "--format", "json")
    assert preview.returncode == 0, preview.stderr
    assert json.loads(preview.stdout) == {"matched": 1, "deleted": 0, "dry_run": True}

    deleted = _run(tmp_path, "forget", *target, "--yes", "--format", "json")
    assert deleted.returncode == 0, deleted.stderr
    assert json.loads(deleted.stdout) == {"matched": 1, "deleted": 1, "dry_run": False}
    listed = _run(tmp_path, "list")
    assert [note["text"] for note in json.loads(listed.stdout)] == ["keep me"]


def test_forget_json_by_id_and_invalid_format(tmp_path):
    saved = _run(tmp_path, "remember", "delete me")
    assert saved.returncode == 0, saved.stderr
    note_id = json.loads(saved.stdout)["id"]

    invalid = _run(tmp_path, "forget", note_id, "--format", "csv")
    assert invalid.returncode == 2
    assert "invalid choice" in invalid.stderr

    conflict = _run(
        tmp_path,
        "forget",
        note_id,
        "--session",
        "default",
        "--tag",
        "old",
        "--yes",
        "--format",
        "json",
    )
    assert (conflict.returncode, conflict.stdout) == (2, "")

    preview = _run(tmp_path, "forget", note_id, "--dry-run", "--format", "json")
    assert preview.returncode == 0, preview.stderr
    assert json.loads(preview.stdout) == {"matched": 1, "deleted": 0, "dry_run": True}

    deleted = _run(tmp_path, "forget", note_id, "--format", "json")
    assert deleted.returncode == 0, deleted.stderr
    assert json.loads(deleted.stdout) == {"matched": 1, "deleted": 1, "dry_run": False}
    missing = _run(tmp_path, "forget", note_id, "--dry-run", "--format", "json")
    assert (missing.returncode, missing.stdout) == (2, "")


def test_search_sort_applies_before_pagination_and_keeps_relevance_as_default(tmp_path):
    for text in ("login login login zebra", "login midden", "login alpha"):
        result = _run(tmp_path, "remember", text)
        assert result.returncode == 0, result.stderr

    ranked = _run(tmp_path, "search", "login", "--limit", "1")
    assert ranked.returncode == 0, ranked.stderr
    assert [row["text"] for row in json.loads(ranked.stdout)] == ["login login login zebra"]

    by_title = _run(tmp_path, "search", "login", "--sort", "title", "--limit", "1")
    assert by_title.returncode == 0, by_title.stderr
    assert [row["text"] for row in json.loads(by_title.stdout)] == ["login alpha"]

    by_newest = _run(
        tmp_path, "search", "login", "--sort", "newest", "--offset", "1", "--limit", "1"
    )
    assert by_newest.returncode == 0, by_newest.stderr
    assert [row["text"] for row in json.loads(by_newest.stdout)] == ["login midden"]

    invalid = _run(tmp_path, "search", "login", "--sort", "invalid")
    assert invalid.returncode == 2
    assert "invalid choice" in invalid.stderr


def test_resolve_value_only_prints_a_unique_value_without_json(tmp_path):
    value = "Keep retries low\nMaximum: 3"
    result = _run(
        tmp_path, "remember", value, "--policy-key", "retry.max", "--effective-from", "2026-01-01"
    )
    assert result.returncode == 0, result.stderr

    normal = _run(tmp_path, "resolve", "retry.max")
    assert json.loads(normal.stdout)["value"] == value

    result = _run(tmp_path, "resolve", "retry.max", "--value-only")
    assert result.returncode == 0, result.stderr
    assert result.stdout == value + "\n"


def test_resolve_value_only_reports_missing_values_and_conflicting_options(tmp_path):
    missing = _run(tmp_path, "resolve", "missing", "--value-only")
    assert (missing.returncode, missing.stdout) == (1, "")
    assert "insufficient_evidence" in missing.stderr

    invalid = _run(tmp_path, "resolve", "missing", "--value-only", "--explain")
    assert (invalid.returncode, invalid.stdout) == (2, "")
    assert "--explain" in invalid.stderr and "--value-only" in invalid.stderr
    assert not (tmp_path / "memory.jsonl").exists()
