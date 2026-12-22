"""Point-in-time decision lookup.

`resolve` answers "what did we know on this date, for this app, at that
time?" using the decision fields a note may carry:

- `recorded_at`: when the evidence was actually received (set by the store,
  never backdated). Only evidence with `recorded_at <= as_of` counts.
- `effective_from`: when the decision takes effect.
- `valid_until`: optional end date; the decision applies while `at` is
  before it.
- `policy_key`: which decision this note is about, e.g. `login.rate_limit`.
- `scope`: which app the decision applies to, e.g. `mobile`, `web`, or
  `all` (applies everywhere).
- `supersedes`: id of the note this decision replaces.

Plain notes without a `policy_key` are ignored here but still work with
`recall`. The decision value is the note text.

`find_conflicts` does the same matching proactively: it lists pairs of
notes for one `policy_key` whose scopes and effective windows overlap
but whose texts differ, ignoring notes superseded by another note.
"""

from datetime import datetime, timezone


def _parse_moment(value):
    """Parse an ISO 8601 datetime or a YYYY-MM-DD date (midnight UTC)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            moment = datetime.fromisoformat(text + "T00:00:00")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _record_moment(record, field, fallback_field=None):
    """Moment stored under `field`, or under `fallback_field` when missing.

    Only `recorded_at` falls back to `timestamp` (old notes predate the
    field). Other fields have no fallback: a missing `valid_until` means
    the decision never expires.
    """
    raw = record.get(field)
    if raw is None and fallback_field is not None:
        raw = record.get(fallback_field)
    if raw is None:
        return None
    try:
        return _parse_moment(raw)
    except ValueError:
        return None


def _supersedes_ids(record):
    """Ids one record supersedes (the field may be a str or a list)."""
    raw = record.get("supersedes")
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(item).strip().lower() for item in raw if str(item).strip()]
    return [str(raw).strip().lower()]


def _label(value):
    text = str(value)
    return text if text.isprintable() else repr(text)


def resolve(records, policy_key, at=None, scope="all", as_of=None, *, explanation=None):
    """Resolve one decision at a point in time.

    Returns a dict with status `resolved`, `ambiguous`, or
    `insufficient_evidence`. `at` and `as_of` default to now; a missing
    scope means the universal (`all`) decisions only. An optional
    `explanation` list receives lines from this same decision path; notes
    outside the policy or knowledge cutoff are not considered.
    """
    now = datetime.now(timezone.utc)
    at = _parse_moment(at) if at is not None else now
    as_of = _parse_moment(as_of) if as_of is not None else now
    scope = (scope or "all").strip().lower()

    def skip(record, reason):
        if explanation is not None:
            explanation.append(f"Skipped {_label(record.get('id', ''))}: {reason}")

    applicable = []
    for record in records:
        if record.get("policy_key") != policy_key:
            continue
        recorded_at = _record_moment(record, "recorded_at", "timestamp")
        if recorded_at is None or recorded_at > as_of:
            continue
        note_scope = str(record.get("scope") or "all").strip().lower()
        if note_scope != scope and note_scope != "all":
            if explanation is not None:
                skip(record, f"scope {_label(note_scope)} does not match {_label(scope)}")
            continue
        effective_from = _record_moment(record, "effective_from") or recorded_at
        if effective_from > at:
            if explanation is not None:
                skip(record, f"not yet effective ({effective_from.isoformat()})")
            continue
        valid_until = _record_moment(record, "valid_until")
        if valid_until is not None and at >= valid_until:
            if explanation is not None:
                skip(record, f"expired ({valid_until.isoformat()})")
            continue
        applicable.append((effective_from, recorded_at, record))

    # A note superseded by another applicable note no longer applies.
    # `supersedes` may name one id or a list of ids (conflict.py).
    superseded_by = {}
    for _, _, record in applicable:
        for target in _supersedes_ids(record):
            superseded_by.setdefault(target, record)
    active = []
    for item in applicable:
        record = item[2]
        successor = superseded_by.get(str(record.get("id", "")).strip().lower())
        if successor is not None:
            if explanation is not None:
                skip(record, f"superseded by {_label(successor.get('id', ''))}")
        else:
            active.append(item)

    base = {
        "policy_key": policy_key,
        "scope": scope,
        "at": at.isoformat(),
        "as_of": as_of.isoformat(),
    }
    if not active:
        if explanation is not None:
            explanation.insert(0, "Insufficient evidence: no applicable notes.")
        return {**base, "status": "insufficient_evidence"}

    latest_effective = max(item[0] for item in active)
    newest = []
    for item in active:
        if item[0] == latest_effective:
            newest.append(item)
        else:
            skip(item[2], "older effective date")
    values = {item[2].get("text", "") for item in newest}
    if len(values) > 1:
        if explanation is not None:
            explanation.insert(0, "Ambiguous: latest applicable notes disagree.")
            for _, _, record in newest:
                explanation.append(
                    f"Considered {_label(record.get('id', ''))}: tied at the latest effective date"
                )
        return {
            **base,
            "status": "ambiguous",
            "candidates": [item[2] for item in newest],
        }
    chosen = max(newest, key=lambda item: item[1])
    _, _, winner = chosen
    if explanation is not None:
        for item in newest:
            if item is not chosen:
                reason = (
                    "same value; another note was recorded later"
                    if item[1] < chosen[1]
                    else "same value and recording time; first listed note wins"
                )
                skip(item[2], reason)
        winner_scope = str(winner.get("scope") or "all").strip().lower()
        explanation.insert(
            0,
            f"Chose {_label(winner.get('id', ''))} (effective {latest_effective.isoformat()}, "
            f"scope {_label(winner_scope)}): {winner.get('text', '')!r}",
        )
    return {
        **base,
        "status": "resolved",
        "value": winner.get("text", ""),
        "source_id": winner.get("id", ""),
    }


def _decision_window(record):
    """Effective window of a decision note as (start, end) moments.

    The window starts at `effective_from` (or `recorded_at` when missing)
    and ends at `valid_until`, or never when that is missing. Returns None
    when the note has no usable start, or when its window is empty.
    """
    start = _record_moment(record, "effective_from")
    if start is None:
        start = _record_moment(record, "recorded_at", "timestamp")
    if start is None:
        return None
    end = _record_moment(record, "valid_until")
    if end is not None and end <= start:
        return None
    return (start, end)


def _scopes_overlap(first, second):
    """True when two decision scopes can apply to the same app.

    Scopes match when they are equal, or when either is the universal
    scope `all`, which applies everywhere (same rule as `resolve`).
    """
    return first == second or first == "all" or second == "all"


def _common_scope(first, second):
    """The scope both notes apply to: the narrower one, or `all`."""
    if first == second:
        return first
    return second if first == "all" else first


def find_conflicts(records, policy_key, scope="all"):
    """Find pairs of decision notes that contradict each other.

    Two notes conflict when they share a `policy_key`, their scopes can
    apply to the same app, their effective windows overlap, and their
    texts differ. Notes superseded by another note are ignored, and so
    are plain notes without a `policy_key`.

    `scope` narrows the check to one app (default `all` checks every
    scope): only notes whose scope is that app or `all` are considered.

    Returns a list of conflict dicts, each with the shared `policy_key`,
    the common `scope`, the `source_ids` of both notes, the two full
    `notes`, and the overlapping window (`overlap_from`, `overlap_until`,
    where a missing `overlap_until` means the overlap never ends).
    Pairs are ordered by effective start, then note id, so output is
    deterministic.
    """
    scope = (scope or "all").strip().lower()

    superseded_ids = {target for r in records for target in _supersedes_ids(r)}
    candidates = []
    for record in records:
        if record.get("policy_key") != policy_key:
            continue
        if str(record.get("id", "")).strip().lower() in superseded_ids:
            continue
        note_scope = str(record.get("scope") or "all").strip().lower()
        if scope != "all" and note_scope != scope and note_scope != "all":
            continue
        window = _decision_window(record)
        if window is None:
            continue
        recorded_at = _record_moment(record, "recorded_at", "timestamp")
        candidates.append((window[0], recorded_at, record, window, note_scope))
    candidates.sort(key=lambda item: (item[0], item[1] or item[0], str(item[2].get("id", ""))))

    conflicts = []
    for i, (start_a, _, record_a, window_a, scope_a) in enumerate(candidates):
        for start_b, _, record_b, window_b, scope_b in candidates[i + 1 :]:
            if not _scopes_overlap(scope_a, scope_b):
                continue
            if record_a.get("text", "") == record_b.get("text", ""):
                continue
            end_a, end_b = window_a[1], window_b[1]
            if end_a is not None and start_b >= end_a:
                continue
            if end_b is not None and start_a >= end_b:
                continue
            overlap_from = max(start_a, start_b)
            ends = [end for end in (end_a, end_b) if end is not None]
            overlap_until = min(ends) if ends else None
            conflicts.append(
                {
                    "policy_key": policy_key,
                    "scope": _common_scope(scope_a, scope_b),
                    "source_ids": [record_a.get("id", ""), record_b.get("id", "")],
                    "notes": [record_a, record_b],
                    "overlap_from": overlap_from.isoformat(),
                    "overlap_until": overlap_until.isoformat() if overlap_until else None,
                }
            )
    return conflicts
