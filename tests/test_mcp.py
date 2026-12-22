"""MCP server tests: a minimal client speaks JSON-RPC over stdio."""

import json
import subprocess
import sys

import pytest

from agent_memory import __version__
from agent_memory import mcp as mcp_mod
from agent_memory import store as store_mod


class McpClient:
    """A minimal MCP client driving the server subprocess over stdio."""

    def __init__(self, tmp_path):
        self.store = tmp_path / "memory.jsonl"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "agent_memory", "--store", str(self.store), "mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=".",
        )
        self._next_id = 1

    def send_raw(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def send(self, message):
        self.send_raw(json.dumps(message))

    def read(self):
        line = self.proc.stdout.readline()
        assert line, "server closed stdout without a response"
        return json.loads(line)

    def request(self, method, params=None):
        request_id = self._next_id
        self._next_id += 1
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)
        response = self.read()
        assert response["id"] == request_id
        return response

    def notify(self, method, params=None):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)

    def initialize(self, version="2025-06-18"):
        return self.request(
            "initialize",
            {
                "protocolVersion": version,
                "capabilities": {},
                "clientInfo": {"name": "test-client", "version": "0"},
            },
        )

    def call_tool(self, name, arguments):
        response = self.request("tools/call", {"name": name, "arguments": arguments})
        assert "error" not in response, response
        return response["result"]

    def tool_text(self, name, arguments):
        result = self.call_tool(name, arguments)
        assert result["isError"] is False, result
        assert len(result["content"]) == 1
        assert result["content"][0]["type"] == "text"
        return json.loads(result["content"][0]["text"])

    def close(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        assert self.proc.returncode == 0


@pytest.fixture
def client(tmp_path):
    client = McpClient(tmp_path)
    yield client
    client.close()


def test_mcp_initialize(client):
    response = client.initialize()
    assert "error" not in response
    result = response["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert "tools" in result["capabilities"]
    assert "resources" in result["capabilities"]
    assert "prompts" in result["capabilities"]
    assert result["serverInfo"]["name"] == "agent-memory-mini"
    assert result["serverInfo"]["version"] == __version__


def test_mcp_initialize_unknown_version_falls_back(client):
    response = client.initialize(version="1900-01-01")
    assert response["result"]["protocolVersion"] == "2025-06-18"


def test_mcp_ping(client):
    client.initialize()
    response = client.request("ping")
    assert response["result"] == {}


def test_mcp_tools_list(client):
    client.initialize()
    response = client.request("tools/list")
    tools = response["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "remember",
        "recall",
        "search",
        "resolve",
        "list",
        "summary",
        "count",
        "tags",
    }
    for tool in tools:
        assert tool["description"]
        assert tool["inputSchema"]["type"] == "object"
        assert isinstance(tool["inputSchema"]["properties"], dict)
    recall_schema = next(t for t in tools if t["name"] == "recall")["inputSchema"]["properties"]
    assert recall_schema["semantic"]["type"] == "boolean"


def _read_resource(client, uri):
    response = client.request("resources/read", {"uri": uri})
    assert "error" not in response, response
    contents = response["result"]["contents"]
    assert len(contents) == 1
    assert contents[0]["uri"] == uri
    assert contents[0]["mimeType"] == "application/json"
    return json.loads(contents[0]["text"])


def test_mcp_resources_list_and_read(client):
    client.initialize()
    first = client.tool_text(
        "remember", {"text": "fixed login bug", "tags": ["bug", "auth"], "session": "auth"}
    )
    second = client.tool_text(
        "remember", {"text": "login page copy", "tags": ["copy"], "session": "web"}
    )
    response = client.request("resources/list")
    resources = response["result"]["resources"]
    uris = {r["uri"] for r in resources}
    assert {
        "memory://notes",
        "memory://sessions",
        "memory://tags",
        f"memory://note/{first['id']}",
        f"memory://note/{second['id']}",
    } <= uris
    for resource in resources:
        assert resource["name"]
        assert resource["description"]
        assert resource["mimeType"] == "application/json"
    templates = client.request("resources/templates/list")["result"]["resourceTemplates"]
    assert [t["uriTemplate"] for t in templates] == ["memory://note/{id}"]
    assert _read_resource(client, "memory://notes") == [first, second]
    assert _read_resource(client, "memory://sessions") == {"auth": 1, "web": 1}
    assert _read_resource(client, "memory://tags") == {"auth": 1, "bug": 1, "copy": 1}
    assert _read_resource(client, f"memory://note/{first['id']}") == first
    assert _read_resource(client, f"memory://note/{first['id'][:4]}") == first


def test_mcp_resources_empty_store(client):
    client.initialize()
    uris = {r["uri"] for r in client.request("resources/list")["result"]["resources"]}
    assert uris == {"memory://notes", "memory://sessions", "memory://tags"}
    assert _read_resource(client, "memory://notes") == []
    assert _read_resource(client, "memory://sessions") == {}
    assert _read_resource(client, "memory://tags") == {}


def test_mcp_read_unknown_note_is_an_error(client):
    client.initialize()
    client.tool_text("remember", {"text": "fixed login bug"})
    response = client.request("resources/read", {"uri": "memory://note/deadbeef"})
    assert response["error"]["code"] == -32002
    assert "deadbeef" in response["error"]["message"]


def test_mcp_read_unknown_resource_is_an_error(client):
    client.initialize()
    response = client.request("resources/read", {"uri": "memory://nope"})
    assert response["error"]["code"] == -32002
    assert "memory://nope" in response["error"]["message"]
    missing = client.request("resources/read", {})
    assert missing["error"]["code"] == -32602


def _export_handoff(store, session=None):
    command = [
        sys.executable,
        "-m",
        "agent_memory",
        "--store",
        str(store),
        "export",
        "--format",
        "handoff",
    ]
    if session is not None:
        command += ["--session", session]
    result = subprocess.run(command, capture_output=True, text=True, cwd=".", check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


def _prompt_text(client, arguments=None):
    params = {"name": "handoff"}
    if arguments is not None:
        params["arguments"] = arguments
    response = client.request("prompts/get", params)
    assert "error" not in response, response
    messages = response["result"]["messages"]
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    assert messages[0]["content"]["type"] == "text"
    return messages[0]["content"]["text"]


def test_mcp_prompts_list_and_handoff_matches_export(client):
    client.initialize()
    client.tool_text("remember", {"text": "fixed login bug", "session": "auth"})
    client.tool_text("remember", {"text": "login page copy", "session": "web"})
    prompts = client.request("prompts/list")["result"]["prompts"]
    assert len(prompts) == 1
    assert prompts[0]["name"] == "handoff"
    assert prompts[0]["description"]
    assert prompts[0]["arguments"] == [
        {
            "name": "session",
            "description": "Only include notes from this session.",
            "required": False,
        }
    ]
    assert _prompt_text(client) == _export_handoff(client.store)
    auth_brief = _prompt_text(client, {"session": "auth"})
    assert auth_brief == _export_handoff(client.store, session="auth")
    assert "fixed login bug" in auth_brief
    assert "login page copy" not in auth_brief


def test_mcp_handoff_prompt_empty_store(client):
    client.initialize()
    brief = _prompt_text(client)
    assert brief == _export_handoff(client.store)
    assert "No notes recorded in the last 7 days." in brief


def test_mcp_unknown_prompt_and_bad_arguments_are_errors(client):
    client.initialize()
    unknown = client.request("prompts/get", {"name": "nope"})
    assert unknown["error"]["code"] == -32602
    assert "nope" in unknown["error"]["message"]
    for arguments in ({"session": 5}, {"session": "  "}, {"days": "7"}, ["auth"]):
        response = client.request("prompts/get", {"name": "handoff", "arguments": arguments})
        assert response["error"]["code"] == -32602, response


def test_mcp_notification_gets_no_response(client):
    client.initialize()
    client.notify("notifications/initialized")
    response = client.request("tools/list")
    assert "tools" in response["result"]


def test_mcp_remember_and_recall_end_to_end(client):
    client.initialize()
    client.notify("notifications/initialized")
    record = client.tool_text("remember", {"text": "fixed login bug", "tags": ["bug", "auth"]})
    assert record["text"] == "fixed login bug"
    assert record["tags"] == ["auth", "bug"]
    assert record["session"] == "default"
    assert record["id"]
    found = client.tool_text("recall", {"query": "login bug"})
    assert [r["id"] for r in found] == [record["id"]]
    stored = json.loads(client.store.read_text(encoding="utf-8").strip().splitlines()[0])
    assert stored["id"] == record["id"]


def test_mcp_recall_filters(client):
    client.initialize()
    client.tool_text("remember", {"text": "fixed login bug", "tags": ["bug"], "session": "auth"})
    client.tool_text("remember", {"text": "login page copy", "tags": ["copy"], "session": "web"})
    by_session = client.tool_text("recall", {"query": "login", "session": "auth"})
    assert [r["text"] for r in by_session] == ["fixed login bug"]
    by_tag = client.tool_text("recall", {"query": "login", "tag": "copy"})
    assert [r["text"] for r in by_tag] == ["login page copy"]
    by_tags_list = client.tool_text("recall", {"query": "login", "tags": ["bug"]})
    assert [r["text"] for r in by_tags_list] == ["fixed login bug"]
    by_tags_string = client.tool_text("recall", {"query": "login", "tags": "copy"})
    assert [r["text"] for r in by_tags_string] == ["login page copy"]
    by_before = client.tool_text("recall", {"query": "login", "before": "2999-01-01"})
    assert len(by_before) == 2
    by_days = client.tool_text("recall", {"query": "login", "days": 1})
    assert len(by_days) == 2
    limited = client.tool_text("recall", {"query": "login", "limit": 1})
    assert len(limited) == 1


def test_mcp_recall_semantic_ranking_and_default_unchanged(client):
    client.initialize()
    spam = client.tool_text(
        "remember",
        {
            "text": "deploy deploy deploy deploy deploy deploy deploy deploy",
            "date": "2026-01-01T00:00:00+00:00",
        },
    )
    relevant = client.tool_text(
        "remember",
        {
            "text": "deployment failed after migrating the database schema",
            "date": "2026-01-01T00:00:00+00:00",
        },
    )
    client.tool_text(
        "remember",
        {"text": "weekly grocery list eggs milk bread", "date": "2026-01-01T00:00:00+00:00"},
    )
    query = "deploying database migration failure"
    # Default keyword/BM25 recall does not fold deploying/migration/failure onto
    # deployment/migrating/failed, so it only matches the note containing "database".
    default_hits = client.tool_text("recall", {"query": query})
    assert [r["id"] for r in default_hits] == [relevant["id"]]
    false_hits = client.tool_text("recall", {"query": query, "semantic": False})
    assert [r["id"] for r in false_hits] == [relevant["id"]]
    # With semantic=True, TF-IDF cosine similarity over stemmed terms matches both
    # notes and ranks the multi-concept note above the repeated single-keyword note.
    semantic_hits = client.tool_text("recall", {"query": query, "semantic": True})
    assert [r["id"] for r in semantic_hits] == [relevant["id"], spam["id"]]


@pytest.mark.parametrize("query", [{"query": "deploy"}, {"query": "deployment", "semantic": True}])
def test_mcp_recall_respects_superseded_filter(client, query):
    client.initialize()
    old = client.tool_text("remember", {"text": "deploy on Monday"})
    new = client.tool_text("remember", {"text": "deploy on Friday", "supersedes": old["id"]})
    active = client.tool_text("recall", query)
    assert [hit["id"] for hit in active] == [new["id"]]
    history = client.tool_text("recall", {**query, "include_superseded": True})
    assert {hit["id"] for hit in history} == {new["id"], old["id"]}


def test_mcp_recall_semantic_with_filters_and_sort(client):
    client.initialize()
    client.tool_text(
        "remember",
        {
            "text": "deployment failed after migrating the database",
            "tags": ["ops", "db"],
            "session": "work",
            "date": "2026-01-05T00:00:00+00:00",
        },
    )
    client.tool_text(
        "remember",
        {
            "text": "deploying the database migration script",
            "tags": ["ops", "db"],
            "session": "personal",
            "date": "2026-01-05T00:00:00+00:00",
        },
    )
    client.tool_text(
        "remember",
        {
            "text": "deploying the database migration note",
            "tags": ["other"],
            "session": "work",
            "date": "2026-01-05T00:00:00+00:00",
        },
    )
    client.tool_text(
        "remember",
        {
            "text": "deploying service update today",
            "tags": ["ops", "db"],
            "session": "work",
        },
    )
    query = "deploying database migration failure"
    filtered = client.tool_text(
        "recall",
        {
            "query": query,
            "semantic": True,
            "session": "work",
            "tag": "ops",
            "tags": ["ops", "db"],
            "before": "2026-02-01",
            "after": "2026-01-01",
            "limit": 5,
        },
    )
    assert [r["text"] for r in filtered] == ["deployment failed after migrating the database"]

    by_days = client.tool_text(
        "recall",
        {"query": "deployment", "semantic": True, "session": "work", "days": 1},
    )
    assert [r["text"] for r in by_days] == ["deploying service update today"]

    by_recency = client.tool_text(
        "recall",
        {
            "query": query,
            "semantic": True,
            "session": "work",
            "tag": "ops",
            "sort": "recency",
            "limit": 1,
        },
    )
    assert [r["text"] for r in by_recency] == ["deploying service update today"]

    empty_query = client.tool_text(
        "recall",
        {"query": "", "semantic": True, "session": "work", "tag": "ops", "limit": 2},
    )
    assert [r["text"] for r in empty_query] == [
        "deploying service update today",
        "deployment failed after migrating the database",
    ]


def test_mcp_remember_with_date_and_supersedes(client):
    client.initialize()
    first = client.tool_text(
        "remember",
        {"text": "5", "policy_key": "login.rate_limit", "date": "2026-11-25T10:00:00"},
    )
    assert first["timestamp"] == "2026-11-25T10:00:00+00:00"
    second = client.tool_text(
        "remember",
        {
            "text": "3",
            "policy_key": "login.rate_limit",
            "supersedes": first["id"][:4],
        },
    )
    assert second["supersedes"] == first["id"]
    resolved = client.tool_text("resolve", {"policy_key": "login.rate_limit"})
    assert resolved["status"] == "resolved"
    assert resolved["value"] == "3"
    assert resolved["source_id"] == second["id"]


def test_mcp_resolve_valid_until_and_as_of(client):
    client.initialize()
    client.tool_text(
        "remember",
        {
            "text": "9",
            "policy_key": "login.rate_limit",
            "effective_from": "2026-12-08",
            "valid_until": "2026-12-10",
        },
    )
    before_expiry = client.tool_text(
        "resolve", {"policy_key": "login.rate_limit", "at": "2026-12-09"}
    )
    assert before_expiry["status"] == "resolved"
    assert before_expiry["value"] == "9"
    after_expiry = client.tool_text(
        "resolve", {"policy_key": "login.rate_limit", "at": "2026-12-11"}
    )
    assert after_expiry["status"] == "insufficient_evidence"
    too_early = client.tool_text(
        "resolve", {"policy_key": "login.rate_limit", "as_of": "2020-01-01"}
    )
    assert too_early["status"] == "insufficient_evidence"


def test_mcp_list_date_filters_and_summary_session(client):
    client.initialize()
    client.tool_text("remember", {"text": "old note", "date": "2026-01-01T00:00:00+00:00"})
    client.tool_text("remember", {"text": "new note"})
    after = client.tool_text("list", {"after": "2026-06-01"})
    assert [r["text"] for r in after] == ["new note"]
    before = client.tool_text("list", {"before": "2026-06-01"})
    assert [r["text"] for r in before] == ["old note"]
    by_days = client.tool_text("list", {"days": 1})
    assert [r["text"] for r in by_days] == ["new note"]
    summary = client.tool_text("summary", {"session": "default"})
    assert summary["total"] == 2


def test_mcp_resolve(client):
    client.initialize()
    client.tool_text(
        "remember",
        {
            "text": "5",
            "policy_key": "login.rate_limit",
            "scope": "all",
            "effective_from": "2026-12-01",
        },
    )
    client.tool_text(
        "remember",
        {
            "text": "3",
            "policy_key": "login.rate_limit",
            "scope": "mobile",
            "effective_from": "2026-12-12",
        },
    )
    mobile_before = client.tool_text(
        "resolve",
        {"policy_key": "login.rate_limit", "at": "2026-12-11", "scope": "mobile"},
    )
    assert mobile_before["status"] == "resolved"
    assert mobile_before["value"] == "5"
    mobile_after = client.tool_text(
        "resolve",
        {"policy_key": "login.rate_limit", "at": "2026-12-12", "scope": "mobile"},
    )
    assert mobile_after["status"] == "resolved"
    assert mobile_after["value"] == "3"
    unknown = client.tool_text("resolve", {"policy_key": "nope"})
    assert unknown["status"] == "insufficient_evidence"


def test_mcp_list_and_summary(client):
    client.initialize()
    client.tool_text("remember", {"text": "first note", "session": "a"})
    client.tool_text("remember", {"text": "second note", "session": "b"})
    listed = client.tool_text("list", {})
    assert [r["text"] for r in listed] == ["second note", "first note"]
    oldest = client.tool_text("list", {"reverse": True})
    assert [r["text"] for r in oldest] == ["first note", "second note"]
    summary = client.tool_text("summary", {})
    assert summary["total"] == 2
    assert summary["by_session"] == {"a": 1, "b": 1}


def test_mcp_search_ranking_and_filters(client):
    client.initialize()
    client.tool_text("remember", {"text": "login page copy", "tags": ["copy"], "session": "web"})
    client.tool_text("remember", {"text": "bug bug bug", "tags": ["bug"], "session": "auth"})
    client.tool_text(
        "remember", {"text": "fixed login bug", "tags": ["bug", "auth"], "session": "auth"}
    )
    client.tool_text(
        "remember",
        {"text": "old login note", "session": "auth", "date": "2026-01-01T00:00:00+00:00"},
    )
    # CLI ranking: more distinct query words, then phrase, then occurrences.
    found = client.tool_text("search", {"query": "login bug"})
    assert [r["text"] for r in found] == [
        "fixed login bug",
        "bug bug bug",
        "old login note",
        "login page copy",
    ]
    by_session = client.tool_text("search", {"query": "login", "session": "web"})
    assert [r["text"] for r in by_session] == ["login page copy"]
    by_tag = client.tool_text("search", {"query": "login", "tag": "BUG"})
    assert [r["text"] for r in by_tag] == ["fixed login bug"]
    limited = client.tool_text("search", {"query": "login bug", "limit": 1})
    assert [r["text"] for r in limited] == ["fixed login bug"]
    by_days = client.tool_text("search", {"query": "login", "days": 1})
    assert "old login note" not in [r["text"] for r in by_days]
    after = client.tool_text("search", {"query": "login", "after": "2026-06-01"})
    assert "old login note" not in [r["text"] for r in after]
    before = client.tool_text("search", {"query": "login", "before": "2026-06-01"})
    assert [r["text"] for r in before] == ["old login note"]
    assert client.tool_text("search", {"query": "no-such-word"}) == []


def test_mcp_count_and_tags(client):
    client.initialize()
    client.tool_text(
        "remember", {"text": "fixed login bug", "tags": ["bug", "auth"], "session": "auth"}
    )
    client.tool_text("remember", {"text": "another bug", "tags": ["bug"], "session": "web"})
    client.tool_text(
        "remember",
        {
            "text": "old note",
            "tags": ["copy"],
            "session": "web",
            "date": "2026-01-01T00:00:00+00:00",
        },
    )
    assert client.tool_text("count", {}) == {"count": 3}
    assert client.tool_text("count", {"session": "web"}) == {"count": 2}
    assert client.tool_text("count", {"tag": "BUG"}) == {"count": 2}
    assert client.tool_text("count", {"session": "web", "tag": "bug"}) == {"count": 1}
    assert client.tool_text("count", {"days": 1}) == {"count": 2}
    assert client.tool_text("count", {"session": "nope"}) == {"count": 0}
    assert client.tool_text("tags", {}) == {"bug": 2, "auth": 1, "copy": 1}
    assert client.tool_text("tags", {"session": "web"}) == {"bug": 1, "copy": 1}
    by_name = client.tool_text("tags", {"sort": "name"})
    assert list(by_name) == ["auth", "bug", "copy"]
    by_count = client.tool_text("tags", {"sort": "count"})
    assert list(by_count) == ["bug", "auth", "copy"]


def test_mcp_count_and_tags_empty_store(client):
    client.initialize()
    assert client.tool_text("count", {}) == {"count": 0}
    assert client.tool_text("tags", {}) == {}
    assert client.tool_text("search", {"query": "login"}) == []


def test_mcp_unknown_tool(client):
    client.initialize()
    response = client.request("tools/call", {"name": "nope", "arguments": {}})
    assert response["error"]["code"] == -32602
    assert "nope" in response["error"]["message"]


def test_mcp_unknown_method(client):
    client.initialize()
    response = client.request("tools/nope")
    assert response["error"]["code"] == -32601


def test_mcp_malformed_json_then_recovers(client):
    client.send_raw("not json")
    response = client.read()
    assert response["error"]["code"] == -32700
    assert response["id"] is None
    assert client.initialize()["result"]["protocolVersion"] == "2025-06-18"


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("remember", {}),
        ("remember", {"text": "   "}),
        ("remember", {"text": 5}),
        ("remember", {"text": "x", "session": 5}),
        ("recall", {"query": "x", "limit": "5"}),
        ("recall", {"query": "x", "tags": 5}),
        ("remember", {"text": "x", "scope": "mobile"}),
        ("remember", {"text": "x", "supersedes": "deadbeef"}),
        ("remember", {"text": "x", "date": "not-a-date"}),
        ("recall", {}),
        ("recall", {"query": "x", "limit": 0}),
        ("recall", {"query": "x", "days": -1}),
        ("recall", {"query": "x", "sort": "nope"}),
        ("recall", {"query": "x", "exact": "yes"}),
        ("recall", {"query": "x", "semantic": "true"}),
        ("recall", {"query": "x", "semantic": 1}),
        ("recall", {"query": "x", "semantic": None}),
        ("recall", {"query": "x", "semantic": []}),
        ("recall", {"query": "x", "exact": True, "semantic": True}),
        ("recall", {"query": "x", "after": "2026-13-01"}),
        ("list", {"limit": 0}),
        ("list", {"days": 0}),
        ("summary", {"days": 0}),
        ("summary", {"top": 0}),
        ("resolve", {}),
        ("resolve", {"policy_key": "x", "at": "not-a-date"}),
        ("search", {}),
        ("search", {"query": "   "}),
        ("search", {"query": 5}),
        ("search", {"query": "x", "limit": 0}),
        ("search", {"query": "x", "limit": "5"}),
        ("search", {"query": "x", "session": 5}),
        ("search", {"query": "x", "tag": 5}),
        ("search", {"query": "x", "days": 0}),
        ("search", {"query": "x", "after": "2026-13-01"}),
        ("count", {"days": 0}),
        ("count", {"days": "7"}),
        ("count", {"session": 5}),
        ("count", {"tag": 5}),
        ("tags", {"sort": "nope"}),
        ("tags", {"session": 5}),
    ],
    ids=[
        "remember-no-text",
        "remember-blank-text",
        "remember-numeric-text",
        "remember-session-not-string",
        "recall-limit-not-int",
        "recall-tags-not-list-or-string",
        "remember-decision-without-policy-key",
        "remember-unknown-supersedes",
        "remember-bad-date",
        "recall-no-query",
        "recall-limit-zero",
        "recall-days-negative",
        "recall-bad-sort",
        "recall-exact-not-bool",
        "recall-semantic-string",
        "recall-semantic-int",
        "recall-semantic-none",
        "recall-semantic-list",
        "recall-semantic-with-exact",
        "recall-bad-after",
        "list-limit-zero",
        "list-days-zero",
        "summary-days-zero",
        "summary-top-zero",
        "resolve-no-policy-key",
        "resolve-bad-at",
        "search-no-query",
        "search-blank-query",
        "search-numeric-query",
        "search-limit-zero",
        "search-limit-not-int",
        "search-session-not-string",
        "search-tag-not-string",
        "search-days-zero",
        "search-bad-after",
        "count-days-zero",
        "count-days-not-int",
        "count-session-not-string",
        "count-tag-not-string",
        "tags-bad-sort",
        "tags-session-not-string",
    ],
)
def test_mcp_invalid_arguments_are_tool_errors(client, tool, arguments):
    client.initialize()
    result = client.call_tool(tool, arguments)
    assert result["isError"] is True
    assert result["content"][0]["type"] == "text"
    assert result["content"][0]["text"]


def test_mcp_serve_empty_input_returns_zero():
    import io

    from agent_memory import mcp as mcp_mod

    assert mcp_mod.serve(None, stdin=io.StringIO(""), stdout=io.StringIO()) == 0


def test_mcp_serve_blank_lines_are_skipped():
    import io

    from agent_memory import mcp as mcp_mod

    out = io.StringIO()
    assert (
        mcp_mod.serve(
            None,
            stdin=io.StringIO('\n{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n'),
            stdout=out,
        )
        == 0
    )
    response = json.loads(out.getvalue().strip())
    assert response == {"jsonrpc": "2.0", "id": 1, "result": {}}


def test_mcp_call_arguments_must_be_an_object():
    from agent_memory import mcp as mcp_mod

    response = mcp_mod._handle(
        None,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list", "arguments": ["not", "a", "dict"]},
        },
    )
    assert response["error"]["code"] == -32602


def test_mcp_handle_non_object_request():
    from agent_memory import mcp as mcp_mod

    response = mcp_mod._handle(None, ["not", "a", "dict"])
    assert response["error"]["code"] == -32600


def test_mcp_handle_request_without_method():
    from agent_memory import mcp as mcp_mod

    response = mcp_mod._handle(None, {"jsonrpc": "2.0", "id": 7})
    assert response["error"]["code"] == -32600
    assert response["id"] == 7


def test_mcp_completion_lists_mcp_command():
    result = subprocess.run(
        [sys.executable, "-m", "agent_memory", "completion", "bash"],
        capture_output=True,
        text=True,
        cwd=".",
        check=False,
    )
    assert result.returncode == 0
    assert "mcp" in result.stdout


# --- Encryption -----------------------------------------------------------

MCP_PASS = "correct horse battery staple"


def _tool_call(store, name, arguments, request_id=1, passphrase=None):
    return mcp_mod._handle(
        store,
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        passphrase,
    )


def _tool_text(response):
    result = response["result"]
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


def test_mcp_encrypted_store_with_passphrase(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_memory.crypto.PBKDF2_ITERATIONS", 1000)
    store = tmp_path / "memory.jsonl"
    store_mod.initialize(store, passphrase=MCP_PASS)
    _tool_text(_tool_call(store, "remember", {"text": "fixed login bug"}, passphrase=MCP_PASS))
    found = _tool_text(
        _tool_call(store, "recall", {"query": "login"}, request_id=2, passphrase=MCP_PASS)
    )
    assert [r["text"] for r in found] == ["fixed login bug"]


def test_mcp_encrypted_store_without_passphrase_is_tool_error(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_memory.crypto.PBKDF2_ITERATIONS", 1000)
    store = tmp_path / "memory.jsonl"
    store_mod.initialize(store, passphrase=MCP_PASS)
    store_mod.append(store, "fixed login bug", passphrase=MCP_PASS)
    response = _tool_call(store, "recall", {"query": "login"})
    result = response["result"]
    assert result["isError"] is True
    assert "encrypted" in result["content"][0]["text"]


def test_mcp_encrypted_store_wrong_passphrase_is_tool_error(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_memory.crypto.PBKDF2_ITERATIONS", 1000)
    store = tmp_path / "memory.jsonl"
    store_mod.initialize(store, passphrase=MCP_PASS)
    store_mod.append(store, "fixed login bug", passphrase=MCP_PASS)
    response = _tool_call(store, "recall", {"query": "login"}, passphrase="wrong passphrase")
    result = response["result"]
    assert result["isError"] is True
    assert "wrong passphrase" in result["content"][0]["text"]


def _mcp_request(store, method, params=None, request_id=1, passphrase=None):
    return mcp_mod._handle(
        store,
        {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}},
        passphrase,
    )


def test_mcp_resources_and_prompt_on_encrypted_store(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_memory.crypto.PBKDF2_ITERATIONS", 1000)
    store = tmp_path / "memory.jsonl"
    store_mod.initialize(store, passphrase=MCP_PASS)
    record = store_mod.append(store, "fixed login bug", passphrase=MCP_PASS)
    for method, params in (
        ("resources/list", {}),
        ("resources/read", {"uri": "memory://notes"}),
        ("prompts/get", {"name": "handoff"}),
    ):
        locked = _mcp_request(store, method, params)
        assert locked["error"]["code"] == -32000, locked
        assert "encrypted" in locked["error"]["message"]
    read = _mcp_request(
        store,
        "resources/read",
        {"uri": f"memory://note/{record['id']}"},
        passphrase=MCP_PASS,
    )
    assert json.loads(read["result"]["contents"][0]["text"]) == record
    prompt = _mcp_request(
        store, "prompts/get", {"name": "handoff"}, request_id=2, passphrase=MCP_PASS
    )
    assert "fixed login bug" in prompt["result"]["messages"][0]["content"]["text"]
