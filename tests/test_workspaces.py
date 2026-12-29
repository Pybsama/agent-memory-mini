"""Workspace tests: unit tests for the config layer plus CLI subprocess tests.

The CLI tests point AGENT_MEMORY_WORKSPACES at a temp file so the real
home config is never touched, and run with cwd=tmp_path so the implicit
default store lands in the temp directory.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_memory import workspaces as workspaces_mod


def _config(tmp_path):
    return tmp_path / "workspaces.json"


# --- unit tests: config file ---


def test_config_path_uses_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MEMORY_WORKSPACES", str(tmp_path / "custom.json"))
    assert workspaces_mod.config_path() == tmp_path / "custom.json"


def test_config_path_default_under_home(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_MEMORY_WORKSPACES", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    # Windows resolves ~ from USERPROFILE, not HOME.
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert workspaces_mod.config_path() == tmp_path / ".config" / "agent-memory" / "workspaces.json"


def test_load_missing_config_returns_default(tmp_path):
    assert workspaces_mod.load_config(_config(tmp_path)) == {
        "current": "default",
        "workspaces": {},
    }


def test_add_and_load_roundtrip(tmp_path):
    path = _config(tmp_path)
    store = tmp_path / "proj" / "memory.jsonl"
    created, got = workspaces_mod.add_workspace(path, "myproject", str(store))
    assert created is True
    assert got == str(store)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "current": "default",
        "workspaces": {"myproject": {"store": str(store)}},
    }


def test_add_expands_home_in_store(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    # Windows resolves ~ from USERPROFILE, not HOME.
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    _, store = workspaces_mod.add_workspace(_config(tmp_path), "myproject", "~/proj/memory.jsonl")
    assert store == str(tmp_path / "proj" / "memory.jsonl")


def test_add_creates_parent_dirs(tmp_path):
    path = tmp_path / "deep" / "nested" / "workspaces.json"
    workspaces_mod.add_workspace(path, "myproject", "/tmp/proj/memory.jsonl")
    assert path.exists()


def test_add_updates_existing_workspace(tmp_path):
    path = _config(tmp_path)
    store_a = tmp_path / "a" / "memory.jsonl"
    store_b = tmp_path / "b" / "memory.jsonl"
    assert workspaces_mod.add_workspace(path, "myproject", str(store_a))[0] is True
    created, store = workspaces_mod.add_workspace(path, "myproject", str(store_b))
    assert created is False
    assert store == str(store_b)
    assert workspaces_mod.load_config(path)["workspaces"] == {"myproject": {"store": str(store_b)}}


@pytest.mark.parametrize("name", ["", "   ", "my project", "a/b", "a\\b"])
def test_add_rejects_bad_name(tmp_path, name):
    with pytest.raises(ValueError, match="workspace name"):
        workspaces_mod.add_workspace(_config(tmp_path), name, "/tmp/proj/memory.jsonl")


def test_add_requires_store(tmp_path):
    with pytest.raises(ValueError, match="--store"):
        workspaces_mod.add_workspace(_config(tmp_path), "myproject", "  ")


def test_use_unknown_workspace_raises(tmp_path):
    with pytest.raises(KeyError):
        workspaces_mod.use_workspace(_config(tmp_path), "nope")


def test_use_switches_current_and_returns_store(tmp_path):
    path = _config(tmp_path)
    store = tmp_path / "proj" / "memory.jsonl"
    workspaces_mod.add_workspace(path, "myproject", str(store))
    assert workspaces_mod.use_workspace(path, "myproject") == str(store)
    assert workspaces_mod.load_config(path)["current"] == "myproject"
    assert workspaces_mod.current_store(path) == store


def test_use_default_returns_none_for_implicit_default(tmp_path):
    path = _config(tmp_path)
    workspaces_mod.add_workspace(path, "myproject", "/tmp/proj/memory.jsonl")
    workspaces_mod.use_workspace(path, "myproject")
    assert workspaces_mod.use_workspace(path, "default") is None
    assert workspaces_mod.current_store(path) is None


def test_current_store_none_without_config(tmp_path):
    assert workspaces_mod.current_store(_config(tmp_path)) is None


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[1, 2]",
        '{"current": "", "workspaces": {}}',
        '{"current": "x", "workspaces": []}',
    ],
)
def test_load_corrupt_config_raises(tmp_path, content):
    path = _config(tmp_path)
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        workspaces_mod.load_config(path)


# --- CLI subprocess tests ---


def _run_ws(tmp_path, *args, extra_env=None):
    env = dict(os.environ)
    env["AGENT_MEMORY_WORKSPACES"] = str(_config(tmp_path))
    env.pop("AGENT_MEMORY_STORE", None)
    if extra_env:
        env.update(extra_env)
    if "COVERAGE_PROCESS_START" in env:
        # The coverage subprocess hook writes its data file into the
        # subprocess cwd (tmp_path here), where pytest-cov never combines
        # it. Point it at the repo root instead, as test_cli.py gets
        # for free by running with cwd=".": same .coverage* pattern,
        # gitignored, combined at session end.
        env["COVERAGE_FILE"] = str(Path(__file__).resolve().parent.parent / ".coverage")
    return subprocess.run(
        [sys.executable, "-m", "agent_memory", *args],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
        env=env,
        check=False,
    )


def test_cli_workspace_list_empty_shows_default_marked(tmp_path):
    result = _run_ws(tmp_path, "workspace", "list")
    assert result.returncode == 0, result.stderr
    default_store = str(Path(".agent-memory") / "memory.jsonl")
    assert result.stdout == f"* default ({default_store})\n"


def test_cli_workspace_list_json_empty_and_populated(tmp_path):
    default_store = str(Path(".agent-memory") / "memory.jsonl")
    result = _run_ws(tmp_path, "workspace", "list", "--json")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("\n") == 1
    assert json.loads(result.stdout) == [
        {"name": "default", "store": default_store, "current": True}
    ]

    proj_store = tmp_path / "proj" / "memory.jsonl"
    assert (
        _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(proj_store)).returncode
        == 0
    )
    assert _run_ws(tmp_path, "workspace", "use", "myproject").returncode == 0
    result = _run_ws(tmp_path, "workspace", "list", "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        {"name": "default", "store": default_store, "current": False},
        {"name": "myproject", "store": str(proj_store), "current": True},
    ]


def test_cli_workspace_requires_subcommand(tmp_path):
    result = _run_ws(tmp_path, "workspace")
    assert result.returncode == 2


def test_cli_workspace_add_use_list(tmp_path):
    proj_store = tmp_path / "proj" / "memory.jsonl"

    result = _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(proj_store))
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"Added workspace 'myproject' (store: {proj_store})\n"
    assert json.loads(_config(tmp_path).read_text(encoding="utf-8")) == {
        "current": "default",
        "workspaces": {"myproject": {"store": str(proj_store)}},
    }

    result = _run_ws(tmp_path, "workspace", "use", "myproject")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"Switched to workspace 'myproject' (store: {proj_store})\n"

    result = _run_ws(tmp_path, "workspace", "list")
    assert result.returncode == 0, result.stderr
    default_store = str(Path(".agent-memory") / "memory.jsonl")
    assert result.stdout == (f"  default ({default_store})\n* myproject ({proj_store})\n")


def test_cli_workspace_add_requires_store(tmp_path):
    result = _run_ws(tmp_path, "workspace", "add", "myproject")
    assert result.returncode == 2
    assert "--store" in result.stderr


def test_cli_workspace_add_rejects_bad_name(tmp_path):
    result = _run_ws(tmp_path, "workspace", "add", "bad name", "--store", "/tmp/x/memory.jsonl")
    assert result.returncode == 2
    assert "workspace name" in result.stderr


def test_cli_workspace_use_unknown(tmp_path):
    result = _run_ws(tmp_path, "workspace", "use", "nope")
    assert result.returncode == 2
    assert "unknown workspace 'nope'" in result.stderr
    assert _run_ws(tmp_path, "workspace", "list").stdout.startswith("* default")


def test_cli_workspace_switch_changes_store(tmp_path):
    proj_store = tmp_path / "proj" / "memory.jsonl"
    default_store = tmp_path / ".agent-memory" / "memory.jsonl"

    result = _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(proj_store))
    assert result.returncode == 0, result.stderr
    assert _run_ws(tmp_path, "workspace", "use", "myproject").returncode == 0

    result = _run_ws(tmp_path, "remember", "project note")
    assert result.returncode == 0, result.stderr
    assert proj_store.exists()
    assert not default_store.exists()

    result = _run_ws(tmp_path, "list")
    assert result.returncode == 0, result.stderr
    assert [note["text"] for note in json.loads(result.stdout)] == ["project note"]

    assert _run_ws(tmp_path, "workspace", "use", "default").returncode == 0
    result = _run_ws(tmp_path, "list")
    assert json.loads(result.stdout) == []
    result = _run_ws(tmp_path, "remember", "default note")
    assert result.returncode == 0, result.stderr
    assert default_store.exists()
    result = _run_ws(tmp_path, "list")
    assert [note["text"] for note in json.loads(result.stdout)] == ["default note"]

    assert _run_ws(tmp_path, "workspace", "use", "myproject").returncode == 0
    result = _run_ws(tmp_path, "list")
    assert [note["text"] for note in json.loads(result.stdout)] == ["project note"]


def test_cli_workspace_add_updates_store(tmp_path):
    store_a = tmp_path / "a" / "memory.jsonl"
    store_b = tmp_path / "b" / "memory.jsonl"
    result = _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(store_a))
    assert result.returncode == 0, result.stderr
    result = _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(store_b))
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"Updated workspace 'myproject' (store: {store_b})\n"
    assert _run_ws(tmp_path, "workspace", "use", "myproject").returncode == 0
    assert _run_ws(tmp_path, "remember", "moved note").returncode == 0
    assert store_b.exists()
    assert not store_a.exists()


def test_cli_workspace_add_default_overrides_default_store(tmp_path):
    custom = tmp_path / "custom" / "memory.jsonl"
    assert _run_ws(tmp_path, "workspace", "add", "default", "--store", str(custom)).returncode == 0
    result = _run_ws(tmp_path, "workspace", "list")
    assert result.stdout == f"* default ({custom})\n"
    assert _run_ws(tmp_path, "remember", "custom default note").returncode == 0
    assert custom.exists()
    assert not (tmp_path / ".agent-memory" / "memory.jsonl").exists()


def test_cli_explicit_store_flag_beats_workspace(tmp_path):
    proj_store = tmp_path / "proj" / "memory.jsonl"
    other_store = tmp_path / "other" / "memory.jsonl"
    result = _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(proj_store))
    assert result.returncode == 0, result.stderr
    assert _run_ws(tmp_path, "workspace", "use", "myproject").returncode == 0
    result = _run_ws(tmp_path, "--store", str(other_store), "remember", "flag note")
    assert result.returncode == 0, result.stderr
    assert other_store.exists()
    assert not proj_store.exists()


def test_cli_env_store_beats_workspace(tmp_path):
    proj_store = tmp_path / "proj" / "memory.jsonl"
    env_store = tmp_path / "env" / "memory.jsonl"
    result = _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(proj_store))
    assert result.returncode == 0, result.stderr
    assert _run_ws(tmp_path, "workspace", "use", "myproject").returncode == 0
    result = _run_ws(
        tmp_path, "remember", "env note", extra_env={"AGENT_MEMORY_STORE": str(env_store)}
    )
    assert result.returncode == 0, result.stderr
    assert env_store.exists()
    assert not proj_store.exists()


def test_cli_corrupt_config_fails_cleanly(tmp_path):
    _config(tmp_path).write_text("not json", encoding="utf-8")
    result = _run_ws(tmp_path, "workspace", "list")
    assert result.returncode == 2
    assert "not valid JSON" in result.stderr
    assert "Traceback" not in result.stderr
    result = _run_ws(tmp_path, "list")
    assert result.returncode == 2
    assert "not valid JSON" in result.stderr
    assert "Traceback" not in result.stderr


def test_remove_workspace_unit_and_guards(tmp_path):
    path = _config(tmp_path)
    workspaces_mod.add_workspace(path, "proj", str(tmp_path / "p" / "memory.jsonl"))
    workspaces_mod.use_workspace(path, "proj")
    with pytest.raises(ValueError, match="cannot remove the current workspace"):
        workspaces_mod.remove_workspace(path, "proj")

    workspaces_mod.use_workspace(path, "default")
    workspaces_mod.remove_workspace(path, "proj")
    assert workspaces_mod.load_config(path)["workspaces"] == {}

    with pytest.raises(KeyError):
        workspaces_mod.remove_workspace(path, "missing")


def test_cli_workspace_remove_and_errors(tmp_path):
    proj_store = tmp_path / "proj" / "memory.jsonl"
    added = _run_ws(tmp_path, "workspace", "add", "old-project", "--store", str(proj_store))
    assert added.returncode == 0
    assert _run_ws(tmp_path, "workspace", "use", "old-project").returncode == 0

    active = _run_ws(tmp_path, "workspace", "remove", "old-project")
    assert active.returncode == 2
    assert "cannot remove the current workspace" in active.stderr

    assert _run_ws(tmp_path, "workspace", "use", "default").returncode == 0
    removed = _run_ws(tmp_path, "workspace", "remove", "old-project")
    assert removed.returncode == 0, removed.stderr
    assert removed.stdout == "Removed workspace old-project.\n"
    assert workspaces_mod.load_config(_config(tmp_path))["workspaces"] == {}

    unknown = _run_ws(tmp_path, "workspace", "remove", "old-project")
    assert unknown.returncode == 2
    assert "unknown workspace 'old-project'" in unknown.stderr


def test_current_workspace_unit(tmp_path):
    path = _config(tmp_path)
    assert workspaces_mod.current_workspace(path) is None

    store = tmp_path / "proj" / "memory.jsonl"
    workspaces_mod.add_workspace(path, "myproject", str(store))
    # Added but not selected: the implicit default is still current.
    assert workspaces_mod.current_workspace(path) is None

    workspaces_mod.use_workspace(path, "myproject")
    assert workspaces_mod.current_workspace(path) == ("myproject", str(store))

    workspaces_mod.use_workspace(path, "default")
    assert workspaces_mod.current_workspace(path) is None

    custom = tmp_path / "custom" / "memory.jsonl"
    workspaces_mod.add_workspace(path, "default", str(custom))
    assert workspaces_mod.current_workspace(path) == ("default", str(custom))


def test_current_workspace_dangling_current_raises(tmp_path):
    path = _config(tmp_path)
    path.write_text('{"current": "ghost", "workspaces": {}}', encoding="utf-8")
    with pytest.raises(ValueError, match="current workspace 'ghost' is not configured"):
        workspaces_mod.current_workspace(path)
    # Store resolution keeps its existing fallback for a dangling name.
    assert workspaces_mod.current_store(path) is None


def test_cli_workspace_current(tmp_path):
    proj_store = tmp_path / "proj" / "memory.jsonl"
    assert (
        _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(proj_store)).returncode
        == 0
    )
    assert _run_ws(tmp_path, "workspace", "use", "myproject").returncode == 0

    result = _run_ws(tmp_path, "workspace", "current")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"myproject (store: {proj_store})\n"

    result = _run_ws(tmp_path, "workspace", "current", "--json")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("\n") == 1
    assert json.loads(result.stdout) == {"workspace": "myproject", "store": str(proj_store)}


def test_cli_workspace_current_none_configured(tmp_path):
    result = _run_ws(tmp_path, "workspace", "current")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "No current workspace configured.\n"
    # Asking must not create the config file.
    assert not _config(tmp_path).exists()

    result = _run_ws(tmp_path, "workspace", "current", "--json")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("\n") == 1
    assert json.loads(result.stdout) == {"workspace": None, "store": None}


def test_cli_workspace_current_explicit_default(tmp_path):
    custom = tmp_path / "custom" / "memory.jsonl"
    assert _run_ws(tmp_path, "workspace", "add", "default", "--store", str(custom)).returncode == 0
    result = _run_ws(tmp_path, "workspace", "current")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"default (store: {custom})\n"
    result = _run_ws(tmp_path, "workspace", "current", "--json")
    assert json.loads(result.stdout) == {"workspace": "default", "store": str(custom)}


def test_cli_workspace_current_dangling_and_corrupt_config(tmp_path):
    _config(tmp_path).write_text('{"current": "ghost", "workspaces": {}}', encoding="utf-8")
    for args in (("workspace", "current"), ("workspace", "current", "--json")):
        result = _run_ws(tmp_path, *args)
        assert result.returncode == 2
        assert "current workspace 'ghost' is not configured" in result.stderr
        assert "Traceback" not in result.stderr

    _config(tmp_path).write_text("not json", encoding="utf-8")
    result = _run_ws(tmp_path, "workspace", "current")
    assert result.returncode == 2
    assert "not valid JSON" in result.stderr
    assert "Traceback" not in result.stderr


def test_rename_workspace_unit_and_guards(tmp_path):
    path = _config(tmp_path)
    store = tmp_path / "proj" / "memory.jsonl"
    other = tmp_path / "other" / "memory.jsonl"
    workspaces_mod.add_workspace(path, "myproject", str(store))
    workspaces_mod.add_workspace(path, "other", str(other))
    workspaces_mod.use_workspace(path, "myproject")

    assert workspaces_mod.rename_workspace(path, "myproject", "renamed") == str(store)
    config = workspaces_mod.load_config(path)
    assert config["current"] == "renamed"
    assert config["workspaces"] == {
        "renamed": {"store": str(store)},
        "other": {"store": str(other)},
    }

    before = path.read_text(encoding="utf-8")
    with pytest.raises(KeyError):
        workspaces_mod.rename_workspace(path, "missing", "new-name")
    with pytest.raises(ValueError, match="already exists"):
        workspaces_mod.rename_workspace(path, "renamed", "other")
    with pytest.raises(ValueError, match="already exists"):
        workspaces_mod.rename_workspace(path, "renamed", "renamed")
    with pytest.raises(ValueError, match="already exists"):
        workspaces_mod.rename_workspace(path, "renamed", "default")
    with pytest.raises(ValueError, match="must not contain spaces"):
        workspaces_mod.rename_workspace(path, "renamed", "bad name")
    assert path.read_text(encoding="utf-8") == before


def test_rename_non_current_keeps_current_pointer(tmp_path):
    path = _config(tmp_path)
    workspaces_mod.add_workspace(path, "myproject", str(tmp_path / "p" / "memory.jsonl"))
    workspaces_mod.rename_workspace(path, "myproject", "renamed")
    config = workspaces_mod.load_config(path)
    assert config["current"] == "default"
    assert list(config["workspaces"]) == ["renamed"]


def test_cli_workspace_rename(tmp_path):
    proj_store = tmp_path / "proj" / "memory.jsonl"
    assert (
        _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(proj_store)).returncode
        == 0
    )
    assert _run_ws(tmp_path, "workspace", "use", "myproject").returncode == 0

    renamed = _run_ws(tmp_path, "workspace", "rename", "myproject", "renamed")
    assert renamed.returncode == 0, renamed.stderr
    assert renamed.stdout == f"Renamed workspace 'myproject' to 'renamed' (store: {proj_store})\n"

    current = _run_ws(tmp_path, "workspace", "current")
    assert current.stdout == f"renamed (store: {proj_store})\n"
    listed = _run_ws(tmp_path, "workspace", "list")
    assert f"* renamed ({proj_store})" in listed.stdout
    assert "myproject" not in listed.stdout


def test_cli_workspace_rename_errors_change_nothing(tmp_path):
    proj_store = tmp_path / "proj" / "memory.jsonl"
    other_store = tmp_path / "other" / "memory.jsonl"
    assert (
        _run_ws(tmp_path, "workspace", "add", "myproject", "--store", str(proj_store)).returncode
        == 0
    )
    assert (
        _run_ws(tmp_path, "workspace", "add", "other", "--store", str(other_store)).returncode == 0
    )
    before = _config(tmp_path).read_text(encoding="utf-8")

    unknown = _run_ws(tmp_path, "workspace", "rename", "missing", "new-name")
    assert unknown.returncode == 2
    assert "unknown workspace 'missing'" in unknown.stderr

    taken = _run_ws(tmp_path, "workspace", "rename", "myproject", "other")
    assert taken.returncode == 2
    assert "already exists" in taken.stderr
    assert "Traceback" not in taken.stderr
    assert _config(tmp_path).read_text(encoding="utf-8") == before

    _config(tmp_path).write_text("not json", encoding="utf-8")
    corrupt = _run_ws(tmp_path, "workspace", "rename", "myproject", "renamed")
    assert corrupt.returncode == 2
    assert "not valid JSON" in corrupt.stderr
    assert "Traceback" not in corrupt.stderr


def test_cli_workspace_list_sort(tmp_path):
    for name, store in (("zeta", "a.jsonl"), ("alpha", "z.jsonl")):
        result = _run_ws(tmp_path, "workspace", "add", name, "--store", str(tmp_path / store))
        assert result.returncode == 0, result.stderr
    result = _run_ws(tmp_path, "workspace", "use", "zeta")
    assert result.returncode == 0, result.stderr

    default = _run_ws(tmp_path, "workspace", "list", "--json")
    assert [row["name"] for row in json.loads(default.stdout)] == ["default", "alpha", "zeta"]

    by_name = _run_ws(tmp_path, "workspace", "list", "--sort", "name")
    assert by_name.returncode == 0, by_name.stderr
    assert [line[2:].split(" (", 1)[0] for line in by_name.stdout.splitlines()] == [
        "alpha",
        "default",
        "zeta",
    ]

    by_store = _run_ws(tmp_path, "workspace", "list", "--sort", "store", "--json")
    assert by_store.returncode == 0, by_store.stderr
    assert [row["name"] for row in json.loads(by_store.stdout) if row["name"] != "default"] == [
        "zeta",
        "alpha",
    ]

    by_current = _run_ws(tmp_path, "workspace", "list", "--sort", "current", "--json")
    assert by_current.returncode == 0, by_current.stderr
    assert [row["name"] for row in json.loads(by_current.stdout)] == ["zeta", "alpha", "default"]

    invalid = _run_ws(tmp_path, "workspace", "list", "--sort", "unknown")
    assert invalid.returncode == 2
    assert "invalid choice" in invalid.stderr
    assert _run_ws(tmp_path, "workspace", "list", "--json").stdout == default.stdout
