"""Memory graph: explicit note links plus shared-tag edges, computed locally.

Notes can link to other notes (``remember --link <note-id>``, stored as a
``links`` list on the note). At query time the graph also adds an edge
between notes that share a tag, weighted down when the tag is common so
a tag on half the store does not connect everything to everything. Old
notes without a ``links`` field work unchanged.

Edges are undirected for traversal: a link recorded on one note is
visible from both ends, because "related to" has no direction here.
Explicit links weigh 1.0; a shared tag weighs ``0.5 / sqrt(freq - 1)``
where ``freq`` is how many notes carry the tag, and tags on more than
half the notes are ignored. When both apply, the weights add (capped
at 1.0) and ``via`` names every reason.

Everything is pure standard library over the records handed in - no
embeddings, no model download, no server.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict, deque
from html import escape

LINK_WEIGHT = 1.0
TAG_WEIGHT = 0.5
EXPANSION_DECAY = 0.5


def normalize_links(links) -> list:
    """Clean a links iterable: stripped, lowercased, deduplicated, ordered."""
    seen: list = []
    for link in links or []:
        cleaned = str(link).strip().lower()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def _resolve_id(records: list, note_id: str) -> str | None:
    """Full id for an id or unique id prefix, else None (mirrors store.find)."""
    prefix = (note_id or "").strip().lower()
    if not prefix:
        return None
    match = None
    for record in records:
        rid = str(record.get("id", "")).lower()
        if rid.startswith(prefix):
            if match is not None and match != rid:
                return None
            match = rid
    return match


def build_graph(records: list) -> dict:
    """Adjacency map ``{id: {neighbour_id: {"weight": w, "via": [...]}}}``.

    Explicit ``links`` and shared-tag edges are merged; dangling links
    (target deleted or never existed) and self-links are skipped.
    """
    by_id = {str(r.get("id", "")).lower(): r for r in records if r.get("id")}
    graph: dict = {rid: {} for rid in by_id}

    def add_edge(a: str, b: str, weight: float, via: str) -> None:
        if a == b or a not in graph or b not in graph:
            return
        for src, dst in ((a, b), (b, a)):
            edge = graph[src].setdefault(dst, {"weight": 0.0, "via": []})
            edge["weight"] = min(1.0, edge["weight"] + weight)
            if via not in edge["via"]:
                edge["via"].append(via)

    for record in records:
        rid = str(record.get("id", "")).lower()
        for target in normalize_links(record.get("links")):
            resolved = _resolve_id(records, target)
            if resolved is not None:
                add_edge(rid, resolved, LINK_WEIGHT, "link")

    tag_notes: dict = defaultdict(list)
    for record in records:
        rid = str(record.get("id", "")).lower()
        for tag in {str(t).strip().lower() for t in record.get("tags", []) if str(t).strip()}:
            tag_notes[tag].append(rid)
    total = len(records)
    for tag, ids in tag_notes.items():
        freq = len(ids)
        if freq < 2 or freq * 2 > total:
            # A tag on more than half the notes says nothing about
            # relatedness; skip it instead of wiring the store together.
            continue
        weight = TAG_WEIGHT / math.sqrt(freq - 1)
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                add_edge(a, b, weight, f"tag:{tag}")
    return graph


def _walk(records: list, note_id: str, depth: int) -> tuple[dict, dict]:
    """Return the full adjacency map and best paths, including the start at depth zero."""
    if depth < 1:
        raise ValueError("depth must be a positive integer")
    start = _resolve_id(records, note_id)
    if start is None:
        raise ValueError(f"no unique note with id {note_id!r}")
    graph = build_graph(records)
    # Breadth-first, keeping the strongest path weight per note.
    best: dict = {start: (0, 1.0, [])}
    queue = deque([start])
    while queue:
        current = queue.popleft()
        cur_depth, cur_weight, _ = best[current]
        if cur_depth >= depth:
            continue
        for neighbour, edge in graph.get(current, {}).items():
            weight = cur_weight * edge["weight"]
            known = best.get(neighbour)
            if known is None or weight > known[1]:
                best[neighbour] = (cur_depth + 1, weight, list(edge["via"]))
                queue.append(neighbour)
    return graph, best


def neighbours(records: list, note_id: str, depth: int = 1) -> list:
    """Notes reachable from ``note_id`` within ``depth`` hops, best first.

    Returns one dict per neighbour: the record under ``note``, plus
    ``depth`` (hops from the start), ``weight`` (edge weights multiplied
    along the strongest path found, so deeper notes decay) and ``via``
    (the edge reasons on the last hop). Raises ValueError when no unique
    note matches ``note_id`` or depth is not positive.
    """
    _, best = _walk(records, note_id, depth)
    by_id = {str(r.get("id", "")).lower(): r for r in records if r.get("id")}
    out = [
        {"note": by_id[rid], "depth": d, "weight": round(w, 4), "via": via}
        for rid, (d, w, via) in best.items()
        if d > 0
    ]
    out.sort(key=lambda item: (item["depth"], -item["weight"], str(item["note"].get("id", ""))))
    return out


def to_dot(records: list, note_id: str | None = None, depth: int = 1) -> str:
    """Export all notes or the subgraph within ``depth`` hops as undirected Graphviz DOT."""
    graph, nodes = _export_graph(records, note_id, depth)

    def quote(value: str) -> str:
        return json.dumps(value, ensure_ascii=False)

    lines = ["graph memory {"]
    ids = {node: quote(node) for node in nodes}
    for node in ids.values():
        lines.append(f"  {node};")
    for src in ids:
        for dst in sorted(graph[src]):
            if dst not in ids or src >= dst:
                continue
            edge = graph[src][dst]
            weight = round(edge["weight"], 4)
            label = quote(", ".join(sorted(edge["via"])))
            lines.append(f"  {ids[src]} -- {ids[dst]} [weight={weight}, label={label}];")
    lines.append("}")
    return "\n".join(lines)


def _export_graph(records: list, note_id: str | None, depth: int) -> tuple[dict, list[str]]:
    """Return the graph and sorted node ids for a full graph or selected subgraph."""
    if note_id is None:
        graph = build_graph(records)
        nodes = graph.keys()
    else:
        # Keep full-store tag frequencies when limiting the visible nodes.
        graph, best = _walk(records, note_id, depth)
        nodes = best.keys()
    return graph, sorted(nodes)


def to_mermaid(records: list, note_id: str | None = None, depth: int = 1) -> str:
    """Export all notes or the subgraph within ``depth`` hops as Mermaid flowchart syntax."""
    graph, nodes = _export_graph(records, note_id, depth)
    ids = {node: f"n{index}" for index, node in enumerate(nodes)}
    lines = ["graph LR"]
    for node in nodes:
        label = escape(node, quote=True).replace("|", "&#124;").replace("\n", "&#10;")
        lines.append(f'  {ids[node]}["{label}"]')
    for src in nodes:
        for dst in sorted(graph[src]):
            if dst not in ids or src >= dst:
                continue
            edge = graph[src][dst]
            weight = round(edge["weight"], 4)
            label = (
                escape(f"{', '.join(sorted(edge['via']))} ({weight})", quote=True)
                .replace("|", "&#124;")
                .replace("\n", "&#10;")
            )
            lines.append(f"  {ids[src]} ---|{label}| {ids[dst]}")
    return "\n".join(lines)


def expand(records: list, seeds: list, limit: int | None = None) -> list:
    """Seeds first, then their 1-hop neighbours ranked by decayed score.

    A seed at rank ``i`` scores ``1 / (i + 1)``; a neighbour scores the
    best seed score reaching it, times the edge weight, times
    ``EXPANSION_DECAY`` - so expanded notes always rank below the seeds
    and a neighbour of the top hit beats a neighbour of a weak hit.
    Expanded notes are copies marked ``_graph_via`` (the seed id) and
    ``_graph_weight``; seeds are returned unchanged. ``limit`` caps how
    many expanded notes are appended (default: as many as there are
    seeds).
    """
    if limit is None:
        limit = len(seeds)
    seed_ids = {str(r.get("id", "")).lower() for r in seeds}
    graph = build_graph(records)
    by_id = {str(r.get("id", "")).lower(): r for r in records if r.get("id")}
    scores: dict = {}
    for rank, seed in enumerate(seeds):
        seed_id = str(seed.get("id", "")).lower()
        seed_score = 1.0 / (rank + 1)
        for neighbour, edge in graph.get(seed_id, {}).items():
            if neighbour in seed_ids:
                continue
            score = seed_score * edge["weight"] * EXPANSION_DECAY
            if neighbour not in scores or score > scores[neighbour][0]:
                scores[neighbour] = (score, seed_id)
    ranked = sorted(scores.items(), key=lambda item: (-item[1][0], item[0]))
    expanded = []
    for neighbour, (score, seed_id) in ranked[:limit]:
        note = dict(by_id[neighbour])
        note["_graph_via"] = seed_id
        note["_graph_weight"] = round(score, 4)
        expanded.append(note)
    return list(seeds) + expanded


def related(records: list, query: str, limit: int = 5, semantic: bool = False) -> list:
    """Recall seeds for ``query``, expanded one graph hop (see ``expand``)."""
    from . import search as search_mod

    seeds = search_mod.recall(records, query, limit=limit, semantic=semantic)
    return expand(records, seeds)


def tag_frequency(records: list) -> Counter:
    """Tag counts over ``records`` (helper for callers and tests)."""
    counts: Counter = Counter()
    for record in records:
        for tag in {str(t).strip().lower() for t in record.get("tags", []) if str(t).strip()}:
            counts[tag] += 1
    return counts
