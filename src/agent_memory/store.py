"""File store: one JSON object per line (JSONL).

A record is a plain dict:
  {"id": "a1b2c3d4", "timestamp": "2026-11-29T11:30:00+00:00",
   "recorded_at": "2026-11-29T11:30:00+00:00",
   "session": "default", "text": "...", "tags": ["bug", "api"]}

`recorded_at` is always set to the moment the note was stored. A decision
note may also carry `policy_key`, `scope`, `effective_from`, `valid_until`,
and `supersedes` (see resolve.py).

No server, no database, no API key. The file is the memory.

Every write takes the exclusive store lock (see locking.py), so two
processes writing at once are serialised and no note is lost.

An encrypted store holds one envelope line instead of JSONL (see
crypto.py). The store functions take an optional `passphrase`: loading or
writing an encrypted store without one raises EncryptedStoreError, and a
wrong one raises crypto.DecryptionError. Writing never silently
downgrades an encrypted store to plain text: write_all without a
passphrase refuses an encrypted file, and a wrong passphrase fails
before anything is written, so the file is never corrupted by a bad
unlock attempt.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import conflict as conflict_mod
from . import crypto as crypto_mod
from . import locking as locking_mod
from . import postgres as postgres_mod
from . import resolve as resolve_mod
from . import search as search_mod
from . import secrets_scan as secrets_mod


class EncryptedStoreError(ValueError):
    """The store is encrypted and no passphrase was provided."""


SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}


def is_sqlite(store_path: Path) -> bool:
    """True when the store path selects the optional SQLite backend.

    JSONL stays the default: only a .db, .sqlite or .sqlite3 store path
    uses SQLite (standard library, no new dependency), for larger stores
    where indexed lookups and transactional writes help.
    """
    return store_path.suffix.lower() in SQLITE_SUFFIXES


def _sqlite_connect(store_path: Path) -> sqlite3.Connection:
    store_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(store_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS notes "
        "(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT, data TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS notes_id ON notes(id)")
    return conn


def _sqlite_load(store_path: Path) -> list:
    if not store_path.exists():
        return []
    with _sqlite_connect(store_path) as conn:
        rows = conn.execute("SELECT data FROM notes ORDER BY seq").fetchall()
    return [json.loads(row[0]) for row in rows]


def _sqlite_write_all(store_path: Path, records: list) -> None:
    with _sqlite_connect(store_path) as conn, conn:
        conn.execute("DELETE FROM notes")
        conn.executemany(
            "INSERT INTO notes (id, data) VALUES (?, ?)",
            [(str(r.get("id", "")), json.dumps(r, ensure_ascii=False)) for r in records],
        )


def _postgres(store_path: Path):
    """The Postgres backend when configured, else None.

    An explicit SQLite store path wins over the environment, so a
    local .db store stays local even on a machine configured for a
    shared Postgres memory.
    """
    if is_sqlite(store_path) or not postgres_mod.postgres_url():
        return None
    return postgres_mod.PostgresStore()


def is_encrypted(store_path: Path) -> bool:
    """True when the store file holds an encryption envelope."""
    if is_sqlite(store_path) or _postgres(store_path) is not None:
        return False
    if not store_path.exists():
        return False
    return crypto_mod.is_encrypted_text(store_path.read_text(encoding="utf-8"))


def _read_text(store_path: Path) -> str:
    if not store_path.exists():
        return ""
    return store_path.read_text(encoding="utf-8")


def _parse_jsonl(text: str) -> list:
    records = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        records.append(json.loads(line))
    return records


def _dump_jsonl(records: list) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id() -> str:
    return secrets.token_hex(4)


def normalize_tags(tags) -> list:
    """Lowercase, strip, dedupe and sort tags; drop empties and non-strings.

    This is the one place tag normalization lives: every write path and
    every read path goes through it, so a tag is stored once no matter
    how it was typed ("Bug", " bug ", "BUG" all become "bug").
    """
    return sorted({t.strip().lower() for t in (tags or []) if isinstance(t, str) and t.strip()})


def load_all(store_path: Path, passphrase: str | None = None) -> list:
    """Return all records in file order. Missing file means no records.

    An encrypted store needs its passphrase: without one this raises
    EncryptedStoreError, with a wrong one crypto.DecryptionError.
    A passphrase is ignored for a plain store.

    Tags on every record are normalized on the way out, so notes stored
    before normalization (mixed case, surrounding spaces, duplicates)
    come back in the same canonical form as new notes.
    """
    pg = _postgres(store_path)
    if pg is not None:
        records = pg.load_all()
        for record in records:
            if isinstance(record.get("tags"), list):
                record["tags"] = normalize_tags(record["tags"])
        return records
    if is_sqlite(store_path):
        records = _sqlite_load(store_path)
        for record in records:
            if isinstance(record.get("tags"), list):
                record["tags"] = normalize_tags(record["tags"])
        return records
    text = _read_text(store_path)
    if crypto_mod.is_encrypted_text(text):
        if passphrase is None:
            raise EncryptedStoreError("store is encrypted; a passphrase is required")
        text = crypto_mod.decrypt_text(text.strip().splitlines()[0], passphrase)
    records = _parse_jsonl(text)
    for record in records:
        if isinstance(record.get("tags"), list):
            record["tags"] = normalize_tags(record["tags"])
    return records


def _parse_timestamp(value) -> datetime | None:
    """Parse an ISO 8601 timestamp into an aware datetime, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


DUPLICATE_WINDOW_HOURS = 24


def find_recent_duplicate(records: list, text: str, hours: int = DUPLICATE_WINDOW_HOURS, now=None):
    """Return the most recent record with the same text, or None.

    The comparison is exact text, case-insensitive, after trimming, and
    only records saved (``recorded_at``, falling back to ``timestamp``)
    within the last *hours* hours count. Used by ``remember`` to warn
    about a copy-paste repeat without blocking it.
    """
    target = (text or "").strip().casefold()
    if not target:
        return None
    moment = now or datetime.now(timezone.utc)
    best = None
    best_when = None
    for record in records:
        if (record.get("text") or "").strip().casefold() != target:
            continue
        when = _parse_timestamp(record.get("recorded_at") or record.get("timestamp"))
        if when is None:
            continue
        age_seconds = (moment - when).total_seconds()
        if age_seconds < 0 or age_seconds > hours * 3600:
            continue
        if best_when is None or when > best_when:
            best, best_when = record, when
    return best


def initialize(store_path: Path, passphrase: str | None = None) -> None:
    """Create the store directory and empty file if they are missing.

    With a passphrase the new file is an encrypted empty store. An
    existing empty plain file is replaced with an encrypted empty one;
    a file that already holds notes is left alone.
    """
    store_path.parent.mkdir(parents=True, exist_ok=True)
    pg = _postgres(store_path)
    if pg is not None:
        if passphrase is not None:
            raise ValueError("Postgres stores cannot be encrypted; use a JSONL store")
        pg.count()
        return
    if is_sqlite(store_path):
        if passphrase is not None:
            raise ValueError("SQLite stores cannot be encrypted; use a JSONL store")
        with _sqlite_connect(store_path):
            pass
        return
    if not store_path.exists():
        if passphrase is None:
            store_path.touch(exist_ok=True)
        else:
            with locking_mod.acquire(store_path):
                _write_encrypted(store_path, [], passphrase)
        return
    if passphrase is not None and not is_encrypted(store_path) and store_path.stat().st_size == 0:
        with locking_mod.acquire(store_path):
            _write_encrypted(store_path, [], passphrase)


def _build_record(
    text,
    tags=None,
    session: str = "default",
    timestamp: str | None = None,
    policy_key: str | None = None,
    scope: str | None = None,
    effective_from: str | None = None,
    valid_until: str | None = None,
    supersedes=None,
    links=None,
    extra: dict | None = None,
    redact_secrets: bool = True,
) -> tuple:
    """Build one record dict plus its superseded id list (no writing)."""
    text = (text or "").strip()
    if not text:
        raise ValueError("note text must not be empty")
    redacted_kinds: list = []
    if redact_secrets and os.environ.get("AGENT_MEMORY_REDACT_SECRETS", "1") != "0":
        text, redacted_kinds = secrets_mod.redact_text(text)
    recorded_at = _now_iso()
    record = {
        "id": _new_id(),
        "timestamp": timestamp or recorded_at,
        "recorded_at": recorded_at,
        "session": session or "default",
        "text": text,
        "tags": normalize_tags(tags),
    }
    if policy_key:
        record["policy_key"] = policy_key.strip()
        record["scope"] = (scope or "all").strip().lower()
        record["effective_from"] = effective_from or recorded_at
    # `supersedes` works on plain notes too, not only decisions: the
    # replaced notes are outdated (see conflict.py). One id stays a
    # plain string, several become a list, as resolve expects.
    superseded = []
    raw_supersedes = supersedes if isinstance(supersedes, (list, tuple)) else [supersedes]
    for target in raw_supersedes:
        cleaned = str(target or "").strip().lower()
        if cleaned and cleaned not in superseded:
            superseded.append(cleaned)
    if superseded:
        record["supersedes"] = superseded[0] if len(superseded) == 1 else superseded
    if valid_until:
        # Stored on plain notes too (remember --expires), not only decisions.
        record["valid_until"] = valid_until
    cleaned_links = []
    for link in links or []:
        cleaned = str(link).strip().lower()
        if cleaned and cleaned not in cleaned_links:
            cleaned_links.append(cleaned)
    if cleaned_links:
        # Explicit memory-graph edges to other notes, by full id.
        record["links"] = cleaned_links
    if redacted_kinds:
        record["redacted_secrets"] = redacted_kinds
    if extra:
        record.update(extra)
    return record, superseded


def append(
    store_path: Path,
    text: str,
    tags=None,
    session: str = "default",
    timestamp: str | None = None,
    policy_key: str | None = None,
    scope: str | None = None,
    effective_from: str | None = None,
    valid_until: str | None = None,
    supersedes=None,
    links=None,
    passphrase: str | None = None,
    extra: dict | None = None,
    redact_secrets: bool = True,
    dedupe: bool = False,
    supersede_similar: bool = False,
    similarity_threshold: float = 0.85,
) -> dict:
    """Append one record and return it. Raises ValueError on empty text.

    `recorded_at` is always set to now: it is when the evidence was actually
    received, so `--date` (which only backdates `timestamp`) never changes
    it. Decision fields are stored only when supplied (`valid_until` is
    stored on plain notes too); `effective_from`
    defaults to `recorded_at` and `scope` defaults to "all" for a decision
    note. Tags are normalized (see normalize_tags): lowercased, stripped,
    deduplicated and sorted, with empty tags dropped.

    An encrypted store is rewritten whole (decrypt, append, re-encrypt)
    instead of appending one line, so the file never holds a mix of plain
    and encrypted data. A missing passphrase, or a wrong one, raises
    before anything is written.
    note. `extra` adds caller-supplied fields, e.g. `compacted_from`.
    """
    if dedupe or supersede_similar:
        compare_text = text
        if redact_secrets and os.environ.get("AGENT_MEMORY_REDACT_SECRETS", "1") != "0":
            compare_text, _ = secrets_mod.redact_text(text or "")
        plan = conflict_mod.plan_smart_update(
            load_all(store_path, passphrase=passphrase),
            compare_text,
            session=session or "default",
            tags=tags,
            threshold=similarity_threshold,
        )
        if dedupe and plan["duplicate"] is not None:
            return {**plan["duplicate"], "_deduplicated": True}
        if supersede_similar and plan["supersedes"]:
            merged = list(supersedes) if isinstance(supersedes, (list, tuple)) else [supersedes]
            supersedes = [item for item in merged if item] + [
                item for item in plan["supersedes"] if item not in merged
            ]
    record, superseded = _build_record(
        text,
        tags=tags,
        session=session,
        timestamp=timestamp,
        policy_key=policy_key,
        scope=scope,
        effective_from=effective_from,
        valid_until=valid_until,
        supersedes=supersedes,
        links=links,
        extra=extra,
        redact_secrets=redact_secrets,
    )
    store_path.parent.mkdir(parents=True, exist_ok=True)
    with locking_mod.acquire(store_path):
        pg = _postgres(store_path)
        if pg is not None:
            if passphrase is not None:
                raise ValueError("Postgres stores cannot be encrypted; use a JSONL store")
            if superseded:
                records = load_all(store_path)
                records.append(record)
                _stamp_superseded(records, superseded, record)
                pg.write_all(records)
            else:
                pg.append_record(record)
            return record
        if is_sqlite(store_path):
            if passphrase is not None:
                raise ValueError("SQLite stores cannot be encrypted; use a JSONL store")
            if superseded:
                records = load_all(store_path)
                records.append(record)
                _stamp_superseded(records, superseded, record)
                _sqlite_write_all(store_path, records)
            else:
                with _sqlite_connect(store_path) as conn, conn:
                    conn.execute(
                        "INSERT INTO notes (id, data) VALUES (?, ?)",
                        (record["id"], json.dumps(record, ensure_ascii=False)),
                    )
            return record
        if is_encrypted(store_path):
            if passphrase is None:
                raise EncryptedStoreError("store is encrypted; a passphrase is required")
            records = load_all(store_path, passphrase=passphrase)
            records.append(record)
            _stamp_superseded(records, superseded, record)
            _write_all(store_path, records, passphrase=passphrase)
            return record
        if superseded:
            # Stamp the replaced notes as outdated, so the whole store
            # is rewritten instead of appending one line.
            records = load_all(store_path, passphrase=passphrase)
            records.append(record)
            _stamp_superseded(records, superseded, record)
            _write_all(store_path, records, passphrase=passphrase)
            return record
        with store_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def append_many(store_path: Path, payloads: list, passphrase: str | None = None) -> list:
    """Append many notes in one locked batch. Returns the records.

    Each payload is a dict of append() fields (``text`` required,
    plus optional ``tags``, ``session``, ``supersedes`` and friends).
    One lock, one write: the queue flush path for high-volume
    writers. Superseded notes are stamped like single appends.
    """
    built = []
    results: list = []
    pool = None
    for payload in payloads:
        fields = dict(payload)
        text = fields.pop("text", "")
        dedupe = fields.pop("dedupe", False)
        supersede_similar = fields.pop("supersede_similar", False)
        threshold = fields.pop("similarity_threshold", 0.85)
        if dedupe or supersede_similar:
            if pool is None:
                pool = load_all(store_path, passphrase=passphrase)
            compare_text = text
            if (
                fields.get("redact_secrets", True)
                and os.environ.get("AGENT_MEMORY_REDACT_SECRETS", "1") != "0"
            ):
                compare_text, _ = secrets_mod.redact_text(text or "")
            plan = conflict_mod.plan_smart_update(
                pool,
                compare_text,
                session=fields.get("session") or "default",
                tags=fields.get("tags"),
                threshold=threshold,
            )
            if dedupe and plan["duplicate"] is not None:
                results.append({**plan["duplicate"], "_deduplicated": True})
                continue
            if supersede_similar and plan["supersedes"]:
                current = fields.get("supersedes")
                merged = list(current) if isinstance(current, (list, tuple)) else [current]
                fields["supersedes"] = [item for item in merged if item] + [
                    item for item in plan["supersedes"] if item not in merged
                ]
        record, superseded = _build_record(text, **fields)
        built.append((record, superseded))
        results.append(record)
        if pool is not None:
            pool.append(record)
    if not built:
        return results
    records_new = [record for record, _ in built]
    store_path.parent.mkdir(parents=True, exist_ok=True)
    with locking_mod.acquire(store_path):
        pg = _postgres(store_path)
        if pg is not None:
            if passphrase is not None:
                raise ValueError("Postgres stores cannot be encrypted; use a JSONL store")
            if any(superseded for _, superseded in built):
                records = load_all(store_path)
                for record, superseded in built:
                    records.append(record)
                    _stamp_superseded(records, superseded, record)
                pg.write_all(records)
            else:
                pg.append_many(records_new)
            return results
        if is_sqlite(store_path):
            if passphrase is not None:
                raise ValueError("SQLite stores cannot be encrypted; use a JSONL store")
            if any(superseded for _, superseded in built):
                records = load_all(store_path)
                for record, superseded in built:
                    records.append(record)
                    _stamp_superseded(records, superseded, record)
                _sqlite_write_all(store_path, records)
            else:
                with _sqlite_connect(store_path) as conn, conn:
                    conn.executemany(
                        "INSERT INTO notes (id, data) VALUES (?, ?)",
                        [(r["id"], json.dumps(r, ensure_ascii=False)) for r in records_new],
                    )
            return results
        if is_encrypted(store_path) or any(superseded for _, superseded in built):
            if is_encrypted(store_path) and passphrase is None:
                raise EncryptedStoreError("store is encrypted; a passphrase is required")
            records = load_all(store_path, passphrase=passphrase)
            for record, superseded in built:
                records.append(record)
                _stamp_superseded(records, superseded, record)
            _write_all(store_path, records, passphrase=passphrase)
            return results
        with store_path.open("a", encoding="utf-8") as f:
            for record in records_new:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return results


def _stamp_superseded(records: list, superseded: list, successor: dict) -> None:
    """Mark replaced notes outdated in place (see conflict.py).

    The stamp is informational: recall exclusion and resolve derive
    outdated state from the `supersedes` reference itself, so a note
    stamped here still counts as evidence for point-in-time queries
    about the past.
    """
    wanted = set(superseded)
    for existing in records:
        if str(existing.get("id", "")).strip().lower() in wanted:
            existing["superseded_by"] = successor["id"]
            existing["superseded_at"] = successor["recorded_at"]


def _find_record_index(records: list, record_id: str) -> int | None:
    prefix = (record_id or "").strip().lower()
    if not prefix:
        return None
    match = None
    for i, record in enumerate(records):
        if str(record.get("id", "")).lower().startswith(prefix):
            if match is not None:
                return None
            match = i
    return match


def find(store_path: Path, record_id: str, passphrase: str | None = None) -> dict | None:
    """Read one record by id or unique id prefix without modifying the store."""
    return find_in_records(load_all(store_path, passphrase=passphrase), record_id)


def find_in_records(records: list, record_id: str) -> dict | None:
    """Resolve an id or unique prefix within an already loaded set of records."""
    index = _find_record_index(records, record_id)
    return records[index] if index is not None else None


def update(
    store_path: Path,
    record_id: str,
    text: str | None = None,
    tags: list | None = None,
    passphrase: str | None = None,
    *,
    append_text: str | None = None,
    remove_tag: str | None = None,
    add_tag: str | None = None,
) -> dict | None:
    """Update a note by id or unique id prefix. Returns the updated record.

    Supply `text` to replace the note or `append_text` to add a line.
    Either may be combined with `tags` (replaces all tags), `remove_tag`
    (drops one normalized tag) or `add_tag` (preserves all existing tags). The
    edit stamps `updated_at` with the current time, which git sync uses to
    pick the newest version when the same note was edited on two
    machines. Returns None when no unique note matches. Raises
    ValueError on empty text, an empty tag, or conflicting options.
    """
    if not (record_id or "").strip():
        return None
    if text is not None and not text.strip():
        raise ValueError("note text must not be empty")
    if append_text is not None:
        if text is not None:
            raise ValueError("cannot combine text and append_text")
        if not append_text.strip():
            raise ValueError("append text must not be empty")
    target_remove_tag: str | None = None
    target_add_tags: list[str] = []
    if remove_tag is not None:
        if tags is not None:
            raise ValueError("cannot combine tags and remove_tag")
        normalized_remove = normalize_tags([remove_tag])
        if not normalized_remove:
            raise ValueError("remove-tag must not be empty")
        target_remove_tag = normalized_remove[0]
    if add_tag is not None:
        if tags is not None or remove_tag is not None:
            raise ValueError("cannot combine add_tag with tags or remove_tag")
        target_add_tags = normalize_tags([add_tag])
        if not target_add_tags:
            raise ValueError("add-tag must not be empty")
    with locking_mod.acquire(store_path):
        records = load_all(store_path, passphrase=passphrase)
        index = _find_record_index(records, record_id)
        if index is None:
            return None
        record = dict(records[index])
        if text is not None:
            cleaned, kinds = secrets_mod.redact_text(text.strip())
            record["text"] = cleaned
            if kinds:
                record["redacted_secrets"] = kinds
            else:
                record.pop("redacted_secrets", None)
        elif append_text is not None:
            cleaned, kinds = secrets_mod.redact_text(append_text.strip())
            previous = record.get("text") or ""
            record["text"] = f"{previous}\n{cleaned}" if previous else cleaned
            if kinds:
                record["redacted_secrets"] = sorted(
                    set(record.get("redacted_secrets") or []) | set(kinds)
                )
        if tags is not None:
            record["tags"] = normalize_tags(tags)
        elif target_remove_tag is not None:
            existing = normalize_tags(record.get("tags") or [])
            record["tags"] = [t for t in existing if t != target_remove_tag]
        elif target_add_tags:
            record["tags"] = normalize_tags([*(record.get("tags") or []), *target_add_tags])
        record["updated_at"] = _now_iso()
        records[index] = record
        _write_all(store_path, records, passphrase=passphrase)
        return record


def delete(store_path: Path, record_id: str, passphrase: str | None = None) -> bool:
    """Delete by id or unique id prefix. Returns True if one was removed."""
    if not (record_id or "").strip():
        return False
    with locking_mod.acquire(store_path):
        records = load_all(store_path, passphrase=passphrase)
        index = _find_record_index(records, record_id)
        if index is None:
            return False
        del records[index]
        _write_all(store_path, records, passphrase=passphrase)
    return True


def delete_by_session(store_path: Path, session: str, passphrase: str | None = None) -> int:
    """Delete every record in *session*. Returns how many were removed."""
    records = load_all(store_path, passphrase=passphrase)
    keep = [r for r in records if r.get("session") != session]
    deleted = len(records) - len(keep)
    if deleted:
        write_all(store_path, keep, passphrase=passphrase)
    return deleted


def delete_by_tag(store_path: Path, tag: str, passphrase: str | None = None) -> int:
    """Delete every record carrying *tag*. Returns how many were removed.

    Tags are stored lowercased and sorted by append, so matching is
    case-insensitive and ignores surrounding whitespace. A missing or
    empty store deletes nothing.
    """
    tag = (tag or "").strip().lower()
    if not tag:
        return 0
    records = load_all(store_path, passphrase=passphrase)
    keep = [r for r in records if tag not in [str(t).lower() for t in r.get("tags", [])]]
    deleted = len(records) - len(keep)
    if deleted:
        write_all(store_path, keep, passphrase=passphrase)
    return deleted


def rename_tag(
    store_path: Path,
    old_tag: str,
    new_tag: str,
    passphrase: str | None = None,
    dry_run: bool = False,
) -> int:
    """Rename *old_tag* to *new_tag* on every record. Returns the changed count.

    Both names go through normalize_tags, so matching is case-insensitive
    and ignores surrounding whitespace, and the new name is stored in its
    canonical form. Renaming into a tag a note already carries merges the
    two: the note keeps one copy of the new tag. With *dry_run* the count
    that would change is returned and nothing is written. A missing tag,
    a missing store, or a rename to the same normalized name changes
    nothing and returns 0, without rewriting the file. Raises ValueError
    when either name is empty after normalization.

    A real rename is one locked read-modify-write, like delete: the store
    lock is held from loading to writing, so a concurrent append cannot be
    lost. An encrypted store needs its passphrase and stays encrypted; a
    missing or wrong passphrase raises before anything is written.
    """
    old_names = normalize_tags([old_tag])
    new_names = normalize_tags([new_tag])
    if not old_names or not new_names:
        raise ValueError("tag names must not be empty")
    old, new = old_names[0], new_names[0]
    if old == new:
        return 0

    def apply(records: list) -> int:
        changed = 0
        for record in records:
            tags = record.get("tags")
            if not isinstance(tags, list) or old not in tags:
                continue
            record["tags"] = normalize_tags([new if tag == old else tag for tag in tags])
            changed += 1
        return changed

    if dry_run:
        return apply(load_all(store_path, passphrase=passphrase))
    with locking_mod.acquire(store_path):
        records = load_all(store_path, passphrase=passphrase)
        changed = apply(records)
        if changed:
            _write_all(store_path, records, passphrase=passphrase)
    return changed


def rename_session(
    store_path: Path,
    old_name: str,
    new_name: str,
    passphrase: str | None = None,
    dry_run: bool = False,
) -> int:
    """Rename *old_name* to *new_name* on every record. Returns the changed count.

    Unlike tags, session names are not normalised: matching is exact and the
    new name is stored as given (whitespace stripped). A missing session or a
    rename to the same name returns 0 without rewriting the file. With
    *dry_run* the count is returned and nothing is written. Raises ValueError
    when either name is empty after stripping. An encrypted store keeps its
    encryption; a missing or wrong passphrase raises before anything is written.
    """
    old = (old_name or "").strip()
    new = (new_name or "").strip()
    if not old or not new:
        raise ValueError("session names must not be empty")
    if old == new:
        return 0

    def apply(records: list) -> int:
        changed = 0
        for record in records:
            if record.get("session") != old:
                continue
            record["session"] = new
            changed += 1
        return changed

    if dry_run:
        return apply(load_all(store_path, passphrase=passphrase))
    with locking_mod.acquire(store_path):
        records = load_all(store_path, passphrase=passphrase)
        changed = apply(records)
        if changed:
            _write_all(store_path, records, passphrase=passphrase)
    return changed


def _write_encrypted(store_path: Path, records: list, passphrase: str) -> None:
    """Write *records* as one encryption envelope line."""
    store_path.parent.mkdir(parents=True, exist_ok=True)
    envelope = crypto_mod.encrypt_text(_dump_jsonl(records), passphrase)
    store_path.write_text(envelope + "\n", encoding="utf-8")


def write_all(store_path: Path, records: list, passphrase: str | None = None) -> None:
    """Overwrite *store_path* with *records*, keeping its current form.

    An encrypted store stays encrypted and needs its passphrase; without
    one this raises EncryptedStoreError rather than silently downgrading
    the file to plain text. A plain store stays plain and a passphrase
    passed for it is ignored. Use encrypt_store to change the form.

    The write holds the exclusive store lock (see locking.py), so two
    processes rewriting the store at once cannot interleave.
    """
    store_path.parent.mkdir(parents=True, exist_ok=True)
    with locking_mod.acquire(store_path):
        _write_all(store_path, records, passphrase=passphrase)


def _write_all(store_path: Path, records: list, passphrase: str | None = None) -> None:
    """Write *records* to *store_path* without taking the lock.

    Callers must already hold the lock (see write_all, append, delete).
    """
    pg = _postgres(store_path)
    if pg is not None:
        if passphrase is not None:
            raise ValueError("Postgres stores cannot be encrypted; use a JSONL store")
        pg.write_all(records)
        return
    if is_sqlite(store_path):
        if passphrase is not None:
            raise ValueError("SQLite stores cannot be encrypted; use a JSONL store")
        _sqlite_write_all(store_path, records)
        return
    if is_encrypted(store_path):
        if passphrase is None:
            raise EncryptedStoreError("store is encrypted; a passphrase is required")
        _write_encrypted(store_path, records, passphrase)
        return
    with store_path.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def encrypt_store(store_path: Path, passphrase: str) -> None:
    """Encrypt a plain store in place. Raises ValueError if already encrypted.

    A missing file becomes an encrypted empty store.
    """
    if _postgres(store_path) is not None:
        raise ValueError("Postgres stores cannot be encrypted; use a JSONL store")
    if is_encrypted(store_path):
        raise ValueError("store is already encrypted")
    with locking_mod.acquire(store_path):
        records = load_all(store_path)
        _write_encrypted(store_path, records, passphrase)


def decrypt_store(store_path: Path, passphrase: str) -> None:
    """Decrypt an encrypted store in place. Raises ValueError if not encrypted.

    The passphrase is verified by decrypting first; a wrong passphrase
    raises crypto.DecryptionError and the file is left untouched.
    """
    if not is_encrypted(store_path):
        raise ValueError("store is not encrypted")
    with locking_mod.acquire(store_path):
        records = load_all(store_path, passphrase=passphrase)
        store_path.parent.mkdir(parents=True, exist_ok=True)
        with store_path.open("w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")


def change_passphrase(store_path: Path, current_passphrase: str, new_passphrase: str) -> None:
    """Re-encrypt an encrypted store under *new_passphrase*, in place.

    Raises ValueError if the store is not encrypted or the new passphrase
    is empty. The current passphrase is verified by decrypting first,
    under the exclusive store lock, so a wrong current passphrase raises
    crypto.DecryptionError and the file is left untouched. The records
    are unchanged; only the passphrase that unlocks them changes, and
    the fresh envelope carries a new random salt and nonce.
    """
    if not is_encrypted(store_path):
        raise ValueError("store is not encrypted")
    if not isinstance(new_passphrase, str) or not new_passphrase:
        raise ValueError("passphrase must not be empty")
    with locking_mod.acquire(store_path):
        records = load_all(store_path, passphrase=current_passphrase)
        _write_encrypted(store_path, records, new_passphrase)


def checksum_path(backup_path: Path) -> Path:
    """Sidecar file holding a backup's SHA-256 checksum."""
    return backup_path.with_name(backup_path.name + ".sha256")


def _write_checksum(backup_path: Path) -> None:
    digest = hashlib.sha256(backup_path.read_bytes()).hexdigest()
    checksum_path(backup_path).write_text(f"{digest}  {backup_path.name}\n", encoding="utf-8")


def _check_checksum(backup_path: Path, contents: bytes) -> None:
    """Verify the .sha256 sidecar when one exists.

    Backups made before checksums existed have no sidecar and verify
    exactly as before. When a sidecar is present, any change to the
    backup bytes - even one that keeps every line valid JSON - is
    reported as corruption.
    """
    sidecar = checksum_path(backup_path)
    if not sidecar.is_file():
        return
    recorded = sidecar.read_text(encoding="utf-8").split()
    expected = recorded[0].lower() if recorded else ""
    actual = hashlib.sha256(contents).hexdigest()
    if not secrets.compare_digest(expected, actual):
        raise ValueError(
            f"backup file is corrupt: {backup_path} does not match its "
            f"SHA-256 checksum in {sidecar.name}"
        )


def backup(store_path: Path, now: datetime | None = None) -> Path:
    """Copy *store_path* to a UTC timestamped backup in the same directory.

    An existing backup from the same second is never overwritten: the
    next free name gets a ``-1``, ``-2``, ... suffix instead.
    """
    if _postgres(store_path) is not None:
        raise ValueError("Postgres stores are backed up with pg_dump, not file backup")
    if not store_path.is_file():
        raise FileNotFoundError(store_path)
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp = moment.strftime("%Y-%m-%dT%H%M%S")
    dest = store_path.parent / f"backup-{stamp}.jsonl"
    suffix = 1
    while dest.exists():
        dest = store_path.parent / f"backup-{stamp}-{suffix}.jsonl"
        suffix += 1
    shutil.copy2(store_path, dest)
    _write_checksum(dest)
    return dest


def backup_to(store_path: Path, destination: Path, *, force: bool = False) -> Path:
    """Copy the store to an explicit location without overwriting by default."""
    if not store_path.is_file():
        raise FileNotFoundError(f"store file not found: {store_path}")
    if store_path.resolve() == destination.resolve():
        raise ValueError("backup destination is the live store")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if force:
        with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
            staged = Path(directory) / "backup"
            shutil.copyfile(store_path, staged)
            staged.chmod(0o600)
            _replace_into_place(staged, destination)
    else:
        with store_path.open("rb") as source:
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as target:
                    shutil.copyfileobj(source, target)
            except OSError:
                destination.unlink()
                raise
    _write_checksum(destination)
    return destination


def list_backups(store_path: Path) -> list[Path]:
    """Find backup files beside the store, ordered by newest modification time."""
    resolved_store = store_path.resolve()
    backups = []
    for path in store_path.parent.glob("backup-*.jsonl"):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and path.resolve() != resolved_store:
            backups.append((path, info.st_mtime_ns))
    # Filename timestamps break mtime ties: backup() copies the store with
    # copy2, so two backups of an unchanged store share one mtime while the
    # later-created one carries the later timestamp in its name.
    backups.sort(key=lambda item: item[0].name, reverse=True)
    backups.sort(key=lambda item: -item[1])
    return [path for path, _ in backups]


def parse_older_than(value: str) -> int | None:
    """Parse a duration in whole days, written as digits followed by d."""
    match = re.fullmatch(r"([0-9]+)d", value)
    return int(match[1]) if match else None


def _validate_text(
    text: str, now: datetime | None = None
) -> tuple[int, int, list[tuple[int, str]], list[tuple[int, str]]]:
    """Validate JSONL *text* line by line; see doctor_report."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    checked = 0
    valid = 0
    errors: list[tuple[int, str]] = []
    warnings: list[tuple[int, str]] = []
    readable: list[tuple[int, dict]] = []
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        checked += 1
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            errors.append((lineno, "not valid JSON"))
            continue
        if not isinstance(obj, dict):
            errors.append((lineno, "not a JSON object"))
            continue
        missing = []
        if not isinstance(obj.get("id"), str) or not obj["id"].strip():
            missing.append("missing id")
        if not isinstance(obj.get("text"), str):
            missing.append("missing text")
        if missing:
            errors.append((lineno, ", ".join(missing)))
            continue
        valid += 1
        readable.append((lineno, obj))
        # A structurally readable note can still confuse recall ranking
        # and summaries: warn (without failing) when it is dated in the
        # future or its text is empty. Both timestamp fields are checked,
        # because a bad --date only moves `timestamp` while clock skew
        # moves both; identical values warn once, under `timestamp`.
        warned_at: set[datetime] = set()
        for field in ("timestamp", "recorded_at"):
            parsed = _parse_timestamp(obj.get(field))
            if parsed is not None and parsed > moment and parsed not in warned_at:
                warned_at.add(parsed)
                warnings.append(
                    (lineno, f"note {obj['id']} is future-dated ({field} {obj[field]})")
                )
        if not obj["text"].strip():
            warnings.append((lineno, f"note {obj['id']} has empty text"))
    # Live contradictions between decision notes warn like the other
    # doctor warnings (exit code stays 0): same policy_key, overlapping
    # scope and validity, different content. Superseded and expired
    # notes and plain notes never warn; see resolve.find_contradictions.
    line_by_record = {id(record): lineno for lineno, record in readable}
    for conflict in resolve_mod.find_contradictions(
        [record for _lineno, record in readable], now=moment
    ):
        first_id, second_id = conflict["source_ids"]
        warnings.append(
            (
                line_by_record.get(id(conflict["notes"][1]), 0),
                f"contradiction: notes {first_id} and {second_id} share "
                f"policy_key {conflict['policy_key']} (scope {conflict['scope']}) "
                "but have different content",
            )
        )
    # Duplicate notes warn like the other doctor warnings (exit code
    # stays 0), naming both ids: exact duplicates across the whole
    # store, near-duplicates at TF-IDF cosine 0.9 or more among the
    # most recent 1000 notes (the large-store guard; see
    # search.duplicate_pairs).
    line_by_record = {id(record): lineno for lineno, record in readable}
    for pair in search_mod.duplicate_pairs([record for _lineno, record in readable]):
        first_id, second_id = pair["source_ids"]
        if pair["kind"] == "exact":
            reason = f"exact duplicate: notes {first_id} and {second_id} have the same text"
        else:
            reason = (
                f"near-duplicate: notes {first_id} and {second_id} are very similar "
                f"(TF-IDF cosine {pair['similarity']}, threshold "
                f"{search_mod.NEAR_DUPLICATE_THRESHOLD})"
            )
        warnings.append((line_by_record.get(id(pair["notes"][1]), 0), reason))
    return checked, valid, errors, warnings


def doctor_report(
    store_path: Path, now: datetime | None = None
) -> tuple[int, int, list[tuple[int, str]], list[tuple[int, str]]]:
    """Validate each non-empty line in *store_path*, with warnings.

    Returns ``(checked, valid, errors, warnings)`` where ``errors`` and
    ``warnings`` are lists of ``(line_number, reason)`` tuples (1-based).
    Errors are lines that are not readable notes (invalid JSON, not an
    object, missing id, or missing/non-string text). Warnings are
    readable notes that are future-dated (a parseable ``timestamp`` or
    ``recorded_at`` after *now*, defaulting to the current UTC time) or
    whose text is empty or whitespace-only, or that contradict another
    live decision note (same `policy_key`, overlapping scope and
    validity, different content; both note ids are named); warned notes
    still count as valid. A missing store returns ``(0, 0, [], [])``.
    whose text is empty or whitespace-only, or that duplicate another
    note (exact duplicates, and near-duplicates at TF-IDF cosine 0.9 or
    more among the most recent 1000 notes; both note ids are named);
    warned notes still count as valid. A missing store returns
    ``(0, 0, [], [])``.
    """
    pg = _postgres(store_path)
    if pg is not None:
        return _validate_text(_dump_jsonl(pg.load_all()), now=now)
    if not store_path.exists():
        return 0, 0, [], []
    if is_sqlite(store_path):
        records = _sqlite_load(store_path)
        return _validate_text(_dump_jsonl(records), now=now)
    return _validate_text(store_path.read_text(encoding="utf-8"), now=now)


def validate_store(store_path: Path) -> tuple[int, int, list[tuple[int, str]]]:
    """Validate each non-empty line in *store_path*.

    Returns ``(checked, valid, errors)`` where ``errors`` is a list of
    ``(line_number, reason)`` tuples (1-based). Missing store returns
    ``(0, 0, [])``. Future-dated and empty-text notes count as valid
    here; use doctor_report to also get their warnings.
    """
    checked, valid, errors, _warnings = doctor_report(store_path)
    return checked, valid, errors


def _read_backup(backup_path: Path, passphrase: str | None) -> tuple[bytes, int, bool]:
    """Read and validate a backup file.

    Returns ``(contents, note_count, encrypted)``. Raises
    FileNotFoundError when the backup is missing, EncryptedStoreError
    when it is encrypted and no passphrase was given,
    crypto.DecryptionError on a wrong passphrase or tampered data, and
    ValueError when the backup is corrupt (not UTF-8, or any line that
    is not a readable note, by the same rules as validate_store).
    """
    if not backup_path.is_file():
        raise FileNotFoundError(backup_path)
    contents = backup_path.read_bytes()
    _check_checksum(backup_path, contents)
    try:
        text = contents.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"backup file is corrupt: {backup_path} is not valid UTF-8") from exc
    encrypted = crypto_mod.is_encrypted_text(text)
    if encrypted:
        if passphrase is None:
            raise EncryptedStoreError("backup is encrypted; a passphrase is required")
        text = crypto_mod.decrypt_text(text.strip().splitlines()[0], passphrase)
    # Warnings (future-dated or empty-text notes) do not make a backup
    # corrupt: doctor reports them, and the backup still restores.
    _checked, valid, errors, _warnings = _validate_text(text)
    if errors:
        details = "; ".join(f"line {lineno}: {reason}" for lineno, reason in errors)
        raise ValueError(f"backup file is corrupt: {backup_path} ({details})")
    return contents, valid, encrypted


def _check_restore_target(store_path: Path, backup_path: Path, backup_encrypted: bool) -> None:
    """Refuse restoring a backup onto itself or downgrading encryption."""
    if backup_path.resolve() == store_path.resolve():
        raise ValueError("backup file is the current store; refusing to restore it onto itself")
    if not backup_encrypted and is_encrypted(store_path):
        raise ValueError(
            "current store is encrypted but the backup is not; refusing to "
            "replace it with plain text (decrypt the store first, or restore "
            "an encrypted backup)"
        )


def verify_backup(backup_path: Path, passphrase: str | None = None) -> int:
    """Check a backup file's integrity without restoring it.

    Returns how many notes the backup holds. Raises the same errors
    as _read_backup (missing, encrypted without a passphrase, wrong
    passphrase, or corrupt contents). Unlike validate_backup this
    does not compare the backup against a target store, so a valid
    archive verifies even when restoring it would be refused.
    """
    _contents, count, _encrypted = _read_backup(backup_path, passphrase)
    return count


def validate_backup(store_path: Path, backup_path: Path, passphrase: str | None = None) -> int:
    """Check that *backup_path* can be restored onto *store_path*.

    Returns how many notes the backup holds. Raises the same errors as
    restore_backup, without changing anything, so a caller can validate
    (and refuse a corrupt file) before asking for confirmation.
    """
    _contents, count, encrypted = _read_backup(backup_path, passphrase)
    _check_restore_target(store_path, backup_path, encrypted)
    return count


def _replace_into_place(tmp_path: Path, store_path: Path) -> None:
    """Move *tmp_path* onto *store_path* with os.replace.

    On Windows, replacing a file that another process momentarily
    holds open (an indexer or antivirus scan of the just-written
    store) raises PermissionError even though nothing is wrong, so
    retry briefly before giving up. On POSIX the first attempt
    succeeds and this is a plain os.replace.
    """
    deadline = time.monotonic() + 2.0
    while True:
        try:
            os.replace(tmp_path, store_path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def restore_backup(
    store_path: Path,
    backup_path: Path,
    passphrase: str | None = None,
    now: datetime | None = None,
) -> tuple[int, Path | None]:
    """Replace *store_path* with the validated contents of *backup_path*.

    Returns ``(note_count, safety_backup)``. The backup is validated
    first (see _read_backup) and a corrupt file is refused with nothing
    changed. When a current store exists it is backed up first (see
    backup), so the restore can itself be undone; a missing store is
    created, parent directories included, with no safety backup. The
    backup contents land exactly as stored, so an encrypted backup
    restores as an encrypted store, while a plain backup is refused
    onto an encrypted store rather than silently downgrading it to
    plain text. The whole swap holds the exclusive store lock, and the
    new contents are moved into place with os.replace, so a concurrent
    writer cannot interleave and a crash cannot leave a half-written
    store.
    """
    validate_backup(store_path, backup_path, passphrase=passphrase)
    store_path.parent.mkdir(parents=True, exist_ok=True)
    with locking_mod.acquire(store_path):
        # Re-read under the lock, so the bytes written are the bytes
        # that were validated even if the backup changed meanwhile.
        contents, count, encrypted = _read_backup(backup_path, passphrase)
        _check_restore_target(store_path, backup_path, encrypted)
        safety = backup(store_path, now=now) if store_path.is_file() else None
        tmp_path = store_path.parent / f".{store_path.name}.restore-{secrets.token_hex(4)}.tmp"
        try:
            tmp_path.write_bytes(contents)
            _replace_into_place(tmp_path, store_path)
        finally:
            tmp_path.unlink(missing_ok=True)
    return count, safety


def fix_store(
    store_path: Path, now: datetime | None = None
) -> tuple[list[str], list[tuple[int, str]], Path | None]:
    """Fix the store problems `doctor --fix` can repair safely.

    Returns ``(fixes, remaining, backup_path)``: ``fixes`` is one
    human-readable message per repair, ``remaining`` is a list of
    ``(line_number, reason)`` for lines that cannot be fixed safely, and
    ``backup_path`` is the backup taken before rewriting (None when
    nothing was changed, so no backup is created either).

    Repaired: a missing trailing newline at end of file; duplicate note
    ids (the first keeps its id, the rest are re-assigned fresh ids that
    collide with no existing or newly assigned id); a ``timestamp`` or
    ``recorded_at`` that is present but does not parse, replaced with a
    fallback that preserves file order -- the previous valid timestamp
    plus one second (the midpoint when that would reach the next valid
    one), else the next valid timestamp minus one second, else ``now``
    plus one second per successive bad note. A record without a
    timestamp key at all is left alone.

    Unfixable lines (invalid JSON, not an object, missing id, or
    missing/non-string text) are reported in ``remaining`` and
    preserved byte-for-byte, as are blank lines. Future-dated and
    empty-text notes are warnings, not errors (see doctor_report):
    re-dating or deleting them would lose data, so they are left
    unchanged for the caller to report. A missing store needs no fix;
    an encrypted store raises EncryptedStoreError.
    """
    if not store_path.exists():
        return [], [], None
    if is_encrypted(store_path):
        raise EncryptedStoreError("store is encrypted; a passphrase is required")
    raw_lines = store_path.read_text(encoding="utf-8").splitlines(keepends=True)

    records: list[dict | None] = []
    remaining: list[tuple[int, str]] = []
    for lineno, raw_line in enumerate(raw_lines, start=1):
        if not raw_line.strip():
            records.append(None)
            continue
        try:
            obj = json.loads(raw_line)
        except json.JSONDecodeError:
            records.append(None)
            remaining.append((lineno, "not valid JSON"))
            continue
        if not isinstance(obj, dict):
            records.append(None)
            remaining.append((lineno, "not a JSON object"))
            continue
        missing = []
        if not isinstance(obj.get("id"), str) or not obj["id"].strip():
            missing.append("missing id")
        if not isinstance(obj.get("text"), str):
            missing.append("missing text")
        if missing:
            records.append(None)
            remaining.append((lineno, ", ".join(missing)))
            continue
        records.append(obj)

    base_now = now or datetime.now(timezone.utc)
    fallback_count = 0
    # Effective timestamp per line, for file-order fallbacks: the
    # record's parseable timestamp (else recorded_at), updated as bad
    # timestamps are fixed so later notes order after them.
    effective: list[datetime | None] = []
    for record in records:
        if record is None:
            effective.append(None)
        else:
            effective.append(
                _parse_timestamp(record.get("timestamp"))
                or _parse_timestamp(record.get("recorded_at"))
            )

    def fallback_value(prev: datetime | None, nxt: datetime | None) -> datetime:
        nonlocal fallback_count
        if prev is not None:
            candidate = prev + timedelta(seconds=1)
            if nxt is not None and candidate >= nxt:
                candidate = prev + (nxt - prev) / 2
                if candidate <= prev:
                    candidate = nxt - timedelta(seconds=1)
            return candidate
        if nxt is not None:
            return nxt - timedelta(seconds=1)
        fallback_count += 1
        return base_now + timedelta(seconds=fallback_count)

    fixes: list[str] = []
    changed: set[int] = set()
    used_ids = {r["id"] for r in records if r is not None}
    kept_ids: set[str] = set()
    for index, record in enumerate(records):
        if record is None:
            continue
        lineno = index + 1
        if record["id"] in kept_ids:
            new_id = _new_id()
            while new_id in used_ids:
                new_id = _new_id()
            old_id = record["id"]
            record["id"] = new_id
            used_ids.add(new_id)
            kept_ids.add(new_id)
            fixes.append(
                f"duplicate id {old_id} on line {lineno} "
                f"(kept first occurrence, reassigned to {new_id})"
            )
            changed.add(index)
        else:
            kept_ids.add(record["id"])
        bad_fields = [
            field
            for field in ("timestamp", "recorded_at")
            if field in record and _parse_timestamp(record[field]) is None
        ]
        if bad_fields:
            # One fallback per bad note, anchored on the nearest valid
            # timestamps around it. A bad `recorded_at` orders after the
            # note's own valid `timestamp`; a bad `timestamp` orders
            # before the note's own valid `recorded_at`.
            prev_record = next((t for t in reversed(effective[:index]) if t is not None), None)
            next_record = next((t for t in effective[index + 1 :] if t is not None), None)
            if bad_fields == ["recorded_at"]:
                prev = _parse_timestamp(record.get("timestamp")) or prev_record
                nxt = next_record
            else:
                prev = prev_record
                nxt = _parse_timestamp(record.get("recorded_at")) or next_record
            fallback = fallback_value(prev, nxt)
            fallback_iso = fallback.isoformat()
            for field in bad_fields:
                record[field] = fallback_iso
                fixes.append(f"unparseable {field} on line {lineno} (replaced with {fallback_iso})")
            changed.add(index)
            effective[index] = _parse_timestamp(record.get("timestamp")) or _parse_timestamp(
                record.get("recorded_at")
            )

    newline_fix = False
    if raw_lines and not raw_lines[-1].endswith("\n") and records[-1] is not None:
        newline_fix = True
        fixes.append("missing trailing newline")

    if not fixes:
        return [], remaining, None
    with locking_mod.acquire(store_path):
        backup_path = backup(store_path, now=now)
        outputs = list(raw_lines)
        for index in changed:
            outputs[index] = json.dumps(records[index], ensure_ascii=False) + "\n"
        if newline_fix and len(raw_lines) - 1 not in changed:
            outputs[-1] = raw_lines[-1] + "\n"
        store_path.write_text("".join(outputs), encoding="utf-8", newline="\n")
    return fixes, remaining, backup_path
