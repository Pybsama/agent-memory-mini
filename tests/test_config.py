"""Config file tests: unit tests for the loader plus CLI subprocess tests.

The CLI tests never pass --store, run with cwd=tmp_path, point
AGENT_MEMORY_WORKSPACES at a temp file so the real workspace config is
never touched, and point HOME at a temp directory so the global config
(~/.config/agent-memory/config.json) is isolated too.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_memory.__main__ import config_file_paths, load_config_file


def _run_cfg(tmp_path, *args, extra_env=None):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = dict(os.environ)
    env["AGENT_MEMORY_WORKSPACES"] = str(tmp_path / "workspaces.json")
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("AGENT_MEMORY_STORE", None)
    env.pop("AGENT_MEMORY_CONFIG", None)
    if extra_env:
        env.update(extra_env)
    if "COVERAGE_PROCESS_START" in env:
        env["COVERAGE_FILE"] = str(Path(__file__).resolve().parent.parent / ".coverage")
    return subprocess.run(
        [sys.executable, "-m", "agent_memory", *args],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
        env=env,
        check=False,
    )


def _write_local_config(tmp_path, data):
    config_dir = tmp_path / ".agent-memory"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.json").write_text(json.dumps(data), encoding="utf-8")


def _write_global_config(tmp_path, data):
    config_dir = tmp_path / "home" / ".config" / "agent-memory"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.json").write_text(json.dumps(data), encoding="utf-8")


# --- unit tests: config file loader ---


def test_load_missing_config_returns_defaults(tmp_path):
    assert load_config_file([tmp_path / "config.json"]) == {
        "store": None,
        "session": None,
    }


def test_load_config_reads_store_and_session(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"store": "custom/memory.jsonl", "session": "work"}),
        encoding="utf-8",
    )
    assert load_config_file([path]) == {
        "store": "custom/memory.jsonl",
        "session": "work",
    }


def test_load_config_ignores_unknown_keys(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"session": "work", "future": True}), encoding="utf-8")
    assert load_config_file([path]) == {"store": None, "session": "work"}


def test_load_config_local_beats_global_per_key(tmp_path):
    global_path = tmp_path / "global.json"
    global_path.write_text(
        json.dumps({"store": "global/memory.jsonl", "session": "global"}),
        encoding="utf-8",
    )
    local_path = tmp_path / "local.json"
    local_path.write_text(json.dumps({"session": "work"}), encoding="utf-8")
    # First path wins per key: local session, global store.
    assert load_config_file([local_path, global_path]) == {
        "store": "global/memory.jsonl",
        "session": "work",
    }


def test_load_config_invalid_json_raises(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        load_config_file([path])


def test_load_config_non_object_raises(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('["store"]', encoding="utf-8")
    with pytest.raises(ValueError, match="must contain a JSON object"):
        load_config_file([path])


@pytest.mark.parametrize("bad", [42, "", "   "])
def test_load_config_invalid_store_raises(tmp_path, bad):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"store": bad}), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid 'store'"):
        load_config_file([path])


@pytest.mark.parametrize("bad", [42, ""])
def test_load_config_invalid_session_raises(tmp_path, bad):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"session": bad}), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid 'session'"):
        load_config_file([path])


def test_config_file_paths_uses_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MEMORY_CONFIG", str(tmp_path / "custom.json"))
    assert config_file_paths() == [tmp_path / "custom.json"]


def test_config_file_paths_default_local_then_global(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_MEMORY_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert config_file_paths() == [
        Path(".agent-memory") / "config.json",
        tmp_path / ".config" / "agent-memory" / "config.json",
    ]


# --- CLI tests: config file behaviour ---


def test_cli_missing_config_means_defaults(tmp_path):
    result = _run_cfg(tmp_path, "remember", "a default note")
    assert result.returncode == 0, result.stderr
    saved = json.loads(result.stdout)
    assert saved["session"] == "default"
    assert (tmp_path / ".agent-memory" / "memory.jsonl").exists()


def test_cli_config_sets_default_store_and_session(tmp_path):
    _write_local_config(tmp_path, {"store": "custom/memory.jsonl", "session": "work"})
    result = _run_cfg(tmp_path, "remember", "project note")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["session"] == "work"
    assert (tmp_path / "custom" / "memory.jsonl").exists()
    assert not (tmp_path / ".agent-memory" / "memory.jsonl").exists()

    result = _run_cfg(tmp_path, "list")
    assert result.returncode == 0, result.stderr
    assert [note["text"] for note in json.loads(result.stdout)] == ["project note"]


def test_cli_config_session_filters_recall_and_list(tmp_path):
    _write_local_config(tmp_path, {"session": "work"})
    assert _run_cfg(tmp_path, "remember", "work note").returncode == 0
    assert _run_cfg(tmp_path, "remember", "home note", "--session", "home").returncode == 0

    result = _run_cfg(tmp_path, "recall", "note")
    assert result.returncode == 0, result.stderr
    assert [note["text"] for note in json.loads(result.stdout)] == ["work note"]

    result = _run_cfg(tmp_path, "list")
    assert result.returncode == 0, result.stderr
    assert [note["text"] for note in json.loads(result.stdout)] == ["work note"]


def test_cli_store_flag_beats_config(tmp_path):
    _write_local_config(tmp_path, {"store": "custom/memory.jsonl", "session": "work"})
    other = tmp_path / "other.jsonl"
    result = _run_cfg(tmp_path, "--store", str(other), "remember", "flag note")
    assert result.returncode == 0, result.stderr
    assert other.exists()
    assert not (tmp_path / "custom" / "memory.jsonl").exists()


def test_cli_env_store_beats_config(tmp_path):
    _write_local_config(tmp_path, {"store": "custom/memory.jsonl", "session": "work"})
    other = tmp_path / "env.jsonl"
    result = _run_cfg(
        tmp_path, "remember", "env note", extra_env={"AGENT_MEMORY_STORE": str(other)}
    )
    assert result.returncode == 0, result.stderr
    assert other.exists()
    assert not (tmp_path / "custom" / "memory.jsonl").exists()


def test_cli_session_flag_beats_config(tmp_path):
    _write_local_config(tmp_path, {"session": "work"})
    result = _run_cfg(tmp_path, "remember", "flag note", "--session", "home")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["session"] == "home"

    result = _run_cfg(tmp_path, "recall", "note", "--session", "home")
    assert result.returncode == 0, result.stderr
    assert [note["text"] for note in json.loads(result.stdout)] == ["flag note"]


def test_cli_invalid_config_json_fails_with_exit_code_2(tmp_path):
    config_dir = tmp_path / ".agent-memory"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.json").write_text("{not json", encoding="utf-8")
    result = _run_cfg(tmp_path, "remember", "a note")
    assert result.returncode == 2
    assert "config file" in result.stderr
    assert "not valid JSON" in result.stderr
    assert result.stdout == ""


def test_cli_invalid_global_config_json_fails(tmp_path):
    config_dir = tmp_path / "home" / ".config" / "agent-memory"
    config_dir.mkdir(parents=True, exist_ok=True)
    config = config_dir / "config.json"
    config.write_text("{broken", encoding="utf-8")
    result = _run_cfg(tmp_path, "list")
    assert result.returncode == 2
    assert "config file" in result.stderr
    assert "not valid JSON" in result.stderr


def test_cli_global_config_used_when_no_local_config(tmp_path):
    _write_global_config(tmp_path, {"store": "global/memory.jsonl", "session": "work"})
    result = _run_cfg(tmp_path, "remember", "global note")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["session"] == "work"
    assert (tmp_path / "global" / "memory.jsonl").exists()


def test_cli_local_config_beats_global_config(tmp_path):
    _write_global_config(tmp_path, {"store": "global/memory.jsonl", "session": "global"})
    _write_local_config(tmp_path, {"session": "work"})
    result = _run_cfg(tmp_path, "remember", "local note")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["session"] == "work"
    # The global store still applies, since the local config sets no store.
    assert (tmp_path / "global" / "memory.jsonl").exists()


def test_cli_config_env_override(tmp_path):
    custom = tmp_path / "custom-config.json"
    custom.write_text(
        json.dumps({"store": "custom/memory.jsonl", "session": "work"}),
        encoding="utf-8",
    )
    result = _run_cfg(
        tmp_path,
        "remember",
        "env config note",
        extra_env={"AGENT_MEMORY_CONFIG": str(custom)},
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["session"] == "work"
    assert (tmp_path / "custom" / "memory.jsonl").exists()


def test_cli_config_show_reports_sources(tmp_path):
    default_res = _run_cfg(tmp_path, "config", "show")
    assert default_res.returncode == 0, default_res.stderr
    assert default_res.stdout.splitlines() == [
        f"store: {Path('.agent-memory') / 'memory.jsonl'} (default)",
        "session: default (default)",
    ]

    _write_global_config(tmp_path, {"store": "global/memory.jsonl", "session": "work"})
    cfg_res = _run_cfg(tmp_path, "config", "show")
    assert cfg_res.returncode == 0, cfg_res.stderr
    assert cfg_res.stdout.splitlines() == [
        f"store: {Path('global/memory.jsonl')} (from config file)",
        "session: work (from config file)",
    ]

    env_res = _run_cfg(
        tmp_path,
        "config",
        "show",
        "--session",
        "review",
        extra_env={"AGENT_MEMORY_STORE": "env/memory.jsonl"},
    )
    assert env_res.returncode == 0, env_res.stderr
    assert env_res.stdout.splitlines() == [
        f"store: {Path('env/memory.jsonl')} (from env var)",
        "session: review (from flag)",
    ]

    flag_res = _run_cfg(tmp_path, "--store", "flag/memory.jsonl", "config", "show")
    assert flag_res.returncode == 0, flag_res.stderr
    assert flag_res.stdout.splitlines()[0] == f"store: {Path('flag/memory.jsonl')} (from flag)"


def test_cli_config_show_json_defaults(tmp_path):
    result = _run_cfg(tmp_path, "config", "show", "--json")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 1
    assert json.loads(result.stdout) == {
        "store": str(Path(".agent-memory") / "memory.jsonl"),
        "store_source": "default",
        "session": "default",
        "session_source": "default",
    }


def test_cli_config_show_json_effective_values_only(tmp_path):
    _write_local_config(tmp_path, {"session": "work", "token": "private-token"})
    result = _run_cfg(
        tmp_path,
        "config",
        "show",
        "--json",
        "--session",
        "review",
        extra_env={"AGENT_MEMORY_STORE": "env/notes.jsonl", "AGENT_MEMORY_PASSPHRASE": "private"},
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "store": str(Path("env/notes.jsonl")),
        "store_source": "from env var",
        "session": "review",
        "session_source": "from flag",
    }


def test_cli_config_show_key_prints_one_effective_value(tmp_path):
    _write_local_config(tmp_path, {"session": "work", "store": "local/memory.jsonl"})
    session = _run_cfg(tmp_path, "config", "show", "session", "--session", "review")
    assert session.returncode == 0, session.stderr
    assert session.stdout == "review\n"

    store = _run_cfg(
        tmp_path,
        "config",
        "show",
        "store",
        "--json",
        extra_env={"AGENT_MEMORY_STORE": "env/notes.jsonl"},
    )
    assert store.returncode == 0, store.stderr
    assert json.loads(store.stdout) == str(Path("env/notes.jsonl"))
    assert len(store.stdout.splitlines()) == 1


def test_cli_config_show_rejects_unknown_key_without_reading_it(tmp_path):
    _write_local_config(tmp_path, {"session": "work", "token": "synthetic-private-value"})
    config = tmp_path / ".agent-memory" / "config.json"
    before = config.read_bytes()
    result = _run_cfg(tmp_path, "config", "show", "token", "--json")

    assert result.returncode == 2
    assert result.stdout == ""
    assert "unknown config key 'token'" in result.stderr
    assert "synthetic-private-value" not in result.stderr
    assert config.read_bytes() == before


def test_cli_config_set_writes_global_or_local_and_rejects_unknown_key(tmp_path):
    res = _run_cfg(tmp_path, "config", "set", "session", "work")
    assert res.returncode == 0, res.stderr
    global_cfg = tmp_path / "home" / ".config" / "agent-memory" / "config.json"
    assert f"Set session to work in {global_cfg}." == res.stdout.strip()
    assert json.loads(global_cfg.read_text(encoding="utf-8")) == {"session": "work"}

    res2 = _run_cfg(tmp_path, "config", "set", "store", "custom/mem.jsonl")
    assert res2.returncode == 0, res2.stderr
    assert json.loads(global_cfg.read_text(encoding="utf-8")) == {
        "session": "work",
        "store": "custom/mem.jsonl",
    }

    bad_key = _run_cfg(tmp_path, "config", "set", "unknown", "val")
    assert bad_key.returncode == 2
    assert "unknown config key" in bad_key.stderr
    assert "store" in bad_key.stderr and "session" in bad_key.stderr
    assert str(global_cfg) in bad_key.stderr

    bad_val = _run_cfg(tmp_path, "config", "set", "session", "   ")
    assert bad_val.returncode == 2
    assert "must not be empty" in bad_val.stderr
    assert "session" in bad_val.stderr and str(global_cfg) in bad_val.stderr
    assert json.loads(global_cfg.read_text(encoding="utf-8"))["session"] == "work"


def test_cli_config_set_rejects_empty_store_without_creating_config(tmp_path):
    config = tmp_path / "custom.json"
    res = _run_cfg(
        tmp_path, "config", "set", "store", "", extra_env={"AGENT_MEMORY_CONFIG": str(config)}
    )
    assert res.returncode == 2
    assert "store" in res.stderr and "file path" in res.stderr
    assert str(config) in res.stderr
    assert not config.exists()


def test_cli_config_set_warns_for_missing_store_parent_but_saves(tmp_path):
    config = tmp_path / "custom.json"
    store = "new-notes/memory.jsonl"
    res = _run_cfg(
        tmp_path, "config", "set", "store", store, extra_env={"AGENT_MEMORY_CONFIG": str(config)}
    )
    assert res.returncode == 0, res.stderr
    assert "warning" in res.stderr and "new-notes" in res.stderr
    assert str(config) in res.stderr
    assert str(config) in res.stdout
    assert json.loads(config.read_text(encoding="utf-8")) == {"store": store}
    assert not (tmp_path / "new-notes").exists()


def test_cli_config_set_checks_expanded_parent_but_keeps_store_spelling(tmp_path):
    store = "~/memory.jsonl"
    res = _run_cfg(tmp_path, "config", "set", "store", store)
    assert res.returncode == 0, res.stderr
    assert res.stderr == ""
    config = tmp_path / "home" / ".config" / "agent-memory" / "config.json"
    assert json.loads(config.read_text(encoding="utf-8")) == {"store": store}


def test_cli_config_unset_removes_key_and_show_reflects_it(tmp_path):
    _write_global_config(
        tmp_path,
        {"store": "global/memory.jsonl", "session": "work", "future": True},
    )
    global_cfg = tmp_path / "home" / ".config" / "agent-memory" / "config.json"

    res = _run_cfg(tmp_path, "config", "unset", "session")
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == f"Unset session in {global_cfg}."
    # The other keys, including the unknown one, are kept.
    assert json.loads(global_cfg.read_text(encoding="utf-8")) == {
        "store": "global/memory.jsonl",
        "future": True,
    }

    show = _run_cfg(tmp_path, "config", "show")
    assert show.returncode == 0, show.stderr
    assert show.stdout.splitlines() == [
        f"store: {Path('global/memory.jsonl')} (from config file)",
        "session: default (default)",
    ]

    res2 = _run_cfg(tmp_path, "config", "unset", "store")
    assert res2.returncode == 0, res2.stderr
    assert json.loads(global_cfg.read_text(encoding="utf-8")) == {"future": True}
    show2 = _run_cfg(tmp_path, "config", "show")
    assert show2.stdout.splitlines() == [
        f"store: {Path('.agent-memory') / 'memory.jsonl'} (default)",
        "session: default (default)",
    ]


def test_cli_config_unset_not_set_exits_0_and_changes_nothing(tmp_path):
    # No config file at all: nothing is created.
    res = _run_cfg(tmp_path, "config", "unset", "store")
    assert res.returncode == 0, res.stderr
    assert "store is not set" in res.stdout
    assert not (tmp_path / ".agent-memory" / "config.json").exists()
    assert not (tmp_path / "home" / ".config" / "agent-memory" / "config.json").exists()

    # A config file without the key is left byte-for-byte unchanged.
    _write_local_config(tmp_path, {"session": "work"})
    local_cfg = tmp_path / ".agent-memory" / "config.json"
    before = local_cfg.read_bytes()
    res2 = _run_cfg(tmp_path, "config", "unset", "store")
    assert res2.returncode == 0, res2.stderr
    assert "store is not set" in res2.stdout
    assert local_cfg.read_bytes() == before


def test_cli_config_unset_unknown_key_fails_with_exit_code_2(tmp_path):
    _write_local_config(tmp_path, {"session": "work"})
    local_cfg = tmp_path / ".agent-memory" / "config.json"
    before = local_cfg.read_bytes()
    res = _run_cfg(tmp_path, "config", "unset", "unknown")
    assert res.returncode == 2
    assert "unknown config key" in res.stderr
    assert local_cfg.read_bytes() == before


def test_cli_config_unset_removes_key_from_local_and_global(tmp_path):
    # Both files set session: unsetting removes it from both, so the
    # global value is not revealed once the local one is gone.
    _write_global_config(tmp_path, {"store": "global/memory.jsonl", "session": "global"})
    _write_local_config(tmp_path, {"session": "work"})

    res = _run_cfg(tmp_path, "config", "unset", "session")
    assert res.returncode == 0, res.stderr
    local_cfg = tmp_path / ".agent-memory" / "config.json"
    global_cfg = tmp_path / "home" / ".config" / "agent-memory" / "config.json"
    assert json.loads(local_cfg.read_text(encoding="utf-8")) == {}
    assert json.loads(global_cfg.read_text(encoding="utf-8")) == {"store": "global/memory.jsonl"}
    show = _run_cfg(tmp_path, "config", "show")
    assert show.stdout.splitlines() == [
        f"store: {Path('global/memory.jsonl')} (from config file)",
        "session: default (default)",
    ]


def test_cli_config_unset_global_key_when_local_file_exists(tmp_path):
    # The local file exists but sets no session; the global session is
    # still the one to remove, and the local file is untouched.
    _write_global_config(tmp_path, {"session": "work"})
    _write_local_config(tmp_path, {"store": "local/memory.jsonl"})
    local_cfg = tmp_path / ".agent-memory" / "config.json"
    before = local_cfg.read_bytes()

    res = _run_cfg(tmp_path, "config", "unset", "session")
    assert res.returncode == 0, res.stderr
    global_cfg = tmp_path / "home" / ".config" / "agent-memory" / "config.json"
    assert json.loads(global_cfg.read_text(encoding="utf-8")) == {}
    assert local_cfg.read_bytes() == before


def test_cli_config_unset_env_override_and_invalid_json(tmp_path):
    custom = tmp_path / "custom-config.json"
    custom.write_text(json.dumps({"session": "work"}), encoding="utf-8")
    env = {"AGENT_MEMORY_CONFIG": str(custom)}
    res = _run_cfg(tmp_path, "config", "unset", "session", extra_env=env)
    assert res.returncode == 0, res.stderr
    assert json.loads(custom.read_text(encoding="utf-8")) == {}

    custom.write_text("{not json", encoding="utf-8")
    bad = _run_cfg(tmp_path, "config", "unset", "session", extra_env=env)
    assert bad.returncode == 2
    assert "not valid JSON" in bad.stderr
    assert custom.read_text(encoding="utf-8") == "{not json"
