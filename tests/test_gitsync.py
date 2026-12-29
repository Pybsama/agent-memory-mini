"""Git-backed sync tests: init --git, per-write commits, sync, conflicts.

Most tests drive the CLI as a subprocess against a local bare remote,
exactly as a user syncing between two machines would. Unit tests cover
the three-way union merge of store lines.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agent_memory import gitsync as gitsync_mod


def _run(tmp_path, *args, store_path=None, cwd=None, env=None):
    run_env = dict(os.environ)
    run_env.pop("AGENT_MEMORY_STORE", None)
    if env:
        run_env.update(env)
    cmd = [sys.executable, "-m", "agent_memory"]
    if store_path is not None:
        cmd += ["--store", str(store_path)]
    cmd += list(args)
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        cwd=str(cwd or tmp_path),
        env=run_env,
        input="",
        check=False,
    )


def _git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _git_commit(repo, message):
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        message,
    )


def _notes(store_path):
    return [
        json.loads(line)["text"]
        for line in Path(store_path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _commit_count(repo):
    return int(_git(repo, "rev-list", "--count", "HEAD").stdout.strip())


def _rmtree(path):
    """Remove a tree, clearing read-only flags first.

    Git marks pack files read-only, so a plain shutil.rmtree fails with
    PermissionError on Windows.
    """

    def _onerror(func, p, _exc_info):
        os.chmod(p, 0o700)
        func(p)

    shutil.rmtree(path, onerror=_onerror)


def _bare_remote(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    return remote


def _remember(tmp_path, text, store_path=None):
    result = _run(tmp_path, "remember", text, store_path=store_path)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


# --- merge_store_lines unit tests ---


def _line(note_id, text, **extra):
    return json.dumps({"id": note_id, "text": text, **extra})


def test_merge_union_of_appends_from_both_sides():
    base = _line("a1", "base") + "\n"
    local = base + _line("b2", "from local") + "\n"
    remote = base + _line("c3", "from remote") + "\n"
    merged = gitsync_mod.merge_store_lines(base, local, remote)
    assert [json.loads(line)["id"] for line in merged.splitlines()] == ["a1", "b2", "c3"]


def test_merge_respects_a_deletion_on_one_side():
    base = _line("a1", "keep") + "\n" + _line("b2", "drop me") + "\n"
    local = _line("a1", "keep") + "\n"  # deleted locally
    remote = base + _line("c3", "added remotely") + "\n"
    merged = gitsync_mod.merge_store_lines(base, local, remote)
    assert [json.loads(line)["id"] for line in merged.splitlines()] == ["a1", "c3"]


def test_merge_respects_a_deletion_on_the_remote_side():
    base = _line("a1", "keep") + "\n" + _line("b2", "drop me") + "\n"
    remote = _line("a1", "keep") + "\n"  # deleted remotely
    merged = gitsync_mod.merge_store_lines(base, base, remote)
    assert [json.loads(line)["id"] for line in merged.splitlines()] == ["a1"]


def test_merge_one_sided_edit_wins():
    base = _line("a1", "old") + "\n"
    local = _line("a1", "new text") + "\n"
    merged = gitsync_mod.merge_store_lines(base, local, base)
    assert json.loads(merged)["text"] == "new text"


def test_merge_remote_sided_edit_wins():
    base = _line("a1", "old") + "\n"
    remote = _line("a1", "new text") + "\n"
    merged = gitsync_mod.merge_store_lines(base, base, remote)
    assert json.loads(merged)["text"] == "new text"


def test_merge_same_note_edited_both_sides_newest_wins():
    base = _line("a1", "old", recorded_at="2026-12-01T10:00:00+00:00") + "\n"
    local = _line("a1", "edited locally", updated_at="2026-12-02T10:00:00+00:00") + "\n"
    remote = _line("a1", "edited remotely", updated_at="2026-12-03T10:00:00+00:00") + "\n"
    merged, resolved = gitsync_mod.merge_store_lines_report(base, local, remote)
    assert json.loads(merged)["text"] == "edited remotely"
    assert resolved == ["a1"]
    # And the other way round: the newer local edit wins.
    merged, resolved = gitsync_mod.merge_store_lines_report(base, remote, local)
    assert json.loads(merged)["text"] == "edited remotely"
    assert resolved == ["a1"]


def test_merge_same_note_edited_both_sides_tie_keeps_local():
    base = _line("a1", "old") + "\n"
    local = _line("a1", "edited locally") + "\n"
    remote = _line("a1", "edited remotely") + "\n"
    merged, resolved = gitsync_mod.merge_store_lines_report(base, local, remote)
    assert json.loads(merged)["text"] == "edited locally"
    assert resolved == ["a1"]


def test_merge_delete_on_one_side_edit_on_other_keeps_the_edit():
    base = _line("a1", "old") + "\n" + _line("b2", "keep") + "\n"
    local = _line("b2", "keep") + "\n"  # a1 deleted locally
    remote = _line("a1", "edited remotely") + "\n" + _line("b2", "keep") + "\n"
    merged = gitsync_mod.merge_store_lines(base, local, remote)
    assert [json.loads(line)["text"] for line in merged.splitlines()] == [
        "keep",
        "edited remotely",
    ]
    # Mirror image: deleted remotely, edited locally.
    merged = gitsync_mod.merge_store_lines(base, remote, local)
    assert "edited remotely" in merged


def test_merge_without_a_common_base_unions_both_sides():
    merged = gitsync_mod.merge_store_lines(
        "", _line("a1", "local") + "\n", _line("b2", "remote") + "\n"
    )
    assert [json.loads(line)["id"] for line in merged.splitlines()] == ["a1", "b2"]


def test_merge_skips_blank_lines_and_keeps_unparsable_lines():
    base = "\n" + _line("a1", "base") + "\n" + "not json\n"
    local = base + _line("b2", "added") + "\n"
    merged = gitsync_mod.merge_store_lines(base, local, base)
    assert "not json" in merged
    assert [json.loads(line)["id"] for line in merged.splitlines() if line.startswith("{")] == [
        "a1",
        "b2",
    ]


def test_merge_duplicate_id_keeps_the_latest_line():
    base = _line("a1", "base") + "\n"
    local = _line("a1", "first") + "\n" + _line("a1", "second") + "\n"
    merged = gitsync_mod.merge_store_lines(base, local, base)
    assert merged.splitlines() == [_line("a1", "second")]


# --- CLI tests ---


def test_init_git_creates_repo_and_initial_commit(tmp_path):
    result = _run(tmp_path, "init", "--git")
    assert result.returncode == 0, result.stderr
    assert "(git-backed)" in result.stdout
    repo = tmp_path / ".agent-memory"
    assert (repo / ".git").exists()
    assert (repo / "memory.jsonl").exists()
    assert _commit_count(repo) == 1
    assert _git(repo, "ls-files").stdout.strip() == "memory.jsonl"


def test_init_git_twice_is_a_noop_and_remote_can_change(tmp_path):
    first = _bare_remote(tmp_path)
    second = tmp_path / "second.git"
    subprocess.run(["git", "init", "--bare", "-q", str(second)], check=True)
    repo = tmp_path / ".agent-memory"
    assert _run(tmp_path, "init", "--git", "--remote", str(first)).returncode == 0
    assert _commit_count(repo) == 1
    result = _run(tmp_path, "init", "--git", "--remote", str(second))
    assert result.returncode == 0, result.stderr
    assert _commit_count(repo) == 1  # nothing new to commit
    assert _git(repo, "remote", "get-url", "origin").stdout.strip() == str(second)


def test_init_git_remote_sets_origin(tmp_path):
    remote = _bare_remote(tmp_path)
    result = _run(tmp_path, "init", "--git", "--remote", str(remote))
    assert result.returncode == 0, result.stderr
    assert _git(tmp_path / ".agent-memory", "remote", "get-url", "origin").stdout.strip() == str(
        remote
    )


def test_remote_without_git_is_an_error(tmp_path):
    result = _run(tmp_path, "init", "--remote", "https://example.com/x.git")
    assert result.returncode == 2
    assert "--remote needs --git" in result.stderr


def test_each_write_creates_a_commit(tmp_path):
    _run(tmp_path, "init", "--git")
    repo = tmp_path / ".agent-memory"
    _remember(tmp_path, "first note")
    _remember(tmp_path, "second note")
    assert _commit_count(repo) == 3
    messages = _git(repo, "log", "--format=%s").stdout.splitlines()
    assert messages[0].startswith("remember")
    assert "second note" in messages[0]
    note = _remember(tmp_path, "third note")
    assert _run(tmp_path, "forget", note["id"]).returncode == 0
    assert _commit_count(repo) == 5
    assert _git(repo, "log", "--format=%s", "-1").stdout.startswith("forget")


def test_store_inside_a_project_repo_is_not_git_backed(tmp_path):
    _git(tmp_path, "init", "-q")
    store = tmp_path / ".agent-memory" / "memory.jsonl"
    assert gitsync_mod.is_git_backed(store) is False
    _remember(tmp_path, "a note")
    # No commit was made into the project repo, and the store is untracked there.
    assert _git(tmp_path, "rev-list", "--count", "HEAD", check=False).returncode != 0
    assert ".agent-memory" in _git(tmp_path, "status", "--porcelain").stdout


def test_sync_without_remote_reports_a_clear_error(tmp_path):
    _run(tmp_path, "init", "--git")
    result = _run(tmp_path, "sync")
    assert result.returncode == 1
    assert "no remote" in result.stderr


def test_sync_without_git_backed_store_reports_a_clear_error(tmp_path):
    _run(tmp_path, "init")
    result = _run(tmp_path, "sync")
    assert result.returncode == 1
    assert "init --git" in result.stderr


def test_sync_pushes_to_a_bare_remote_and_a_clone_sees_the_notes(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "synced note")
    result = _run(tmp_path, "sync")
    assert result.returncode == 0, result.stderr
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    assert _notes(clone / "memory.jsonl") == ["synced note"]
    result = _run(tmp_path, "sync")
    assert result.returncode == 0, result.stderr
    assert "Already up to date" in result.stdout


def test_sync_fetch_failure_reports_a_clear_error(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "a note")
    assert _run(tmp_path, "sync").returncode == 0
    _rmtree(remote)
    result = _run(tmp_path, "sync")
    assert result.returncode == 1
    assert "could not fetch" in result.stderr


def test_sync_pulls_notes_added_on_another_machine(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "first note")
    assert _run(tmp_path, "sync").returncode == 0
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    clone_store = clone / "memory.jsonl"
    _remember(tmp_path, "second note")
    assert _run(tmp_path, "sync").returncode == 0
    result = _run(tmp_path, "sync", store_path=clone_store)
    assert result.returncode == 0, result.stderr
    assert _notes(clone_store) == ["first note", "second note"]


def test_sync_merges_divergent_appends_without_losing_data(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "base note")
    assert _run(tmp_path, "sync").returncode == 0
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    clone_store = clone / "memory.jsonl"
    local_store = tmp_path / ".agent-memory" / "memory.jsonl"
    _remember(tmp_path, "note from B", store_path=clone_store)
    _remember(tmp_path, "note from A")
    assert _run(tmp_path, "sync").returncode == 0
    result = _run(tmp_path, "sync", store_path=clone_store)
    assert result.returncode == 0, result.stderr
    assert "Merged" in result.stdout
    assert _notes(clone_store) == ["base note", "note from B", "note from A"]
    # The other side picks the merged result up on its next sync.
    assert _run(tmp_path, "sync").returncode == 0
    assert _notes(local_store) == ["base note", "note from B", "note from A"]


def test_sync_merges_unrelated_histories(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "note from A")
    assert _run(tmp_path, "sync").returncode == 0
    other = tmp_path / "other-machine"
    other.mkdir()
    assert _run(other, "init", "--git", "--remote", str(remote)).returncode == 0
    _remember(other, "note from B")
    result = _run(other, "sync")
    assert result.returncode == 0, result.stderr
    assert _git(other / ".agent-memory", "log", "--format=%s", "-1").stdout.startswith(
        "Merge remote memory changes"
    )
    assert sorted(_notes(other / ".agent-memory" / "memory.jsonl")) == [
        "note from A",
        "note from B",
    ]
    assert _run(tmp_path, "sync").returncode == 0
    assert sorted(_notes(tmp_path / ".agent-memory" / "memory.jsonl")) == [
        "note from A",
        "note from B",
    ]


def test_sync_clean_merge_when_changes_do_not_overlap(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    first = _remember(tmp_path, "note one")
    for text in ("note two", "note three", "note four", "note five", "note six"):
        _remember(tmp_path, text)
    assert _run(tmp_path, "sync").returncode == 0
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    clone_store = clone / "memory.jsonl"
    assert _run(tmp_path, "forget", first["id"]).returncode == 0
    assert _run(tmp_path, "sync").returncode == 0
    _remember(tmp_path, "note seven", store_path=clone_store)
    result = _run(tmp_path, "sync", store_path=clone_store)
    assert result.returncode == 0, result.stderr
    assert "Merged" in result.stdout
    # Git merged this one itself (no union fallback): the merge commit
    # carries git's default message, not the union-merge message.
    assert _git(clone, "log", "--format=%s", "-1").stdout.startswith("Merge remote-tracking branch")
    assert _notes(clone_store) == [
        "note two",
        "note three",
        "note four",
        "note five",
        "note six",
        "note seven",
    ]


def _edit_first_note(store_path, new_text):
    lines = [json.loads(line) for line in Path(store_path).read_text(encoding="utf-8").splitlines()]
    lines[0]["text"] = new_text
    Path(store_path).write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
    return lines[0]["id"]


def test_sync_same_note_edited_both_sides_keeps_newest_and_reports_it(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "base note")
    assert _run(tmp_path, "sync").returncode == 0
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    clone_store = clone / "memory.jsonl"
    local_store = tmp_path / ".agent-memory" / "memory.jsonl"
    note_id = _edit_first_note(local_store, "edited on A")
    _git_commit(tmp_path / ".agent-memory", "edit on A")
    assert _run(tmp_path, "sync").returncode == 0
    _edit_first_note(clone_store, "edited on B")
    lines = [json.loads(line) for line in clone_store.read_text(encoding="utf-8").splitlines()]
    lines[0]["updated_at"] = "2999-01-01T00:00:00+00:00"  # B edited last
    clone_store.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
    _git_commit(clone, "edit on B")
    result = _run(tmp_path, "sync", store_path=clone_store)
    assert result.returncode == 0, result.stderr
    assert "newest version" in result.stdout
    assert note_id in result.stdout
    assert _notes(clone_store) == ["edited on B"]  # newest wins, note kept
    # The merge was pushed: syncing A pulls the winning version.
    assert _run(tmp_path, "sync").returncode == 0
    assert _notes(local_store) == ["edited on B"]


def test_sync_conflict_in_another_file_aborts(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "base note")
    assert _run(tmp_path, "sync").returncode == 0
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    clone_store = clone / "memory.jsonl"
    local_repo = tmp_path / ".agent-memory"
    (local_repo / "other.txt").write_text("version A", encoding="utf-8")
    _git_commit(local_repo, "other file on A")
    assert _run(tmp_path, "sync").returncode == 0
    (clone / "other.txt").write_text("version B", encoding="utf-8")
    _git_commit(clone, "other file on B")
    before = clone_store.read_bytes()
    result = _run(tmp_path, "sync", store_path=clone_store)
    assert result.returncode == 1
    assert "conflict" in result.stderr
    assert "other.txt" in result.stderr
    assert clone_store.read_bytes() == before


def test_sync_push_failure_reports_a_clear_error(tmp_path):
    # A non-bare remote rejects pushes to its checked-out branch, while
    # fetch still works: sync must report the failed push clearly.
    remote = tmp_path / "remote-dir"
    subprocess.run(["git", "init", "-q", str(remote)], check=True)
    (remote / "README").write_text("remote", encoding="utf-8")
    _git_commit(remote, "remote initial commit")
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "a note")
    result = _run(tmp_path, "sync")
    assert result.returncode == 1
    assert "could not push" in result.stderr
    # The merge commit is local now, so the next sync fails on the plain push.
    result = _run(tmp_path, "sync")
    assert result.returncode == 1
    assert "push" in result.stderr


@pytest.mark.parametrize("command", [["init", "--git"], ["sync"], ["sync", "--status"]])
def test_git_not_installed_fails_with_a_clear_error(tmp_path, command):
    _run(tmp_path, "init", "--git")  # set up a git-backed store with git present
    empty_dir = tmp_path / "empty-bin"
    empty_dir.mkdir()
    result = _run(tmp_path, *command, env={"PATH": str(empty_dir)})
    assert result.returncode != 0
    assert "git is not installed" in result.stderr


def test_sync_dry_run_previews_first_push_without_writing(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote)
    repo = store.parent
    _append_note(store, "a1", "a pending note")
    before = store.read_bytes()
    head = _git(repo, "rev-parse", "HEAD").stdout
    index = (repo / ".git" / "index").read_bytes()
    result = _run(tmp_path, "sync", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "Would commit" in result.stdout
    assert "Would push" in result.stdout
    assert "no fetch" in result.stdout
    assert store.read_bytes() == before
    assert _git(repo, "rev-parse", "HEAD").stdout == head
    assert (repo / ".git" / "index").read_bytes() == index
    assert not (repo / ".git" / "FETCH_HEAD").exists()
    assert not _git(remote, "for-each-ref").stdout

    # A regular sync still commits the pending store and pushes it.
    assert _run(tmp_path, "sync").returncode == 0
    assert _git(remote, "rev-parse", "HEAD").stdout == _git(repo, "rev-parse", "HEAD").stdout
    assert _git(repo, "rev-parse", "HEAD").stdout != head
    _remember(tmp_path, "one local commit")
    assert "1 ahead" in gitsync_mod.preview_sync(store)
    assert _commit_count(remote) == 2


def test_sync_dry_run_uses_last_fetched_branch_and_only_counts_store_changes(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote)
    gitsync_mod.sync_store(store)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    other = clone / store.name
    (clone / "scratch.txt").write_text("unrelated", encoding="utf-8")
    _append_note(store, "a1", "on remote")
    gitsync_mod.sync_store(store)
    # The other machine's new commit is unknown until an explicit fetch.
    assert "up to date" in gitsync_mod.preview_sync(other)
    _git(clone, "fetch", "-q", "origin")
    assert "Would fast-forward" in gitsync_mod.preview_sync(other)
    _append_note(other, "b2", "pending locally")
    plan = gitsync_mod.preview_sync(other)
    assert "Would commit" in plan
    assert "Would merge" in plan
    assert _notes(other) == ["pending locally"]
    assert _notes(store) == ["on remote"]
    assert _commit_count(clone) == 1


@pytest.mark.parametrize(
    ("flag", "error"),
    [("--status", "not allowed with argument"), ("--json", "--json needs --status")],
)
def test_sync_dry_run_rejects_invalid_combinations_before_writing(tmp_path, flag, error):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote)
    _append_note(store, "a1", "not committed")
    result = _run(tmp_path, "sync", "--dry-run", flag)
    assert result.returncode == 2
    assert error in result.stderr
    assert _commit_count(store.parent) == 1
    assert not _git(remote, "for-each-ref").stdout


def test_sync_dry_run_needs_a_git_backed_store_with_a_remote(tmp_path):
    result = _run(tmp_path, "sync", "--dry-run")
    assert result.returncode == 1
    assert "init --git" in result.stderr
    store = _direct_store(tmp_path)
    _append_note(store, "a1", "not committed")
    result = _run(tmp_path, "sync", "--dry-run")
    assert result.returncode == 1
    assert "no remote" in result.stderr
    assert _commit_count(store.parent) == 1


def test_sync_dry_run_requires_a_branch_with_a_commit(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote)
    _git(store.parent, "checkout", "-q", "--detach", "HEAD")
    with pytest.raises(gitsync_mod.GitError, match="detached HEAD"):
        gitsync_mod.preview_sync(store)
    _git(store.parent, "checkout", "-q", "--orphan", "empty")
    with pytest.raises(gitsync_mod.GitError, match="first local commit"):
        gitsync_mod.preview_sync(store)


def test_sync_status_reports_branch_ahead_behind_and_clean(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "synced note")
    assert _run(tmp_path, "sync").returncode == 0
    repo = tmp_path / ".agent-memory"
    branch = _git(repo, "branch", "--show-current").stdout.strip()
    result = _run(tmp_path, "sync", "--status")
    assert result.returncode == 0, result.stderr
    assert f"Branch: {branch}" in result.stdout
    assert f"Remote: origin/{branch}" in result.stdout
    assert "Ahead: 0" in result.stdout
    assert "Behind: 0" in result.stdout
    assert "Working tree: clean" in result.stdout
    # A new write auto-commits, so the store is now one commit ahead.
    _remember(tmp_path, "unsynced note")
    result = _run(tmp_path, "sync", "--status", "--json")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.strip().splitlines()) == 1
    status = json.loads(result.stdout)
    assert status["branch"] == branch
    assert status["remote"] == f"origin/{branch}"
    assert status["ahead"] == 1
    assert status["behind"] == 0
    assert status["clean"] is True
    assert status["changed_files"] == 0


def test_sync_status_reports_behind_and_dirty_without_changing_anything(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "first note")
    assert _run(tmp_path, "sync").returncode == 0
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, input="")
    clone_store = clone / "memory.jsonl"
    _remember(tmp_path, "second note")
    assert _run(tmp_path, "sync").returncode == 0
    # Status never fetches, so fetch by hand to make the remote branch known.
    _git(clone, "fetch", "-q", "origin")
    (clone / "scratch.txt").write_text("uncommitted", encoding="utf-8")
    commits_before = _commit_count(clone)
    result = _run(tmp_path, "sync", "--status", "--json", store_path=clone_store)
    assert result.returncode == 0, result.stderr
    status = json.loads(result.stdout)
    assert status["ahead"] == 0
    assert status["behind"] == 1
    assert status["clean"] is False
    assert status["changed_files"] == 1
    # Nothing was pulled, pushed, or committed by asking for status.
    assert _commit_count(clone) == commits_before
    assert _notes(clone_store) == ["first note"]
    assert "scratch.txt" in _git(clone, "status", "--porcelain").stdout


def test_sync_status_without_git_backed_store_matches_sync_error(tmp_path):
    _run(tmp_path, "init")
    sync_result = _run(tmp_path, "sync")
    status_result = _run(tmp_path, "sync", "--status")
    assert status_result.returncode == 1
    assert status_result.stderr == sync_result.stderr
    assert "init --git" in status_result.stderr


def test_sync_status_without_a_remote_reports_unknown_counts(tmp_path):
    _run(tmp_path, "init", "--git")
    result = _run(tmp_path, "sync", "--status", "--json")
    assert result.returncode == 0, result.stderr
    status = json.loads(result.stdout)
    assert status["has_remote"] is False
    assert status["remote"] is None
    assert status["ahead"] is None
    assert status["behind"] is None
    assert status["clean"] is True
    human = _run(tmp_path, "sync", "--status")
    assert "Remote: none configured" in human.stdout
    assert "Ahead: unknown" in human.stdout


def test_sync_status_before_first_push_counts_local_commits_as_ahead(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    _remember(tmp_path, "not pushed yet")
    result = _run(tmp_path, "sync", "--status", "--json")
    assert result.returncode == 0, result.stderr
    status = json.loads(result.stdout)
    assert status["has_remote"] is True
    assert status["remote"] is None
    assert status["ahead"] == 2  # initial commit plus the remember commit
    assert status["behind"] == 0


def test_sync_json_without_status_is_an_error(tmp_path):
    _run(tmp_path, "init", "--git")
    result = _run(tmp_path, "sync", "--json")
    assert result.returncode == 2
    assert "--json needs --status" in result.stderr


def test_mcp_remember_commits_when_git_backed(tmp_path):
    from agent_memory import mcp as mcp_mod

    store = tmp_path / ".agent-memory" / "memory.jsonl"
    gitsync_mod.init_git(store)
    repo = tmp_path / ".agent-memory"
    assert _commit_count(repo) == 1
    mcp_mod._tool_remember(store, {"text": "remembered over MCP"})
    assert _commit_count(repo) == 2
    assert _notes(store) == ["remembered over MCP"]


# --- in-process tests ---
# The CLI tests above run in subprocesses, whose coverage is not counted
# on every platform (Windows CI reported gitsync.py at 49%). These tests
# call the gitsync functions directly against real local git repos, plus
# mocked git output for the parsing and error paths, so the sync and
# sync --status code is measured everywhere.


def _append_note(store_path, note_id, text):
    with Path(store_path).open("a", encoding="utf-8") as handle:
        handle.write(_line(note_id, text) + "\n")


def _direct_store(tmp_path, remote=None):
    store = tmp_path / ".agent-memory" / "memory.jsonl"
    gitsync_mod.init_git(store, remote=str(remote) if remote else None)
    return store


def test_commit_store_noops_when_not_git_backed_or_unchanged(tmp_path):
    plain = tmp_path / "plain" / "memory.jsonl"
    plain.parent.mkdir()
    plain.write_text("", encoding="utf-8")
    assert gitsync_mod.commit_store(plain, "nothing") is False
    store = _direct_store(tmp_path)
    assert gitsync_mod.commit_store(store, "nothing changed") is False
    _append_note(store, "a1", "a note")
    assert gitsync_mod.commit_store(store, "add a note") is True
    assert _commit_count(store.parent) == 2


def test_init_git_adds_then_updates_the_remote(tmp_path):
    first = _bare_remote(tmp_path)
    second = tmp_path / "second.git"
    subprocess.run(["git", "init", "--bare", "-q", str(second)], check=True)
    store = _direct_store(tmp_path, remote=first)
    assert _git(store.parent, "remote", "get-url", "origin").stdout.strip() == str(first)
    gitsync_mod.init_git(store, remote=str(second))
    assert _git(store.parent, "remote", "get-url", "origin").stdout.strip() == str(second)


def test_require_git_missing_raises_a_clear_error(monkeypatch):
    monkeypatch.setattr(gitsync_mod.shutil, "which", lambda name: None)
    with pytest.raises(gitsync_mod.GitError, match="git is not installed"):
        gitsync_mod.sync_status(Path("memory.jsonl"))


def test_git_failure_raises_with_detail(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    with pytest.raises(gitsync_mod.GitError, match="git rev-parse"):
        gitsync_mod._git(repo, "rev-parse", "no-such-ref")
    assert gitsync_mod._show_file(repo, "HEAD", "missing.txt") == ""


def test_git_failure_without_detail_still_raises(monkeypatch, tmp_path):
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="")

    monkeypatch.setattr(gitsync_mod.subprocess, "run", fake_run)
    with pytest.raises(gitsync_mod.GitError, match="^git failed$"):
        gitsync_mod._git(tmp_path, "status")


def test_ensure_identity_only_sets_what_is_missing(monkeypatch, tmp_path):
    calls = []

    def fake_git(repo, *args, check=True):
        calls.append(args)
        stdout = "someone@example.com\n" if args == ("config", "user.email") else ""
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(gitsync_mod, "_git", fake_git)
    gitsync_mod._ensure_identity(tmp_path)
    assert ("config", "--local", "user.name", gitsync_mod.DEFAULT_USER_NAME) in calls
    assert not any(call[:3] == ("config", "--local", "user.email") for call in calls)


def test_current_branch_falls_back_to_symbolic_ref(monkeypatch, tmp_path):
    def fake_git(repo, *args, check=True):
        stdout = "main\n" if args[0] == "symbolic-ref" else ""
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(gitsync_mod, "_git", fake_git)
    assert gitsync_mod._current_branch(tmp_path) == "main"


def test_sync_status_direct_without_remote(tmp_path):
    store = _direct_store(tmp_path)
    status = gitsync_mod.sync_status(store)
    assert status["branch"]
    assert status["has_remote"] is False
    assert status["remote"] is None
    assert status["ahead"] is None
    assert status["behind"] is None
    assert status["clean"] is True
    assert status["changed_files"] == 0


def test_sync_status_direct_dirty_tree_ignores_the_lock_file(tmp_path):
    store = _direct_store(tmp_path)
    (store.parent / "scratch.txt").write_text("uncommitted", encoding="utf-8")
    (store.parent / "memory.jsonl.lock").write_text("", encoding="utf-8")
    status = gitsync_mod.sync_status(store)
    assert status["clean"] is False
    assert status["changed_files"] == 1


def test_sync_status_direct_before_and_after_first_push(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote=remote)
    _append_note(store, "a1", "not pushed yet")
    gitsync_mod.commit_store(store, "add a note")
    status = gitsync_mod.sync_status(store)
    assert status["has_remote"] is True
    assert status["remote"] is None
    assert status["ahead"] == 2
    assert status["behind"] == 0
    gitsync_mod.sync_store(store)
    status = gitsync_mod.sync_status(store)
    assert status["remote"] == f"origin/{status['branch']}"
    assert status["ahead"] == 0
    assert status["behind"] == 0
    assert status["clean"] is True


def test_sync_status_direct_ahead_and_behind(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote=remote)
    _append_note(store, "a1", "first")
    gitsync_mod.commit_store(store, "first")
    gitsync_mod.sync_store(store)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, input="")
    clone_store = clone / "memory.jsonl"
    _append_note(store, "b2", "second")
    gitsync_mod.commit_store(store, "second")
    gitsync_mod.sync_store(store)
    _git(clone, "fetch", "-q", "origin")
    status = gitsync_mod.sync_status(clone_store)
    assert status["ahead"] == 0
    assert status["behind"] == 1
    _append_note(store, "c3", "third")
    gitsync_mod.commit_store(store, "third")
    status = gitsync_mod.sync_status(store)
    assert status["ahead"] == 1
    assert status["behind"] == 0


def test_sync_status_direct_detached_head_and_unborn_branch(tmp_path):
    store = _direct_store(tmp_path)
    _git(store.parent, "checkout", "-q", "--detach", "HEAD")
    status = gitsync_mod.sync_status(store)
    assert status["branch"] is None
    assert status["ahead"] is None
    unborn = tmp_path / "unborn"
    unborn.mkdir()
    subprocess.run(["git", "init", "-q", str(unborn)], check=True)
    _git(unborn, "symbolic-ref", "HEAD", "refs/heads/main")
    (unborn / "memory.jsonl").write_text("", encoding="utf-8")
    status = gitsync_mod.sync_status(unborn / "memory.jsonl")
    assert status["branch"] == "main"
    assert status["ahead"] is None


def test_sync_status_direct_not_git_backed_raises(tmp_path):
    store = tmp_path / "memory.jsonl"
    store.write_text("", encoding="utf-8")
    with pytest.raises(gitsync_mod.GitError, match="init --git"):
        gitsync_mod.sync_status(store)
    with pytest.raises(gitsync_mod.GitError, match="init --git"):
        gitsync_mod.sync_store(store)


def _mock_status_git(monkeypatch, porcelain, branch="main", symbolic=""):
    def fake_git(repo, *args, check=True):
        if args[:2] == ("branch", "--show-current"):
            stdout = branch + "\n" if branch else ""
        elif args[0] == "symbolic-ref":
            stdout = symbolic + "\n" if symbolic else ""
        elif args == ("--no-optional-locks", "status", "--porcelain"):
            stdout = porcelain
        else:  # pragma: no cover - unexpected call in this mock
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(gitsync_mod, "_git", fake_git)
    monkeypatch.setattr(gitsync_mod, "_require_git", lambda: "git")
    monkeypatch.setattr(gitsync_mod, "_require_git_backed", lambda store_path: None)
    monkeypatch.setattr(gitsync_mod, "_has_remote", lambda repo: False)
    monkeypatch.setattr(gitsync_mod, "_ref_exists", lambda repo, ref: True)


def test_sync_status_parses_porcelain_renames_quotes_and_lock(monkeypatch, tmp_path):
    porcelain = (
        ' M memory.jsonl\n?? memory.jsonl.lock\nR  old.txt -> new.txt\n?? "spaced name.txt"\n\n'
    )
    _mock_status_git(monkeypatch, porcelain)
    status = gitsync_mod.sync_status(tmp_path / "memory.jsonl")
    assert status["branch"] == "main"
    assert status["changed_files"] == 3
    assert status["clean"] is False


def test_sync_status_mocked_detached_and_unborn(monkeypatch, tmp_path):
    _mock_status_git(monkeypatch, "", branch="", symbolic="")
    status = gitsync_mod.sync_status(tmp_path / "memory.jsonl")
    assert status["branch"] is None
    assert status["clean"] is True
    _mock_status_git(monkeypatch, "", branch="", symbolic="main")
    monkeypatch.setattr(gitsync_mod, "_has_remote", lambda repo: True)
    monkeypatch.setattr(gitsync_mod, "_ref_exists", lambda repo, ref: False)
    status = gitsync_mod.sync_status(tmp_path / "memory.jsonl")
    assert status["branch"] == "main"
    assert status["has_remote"] is True
    assert status["ahead"] is None


def test_sync_store_direct_no_remote_and_fetch_failure(tmp_path):
    store = _direct_store(tmp_path)
    with pytest.raises(gitsync_mod.GitError, match="no remote"):
        gitsync_mod.sync_store(store)
    remote = _bare_remote(tmp_path)
    _git(store.parent, "remote", "add", "origin", str(remote))
    gitsync_mod.sync_store(store)
    _rmtree(remote)
    with pytest.raises(gitsync_mod.GitError, match="could not fetch"):
        gitsync_mod.sync_store(store)


def test_sync_store_direct_push_pull_and_up_to_date(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote=remote)
    _append_note(store, "a1", "first")
    gitsync_mod.commit_store(store, "first")
    assert "no remote branch existed" in gitsync_mod.sync_store(store)
    assert "Already up to date" in gitsync_mod.sync_store(store)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, input="")
    clone_store = clone / "memory.jsonl"
    _append_note(store, "b2", "second")
    gitsync_mod.commit_store(store, "second")
    assert "Pushed local commits" in gitsync_mod.sync_store(store)
    assert "Pulled remote commits" in gitsync_mod.sync_store(clone_store)
    assert _notes(clone_store) == ["first", "second"]


def test_sync_store_direct_merges_divergent_appends(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote=remote)
    _append_note(store, "a1", "base")
    gitsync_mod.commit_store(store, "base")
    gitsync_mod.sync_store(store)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, input="")
    clone_store = clone / "memory.jsonl"
    _append_note(clone_store, "b2", "from clone")
    gitsync_mod.commit_store(clone_store, "from clone")
    _append_note(store, "c3", "from local")
    gitsync_mod.commit_store(store, "from local")
    gitsync_mod.sync_store(store)
    assert "Merged remote changes" in gitsync_mod.sync_store(clone_store)
    assert _notes(clone_store) == ["base", "from clone", "from local"]


def test_sync_store_direct_clean_merge_without_union_fallback(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote=remote)
    for index in range(6):
        _append_note(store, f"n{index}", f"note {index}")
    gitsync_mod.commit_store(store, "notes")
    gitsync_mod.sync_store(store)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, input="")
    clone_store = clone / "memory.jsonl"
    lines = store.read_text(encoding="utf-8").splitlines(keepends=True)
    store.write_text("".join(lines[1:]), encoding="utf-8")
    gitsync_mod.commit_store(store, "forget first")
    gitsync_mod.sync_store(store)
    _append_note(clone_store, "n6", "note six")
    gitsync_mod.commit_store(clone_store, "note six")
    assert "Merged remote changes" in gitsync_mod.sync_store(clone_store)
    assert _notes(clone_store) == [f"note {index}" for index in range(1, 6)] + ["note six"]


def test_sync_store_direct_unrelated_histories_union(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote=remote)
    _append_note(store, "a1", "from A")
    gitsync_mod.commit_store(store, "from A")
    gitsync_mod.sync_store(store)
    other = tmp_path / "other"
    other.mkdir()
    other_store = other / ".agent-memory" / "memory.jsonl"
    gitsync_mod.init_git(other_store, remote=str(remote))
    _append_note(other_store, "b2", "from B")
    gitsync_mod.commit_store(other_store, "from B")
    assert "Merged remote changes" in gitsync_mod.sync_store(other_store)
    assert sorted(_notes(other_store)) == ["from A", "from B"]


def test_sync_store_direct_same_note_both_sides_resolves_newest(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote=remote)
    _append_note(store, "a1", "base")
    gitsync_mod.commit_store(store, "base")
    gitsync_mod.sync_store(store)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, input="")
    clone_store = clone / "memory.jsonl"
    _edit_first_note(store, "edited on A")
    gitsync_mod.commit_store(store, "edit on A")
    gitsync_mod.sync_store(store)
    _edit_first_note(clone_store, "edited on B")
    lines = [json.loads(line) for line in clone_store.read_text(encoding="utf-8").splitlines()]
    lines[0]["updated_at"] = "2999-01-01T00:00:00+00:00"
    clone_store.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
    gitsync_mod.commit_store(clone_store, "edit on B")
    summary = gitsync_mod.sync_store(clone_store)
    assert "newest version" in summary
    assert "a1" in summary
    assert _notes(clone_store) == ["edited on B"]


def test_sync_store_direct_conflict_in_another_file_aborts(tmp_path):
    remote = _bare_remote(tmp_path)
    store = _direct_store(tmp_path, remote=remote)
    _append_note(store, "a1", "base")
    gitsync_mod.commit_store(store, "base")
    gitsync_mod.sync_store(store)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, input="")
    clone_store = clone / "memory.jsonl"
    (store.parent / "other.txt").write_text("version A", encoding="utf-8")
    _git_commit(store.parent, "other file on A")
    gitsync_mod.sync_store(store)
    (clone / "other.txt").write_text("version B", encoding="utf-8")
    _git_commit(clone, "other file on B")
    before = clone_store.read_bytes()
    with pytest.raises(gitsync_mod.GitError, match="other.txt"):
        gitsync_mod.sync_store(clone_store)
    assert clone_store.read_bytes() == before


def test_sync_store_direct_push_failure_is_reported(tmp_path):
    remote = tmp_path / "remote-dir"
    subprocess.run(["git", "init", "-q", str(remote)], check=True)
    (remote / "README").write_text("remote", encoding="utf-8")
    _git_commit(remote, "remote initial commit")
    store = _direct_store(tmp_path, remote=remote)
    _append_note(store, "a1", "a note")
    gitsync_mod.commit_store(store, "a note")
    with pytest.raises(gitsync_mod.GitError, match="could not push"):
        gitsync_mod.sync_store(store)
    with pytest.raises(gitsync_mod.GitError, match="push"):
        gitsync_mod.sync_store(store)


def test_sync_status_reports_last_fetch(tmp_path):
    remote = _bare_remote(tmp_path)
    _run(tmp_path, "init", "--git", "--remote", str(remote))
    result = _run(tmp_path, "sync", "--status", "--json")
    assert json.loads(result.stdout)["last_fetch"] is None
    human = _run(tmp_path, "sync", "--status")
    assert "Last fetch: never" in human.stdout
    _remember(tmp_path, "synced note")
    assert _run(tmp_path, "sync").returncode == 0
    result = _run(tmp_path, "sync", "--status", "--json")
    last_fetch = json.loads(result.stdout)["last_fetch"]
    assert last_fetch is not None and "T" in last_fetch
    human = _run(tmp_path, "sync", "--status")
    assert f"Last fetch: {last_fetch}" in human.stdout


def test_remote_error_messages_are_actionable():
    auth = gitsync_mod._remote_error("fetch from", "git@github.com: Permission denied (publickey).")
    assert "authentication failed" in str(auth)
    assert "SSH key" in str(auth)
    missing = gitsync_mod._remote_error("fetch from", "fatal: repository 'x' does not exist")
    assert "not found" in str(missing)
    assert "origin URL" in str(missing)
    network = gitsync_mod._remote_error(
        "push to", "fatal: unable to access: Could not resolve host: example.invalid"
    )
    assert "network" in str(network)


def test_sync_missing_remote_repo_gives_clear_error(tmp_path):
    _run(tmp_path, "init", "--git", "--remote", str(tmp_path / "no-such-repo.git"))
    _remember(tmp_path, "a note")
    result = _run(tmp_path, "sync")
    assert result.returncode == 1
    assert "could not fetch from origin" in result.stderr
    assert "not found" in result.stderr
