"""CLI: remember / recall / list / summary / sessions / forget / compact / retention.

Usage:
  python -m agent_memory remember "fixed login bug" --tags bug,auth
  python -m agent_memory remember --template decision "use sqlite for the prototype"
  python -m agent_memory recall "login bug"
  python -m agent_memory search "login bug"
  python -m agent_memory list --limit 10
  python -m agent_memory summary --days 7
  python -m agent_memory stats
  python -m agent_memory stats --days 30 --json
  python -m agent_memory count
  python -m agent_memory sessions
  python -m agent_memory sessions prune --older-than 30d --dry-run
  python -m agent_memory tags rename logins login --dry-run
  python -m agent_memory tags rename logins login
  python -m agent_memory import notes.jsonl
  python -m agent_memory restore backup-2026-12-05T120000.jsonl --yes
  python -m agent_memory forget a1b2c3d4
  python -m agent_memory edit a1b2c3d4 --text "fixed login bug properly" --tags bug,auth
  python -m agent_memory resolve login.rate_limit --at 2026-12-12 --scope mobile
  python -m agent_memory conflicts login.rate_limit
  python -m agent_memory completion bash > ~/.bash_completion.d/agent-memory
  python -m agent_memory compact --before 2026-01-01
  python -m agent_memory consolidate --session auth-rework
  python -m agent_memory retention --older-than 180d --dry-run
  python -m agent_memory retention --older-than 180d --archive
  python -m agent_memory mcp
  python -m agent_memory hooks install
  python -m agent_memory hooks session-start --session current
  python -m agent_memory hooks session-end --session current
  python -m agent_memory init --encrypt
  python -m agent_memory encrypt
  python -m agent_memory encrypt --change-passphrase
  python -m agent_memory decrypt

Store: JSONL, default .agent-memory/memory.jsonl in the current directory.
Override with --store PATH or AGENT_MEMORY_STORE. A config file
(.agent-memory/config.json in the current directory, or
~/.config/agent-memory/config.json) can set the default store and session.
An encrypted store needs its passphrase: set AGENT_MEMORY_PASSPHRASE, or
run in a terminal and answer the prompt. See crypto.py for how encryption
works.
  python -m agent_memory workspace add myproject \
      --store ~/projects/myproject/.agent-memory/memory.jsonl
  python -m agent_memory workspace use myproject
  python -m agent_memory tui

Store: JSONL, default .agent-memory/memory.jsonl in the current directory.
Override with --store PATH, AGENT_MEMORY_STORE, or a workspace (see below).
"""

import argparse
import contextlib
import csv
import getpass
import html
import io
import json
import math
import os
import re
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from . import compact as compact_mod
from . import conflict as conflict_mod
from . import consolidate as consolidate_mod
from . import crypto as crypto_mod
from . import embeddings as embeddings_mod
from . import extract as extract_mod
from . import gitsync as gitsync_mod
from . import graph as graph_mod
from . import handoff as handoff_mod
from . import hooks as hooks_mod
from . import mcp as mcp_mod
from . import packs as packs_mod
from . import resolve as resolve_mod
from . import retention as retention_mod
from . import search as search_mod
from . import secrets_scan as secrets_scan_mod
from . import server as server_mod
from . import setup as setup_mod
from . import store as store_mod
from . import summary as summary_mod
from . import templates as templates_mod
from . import tui as tui_mod
from . import ui as ui_mod
from . import workspaces as workspaces_mod

DEFAULT_STORE = Path(".agent-memory") / "memory.jsonl"
PASSPHRASE_ENV = "AGENT_MEMORY_PASSPHRASE"
NEW_PASSPHRASE_ENV = "AGENT_MEMORY_NEW_PASSPHRASE"
CONFIG_ENV_VAR = "AGENT_MEMORY_CONFIG"
LOCAL_CONFIG_FILE = Path(".agent-memory") / "config.json"


def config_file_paths() -> list:
    """Config file paths, in precedence order (first wins per key).

    AGENT_MEMORY_CONFIG names a single config file when set. Otherwise the
    project-local .agent-memory/config.json wins over the global
    ~/.config/agent-memory/config.json, which lives next to the workspace
    config (workspaces.json) but is a separate file.
    """
    override = os.environ.get(CONFIG_ENV_VAR, "").strip()
    if override:
        return [Path(override).expanduser()]
    return [
        LOCAL_CONFIG_FILE,
        Path.home() / ".config" / "agent-memory" / "config.json",
    ]


def load_config_file(paths=None) -> dict:
    """Load the config file, merged across locations.

    Returns {"store": str | None, "session": str | None}; a missing config
    file means both are None, so the defaults are unchanged. When both
    config files exist, the project-local one wins per key. Unknown keys
    are ignored. Raises ValueError with a clear message when a config
    file exists but is not a JSON object, or when "store" or "session"
    is present but is not a non-empty string.
    """
    merged: dict = {"store": None, "session": None}
    for path in reversed(paths if paths is not None else config_file_paths()):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError(f"config file {path} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"config file {path} must contain a JSON object")
        for key in ("store", "session"):
            if key not in data or data[key] is None:
                continue
            value = data[key]
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"config file {path} has an invalid {key!r}: expected a non-empty string"
                )
            merged[key] = value.strip()
    return merged


class _NeedsExit(Exception):
    """Internal: stop the command with this exit code (error already printed)."""

    def __init__(self, code: int = 2):
        super().__init__()
        self.code = code


def _env_passphrase(env_name: str = PASSPHRASE_ENV) -> str | None:
    """Passphrase from *env_name*, or None when it is not set (or empty)."""
    value = os.environ.get(env_name, "")
    return value if value else None


def _prompt_passphrase(prompt: str) -> str | None:
    """Prompt once with getpass; None when stdin is not a terminal."""
    try:
        is_tty = sys.stdin.isatty()
    except (AttributeError, ValueError):
        is_tty = False
    if not is_tty:
        return None
    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        return None


def _passphrase_for(
    store_path: Path, prompt: str = "Passphrase for the encrypted store: "
) -> str | None:
    """Passphrase to unlock *store_path*, or None for a plain store.

    An encrypted store uses AGENT_MEMORY_PASSPHRASE when set, else prompts
    on a terminal with *prompt*. When neither is available, prints an
    error and raises _NeedsExit.
    """
    if not store_mod.is_encrypted(store_path):
        return None
    env = _env_passphrase()
    if env is not None:
        return env
    value = _prompt_passphrase(prompt)
    if value is None:
        print(
            "error: store is encrypted; set AGENT_MEMORY_PASSPHRASE or run in a terminal",
            file=sys.stderr,
        )
        raise _NeedsExit(2)
    if value == "":
        print("error: passphrase must not be empty", file=sys.stderr)
        raise _NeedsExit(2)
    return value


def _new_passphrase(env_name: str = PASSPHRASE_ENV) -> str:
    """Passphrase for a store being encrypted (or re-encrypted) now.

    *env_name* when set, else prompt twice on a terminal and require the
    two entries to match. Prints an error and raises _NeedsExit when
    neither is available, the passphrase is empty, or the entries differ.
    Rotation passes AGENT_MEMORY_NEW_PASSPHRASE, so the current passphrase
    in AGENT_MEMORY_PASSPHRASE is never mistaken for the new one.
    """
    env = _env_passphrase(env_name)
    if env is not None:
        return env
    first = _prompt_passphrase("New passphrase for the store: ")
    if first is None:
        print(
            f"error: set {env_name} or run in a terminal to choose a passphrase",
            file=sys.stderr,
        )
        raise _NeedsExit(2)
    if first == "":
        print("error: passphrase must not be empty", file=sys.stderr)
        raise _NeedsExit(2)
    second = _prompt_passphrase("Repeat the passphrase: ")
    if second is None:
        print("error: passphrase entry cancelled", file=sys.stderr)
        raise _NeedsExit(2)
    if second != first:
        print("error: passphrases do not match", file=sys.stderr)
        raise _NeedsExit(2)
    return first


def _effective_store(args) -> tuple[Path, str]:
    """Effective store path and its source label."""
    if getattr(args, "store", None):
        return Path(args.store), "from flag"
    env = os.environ.get("AGENT_MEMORY_STORE", "").strip()
    if env:
        return Path(env), "from env var"
    workspace_store = workspaces_mod.current_store(workspaces_mod.config_path())
    if workspace_store is not None:
        return workspace_store, "from workspace"
    config_store = load_config_file().get("store")
    if config_store is not None:
        return Path(config_store).expanduser(), "from config file"
    return DEFAULT_STORE, "default"


def _store_path(args) -> Path:
    """Store path, in precedence order.

    --store beats AGENT_MEMORY_STORE, which beats the current workspace,
    which beats the config file, which beats the default path. A config
    file with invalid JSON raises ValueError, which main() turns into a
    clear error with exit code 2.
    """
    return _effective_store(args)[0]


def _effective_session(args) -> tuple[str, str]:
    """Effective default session and its source label."""
    if getattr(args, "session", None):
        return args.session, "from flag"
    config_session = load_config_file().get("session")
    if config_session is not None:
        return config_session, "from config file"
    return "default", "default"


def _default_session(args, *, default=None):
    """Session for *args*: --session beats the config file, which beats *default*.

    For remember, pass default="default"; for commands that filter by
    session, leave it as None so no filter applies without a config value.
    """
    if getattr(args, "session", None):
        return args.session
    config_session = load_config_file().get("session")
    if config_session is not None:
        return config_session
    return default


def _print_json(obj, *, single_line: bool = False) -> None:
    print(json.dumps(obj, indent=None if single_line else 2, ensure_ascii=False))


def _print_json_out(obj, *, single_line: bool = False, out: str | None = None) -> int:
    """Print *obj* as JSON; when *out* is given, write the same text to that file too.

    The file holds the exact JSON that is printed. Parent directories of
    *out* are created when needed. Returns 0, or 2 after printing a clear
    error when the file cannot be written.
    """
    text = json.dumps(obj, indent=None if single_line else 2, ensure_ascii=False) + "\n"
    return _print_text_out(text, out)


def _print_text_out(text: str, out: str | None) -> int:
    if out is not None:
        try:
            target = Path(out)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"error: cannot write {out}: {exc}", file=sys.stderr)
            return 2
    print(text, end="")
    return 0


def _short_text(text: str, limit: int = 60) -> str:
    """One line of *text*, truncated, for a commit message."""
    single = " ".join((text or "").split())
    return single if len(single) <= limit else single[: limit - 3] + "..."


def _maybe_commit_store(store_path: Path, message: str) -> None:
    """Commit the store after a write when it is git-backed.

    A failed commit never loses the note: the write already happened, so
    only a warning is printed and the user can commit by hand or sync.
    """
    try:
        gitsync_mod.commit_store(store_path, message)
    except gitsync_mod.GitError as exc:
        print(f"warning: could not commit memory store: {exc}", file=sys.stderr)


def _parse_moment(value: str, flag: str) -> str | None:
    """Parse an ISO 8601 datetime or YYYY-MM-DD date (midnight UTC).

    Returns a normalised ISO 8601 string, or None after printing an error.
    """
    try:
        moment = resolve_mod._parse_moment(value)
    except ValueError:
        print(
            f"error: {flag} must be an ISO 8601 datetime or YYYY-MM-DD date, got {value!r}",
            file=sys.stderr,
        )
        return None
    return moment.isoformat()


def _parse_expires(value: str) -> str | None:
    """Parse a relative expiry like ``12h``, ``7d`` or ``2w``.

    Returns the ISO 8601 moment that far from now (UTC), or None after
    printing an error.
    """
    match = re.fullmatch(r"([0-9]+)([hdw])", value)
    amount = int(match[1]) if match else 0
    if match is None or amount < 1:
        print(
            "error: --expires must be a positive whole number followed by "
            f"h, d or w (e.g. 12h, 7d, 2w), got {value!r}",
            file=sys.stderr,
        )
        return None
    unit = {"h": "hours", "d": "days", "w": "weeks"}[match[2]]
    delta = timedelta(**{unit: amount})
    try:
        return (datetime.now(timezone.utc) + delta).isoformat()
    except OverflowError:
        print(f"error: --expires is too far in the future, got {value!r}", file=sys.stderr)
        return None


def _format_age(stamp: str) -> str:
    """Human age of an ISO 8601 timestamp, e.g. "just now" or "2 hours ago"."""
    try:
        when = datetime.fromisoformat(stamp)
    except ValueError:
        return stamp
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    seconds = (datetime.now(timezone.utc) - when).total_seconds()
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        unit = "minute" if minutes == 1 else "minutes"
        return f"{minutes} {unit} ago"
    hours = minutes // 60
    unit = "hour" if hours == 1 else "hours"
    return f"{hours} {unit} ago"


def cmd_remember(args) -> int:
    template = None
    if args.template is not None:
        name = args.template.strip().lower()
        if name == "list":
            if getattr(args, "suggest_tags", False):
                print(
                    "error: --suggest-tags needs note text, not --template list",
                    file=sys.stderr,
                )
                return 2
            if args.text is not None or args.stdin:
                print(
                    "error: --template list shows the templates and does not take note text",
                    file=sys.stderr,
                )
                return 2
            print(templates_mod.format_template_list())
            return 0
        template = templates_mod.NOTE_TEMPLATES.get(name)
        if template is None:
            print(
                f"error: unknown template {args.template!r}; valid templates are: "
                f"{templates_mod.valid_template_names()} "
                "(use --template list to show them)",
                file=sys.stderr,
            )
            return 2
    store_path = _store_path(args)
    passphrase = _passphrase_for(store_path)
    if args.stdin and args.text is not None:
        print("error: --stdin cannot be used with a text argument", file=sys.stderr)
        return 2
    if args.from_file and args.text is not None:
        print("error: --from-file cannot be used with a text argument", file=sys.stderr)
        return 2
    if args.from_file and args.stdin:
        print("error: --from-file cannot be used with --stdin", file=sys.stderr)
        return 2
    if args.from_file:
        note_path = Path(args.from_file).expanduser()
        try:
            # utf-8-sig also accepts a BOM, as written by some Windows editors.
            text = note_path.read_text(encoding="utf-8-sig").strip()
        except FileNotFoundError:
            print(f"error: no such file: {note_path}", file=sys.stderr)
            return 2
        except (OSError, UnicodeDecodeError) as exc:
            print(f"error: cannot read {note_path}: {exc}", file=sys.stderr)
            return 2
        if not text:
            print(f"error: --from-file file is empty: {note_path}", file=sys.stderr)
            return 2
    elif args.stdin:
        text = sys.stdin.read().strip()
    else:
        text = args.text
    if text is None:
        print("error: remember requires text, --stdin or --from-file", file=sys.stderr)
        return 2
    timestamp = None
    if args.date:
        try:
            parsed = datetime.fromisoformat(args.date)
        except ValueError:
            print(
                f"error: --date must be an ISO 8601 timestamp, got {args.date!r}", file=sys.stderr
            )
            return 2
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        timestamp = parsed.isoformat()
    decision = any([args.policy_key, args.scope, args.effective_from, args.valid_until])
    if decision and not args.policy_key:
        print(
            "error: --scope, --effective-from and --valid-until need --policy-key",
            file=sys.stderr,
        )
        return 2
    effective_from = valid_until = None
    if args.effective_from:
        effective_from = _parse_moment(args.effective_from, "--effective-from")
        if effective_from is None:
            return 2
    if args.expires is not None and args.valid_until:
        print("error: --expires cannot be used with --valid-until", file=sys.stderr)
        return 2
    if args.valid_until:
        valid_until = _parse_moment(args.valid_until, "--valid-until")
        if valid_until is None:
            return 2
    if args.expires is not None:
        valid_until = _parse_expires(args.expires)
        if valid_until is None:
            return 2
    links = []
    for link in getattr(args, "link", None) or []:
        target = store_mod.find(store_path, link, passphrase=passphrase)
        if target is None:
            print(f"error: no unique note with id {link!r}", file=sys.stderr)
            return 2
        if target["id"] not in links:
            links.append(target["id"])
    supersedes = []
    for item in getattr(args, "supersedes", None) or []:
        target = store_mod.find(store_path, item, passphrase=passphrase)
        if target is None:
            print(f"error: no unique note with id {item!r}", file=sys.stderr)
            return 2
        if target["id"] not in supersedes:
            supersedes.append(target["id"])
    if not text.strip():
        print("error: note text must not be empty", file=sys.stderr)
        return 2
    if template is not None:
        text = template.render(text)
    if args.tags is not None:
        tags = args.tags.split(",")
    elif template is not None:
        tags = list(template.tags)
    else:
        tags = []
    if getattr(args, "apply_suggested_tags", False) and not getattr(args, "suggest_tags", False):
        print("error: --apply-suggested-tags needs --suggest-tags", file=sys.stderr)
        return 2
    if getattr(args, "suggest_tags", False):
        limit = args.suggest_tags_limit if args.suggest_tags_limit is not None else 5
        if not _validate_limit(limit):
            print("error: --suggest-tags-limit must be a positive integer", file=sys.stderr)
            return 2
        existing = store_mod.load_all(store_path, passphrase=passphrase)
        suggestions = search_mod.suggest_tags(existing, text, limit=limit, exclude=tags)
        if not args.apply_suggested_tags:
            # Suggesting only: nothing is saved unless the user
            # explicitly applies the suggestions.
            if not existing or not any(r.get("tags") for r in existing):
                message = (
                    "No tags to suggest: the store has no tagged notes yet. Nothing was saved."
                )
            elif not suggestions:
                message = "No existing tags look relevant to this note. Nothing was saved."
            else:
                message = (
                    "Nothing was saved. Re-run with --apply-suggested-tags to "
                    "save the note with these tags."
                )
            _print_json(
                {"text": text, "suggested_tags": suggestions, "saved": False, "message": message}
            )
            return 0
        if suggestions:
            applied = [item["tag"] for item in suggestions]
            tags = [*tags, *applied]
            print(f"Applied suggested tags: {', '.join(applied)}", file=sys.stderr)
        else:
            print(
                "No tags to suggest from the store; saving without suggested tags.",
                file=sys.stderr,
            )
    elif getattr(args, "suggest_tags_limit", None) is not None:
        print("error: --suggest-tags-limit needs --suggest-tags", file=sys.stderr)
        return 2
    if not args.no_duplicate_check and not getattr(args, "dedupe", False):
        duplicate = store_mod.find_recent_duplicate(
            store_mod.load_all(store_path, passphrase=passphrase), text
        )
        if duplicate is not None:
            stamp = duplicate.get("recorded_at") or duplicate.get("timestamp", "")
            print(
                f"warning: duplicate of {duplicate['id']} saved at {stamp} ({_format_age(stamp)})",
                file=sys.stderr,
            )
    try:
        record = store_mod.append(
            store_path,
            text,
            tags=tags,
            session=_default_session(args, default="default"),
            timestamp=timestamp,
            policy_key=args.policy_key,
            scope=args.scope,
            effective_from=effective_from,
            valid_until=valid_until,
            supersedes=supersedes,
            links=links,
            passphrase=passphrase,
            dedupe=getattr(args, "dedupe", False),
            supersede_similar=getattr(args, "supersede_similar", False),
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not record.get("_deduplicated"):
        _maybe_commit_store(
            _store_path(args), f"remember {record['id']}: {_short_text(record['text'])}"
        )
    if not args.quiet:
        _print_json(record)
    return 0


def cmd_extract(args) -> int:
    if args.limit is not None and not _validate_limit(args.limit):
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    sources = [bool(args.text), bool(args.from_file), bool(args.stdin)]
    if sum(sources) != 1:
        print(
            "error: give the conversation as a text argument, --from-file FILE or --stdin",
            file=sys.stderr,
        )
        return 2
    if args.from_file:
        path = Path(args.from_file).expanduser()
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            print(f"error: no such file: {path}", file=sys.stderr)
            return 2
        except (OSError, UnicodeDecodeError) as exc:
            print(f"error: cannot read {path}: {exc}", file=sys.stderr)
            return 2
        source = args.source or str(path)
    elif args.stdin:
        text = sys.stdin.read()
        source = args.source or "stdin"
    else:
        text = args.text
        source = args.source or "extract"
    if not text.strip():
        print("error: nothing to extract from: input is empty", file=sys.stderr)
        return 2
    try:
        result = extract_mod.extract_facts(
            text,
            use_ollama=not args.rules,
            fallback=not args.no_fallback,
            url=args.ollama_url,
            model=args.model,
            timeout=args.timeout,
        )
    except extract_mod.ExtractionUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    facts = result["facts"][: args.limit]
    saved = []
    if not args.dry_run:
        store_path = _store_path(args)
        passphrase = _passphrase_for(store_path)
        extra_tags = [t for t in (args.tags or "").split(",") if t.strip()]
        for fact in facts:
            saved.append(
                store_mod.append(
                    store_path,
                    fact["text"],
                    tags=["extracted", *extra_tags, *fact["tags"]],
                    session=_default_session(args, default="default"),
                    passphrase=passphrase,
                    extra={"source": source, "extract_method": result["method"]},
                )
            )
    payload = {
        "method": result["method"],
        "model": result["model"],
        "dry_run": bool(args.dry_run),
        "facts": facts,
        "saved": saved,
    }
    if args.json:
        _print_json(payload, single_line=True)
    else:
        label = result["method"] + (f" ({result['model']})" if result["model"] else "")
        verb = "would save" if args.dry_run else "saved"
        print(f"Extracted {len(facts)} fact(s) via {label}; {verb}:")
        for fact in facts:
            tags = f" [{', '.join(fact['tags'])}]" if fact["tags"] else ""
            print(f"- {fact['text']}{tags}")
        if not facts:
            print("- (none found)")
    return 0


def cmd_resolve(args) -> int:
    at = as_of = None
    if args.at:
        at = _parse_moment(args.at, "--at")
        if at is None:
            return 2
    if args.as_of:
        as_of = _parse_moment(args.as_of, "--as-of")
        if as_of is None:
            return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    explanation: list[str] | None = [] if args.explain else None
    result = resolve_mod.resolve(
        records, args.policy_key, at=at, scope=args.scope, as_of=as_of, explanation=explanation
    )
    if args.value_only:
        if result["status"] != "resolved":
            print(f"error: resolve returned {result['status']}", file=sys.stderr)
            return 1
        print(result["value"])
    elif explanation is None:
        _print_json(result)
    else:
        print("\n".join(explanation))
    return 0


def cmd_conflicts(args) -> int:
    records = store_mod.load_all(_store_path(args))
    if args.policy_key:
        found = resolve_mod.find_conflicts(records, args.policy_key, scope=args.scope)
    else:
        # No key: every live contradiction in the store (superseded and
        # expired decision notes do not warn), same entry shape.
        found = resolve_mod.find_contradictions(records, scope=args.scope)
    _print_json(
        {
            "policy_key": args.policy_key,
            "scope": args.scope,
            "conflicts": found,
            "count": len(found),
        }
    )
    return 0


def cmd_similar(args) -> int:
    if not _validate_limit(args.limit):
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    if not 0 < args.threshold <= 1:
        print("error: --threshold must be above 0 and at most 1", file=sys.stderr)
        return 2
    if not args.text.strip():
        print("error: similar text must not be empty", file=sys.stderr)
        return 2
    store_path = _store_path(args)
    records = store_mod.load_all(store_path, passphrase=_passphrase_for(store_path))
    tags = args.tags.split(",") if args.tags else None
    found = conflict_mod.similar_notes(
        records,
        args.text,
        limit=args.limit,
        threshold=args.threshold,
        tags=tags,
        include_superseded=args.include_superseded,
    )
    _print_json(
        {
            "text": args.text,
            "similar": [
                {
                    "id": item["note"].get("id", ""),
                    "text": item["note"].get("text", ""),
                    "tags": item["note"].get("tags", []),
                    "similarity": item["similarity"],
                    "shared_tokens": item["shared_tokens"],
                }
                for item in found
            ],
            "count": len(found),
        },
        single_line=args.json,
    )
    return 0


def _run_client_setup(args, store_path) -> int:
    """Detect MCP clients and wire agent-memory into their configs."""
    clients = None
    if getattr(args, "clients", None):
        clients = [c.strip().lower() for c in args.clients.split(",") if c.strip()]
        unknown = [c for c in clients if c not in setup_mod.CLIENTS]
        if unknown:
            known = ", ".join(sorted(setup_mod.CLIENTS))
            print(
                f"error: unknown client(s) {', '.join(unknown)} (known: {known})", file=sys.stderr
            )
            return 2
    home = Path(args.home).expanduser() if getattr(args, "home", None) else Path.home()
    project = Path(args.project).expanduser() if getattr(args, "project", None) else Path.cwd()
    store = str(store_path) if getattr(args, "store", None) else None
    plan = setup_mod.plan_setup(home, project, store=store, clients=clients)
    results = setup_mod.apply_plan(plan, dry_run=args.dry_run)
    print("MCP client setup" + (" (dry run, nothing written):" if args.dry_run else ":"))
    print(setup_mod.render_results(results, dry_run=args.dry_run))
    return 0


def cmd_init(args) -> int:
    store_path = _store_path(args)
    if getattr(args, "dry_run", False) and not (
        getattr(args, "setup", False) or getattr(args, "hooks", False)
    ):
        print("error: --dry-run needs --setup or --hooks", file=sys.stderr)
        return 2
    if (getattr(args, "setup", False) or getattr(args, "hooks", False)) and (
        args.force or args.encrypt or args.git
    ):
        print(
            "error: --setup/--hooks cannot combine with --force, --encrypt or --git",
            file=sys.stderr,
        )
        return 2
    if args.remote and not args.git:
        print("error: --remote needs --git", file=sys.stderr)
        return 2
    if args.force:
        passphrase = _passphrase_for(store_path)
        records = store_mod.load_all(store_path, passphrase=passphrase)
        count = len(records)
        noun = "note" if count == 1 else "notes"
        if not args.yes:
            print(f"Would clear {count} {noun}. Re-run with --yes to clear.")
            return 0
        store_mod.write_all(store_path, [], passphrase=passphrase)
        print(f"Cleared {count} {noun}.")
        if args.git and not args.encrypt:
            return _cmd_init_git(args, store_path, "Clear memory store")
        if not args.encrypt:
            return 0
        if store_mod.is_encrypted(store_path):
            # The store is encrypted, so a passphrase was resolved above.
            assert passphrase is not None
            store_mod.decrypt_store(store_path, passphrase)
        # Fall through to encrypt the now-empty plain store below.
    if args.encrypt:
        if store_mod.is_encrypted(store_path):
            print(f"Store is already encrypted at {store_path}")
            return 0
        passphrase = _new_passphrase()
        if store_path.exists() and store_path.stat().st_size > 0:
            store_mod.encrypt_store(store_path, passphrase)
        else:
            store_mod.initialize(store_path, passphrase=passphrase)
        print(f"Encrypted store ready at {store_path}")
        if args.git:
            return _cmd_init_git(args, store_path, "Clear memory store")
        return 0
    if getattr(args, "dry_run", False):
        print(f"Store would be created at {store_path} (dry run)")
        code = 0
        if getattr(args, "setup", False):
            code = _run_client_setup(args, store_path)
        if getattr(args, "hooks", False):
            code = _run_hooks_install(args, store_path) or code
        return code
    store_mod.initialize(store_path)
    if args.git:
        return _cmd_init_git(args, store_path, "Initial memory store")
    print(f"Store ready at {store_path}")
    code = 0
    if getattr(args, "setup", False):
        code = _run_client_setup(args, store_path)
    if getattr(args, "hooks", False):
        code = _run_hooks_install(args, store_path) or code
    return code


WELCOME_NOTE = (
    "Welcome to agent-memory-mini. Save a note with: "
    'agent-memory save "supervisor said change the model" - '
    'then ask for it later with: agent-memory ask "what did the supervisor say"'
)


def cmd_start(args) -> int:
    """One-command setup: store, MCP clients, hooks and a welcome note.

    The friendly front door for new users and students. It does what
    `init --setup --hooks` does, then saves one welcome note into an
    empty store so `ask` has something to find straight away. Safe to
    run again: existing configs are left unchanged, hooks are merged,
    and the welcome note is only added when the store has no notes.
    Nothing is cleared, encrypted or sent anywhere.
    """
    store_path = _store_path(args)
    if args.dry_run:
        print(f"Store would be created at {store_path} (dry run)")
    else:
        store_mod.initialize(store_path)
        print(f"Store ready at {store_path}")
    code = _run_client_setup(args, store_path)
    code = _run_hooks_install(args, store_path) or code
    if code:
        return code
    if args.dry_run:
        print("Welcome note would be saved into an empty store (dry run)")
    elif args.no_note:
        print("Welcome note skipped (--no-note).")
    elif store_mod.is_encrypted(store_path):
        print("Welcome note skipped: the store is encrypted.")
    elif store_mod.load_all(store_path):
        print("Welcome note skipped: the store already has notes.")
    else:
        record = store_mod.append(
            store_path, WELCOME_NOTE, tags=["welcome", "getting-started"], session="default"
        )
        print(f"Welcome note saved ({record['id']}). Try:")
        print('  agent-memory ask "what did the supervisor say"')
    print("You are ready. Save your first note:")
    print('  agent-memory save "supervisor said change the model"')
    return 0


def cmd_encrypt(args) -> int:
    store_path = _store_path(args)
    if getattr(args, "change_passphrase", False):
        return _cmd_change_passphrase(store_path)
    if store_mod.is_encrypted(store_path):
        print(f"error: store is already encrypted at {store_path}", file=sys.stderr)
        return 2
    passphrase = _new_passphrase()
    store_mod.encrypt_store(store_path, passphrase)
    print(f"Store encrypted at {store_path}")
    return 0


def _cmd_change_passphrase(store_path: Path) -> int:
    """Rotate the passphrase of an encrypted store (`encrypt --change-passphrase`).

    The current passphrase comes from AGENT_MEMORY_PASSPHRASE or a prompt
    and is verified before the new one is asked for, so a wrong current
    passphrase exits non-zero without prompting further and without
    touching the store. The new passphrase comes from
    AGENT_MEMORY_NEW_PASSPHRASE or two matching prompts. Verification
    runs again under the store lock inside change_passphrase, so a
    concurrent rotation cannot be overwritten with a stale unlock.
    """
    if not store_mod.is_encrypted(store_path):
        print(f"error: store is not encrypted at {store_path}", file=sys.stderr)
        return 2
    current = _passphrase_for(store_path, prompt="Current passphrase: ")
    # The store is encrypted, so a passphrase was resolved above.
    assert current is not None
    # Verify first: a wrong current passphrase raises DecryptionError
    # here, which main() reports with exit code 2, before any prompt
    # for the new passphrase and before anything is written.
    store_mod.load_all(store_path, passphrase=current)
    new = _new_passphrase(NEW_PASSPHRASE_ENV)
    store_mod.change_passphrase(store_path, current, new)
    print("Passphrase changed.")
    return 0


def cmd_decrypt(args) -> int:
    store_path = _store_path(args)
    if not store_mod.is_encrypted(store_path):
        print(f"error: store is not encrypted at {store_path}", file=sys.stderr)
        return 2
    passphrase = _passphrase_for(store_path)
    # The store is encrypted, so a passphrase was resolved above.
    assert passphrase is not None
    store_mod.decrypt_store(store_path, passphrase)
    print(f"Store decrypted at {store_path}")
    return 0


def _cmd_init_git(args, store_path: Path, message: str) -> int:
    """Set up git backing for the store; *message* is used when a commit is made."""
    try:
        gitsync_mod.init_git(store_path, remote=args.remote, message=message)
    except gitsync_mod.GitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Store ready at {store_path} (git-backed)")
    return 0


def cmd_sync(args) -> int:
    if args.json and not args.status:
        print("error: --json needs --status", file=sys.stderr)
        return 2
    try:
        if args.status:
            status = gitsync_mod.sync_status(_store_path(args))
            if args.json:
                print(json.dumps(status))
            else:
                branch = status["branch"] or "(detached HEAD)"
                if status["remote"]:
                    remote = f"{status['remote']} (last fetched)"
                elif status["has_remote"]:
                    remote = "origin (no remote branch yet)"
                else:
                    remote = "none configured"
                ahead = "unknown" if status["ahead"] is None else status["ahead"]
                behind = "unknown" if status["behind"] is None else status["behind"]
                if status["clean"]:
                    tree = "clean"
                else:
                    tree = f"dirty ({status['changed_files']} changed file(s))"
                print(f"Branch: {branch}")
                print(f"Remote: {remote}")
                print(f"Ahead: {ahead}")
                print(f"Behind: {behind}")
                print(f"Last fetch: {status.get('last_fetch') or 'never'}")
                print(f"Working tree: {tree}")
        elif args.dry_run:
            print(gitsync_mod.preview_sync(_store_path(args)))
        else:
            print(gitsync_mod.sync_store(_store_path(args)))
    except gitsync_mod.GitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _validate_limit(limit: int) -> bool:
    return isinstance(limit, int) and limit >= 1


def _parse_date(value: str, flag: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        print(f"error: {flag} must be a YYYY-MM-DD date, got {value!r}", file=sys.stderr)
        return None


def cmd_recall(args) -> int:
    if args.min_score is not None and (not math.isfinite(args.min_score) or args.min_score < 0):
        print("error: --min-score must be a finite non-negative number", file=sys.stderr)
        return 2
    if not _validate_limit(args.limit):
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    if args.offset < 0:
        print("error: --offset must be a non-negative integer", file=sys.stderr)
        return 2
    if args.days is not None and args.days < 1:
        print("error: --days must be a positive integer", file=sys.stderr)
        return 2
    after = before = None
    if args.after:
        after = _parse_date(args.after, "--after")
        if after is None:
            return 2
    if args.before:
        before = _parse_date(args.before, "--before")
        if before is None:
            return 2
    passphrase = _passphrase_for(_store_path(args))
    records = store_mod.load_all(_store_path(args), passphrase=passphrase)
    session = _default_session(args)
    filtered = bool(
        session or args.tag or args.tags or args.days is not None or args.after or args.before
    )
    if filtered and not getattr(args, "include_superseded", False):
        # Outdated state comes from the whole store: a successor
        # outside the filters still replaces its note. Unfiltered
        # recall lets search exclude, keeping index positions aligned.
        outdated = conflict_mod.superseded_ids(records)
        records = [r for r in records if str(r.get("id", "")).strip().lower() not in outdated]
    if session:
        records = [r for r in records if r.get("session") == session]
    if args.tag:
        tag = args.tag.strip().lower()
        records = [r for r in records if tag in {t.lower() for t in r.get("tags", [])}]
    records = summary_mod.filter_by_tags(records, args.tags)
    if args.days is not None:
        records = summary_mod.recent_records(records, args.days)
    records = summary_mod.filter_by_date(records, after, before)
    if args.json and args.format != "json":
        print(f"error: --json cannot be combined with --format {args.format}", file=sys.stderr)
        return 2
    try:
        matches = search_mod.recall(
            records,
            args.query,
            limit=args.offset + args.limit,
            sort=args.sort,
            exact=args.exact,
            fuzzy=args.fuzzy,
            regex=args.regex,
            semantic=args.semantic,
            hybrid=getattr(args, "hybrid", False),
            embed=getattr(args, "embed", False),
            include_superseded=getattr(args, "include_superseded", False),
            min_score=args.min_score,
            store_path=(
                _store_path(args)
                if not (
                    session
                    or args.tag
                    or args.tags
                    or args.days is not None
                    or args.after
                    or args.before
                    or passphrase
                )
                else None
            ),
        )
    except re.error as exc:
        print(f"error: invalid regex {args.query!r}: {exc}", file=sys.stderr)
        return 2
    except embeddings_mod.EmbeddingsUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    results = matches[args.offset :] if args.offset else matches
    if getattr(args, "graph", False) and results:
        all_records = store_mod.load_all(
            _store_path(args), passphrase=_passphrase_for(_store_path(args))
        )
        results = graph_mod.expand(all_records, results)
        if not getattr(args, "include_superseded", False):
            outdated = conflict_mod.superseded_ids(all_records)
            results = [r for r in results if str(r.get("id", "")).strip().lower() not in outdated]
    if args.min_score is not None and not matches:
        print(f"No matching notes with score >= {args.min_score}.", file=sys.stderr)
    if args.format == "markdown":
        return _print_recall_text(_render_recall_markdown(results), out=args.out)
    if args.format == "csv":
        buffer = io.StringIO()
        _write_csv(results, buffer, EXPORT_COLUMNS, lineterminator="\n")
        return _print_recall_text(buffer.getvalue(), out=args.out)
    if args.format == "jsonl":
        text = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in results)
        return _print_recall_text(text, out=args.out)
    return _print_json_out(results, single_line=args.json, out=args.out)


def _render_recall_markdown(results: list, *, full_record: bool = False) -> str:
    """Render Markdown notes, including additional stored fields for show."""
    if not results:
        return "No matching notes.\n"
    lines: list[str] = []
    for record in results:
        tags = ", ".join(record.get("tags", [])) or "none"
        marker = " (via graph)" if record.get("_graph_via") else ""
        lines.append(f"## Note {record.get('id', '')}{marker}")
        lines.append("")
        lines.append(f"- Timestamp: {record.get('timestamp', '')}")
        lines.append(f"- Session: {record.get('session', '')}")
        lines.append(f"- Tags: {tags}")
        if full_record:
            for key in sorted(record.keys() - {"id", "timestamp", "session", "tags", "text"}):
                lines.append(f"- {key}: {json.dumps(record[key], ensure_ascii=False)}")
        lines.append("")
        lines.append(f"{record.get('text', '')}")
        lines.append("")
    return "\n".join(lines) + "\n"


def _print_recall_text(text: str, out: str | None = None) -> int:
    if out is not None:
        try:
            target = Path(out)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"error: cannot write {out}: {exc}", file=sys.stderr)
            return 2
    sys.stdout.write(text)
    return 0


def cmd_graph(args) -> int:
    if args.session is not None and not args.session.strip():
        print("error: --session must not be empty", file=sys.stderr)
        return 2
    if args.json and args.format != "json":
        print(f"error: --json cannot be combined with --format {args.format}", file=sys.stderr)
        return 2
    if args.record_id is None and args.format not in ("dot", "mermaid"):
        print(
            "error: record_id is required unless using --format dot or mermaid",
            file=sys.stderr,
        )
        return 2
    if args.record_id is None and args.depth is not None:
        print("error: --depth requires a record_id", file=sys.stderr)
        return 2
    depth = args.depth if args.depth is not None else 1
    if depth < 1:
        print("error: --depth must be a positive integer", file=sys.stderr)
        return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    if args.session is not None:
        records = [r for r in records if summary_mod.record_session(r) == args.session]
    try:
        if args.format == "dot":
            print(graph_mod.to_dot(records, args.record_id, depth=depth))
            return 0
        if args.format == "mermaid":
            print(graph_mod.to_mermaid(records, args.record_id, depth=depth))
            return 0
        found = graph_mod.neighbours(records, args.record_id, depth=depth)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    note = store_mod.find_in_records(records, args.record_id)
    if args.session is not None and note and note.get("links"):
        links = [link for link in note["links"] if store_mod.find_in_records(records, link)]
        note = {**note, "links": links}
    _print_json(
        {
            "note": note,
            "depth": depth,
            "neighbours": [
                {
                    "id": item["note"].get("id", ""),
                    "text": item["note"].get("text", ""),
                    "tags": item["note"].get("tags", []),
                    "depth": item["depth"],
                    "weight": item["weight"],
                    "via": item["via"],
                }
                for item in found
            ],
        },
        single_line=args.json,
    )
    return 0


def cmd_search(args) -> int:
    if not _validate_limit(args.limit):
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    if args.offset < 0:
        print("error: --offset must be a non-negative integer", file=sys.stderr)
        return 2
    if not args.query.strip():
        print("error: search query must not be empty", file=sys.stderr)
        return 2
    if args.days is not None and args.days < 1:
        print("error: --days must be a positive integer", file=sys.stderr)
        return 2
    after = before = None
    if args.after is not None:
        after = _parse_date(args.after, "--after")
        if after is None:
            return 2
    if args.before is not None:
        before = _parse_date(args.before, "--before")
        if before is None:
            return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    session = _default_session(args)
    if session:
        records = [r for r in records if r.get("session") == session]
    if args.tag:
        tag = args.tag.strip().lower()
        records = [r for r in records if tag in {t.lower() for t in r.get("tags", [])}]
    if args.days is not None:
        records = summary_mod.recent_records(records, args.days)
    records = summary_mod.filter_by_date(records, after, before)
    try:
        results = search_mod.search_text(
            records,
            args.query,
            limit=args.offset + args.limit if args.sort == "relevance" else len(records),
            regex=args.regex,
        )
    except re.error as exc:
        print(f"error: invalid regex {args.query!r}: {exc}", file=sys.stderr)
        return 2
    if not results and not args.json:
        print(f"No notes found matching {args.query!r}.")
        return 0
    if args.sort == "title":
        results.sort(key=_note_title_key)
    elif args.sort == "newest":
        stored_order = {id(record): index for index, record in enumerate(records)}
        results.sort(key=lambda record: stored_order[id(record)], reverse=True)
    _print_json(results[args.offset : args.offset + args.limit], single_line=args.json)
    return 0


def cmd_list(args) -> int:
    if not _validate_limit(args.limit):
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    if args.offset < 0:
        print("error: --offset must be a non-negative integer", file=sys.stderr)
        return 2
    if args.days is not None and args.days < 1:
        print("error: --days must be a positive integer", file=sys.stderr)
        return 2
    after = before = None
    if args.after:
        after = _parse_date(args.after, "--after")
        if after is None:
            return 2
    if args.before:
        before = _parse_date(args.before, "--before")
        if before is None:
            return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    session = _default_session(args)
    if session:
        records = [r for r in records if r.get("session") == session]
    if args.tag:
        tag = args.tag.strip().lower()
        records = [r for r in records if tag in {t.lower() for t in r.get("tags", [])}]
    records = summary_mod.filter_by_tags(records, args.tags)
    records = summary_mod.filter_by_tags_any(records, args.tags_any)
    if args.days is not None:
        records = summary_mod.recent_records(records, args.days)
    records = summary_mod.filter_by_date(records, after, before)
    if getattr(args, "sort", None) == "title":
        ordered = sorted(records, key=_note_title_key, reverse=args.reverse)
        selected = ordered[args.offset : args.offset + args.limit]
        _print_json(selected, single_line=args.json)
        return 0
    # Page from the newest end: --offset skips that many selected notes
    # before --limit applies, so limit+offset walks to older pages.
    end = len(records) - args.offset
    selected = records[max(0, end - args.limit) : end] if end > 0 else []
    _print_json(selected if args.reverse else selected[::-1], single_line=args.json)
    return 0


def _note_title_key(record) -> str:
    title = record.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip().casefold()
    for line in str(record.get("text") or "").splitlines():
        if line.strip():
            return line.strip().casefold()
    return ""


def cmd_summary(args) -> int:
    if args.days is not None and args.days < 1:
        print("error: --days must be a positive integer", file=sys.stderr)
        return 2
    if args.top is not None and args.top < 1:
        print("error: --top must be a positive integer", file=sys.stderr)
        return 2
    smart = getattr(args, "smart", False)
    if args.format == "csv" and (smart or args.json):
        print("error: --format csv cannot be combined with --smart or --json", file=sys.stderr)
        return 2
    if not smart and (getattr(args, "limit", None) is not None or getattr(args, "tag", None)):
        print("error: --limit and --tag need --smart", file=sys.stderr)
        return 2
    if smart and args.top is not None:
        print("error: --top cannot be used with --smart (use --limit)", file=sys.stderr)
        return 2
    if smart and not _validate_limit(args.limit if args.limit is not None else 5):
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    session = _default_session(args)
    if session:
        records = [r for r in records if r.get("session") == session]
    if args.session:
        records = [r for r in records if r.get("session") == args.session]
    if smart:
        if args.tag:
            tag = args.tag.strip().lower()
            records = [r for r in records if tag in {t.lower() for t in r.get("tags", [])}]
        records = summary_mod.recent_records(records, args.days)
        result = summary_mod.smart_summary(
            records, limit=args.limit if args.limit is not None else 5
        )
        result["days"] = args.days
        if args.format == "markdown":
            print(summary_mod.render_smart_markdown(result), end="")
            return 0
        return _print_json_out(result, single_line=args.json, out=args.out)
    result = summary_mod.summarise(records, days=args.days, top=args.top)
    if args.format == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n", quoting=csv.QUOTE_NONNUMERIC)
        writer.writerow(("section", "name", "count"))
        writer.writerows(("total", key, result[key]) for key in ("total", "recent"))
        for section in ("by_tag", "by_session", "by_day"):
            writer.writerows((section, name, count) for name, count in result[section].items())
        return _print_text_out(buffer.getvalue(), args.out)
    if args.format == "markdown":
        print(summary_mod.render_markdown(result), end="")
        return 0
    return _print_json_out(result, single_line=args.json, out=args.out)


def cmd_count(args) -> int:
    if args.days is not None and args.days < 1:
        print("error: --days must be a positive integer", file=sys.stderr)
        return 2
    after = before = None
    if args.after is not None:
        after = _parse_date(args.after, "--after")
        if after is None:
            return 2
    if args.before is not None:
        before = _parse_date(args.before, "--before")
        if before is None:
            return 2
    if after is not None and before is not None and after > before:
        print("error: --after must be on or before --before", file=sys.stderr)
        return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    session = _default_session(args)
    if session:
        records = [r for r in records if r.get("session") == session]
    if args.tag:
        tag = args.tag.strip().lower()
        records = [r for r in records if tag in {t.lower() for t in r.get("tags", [])}]
    if args.days is not None:
        records = summary_mod.recent_records(records, args.days)
    records = summary_mod.filter_by_date(records, after, before)
    print(json.dumps({"count": len(records)}, ensure_ascii=False))
    return 0


def cmd_stats(args) -> int:
    if args.days is not None and args.days < 1:
        print("error: --days must be a positive integer", file=sys.stderr)
        return 2
    if args.top is not None and args.top < 1:
        print("error: --top must be a positive integer", file=sys.stderr)
        return 2
    markdown = args.format == "markdown"
    if markdown and (args.json or args.by_tag):
        print(
            "error: --format markdown cannot be combined with --json or --by-tag", file=sys.stderr
        )
        return 2
    store_path = _store_path(args)
    records = store_mod.load_all(store_path, passphrase=_passphrase_for(store_path))
    try:
        store_size = store_path.stat().st_size
    except OSError:
        store_size = 0
    result = summary_mod.store_stats(
        records, days=args.days, store_size_bytes=store_size, top=args.top
    )
    if markdown:
        print(summary_mod.render_stats_markdown(result), end="")
        return 0
    if getattr(args, "by_tag", False):
        untagged = summary_mod.count_untagged(records, days=args.days)
        if args.json:
            breakdown = {"by_tag": result["by_tag"], "untagged": untagged}
            if "other" in result:
                breakdown["other"] = result["other"]["by_tag"]
            _print_json(breakdown, single_line=True)
            return 0
        if not result["by_tag"] and not untagged:
            print("No tags found.")
            return 0
        for tag, count in result["by_tag"].items():
            print(f"{tag}: {count}")
        if "other" in result and result["other"]["by_tag"]:
            print(f"other: {result['other']['by_tag']}")
        if untagged:
            print(f"(untagged): {untagged}")
        return 0

    by_session = getattr(args, "by_session", False)
    if not by_session and not getattr(args, "by_tag", False):
        _print_json(result, single_line=args.json)
        return 0
    key = "by_session" if by_session else "by_tag"
    counts = result[key]
    untagged = 0 if by_session else summary_mod.count_untagged(records, days=args.days)
    if args.json:
        breakdown = {key: counts}
        if not by_session:
            breakdown["untagged"] = untagged
        if "other" in result:
            breakdown["other"] = result["other"][key]
        _print_json(breakdown, single_line=True)
        return 0
    if not counts and not untagged:
        print("No sessions found." if by_session else "No tags found.")
        return 0
    for name, count in counts.items():
        print(f"{name}: {count}")
    if "other" in result and result["other"][key]:
        label = "(other sessions)" if by_session else "other"
        print(f"{label}: {result['other'][key]}")
    if untagged:
        print(f"(untagged): {untagged}")
    return 0


def cmd_sessions(args) -> int:
    if args.limit is not None and args.limit < 1:
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    counts = summary_mod.count_sessions(records)
    if args.sort == "count":
        counts = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    elif args.sort == "name":
        counts = dict(sorted(counts.items(), key=lambda item: item[0]))
    if args.limit is not None:
        counts = dict(list(counts.items())[: args.limit])
    _print_json(counts, single_line=args.json)
    return 0


def cmd_sessions_prune(args) -> int:
    """Delete empty or stale sessions, previewing unless --yes is given.

    Like forget and backups --clean, nothing is deleted without --yes:
    --dry-run (or omitting --yes) only lists what would go. The session
    named in the config file, if any, is the current session and is
    never pruned.
    """
    if getattr(args, "json", False):
        print("error: --json cannot be used with sessions prune", file=sys.stderr)
        return 2
    if getattr(args, "sort", None):
        print("error: --sort cannot be used with sessions prune", file=sys.stderr)
        return 2
    days = None
    if args.older_than is not None:
        days = store_mod.parse_older_than(args.older_than)
        if days is None:
            print(
                "error: --older-than must be a number of days followed by d (e.g. 30d)",
                file=sys.stderr,
            )
            return 2
        if days < 1:
            print("error: --older-than must be at least 1d", file=sys.stderr)
            return 2
    elif not args.empty:
        print(
            "error: sessions prune requires --older-than Nd or --empty",
            file=sys.stderr,
        )
        return 2
    store_path = _store_path(args)
    passphrase = _passphrase_for(store_path)
    records = store_mod.load_all(store_path, passphrase=passphrase)
    current = load_config_file().get("session")
    now = datetime.now(timezone.utc)
    candidates, protected = summary_mod.session_prune_candidates(
        records,
        older_than_days=days,
        empty=args.empty,
        current_session=current,
        known_sessions=[current] if current else [],
        now=now,
    )
    kept = f" Kept current session {protected!r}." if protected else ""
    if not candidates:
        print(f"No sessions to prune.{kept}")
        return 0
    noun = "session" if len(candidates) == 1 else "sessions"
    if args.dry_run or not args.yes:
        described = []
        for candidate in candidates:
            if candidate["count"] == 0:
                described.append(f"{candidate['session']} (empty)")
            else:
                age = (now - candidate["newest"]).days
                age_noun = "day" if age == 1 else "days"
                described.append(f"{candidate['session']} (last note {age} {age_noun} ago)")
        hint = "" if args.dry_run else " Re-run with --yes to delete."
        print(f"Would delete {len(candidates)} {noun}: {', '.join(described)}.{hint}{kept}")
        return 0
    doomed = {candidate["session"] for candidate in candidates}
    keep = [r for r in records if summary_mod.record_session(r) not in doomed]
    if len(keep) != len(records):
        store_mod.write_all(store_path, keep, passphrase=passphrase)
        _maybe_commit_store(store_path, f"sessions prune: delete {', '.join(sorted(doomed))}")
    names = ", ".join(candidate["session"] for candidate in candidates)
    print(f"Deleted {len(candidates)} {noun}: {names}.{kept}")
    return 0


def cmd_tags(args) -> int:
    if args.min_count is not None and not _validate_limit(args.min_count):
        print("error: --min-count must be a positive integer", file=sys.stderr)
        return 2
    if args.limit is not None and not _validate_limit(args.limit):
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    session = _default_session(args)
    if session:
        records = [r for r in records if r.get("session") == session]
    counts = summary_mod.count_tags(records)
    if args.min_count is not None:
        counts = {tag: count for tag, count in counts.items() if count >= args.min_count}
    if args.sort == "count":
        counts = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    elif args.sort == "name":
        counts = dict(sorted(counts.items(), key=lambda item: item[0]))
    if args.limit is not None:
        counts = dict(list(counts.items())[: args.limit])
    _print_json(counts, single_line=args.json)
    return 0


def cmd_sessions_rename(args) -> int:
    """Rename a session on every note; mirrors tags rename."""
    if getattr(args, "json", False):
        print("error: --json cannot be used with sessions rename", file=sys.stderr)
        return 2
    old = (args.old_name or "").strip()
    new = (args.new_name or "").strip()
    if not old or not new:
        print("error: session names must not be empty", file=sys.stderr)
        return 2
    if old == new:
        print(f"Session '{old}' is already named '{new}'; no notes changed.")
        return 0
    store_path = _store_path(args)
    passphrase = _passphrase_for(store_path)
    changed = store_mod.rename_session(
        store_path, old, new, passphrase=passphrase, dry_run=args.dry_run
    )
    noun = "note" if changed == 1 else "notes"
    if changed == 0:
        print(f"No notes in session '{old}'; nothing renamed.")
        return 0
    if args.dry_run:
        print(f"Would rename session '{old}' to '{new}' on {changed} {noun}.")
        return 0
    _maybe_commit_store(store_path, f"sessions rename {old} to {new}")
    print(f"Renamed session '{old}' to '{new}' on {changed} {noun}.")
    return 0


def cmd_tags_rename(args) -> int:
    # A rename covers every note in the store, so refuse listing flags.
    if (
        getattr(args, "session", None)
        or getattr(args, "sort", None)
        or getattr(args, "limit", None) is not None
        or getattr(args, "json", False)
    ):
        print(
            "error: --session, --sort, --limit, and --json only apply to listing tags; "
            "tags rename covers every note",
            file=sys.stderr,
        )
        return 2
    old_names = store_mod.normalize_tags([args.old_tag])
    new_names = store_mod.normalize_tags([args.new_tag])
    if not old_names or not new_names:
        print("error: tag names must not be empty", file=sys.stderr)
        return 2
    old, new = old_names[0], new_names[0]
    store_path = _store_path(args)
    passphrase = _passphrase_for(store_path)
    if old == new:
        records = store_mod.load_all(store_path, passphrase=passphrase)
        if not any(isinstance(r.get("tags"), list) and old in r["tags"] for r in records):
            print(f"No notes tagged '{old}'; nothing renamed.")
            return 0
        print(f"Tag '{old}' is already named '{new}'; no notes changed.")
        return 0
    changed = store_mod.rename_tag(
        store_path, old, new, passphrase=passphrase, dry_run=args.dry_run
    )
    noun = "note" if changed == 1 else "notes"
    if changed == 0:
        print(f"No notes tagged '{old}'; nothing renamed.")
        return 0
    if args.dry_run:
        print(f"Would rename tag '{old}' to '{new}' on {changed} {noun}.")
        return 0
    _maybe_commit_store(store_path, f"tags rename {old} to {new}")
    print(f"Renamed tag '{old}' to '{new}' on {changed} {noun}.")
    return 0


def cmd_export(args) -> int:
    if args.limit is not None and args.limit < 1:
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    if args.days is not None and args.days < 1:
        print("error: --days must be a positive integer", file=sys.stderr)
        return 2
    if args.format == "handoff" and args.days is None:
        # A handoff brief covers the last 7 days unless --days says otherwise.
        args.days = 7
    columns = _parse_export_columns(args)
    if columns is None:
        return 2
    if args.sort and args.format in ("handoff", "obsidian"):
        print(f"error: --sort cannot be used with --format {args.format}", file=sys.stderr)
        return 2
    if args.format == "obsidian":
        if not args.out:
            print(
                "error: --format obsidian requires --out DIRECTORY "
                "(one Markdown file per note is written there)",
                file=sys.stderr,
            )
            return 2
        if Path(args.out).exists() and not Path(args.out).is_dir():
            print(f"error: --out {args.out} exists and is not a directory", file=sys.stderr)
            return 2
    after = before = None
    if args.after:
        after = _parse_date(args.after, "--after")
        if after is None:
            return 2
    if args.before:
        before = _parse_date(args.before, "--before")
        if before is None:
            return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    session = _default_session(args)
    if session:
        records = [r for r in records if r.get("session") == session]
    if args.tag:
        tag = args.tag.strip().lower()
        records = [r for r in records if tag in {t.lower() for t in r.get("tags", [])}]
    records = summary_mod.filter_by_tags(records, args.tags)
    if args.days is not None:
        records = summary_mod.recent_records(records, args.days)
    records = summary_mod.filter_by_date(records, after, before)
    if args.sort == "date":
        records = sorted(records, key=handoff_mod._record_time)
    elif args.sort == "title":
        records = sorted(records, key=_note_title_key)
    if args.limit is not None:
        records = records[: args.limit]
    if args.format == "obsidian":
        return _export_obsidian(args, records)
    if args.format == "xml":
        # Validate the whole document before opening (and truncating) --out.
        document = _render_export_xml(records)
        if args.out:
            Path(args.out).write_text(document, encoding="utf-8", newline="")
        else:
            # XML without a declaration defaults to UTF-8, regardless of the shell's encoding.
            if sys.stdout.encoding != "utf-8":
                document = document.encode("ascii", "xmlcharrefreplace").decode("ascii")
            sys.stdout.write(document)
        return 0
    if args.out:
        with open(args.out, "w", newline="", encoding="utf-8") as out:
            return _export_records(args, records, out, columns)
    return _export_records(args, records, sys.stdout, columns)


EXPORT_COLUMNS = ("id", "timestamp", "session", "text", "tags")


def _parse_export_columns(args) -> list | None:
    """Parse --columns into a deduped column list, or None after printing an error."""
    if args.columns is None:
        return list(EXPORT_COLUMNS)
    if args.format != "csv":
        print("error: --columns only works with --format csv", file=sys.stderr)
        return None
    columns = []
    for raw_name in args.columns.split(","):
        name = raw_name.strip()
        if name not in EXPORT_COLUMNS:
            valid = ", ".join(EXPORT_COLUMNS)
            print(
                f"error: unknown export column {name!r}; valid columns: {valid}",
                file=sys.stderr,
            )
            return None
        if name not in columns:
            columns.append(name)
    return columns


def _export_column_value(record, column: str) -> str:
    if column == "tags":
        return ";".join(record.get("tags", []))
    return record.get(column, "")


def _render_export_xml(records) -> str:
    """Render one XML document, including when no notes match."""
    import xml.etree.ElementTree as ET

    root = ET.Element("notes")
    for record in records:
        note = ET.SubElement(root, "note")
        for field in ("id", "timestamp", "session", "title", "text"):
            if field == "title" and not record.get(field):
                continue
            ET.SubElement(note, field).text = str(record.get(field, ""))
        values = record.get("tags", [])
        if not isinstance(values, list):
            raise ValueError("note tags must be a list for XML export")
        tags = ET.SubElement(note, "tags")
        for tag in values:
            ET.SubElement(tags, "tag").text = tag

    document = ET.tostring(root, encoding="unicode")
    # ElementTree escapes markup but allows characters forbidden by XML 1.0.
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", document):
        raise ValueError("selected notes contain a character that XML 1.0 cannot represent")
    # XML parsers normalize literal carriage returns to newlines.
    return document.replace("\r", "&#13;") + "\n"


def _render_export_html(records) -> str:
    """Standalone HTML page for `export --format html`; all note data escaped."""
    esc = lambda value: html.escape(str(value), quote=True)  # noqa: E731
    lines = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        "<title>agent-memory export</title>",
        "<style>body{font-family:system-ui,sans-serif;max-width:46rem;margin:2rem auto;"
        "padding:0 1rem;line-height:1.5}article{border-top:1px solid #ccc;padding:1rem 0}"
        ".meta{color:#555;font-size:.9em}.text{white-space:pre-wrap}</style>",
        "</head>",
        "<body>",
        "<h1>agent-memory export</h1>",
    ]
    if not records:
        lines.append("<p>No notes to export.</p>")
    for record in records:
        title = record.get("title") or f"Note {record.get('id', '')}".strip()
        tags = [t for t in record.get("tags", []) if isinstance(t, str) and t.strip()]
        lines.append("<article>")
        lines.append(f"<h2>{esc(title)}</h2>")
        meta = []
        if record.get("timestamp"):
            meta.append(f"<time>{esc(record['timestamp'])}</time>")
        if record.get("session"):
            meta.append(f"Session: {esc(record['session'])}")
        if record.get("id"):
            meta.append(f"ID: {esc(record['id'])}")
        if meta:
            lines.append(f'<p class="meta">{" | ".join(meta)}</p>')
        if tags:
            items = "".join(f"<li>{esc(tag)}</li>" for tag in tags)
            lines.append(f'<ul class="tags">{items}</ul>')
        lines.append(f'<div class="text">{esc(record.get("text", ""))}</div>')
        lines.append("</article>")
    lines.extend(["</body>", "</html>"])
    return "\n".join(lines) + "\n"


def _obsidian_filename(record, used: set) -> str:
    """Safe, deterministic vault filename: title slug plus note id."""
    title = str(record.get("title") or "").strip()
    if not title:
        title = (
            str(record.get("text", "")).strip().splitlines()[0]
            if str(record.get("text", "")).strip()
            else "note"
        )
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower()[:60].strip("-")
    note_id = re.sub(r"[^A-Za-z0-9]+", "-", str(record.get("id", ""))).strip("-")
    stem = "-".join(part for part in (slug or "note", note_id) if part)
    name = f"{stem}.md"
    counter = 2
    while name in used:
        name = f"{stem}-{counter}.md"
        counter += 1
    used.add(name)
    return name


def _render_obsidian_note(record) -> str:
    """One vault note: YAML frontmatter (tags, session) plus the note text."""
    quote = lambda value: json.dumps(str(value), ensure_ascii=False)  # noqa: E731
    title = str(record.get("title") or "").strip()
    if not title:
        text = str(record.get("text", "")).strip()
        title = text.splitlines()[0] if text else f"Note {record.get('id', '')}".strip()
    tags = [t for t in record.get("tags", []) if isinstance(t, str) and t.strip()]
    lines = ["---", f"id: {quote(record.get('id', ''))}", f"title: {quote(title)}"]
    if record.get("timestamp"):
        lines.append(f"created: {quote(record['timestamp'])}")
    lines.append(f"session: {quote(record.get('session', 'default'))}")
    if tags:
        lines.append("tags:")
        lines.extend(f"  - {quote(tag)}" for tag in tags)
    else:
        lines.append("tags: []")
    lines.extend(["---", "", str(record.get("text", "")).rstrip(), ""])
    return "\n".join(lines)


def _export_obsidian(args, records) -> int:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    used: set = set()
    for record in records:
        path = out_dir / _obsidian_filename(record, used)
        path.write_text(_render_obsidian_note(record), encoding="utf-8")
    noun = "note" if len(records) == 1 else "notes"
    print(f"Exported {len(records)} {noun} to {out_dir}.")
    return 0


def _export_records(args, records, out, columns) -> int:
    if args.format == "txt":
        for index, record in enumerate(records):
            if index:
                print(file=out)
            print(record["text"], file=out)
        return 0
    if args.format == "html":
        out.write(_render_export_html(records))
        return 0
    if args.format == "handoff":
        out.write(handoff_mod.render_handoff(records, days=args.days if args.days else 7))
        return 0
    if args.format == "markdown":
        if not records:
            out.write("No notes to export.\n")
            return 0
        for record in records:
            tags = ", ".join(record.get("tags", [])) or "none"
            out.write(f"## Note {record['id']}\n\n")
            out.write(f"- Timestamp: {record.get('timestamp', '')}\n")
            out.write(f"- Session: {record.get('session', '')}\n")
            out.write(f"- Tags: {tags}\n\n")
            out.write(f"{record['text']}\n\n")
        return 0
    if args.format == "jsonl":
        for record in records:
            print(json.dumps(record, ensure_ascii=False), file=out)
        return 0
    if args.format == "json":
        print(json.dumps(records, ensure_ascii=False, indent=2), file=out)
        return 0
    _write_csv(records, out, columns)
    return 0


def _write_csv(records, out, columns, *, lineterminator="\r\n") -> None:
    writer = csv.writer(out, lineterminator=lineterminator)
    writer.writerow(columns)
    for r in records:
        writer.writerow([_export_column_value(r, column) for column in columns])


def _markdown_import_rows(contents: str):
    """Parse the sections `export --format markdown` writes, line by line.

    Each section is a `## Note <id>` heading, a blank line, three `- Key: value`
    lines (Timestamp, Session, Tags), a blank line, the note text, then a blank line.
    Malformed sections are reported with the line where they start and skipped;
    valid sections after them still import.
    """
    lines = contents.splitlines()
    index = 0
    total = len(lines)
    while index < total:
        if not lines[index].strip():
            index += 1
            continue
        start = index
        if not lines[index].startswith("## Note "):
            yield start + 1, None, "expected a ## Note heading"
            index += 1
            while index < total and not lines[index].startswith("## Note "):
                index += 1
            continue
        index += 1
        # The exporter writes a blank line between the heading and the header lines.
        while index < total and not lines[index].strip():
            index += 1
        header = {"timestamp": "", "session": "", "tags": ""}
        ok = True
        while index < total and lines[index].startswith("- "):
            key, _, value = lines[index][2:].partition(": ")
            name = key.strip().lower()
            if name in header:
                header[name] = value.strip()
            else:
                ok = False
                yield index + 1, None, f"unknown header {key!r}"
                break
            index += 1
        if not ok:
            while index < total and not lines[index].startswith("## Note "):
                index += 1
            continue
        # The exporter writes a blank line after the header lines, before the text.
        if index < total and lines[index].strip():
            yield index + 1, None, "expected a blank line after the headers"
            while index < total and not lines[index].startswith("## Note "):
                index += 1
            continue
        index += 1
        # The note text may contain blank lines (multiple paragraphs); it runs until
        # the next section heading or EOF. Only trailing blank lines are dropped.
        body = []
        while index < total and not lines[index].startswith("## Note "):
            body.append(lines[index])
            index += 1
        text = "\n".join(body).strip()
        if not text:
            yield start + 1, None, "section has no note text"
            continue
        tags = header["tags"]
        tag_list = [] if tags == "none" else [t.strip() for t in tags.split(",") if t.strip()]
        record = {
            "text": text,
            "session": header["session"] or "default",
            "tags": tag_list,
        }
        if header["timestamp"]:
            record["timestamp"] = header["timestamp"]
        yield start + 1, record, _import_line_error(record)


def _txt_import_rows(contents: str):
    """Parse plain text notes separated by one or more blank lines.

    Each block of consecutive non-blank lines becomes one note, preserving
    internal newlines. Leading, trailing, and repeated blank lines are skipped.
    No metadata is fabricated: notes use the default session and empty tags.
    """
    lines = contents.splitlines()
    index = 0
    total = len(lines)
    while index < total:
        if not lines[index].strip():
            index += 1
            continue
        start = index
        body = []
        while index < total and lines[index].strip():
            body.append(lines[index])
            index += 1
        text = "\n".join(body).strip()
        record = {"text": text, "session": "default", "tags": []}
        yield start + 1, record, _import_line_error(record)


def _jsonl_import_rows(contents: str):
    for number, line in enumerate(contents.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            yield number, None, f"invalid JSON: {exc}"
        else:
            yield number, value, _import_line_error(value)


def _csv_import_rows(contents: str, *, notion: bool = False):
    reader = csv.reader(io.StringIO(contents, newline=""), strict=True)
    columns = next(reader, [])
    if notion:
        columns = [column.strip().casefold() for column in columns]
        if not {"name", "title"}.intersection(columns):
            raise ValueError("Notion CSV requires a Name or Title column")
    elif "text" not in columns:
        raise ValueError("CSV header is missing the required 'text' column")
    if len(set(columns)) != len(columns):
        raise ValueError("duplicate CSV column name")
    return _csv_records(reader, columns, notion=notion)


def _csv_records(reader, columns, *, notion: bool = False):
    while True:
        # A quoted note can span physical lines. Report the start of the record.
        number = reader.line_num + 1
        try:
            row = next(reader)
        except StopIteration:
            return
        except csv.Error as exc:
            yield number, None, f"invalid CSV: {exc}"
            continue
        if not row:
            continue
        if len(row) != len(columns):
            yield number, None, f"expected {len(columns)} columns, got {len(row)}"
            continue
        value = dict(zip(columns, row))
        if notion:
            title = value.get("name", "").strip() or value.get("title", "").strip()
            body = value.get("text", "").strip()
            value["text"] = "\n\n".join(part for part in (title, body) if part)
        separator = "," if notion else ";"
        value["tags"] = [
            tag.strip() for tag in value.get("tags", "").split(separator) if tag.strip()
        ]
        yield number, value, _import_line_error(value)


def cmd_import(args) -> int:
    """Import CSV, JSONL, Markdown or plain text notes, or preview counts."""
    dry_run = bool(getattr(args, "dry_run", False))
    extra_tags = store_mod.normalize_tags(args.tags.split(",")) if args.tags is not None else []
    if args.tags is not None and not extra_tags:
        print("error: --tags must contain at least one tag", file=sys.stderr)
        return 2
    session = args.session.strip() if args.session is not None else None
    if session == "":
        print("error: --session must not be empty", file=sys.stderr)
        return 2
    store_path = _store_path(args)
    input_path = Path(args.file)
    if not input_path.exists():
        print(f"error: no such file: {input_path}", file=sys.stderr)
        return 2
    try:
        # Snapshot the input before appending, even if importing the store itself.
        fmt = getattr(args, "format", None)
        if fmt is None:
            suffix = input_path.suffix.lower()
            fmt = (
                "csv"
                if suffix == ".csv"
                else "markdown"
                if suffix in (".md", ".markdown")
                else "jsonl"
            )
        if fmt in ("csv", "notion-csv"):
            rows = _csv_import_rows(
                input_path.read_bytes().decode("utf-8-sig"), notion=fmt == "notion-csv"
            )
        elif fmt == "markdown":
            rows = _markdown_import_rows(input_path.read_text(encoding="utf-8"))
        elif fmt == "txt":
            rows = _txt_import_rows(input_path.read_text(encoding="utf-8-sig"))
        else:
            rows = _jsonl_import_rows(input_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, csv.Error) as exc:
        print(f"error: cannot read {input_path}: {exc}", file=sys.stderr)
        return 2
    passphrase = None if dry_run else _passphrase_for(store_path)
    imported = 0
    skipped_lines: list[int] = []
    for number, value, reason in rows:
        if reason is not None:
            print(f"skipped line {number}: {reason}", file=sys.stderr)
            skipped_lines.append(number)
            continue
        if not dry_run:
            store_mod.append(
                store_path,
                value["text"],
                tags=[*(value.get("tags") or []), *extra_tags],
                session=session or value.get("session") or "default",
                passphrase=passphrase,
            )
        imported += 1
    if dry_run:
        if skipped_lines:
            joined = ", ".join(str(n) for n in skipped_lines)
            print(f"Would import {imported} notes, skip {len(skipped_lines)} lines ({joined}).")
        else:
            print(f"Would import {imported} notes, skip 0 lines.")
        return 0
    print(f"Imported {imported} notes, skipped {len(skipped_lines)} lines.")
    if imported:
        _maybe_commit_store(store_path, f"import {imported} notes from {input_path.name}")
    return 0


def _import_line_error(value) -> str | None:
    """Why *value* is not an importable record, or None when it is valid."""
    if not isinstance(value, dict):
        return "line is not a JSON object"
    text = value.get("text")
    if not isinstance(text, str) or not text.strip():
        return "missing or empty text"
    tags = value.get("tags")
    if tags is not None and (
        not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags)
    ):
        return "tags must be a list of strings"
    session = value.get("session")
    if session is not None and not isinstance(session, str):
        return "session must be a string"
    return None


def _yaml_scalar(value) -> str:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("cannot show a non-finite number as YAML")
        # Some readers treat 1e-07 as a string unless the mantissa has a decimal point.
        return re.sub(r"^(-?\d+)e", r"\1.0e", repr(value))
    # YAML 1.2 accepts JSON scalars. Escape control and line-break characters
    # that JSON permits but YAML readers may reject or fold into spaces.
    return re.sub(
        r"[\x7f-\x9f\u2028\u2029\ud800-\udfff\ufffe\uffff]",
        lambda match: f"\\u{ord(match[0]):04x}",
        json.dumps(value, ensure_ascii=False),
    )


def _yaml_field(key: str, value, *, block: bool = False) -> str:
    plain_keys = ("id", "timestamp", "recorded_at", "session", "text", "tags")
    name = key if key in plain_keys else _yaml_scalar(key)
    # YAML limits implicit keys to 1024 characters.
    if len(name) > 1024:
        name = f"? {name}" + ("\n" if block else " ")
    return f"{name}: {_yaml_value(value)}"


def _yaml_value(value) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_yaml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(_yaml_field(k, v) for k, v in value.items()) + "}"
    return _yaml_scalar(value)


def _render_note_yaml(record: dict) -> str:
    """Render a block mapping with flow-style lists and nested fields."""
    return "\n".join(_yaml_field(k, v, block=True) for k, v in record.items())


def cmd_show(args) -> int:
    record = store_mod.find(
        _store_path(args), args.record_id, passphrase=_passphrase_for(_store_path(args))
    )
    if record is None:
        print(f"error: no unique note with id {args.record_id!r}", file=sys.stderr)
        return 2
    output_format = getattr(args, "format", "json")
    if output_format == "text":
        print(record.get("text", ""))
        return 0
    if output_format == "markdown":
        print(_render_recall_markdown([record], full_record=True), end="")
        return 0
    if output_format == "yaml":
        print(_render_note_yaml(record))
        return 0
    _print_json(record)
    return 0


def cmd_edit(args) -> int:
    store_path = _store_path(args)
    passphrase = _passphrase_for(store_path)
    if all(
        value is None
        for value in (args.text, args.append, args.tags, args.remove_tag, args.add_tag)
    ):
        print(
            "error: edit requires --text, --append, --tags, --remove-tag, or --add-tag",
            file=sys.stderr,
        )
        return 2
    try:
        record = store_mod.update(
            store_path,
            args.record_id,
            text=args.text,
            append_text=args.append,
            tags=args.tags.split(",") if args.tags is not None else None,
            remove_tag=args.remove_tag,
            add_tag=args.add_tag,
            passphrase=passphrase,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if record is None:
        print(f"error: no unique note with id {args.record_id!r}", file=sys.stderr)
        return 2
    _maybe_commit_store(store_path, f"edit {record['id']}: {_short_text(record['text'])}")
    if not args.quiet:
        _print_json(record)
    return 0


def cmd_forget(args) -> int:
    def report(count: int, message: str, *, preview: bool = False) -> None:
        if args.format == "json":
            _print_json(
                {"matched": count, "deleted": 0 if preview else count, "dry_run": preview},
                single_line=True,
            )
        else:
            print(message)

    if args.record_id and args.tag:
        print("error: provide either a record_id or --tag, not both", file=sys.stderr)
        return 2
    if args.tag and args.before:
        print("error: provide either --tag or --before, not both", file=sys.stderr)
        return 2
    targets = [bool(args.record_id), bool(args.before), bool(args.session), bool(args.tag)]
    if sum(targets) > 1:
        print(
            "error: forget takes one target at a time: record_id, --before or --session",
            file=sys.stderr,
        )
        return 2
    if args.session:
        store_path = _store_path(args)
        passphrase = _passphrase_for(store_path)
        records = store_mod.load_all(store_path, passphrase=passphrase)
        matches = sum(1 for r in records if r.get("session") == args.session)
        noun = "note" if matches == 1 else "notes"
        if not args.yes or args.dry_run:
            report(
                matches,
                f"Would delete {matches} {noun} in session {args.session!r}. "
                "Re-run with --yes to delete.",
                preview=True,
            )
            return 0
        deleted = store_mod.delete_by_session(store_path, args.session, passphrase=passphrase)
        noun = "note" if deleted == 1 else "notes"
        report(deleted, f"Deleted {deleted} {noun}.")
        _maybe_commit_store(store_path, f"forget session {args.session!r}")
        return 0
    if args.tag:
        store_path = _store_path(args)
        passphrase = _passphrase_for(store_path)
        records = store_mod.load_all(store_path, passphrase=passphrase)
        tag = args.tag.strip().lower()
        matches = sum(1 for r in records if tag in [str(t).lower() for t in r.get("tags", [])])
        if not args.yes or args.dry_run:
            noun = "note" if matches == 1 else "notes"
            report(
                matches,
                f"Would delete {matches} {noun} tagged '{tag}'. Re-run with --yes to delete.",
                preview=True,
            )
            return 0
        deleted = store_mod.delete_by_tag(store_path, tag, passphrase=passphrase)
        noun = "note" if deleted == 1 else "notes"
        report(deleted, f"Deleted {deleted} {noun}.")
        _maybe_commit_store(store_path, f"forget notes tagged {tag}")
        return 0
    if args.before:
        cutoff = _parse_date(args.before, "--before")
        if cutoff is None:
            return 2
        store_path = _store_path(args)
        passphrase = _passphrase_for(store_path)
        records = store_mod.load_all(store_path, passphrase=passphrase)
        keep = []
        matches = 0
        for r in records:
            day = date.fromisoformat(summary_mod._utc_day(summary_mod._record_timestamp(r)))
            if day <= cutoff:
                matches += 1
            else:
                keep.append(r)
        if not args.yes or args.dry_run:
            noun = "note" if matches == 1 else "notes"
            report(
                matches,
                f"Would delete {matches} {noun} dated on or before {cutoff.isoformat()}. "
                "Re-run with --yes to delete.",
                preview=True,
            )
            return 0
        store_mod.write_all(store_path, keep, passphrase=passphrase)
        noun = "note" if matches == 1 else "notes"
        report(matches, f"Deleted {matches} {noun}.")
        _maybe_commit_store(store_path, f"forget notes before {cutoff.isoformat()}")
        return 0
    if not args.record_id:
        print("error: forget requires a record_id, --before, --session or --tag", file=sys.stderr)
        return 2
    if args.dry_run:
        if args.format != "json":
            return cmd_show(args)
        store_path = _store_path(args)
        if (
            store_mod.find(store_path, args.record_id, passphrase=_passphrase_for(store_path))
            is None
        ):
            print(f"error: no unique note with id {args.record_id!r}", file=sys.stderr)
            return 2
        report(1, "", preview=True)
        return 0
    if store_mod.delete(
        _store_path(args), args.record_id, passphrase=_passphrase_for(_store_path(args))
    ):
        report(1, f"forgot {args.record_id}")
        _maybe_commit_store(_store_path(args), f"forget {args.record_id}")
        return 0
    print(f"error: no record with id {args.record_id}", file=sys.stderr)
    return 2


# Keep the shell candidates in the existing completion scripts unchanged.
BASH_ZSH_SHELLS = ("bash", "zsh")
FISH_SHELLS = (*BASH_ZSH_SHELLS, "fish")
POWERSHELL_SHELLS = (*FISH_SHELLS, "powershell")
SUPPORTED_SHELLS = (*POWERSHELL_SHELLS, "nushell")


def _iter_subcommands(parser):
    """Yield (name, subparser, help) for every subcommand, in definition order.

    Aliases (save for remember, ask for recall, find for search and
    the other plain-language names) are yielded right after
    their canonical command so shell completion offers them too.
    """
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub_action in action._get_subactions():
                subparser = action.choices[sub_action.dest]
                yield sub_action.dest, subparser, sub_action.help
                for alias, choice in action.choices.items():
                    if choice is subparser and alias != sub_action.dest:
                        yield alias, subparser, sub_action.help


def _subcommand_options(subparser):
    """Return (flags, value_flags) for one subcommand parser.

    flags lists every option string, with help last; value_flags lists the
    options that take a value, so completion can stay quiet after them.
    """
    flags = []
    value_flags = []
    help_flags = []
    for action in subparser._actions:
        if not action.option_strings:
            continue
        if isinstance(action, argparse._HelpAction):
            help_flags.extend(action.option_strings)
            continue
        flags.extend(action.option_strings)
        if action.nargs != 0:
            value_flags.extend(action.option_strings)
    return flags + help_flags, value_flags


def _option_specs(subparser):
    """Return one dict per option action: strings, help, choices, takes_value."""
    specs = []
    help_spec = None
    for action in subparser._actions:
        if not action.option_strings:
            continue
        spec = {
            "options": list(action.option_strings),
            "help": action.help or action.dest,
            "choices": action.choices if isinstance(action.choices, (list, tuple)) else None,
            "takes_value": action.nargs != 0,
            "dest": action.dest,
        }
        if isinstance(action, argparse._HelpAction):
            help_spec = spec
        else:
            specs.append(spec)
    if help_spec is not None:
        specs.append(help_spec)
    return specs


def _bash_completion(parser) -> str:
    commands = []
    cases = []
    for name, sub, _help in _iter_subcommands(parser):
        commands.append(name)
        flags, value_flags = _subcommand_options(sub)
        cases.append((name, flags, value_flags))
    global_flags, _ = _subcommand_options(parser)
    lines = [
        "# bash completion for agent-memory.",
        "# Generated by `agent-memory completion bash`.",
        "# Install: agent-memory completion bash > ~/.bash_completion.d/agent-memory",
        "_agent_memory() {",
        "    local cur prev",
        "    COMPREPLY=()",
        '    cur="${COMP_WORDS[COMP_CWORD]}"',
        '    prev="${COMP_WORDS[COMP_CWORD-1]}"',
        f'    local commands="{" ".join(commands)}"',
        f'    local global_flags="{" ".join(global_flags)}"',
        "    if [[ ${COMP_CWORD} -eq 1 ]]; then",
        '        COMPREPLY=( $(compgen -W "${commands} ${global_flags}" -- "${cur}") )',
        "        return 0",
        "    fi",
        '    local flags=""',
        '    local value_flags=""',
        '    case "${COMP_WORDS[1]}" in',
    ]
    for name, flags, value_flags in cases:
        if name == "completion":
            continue
        lines.append(f"        {name})")
        lines.append(f'            flags="{" ".join(flags)}"')
        lines.append(f'            value_flags="{" ".join(value_flags)}"')
        lines.append("            ;;")
    lines.append("        completion)")
    lines.append("            if [[ ${COMP_CWORD} -eq 2 ]]; then")
    lines.append(
        f'                COMPREPLY=( $(compgen -W "{" ".join(BASH_ZSH_SHELLS)}" -- "${{cur}}") )'
    )
    lines.append("                return 0")
    lines.append("            fi")
    lines.append("            return 0")
    lines.append("            ;;")
    lines.append("        *)")
    lines.append("            return 0")
    lines.append("            ;;")
    lines.append("    esac")
    lines.append('    if [[ -n "${value_flags}" ]]; then')
    lines.append('        case " ${value_flags} " in')
    lines.append('            *" ${prev} "*)')
    lines.append("                return 0")
    lines.append("                ;;")
    lines.append("        esac")
    lines.append("    fi")
    lines.append('    COMPREPLY=( $(compgen -W "${flags}" -- "${cur}") )')
    lines.append("}")
    lines.append("complete -F _agent_memory agent-memory")
    return "\n".join(lines) + "\n"


def _zsh_escape(text: str) -> str:
    """Escape text for a single-quoted _arguments description."""
    return text.replace("'", "'\\''").replace("[", "(").replace("]", ")")


def _zsh_spec(spec) -> str:
    options = spec["options"]
    desc = _zsh_escape(str(spec["help"]))
    if len(options) > 1:
        head = f"({' '.join(options)}){{{','.join(options)}}}[{desc}]"
    else:
        head = f"{options[0]}[{desc}]"
    if not spec["takes_value"]:
        return head
    if spec["choices"]:
        return f"{head}:{spec['dest']}:({' '.join(spec['choices'])})"
    if spec["dest"] in ("store", "out", "from_file"):
        return f"{head}:{spec['dest']}:_files"
    return f"{head}:{spec['dest']}:"


def _zsh_completion(parser) -> str:
    commands = []
    cases = []
    for name, sub, help_text in _iter_subcommands(parser):
        commands.append(f"        '{name}:{_zsh_escape(help_text or name)}'")
        cases.append((name, _option_specs(sub)))
    global_specs = _option_specs(parser)
    lines = [
        "#compdef agent-memory",
        "# zsh completion for agent-memory.",
        "# Generated by `agent-memory completion zsh`.",
        "# Install: agent-memory completion zsh > ~/.zsh/completions/_agent-memory",
        "",
        "# The function name uses a hyphen to match the _agent-memory file name,",
        "# so compinit autoloads it for the agent-memory command.",
        "_agent-memory() {",
        "    local context state line",
        "    local -a commands",
        "    commands=(",
        *commands,
        "    )",
        "    _arguments -C \\",
    ]
    for spec in global_specs:
        lines.append(f"        '{_zsh_spec(spec)}' \\")
    lines += [
        "        '1: :->cmd' \\",
        "        '*:: :->args'",
        "    case $state in",
        "        cmd)",
        "            _describe -t commands 'command' commands",
        "            ;;",
        "        args)",
        "            case $words[1] in",
    ]
    for name, specs in cases:
        spec_lines = [f"                        '{_zsh_spec(spec)}'" for spec in specs]
        if name == "completion":
            spec_lines.append(f"                        '1:shell:({' '.join(BASH_ZSH_SHELLS)})'")
        lines.append(f"                {name})")
        lines.append("                    _arguments \\")
        for i, spec_line in enumerate(spec_lines):
            lines.append(spec_line + (" \\" if i < len(spec_lines) - 1 else ""))
        lines.append("                    ;;")
    lines += [
        "            esac",
        "            ;;",
        "    esac",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _fish_quote(text: str) -> str:
    """Escape backslashes and apostrophes inside a Fish single-quoted string."""
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _fish_options(parser, prefix: str):
    for spec in _option_specs(parser):
        parts = [prefix]
        for flag in spec["options"]:
            parts.append(f"-l {flag[2:]}" if flag.startswith("--") else f"-s {flag[1:]}")
        if spec["takes_value"]:
            parts.append("-r -F" if spec["dest"] in ("store", "out", "from_file") else "-x")
        if spec["choices"]:
            parts.append(f"-a {_fish_quote(' '.join(spec['choices']))}")
        parts.append(f"-d {_fish_quote(spec['help'])}")
        yield " ".join(parts)


def _fish_completion(parser) -> str:
    commands = list(_iter_subcommands(parser))
    groups = [name for name, sub, _ in commands if any(_iter_subcommands(sub))]
    # Only a command group consumes a second word, so "remember list" stays on remember.
    lines = [
        "# Fish completion for agent-memory.",
        "# Generated by `agent-memory completion fish`.",
        "function __agent_memory_using",
        '    set -l expected "$argv"',
        "    set -l words (commandline -opc)",
        "    argparse -s store= -- $words[2..-1] 2>/dev/null; or set argv",
        "    set -l path $argv[1]",
        f'    if contains -- "$path" {" ".join(groups)} completion',
        "        argparse -s sort= -- $argv[2..-1] 2>/dev/null; and set -a path $argv[1]",
        "    end",
        '    test "$path" = "$expected"',
        "end",
        "function __agent_memory_needs_path",
        "    set -l words (commandline -opc)",
        "    argparse -s store= -- $words[2..-1] 2>/dev/null; or return 1",
        '    switch "$argv[1]"',
        "        case import",
        "            argparse --max-args 0 dry-run -- $argv[2..-1] 2>/dev/null",
        "        case restore",
        "            argparse --max-args 0 yes -- $argv[2..-1] 2>/dev/null",
        "        case config",
        '            test "$argv[2]" = set; or return 1',
        "            argparse --max-args 1 -- $argv[3..-1] 2>/dev/null; or return 1",
        '            test "$argv[1]" = store',
        "        case '*'",
        "            return 1",
        "    end",
        "end",
        "complete -c agent-memory -f",
        "complete -c agent-memory -n __agent_memory_needs_path -F",
    ]
    root = "complete -c agent-memory -n '__agent_memory_using'"
    lines.extend(_fish_options(parser, root))
    for name, sub, help_text in commands:
        lines.append(f"{root} -a {name} -d {_fish_quote(help_text or name)}")
        prefix = f"complete -c agent-memory -n '__agent_memory_using {name}'"
        lines.extend(_fish_options(sub, prefix))
        if name == "completion":
            lines.append(f"{prefix} -a '{' '.join(FISH_SHELLS)}'")
        for child, nested, desc in _iter_subcommands(sub):
            lines.append(f"{prefix} -a {child} -d {_fish_quote(desc or child)}")
            nested_prefix = f"complete -c agent-memory -n '__agent_memory_using {name} {child}'"
            lines.extend(_fish_options(nested, nested_prefix))
    return "\n".join(lines) + "\n"


def _powershell_completion(parser) -> str:
    """Generate an offline native completer for PowerShell 7."""
    commands = {}

    def collect(path, sub):
        children = list(_iter_subcommands(sub))
        flags, values = _subcommand_options(sub)
        commands[path] = {
            "children": [name for name, _, _ in children],
            "flags": flags,
            "values": values,
            "paths": [
                flag
                for spec in _option_specs(sub)
                if spec["dest"] in ("store", "out", "from_file")
                for flag in spec["options"]
            ],
        }
        for name, child, _ in children:
            collect(f"{path} {name}", child)

    collect("agent-memory", parser)
    commands["agent-memory completion"]["children"] = list(POWERSHELL_SHELLS)
    # Keep the table local to the completer and parse it once when loading the script.
    table = json.dumps(commands, indent=2)
    return """# Generated by agent-memory completion powershell
& {
    $commands = @'
__COMMANDS__
'@ | ConvertFrom-Json -AsHashtable
    $complete = {
        param($wordToComplete, $commandAst, $cursorPosition)
        $path = 'agent-memory'
        $spec = $commands[$path]
        $pending = $null
        # Ignore the current token and consume option values before matching commands.
        foreach ($element in ($commandAst.CommandElements | Select-Object -Skip 1)) {
            if ($element.Extent.EndOffset -ge $cursorPosition) { break }
            $word = $element.Extent.Text
            if ($pending) {
                $pending = $null
            } elseif ($word -cin $spec.values) {
                $pending = $word
            } elseif ($commands.Contains("$path $word")) {
                $path = "$path $word"
                $spec = $commands[$path]
            }
        }
        if ($pending) {
            if ($pending -cin $spec.paths) {
                [System.Management.Automation.CompletionCompleters]::CompleteFilename($wordToComplete)
            }
            return
        }
        foreach ($item in ($spec.children + $spec.flags)) {
            if ($item.StartsWith($wordToComplete, [StringComparison]::OrdinalIgnoreCase)) {
                $item
            }
        }
    }.GetNewClosure()
    Register-ArgumentCompleter -Native -CommandName agent-memory -ScriptBlock $complete
}
""".replace("__COMMANDS__", table)


def _nushell_completion(parser) -> str:
    """Generate native extern declarations, without changing global completion settings."""
    helpers: dict[tuple[str, ...], str] = {}
    declarations = []

    def value_type(dest, choices):
        if choices:
            values = tuple(choices)
            if values not in helpers:
                helpers[values] = f"nu-complete-agent-memory-{len(helpers) + 1}"
            return f"string@{helpers[values]}"
        return "path" if dest in ("store", "out", "from_file", "file", "path") else "string"

    def collect(path, sub, description=None):
        if description:
            declarations.append(f"# {' '.join(description.splitlines())}")
        declarations.append(f'export extern "{path}" [')
        for action in sub._actions:
            if action.option_strings or isinstance(action, argparse._SubParsersAction):
                continue
            choices = SUPPORTED_SHELLS if action.dest == "shell" else action.choices
            kind = value_type(action.dest, choices)
            # Optional signatures leave argument validation to the CLI itself.
            declarations.append(f"    {action.dest}?: {kind}")
        for spec in _option_specs(sub):
            options = spec["options"]
            long_flag = next(flag for flag in options if flag.startswith("--"))
            short_flag = next((flag for flag in options if not flag.startswith("--")), None)
            flag = long_flag + (f"({short_flag})" if short_flag else "")
            if spec["takes_value"]:
                flag += f": {value_type(spec['dest'], spec['choices'])}"
            desc = " ".join(str(spec["help"]).splitlines())
            declarations.append(f"    {flag}  # {desc}")
        declarations.extend(("    ...args: string", "]", ""))
        for name, child, help_text in _iter_subcommands(sub):
            collect(f"{path} {name}", child, help_text)

    collect("agent-memory", parser, parser.description)
    lines = [
        "# Generated by agent-memory completion nushell",
        "# Save as agent-memory-completions.nu; use agent-memory-completions.nu *",
        "",
    ]
    for choices, helper in helpers.items():
        lines.extend((f"def {helper} [] {{ {json.dumps(choices)} }}", ""))
    return "\n".join(lines + declarations)


def generate_completion(parser, shell: str) -> str:
    """Generate a shell completion script from the argparse parser."""
    if shell == "bash":
        return _bash_completion(parser)
    if shell == "zsh":
        return _zsh_completion(parser)
    if shell == "fish":
        return _fish_completion(parser)
    if shell == "powershell":
        return _powershell_completion(parser)
    if shell == "nushell":
        return _nushell_completion(parser)
    raise ValueError(f"unsupported shell {shell!r} (supported: {', '.join(SUPPORTED_SHELLS)})")


def cmd_compact(args) -> int:
    before = _parse_date(args.before, "--before")
    if before is None:
        return 2
    store_path = _store_path(args)
    archive = compact_mod.archive_path(store_path)
    records = store_mod.load_all(store_path)
    plans = compact_mod.plan_groups(records, before, args.group_by)
    old = compact_mod.old_records(records, before)
    groups = [
        {
            "group": plan["group"],
            "count": plan["count"],
            "source_ids": plan["source_ids"],
            "summary_id": None,
        }
        for plan in plans
    ]
    if args.dry_run:
        # Flat, de-duplicated preview of the originals a real run would
        # archive (and, with --delete-originals, remove from the store).
        # Derived from the old records rather than the groups, so a note
        # appearing in several tag groups is still counted only once.
        preview_ids = list(dict.fromkeys(r["id"] for r in old if r.get("id")))
        would_delete = bool(args.delete_originals and preview_ids)
        _print_json(
            {
                "before": before.isoformat(),
                "group_by": args.group_by,
                "dry_run": True,
                "groups": groups,
                "summaries_created": 0,
                "archived": 0,
                "would_archive_count": len(preview_ids),
                "would_archive_ids": preview_ids,
                "deleted_originals": False,
                "would_delete_originals": would_delete,
                "would_delete_originals_count": len(preview_ids) if would_delete else 0,
                "would_delete_originals_ids": preview_ids if would_delete else [],
                "archive_path": str(archive),
            }
        )
        return 0
    archived = compact_mod.archive_records(archive, old) if old else 0
    for plan, group in zip(plans, groups):
        record = store_mod.append(
            store_path,
            plan["text"],
            tags=plan["tags"],
            session=plan["session"],
            extra={
                "compacted_from": plan["source_ids"],
                "compacted_before": before.isoformat(),
            },
        )
        group["summary_id"] = record["id"]
    deleted = False
    if args.delete_originals and old:
        old_ids = {r.get("id") for r in old}
        current = store_mod.load_all(store_path)
        store_mod.write_all(store_path, [r for r in current if r.get("id") not in old_ids])
        deleted = True
    _print_json(
        {
            "before": before.isoformat(),
            "group_by": args.group_by,
            "dry_run": False,
            "groups": groups,
            "summaries_created": len(plans),
            "archived": archived,
            "deleted_originals": deleted,
            "archive_path": str(archive),
        }
    )
    return 0


def cmd_consolidate(args) -> int:
    session = args.session or ""
    if not session.strip():
        print("error: consolidate requires a non-empty --session name", file=sys.stderr)
        return 2
    store_path = _store_path(args)
    passphrase = _passphrase_for(store_path)
    records = store_mod.load_all(store_path, passphrase=passphrase)
    plans = consolidate_mod.plan_consolidation(records, session)
    if not plans:
        if any(r.get("session") == session for r in records):
            print(
                f"error: session {session!r} has no notes left to consolidate "
                "(only consolidated notes)",
                file=sys.stderr,
            )
        else:
            print(
                f"error: no notes in session {session!r} to consolidate (missing or empty session)",
                file=sys.stderr,
            )
        return 2
    notes = []
    for plan in plans:
        existing = consolidate_mod.existing_consolidated(records, session, plan)
        if existing is not None:
            record, reused = existing, True
        else:
            record = store_mod.append(
                store_path,
                plan["text"],
                tags=plan["tags"],
                session=session,
                policy_key=plan["policy_key"],
                scope=plan["scope"],
                effective_from=plan["effective_from"],
                valid_until=plan["valid_until"],
                supersedes=plan["supersedes"],
                passphrase=passphrase,
                extra={"consolidated_from": plan["source_ids"]},
            )
            reused = False
        notes.append(
            {
                "id": record["id"],
                "policy_key": record.get("policy_key"),
                "scope": record.get("scope"),
                "effective_from": record.get("effective_from"),
                "source_ids": plan["source_ids"],
                "reused": reused,
            }
        )
    source_ids = [source_id for plan in plans for source_id in plan["source_ids"]]
    deleted_count = 0
    if args.delete_originals:
        source_id_set = set(source_ids)
        current = store_mod.load_all(store_path, passphrase=passphrase)
        keep = [r for r in current if str(r.get("id", "")) not in source_id_set]
        deleted_count = len(current) - len(keep)
        if deleted_count:
            store_mod.write_all(store_path, keep, passphrase=passphrase)
    _maybe_commit_store(store_path, f"consolidate session {session!r}")
    _print_json(
        {
            "session": session,
            "consolidated_ids": [note["id"] for note in notes],
            "source_ids": source_ids,
            "deleted_originals": bool(args.delete_originals),
            "deleted_count": deleted_count,
            "notes": notes,
        }
    )
    return 0


def cmd_retention(args) -> int:
    days = store_mod.parse_older_than(args.older_than)
    if days is None or days < 1:
        print(
            "error: --older-than must be a positive number of days followed by d (e.g. 180d)",
            file=sys.stderr,
        )
        return 2
    if not (args.archive or args.delete or args.dry_run):
        print("error: retention needs --archive, --delete or --dry-run", file=sys.stderr)
        return 2
    # A bare --dry-run previews archiving, the non-destructive action.
    action = "delete" if args.delete else "archive"
    store_path = _store_path(args)
    passphrase = _passphrase_for(store_path)
    records = store_mod.load_all(store_path, passphrase=passphrase)
    expired = retention_mod.expired_records(records, days)
    count = len(expired)
    noun = "note" if count == 1 else "notes"
    age = f"{days} {'day' if days == 1 else 'days'}"
    if args.dry_run:
        verb = "deleted" if action == "delete" else "archived"
        print(f"{count} {noun} older than {age} would be {verb}.")
        return 0
    if action == "delete" and not args.yes:
        print(f"Would delete {count} {noun} older than {age}. Re-run with --yes to delete.")
        return 0
    if count == 0:
        print(f"No notes older than {age}.")
        return 0
    archive = compact_mod.archive_path(store_path)
    if action == "archive":
        if store_mod.is_encrypted(store_path):
            # The archive file is plain JSONL (the compact format), so
            # archiving an encrypted store would write its notes out in
            # the clear. Refuse; --delete still works encrypted.
            print(
                "error: cannot archive an encrypted store: the archive file "
                f"({archive}) is plain JSONL; use --delete, or decrypt the store first",
                file=sys.stderr,
            )
            return 2
        try:
            compact_mod.archive_records(archive, expired)
        except OSError as exc:
            print(f"error: cannot write archive {archive}: {exc}", file=sys.stderr)
            return 2
    # Remove only the expired ids from a fresh read, so a note saved
    # while retention ran is never lost with the rewrite.
    expired_ids = {r.get("id") for r in expired}
    current = store_mod.load_all(store_path, passphrase=passphrase)
    keep = [r for r in current if r.get("id") not in expired_ids]
    if len(keep) != len(current):
        store_mod.write_all(store_path, keep, passphrase=passphrase)
    _maybe_commit_store(store_path, f"retention {action} {count} {noun} older than {days}d")
    if action == "archive":
        print(f"Archived {count} {noun} older than {age} to {archive}.")
    else:
        print(f"Deleted {count} {noun} older than {age}.")
    return 0


def cmd_serve(args) -> int:
    if args.port < 0 or args.port > 65535:
        print("error: --port must be between 0 and 65535", file=sys.stderr)
        return 2
    token = args.token or os.environ.get(server_mod.TOKEN_ENV) or None
    return server_mod.serve(_store_path(args), host=args.host, port=args.port, token=token)


def cmd_ui(args) -> int:
    if args.port < 0 or args.port > 65535:
        print("error: --port must be between 0 and 65535", file=sys.stderr)
        return 2
    token = args.token or os.environ.get(server_mod.TOKEN_ENV) or None
    return ui_mod.serve(
        _store_path(args),
        host=args.host,
        port=args.port,
        token=token,
        open_browser=not args.no_open,
    )


def cmd_mcp(args) -> int:
    # Stdio is the MCP protocol channel, so the MCP server can never prompt:
    # an encrypted store is unlocked only from AGENT_MEMORY_PASSPHRASE.
    return mcp_mod.serve(_store_path(args), passphrase=_env_passphrase())


def cmd_workspace_add(args) -> int:
    name = args.name.strip()
    created, store_path = workspaces_mod.add_workspace(
        workspaces_mod.config_path(), name, args.store
    )
    verb = "Added" if created else "Updated"
    print(f"{verb} workspace {name!r} (store: {store_path})")
    return 0


def cmd_workspace_use(args) -> int:
    name = args.name.strip()
    try:
        store_path = workspaces_mod.use_workspace(workspaces_mod.config_path(), name)
    except KeyError:
        print(f"error: unknown workspace {name!r}", file=sys.stderr)
        return 2
    if store_path is None:
        print(f"Switched to workspace {name!r} (default store)")
    else:
        print(f"Switched to workspace {name!r} (store: {store_path})")
    return 0


def cmd_workspace_list(args) -> int:
    config = workspaces_mod.load_config(workspaces_mod.config_path())
    current = config["current"]
    names = sorted(config["workspaces"])
    if workspaces_mod.DEFAULT_WORKSPACE not in names:
        names = [workspaces_mod.DEFAULT_WORKSPACE, *names]
    rows = []
    for name in names:
        entry = config["workspaces"].get(name)
        store = entry["store"] if entry else str(DEFAULT_STORE)
        rows.append({"name": name, "store": store, "current": name == current})
    if args.sort == "name":
        rows.sort(key=lambda row: row["name"])
    elif args.sort == "store":
        rows.sort(key=lambda row: (row["store"], row["name"]))
    elif args.sort == "current":
        rows.sort(key=lambda row: (not row["current"], row["name"]))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False))
        return 0
    for row in rows:
        marker = "*" if row["current"] else " "
        print(f"{marker} {row['name']} ({row['store']})")
    return 0


def cmd_workspace_current(args) -> int:
    current = workspaces_mod.current_workspace(workspaces_mod.config_path())
    if args.json:
        payload = (
            {"workspace": current[0], "store": current[1]}
            if current is not None
            else {"workspace": None, "store": None}
        )
        print(json.dumps(payload, ensure_ascii=False))
    elif current is None:
        print("No current workspace configured.")
    else:
        print(f"{current[0]} (store: {current[1]})")
    return 0


def cmd_workspace_remove(args) -> int:
    name = args.name.strip()
    try:
        workspaces_mod.remove_workspace(workspaces_mod.config_path(), name)
    except KeyError:
        print(f"error: unknown workspace {name!r}", file=sys.stderr)
        return 2
    print(f"Removed workspace {name}.")
    return 0


def cmd_workspace_rename(args) -> int:
    old = args.old.strip()
    new = args.new.strip()
    try:
        store_path = workspaces_mod.rename_workspace(workspaces_mod.config_path(), old, new)
    except KeyError:
        print(f"error: unknown workspace {old!r}", file=sys.stderr)
        return 2
    print(f"Renamed workspace {old!r} to {new!r} (store: {store_path})")
    return 0


def cmd_tui(args) -> int:
    return tui_mod.run_tui(_store_path(args))


def cmd_backup(args) -> int:
    store_path = _store_path(args)
    if getattr(args, "list", False):
        if (
            args.out is not None
            or args.force
            or getattr(args, "verify", False)
            or (getattr(args, "keep", None) is not None)
        ):
            print(
                "error: --list cannot be combined with --out, --force, --verify or --keep",
                file=sys.stderr,
            )
            return 2
        return _list_backups(store_path)
    if getattr(args, "verify", False):
        return _verify_backup(store_path, args)
    keep = getattr(args, "keep", None)
    if keep is not None and keep < 1:
        print("error: --keep must be a positive integer", file=sys.stderr)
        return 2
    if args.out is None:
        try:
            dest = store_mod.backup(store_path)
        except FileNotFoundError:
            print(f"error: store file not found: {store_path}", file=sys.stderr)
            return 2
    else:
        try:
            dest = store_mod.backup_to(store_path, Path(args.out), force=args.force)
        except FileExistsError:
            print(f"error: backup destination exists: {args.out}; use --force", file=sys.stderr)
            return 2
        except (OSError, ValueError) as exc:
            print(f"error: cannot back up to {args.out}: {exc}", file=sys.stderr)
            return 2
    print(f"Backed up to {dest}")
    if keep is not None:
        # Only timestamped backups beside the store are candidates; --out files are not touched.
        backups = store_mod.list_backups(store_path)
        pruned = backups[keep:]
        for path in pruned:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
            with contextlib.suppress(FileNotFoundError):
                store_mod.checksum_path(path).unlink()
        if pruned:
            print(f"Pruned {len(pruned)} old backup{'s' if len(pruned) != 1 else ''}:")
            for path in pruned:
                print(f"  {path.name}")
    return 0


def _verify_backup(store_path: Path, args) -> int:
    """Verify a backup's integrity without restoring or modifying anything.

    With --out, that file is checked; otherwise the newest timestamped
    backup beside the store. Exit 0 when valid, 2 when missing/corrupt.
    """
    if args.force or getattr(args, "keep", None) is not None:
        print("error: --verify cannot be combined with --force or --keep", file=sys.stderr)
        return 2
    if args.out is not None:
        backup_path = Path(args.out)
    else:
        backups = store_mod.list_backups(store_path)
        if not backups:
            print(f"error: no backups found beside {store_path}", file=sys.stderr)
            return 2
        backup_path = backups[0]
    try:
        passphrase = _passphrase_for(backup_path) if backup_path.is_file() else None
        count = store_mod.verify_backup(backup_path, passphrase=passphrase)
    except FileNotFoundError:
        print(f"error: backup file not found: {backup_path}", file=sys.stderr)
        return 2
    except (store_mod.EncryptedStoreError, crypto_mod.DecryptionError):
        raise
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: cannot read {backup_path}: {exc}", file=sys.stderr)
        return 2
    noun = "note" if count == 1 else "notes"
    print(f"Backup OK: {backup_path} ({count} {noun})")
    return 0


def _clean_backups(store_path: Path, days: int, confirm: bool) -> int:
    cutoff = time.time_ns() - days * 86_400 * 10**9
    count = 0
    for path in store_mod.list_backups(store_path):
        try:
            if path.stat().st_mtime_ns >= cutoff:
                continue
            if confirm:
                path.unlink()
                with contextlib.suppress(FileNotFoundError):
                    store_mod.checksum_path(path).unlink()
        except FileNotFoundError:
            continue
        count += 1

    noun = "backup" if count == 1 else "backups"
    age = f"{days} {'day' if days == 1 else 'days'}"
    if count == 0:
        print(f"No backups older than {age}.")
    elif confirm:
        print(f"Deleted {count} {noun}.")
    else:
        print(f"Would delete {count} {noun} older than {age}. Re-run with --yes to delete.")
    return 0


def cmd_backups(args) -> int:
    if args.clean:
        if args.json:
            raise ValueError("--json is only available when listing backups")
        if args.older_than is None:
            raise ValueError("--clean requires --older-than")
        days = store_mod.parse_older_than(args.older_than)
        if days is None:
            raise ValueError("--older-than must be a number of days followed by d (e.g. 30d)")
        return _clean_backups(_store_path(args), days, args.yes)
    if args.older_than is not None:
        raise ValueError("--older-than requires --clean")
    return _list_backups(_store_path(args), json_output=args.json)


def _list_backups(store_path: Path, *, json_output: bool = False) -> int:
    backups = []
    for path in store_mod.list_backups(store_path):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        modified = datetime.fromtimestamp(info.st_mtime, timezone.utc)
        backups.append((path.name, modified, info.st_size))
    if json_output:
        _print_json(
            [
                {"name": name, "modified_at": modified.isoformat(), "size_bytes": size}
                for name, modified, size in backups
            ]
        )
    elif not backups:
        print("No backups found.")
    else:
        for name, modified, size in backups:
            print(f"{name}  {modified:%Y-%m-%d %H:%M:%S} UTC  {size} bytes")
    return 0


def cmd_restore(args) -> int:
    """Restore the store from a backup file, safely.

    The backup is validated first and a corrupt file is refused with
    nothing changed. Without --yes, a terminal is asked to confirm and
    a non-terminal run only previews what would happen. The current
    store is backed up before it is replaced, so the restore can
    itself be undone. --store (before the subcommand) selects a
    different target store.
    """
    store_path = _store_path(args)
    backup_path = Path(args.file)
    # An encrypted backup needs its passphrase just to validate it; a
    # plain or missing backup needs none. A wrong passphrase raises
    # DecryptionError, which main() reports.
    try:
        passphrase = _passphrase_for(backup_path) if backup_path.is_file() else None
        count = store_mod.validate_backup(store_path, backup_path, passphrase=passphrase)
    except FileNotFoundError:
        print(f"error: backup file not found: {backup_path}", file=sys.stderr)
        return 2
    except (store_mod.EncryptedStoreError, crypto_mod.DecryptionError):
        raise
    except UnicodeDecodeError:
        print(
            f"error: backup file is corrupt: {backup_path} is not valid UTF-8",
            file=sys.stderr,
        )
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: cannot read {backup_path}: {exc}", file=sys.stderr)
        return 2

    noun = "note" if count == 1 else "notes"
    has_current = store_path.is_file()
    if not args.yes:
        try:
            is_tty = sys.stdin.isatty()
        except (AttributeError, ValueError):
            is_tty = False
        if not is_tty:
            safety_note = " The current store would be backed up first." if has_current else ""
            print(
                f"Would restore {count} {noun} from {backup_path} to {store_path}."
                f"{safety_note} Re-run with --yes to restore."
            )
            return 0
        safety_note = " The current store will be backed up first." if has_current else ""
        try:
            answer = input(
                f"Restore {count} {noun} from {backup_path} to {store_path}?{safety_note} [y/N] "
            )
        except (EOFError, KeyboardInterrupt):
            print("Restore cancelled.")
            return 0
        if answer.strip().lower() not in ("y", "yes"):
            print("Restore cancelled.")
            return 0

    try:
        count, safety = store_mod.restore_backup(store_path, backup_path, passphrase=passphrase)
    except FileNotFoundError:
        print(f"error: backup file not found: {backup_path}", file=sys.stderr)
        return 2
    except (store_mod.EncryptedStoreError, crypto_mod.DecryptionError):
        raise
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: cannot restore {backup_path} to {store_path}: {exc}", file=sys.stderr)
        return 2
    if safety is not None:
        print(f"Current store backed up to {safety}")
    noun = "note" if count == 1 else "notes"
    print(f"Restored {count} {noun} from {backup_path}.")
    _maybe_commit_store(store_path, f"restore {count} {noun} from {backup_path.name}")
    return 0


def _print_doctor_summary(checked, valid, errors, warnings) -> None:
    summary = f"Checked {checked} lines: {valid} valid, {len(errors)} bad."
    if warnings:
        noun = "warning" if len(warnings) == 1 else "warnings"
        summary += f" {len(warnings)} {noun}."
    print(summary)


def _print_store_size(path: Path) -> int:
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        print(f"Store size: {path} - missing")
        return 0
    except OSError as exc:
        print(f"error: cannot measure store {path}: {exc}", file=sys.stderr)
        return 2

    if size == 0:
        display = "0 B (empty)"
    elif size < 1024:
        display = f"{size} B"
    else:
        value = size / 1024
        for unit in ("KiB", "MiB", "GiB", "TiB"):
            if value < 1024 or unit == "TiB":
                break
            value /= 1024
        display = f"{value:.1f} {unit}"
    print(f"Store size: {path} - {display}")
    return 0


def cmd_doctor(args) -> int:
    if getattr(args, "store_size", False):
        return _print_store_size(_store_path(args))
    if getattr(args, "fix", False):
        try:
            fixes, remaining, backup_path = store_mod.fix_store(_store_path(args))
        except store_mod.EncryptedStoreError:
            print(
                "error: doctor --fix cannot fix an encrypted store; decrypt the store first",
                file=sys.stderr,
            )
            return 2
        if backup_path is not None:
            print(f"Backed up to {backup_path}")
        for fix in fixes:
            print(f"Fixed {fix}")
        for lineno, reason in remaining:
            print(f"Line {lineno}: {reason} (cannot fix safely)")
        checked, valid, errors, warnings = store_mod.doctor_report(_store_path(args))
        _print_doctor_summary(checked, valid, errors, warnings)
        for lineno, warning in warnings:
            print(f"Warning: line {lineno}: {warning}")
        # Warnings alone (future-dated or empty-text notes, which --fix
        # deliberately leaves unchanged) keep the exit code at 0.
        return 2 if remaining or errors else 0
    checked, valid, errors, warnings = store_mod.doctor_report(_store_path(args))
    _print_doctor_summary(checked, valid, errors, warnings)
    for lineno, reason in errors:
        print(f"Line {lineno}: {reason}")
    for lineno, warning in warnings:
        print(f"Warning: line {lineno}: {warning}")
    return 2 if errors else 0


def cmd_scan_secrets(args) -> int:
    """Flag notes that look like stored credentials.

    Prints note id and secret kind only, never the secret itself.
    Exit 0 when clean, 1 when findings exist (script friendly),
    2 when the store cannot be read.
    """
    store_path = _store_path(args)
    try:
        passphrase = _passphrase_for(store_path) if store_path.is_file() else None
        records = store_mod.load_all(store_path, passphrase=passphrase)
    except (OSError, ValueError) as exc:
        print(f"error: cannot read {store_path}: {exc}", file=sys.stderr)
        return 2
    findings = secrets_scan_mod.scan_records(records)
    if getattr(args, "json", False):
        print(
            json.dumps(
                [{"note_id": f.note_id, "kind": f.kind} for f in findings],
                indent=2,
            )
        )
    elif findings:
        for finding in findings:
            print(f"{finding.note_id}: possible {finding.kind} in note text")
        print(
            f"{len(findings)} possible secret(s) found. Forget those notes "
            "and rotate the credentials."
        )
    else:
        print(f"No secrets found in {len(records)} notes.")
    return 1 if findings else 0


def _writable_config_path() -> Path:
    """Config file path to update on `config set`."""
    paths = config_file_paths()
    if len(paths) == 1:
        return paths[0]
    if LOCAL_CONFIG_FILE.exists():
        return LOCAL_CONFIG_FILE
    return paths[-1]


def cmd_config_show(args) -> int:
    """Print one effective value or show both settings with their sources."""
    if args.key is not None:
        if not _validate_config_key(args.key):
            return 2
        value = (
            str(_effective_store(args)[0]) if args.key == "store" else _effective_session(args)[0]
        )
        if args.json:
            _print_json(value, single_line=True)
        else:
            print(value)
        return 0

    store_val, store_source = _effective_store(args)
    session_val, session_source = _effective_session(args)
    if args.json:
        _print_json(
            {
                "store": str(store_val),
                "store_source": store_source,
                "session": session_val,
                "session_source": session_source,
            },
            single_line=True,
        )
        return 0
    print(f"store: {store_val} ({store_source})")
    print(f"session: {session_val} ({session_source})")
    return 0


def _read_config_data(path: Path) -> dict:
    """Raw JSON object in the config file at *path* ({} when missing).

    Unknown keys are kept, so `config set` / `config unset` never drop
    settings they do not understand. Raises ValueError with a clear
    message when the file exists but is not a JSON object.
    """
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"config file {path} is not valid JSON: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"config file {path} must contain a JSON object")
    return loaded


def _write_config_data(path: Path, data: dict) -> None:
    """Write *data* as JSON to the config file at *path*.

    Writes a temp file next to the target and moves it into place with
    the store module's os.replace retry, so a momentary Windows file
    lock (indexer or antivirus) does not fail the update and a crash
    never leaves a half-written config file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp.write(json.dumps(data, indent=2) + "\n")
            tmp_path = Path(tmp.name)
        store_mod._replace_into_place(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _validate_config_key(key: str, target: Path | None = None) -> bool:
    """True when *key* is a known config key; else print an error."""
    if key in ("store", "session"):
        return True
    location = f" in {target}" if target is not None else ""
    print(
        f"error: unknown config key {key!r}{location}; expected 'store' or 'session'",
        file=sys.stderr,
    )
    return False


def _warn_store_parent(value: str, target: Path) -> None:
    """Check the path as it will be read, without creating the store directory."""
    try:
        parent = Path(value).expanduser().parent
        if parent.is_dir():
            return
    except (OSError, RuntimeError) as exc:
        print(f"warning: cannot check store directory for {target}: {exc}", file=sys.stderr)
        return
    print(
        f"warning: store parent {parent} is missing or not a directory (config file {target})",
        file=sys.stderr,
    )


def cmd_config_set(args) -> int:
    """Write a `store` or `session` setting to the active config file."""
    key = args.key
    target = _writable_config_path()
    if not _validate_config_key(key, target):
        return 2
    value = args.value.strip()
    if not value:
        expected = "a file path" if key == "store" else "a session name"
        print(
            f"error: value for {key!r} in {target} must not be empty (expected {expected})",
            file=sys.stderr,
        )
        return 2

    data = _read_config_data(target)
    if key == "store":
        _warn_store_parent(value, target)
    data[key] = value
    _write_config_data(target, data)
    print(f"Set {key} to {value} in {target}.")
    return 0


def cmd_config_unset(args) -> int:
    """Remove a `store` or `session` setting from the config file.

    The key is removed from every config file that sets it (the
    project-local file and the global one), so `config show` afterwards
    no longer reports it as coming from the config file instead of
    revealing a lower-precedence value. Other keys, including unknown
    ones, are kept. Unsetting a key that is not set anywhere prints a
    clear message, exits 0 and changes nothing.
    """
    key = args.key
    if not _validate_config_key(key):
        return 2

    # Read every config file before writing any, so an invalid file
    # fails cleanly with nothing changed.
    updates = []
    for path in config_file_paths():
        if not path.exists():
            continue
        data = _read_config_data(path)
        if key in data:
            del data[key]
            updates.append((path, data))

    if not updates:
        print(f"{key} is not set in the config file; nothing to unset.")
        return 0
    for path, data in updates:
        _write_config_data(path, data)
        print(f"Unset {key} in {path}.")
    return 0


def _run_hooks_install(args, store_path) -> int:
    """Install auto-capture hooks into the project directory."""
    project = Path(args.project).expanduser() if getattr(args, "project", None) else Path.cwd()
    store = str(store_path) if getattr(args, "store", None) else None
    results = hooks_mod.install_auto_capture(
        project, store=store, stop=getattr(args, "stop", False), dry_run=args.dry_run
    )
    print("Auto-capture hooks" + (" (dry run, nothing written):" if args.dry_run else ":"))
    print(hooks_mod.render_capture_results(results))
    return 0


def cmd_hooks_capture(args) -> int:
    """Auto-capture facts from a hook payload on stdin.

    SessionEnd/Stop hook target: never blocks the session, so empty
    input and no-fact transcripts exit 0 with a short summary. Rule
    extraction by default (fast, offline); --ollama opts into the
    local model. Facts already stored are skipped.
    """
    raw = sys.stdin.read()
    text = hooks_mod.capture_text_from_payload(raw)
    if not text.strip():
        print("Auto-capture: nothing to capture.")
        return 0
    try:
        result = extract_mod.extract_facts(text, use_ollama=args.ollama)
    except (extract_mod.ExtractionUnavailable, ValueError) as exc:
        print(f"Auto-capture: skipped ({exc})")
        return 0
    store_path = _store_path(args)
    passphrase = _passphrase_for(store_path)
    existing = {
        " ".join(str(r.get("text", "")).split()).lower()
        for r in store_mod.load_all(store_path, passphrase=passphrase)
    }
    saved = []
    for fact in result["facts"]:
        key = " ".join(fact["text"].split()).lower()
        if key in existing:
            continue
        existing.add(key)
        if not args.dry_run:
            saved.append(
                store_mod.append(
                    store_path,
                    fact["text"],
                    tags=["auto-capture", "extracted", *fact["tags"]],
                    session=_default_session(args, default="current"),
                    passphrase=passphrase,
                    extra={"source": "auto-capture", "extract_method": result["method"]},
                    dedupe=True,
                    supersede_similar=True,
                    similarity_threshold=0.9,
                )
            )
        else:
            saved.append({"text": fact["text"]})
    verb = "would capture" if args.dry_run else "captured"
    print(f"Auto-capture: {verb} {len(saved)} fact(s).")
    return 0


def cmd_hooks_capture_commit(args) -> int:
    """Remember the latest git commit (post-commit hook target)."""
    import subprocess

    try:
        out = subprocess.run(
            ["git", "log", "-1", "--format=%h%x00%s%x00%b"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        print("Auto-capture: no git commit to capture.")
        return 0
    if out.returncode != 0 or "\x00" not in out.stdout:
        print("Auto-capture: no git commit to capture.")
        return 0
    short, subject, body = (part.strip() for part in out.stdout.split("\x00", 2))
    text = f"Git commit {short}: {subject}"
    if body:
        text += f" - {' '.join(body.split())[:300]}"
    store_path = _store_path(args)
    passphrase = _passphrase_for(store_path)
    for record in store_mod.load_all(store_path, passphrase=passphrase):
        if str(record.get("text", "")).startswith(f"Git commit {short}:"):
            print("Auto-capture: commit already captured.")
            return 0
    if not args.dry_run:
        store_mod.append(
            store_path,
            text,
            tags=["auto-capture", "git-commit"],
            session=_default_session(args, default="current"),
            passphrase=passphrase,
            extra={"source": "git-post-commit"},
        )
    print(f"Auto-capture: {'would capture' if args.dry_run else 'captured'} commit {short}.")
    return 0


def cmd_hooks_session_start(args) -> int:
    """Print the notes a starting session should load, best match first.

    Ranking is the same as `recall`: an optional query ranks by keyword
    hits plus recency, and without one the newest notes come first.
    Exit code is 0 even when the store is empty, so a SessionStart hook
    never blocks a session from starting.
    """
    if not _validate_limit(args.limit):
        print("error: --limit must be a positive integer", file=sys.stderr)
        return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    session = _default_session(args)
    notes = hooks_mod.select_session_notes(
        records, session=session, query=args.query or "", limit=args.limit
    )
    if args.json:
        _print_json(notes)
        return 0
    print(hooks_mod.render_session_start(notes, session=session, query=args.query or ""), end="")
    return 0


def cmd_hooks_session_end(args) -> int:
    """Print a handoff brief for the ending session.

    Same format and default window as `export --format handoff`; an
    empty store gives the clear empty brief, still with exit code 0.
    """
    if args.days is not None and args.days < 1:
        print("error: --days must be a positive integer", file=sys.stderr)
        return 2
    records = store_mod.load_all(_store_path(args), passphrase=_passphrase_for(_store_path(args)))
    session = _default_session(args)
    days = args.days if args.days is not None else hooks_mod.DEFAULT_DAYS
    print(hooks_mod.session_end_handoff(records, session=session, days=days), end="")
    return 0


def cmd_hooks_install(args) -> int:
    """Print the Claude Code hooks JSON snippet to paste into settings.

    Nothing is written: setup stays copy-paste, so an existing
    `.claude/settings.json` is never overwritten. A `--store` given
    before or after `hooks install` is embedded in both commands.
    """
    session = (args.session or "").strip()
    if not session:
        print("error: --session must not be empty", file=sys.stderr)
        return 2
    store = getattr(args, "store", None)
    if store is not None:
        store = store.strip()
        if not store:
            print("error: --store must not be empty", file=sys.stderr)
            return 2
    if getattr(args, "cursor", False):
        _print_json(hooks_mod.cursor_hooks_snippet(session=session, store=store))
    elif getattr(args, "auto_capture", False):
        _print_json(
            hooks_mod.auto_capture_snippet(
                session=session, store=store, stop=getattr(args, "stop", False)
            )
        )
    else:
        _print_json(hooks_mod.install_snippet(session=session, store=store))
    return 0


def cmd_packs(args) -> int:
    """List, show or validate sector pack manifests (Pack SDK)."""
    registry = packs_mod.builtin_registry()
    if args.packs_command == "list":
        if args.json:
            _print_json([pack.to_dict() for pack in registry.list()])
        else:
            for pack in registry.list():
                print(f"{pack.name} {pack.version} ({pack.sector}) - {pack.description}")
        return 0
    if args.packs_command == "show":
        try:
            pack = registry.get(args.name)
        except packs_mod.PackValidationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _print_json(pack.to_dict())
        else:
            print(f"{pack.name} {pack.version} ({pack.sector})")
            print(pack.description)
            print(f"Requires core: {pack.requires_core}")
            print("Templates: " + (", ".join(t.name for t in pack.templates) or "none"))
            print("Schemas: " + (", ".join(s.name for s in pack.schemas) or "none"))
            print("Policies: " + (", ".join(p.name for p in pack.policies) or "none"))
            print("Connectors: " + (", ".join(c.name for c in pack.connectors) or "none"))
            print("Hard limits:")
            for limit in pack.hard_limits:
                print(f"- {limit}")
        return 0
    # validate
    try:
        pack = packs_mod.load_pack_file(args.path)
    except (OSError, packs_mod.PackValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        _print_json({"valid": True, "name": pack.name, "version": pack.version})
    else:
        print(f"{pack.name} {pack.version} ({pack.sector}) is valid")
    return 0


def cmd_completion(args) -> int:
    try:
        script = generate_completion(build_parser(), args.shell)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(script)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-memory",
        description="Tiny file-based session memory for coding agents.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--store", default=None, help="Path to the JSONL store (default .agent-memory/memory.jsonl)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser(
        "start",
        help="One-command setup: store, MCP clients, hooks and a welcome note.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the setup plan and write nothing.",
    )
    p.add_argument(
        "--no-note",
        action="store_true",
        help="Do not save the welcome note into an empty store.",
    )
    p.add_argument(
        "--clients",
        default=None,
        help="Comma list of MCP clients to configure even if not "
        "detected (claude,cursor,vscode,codex).",
    )
    p.add_argument(
        "--project",
        default=None,
        help="Project directory for project configs and hooks. Default: cwd.",
    )
    p.add_argument(
        "--home",
        default=None,
        help="Home directory to look in for client configs (default: your home).",
    )
    p.add_argument(
        "--stop",
        action="store_true",
        help="Also auto-capture on every Claude Code Stop (each turn; duplicates are skipped).",
    )
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("init", help="Create the memory store.")
    p.add_argument(
        "--force",
        action="store_true",
        help="Clear all notes in the store (preview only, unless --yes is given).",
    )
    p.add_argument("--yes", action="store_true", help="Confirm clearing the store with --force.")
    p.add_argument(
        "--git",
        action="store_true",
        help="Keep the store in a git repo (created in the store directory) "
        "and commit every write.",
    )
    p.add_argument(
        "--remote",
        default=None,
        help="Remote URL for the git-backed store, e.g. a bare repo path "
        "or git@github.com:user/memory.git (needs --git).",
    )
    p.add_argument(
        "--encrypt",
        action="store_true",
        help="Encrypt the store with a passphrase (prompts, or set AGENT_MEMORY_PASSPHRASE).",
    )
    p.add_argument(
        "--setup",
        action="store_true",
        help="Also detect installed MCP clients (Claude Code, Cursor, "
        "VS Code, Codex) and add agent-memory to their configs, "
        "backing up any file changed.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="With --setup: print the setup plan and write nothing.",
    )
    p.add_argument(
        "--clients",
        default=None,
        help="With --setup: comma list to configure even if not "
        "detected (claude,cursor,vscode,codex).",
    )
    p.add_argument(
        "--project",
        default=None,
        help="With --setup: project directory for project configs "
        "(.mcp.json, .cursor/mcp.json, .vscode/mcp.json). Default: cwd.",
    )
    p.add_argument(
        "--hooks",
        action="store_true",
        help="Also install auto-capture hooks: Claude Code "
        "SessionStart/SessionEnd in .claude/settings.json and a git "
        "post-commit hook when the project is a git repo.",
    )
    p.add_argument(
        "--stop",
        action="store_true",
        help="With --hooks: also auto-capture on every Claude Code "
        "Stop (each turn; duplicates are skipped).",
    )
    p.add_argument(
        "--home",
        default=None,
        help="With --setup: home directory to look in (default: your home).",
    )
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("encrypt", help="Encrypt a plain store with a passphrase.")
    p.add_argument(
        "--change-passphrase",
        action="store_true",
        help="Rotate the passphrase of an already encrypted store: prompt for "
        "the current passphrase, then the new one twice (or set "
        "AGENT_MEMORY_PASSPHRASE and AGENT_MEMORY_NEW_PASSPHRASE).",
    )
    p.set_defaults(func=cmd_encrypt)

    p = sub.add_parser("decrypt", help="Decrypt an encrypted store back to plain JSONL.")
    p.set_defaults(func=cmd_decrypt)

    p = sub.add_parser("sync", help="Pull and push a git-backed store (needs init --git).")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--status",
        action="store_true",
        help="Report branch, ahead/behind versus the remote, and whether "
        "the working tree is clean, without pulling or pushing.",
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview sync using the last fetched branch without writing or contacting origin.",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="Print the --status result as single-line JSON (needs --status).",
    )
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("remember", aliases=["save"], help="Save a note (alias: save).")
    p.add_argument("text", nargs="?", default=None)
    p.add_argument(
        "--tags",
        default=None,
        help="Tags, comma-separated. With --template, overrides the template's default tags.",
    )
    p.add_argument(
        "--suggest-tags",
        action="store_true",
        help="Suggest existing store tags for this note, ranked by TF-IDF "
        "relevance, and save nothing. Add --apply-suggested-tags to save "
        "the note with the suggested tags applied.",
    )
    p.add_argument(
        "--apply-suggested-tags",
        action="store_true",
        help="With --suggest-tags, save the note with the suggested tags "
        "applied (merged with any --tags given).",
    )
    p.add_argument(
        "--suggest-tags-limit",
        type=int,
        default=None,
        metavar="N",
        help="With --suggest-tags, maximum tags to suggest (default: 5).",
    )
    p.add_argument(
        "--template",
        default=None,
        metavar="NAME",
        help="Structure the note with a built-in template (decision, bug, meeting) and "
        "apply its default tags unless --tags is given. "
        "Use --template list to show the templates.",
    )
    p.add_argument(
        "--session",
        default=None,
        help="Session for the note (default: the config file session, else 'default').",
    )
    p.add_argument(
        "--stdin", action="store_true", help="Read the note text from stdin instead of an argument."
    )
    p.add_argument(
        "--from-file",
        default=None,
        metavar="FILE",
        help="Read the note text from FILE (UTF-8) instead of an argument.",
    )
    p.add_argument(
        "--no-duplicate-check",
        action="store_true",
        help="Skip the warning when the same text was saved in the last 24 hours.",
    )
    p.add_argument(
        "--dedupe",
        action="store_true",
        help="Return the existing note instead of saving an exact duplicate "
        "(case/punctuation-insensitive) in the same session.",
    )
    p.add_argument(
        "--supersede-similar",
        action="store_true",
        help="Mark very similar active notes (similarity 0.85 or more, same "
        "session or shared tag) as superseded by this note.",
    )
    p.add_argument(
        "--date", default=None, help="Backdate the note, ISO 8601 timestamp (default: now)."
    )
    p.add_argument(
        "--policy-key", default=None, help="Mark the note as a decision, e.g. login.rate_limit."
    )
    p.add_argument(
        "--scope", default=None, help="Which app the decision applies to, e.g. mobile, web, all."
    )
    p.add_argument(
        "--effective-from",
        default=None,
        help="When the decision takes effect, ISO 8601 datetime or date.",
    )
    p.add_argument(
        "--valid-until",
        default=None,
        help="When the decision stops applying, ISO 8601 datetime or date.",
    )
    p.add_argument(
        "--expires",
        default=None,
        metavar="12h|7d|2w",
        help="Expire the note after a relative span from now (hours, days or "
        "weeks, e.g. 12h, 7d, 2w); sets valid_until. Works on plain notes "
        "too, and cannot be combined with --valid-until.",
    )
    p.add_argument(
        "--supersedes",
        action="append",
        default=None,
        metavar="NOTE_ID",
        help="ID or unique prefix of an outdated note this note replaces. "
        "Repeatable. Works on plain notes too; replaced notes are stamped "
        "superseded_by and excluded from recall by default.",
    )
    p.add_argument(
        "--link",
        action="append",
        default=None,
        metavar="NOTE_ID",
        help="Link this note to another note (id or unique prefix) in the "
        "memory graph. Repeatable.",
    )
    p.add_argument("--quiet", action="store_true", help="Do not print the saved note.")
    p.set_defaults(func=cmd_remember)

    p = sub.add_parser(
        "extract",
        help="Extract facts from conversation text and save each as a note "
        "(local Ollama when reachable, rule fallback otherwise).",
    )
    p.add_argument("text", nargs="?", default=None, help="Conversation text to extract from.")
    p.add_argument(
        "--from-file",
        default=None,
        metavar="FILE",
        help="Read the conversation from FILE (UTF-8) instead of an argument.",
    )
    p.add_argument("--stdin", action="store_true", help="Read the conversation from stdin.")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the extracted facts without saving anything.",
    )
    p.add_argument(
        "--rules",
        action="store_true",
        help="Skip Ollama and use the rule-based heuristic only.",
    )
    p.add_argument(
        "--no-fallback",
        action="store_true",
        help="Fail instead of falling back to rules when Ollama is unreachable.",
    )
    p.add_argument(
        "--model",
        default=None,
        help="Ollama model (default: AGENT_MEMORY_OLLAMA_MODEL or llama3.2).",
    )
    p.add_argument(
        "--ollama-url",
        default=None,
        help="Ollama base URL (default: AGENT_MEMORY_OLLAMA_URL or http://127.0.0.1:11434).",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="Ollama request timeout in seconds (default: 60).",
    )
    p.add_argument("--tags", default=None, help="Extra tags for saved facts, comma-separated.")
    p.add_argument(
        "--limit", type=int, help="Maximum number of extracted facts to preview or save."
    )
    p.add_argument(
        "--session",
        default=None,
        help="Session for saved facts (default: the config file session, else 'default').",
    )
    p.add_argument(
        "--source",
        default=None,
        help="Provenance label stored on saved facts (default: the file path, stdin or extract).",
    )
    p.add_argument("--json", action="store_true", help="Print the result as single-line JSON.")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("resolve", help="Look up one decision at a point in time.")
    p.add_argument("policy_key", help="Decision to look up, e.g. login.rate_limit.")
    p.add_argument(
        "--at", default=None, help="Time the question is about, ISO 8601 datetime or date."
    )
    p.add_argument("--scope", default="all", help="Which app the question is about (default: all).")
    p.add_argument(
        "--as-of",
        default=None,
        help="Knowledge cutoff: only evidence recorded by this time counts.",
    )
    resolve_output = p.add_mutually_exclusive_group()
    resolve_output.add_argument(
        "--explain", action="store_true", help="Explain the chosen and skipped notes."
    )
    resolve_output.add_argument(
        "--value-only", action="store_true", help="Print only the resolved value."
    )
    p.set_defaults(func=cmd_resolve)
    p = sub.add_parser(
        "conflicts",
        help="List decision notes that contradict each other, for one policy "
        "key or (with no key) across the whole store.",
    )
    p.add_argument(
        "policy_key",
        nargs="?",
        default=None,
        help="Decision to check, e.g. login.rate_limit. Omit to check every "
        "policy key; superseded and expired notes do not warn.",
    )
    p.add_argument(
        "--scope",
        default="all",
        help="Only check notes applying to this app (default: all scopes).",
    )
    p.set_defaults(func=cmd_conflicts)

    p = sub.add_parser(
        "similar",
        help="Find active notes similar to a text (conflict candidates "
        "a new note may need to supersede).",
    )
    p.add_argument("text", help="Candidate note text to compare against stored notes.")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument(
        "--threshold",
        type=float,
        default=0.3,
        help="Minimum token-overlap similarity, above 0 and at most 1 (default: 0.3).",
    )
    p.add_argument("--tags", default=None, help="Tags the candidate would carry, comma-separated.")
    p.add_argument(
        "--include-superseded",
        action="store_true",
        help="Also compare against outdated notes (skipped by default).",
    )
    p.add_argument("--json", action="store_true", help="Print the JSON result on one line.")
    p.set_defaults(func=cmd_similar)

    p = sub.add_parser(
        "recall", aliases=["ask"], help="Search notes by keyword, fuzzy match, regex (alias: ask)."
    )
    p.add_argument("query")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--exact",
        action="store_true",
        help="Match the query as a case-insensitive phrase in note text only.",
    )
    mode.add_argument(
        "--fuzzy",
        action="store_true",
        help="Match query words tolerantly, so a small typo still matches.",
    )
    mode.add_argument(
        "--regex",
        action="store_true",
        help="Match the query as a regular expression over note text, ignoring case.",
    )
    mode.add_argument(
        "--hybrid",
        action="store_true",
        help="Fuse BM25 with TF-IDF, or with embeddings when installed (reciprocal rank fusion).",
    )
    mode.add_argument(
        "--embed",
        action="store_true",
        help="Rank by local embedding similarity (needs the optional "
        "agent-memory-mini[embeddings] extra, no API key).",
    )
    mode.add_argument(
        "--semantic",
        action="store_true",
        help="Rank by TF-IDF cosine similarity over stemmed terms, no model needed.",
    )
    p.add_argument(
        "--min-score",
        type=float,
        help="Keep matches scoring at least this much before --limit (finite, non-negative).",
    )
    p.add_argument("--limit", type=int, default=5)
    p.add_argument(
        "--offset",
        type=int,
        default=0,
        metavar="N",
        help="Skip N ranked matches before applying --limit (default 0).",
    )
    p.add_argument(
        "--session",
        default=None,
        help="Only use notes in this session (default: the config file session).",
    )
    p.add_argument("--tag", default=None)
    p.add_argument("--tags", default=None, help="Only search notes having all of these tags.")
    p.add_argument("--days", type=int, help="Only search notes from the last N days.")
    p.add_argument("--after", default=None, help="Only search notes on or after YYYY-MM-DD.")
    p.add_argument("--before", default=None, help="Only search notes on or before YYYY-MM-DD.")
    p.add_argument(
        "--sort",
        choices=("score", "relevance", "recency"),
        default="score",
        help="Order by BM25 relevance score (default; 'relevance' is an alias) or recency.",
    )
    p.add_argument(
        "--format",
        choices=("json", "jsonl", "csv", "markdown"),
        default="json",
        help="Output format: json (default), jsonl (one object per match), csv or markdown.",
    )
    p.add_argument(
        "--graph",
        action="store_true",
        help="Also return memory graph neighbours of the matches (explicit "
        "links and shared tags), marked _graph_via, ranked below matches.",
    )
    p.add_argument(
        "--include-superseded",
        action="store_true",
        help="Also return outdated notes replaced via remember --supersedes (excluded by default).",
    )
    p.add_argument("--json", action="store_true", help="Print the JSON result on one line.")
    p.add_argument(
        "--out",
        default=None,
        help="Also write the printed output to this file (parent directories are created).",
    )
    p.set_defaults(func=cmd_recall)

    p = sub.add_parser(
        "graph", help="Show neighbours of one note or export the graph as DOT or Mermaid."
    )
    p.add_argument(
        "record_id",
        nargs="?",
        help="Note id or unique prefix. Omit for the full DOT or Mermaid graph.",
    )
    p.add_argument("--depth", type=int, help="Hops to walk from the note (default: 1).")
    p.add_argument("--session", help="Limit the graph to one session (default: all sessions).")
    p.add_argument(
        "--format",
        choices=("json", "dot", "mermaid"),
        default="json",
        help="JSON (default), Graphviz DOT, or Mermaid.",
    )
    p.add_argument("--json", action="store_true", help="Print the JSON result on one line.")
    p.set_defaults(func=cmd_graph)

    p = sub.add_parser(
        "search", aliases=["find"], help="Search note text, best match first (alias: find)."
    )
    p.add_argument("query", help="Words to search for in note text, ignoring case.")
    p.add_argument("--limit", type=int, default=10, help="Maximum notes to return (default: 10).")
    p.add_argument(
        "--offset",
        type=int,
        default=0,
        help="Skip the first N matching notes before applying --limit, for paging.",
    )
    p.add_argument(
        "--session",
        default=None,
        help="Only search notes in this session (default: the config file session).",
    )
    p.add_argument("--tag", default=None, help="Only search notes having this tag.")
    p.add_argument(
        "--days",
        type=int,
        help="Keep notes timestamped N days ago or later, including future dates.",
    )
    p.add_argument("--after", default=None, help="Only search notes on or after YYYY-MM-DD.")
    p.add_argument("--before", default=None, help="Only search notes on or before YYYY-MM-DD.")
    p.add_argument(
        "--regex",
        action="store_true",
        help="Treat the query as a regular expression over note text, ignoring case.",
    )
    p.add_argument("--json", action="store_true", help="Print the JSON result on one line.")
    p.add_argument(
        "--sort",
        choices=("relevance", "newest", "title"),
        default="relevance",
        help="Sort matches by relevance (default), newest stored, or title.",
    )
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("list", aliases=["all"], help="List newest notes (alias: all).")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument(
        "--offset",
        type=int,
        default=0,
        help="Skip the first N selected notes before applying --limit, for paging.",
    )
    p.add_argument(
        "--session",
        default=None,
        help="Only use notes in this session (default: the config file session).",
    )
    p.add_argument("--after", default=None, help="Only list notes on or after YYYY-MM-DD.")
    p.add_argument("--before", default=None, help="Only list notes on or before YYYY-MM-DD.")
    p.add_argument("--tag", default=None)
    p.add_argument("--tags", default=None, help="Only list notes having all of these tags.")
    p.add_argument(
        "--tags-any",
        default=None,
        help="Only list notes having at least one of these tags.",
    )
    p.add_argument("--days", type=int, help="Only list notes from the last N days.")
    p.add_argument(
        "--sort",
        choices=("date", "title"),
        default=None,
        help="Order notes by date (the default, newest first) or by title "
        "(alphabetical, case-insensitive; the first line of the note text "
        "when a note has no title).",
    )
    p.add_argument(
        "--reverse",
        action="store_true",
        help="Reverse the order: oldest first, or reverse alphabetical with --sort title.",
    )
    p.add_argument("--json", action="store_true", help="Print the JSON result on one line.")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("summary", aliases=["tell"], help="Counts by tag and session (alias: tell).")
    p.add_argument("--days", type=int, default=7)
    p.add_argument(
        "--session",
        default=None,
        help="Only use notes in this session (default: the config file session).",
    )
    p.add_argument(
        "--top", type=int, default=None, help="Limit by_tag and by_session to the top N entries."
    )
    p.add_argument(
        "--smart",
        action="store_true",
        help="Extractive summary: the most representative notes, ranked by "
        "TF-IDF centrality, instead of counts. --session, --tag and --days "
        "filter the notes ranked; --limit caps how many are shown.",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=None,
        help="With --smart, maximum representative notes to show (default: 5).",
    )
    p.add_argument("--tag", default=None, help="With --smart, only rank notes having this tag.")
    p.add_argument(
        "--format",
        choices=("json", "markdown", "csv"),
        default="json",
        help="Print the summary as JSON (default) or as Markdown headings "
        "and bullet lists (ignores --json), or counts as CSV.",
    )
    p.add_argument("--json", action="store_true", help="Print the JSON result on one line.")
    p.add_argument(
        "--out",
        default=None,
        help="Also write JSON or CSV to this file (parent directories are created).",
    )
    p.set_defaults(func=cmd_summary)

    p = sub.add_parser(
        "count", aliases=["how-many"], help="Print the number of notes as JSON (alias: how-many)."
    )
    p.add_argument(
        "--session",
        default=None,
        help="Only use notes in this session (default: the config file session).",
    )
    p.add_argument("--tag", default=None, help="Only count notes having this tag.")
    p.add_argument("--days", type=int, help="Only count notes from the last N days.")
    p.add_argument("--after", help="Count notes on or after this UTC date (YYYY-MM-DD).")
    p.add_argument("--before", help="Count notes on or before this UTC date (YYYY-MM-DD).")
    p.set_defaults(func=cmd_count)

    p = sub.add_parser(
        "stats",
        aliases=["overview"],
        help="Show store insights: totals, sessions, tags and size (alias: overview).",
    )
    p.add_argument(
        "--days",
        type=int,
        help="Only count notes timestamped in the last N days, including future dates, "
        "and show notes per day in that window.",
    )
    p.add_argument(
        "--top",
        type=int,
        metavar="N",
        help="Show the N largest sessions and tags and sum omitted counts under 'other'.",
    )
    p.add_argument("--json", action="store_true", help="Print the JSON result on one line.")
    breakdown = p.add_mutually_exclusive_group()
    breakdown.add_argument(
        "--by-session",
        action="store_true",
        help="List sessions by note count, breaking ties by name. "
        "Combines with --days, --top and --json.",
    )
    breakdown.add_argument(
        "--by-tag",
        action="store_true",
        help="List each tag with its note count (count descending, then tag), "
        "plus an (untagged) line when notes have no tags. "
        "Combines with --days, --top and --json.",
    )
    p.set_defaults(func=cmd_stats)
    p.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Print the full statistics as JSON (default) or Markdown.",
    )

    p = sub.add_parser(
        "sessions", aliases=["groups"], help="List sessions and their note counts (alias: groups)."
    )
    p.add_argument("--json", action="store_true", help="Print the session counts on one JSON line.")
    p.add_argument(
        "--sort",
        choices=("count", "name"),
        default=None,
        help="Order sessions by count (highest first) or name.",
    )
    p.add_argument(
        "--limit", type=int, metavar="N", help="Show only the first N sessions after sorting."
    )
    p.set_defaults(func=cmd_sessions)
    sess = p.add_subparsers(dest="sessions_command")
    sp = sess.add_parser("prune", help="Delete empty or stale sessions.")
    selector = sp.add_mutually_exclusive_group()
    selector.add_argument(
        "--older-than",
        metavar="Nd",
        default=None,
        help="Delete sessions whose newest note is older than N days (e.g. 30d).",
    )
    selector.add_argument(
        "--empty",
        action="store_true",
        help="Delete only sessions with zero notes.",
    )
    sp.add_argument(
        "--dry-run",
        action="store_true",
        help="List the sessions that would be deleted, without changing anything.",
    )
    sp.add_argument("--yes", action="store_true", help="Confirm deletion without prompting.")
    sp.set_defaults(func=cmd_sessions_prune)

    sp = sess.add_parser("rename", help="Rename a session on every note in it.")
    sp.add_argument("old_name", help="Session to rename.")
    sp.add_argument("new_name", help="New session name.")
    sp.add_argument(
        "--dry-run",
        action="store_true",
        help="Show how many notes would move without changing anything.",
    )
    sp.set_defaults(func=cmd_sessions_rename)

    p = sub.add_parser(
        "tags",
        aliases=["labels"],
        help="List tags and their note counts, or rename a tag (alias: labels).",
    )
    p.add_argument(
        "--session",
        default=None,
        help="Only use notes in this session (default: the config file session).",
    )
    p.add_argument(
        "--sort",
        choices=("count", "name"),
        default=None,
        help="Order tags by count (highest first) or name.",
    )
    p.add_argument("--json", action="store_true", help="Print the JSON result on one line.")
    p.add_argument(
        "--limit", type=int, help="Show only the first N tags after sorting (default: all)."
    )
    p.add_argument(
        "--min-count", type=int, help="Only show tags used in at least N notes before limiting."
    )
    p.set_defaults(func=cmd_tags)
    tag_sub = p.add_subparsers(dest="tags_command")
    tp = tag_sub.add_parser(
        "rename",
        help="Rename a tag on every note (renaming into an existing tag merges them).",
    )
    tp.add_argument("old_tag", help="Tag to rename, e.g. logins.")
    tp.add_argument("new_tag", help="New tag name, e.g. login.")
    tp.add_argument(
        "--dry-run",
        action="store_true",
        help="Print how many notes would change, without changing anything.",
    )
    tp.set_defaults(func=cmd_tags_rename)

    p = sub.add_parser(
        "export",
        aliases=["download"],
        help="Export notes as CSV, JSONL, JSON, XML, Markdown, HTML, plain text, an Obsidian vault "
        "directory or a handoff brief.",
    )
    p.add_argument(
        "--format",
        choices=("csv", "jsonl", "json", "xml", "markdown", "html", "obsidian", "handoff", "txt"),
        default="csv",
        help="Output format (default csv). Use txt for note text separated by blank lines.",
    )
    p.add_argument(
        "--columns",
        default=None,
        help="Comma-separated CSV columns to export, in order "
        "(default: id,timestamp,session,text,tags). CSV only.",
    )
    p.add_argument("--out", default=None, help="Write to this file (default: stdout)")
    p.add_argument(
        "--session",
        default=None,
        help="Only use notes in this session (default: the config file session).",
    )
    p.add_argument("--tag", default=None, help="Only export notes having this tag.")
    p.add_argument("--tags", default=None, help="Only export notes having all of these tags.")
    p.add_argument("--days", type=int, help="Only export notes from the last N days.")
    p.add_argument("--after", default=None, help="Only export notes on or after YYYY-MM-DD.")
    p.add_argument("--before", default=None, help="Only export notes on or before YYYY-MM-DD.")
    p.add_argument(
        "--sort",
        choices=("date", "title"),
        default=None,
        help="Order notes by date (oldest first) or by title (alphabetical, "
        "case-insensitive; the first line of the note text when a note has no title). "
        "Default: the order in the store. Not available with --format handoff or obsidian.",
    )
    p.add_argument("--limit", type=int, metavar="N", help="Export only the first N selected notes.")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser(
        "import",
        aliases=["upload"],
        help="Import notes from JSONL, CSV, Markdown or plain text (alias: upload).",
    )
    p.add_argument("file", help="Path to a .csv, .md export, JSONL or plain text file.")
    p.add_argument(
        "--format",
        choices=("csv", "notion-csv", "jsonl", "markdown", "txt"),
        default=None,
        help="Input format; inferred from the file suffix when omitted "
        "(txt requires --format txt).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the file and preview counts without writing to the store.",
    )
    p.add_argument("--tags", help="Add comma-separated tags to every imported note.")
    p.add_argument("--session", help="Write every imported note to this session.")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("show", aliases=["open"], help="Print one note (alias: open).")
    p.add_argument("record_id", help="Note ID or unique ID prefix.")
    p.add_argument(
        "--format",
        choices=("json", "text", "markdown", "yaml"),
        default="json",
        help="Print the full record as JSON (default), Markdown or YAML, or just the note text.",
    )
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("edit", aliases=["change"], help="Update a note by id (alias: change).")
    p.add_argument("record_id", help="Note ID or unique ID prefix.")
    changes = p.add_mutually_exclusive_group()
    changes.add_argument("--text", help="Replace note text.")
    changes.add_argument("--append", help="Add text on a new line after the existing text.")
    tag_changes = p.add_mutually_exclusive_group()
    tag_changes.add_argument(
        "--tags", default=None, help="New tags, comma-separated (replaces old tags)."
    )
    tag_changes.add_argument(
        "--remove-tag",
        default=None,
        help="Remove one tag from the note (keeps remaining tags).",
    )
    tag_changes.add_argument("--add-tag", help="Add one tag to the note (keeps existing tags).")
    p.add_argument("--quiet", action="store_true", help="Do not print the updated note.")
    p.set_defaults(func=cmd_edit)

    p = sub.add_parser(
        "forget",
        aliases=["delete"],
        help="Delete a note by id or bulk-delete with --before, --session or --tag "
        "(alias: delete).",
    )
    p.add_argument("record_id", nargs="?", default=None)
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the record that would be deleted, without deleting it.",
    )
    p.add_argument("--before", default=None, help="Delete notes dated on or before YYYY-MM-DD.")
    p.add_argument(
        "--session",
        default=None,
        help="Delete all notes in this session (preview only, unless --yes is given).",
    )
    p.add_argument(
        "--tag",
        default=None,
        help="Delete notes carrying this tag (use --yes to confirm).",
    )
    p.add_argument("--yes", action="store_true", help="Confirm bulk deletion without prompting.")
    p.add_argument("--format", choices=("json",), help="Print a single-line JSON deletion summary.")
    p.set_defaults(func=cmd_forget)

    p = sub.add_parser("compact", help="Summarise old notes into one note per session or tag.")
    p.add_argument(
        "--before",
        required=True,
        help="Compact notes dated strictly before YYYY-MM-DD.",
    )
    p.add_argument(
        "--group-by",
        choices=("session", "tag"),
        default="session",
        help="One summary note per session (default) or per tag.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be compacted, without changing anything.",
    )
    p.add_argument(
        "--delete-originals",
        action="store_true",
        help="Remove the originals from the store after archiving them (default: keep them).",
    )
    p.set_defaults(func=cmd_compact)

    p = sub.add_parser(
        "consolidate",
        help="Consolidate one session's notes into decision note(s).",
    )
    p.add_argument(
        "--session",
        required=True,
        help="Session whose notes are consolidated into decision note(s).",
    )
    p.add_argument(
        "--delete-originals",
        action="store_true",
        help="Remove the original notes after consolidating (default: keep them).",
    )
    p.set_defaults(func=cmd_consolidate)

    p = sub.add_parser(
        "retention", help="Archive or delete notes older than a cutoff age (a repeatable policy)."
    )
    p.add_argument(
        "--older-than",
        required=True,
        metavar="Nd",
        help="Expire notes older than this many days, e.g. 180d.",
    )
    action = p.add_mutually_exclusive_group()
    action.add_argument(
        "--archive",
        action="store_true",
        help="Move expired notes to the archive file next to the store and remove them.",
    )
    action.add_argument(
        "--delete",
        action="store_true",
        help="Delete expired notes (preview only, unless --yes is given).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print how many notes would expire, without changing anything "
        "(previews --archive unless --delete is given).",
    )
    p.add_argument("--yes", action="store_true", help="Confirm deletion with --delete.")
    p.set_defaults(func=cmd_retention)

    p = sub.add_parser("serve", help="Serve the store over local HTTP (token auth).")
    p.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1).")
    p.add_argument("--port", type=int, default=8765, help="Bind port (default 8765).")
    p.add_argument(
        "--token", default=None, help="Bearer token (default: AGENT_MEMORY_TOKEN or generated)."
    )
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("ui", help="Open the local web dashboard (search, edit, delete, graph).")
    p.add_argument("--host", default="127.0.0.1", help="Local bind host (default 127.0.0.1).")
    p.add_argument("--port", type=int, default=8766, help="Bind port (default 8766).")
    p.add_argument(
        "--token", default=None, help="Bearer token (default: AGENT_MEMORY_TOKEN or generated)."
    )
    p.add_argument(
        "--no-open", action="store_true", help="Print the URL without opening a browser."
    )
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("mcp", help="Serve the store as an MCP server on stdio.")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser(
        "hooks",
        help="Claude Code session hooks: auto recall on start, handoff on end.",
    )
    hk = p.add_subparsers(dest="hooks_command", required=True)

    hp = hk.add_parser(
        "session-start",
        help="Print the most relevant notes for the session (SessionStart hook).",
    )
    hp.add_argument(
        "query",
        nargs="?",
        default="",
        help="Optional keywords to rank by, like recall (default: newest first).",
    )
    hp.add_argument(
        "--session",
        default=None,
        help="Only use notes in this session (default: the config file session).",
    )
    hp.add_argument("--limit", type=int, default=hooks_mod.DEFAULT_LIMIT)
    hp.add_argument("--json", action="store_true", help="Print the selected notes as JSON.")
    hp.set_defaults(func=cmd_hooks_session_start)

    hp = hk.add_parser(
        "session-end",
        help="Print a handoff brief for the session (SessionEnd hook).",
    )
    hp.add_argument(
        "--session",
        default=None,
        help="Only use notes in this session (default: the config file session).",
    )
    hp.add_argument(
        "--days",
        type=int,
        default=None,
        help="Only include notes from the last N days (default: 7, like export handoff).",
    )
    hp.set_defaults(func=cmd_hooks_session_end)

    hp = hk.add_parser(
        "install",
        help="Print the Claude Code hooks JSON snippet for .claude/settings.json.",
    )
    hp.add_argument(
        "--session",
        default=hooks_mod.DEFAULT_SESSION,
        help="Session name to embed in both hook commands (default: current).",
    )
    hp.add_argument(
        "--store",
        default=argparse.SUPPRESS,
        help="Store path to embed in both hook commands.",
    )
    hp.add_argument(
        "--auto-capture",
        action="store_true",
        help="Print the auto-capture snippet (SessionEnd saves facts) "
        "instead of the handoff snippet.",
    )
    hp.add_argument(
        "--stop",
        action="store_true",
        help="With --auto-capture: also capture on every Stop.",
    )
    hp.add_argument(
        "--cursor",
        action="store_true",
        help="Print the Cursor .cursor/hooks.json template instead.",
    )
    hp.set_defaults(func=cmd_hooks_install)

    hp = hk.add_parser(
        "capture",
        help="Auto-capture facts from a hook payload on stdin (SessionEnd/Stop).",
    )
    hp.add_argument("--session", default=None, help="Session for captured facts.")
    hp.add_argument(
        "--ollama",
        action="store_true",
        help="Extract with the local Ollama model (default: fast rules).",
    )
    hp.add_argument("--dry-run", action="store_true", help="Preview without saving.")
    hp.set_defaults(func=cmd_hooks_capture)

    hp = hk.add_parser(
        "capture-commit",
        help="Remember the latest git commit (post-commit hook).",
    )
    hp.add_argument("--session", default=None, help="Session for the commit note.")
    hp.add_argument("--dry-run", action="store_true", help="Preview without saving.")
    hp.set_defaults(func=cmd_hooks_capture_commit)

    p = sub.add_parser("workspace", help="Manage named workspaces (one store per project).")
    ws = p.add_subparsers(dest="workspace_command", required=True)

    wp = ws.add_parser("add", help="Add a workspace with its store path.")
    wp.add_argument("name", help="Workspace name, e.g. myproject.")
    wp.add_argument("--store", required=True, help="Path to the workspace JSONL store.")
    wp.set_defaults(func=cmd_workspace_add)

    wp = ws.add_parser("use", help="Switch the current workspace.")
    wp.add_argument("name", help="Workspace name to switch to.")
    wp.set_defaults(func=cmd_workspace_use)

    wp = ws.add_parser("list", help="List workspaces, marking the current one with *.")
    wp.add_argument(
        "--json",
        action="store_true",
        help="Print the workspaces as a single-line JSON array of name, store and current.",
    )
    wp.add_argument(
        "--sort",
        choices=("name", "store", "current"),
        help="Order by workspace name, store path, or current workspace first.",
    )
    wp.set_defaults(func=cmd_workspace_list)

    wp = ws.add_parser("current", help="Print the current workspace and its store path.")
    wp.add_argument(
        "--json", action="store_true", help="Print the current workspace as single-line JSON."
    )
    wp.set_defaults(func=cmd_workspace_current)

    wp = ws.add_parser("remove", help="Remove a named workspace from the config.")
    wp.add_argument("name", help="Workspace name to remove.")
    wp.set_defaults(func=cmd_workspace_remove)

    wp = ws.add_parser("rename", help="Rename a workspace, keeping its store path.")
    wp.add_argument("old", help="Current workspace name.")
    wp.add_argument("new", help="New workspace name.")
    wp.set_defaults(func=cmd_workspace_rename)
    p = sub.add_parser("config", help="Inspect or update config file settings.")
    cfg = p.add_subparsers(dest="config_command", required=True)

    cp = cfg.add_parser("show", help="Show one effective value or both settings and their sources.")
    cp.add_argument("key", nargs="?", help="Show only the value of 'store' or 'session'.")
    cp.add_argument(
        "--session",
        default=None,
        help="Override session to inspect flag precedence.",
    )
    cp.add_argument("--json", action="store_true", help="Print the result as JSON.")
    cp.set_defaults(func=cmd_config_show)

    cp = cfg.add_parser("set", help="Set store or session in the config file.")
    cp.add_argument("key", help="Config key to set ('store' or 'session').")
    cp.add_argument("value", help="Value to save.")
    cp.set_defaults(func=cmd_config_set)

    cp = cfg.add_parser("unset", help="Remove store or session from the config file.")
    cp.add_argument("key", help="Config key to unset ('store' or 'session').")
    cp.set_defaults(func=cmd_config_unset)
    p = sub.add_parser(
        "tui",
        help="Browse notes in an interactive terminal UI.",
        description="Browse notes in an interactive terminal UI (stdlib curses).",
    )
    p.set_defaults(func=cmd_tui)

    p = sub.add_parser(
        "backup",
        aliases=["copy"],
        help="Copy the store file to a backup, or list backups (alias: copy).",
    )
    p.add_argument(
        "--list",
        action="store_true",
        help="List the available backups beside the store, newest first, "
        "with their creation dates and sizes, without creating a backup.",
    )
    p.add_argument("--out", metavar="FILE", help="Write to FILE instead of a timestamped path.")
    p.add_argument("--force", action="store_true", help="Allow replacing an existing --out file.")
    p.add_argument(
        "--verify",
        action="store_true",
        help="Check a backup's integrity without restoring it: the --out file, "
        "or the newest timestamped backup beside the store.",
    )
    p.add_argument(
        "--keep",
        type=int,
        metavar="N",
        help="After backing up, delete older timestamped backups so only the newest N remain.",
    )
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("backups", help="List or prune store backups.")
    p.add_argument("--clean", action="store_true", help="Prune old backups with --older-than.")
    p.add_argument("--older-than", metavar="Nd", help="Minimum backup age for --clean (e.g. 30d).")
    p.add_argument("--yes", action="store_true", help="Confirm bulk deletion without prompting.")
    p.add_argument(
        "--json", action="store_true", help="List backups as JSON; cannot be used with --clean."
    )
    p.set_defaults(func=cmd_backups)

    p = sub.add_parser(
        "restore",
        aliases=["bring-back"],
        help="Restore the store from a backup file (alias: bring-back).",
    )
    p.add_argument("file", help="Path to the backup file to restore.")
    p.add_argument(
        "--yes",
        action="store_true",
        help="Restore without asking for confirmation (the current store is backed up first).",
    )
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser(
        "doctor", aliases=["check"], help="Validate the JSONL store line by line (alias: check)."
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--fix",
        action="store_true",
        help="Fix safe problems (missing trailing newline, duplicate ids,"
        " unparseable timestamps), backing up the store first.",
    )
    mode.add_argument(
        "--store-size", action="store_true", help="Report the size of the store file."
    )
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser(
        "scan-secrets",
        help="Flag notes that look like stored credentials (ids only, never the secret).",
    )
    p.add_argument("--json", action="store_true", help="Print findings as JSON.")
    p.set_defaults(func=cmd_scan_secrets)

    p = sub.add_parser("packs", help="List, show or validate sector packs (Pack SDK).")
    pack_sub = p.add_subparsers(dest="packs_command", required=True)
    pp = pack_sub.add_parser("list", help="List the built-in reference packs.")
    pp.add_argument("--json", action="store_true", help="Print manifests as JSON.")
    pp.set_defaults(func=cmd_packs)
    pp = pack_sub.add_parser("show", help="Show one built-in reference pack.")
    pp.add_argument("name", help="Pack name, for example soc.")
    pp.add_argument("--json", action="store_true", help="Print the manifest as JSON.")
    pp.set_defaults(func=cmd_packs)
    pp = pack_sub.add_parser("validate", help="Validate a pack manifest JSON file.")
    pp.add_argument("path", help="Path to the pack manifest JSON file.")
    pp.add_argument("--json", action="store_true", help="Print the result as JSON.")
    pp.set_defaults(func=cmd_packs)

    p = sub.add_parser("completion", help="Print a shell completion script.")
    p.add_argument("shell", help=f"Target shell ({', '.join(SUPPORTED_SHELLS)}).")
    p.set_defaults(func=cmd_completion)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except _NeedsExit as exc:
        return exc.code
    except store_mod.EncryptedStoreError:
        print(
            "error: store is encrypted; set AGENT_MEMORY_PASSPHRASE or run in a terminal",
            file=sys.stderr,
        )
        return 2
    except crypto_mod.DecryptionError:
        print("error: wrong passphrase for the encrypted store", file=sys.stderr)
        return 2
    except ValueError as exc:
        # A bad workspace config (or any other bad value a command raises)
        # fails cleanly instead of printing a traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
