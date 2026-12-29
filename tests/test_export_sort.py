"""Tests for `export --sort`: choose the order of exported notes (#438)."""

import json
import os
import subprocess
import sys

import pytest

NOTES = [
    ("middle01", "banana bread recipe", 2, {}),
    ("newest01", "Apple pie recipe", 3, {}),
    ("oldest01", "zucchini soup recipe", 1, {"title": "Cherry tart"}),
]


def _run(tmp_path, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_MEMORY_")}
    return subprocess.run(
        [sys.executable, "-m", "agent_memory", "--store", str(tmp_path / "memory.jsonl"), *args],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        check=False,
    )


@pytest.fixture
def store(tmp_path):
    notes = [
        {
            "id": note_id,
            "timestamp": f"2026-01-{day:02d}T09:00:00+00:00",
            "session": "work",
            "text": text,
            "tags": [],
            **extra,
        }
        for note_id, text, day, extra in NOTES
    ]
    path = tmp_path / "memory.jsonl"
    path.write_text("".join(json.dumps(note) + "\n" for note in notes), encoding="utf-8")
    return path


def _ids(result):
    assert result.returncode == 0, result.stderr
    return [note["id"] for note in json.loads(result.stdout)]


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ((), ["middle01", "newest01", "oldest01"]),
        (("--sort", "date"), ["oldest01", "middle01", "newest01"]),
        (("--sort", "title"), ["newest01", "middle01", "oldest01"]),
    ],
)
def test_export_order(store, tmp_path, options, expected):
    assert _ids(_run(tmp_path, "export", "--format", "json", *options)) == expected


@pytest.mark.parametrize("fmt", ["csv", "jsonl", "markdown", "html", "txt"])
def test_export_sort_applies_to_every_list_format(store, tmp_path, fmt):
    result = _run(tmp_path, "export", "--format", fmt, "--sort", "title")
    assert result.returncode == 0, result.stderr
    positions = [result.stdout.index(text) for text in ("Apple", "banana", "zucchini")]
    assert positions == sorted(positions)


def test_export_sort_combines_with_filters_and_leaves_the_store_unchanged(store, tmp_path):
    before = store.read_bytes()
    result = _run(tmp_path, "export", "--format", "json", "--sort", "date", "--after", "2026-01-02")
    assert _ids(result) == ["middle01", "newest01"]
    assert store.read_bytes() == before


def test_export_sort_rejects_unknown_value_without_writing(store, tmp_path):
    out = tmp_path / "notes.csv"
    result = _run(tmp_path, "export", "--sort", "size", "--out", str(out))
    assert result.returncode == 2
    assert "argument --sort: invalid choice: 'size'" in result.stderr
    assert not out.exists()


@pytest.mark.parametrize("fmt", ["handoff", "obsidian"])
def test_export_sort_rejects_formats_with_their_own_order(store, tmp_path, fmt):
    out = tmp_path / "out"
    result = _run(tmp_path, "export", "--format", fmt, "--sort", "date", "--out", str(out))
    assert result.returncode == 2
    assert f"error: --sort cannot be used with --format {fmt}" in result.stderr
    assert not out.exists()
