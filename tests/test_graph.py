"""Memory graph: explicit links, shared-tag edges, depth, recall expansion."""

import json

import pytest

from agent_memory import __main__ as main_mod
from agent_memory import graph as graph_mod
from agent_memory.api import Memory


def _rec(rid, text, tags=None, links=None):
    record = {
        "id": rid,
        "timestamp": "2026-01-01T00:00:00+00:00",
        "session": "default",
        "text": text,
        "tags": tags or [],
    }
    if links is not None:
        record["links"] = links
    return record


def _store(tmp_path):
    return str(tmp_path / "memory.jsonl")


def _run(capsys, *argv):
    code = main_mod.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_explicit_link_neighbours_both_directions():
    recs = [
        _rec("aaaa1111", "login rate limit is 5"),
        _rec("bbbb2222", "mobile login allows 3", links=["aaaa1111"]),
        _rec("cccc3333", "grocery list"),
    ]
    found = graph_mod.neighbours(recs, "aaaa1111")
    assert [item["note"]["id"] for item in found] == ["bbbb2222"]
    assert found[0]["via"] == ["link"]
    assert found[0]["weight"] == 1.0
    back = graph_mod.neighbours(recs, "bbbb2222")
    assert [item["note"]["id"] for item in back] == ["aaaa1111"]


def test_shared_tag_edge_and_common_tag_ignored():
    recs = [
        _rec("aaaa1111", "auth token refresh", tags=["auth", "note"]),
        _rec("bbbb2222", "auth session expiry", tags=["auth", "note"]),
        _rec("cccc3333", "deploy checklist", tags=["note"]),
        _rec("dddd4444", "weekly review", tags=["note"]),
    ]
    # auth is on 2 of 4 notes: an edge. note is on all 4: ignored.
    found = graph_mod.neighbours(recs, "aaaa1111")
    assert [item["note"]["id"] for item in found] == ["bbbb2222"]
    assert found[0]["via"] == ["tag:auth"]
    assert found[0]["weight"] == 0.5
    assert graph_mod.neighbours(recs, "cccc3333") == []


def test_old_notes_without_links_and_dangling_links():
    recs = [
        _rec("aaaa1111", "old note, no links field"),
        _rec("bbbb2222", "links to a deleted note", links=["zzzz9999", "bbbb2222"]),
    ]
    assert graph_mod.neighbours(recs, "aaaa1111") == []
    assert graph_mod.neighbours(recs, "bbbb2222") == []


def test_depth_walks_hops_with_decay():
    recs = [
        _rec("aaaa1111", "first"),
        _rec("bbbb2222", "second", links=["aaaa1111"]),
        _rec("cccc3333", "third", links=["bbbb2222"]),
    ]
    one = graph_mod.neighbours(recs, "aaaa1111", depth=1)
    assert [item["note"]["id"] for item in one] == ["bbbb2222"]
    two = graph_mod.neighbours(recs, "aaaa", depth=2)
    assert [(item["note"]["id"], item["depth"]) for item in two] == [
        ("bbbb2222", 1),
        ("cccc3333", 2),
    ]


def test_missing_id_and_bad_depth_raise():
    recs = [_rec("aaaa1111", "only note")]
    with pytest.raises(ValueError):
        graph_mod.neighbours(recs, "nope")
    with pytest.raises(ValueError):
        graph_mod.neighbours(recs, "aaaa1111", depth=0)


def test_recall_expansion_ranking_and_markers():
    recs = [
        _rec("aaaa1111", "login login login bug fixed in auth"),
        _rec("bbbb2222", "login page redesign notes from the design review meeting"),
        _rec("cccc3333", "session cookie lifetime", links=["aaaa1111"]),
        _rec("dddd4444", "password reset email", links=["bbbb2222"]),
    ]
    out = graph_mod.related(recs, "login", limit=2)
    ids = [r["id"] for r in out]
    assert ids[:2] == ["aaaa1111", "bbbb2222"]
    # Neighbour of the top seed ranks above neighbour of the second seed.
    assert ids[2:] == ["cccc3333", "dddd4444"]
    assert out[2]["_graph_via"] == "aaaa1111"
    assert out[2]["_graph_weight"] > out[3]["_graph_weight"]
    assert "_graph_via" not in out[0]


def test_cli_remember_link_graph_and_recall_graph(tmp_path, capsys):
    store = _store(tmp_path)
    code, out, _ = _run(capsys, "--store", store, "remember", "login rate limit is 5")
    assert code == 0
    first = json.loads(out)
    code, out, _ = _run(
        capsys,
        "--store",
        store,
        "remember",
        "mobile login allows 3",
        "--link",
        first["id"][:6],
    )
    assert code == 0
    second = json.loads(out)
    assert second["links"] == [first["id"]]

    code, out, _ = _run(capsys, "--store", store, "graph", first["id"])
    assert code == 0
    payload = json.loads(out)
    assert [n["id"] for n in payload["neighbours"]] == [second["id"]]
    assert payload["neighbours"][0]["via"] == ["link"]

    code, out, _ = _run(capsys, "--store", store, "recall", "rate limit", "--graph")
    assert code == 0
    results = json.loads(out)
    assert results[0]["id"] == first["id"]
    assert results[1]["id"] == second["id"]
    assert results[1]["_graph_via"] == first["id"]


def test_cli_link_unknown_id_and_graph_missing_id(tmp_path, capsys):
    store = _store(tmp_path)
    code, _, err = _run(capsys, "--store", store, "remember", "orphan", "--link", "nope1234")
    assert code == 2
    assert "no unique note" in err
    code, _, err = _run(capsys, "--store", store, "graph", "nope1234")
    assert code == 2
    assert "no unique note" in err


def test_cli_graph_dot_empty(tmp_path, capsys):
    assert _run(capsys, "--store", _store(tmp_path), "graph", "--format", "dot") == (
        0,
        "graph memory {\n}\n",
        "",
    )


def test_cli_graph_dot_links_tags_and_isolated_notes(tmp_path, capsys):
    path = tmp_path / "memory.jsonl"
    records = [
        _rec("aaaa", "first"),
        _rec("bbbb", "second", links=["aaaa"], tags=["ops"]),
        _rec("cccc", "third", tags=["ops"]),
        _rec("dddd", "isolated", links=["missing"]),
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    args = ("--store", str(path), "graph")
    code, out, err = _run(capsys, *args, "--format", "dot")
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "graph memory {",
        '  "aaaa";',
        '  "bbbb";',
        '  "cccc";',
        '  "dddd";',
        '  "aaaa" -- "bbbb" [weight=1.0, label="link"];',
        '  "bbbb" -- "cccc" [weight=0.5, label="tag:ops"];',
        "}",
    ]

    code, out, _ = _run(capsys, *args, "aa")
    assert code == 0
    assert [row["id"] for row in json.loads(out)["neighbours"]] == ["bbbb"]
    assert _run(capsys, *args, "aa", "--format", "json")[1] == out
    code, one, _ = _run(capsys, *args, "aa", "--format", "dot")
    assert code == 0
    assert '"aaaa" -- "bbbb"' in one and '"cccc"' not in one
    code, two, _ = _run(capsys, *args, "aa", "--depth", "2", "--format", "dot")
    assert code == 0
    assert '"bbbb" -- "cccc"' in two and '"dddd"' not in two


def test_cli_graph_mermaid_empty_and_links_tags_and_isolated_notes(tmp_path, capsys):
    empty = _run(capsys, "--store", _store(tmp_path), "graph", "--format", "mermaid")
    assert empty == (0, "graph LR\n", "")

    path = tmp_path / "memory.jsonl"
    records = [
        _rec("aaaa", "first"),
        _rec("bbbb", "second", links=["aaaa"], tags=["ops"]),
        _rec("cccc", "third", tags=["ops"]),
        _rec("dddd", "isolated", links=["missing"]),
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    args = ("--store", str(path), "graph")
    code, out, err = _run(capsys, *args, "--format", "mermaid")
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "graph LR",
        '  n0["aaaa"]',
        '  n1["bbbb"]',
        '  n2["cccc"]',
        '  n3["dddd"]',
        "  n0 ---|link (1.0)| n1",
        "  n1 ---|tag:ops (0.5)| n2",
    ]
    code, nearby, _ = _run(capsys, *args, "aa", "--format", "mermaid")
    assert code == 0
    assert 'n0["aaaa"]' in nearby and 'n1["bbbb"]' in nearby
    assert 'n2["cccc"]' not in nearby and 'n3["dddd"]' not in nearby


def test_cli_graph_session_scopes_prefix_and_traversal(tmp_path, capsys):
    path = tmp_path / "memory.jsonl"
    records = [
        _rec("aa11", "start", links=["bb11", "aa22"]),
        _rec("bb11", "nearby"),
        dict(_rec("aa22", "bridge", links=["cc11"]), session="other"),
        _rec("cc11", "behind the bridge"),
    ]
    original = "".join(json.dumps(r) + "\n" for r in records)
    path.write_text(original, encoding="utf-8")
    args = ("--store", str(path), "graph", "--depth", "2")
    code, out, err = _run(capsys, *args, "aa11")
    assert (code, err) == (0, "")
    assert {n["id"] for n in json.loads(out)["neighbours"]} == {"bb11", "aa22", "cc11"}

    scoped = (*args, "aa", "--session", "default")
    code, out, err = _run(capsys, *scoped, "--json")
    assert (code, err) == (0, "")
    payload = json.loads(out)
    assert payload["note"]["id"] == "aa11"
    assert payload["note"]["links"] == ["bb11"]
    assert [n["id"] for n in payload["neighbours"]] == ["bb11"]
    code, out, err = _run(capsys, *scoped, "--format", "dot")
    assert (code, err) == (0, "")
    assert '"aa11" -- "bb11"' in out
    assert "aa22" not in out and "cc11" not in out
    assert path.read_text(encoding="utf-8") == original


def test_cli_graph_session_full_dot_and_invalid_input(tmp_path, capsys):
    path = tmp_path / "memory.jsonl"
    records = [
        dict(_rec("aa11", "isolated"), session="work"),
        _rec("bb22", "another session", links=["aa11"]),
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    args = ("--store", str(path), "graph")
    assert _run(capsys, *args, "--format", "dot", "--session", "work") == (
        0,
        'graph memory {\n  "aa11";\n}\n',
        "",
    )
    for options, message in [
        (["aa11", "--session", "other"], "no unique note"),
        (["--format", "dot", "--session", "  "], "--session"),
    ]:
        code, out, err = _run(capsys, *args, *options)
        assert (code, out) == (2, "")
        assert message in err


def test_graph_dot_quotes_ids_and_edge_labels():
    tag = 'a"b\\c\nd'
    records = [
        _rec('a"b', "one", tags=[tag]),
        _rec("c\\d", "two", tags=[tag]),
        _rec("e", "three"),
        _rec("f", "four"),
    ]
    dot = graph_mod.to_dot(records)
    assert r'"a\"b" -- "c\\d" [weight=0.5, label="tag:a\"b\\c\nd"];' in dot


def test_graph_mermaid_escapes_labels_and_edge_text():
    tag = 'a|b"\nc'
    records = [
        _rec('a"b', "one", tags=[tag]),
        _rec("c|d", "two", tags=[tag]),
        _rec("e", "three"),
        _rec("f", "four"),
    ]
    mermaid = graph_mod.to_mermaid(records)
    assert 'n0["a&quot;b"]' in mermaid
    assert 'n1["c&#124;d"]' in mermaid
    assert "tag:a&#124;b&quot;&#10;c (0.5)" in mermaid


def test_cli_graph_format_errors(tmp_path, capsys):
    args = ("--store", _store(tmp_path), "graph")
    with pytest.raises(SystemExit) as exc:
        main_mod.main([*args, "--format", "png"])
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    for options, message in [
        ([], "record_id"),
        (["--format", "dot", "--json"], "--json"),
        (["--format", "mermaid", "--json"], "--json"),
        (["missing", "--format", "dot"], "no unique note"),
        (["--format", "dot", "--depth", "2"], "--depth"),
    ]:
        code, out, err = _run(capsys, *args, *options)
        assert (code, out) == (2, "")
        assert message in err


def test_python_api_graph(tmp_path):
    memory = Memory(store=_store(tmp_path))
    first = memory.remember("deploy gate is staging first", tags=["ops"])
    second = memory.remember("staging database is shared", links=[first["id"]])
    neighbours = memory.graph(first["id"])
    assert [item["note"]["id"] for item in neighbours] == [second["id"]]
    hits = memory.recall("deploy gate", graph=True)
    assert hits[0]["id"] == first["id"]
    assert hits[1]["_graph_via"] == first["id"]
    with pytest.raises(ValueError):
        memory.remember("bad link", links=["nope1234"])
    with pytest.raises(ValueError):
        memory.graph("nope1234")
