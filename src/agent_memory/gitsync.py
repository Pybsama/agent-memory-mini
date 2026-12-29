"""Git-backed sync for the store.

Model, kept deliberately small:

- The git repo lives in the store file's directory (for the default store
  that is `.agent-memory/`). `init --git` runs `git init` there, commits
  the store file, and optionally sets the `origin` remote with
  `--remote URL`. A store is "git-backed" exactly when that directory
  contains a `.git` entry, so a plain `git clone` of a synced store is
  git-backed too, with no extra setup.
- Every write commits. `remember`, `forget` and `init --force --yes`
  commit the store file after changing it, one commit per write, and the
  MCP `remember` tool does the same. If a commit fails (for example git
  was removed after setup) the note is still saved and the CLI prints a
  warning; only `init --git` and `sync` fail outright on git errors.
- `sync --status` is the read-only counterpart: it reports the branch,
  ahead/behind counts versus the last fetched `origin` branch, and
  whether the working tree is clean, without fetching, pulling,
  pushing, or committing. `sync --dry-run` previews the actions using
  that same local snapshot and any pending change to the store.
- `sync` commits any uncommitted store change, fetches `origin`,
  fast-forwards when one side is ahead, and when both sides diverged it
  merges with a three-way union of the store lines (see
  `merge_store_lines`). Notes are matched by id, so a note added on
  either side is kept. The same note edited differently on both sides
  resolves to the newest version (by `updated_at`, falling back to
  `recorded_at` then `timestamp`; a tie keeps the local version), and
  the resolved ids are named in the sync summary - the older version
  stays in git history. A note deleted on one side but edited on the
  other is kept in its edited form, so an edit is never lost to a
  delete. Only a conflict outside the store file aborts the merge.

Commits need an identity. If `user.name` / `user.email` are not set at
any level, the repo-local config is set to `agent-memory` /
`agent-memory@localhost` so auto-commits work out of the box.

Stdlib only, no new dependency. Git itself must be installed.
"""

import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_USER_NAME = "agent-memory"
DEFAULT_USER_EMAIL = "agent-memory@localhost"
_NO_REMOTE = (
    "no remote configured; set one with "
    "`agent-memory init --git --remote <url>` or "
    "`git remote add origin <url>` in the store directory"
)


class GitError(Exception):
    """A git-backed sync step failed; the message is safe to show to the user."""


class StoreConflictError(GitError):
    """Kept for backwards compatibility.

    Same-note edits on both sides now resolve to the newest version
    instead of raising; see `merge_store_lines`.
    """


def _require_git() -> str:
    git = shutil.which("git")
    if git is None:
        raise GitError(
            "git is not installed; install git to use git-backed sync "
            "(see https://git-scm.com/downloads)"
        )
    return git


def repo_root(store_path: Path) -> Path:
    """The git repo for a store is the directory holding the store file."""
    return Path(store_path).parent.resolve()


def store_name(store_path: Path) -> str:
    return Path(store_path).name


def is_git_backed(store_path: Path) -> bool:
    """True when the store's directory is (or is inside) a git work tree.

    Only a `.git` entry in the store's own directory counts: a store that
    merely sits inside a larger project repo is not git-backed, so plain
    writes never commit into the user's project repo by surprise.
    """
    return (repo_root(store_path) / ".git").exists()


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    _require_git()
    result = subprocess.run(
        [
            "git",
            # A cloned store repo is not fully trusted: never let its
            # config point hooks or fsmonitor at tracked files, and
            # never allow the ext:: transport (arbitrary command).
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=.git/agent-memory-no-hooks",
            "-c",
            "protocol.ext.allow=never",
            "-C",
            str(repo),
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise GitError(f"git {' '.join(args)} failed: {detail}" if detail else "git failed")
    return result


def _ensure_identity(repo: Path) -> None:
    """Set a repo-local commit identity only when none is configured."""
    name = _git(repo, "config", "user.name", check=False).stdout.strip()
    if not name:
        _git(repo, "config", "--local", "user.name", DEFAULT_USER_NAME)
    email = _git(repo, "config", "user.email", check=False).stdout.strip()
    if not email:
        _git(repo, "config", "--local", "user.email", DEFAULT_USER_EMAIL)


def _has_remote(repo: Path, name: str = "origin") -> bool:
    return _git(repo, "remote", "get-url", name, check=False).returncode == 0


def _current_branch(repo: Path) -> str:
    branch = _git(repo, "branch", "--show-current").stdout.strip()
    if branch:
        return branch
    return _git(repo, "symbolic-ref", "--short", "HEAD").stdout.strip()


def _ref_exists(repo: Path, ref: str) -> bool:
    return _git(repo, "show-ref", "--quiet", "--verify", ref, check=False).returncode == 0


def _is_ancestor(repo: Path, maybe_ancestor: str, descendant: str) -> bool:
    return (
        _git(
            repo,
            "merge-base",
            "--is-ancestor",
            maybe_ancestor,
            descendant,
            check=False,
        ).returncode
        == 0
    )


def _show_file(repo: Path, ref: str, name: str) -> str:
    """Contents of *name* at *ref*, or "" when the file is absent there."""
    result = _git(repo, "show", f"{ref}:{name}", check=False)
    return result.stdout if result.returncode == 0 else ""


def init_git(
    store_path: Path, remote: str | None = None, message: str = "Initial memory store"
) -> bool:
    """Set up git backing for a store; returns True when a commit was made.

    Creates the repo in the store's directory when needed, sets the
    `origin` remote when one is given, and commits the store file.
    """
    from . import store as store_mod

    _require_git()
    store_mod.initialize(store_path)
    repo = repo_root(store_path)
    if not (repo / ".git").exists():
        _git(repo, "init")
    _ensure_identity(repo)
    if remote:
        if remote.startswith("-") or remote.lower().startswith("ext::"):
            raise GitError("remote URL must not start with '-' or use the ext:: transport")
        if _has_remote(repo):
            _git(repo, "remote", "set-url", "origin", remote)
        else:
            _git(repo, "remote", "add", "origin", remote)
    return commit_store(store_path, message)


def commit_store(store_path: Path, message: str) -> bool:
    """Commit the store file when git-backed and changed; else do nothing.

    Returns True when a commit was created. Raises GitError when the
    store is git-backed but git fails.
    """
    if not is_git_backed(store_path):
        return False
    _require_git()
    repo = repo_root(store_path)
    name = store_name(store_path)
    _ensure_identity(repo)
    status = _git(repo, "status", "--porcelain", "--", name).stdout.strip()
    if not status:
        return False
    _git(repo, "add", "--", name)
    _git(repo, "commit", "-m", message)
    return True


def _parse_store_lines(text: str) -> tuple[dict[str, str], list[str]]:
    """Map each store line by note id (or by the line itself when it has none)."""
    by_key: dict[str, str] = {}
    order: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            key = str(json.loads(line).get("id", line))
        except (ValueError, AttributeError):
            key = line
        if key not in by_key:
            order.append(key)
        by_key[key] = line
    return by_key, order


def _note_time(line: str) -> datetime | None:
    """When a note version was last touched, or None when unknowable.

    `updated_at` (set by edit) wins, then `recorded_at`, then
    `timestamp`. Naive values are read as UTC so versions from
    different machines compare cleanly.
    """
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not isinstance(record, dict):
        return None
    for field in ("updated_at", "recorded_at", "timestamp"):
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    return None


def merge_store_lines_report(
    base_text: str, local_text: str, remote_text: str
) -> tuple[str, list[str]]:
    """Three-way union merge of store lines, keyed by note id.

    A note added on either side is kept. A note deleted on one side
    stays deleted only when the other side left it unchanged; a note
    deleted on one side but edited on the other is kept in its edited
    form. A note changed on one side takes that side's version. The
    same note changed differently on both sides resolves to the newest
    version by `_note_time` (a tie, or no usable time on either side,
    keeps the local version); the resolved ids are returned alongside
    the merged text so callers can report them instead of resolving
    silently. Local order is kept, remote-only notes are appended in
    remote order.
    """
    base, _ = _parse_store_lines(base_text)
    local, local_order = _parse_store_lines(local_text)
    remote, remote_order = _parse_store_lines(remote_text)
    merged: dict[str, str] = {}
    order: list[str] = []
    resolved: list[str] = []
    for key in local_order + [k for k in remote_order if k not in local_order]:
        local_line = local.get(key)
        remote_line = remote.get(key)
        base_line = base.get(key)
        if local_line is not None and remote_line is not None:
            if local_line == remote_line:
                chosen = local_line
            elif local_line == base_line:
                chosen = remote_line
            elif remote_line == base_line:
                chosen = local_line
            else:
                local_time = _note_time(local_line)
                remote_time = _note_time(remote_line)
                if remote_time is not None and (local_time is None or remote_time > local_time):
                    chosen = remote_line
                else:
                    chosen = local_line
                resolved.append(key)
        elif local_line is not None:
            if base_line is not None and local_line == base_line:
                continue  # deleted on the remote side, unchanged here
            chosen = local_line
        elif remote_line is not None:
            if base_line is not None and remote_line == base_line:
                continue  # deleted on the local side, unchanged there
            chosen = remote_line
        else:  # pragma: no cover - key comes from local or remote by construction
            continue
        merged[key] = chosen
        order.append(key)
    lines = [merged[key] for key in order]
    return "".join(line + "\n" for line in lines), resolved


def merge_store_lines(base_text: str, local_text: str, remote_text: str) -> str:
    """Merged store text only; see `merge_store_lines_report`."""
    merged, _resolved = merge_store_lines_report(base_text, local_text, remote_text)
    return merged


def _remote_error(action: str, detail: str) -> GitError:
    """Turn raw git fetch/push output into a clear, actionable error."""
    lowered = detail.lower()
    if any(
        marker in lowered
        for marker in (
            "permission denied",
            "authentication failed",
            "could not read username",
            "invalid username or password",
            "403",
            "401",
        )
    ):
        hint = (
            "authentication failed - check your git credentials or SSH key "
            "for the remote, then run `agent-memory sync` again"
        )
    elif any(
        marker in lowered
        for marker in (
            "repository not found",
            "does not exist",
            "not found",
            "no such file or directory",
            "could not read from remote repository",
            "repository exists",
        )
    ):
        hint = (
            "the remote repository was not found - check the origin URL "
            "(`git remote -v` in the store directory) and that you have "
            "access to it"
        )
    elif any(
        marker in lowered
        for marker in (
            "could not resolve host",
            "connection refused",
            "connection timed out",
            "network is unreachable",
            "failed to connect",
        )
    ):
        hint = "could not reach the remote - check your network connection and try again"
    else:
        hint = "run `agent-memory sync` again, or sync by hand with git in the store directory"
    message = f"could not {action} origin: {hint}"
    if detail:
        message += f" (git said: {detail})"
    return GitError(message)


def _require_git_backed(store_path: Path) -> None:
    if not is_git_backed(store_path):
        raise GitError(
            "store is not git-backed; run `agent-memory init --git` first "
            "(optionally with `--remote <url>`)"
        )


def sync_status(store_path: Path) -> dict:
    """Read-only status of a git-backed store; never fetches or writes.

    Returns a dict with ``branch`` (None on a detached HEAD), ``remote``
    (for example ``origin/main``, or None when there is no remote or no
    remote branch yet), ``has_remote``, ``ahead`` and ``behind`` counts
    versus the last fetched remote branch (None when they cannot be
    known without a remote), ``clean``, ``changed_files``, and
    ``last_fetch`` (ISO time of the last fetch from origin, or None
    when this repo has never fetched). When a
    remote exists but its branch has never been pushed, every local
    commit counts as ahead. Raises GitError with the same message as
    `sync_store` when the store is not git-backed.
    """
    _require_git()
    _require_git_backed(store_path)
    repo = repo_root(store_path)
    branch = _git(repo, "branch", "--show-current", check=False).stdout.strip() or None
    if branch is None:
        # An unborn branch still has a symbolic HEAD; a detached HEAD does not.
        symbolic = _git(repo, "symbolic-ref", "--short", "HEAD", check=False)
        branch = symbolic.stdout.strip() or None
    # A read-only check must not refresh the index on disk.
    porcelain = _git(repo, "--no-optional-locks", "status", "--porcelain").stdout
    # The store lock file is a runtime artifact left next to the store by
    # every write; counting it would make the tree dirty forever. Git
    # porcelain paths always use forward slashes, on Windows too.
    lock_name = f"{store_name(store_path)}.lock"
    changed_files = 0
    for line in porcelain.splitlines():
        if not line.strip():
            continue
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.rsplit(" -> ", 1)[1].strip().strip('"')
        if path != lock_name:
            changed_files += 1
    has_remote = _has_remote(repo)
    remote = None
    ahead = None
    behind = None
    has_head = _ref_exists(repo, "HEAD")
    if has_remote and branch is not None and has_head:
        remote_ref = f"refs/remotes/origin/{branch}"
        if _ref_exists(repo, remote_ref):
            remote = f"origin/{branch}"
            counts = _git(
                repo, "rev-list", "--left-right", "--count", f"HEAD...{remote_ref}"
            ).stdout.split()
            ahead, behind = int(counts[0]), int(counts[1])
        else:
            ahead = int(_git(repo, "rev-list", "--count", "HEAD").stdout.strip())
            behind = 0
    last_fetch = None
    git_entry = repo / ".git"
    git_dir = git_entry
    if git_entry.is_file():
        # A linked worktree or submodule: .git is a file pointing at the
        # real git directory.
        pointer = git_entry.read_text(encoding="utf-8", errors="replace").strip()
        if pointer.startswith("gitdir:"):
            target = Path(pointer.split(":", 1)[1].strip())
            git_dir = target if target.is_absolute() else (repo / target).resolve()
    fetch_head = git_dir / "FETCH_HEAD"
    if fetch_head.exists():
        last_fetch = datetime.fromtimestamp(fetch_head.stat().st_mtime, tz=timezone.utc).isoformat()
    return {
        "branch": branch,
        "remote": remote,
        "has_remote": has_remote,
        "ahead": ahead,
        "behind": behind,
        "clean": changed_files == 0,
        "changed_files": changed_files,
        "last_fetch": last_fetch,
    }


def preview_sync(store_path: Path) -> str:
    """Describe what a sync would do using only the last fetched refs."""
    status = sync_status(store_path)
    if not status["has_remote"]:
        raise GitError(_NO_REMOTE)
    branch = status["branch"]
    if branch is None:
        raise GitError("cannot preview sync on a detached HEAD; check out a branch first")
    if status["ahead"] is None:
        raise GitError("cannot preview sync before the first local commit")

    # A pending store change creates a local commit before sync fetches.
    # An unrelated dirty file must not turn a fast-forward into a merge.
    name = store_name(store_path)
    pending = _git(
        repo_root(store_path), "--no-optional-locks", "status", "--porcelain", "--", name
    ).stdout
    lines = [f"Dry run on {branch} (last fetched refs, no fetch or changes made)."]
    if pending:
        lines.append(f"Would commit changes to {name}.")
    ahead = status["ahead"] + int(bool(pending))
    behind = status["behind"]
    if status["remote"] is None:
        lines.append(f"Would push {branch} to origin if the remote branch is still absent.")
    elif ahead and behind:
        lines.append(f"Would merge origin/{branch} and push ({ahead} ahead, {behind} behind).")
    elif ahead:
        lines.append(f"Would push {branch} to origin ({ahead} ahead).")
    elif behind:
        lines.append(f"Would fast-forward {branch} to origin/{branch} ({behind} behind).")
    else:
        lines.append(f"Already up to date with origin/{branch}.")
    return "\n".join(lines)


def sync_store(store_path: Path) -> str:
    """Pull then push a git-backed store; returns a short summary.

    Raises GitError on any failure. Same-note edits on both sides
    resolve to the newest version and are named in the summary; only
    a conflict outside the store file aborts the merge, leaving the
    local store exactly as it was.
    """
    _require_git()
    _require_git_backed(store_path)
    repo = repo_root(store_path)
    name = store_name(store_path)
    _ensure_identity(repo)
    if not _has_remote(repo):
        raise GitError(_NO_REMOTE)
    commit_store(store_path, "Update memory store")
    fetch = _git(repo, "fetch", "origin", check=False)
    if fetch.returncode != 0:
        detail = (fetch.stderr or fetch.stdout or "").strip()
        raise _remote_error("fetch from", detail)
    branch = _current_branch(repo)
    remote_ref = f"refs/remotes/origin/{branch}"
    if not _ref_exists(repo, remote_ref):
        push = _git(repo, "push", "-u", "origin", branch, check=False)
        if push.returncode != 0:
            detail = (push.stderr or push.stdout or "").strip()
            raise _remote_error("push to", detail)
        return f"Pushed {branch} to origin (no remote branch existed yet)."
    local = _git(repo, "rev-parse", "HEAD").stdout.strip()
    remote = _git(repo, "rev-parse", remote_ref).stdout.strip()
    if local == remote:
        return f"Already up to date on {branch}."
    if _is_ancestor(repo, remote, local):
        push = _git(repo, "push", "origin", branch, check=False)
        if push.returncode != 0:
            detail = (push.stderr or push.stdout or "").strip()
            raise _remote_error("push to", detail)
        return f"Pushed local commits on {branch} to origin."
    if _is_ancestor(repo, local, remote):
        _git(repo, "merge", "--ff-only", f"origin/{branch}")
        return f"Pulled remote commits on {branch}; local store is up to date."
    base = ""
    merge_base = _git(repo, "merge-base", "HEAD", f"origin/{branch}", check=False)
    if merge_base.returncode == 0:
        base = _show_file(repo, merge_base.stdout.strip(), name)
    merge = _git(
        repo,
        "merge",
        "--no-ff",
        "--no-commit",
        "--allow-unrelated-histories",
        f"origin/{branch}",
        check=False,
    )
    resolved: list[str] = []
    if merge.returncode == 0:
        _git(repo, "commit", "--no-edit")
    else:
        conflicted = _git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split()
        if conflicted == [name]:
            local_text = _show_file(repo, "HEAD", name)
            remote_text = _show_file(repo, f"origin/{branch}", name)
            merged, resolved = merge_store_lines_report(base, local_text, remote_text)
            store_path.write_text(merged, encoding="utf-8")
            _git(repo, "add", "--", name)
            _git(repo, "commit", "-m", "Merge remote memory changes")
        else:
            _git(repo, "merge", "--abort", check=False)
            detail = ", ".join(conflicted) if conflicted else (merge.stderr or "").strip()
            raise GitError(
                "sync conflict: could not merge the remote store "
                f"({detail}); local notes are unchanged - "
                "resolve it by hand with git in the store directory, "
                "then run `agent-memory sync` again"
            )
    push = _git(repo, "push", "origin", branch, check=False)
    if push.returncode != 0:
        detail = (push.stderr or push.stdout or "").strip()
        raise _remote_error("push to", detail)
    summary = f"Merged remote changes on {branch} and pushed to origin."
    if resolved:
        summary += (
            " Note(s) edited on both sides kept the newest version: "
            + ", ".join(resolved)
            + " (older versions stay in git history)."
        )
    return summary
