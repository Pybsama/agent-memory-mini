"""Tests for `agent-memory stats` (#219): CLI behaviour and the pure counts."""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from agent_memory import summary as summary_mod


def _run(tmp_path, *args):
    store = tmp_path / "memory.jsonl"
    return subprocess.run(
        [sys.executable, "-m", "agent_memory", "--store", str(store), *args],
        capture_output=True,
        text=True,
        cwd=".",
        env=dict(os.environ),
        check=False,
    )


def _write_store(tmp_path, records):
    store = tmp_path / "memory.jsonl"
    store.write_text(
        "".join(json.dumps(record) + "\n" for record in records),
        encoding="utf-8",
    )
    return store


def _record(record_id, timestamp, session="default", tags=(), **extra):
    record = {
        "id": record_id,
        "timestamp": timestamp,
        "session": session,
        "text": f"note {record_id}",
        "tags": list(tags),
    }
    record.update(extra)
    return record


@pytest.mark.parametrize("create_file", [False, True], ids=["missing-file", "zero-byte-file"])
def test_stats_empty_store_prints_zeros_and_exits_zero(tmp_path, create_file):
    if create_file:
        (tmp_path / "memory.jsonl").touch()
    result = _run(tmp_path, "stats")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "days": None,
        "total_notes": 0,
        "sessions": 0,
        "tags": 0,
        "decision_notes": 0,
        "oldest": None,
        "newest": None,
        "store_size_bytes": 0,
        "by_session": {},
        "by_tag": {},
        "notes_per_day": {},
    }


def test_stats_reports_totals_sessions_tags_decisions_dates_and_size(tmp_path):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    oldest = now - timedelta(days=10)
    middle = now - timedelta(days=2)
    store = _write_store(
        tmp_path,
        [
            _record("a1", oldest.isoformat(), session="auth", tags=["Bug", "auth"]),
            _record(
                "b2",
                middle.isoformat(),
                session="auth",
                tags=["bug"],
                policy_key="login.rate_limit",
                scope="all",
            ),
            _record("c3", now.isoformat(), session="web", tags=["ui"]),
        ],
    )
    result = _run(tmp_path, "stats")
    assert result.returncode == 0, result.stderr
    stats = json.loads(result.stdout)
    assert stats["days"] is None
    assert stats["total_notes"] == 3
    assert stats["sessions"] == 2
    assert stats["tags"] == 3
    assert stats["decision_notes"] == 1
    assert stats["oldest"] == oldest.isoformat()
    assert stats["newest"] == now.isoformat()
    assert stats["store_size_bytes"] == store.stat().st_size
    assert stats["store_size_bytes"] > 0
    assert stats["by_session"] == {"auth": 2, "web": 1}
    assert stats["by_tag"] == {"bug": 2, "auth": 1, "ui": 1}
    assert stats["notes_per_day"] == {
        oldest.date().isoformat(): 1,
        middle.date().isoformat(): 1,
        now.date().isoformat(): 1,
    }


def test_stats_days_limits_counts_and_shows_notes_per_day(tmp_path):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    recent = now - timedelta(days=1)
    store = _write_store(
        tmp_path,
        [
            _record(
                "old1",
                (now - timedelta(days=30)).isoformat(),
                session="old-session",
                tags=["old-tag"],
                policy_key="old.key",
            ),
            _record("new1", recent.isoformat(), session="auth", tags=["bug"]),
            _record("new2", now.isoformat(), session="auth", tags=["bug", "ui"]),
        ],
    )
    result = _run(tmp_path, "stats", "--days", "7")
    assert result.returncode == 0, result.stderr
    stats = json.loads(result.stdout)
    assert stats["days"] == 7
    assert stats["total_notes"] == 2
    assert stats["sessions"] == 1
    assert stats["tags"] == 2
    assert stats["decision_notes"] == 0
    assert stats["oldest"] == recent.isoformat()
    assert stats["newest"] == now.isoformat()
    # The file size is the whole store, not just the window.
    assert stats["store_size_bytes"] == store.stat().st_size
    assert stats["by_session"] == {"auth": 2}
    assert stats["notes_per_day"] == {
        recent.date().isoformat(): 1,
        now.date().isoformat(): 1,
    }


def test_stats_markdown_reports_counts_and_rejects_conflicting_flags(tmp_path):
    for name in ("deploy", "review"):
        saved = _run(tmp_path, "remember", f"note for {name}", "--session", name, "--tags", name)
        assert saved.returncode == 0, saved.stderr

    default = _run(tmp_path, "stats", "--top", "1")
    assert json.loads(default.stdout)["total_notes"] == 2
    markdown = _run(tmp_path, "stats", "--top", "1", "--format", "markdown")
    assert markdown.returncode == 0, markdown.stderr
    assert "# Memory statistics" in markdown.stdout
    assert "- Total notes: 2" in markdown.stdout
    assert "## By session\n\n- deploy: 1\n- Omitted counts: 1" in markdown.stdout
    assert "## Notes per day" in markdown.stdout

    for flag in ("--json", "--by-tag"):
        invalid = _run(tmp_path, "stats", "--format", "markdown", flag)
        assert invalid.returncode == 2
        assert "cannot be combined" in invalid.stderr
        assert invalid.stdout == ""

    
def test_stats_by_session_orders_counts_and_includes_the_default(tmp_path):
    stamp = datetime.now(timezone.utc).isoformat()
        _write_store(
          tmp_path,
          [
              _record("a", stamp, session="zoo"),
              _record("b", stamp, session="work"),
              _record("c", stamp, session=""),
              _record("d", stamp, session="work"),
              _record("e", stamp, session="art"),
              ],
          )
      result = _run(tmp_path, "stats", "--by-session")
      assert result.returncode == 0, result.stderr
      assert result.stdout.splitlines() == ["work: 2", "art: 1", "default: 1", "zoo: 1"]


def test_stats_by_session_limits_the_window_before_ranking(tmp_path):
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    _write_store(
        tmp_path,
        [
            _record("a", stamp, session="other", tags=["bug"]),
            _record("b", stamp, session="other"),
            _record("c", stamp, session="work"),
            _record("d", (now - timedelta(days=30)).isoformat(), session="old"),
        ],
    )
    args = ("stats", "--by-session", "--days", "7", "--top", "1")
    text = _run(tmp_path, *args)
    assert text.returncode == 0, text.stderr
    assert text.stdout.splitlines() == ["other: 2", "(other sessions): 1"]
    compact = _run(tmp_path, *args, "--json")
    assert compact.returncode == 0, compact.stderr
    assert len(compact.stdout.splitlines()) == 1
    assert json.loads(compact.stdout) == {"by_session": {"other": 2}, "other": 1}


def test_stats_by_session_empty_store(tmp_path):
    text = _run(tmp_path, "stats", "--by-session")
    assert text.returncode == 0, text.stderr
    assert text.stdout == "No sessions found.\n"
    compact = _run(tmp_path, "stats", "--by-session", "--json")
    assert compact.returncode == 0, compact.stderr
    assert json.loads(compact.stdout) == {"by_session": {}}


def test_stats_rejects_combining_session_and_tag_breakdowns(tmp_path):
    result = _run(tmp_path, "stats", "--by-tag", "--by-session")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "--by-session" in result.stderr and "--by-tag" in result.stderr


def test_stats_json_prints_same_data_on_one_line(tmp_path):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _write_store(tmp_path, [_record("a1", now.isoformat(), tags=["bug"])])
    pretty = _run(tmp_path, "stats", "--days", "7")
    compact = _run(tmp_path, "stats", "--days", "7", "--json")
    assert pretty.returncode == 0, pretty.stderr
    assert compact.returncode == 0, compact.stderr
    assert len(pretty.stdout.splitlines()) > 1
    assert len(compact.stdout.splitlines()) == 1
    assert json.loads(compact.stdout) == json.loads(pretty.stdout)


def test_stats_top_limits_ranked_breakdowns_without_changing_totals(tmp_path):
    stamp = datetime.now(timezone.utc).isoformat()
    _write_store(
        tmp_path,
        [
            _record("a", stamp, session="z", tags=["z", "other"]),
            _record("b", stamp, session="a", tags=["a", "Other"]),
            _record("c", stamp, session="other", tags=["z", "a", "other"]),
            _record("d", stamp, session="other", tags=["b"], policy_key="test.key"),
        ],
    )
    full = _run(tmp_path, "stats")
    limited = _run(tmp_path, "stats", "--top", "2")
    assert full.returncode == 0, full.stderr
    assert limited.returncode == 0, limited.stderr
    expected = json.loads(full.stdout)
    assert "other" not in expected
    expected["by_session"] = {"other": 2, "a": 1}
    expected["by_tag"] = {"other": 3, "a": 2}
    expected["other"] = {"by_session": 1, "by_tag": 3}
    stats = json.loads(limited.stdout)
    assert stats == expected
    assert list(stats["by_session"]) == ["other", "a"]
    assert list(stats["by_tag"]) == ["other", "a"]


def test_stats_top_applies_after_days_and_preserves_compact_json(tmp_path):
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=30)).isoformat()
    _write_store(
        tmp_path,
        [
            _record("a", old, session="old", tags=["old"]),
            _record("b", old, session="old", tags=["old"]),
            _record("c", now.isoformat(), session="web", tags=["ui"]),
            _record("d", now.isoformat(), session="api", tags=["ui"]),
        ],
    )
    result = _run(tmp_path, "stats", "--days", "7", "--top", "1", "--json")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 1
    stats = json.loads(result.stdout)
    assert stats["total_notes"] == 2
    assert stats["by_session"] == {"api": 1}
    assert stats["by_tag"] == {"ui": 2}
    assert stats["other"] == {"by_session": 1, "by_tag": 0}


def test_stats_top_reports_zero_remainders_for_an_empty_store(tmp_path):
    result = _run(tmp_path, "stats", "--top", "5")
    assert result.returncode == 0, result.stderr
    stats = json.loads(result.stdout)
    assert stats["by_tag"] == stats["by_session"] == {}
    assert stats["other"] == {"by_session": 0, "by_tag": 0}


@pytest.mark.parametrize("top", ["0", "-1"])
def test_stats_rejects_non_positive_top(tmp_path, top):
    result = _run(tmp_path, "stats", "--top", top)
    assert result.returncode == 2
    assert "--top must be a positive integer" in result.stderr
    assert not result.stdout


@pytest.mark.parametrize("days", ["0", "-1"])
def test_stats_rejects_non_positive_days(tmp_path, days):
    result = _run(tmp_path, "stats", "--days", days)
    assert result.returncode == 2
    assert "--days must be a positive integer" in result.stderr


def test_stats_rejects_non_integer_days(tmp_path):
    result = _run(tmp_path, "stats", "--days", "soon")
    assert result.returncode == 2
    assert "invalid int value" in result.stderr


def test_store_stats_counts_unparseable_and_naive_timestamps_safely():
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    records = [
        _record("a1", "not-a-timestamp", session="", tags=[" Bug "], policy_key="  "),
        _record("b2", "2026-12-18T09:00:00", session="auth", tags=["bug"]),
        _record(
            "c3",
            "2026-12-20T09:00:00+00:00",
            session="auth",
            tags=[],
            policy_key="login.rate_limit",
        ),
    ]
    stats = summary_mod.store_stats(records, store_size_bytes=123, now=now)
    assert stats["total_notes"] == 3
    assert stats["sessions"] == 2
    assert stats["by_session"] == {"auth": 2, "default": 1}
    assert stats["tags"] == 1
    assert stats["decision_notes"] == 1
    # The unparseable note counts in the total but has no date to report;
    # the naive timestamp is read as UTC.
    assert stats["oldest"] == "2026-12-18T09:00:00+00:00"
    assert stats["newest"] == "2026-12-20T09:00:00+00:00"
    assert stats["notes_per_day"] == {"2026-12-18": 1, "2026-12-20": 1}
    assert stats["store_size_bytes"] == 123

    # In a --days window the unparseable note drops out, while the
    # future-dated note stays, matching `list --days`.
    windowed = summary_mod.store_stats(records, days=7, store_size_bytes=123, now=now)
    assert windowed["total_notes"] == 2
    assert windowed["decision_notes"] == 1
    assert windowed["notes_per_day"] == {"2026-12-18": 1, "2026-12-20": 1}
