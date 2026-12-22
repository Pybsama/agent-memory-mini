"""MCP server: expose the store as Model Context Protocol tools over stdio.

Stdlib only. The server speaks JSON-RPC 2.0 with newline-delimited
messages, as MCP stdio transports do: one JSON object per line on stdin,
one JSON response per line on stdout. Nothing else is written to stdout,
so a client can parse every line as a response.

Tools: remember, recall, search, resolve, list, summary, count, tags.
Each tool mirrors the matching CLI command and returns the same JSON
the CLI prints.

Resources: memory://notes, memory://sessions and memory://tags return
the same JSON as the matching CLI views, and memory://note/<id> returns
one note. The handoff prompt returns the same markdown brief as
`export --format handoff`, optionally narrowed to one session.

An encrypted store works over MCP only when the passphrase is available
without prompting: set AGENT_MEMORY_PASSPHRASE before starting the server.
Stdio is the protocol channel, so the server can never prompt for it; a
tool call on a locked store returns an error instead.
"""

import json
import sys
from contextlib import suppress
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TextIO
from urllib.parse import unquote

from . import __version__
from . import conflict as conflict_mod
from . import crypto as crypto_mod
from . import gitsync as gitsync_mod
from . import handoff as handoff_mod
from . import resolve as resolve_mod
from . import search as search_mod
from . import store as store_mod
from . import summary as summary_mod

PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "agent-memory-mini"


class ToolError(ValueError):
    """An argument error, reported back as a failed tool result."""


class ResourceNotFoundError(ValueError):
    """An unknown resource URI, reported with the MCP -32002 code."""


def _as_str(value, flag):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolError(f"{flag} must be a string, got {value!r}")
    return value


def _as_bool(value, flag):
    if not isinstance(value, bool):
        raise ToolError(f"{flag} must be a boolean, got {value!r}")
    return value


def _as_int(value, flag):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"{flag} must be an integer, got {value!r}")
    if value < 1:
        raise ToolError(f"{flag} must be a positive integer")
    return value


def _as_tags(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [t.strip() for t in value.split(",") if t.strip()]
    if isinstance(value, list) and all(isinstance(t, str) for t in value):
        return [t.strip() for t in value if t.strip()]
    raise ToolError("tags must be a list of strings or a comma-separated string")


def _parse_day(value, flag):
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise ToolError(f"{flag} must be a YYYY-MM-DD date, got {value!r}") from None


def _parse_moment(value, flag):
    try:
        moment = resolve_mod._parse_moment(value)
    except ValueError:
        raise ToolError(
            f"{flag} must be an ISO 8601 datetime or YYYY-MM-DD date, got {value!r}"
        ) from None
    return moment.isoformat()


def _parse_timestamp(value, flag):
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        raise ToolError(f"{flag} must be an ISO 8601 timestamp, got {value!r}") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat()


def _apply_filters(records, args):
    session = _as_str(args.get("session"), "--session")
    if session is not None:
        records = [r for r in records if r.get("session") == session]
    tag = _as_str(args.get("tag"), "--tag")
    if tag is not None:
        tag = tag.strip().lower()
        records = [r for r in records if tag in {t.lower() for t in r.get("tags", [])}]
    if args.get("tags") is not None:
        records = summary_mod.filter_by_tags(records, ",".join(_as_tags(args.get("tags"))))
    return records


def _tool_remember(store_path, args, passphrase=None):
    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ToolError("remember requires text")
    session = _as_str(args.get("session"), "--session") or "default"
    timestamp = None
    if args.get("date") is not None:
        timestamp = _parse_timestamp(args["date"], "--date")
    policy_key = _as_str(args.get("policy_key"), "--policy-key")
    scope = _as_str(args.get("scope"), "--scope")
    effective_from = None
    if args.get("effective_from") is not None:
        effective_from = _parse_moment(args["effective_from"], "--effective-from")
    valid_until = None
    if args.get("valid_until") is not None:
        valid_until = _parse_moment(args["valid_until"], "--valid-until")
    raw_supersedes = args.get("supersedes")
    if isinstance(raw_supersedes, str):
        raw_supersedes = [raw_supersedes]
    elif raw_supersedes is not None and not isinstance(raw_supersedes, list):
        raise ToolError(f"--supersedes must be a string or list, got {raw_supersedes!r}")
    decision = any([policy_key, scope, effective_from, valid_until])
    if decision and not policy_key:
        raise ToolError("--scope, --effective-from and --valid-until need --policy-key")
    supersedes = []
    for raw_item in raw_supersedes or []:
        item = _as_str(raw_item, "--supersedes")
        target = store_mod.find(store_path, item, passphrase=passphrase)
        if target is None:
            raise ToolError(f"no unique note with id {item!r}")
        if target["id"] not in supersedes:
            supersedes.append(target["id"])
    try:
        record = store_mod.append(
            store_path,
            text,
            tags=_as_tags(args.get("tags")),
            session=session,
            timestamp=timestamp,
            policy_key=policy_key,
            scope=scope,
            effective_from=effective_from,
            valid_until=valid_until,
            supersedes=supersedes,
            passphrase=passphrase,
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    with suppress(gitsync_mod.GitError):
        # the note is saved; the commit can be made by the next write or sync
        gitsync_mod.commit_store(store_path, f"remember {record['id']}")
    return record


def _tool_recall(store_path, args, passphrase=None):
    query = args.get("query")
    if not isinstance(query, str):
        raise ToolError("recall requires a query string")
    limit = _as_int(args.get("limit", 5), "--limit")
    days = args.get("days")
    if days is not None:
        days = _as_int(days, "--days")
    after = None
    if args.get("after") is not None:
        after = _parse_day(args["after"], "--after")
    before = None
    if args.get("before") is not None:
        before = _parse_day(args["before"], "--before")
    sort = args.get("sort", "score")
    if sort not in ("score", "relevance", "recency"):
        raise ToolError("--sort must be 'score', 'relevance' or 'recency'")
    exact = _as_bool(args.get("exact", False), "--exact")
    semantic = _as_bool(args.get("semantic", False), "--semantic")
    if exact and semantic:
        raise ToolError("--semantic cannot be combined with --exact")
    include_superseded = _as_bool(args.get("include_superseded", False), "--include-superseded")
    records = store_mod.load_all(store_path, passphrase=passphrase)
    if not include_superseded:
        records = conflict_mod.active_records(records)
    records = _apply_filters(records, args)
    if days is not None:
        records = summary_mod.recent_records(records, days)
    records = summary_mod.filter_by_date(records, after, before)
    return search_mod.recall(
        records,
        query,
        limit=limit,
        sort=sort,
        exact=exact,
        semantic=semantic,
        include_superseded=include_superseded,
    )


def _filter_session_tag(records, args):
    session = _as_str(args.get("session"), "--session")
    if session is not None:
        records = [r for r in records if r.get("session") == session]
    tag = _as_str(args.get("tag"), "--tag")
    if tag is not None:
        tag = tag.strip().lower()
        records = [r for r in records if tag in {t.lower() for t in r.get("tags", [])}]
    return records


def _tool_search(store_path, args, passphrase=None):
    query = args.get("query")
    if not isinstance(query, str):
        raise ToolError("search requires a query string")
    if not query.strip():
        raise ToolError("search query must not be empty")
    limit = _as_int(args.get("limit", 10), "--limit")
    days = args.get("days")
    if days is not None:
        days = _as_int(days, "--days")
    after = None
    if args.get("after") is not None:
        after = _parse_day(args["after"], "--after")
    before = None
    if args.get("before") is not None:
        before = _parse_day(args["before"], "--before")
    records = _filter_session_tag(store_mod.load_all(store_path, passphrase=passphrase), args)
    if days is not None:
        records = summary_mod.recent_records(records, days)
    records = summary_mod.filter_by_date(records, after, before)
    return search_mod.search_text(records, query, limit=limit)


def _tool_list(store_path, args, passphrase=None):
    limit = _as_int(args.get("limit", 10), "--limit")
    days = args.get("days")
    if days is not None:
        days = _as_int(days, "--days")
    after = None
    if args.get("after") is not None:
        after = _parse_day(args["after"], "--after")
    before = None
    if args.get("before") is not None:
        before = _parse_day(args["before"], "--before")
    reverse = _as_bool(args.get("reverse", False), "--reverse")
    records = _apply_filters(store_mod.load_all(store_path, passphrase=passphrase), args)
    if days is not None:
        records = summary_mod.recent_records(records, days)
    records = summary_mod.filter_by_date(records, after, before)
    selected = records[-limit:]
    return selected if reverse else selected[::-1]


def _tool_summary(store_path, args, passphrase=None):
    days = _as_int(args.get("days", 7), "--days")
    top = args.get("top")
    if top is not None:
        top = _as_int(top, "--top")
    records = store_mod.load_all(store_path, passphrase=passphrase)
    session = _as_str(args.get("session"), "--session")
    if session is not None:
        records = [r for r in records if r.get("session") == session]
    return summary_mod.summarise(records, days=days, top=top)


def _tool_count(store_path, args, passphrase=None):
    days = args.get("days")
    if days is not None:
        days = _as_int(days, "--days")
    records = _filter_session_tag(store_mod.load_all(store_path, passphrase=passphrase), args)
    if days is not None:
        records = summary_mod.recent_records(records, days)
    return {"count": len(records)}


def _tool_tags(store_path, args, passphrase=None):
    sort = args.get("sort")
    if sort is not None and sort not in ("count", "name"):
        raise ToolError("--sort must be 'count' or 'name'")
    session = _as_str(args.get("session"), "--session")
    records = store_mod.load_all(store_path, passphrase=passphrase)
    if session is not None:
        records = [r for r in records if r.get("session") == session]
    counts = summary_mod.count_tags(records)
    if sort == "count":
        counts = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    elif sort == "name":
        counts = dict(sorted(counts.items(), key=lambda item: item[0]))
    return counts


def _tool_resolve(store_path, args, passphrase=None):
    policy_key = args.get("policy_key")
    if not isinstance(policy_key, str) or not policy_key.strip():
        raise ToolError("resolve requires a policy_key string")
    at = None
    if args.get("at") is not None:
        at = _parse_moment(args["at"], "--at")
    as_of = None
    if args.get("as_of") is not None:
        as_of = _parse_moment(args["as_of"], "--as-of")
    scope = _as_str(args.get("scope"), "--scope") or "all"
    records = store_mod.load_all(store_path, passphrase=passphrase)
    return resolve_mod.resolve(records, policy_key, at=at, scope=scope, as_of=as_of)


TOOLS = [
    {
        "name": "remember",
        "description": "Save a note to the memory store.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "The note text."},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": 'Tags, e.g. ["bug", "auth"].',
                },
                "session": {"type": "string", "description": "Session name (default: default)."},
                "date": {
                    "type": "string",
                    "description": "Backdate the note, ISO 8601 timestamp.",
                },
                "policy_key": {
                    "type": "string",
                    "description": "Mark the note as a decision, e.g. login.rate_limit.",
                },
                "scope": {
                    "type": "string",
                    "description": "Which app the decision applies to, e.g. mobile, web, all.",
                },
                "effective_from": {
                    "type": "string",
                    "description": "When the decision takes effect, ISO 8601 datetime or date.",
                },
                "valid_until": {
                    "type": "string",
                    "description": "When the decision stops applying, ISO 8601 datetime or date.",
                },
                "supersedes": {
                    "type": ["string", "array"],
                    "items": {"type": "string"},
                    "description": (
                        "ID or unique prefix of the outdated note(s) this note "
                        "replaces; replaced notes are excluded from recall by default."
                    ),
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "recall",
        "description": "Search notes by keyword or exact phrase.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keyword query."},
                "limit": {"type": "integer", "description": "Max notes to return (default: 5)."},
                "session": {"type": "string", "description": "Only search notes in this session."},
                "tag": {"type": "string", "description": "Only search notes having this tag."},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only search notes having all of these tags.",
                },
                "days": {
                    "type": "integer",
                    "description": "Only search notes from the last N days.",
                },
                "after": {
                    "type": "string",
                    "description": "Only search notes on or after YYYY-MM-DD.",
                },
                "before": {
                    "type": "string",
                    "description": "Only search notes on or before YYYY-MM-DD.",
                },
                "sort": {
                    "type": "string",
                    "enum": ["score", "relevance", "recency"],
                    "description": (
                        "Order by BM25 relevance score (default; "
                        "'relevance' is an alias) or recency."
                    ),
                },
                "exact": {
                    "type": "boolean",
                    "description": "Match the query as a phrase in note text only.",
                },
                "semantic": {
                    "type": "boolean",
                    "description": (
                        "Rank by TF-IDF cosine similarity over stemmed terms instead of BM25 "
                        "(cannot be combined with exact)."
                    ),
                },
                "include_superseded": {
                    "type": "boolean",
                    "description": "Also return outdated superseded notes (excluded by default).",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "search",
        "description": "Search note text, best match first (same ranking as the CLI).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Words to search for in note text, ignoring case.",
                },
                "limit": {"type": "integer", "description": "Max notes to return (default: 10)."},
                "session": {"type": "string", "description": "Only search notes in this session."},
                "tag": {"type": "string", "description": "Only search notes having this tag."},
                "days": {
                    "type": "integer",
                    "description": "Only search notes from the last N days.",
                },
                "after": {
                    "type": "string",
                    "description": "Only search notes on or after YYYY-MM-DD.",
                },
                "before": {
                    "type": "string",
                    "description": "Only search notes on or before YYYY-MM-DD.",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "resolve",
        "description": "Look up one decision at a point in time.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "policy_key": {
                    "type": "string",
                    "description": "Decision to look up, e.g. login.rate_limit.",
                },
                "at": {
                    "type": "string",
                    "description": "Time the question is about, ISO 8601 datetime or date.",
                },
                "scope": {
                    "type": "string",
                    "description": "Which app the question is about (default: all).",
                },
                "as_of": {
                    "type": "string",
                    "description": "Knowledge cutoff: only evidence recorded by this time counts.",
                },
            },
            "required": ["policy_key"],
        },
    },
    {
        "name": "list",
        "description": "List newest notes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Max notes to return (default: 10)."},
                "session": {"type": "string", "description": "Only list notes in this session."},
                "tag": {"type": "string", "description": "Only list notes having this tag."},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only list notes having all of these tags.",
                },
                "days": {
                    "type": "integer",
                    "description": "Only list notes from the last N days.",
                },
                "after": {
                    "type": "string",
                    "description": "Only list notes on or after YYYY-MM-DD.",
                },
                "before": {
                    "type": "string",
                    "description": "Only list notes on or before YYYY-MM-DD.",
                },
                "reverse": {
                    "type": "boolean",
                    "description": "Show the selected notes oldest first.",
                },
            },
        },
    },
    {
        "name": "summary",
        "description": "Counts by tag and session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "description": "Count notes from the last N days (default: 7).",
                },
                "session": {"type": "string", "description": "Only count notes in this session."},
                "top": {
                    "type": "integer",
                    "description": "Limit by_tag and by_session to the top N entries.",
                },
            },
        },
    },
    {
        "name": "count",
        "description": "Count notes, optionally filtered by session, tag or age.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string", "description": "Only count notes in this session."},
                "tag": {"type": "string", "description": "Only count notes having this tag."},
                "days": {
                    "type": "integer",
                    "description": "Only count notes from the last N days.",
                },
            },
        },
    },
    {
        "name": "tags",
        "description": "List tags and their note counts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {
                    "type": "string",
                    "description": "Only count tags on notes in this session.",
                },
                "sort": {
                    "type": "string",
                    "enum": ["count", "name"],
                    "description": "Order tags by count (highest first) or name.",
                },
            },
        },
    },
]


RESOURCES = [
    {
        "uri": "memory://notes",
        "name": "notes",
        "description": "All notes in the memory store, as a JSON array.",
        "mimeType": "application/json",
    },
    {
        "uri": "memory://sessions",
        "name": "sessions",
        "description": "Note counts by session, as a JSON object.",
        "mimeType": "application/json",
    },
    {
        "uri": "memory://tags",
        "name": "tags",
        "description": "Note counts by tag, as a JSON object.",
        "mimeType": "application/json",
    },
]

RESOURCE_TEMPLATES = [
    {
        "uriTemplate": "memory://note/{id}",
        "name": "note",
        "description": "One note by id or unique id prefix, as a JSON object.",
        "mimeType": "application/json",
    }
]

PROMPTS = [
    {
        "name": "handoff",
        "description": (
            "Markdown handoff brief for the next agent session, the same "
            "brief as export --format handoff (last 7 days)."
        ),
        "arguments": [
            {
                "name": "session",
                "description": "Only include notes from this session.",
                "required": False,
            }
        ],
    }
]


def _load_records(store_path, passphrase=None):
    if store_path is None:
        return []
    return store_mod.load_all(store_path, passphrase=passphrase)


def _list_resources(store_path, passphrase=None):
    resources = [dict(resource) for resource in RESOURCES]
    for record in _load_records(store_path, passphrase):
        note_id = str(record.get("id", ""))
        if not note_id:
            continue
        text = " ".join(str(record.get("text", "")).split())
        resources.append(
            {
                "uri": f"memory://note/{note_id}",
                "name": f"note {note_id}",
                "description": text[:80] or "One note from the memory store.",
                "mimeType": "application/json",
            }
        )
    return resources


def _resource_contents(uri, payload):
    return [
        {
            "uri": uri,
            "mimeType": "application/json",
            "text": json.dumps(payload, ensure_ascii=False),
        }
    ]


def _read_resource(store_path, uri, passphrase=None):
    if not isinstance(uri, str) or not uri.strip():
        raise ToolError("resources/read requires a uri string")
    uri = uri.strip()
    if uri == "memory://notes":
        return _resource_contents(uri, _load_records(store_path, passphrase))
    if uri == "memory://sessions":
        records = _load_records(store_path, passphrase)
        return _resource_contents(uri, summary_mod.count_sessions(records))
    if uri == "memory://tags":
        records = _load_records(store_path, passphrase)
        return _resource_contents(uri, summary_mod.count_tags(records))
    prefix = "memory://note/"
    if uri.startswith(prefix):
        note_id = unquote(uri[len(prefix) :]).strip()
        record = None
        if note_id and "/" not in note_id and store_path is not None:
            record = store_mod.find(store_path, note_id, passphrase=passphrase)
        if record is None:
            raise ResourceNotFoundError(f"unknown note {note_id!r}")
        return _resource_contents(uri, record)
    raise ResourceNotFoundError(f"unknown resource {uri!r}")


def _get_prompt(store_path, params, passphrase=None):
    name = params.get("name")
    if name != "handoff":
        raise ToolError(f"unknown prompt {name!r}")
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise ToolError("prompt arguments must be an object")
    unknown = sorted(set(arguments) - {"session"})
    if unknown:
        raise ToolError(f"unknown handoff argument {unknown[0]!r}")
    session = _as_str(arguments.get("session"), "session")
    if session is not None and not session.strip():
        raise ToolError("session must be a non-empty string")
    records = _load_records(store_path, passphrase)
    if session is not None:
        records = [r for r in records if r.get("session") == session]
    text = handoff_mod.render_handoff(records, days=7)
    return {
        "description": PROMPTS[0]["description"],
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }


_HANDLERS = {
    "remember": _tool_remember,
    "recall": _tool_recall,
    "search": _tool_search,
    "resolve": _tool_resolve,
    "list": _tool_list,
    "summary": _tool_summary,
    "count": _tool_count,
    "tags": _tool_tags,
}


def _result(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _params(request):
    params = request.get("params")
    return params if isinstance(params, dict) else {}


def _handle(store_path, request, passphrase=None):
    """Handle one decoded JSON-RPC message. Returns a response dict or None."""
    if not isinstance(request, dict):
        return _error(None, -32600, "Invalid Request")
    method = request.get("method")
    if not isinstance(method, str):
        return _error(request.get("id"), -32600, "Invalid Request")
    request_id = request.get("id")
    if method == "initialize":
        version = _params(request).get("protocolVersion")
        if version not in PROTOCOL_VERSIONS:
            version = PROTOCOL_VERSION
        return _result(
            request_id,
            {
                "protocolVersion": version,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": SERVER_NAME, "version": __version__},
            },
        )
    if method.startswith("notifications/") or "id" not in request:
        return None
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": TOOLS})
    if method == "tools/call":
        params = _params(request)
        name = params.get("name")
        handler = _HANDLERS.get(name) if isinstance(name, str) else None
        if handler is None:
            return _error(request_id, -32602, f"unknown tool {name!r}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error(request_id, -32602, "tool arguments must be an object")
        try:
            result = handler(store_path, arguments, passphrase)
        except ToolError as exc:
            return _result(
                request_id,
                {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            )
        except (store_mod.EncryptedStoreError, crypto_mod.DecryptionError) as exc:
            return _result(
                request_id,
                {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            )
        return _result(
            request_id,
            {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "isError": False,
            },
        )
    if method in (
        "resources/list",
        "resources/templates/list",
        "resources/read",
        "prompts/list",
        "prompts/get",
    ):
        params = _params(request)
        try:
            if method == "resources/list":
                result = {"resources": _list_resources(store_path, passphrase)}
            elif method == "resources/templates/list":
                result = {"resourceTemplates": RESOURCE_TEMPLATES}
            elif method == "resources/read":
                result = {"contents": _read_resource(store_path, params.get("uri"), passphrase)}
            elif method == "prompts/list":
                result = {"prompts": PROMPTS}
            else:
                result = _get_prompt(store_path, params, passphrase)
        except ResourceNotFoundError as exc:
            return _error(request_id, -32002, str(exc))
        except ToolError as exc:
            return _error(request_id, -32602, str(exc))
        except (store_mod.EncryptedStoreError, crypto_mod.DecryptionError) as exc:
            return _error(request_id, -32000, str(exc))
        return _result(request_id, result)
    return _error(request_id, -32601, f"Method not found: {method}")


def _write(out_stream, response) -> None:
    out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
    out_stream.flush()


def serve(
    store_path: Path,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    passphrase: str | None = None,
) -> int:
    """Serve MCP over stdio until EOF. Returns 0.

    `passphrase` unlocks an encrypted store; without it, tool calls on an
    encrypted store fail with an error instead of prompting.
    """
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            _write(out_stream, _error(None, -32700, "Parse error"))
            continue
        response = _handle(store_path, request, passphrase)
        if response is not None:
            _write(out_stream, response)
    return 0
