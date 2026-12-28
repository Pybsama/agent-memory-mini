"""Tests for `agent-memory import` (issue #5).

Run as a subprocess exactly as a user would.
"""

import json
import subprocess
import sys
from pathlib import Path


def _run(tmp_path, *args, store_path=None):
    store = store_path or tmp_path / "memory.jsonl"
    return subprocess.run(
        [sys.executable, "-m", "agent_memory", "--store", str(store), *args],
        capture_output=True,
        text=True,
        cwd=".",
        check=False,
    )


def _write_jsonl(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _store_records(tmp_path):
    return [
        json.loads(line)
        for line in (tmp_path / "memory.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_import_session_overrides_input_session(tmp_path):
    source = tmp_path / "notes.jsonl"
    _write_jsonl(source, ['{"text":"test note","session":"source"}', '{"text":"no session"}'])
    invalid = _run(tmp_path, "import", str(source), "--session", "")
    assert invalid.returncode == 2
    assert "--session" in invalid.stderr
    assert not (tmp_path / "memory.jsonl").exists()
    preview = _run(tmp_path, "import", str(source), "--session", "target", "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert not (tmp_path / "memory.jsonl").exists()
    result = _run(tmp_path, "import", str(source), "--session", "target")
    assert result.returncode == 0, result.stderr
    assert [r["session"] for r in _store_records(tmp_path)] == ["target", "target"]


def test_import_valid_lines_keep_text_tags_session_and_regenerate_ids(tmp_path):
    source = tmp_path / "notes.jsonl"
    _write_jsonl(
        source,
        [
            json.dumps(
                {
                    "id": "oldid001",
                    "timestamp": "2026-01-01T00:00:00+00:00",
                    "session": "work",
                    "text": "first note",
                    "tags": ["bug", "auth"],
                }
            ),
            json.dumps(
                {
                    "id": "oldid002",
                    "timestamp": "2026-01-02T00:00:00+00:00",
                    "session": "home",
                    "text": "second note",
                    "tags": [],
                }
            ),
        ],
    )
    result = _run(tmp_path, "import", str(source))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 2 notes, skipped 0 lines."
    records = _store_records(tmp_path)
    assert len(records) == 2
    assert [r["text"] for r in records] == ["first note", "second note"]
    assert [r["session"] for r in records] == ["work", "home"]
    assert records[0]["tags"] == ["auth", "bug"]
    assert records[1]["tags"] == []
    ids = [r["id"] for r in records]
    assert len(set(ids)) == 2
    assert "oldid001" not in ids and "oldid002" not in ids


def test_import_tags_are_added_to_existing_and_untagged_notes(tmp_path):
    source = tmp_path / "notes.jsonl"
    _write_jsonl(
        source,
        [
            json.dumps({"text": "first note", "tags": ["bug", "auth"]}),
            json.dumps({"text": "second note"}),
        ],
    )
    invalid = _run(tmp_path, "import", str(source), "--tags", " , ")
    assert invalid.returncode == 2
    assert "must contain at least one tag" in invalid.stderr
    assert not (tmp_path / "memory.jsonl").exists()

    preview = _run(tmp_path, "import", str(source), "--tags", " Bug ,Release", "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert not (tmp_path / "memory.jsonl").exists()

    result = _run(tmp_path, "import", str(source), "--tags", " Bug ,Release")
    assert result.returncode == 0, result.stderr
    assert [record["tags"] for record in _store_records(tmp_path)] == [
        ["auth", "bug", "release"],
        ["bug", "release"],
    ]


def test_import_invalid_lines_reported_by_line_number_and_skipped(tmp_path):
    source = tmp_path / "notes.jsonl"
    _write_jsonl(
        source,
        [
            json.dumps({"text": "good note", "tags": ["ok"]}),
            "{not json",
            json.dumps(["not", "an", "object"]),
            json.dumps({"session": "work", "tags": []}),
            json.dumps({"text": "   "}),
            json.dumps({"text": "bad tags", "tags": "bug"}),
            json.dumps({"text": "bad session", "session": 42}),
            json.dumps({"text": "last good note"}),
        ],
    )
    result = _run(tmp_path, "import", str(source))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 2 notes, skipped 6 lines."
    for number in (2, 3, 4, 5, 6, 7):
        assert f"skipped line {number}:" in result.stderr
    records = _store_records(tmp_path)
    assert [r["text"] for r in records] == ["good note", "last good note"]


def test_import_empty_file_imports_nothing(tmp_path):
    source = tmp_path / "empty.jsonl"
    source.write_text("", encoding="utf-8")
    result = _run(tmp_path, "import", str(source))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 0 notes, skipped 0 lines."
    assert not (tmp_path / "memory.jsonl").exists()


def test_import_missing_file_is_an_error(tmp_path):
    result = _run(tmp_path, "import", str(tmp_path / "does-not-exist.jsonl"))
    assert result.returncode == 2
    assert "error: no such file" in result.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_import_appends_to_existing_store(tmp_path):
    saved = _run(tmp_path, "remember", "already here")
    assert saved.returncode == 0, saved.stderr
    source = tmp_path / "notes.jsonl"
    _write_jsonl(source, [json.dumps({"text": "imported note", "session": "work"})])
    result = _run(tmp_path, "import", str(source))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 1 notes, skipped 0 lines."
    records = _store_records(tmp_path)
    assert [r["text"] for r in records] == ["already here", "imported note"]


def test_import_dry_run_valid_file_does_not_create_or_modify_store(tmp_path):
    source = tmp_path / "notes.jsonl"
    _write_jsonl(
        source,
        [
            json.dumps({"text": "first note", "tags": ["a"], "session": "work"}),
            json.dumps({"text": "second note"}),
        ],
    )
    result = _run(tmp_path, "import", str(source), "--dry-run")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Would import 2 notes, skip 0 lines."
    assert not (tmp_path / "memory.jsonl").exists()


def test_import_dry_run_mixed_lines_reports_skipped_line_numbers(tmp_path):
    saved = _run(tmp_path, "remember", "existing note")
    assert saved.returncode == 0, saved.stderr

    source = tmp_path / "mixed.jsonl"
    _write_jsonl(
        source,
        [
            json.dumps({"text": "valid one"}),
            json.dumps({"text": "valid two"}),
            "{bad json",
            json.dumps({"text": "valid three"}),
            json.dumps({"text": "   "}),
        ],
    )
    result = _run(tmp_path, "import", str(source), "--dry-run")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Would import 3 notes, skip 2 lines (3, 5)."
    assert "skipped line 3:" in result.stderr
    assert "skipped line 5:" in result.stderr
    records = _store_records(tmp_path)
    assert [r["text"] for r in records] == ["existing note"]


def test_import_dry_run_missing_file_is_an_error(tmp_path):
    result = _run(tmp_path, "import", str(tmp_path / "missing.jsonl"), "--dry-run")
    assert result.returncode == 2
    assert "error: no such file" in result.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_import_csv_round_trip(tmp_path):
    source = tmp_path / "notes.csv"
    text = 'café, "quoted"\nnext line'
    saved = _run(tmp_path, "remember", text, "--tags", "bug,auth", "--session", "work")
    assert saved.returncode == 0, saved.stderr
    exported = _run(tmp_path, "export", "--format", "csv", "--out", str(source))
    assert exported.returncode == 0, exported.stderr
    original = _store_records(tmp_path)[0]
    old_time = "2000-01-01T00:00:00+00:00"
    source.write_bytes(
        source.read_bytes().replace(original["timestamp"].encode(), old_time.encode())
    )
    result = _run(tmp_path, "import", str(source))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 1 notes, skipped 0 lines."
    before, imported = _store_records(tmp_path)
    assert before == original
    assert imported["id"] != original["id"]
    assert imported["timestamp"] != old_time
    assert imported["text"] == text
    assert imported["tags"] == ["auth", "bug"]
    assert imported["session"] == "work"


def test_import_csv_preview_and_skip_by_physical_line(tmp_path):
    source = tmp_path / "sheet.CSV"
    source.write_bytes(
        (
            '\ufefftags,text\r\nalpha,"first\r\nsecond"\r\n\r\n,  \r\nshort\r\n'
            'a,b,c\r\n,"bad"quote\r\n,last\r\n'
        ).encode()
    )
    preview = _run(tmp_path, "import", str(source), "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert preview.stdout.strip() == "Would import 2 notes, skip 4 lines (5, 6, 7, 8)."
    assert not (tmp_path / "memory.jsonl").exists()
    result = _run(tmp_path, "import", str(source))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 2 notes, skipped 4 lines."
    assert result.stderr == preview.stderr
    for number in (5, 6, 7, 8):
        assert f"skipped line {number}:" in result.stderr
    first, last = _store_records(tmp_path)
    assert first["text"] == "first\r\nsecond"
    assert last["text"] == "last"
    assert last["session"] == "default"
    assert last["tags"] == []


def test_import_csv_requires_text_column(tmp_path):
    source = tmp_path / "notes.csv"
    source.write_text("id,tags\n123,work\n", encoding="utf-8")
    for flags in [(), ("--dry-run",)]:
        result = _run(tmp_path, "import", str(source), *flags)
        assert result.returncode == 2
        assert "'text' column" in result.stderr
        assert not (tmp_path / "memory.jsonl").exists()


def test_import_markdown_round_trips_an_export(tmp_path):
    export = [
        "## Note aaaa1111",
        "",
        "- Timestamp: 2026-01-01T00:00:00+00:00",
        "- Session: work",
        "- Tags: auth, bug",
        "",
        "first note",
        "",
        "## Note bbbb2222",
        "",
        "- Timestamp: 2026-01-02T00:00:00+00:00",
        "- Session: default",
        "- Tags: none",
        "",
        "second note",
        "with a second line",
        "",
    ]
    source = tmp_path / "export.md"
    source.write_text("\n".join(export), encoding="utf-8")
    result = _run(tmp_path, "import", str(source), "--format", "markdown")
    assert result.returncode == 0, result.stderr
    assert "Imported 2 notes" in result.stdout
    records = _store_records(tmp_path)
    assert [r["text"] for r in records] == ["first note", "second note\nwith a second line"]
    assert records[0]["tags"] == ["auth", "bug"]
    assert records[0]["session"] == "work"
    assert records[1]["tags"] == []


def test_import_markdown_is_auto_detected_by_suffix_and_dry_run_writes_nothing(tmp_path):
    source = tmp_path / "notes.md"
    source.write_text(
        "## Note x\n\n- Timestamp: 2026-01-01T00:00:00+00:00\n- Session: s\n- Tags: t\n\nhello\n",
        encoding="utf-8",
    )
    preview = _run(tmp_path, "import", str(source), "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert "Would import 1 notes" in preview.stdout
    assert not (tmp_path / "memory.jsonl").exists()
    result = _run(tmp_path, "import", str(source))
    assert result.returncode == 0, result.stderr
    assert _store_records(tmp_path)[0]["text"] == "hello"


def test_import_markdown_reports_malformed_sections_and_imports_the_rest(tmp_path):
    source = tmp_path / "mixed.md"
    source.write_text(
        "## Note good\n\n- Timestamp: 2026-01-01T00:00:00+00:00\n- Session: s\n- Tags: t\n\n"
        "valid text\n\n## Note broken\n- Bogus: x\n\nbody\n\n",
        encoding="utf-8",
    )
    result = _run(tmp_path, "import", str(source), "--format", "markdown")
    assert result.returncode == 0, result.stderr
    assert "skipped line 10" in result.stderr
    assert [r["text"] for r in _store_records(tmp_path)] == ["valid text"]


def test_import_markdown_keeps_multiple_paragraphs_in_one_note(tmp_path):
    source = tmp_path / "paragraphs.md"
    source.write_text(
        "## Note a\n\n"
        "- Timestamp: 2026-01-01T00:00:00+00:00\n- Session: s\n- Tags: t\n\n"
        "first paragraph\n\nsecond paragraph\nthird line\n\n"
        "## Note b\n\n"
        "- Timestamp: 2026-01-02T00:00:00+00:00\n- Session: s\n- Tags: t\n\n"
        "next note\n",
        encoding="utf-8",
    )
    result = _run(tmp_path, "import", str(source), "--format", "markdown")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 2 notes, skipped 0 lines."
    assert [r["text"] for r in _store_records(tmp_path)] == [
        "first paragraph\n\nsecond paragraph\nthird line",
        "next note",
    ]


def test_import_notion_csv(tmp_path):
    source = Path(__file__).parent / "fixtures" / "notion.csv"
    args = ("import", str(source), "--format", "notion-csv")
    preview = _run(tmp_path, *args, "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert preview.stdout.strip() == "Would import 2 notes, skip 1 lines (4)."
    assert not (tmp_path / "memory.jsonl").exists()
    result = _run(tmp_path, *args)
    assert result.returncode == 0, result.stderr
    first, second = _store_records(tmp_path)
    assert first["text"] == "Plan, Q1\n\nFirst line\nSecond line"
    assert first["tags"] == ["data", "work"]
    assert first["session"] == "team"
    assert second["text"] == "Reading"
    assert second["session"] == "default"


def test_notion_title_headers_and_no_implicit_conversion(tmp_path):
    source = tmp_path / "notes.csv"
    source.write_bytes(b"\xef\xbb\xbf TITLE ,Status\nExample,Open\n")
    assert _run(tmp_path, "import", str(source)).returncode == 2
    args = ("import", str(source), "--format", "notion-csv")
    assert _run(tmp_path, *args).returncode == 0
    assert _store_records(tmp_path)[0]["text"] == "Example"
    for header in ("Status", "Name, NAME"):
        source.write_text(header + "\n", encoding="utf-8")
        assert _run(tmp_path, *args).returncode == 2
    assert len(_store_records(tmp_path)) == 1


def test_import_txt_single_note_stores_default_metadata(tmp_path):
    source = tmp_path / "note.txt"
    source.write_text("fixed login bug\n", encoding="utf-8")
    result = _run(tmp_path, "import", str(source), "--format", "txt")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 1 notes, skipped 0 lines."
    records = _store_records(tmp_path)
    assert len(records) == 1
    assert records[0]["text"] == "fixed login bug"
    assert records[0]["session"] == "default"
    assert records[0]["tags"] == []
    assert len(records[0]["id"]) == 8
    assert records[0]["timestamp"]


def test_import_txt_multiple_notes_and_retrieval(tmp_path):
    source = tmp_path / "memories.txt"
    source.write_text(
        "\n\nfirst memory about auth\n\n\nsecond memory about billing\n\n"
        "third memory\nwith two lines\n\n",
        encoding="utf-8",
    )
    result = _run(tmp_path, "import", str(source), "--format", "txt")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 3 notes, skipped 0 lines."
    records = _store_records(tmp_path)
    assert [r["text"] for r in records] == [
        "first memory about auth",
        "second memory about billing",
        "third memory\nwith two lines",
    ]

    listed = _run(tmp_path, "list", "--reverse")
    assert listed.returncode == 0, listed.stderr
    assert [r["text"] for r in json.loads(listed.stdout)] == [
        "first memory about auth",
        "second memory about billing",
        "third memory\nwith two lines",
    ]

    recalled = _run(tmp_path, "recall", "billing")
    assert recalled.returncode == 0, recalled.stderr
    hits = json.loads(recalled.stdout)
    assert [h["text"] for h in hits] == ["second memory about billing"]


def test_import_txt_empty_and_whitespace_files(tmp_path):
    for name, content in [
        ("empty.txt", ""),
        ("whitespace.txt", "   \n\t\n\n  \r\n"),
    ]:
        source = tmp_path / name
        source.write_text(content, encoding="utf-8")
        result = _run(tmp_path, "import", str(source), "--format", "txt")
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "Imported 0 notes, skipped 0 lines."
        assert not (tmp_path / "memory.jsonl").exists()


def test_import_invalid_format_fails_with_clear_error(tmp_path):
    source = tmp_path / "notes.txt"
    source.write_text("hello\n", encoding="utf-8")
    result = _run(tmp_path, "import", str(source), "--format", "xml")
    assert result.returncode == 2
    assert "invalid choice" in result.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_import_txt_missing_and_unreadable_files(tmp_path):
    missing = _run(tmp_path, "import", str(tmp_path / "missing.txt"), "--format", "txt")
    assert missing.returncode == 2
    assert "error: no such file" in missing.stderr
    assert not (tmp_path / "memory.jsonl").exists()

    directory = tmp_path / "as-dir.txt"
    directory.mkdir()
    dir_result = _run(tmp_path, "import", str(directory), "--format", "txt")
    assert dir_result.returncode == 2
    assert "error: cannot read" in dir_result.stderr
    assert not (tmp_path / "memory.jsonl").exists()

    bad_utf8 = tmp_path / "binary.txt"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x01")
    utf8_result = _run(tmp_path, "import", str(bad_utf8), "--format", "txt")
    assert utf8_result.returncode == 2
    assert "error: cannot read" in utf8_result.stderr
    assert not (tmp_path / "memory.jsonl").exists()


def test_import_txt_requires_explicit_format_leaving_default_unchanged(tmp_path):
    source = tmp_path / "notes.txt"
    source.write_text("plain text line\n", encoding="utf-8")
    default_result = _run(tmp_path, "import", str(source))
    assert default_result.returncode == 0, default_result.stderr
    assert default_result.stdout.strip() == "Imported 0 notes, skipped 1 lines."
    assert "skipped line 1: invalid JSON" in default_result.stderr
    assert not (tmp_path / "memory.jsonl").exists()

    jsonl_txt = tmp_path / "records.txt"
    jsonl_txt.write_text(
        json.dumps({"text": "from jsonl", "session": "s"}) + "\n", encoding="utf-8"
    )
    jsonl_result = _run(tmp_path, "import", str(jsonl_txt))
    assert jsonl_result.returncode == 0, jsonl_result.stderr
    assert jsonl_result.stdout.strip() == "Imported 1 notes, skipped 0 lines."
    assert _store_records(tmp_path)[0]["text"] == "from jsonl"
    assert _store_records(tmp_path)[0]["session"] == "s"

    # Explicit --format txt works regardless of file suffix.
    other = tmp_path / "notes.log"
    other.write_text("explicit format note\n", encoding="utf-8")
    explicit = _run(tmp_path, "import", str(other), "--format", "txt")
    assert explicit.returncode == 0, explicit.stderr
    assert _store_records(tmp_path)[-1]["text"] == "explicit format note"


def test_import_txt_edge_cases_and_dry_run_and_append(tmp_path):
    saved = _run(tmp_path, "remember", "existing note")
    assert saved.returncode == 0, saved.stderr

    source = tmp_path / "edge.txt"
    content = (
        "\ufeffcafé naïve 日本語\r\n\r\n"
        "Decision: use sqlite\r\n  Rationale: zero deps\r\n  Notes: #db, \"quoted\", 'single'\r\n"
        "\r\n"
        '{"not": "parsed as json"}\r\n'
    )
    source.write_bytes(content.encode("utf-8"))

    preview = _run(tmp_path, "import", str(source), "--format", "txt", "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert preview.stdout.strip() == "Would import 3 notes, skip 0 lines."
    assert [r["text"] for r in _store_records(tmp_path)] == ["existing note"]

    result = _run(tmp_path, "import", str(source), "--format", "txt")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Imported 3 notes, skipped 0 lines."
    records = _store_records(tmp_path)
    assert [r["text"] for r in records] == [
        "existing note",
        "café naïve 日本語",
        "Decision: use sqlite\n  Rationale: zero deps\n  Notes: #db, \"quoted\", 'single'",
        '{"not": "parsed as json"}',
    ]


def test_import_txt_compatible_with_show_format_text_output(tmp_path):
    src_store = tmp_path / "src.jsonl"
    dst_store = tmp_path / "dst.jsonl"
    notes = ["alpha note", "beta line one\nbeta line two"]
    ids = []
    for text in notes:
        res = _run(tmp_path, "remember", text, store_path=src_store)
        assert res.returncode == 0, res.stderr
        ids.append(json.loads(res.stdout)["id"])

    exported_blocks = []
    for note_id in ids:
        shown = _run(tmp_path, "show", note_id, "--format", "text", store_path=src_store)
        assert shown.returncode == 0, shown.stderr
        exported_blocks.append(shown.stdout.rstrip("\r\n"))

    plain_file = tmp_path / "exported.txt"
    plain_file.write_text("\n\n".join(exported_blocks) + "\n", encoding="utf-8")

    imported = _run(tmp_path, "import", str(plain_file), "--format", "txt", store_path=dst_store)
    assert imported.returncode == 0, imported.stderr
    assert imported.stdout.strip() == "Imported 2 notes, skipped 0 lines."

    listed = _run(tmp_path, "list", "--reverse", store_path=dst_store)
    assert listed.returncode == 0, listed.stderr
    assert [r["text"] for r in json.loads(listed.stdout)] == notes
