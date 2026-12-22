"""Public Python API for embedding agent-memory-mini in other tools.

Example:

    from agent_memory import Memory

    memory = Memory()  # same store resolution as the CLI
    memory.remember("Deploys go through the staging gate first", tags=["ops"])
    hits = memory.recall("deploy gate")

Store resolution matches the CLI: an explicit ``store`` argument beats
``AGENT_MEMORY_STORE``, which beats the current workspace, which beats
the config file, which beats the default ``.agent-memory/memory.jsonl``.
No new dependencies; everything wraps the same store functions the CLI
uses, so notes written through the API are visible to the CLI and the
MCP server, and the other way round.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from . import conflict as conflict_mod
from . import extract as extract_mod
from . import graph as graph_mod
from . import resolve as resolve_mod
from . import search as search_mod
from . import store as store_mod
from . import workspaces as workspaces_mod

DEFAULT_STORE = Path(".agent-memory") / "memory.jsonl"
PASSPHRASE_ENV = "AGENT_MEMORY_PASSPHRASE"


def _config_store() -> Path | None:
    """Store path from the config file, mirroring the CLI lookup."""
    override = os.environ.get("AGENT_MEMORY_CONFIG", "").strip()
    if override:
        paths = [Path(override)]
    else:
        paths = [
            Path(".agent-memory") / "config.json",
            Path.home() / ".config" / "agent-memory" / "config.json",
        ]
    for path in paths:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            store = data.get("store")
            if isinstance(store, str) and store.strip():
                return Path(store).expanduser()
    return None


def resolve_store_path(store: str | Path | None = None) -> Path:
    """Resolve the store path with the same precedence as the CLI."""
    if store:
        return Path(store).expanduser()
    env = os.environ.get("AGENT_MEMORY_STORE", "").strip()
    if env:
        return Path(env).expanduser()
    workspace_store = workspaces_mod.current_store(workspaces_mod.config_path())
    if workspace_store is not None:
        return workspace_store
    config_store = _config_store()
    if config_store is not None:
        return config_store
    return DEFAULT_STORE


class Memory:
    """A handle on one agent-memory store.

    ``store`` is a path to the JSONL store file; leave it out to use
    the CLI resolution rules. ``session`` is the default session for
    notes saved through this handle. ``passphrase`` unlocks an
    encrypted store; when omitted, ``AGENT_MEMORY_PASSPHRASE`` is used.
    ``embedder`` is an optional texts-to-vectors callable for
    embedding recall; without it the optional embeddings extra is used.
    """

    def __init__(
        self,
        store: str | Path | None = None,
        *,
        session: str = "default",
        passphrase: str | None = None,
        embedder=None,
    ) -> None:
        self.store_path = resolve_store_path(store)
        self.session = session or "default"
        if passphrase is None:
            passphrase = os.environ.get(PASSPHRASE_ENV) or None
        self._passphrase = passphrase
        self._embedder = embedder
        self._cache_key: tuple | None = None
        self._cache_records: list = []

    def _records(self) -> list:
        # Cache parsed records while the store file is unchanged, so
        # repeated recall calls do not reparse the whole JSONL store.
        try:
            stat = self.store_path.stat()
            key = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            key = None
        if key is not None and key == self._cache_key:
            return list(self._cache_records)
        records = store_mod.load_all(self.store_path, passphrase=self._passphrase)
        self._cache_key = key
        self._cache_records = records
        return list(records)

    @staticmethod
    def _filter(records: list, session: str | None, tag: str | None) -> list:
        if session is not None:
            records = [r for r in records if r.get("session") == session]
        if tag is not None:
            wanted = tag.strip().lower()
            records = [r for r in records if wanted in r.get("tags", [])]
        return records

    def remember(
        self,
        text: str,
        *,
        tags: list | None = None,
        session: str | None = None,
        policy_key: str | None = None,
        scope: str | None = None,
        effective_from: str | None = None,
        valid_until: str | None = None,
        supersedes=None,
        links: list | None = None,
    ) -> dict:
        """Save one note and return the stored record.

        Raises ValueError on empty text. Decision fields
        (``policy_key`` and friends) work exactly as in the CLI, so
        :meth:`resolve` can answer point-in-time questions over notes
        saved here. ``links`` names other notes (id or unique prefix)
        this note is related to, for the memory graph; an unknown link
        raises ValueError and nothing is saved. ``supersedes`` names
        the outdated note(s) this note replaces (one id or prefix, or
        a list of them; plain notes too, no ``policy_key`` needed):
        replaced notes are stamped ``superseded_by`` and excluded
        from :meth:`recall` by default, while :meth:`resolve` still
        uses them as point-in-time evidence. An unknown supersedes
        id raises ValueError and nothing is saved.
        """
        resolved_links = []
        for link in links or []:
            target = store_mod.find(self.store_path, link, passphrase=self._passphrase)
            if target is None:
                raise ValueError(f"no unique note with id {link!r}")
            resolved_links.append(target["id"])
        raw_supersedes = supersedes if isinstance(supersedes, (list, tuple)) else [supersedes]
        resolved_supersedes = []
        for item in raw_supersedes:
            if not item:
                continue
            target = store_mod.find(self.store_path, item, passphrase=self._passphrase)
            if target is None:
                raise ValueError(f"no unique note with id {item!r}")
            if target["id"] not in resolved_supersedes:
                resolved_supersedes.append(target["id"])
        return store_mod.append(
            self.store_path,
            text,
            tags=tags,
            session=session or self.session,
            policy_key=policy_key,
            scope=scope,
            effective_from=effective_from,
            valid_until=valid_until,
            supersedes=resolved_supersedes,
            links=resolved_links,
            passphrase=self._passphrase,
        )

    def recall(
        self,
        query: str,
        *,
        limit: int = 5,
        session: str | None = None,
        tag: str | None = None,
        semantic: bool = False,
        hybrid: bool = False,
        embed: bool = False,
        embedder=None,
        graph: bool = False,
        include_superseded: bool = False,
    ) -> list:
        """Return up to ``limit`` notes matching ``query``, best first.

        Same BM25 plus recency ranking as ``agent-memory recall``.
        ``hybrid=True`` fuses BM25 and TF-IDF semantic rankings, plus
        the embedding ranking when the optional embeddings extra is
        installed or an embedder is injected. ``embed=True`` ranks by
        local embedding similarity and raises
        ``embeddings.EmbeddingsUnavailable`` without the extra.
        With ``graph=True`` the matches are followed by their memory
        graph neighbours (explicit links and shared tags), marked with
        ``_graph_via`` and ``_graph_weight``; expansion runs over the
        whole store, not only the filtered records. Outdated notes
        (superseded by a newer note) are excluded unless
        ``include_superseded=True``.
        """
        all_records = self._records()
        records = self._filter(all_records, session, tag)
        filtered = session is not None or tag is not None
        if filtered and not include_superseded:
            # Outdated state comes from the whole store: a successor
            # outside the session/tag filter still replaces its note.
            outdated = conflict_mod.superseded_ids(all_records)
            records = [r for r in records if str(r.get("id", "")).strip().lower() not in outdated]
        # The index sidecar covers the whole plain store; filtered or
        # encrypted recall keeps the full scan over the filtered set.
        # Unfiltered recall hands search the full store, so its own
        # superseded exclusion keeps index positions aligned.
        store_path = self.store_path if not filtered and not self._passphrase else None
        seeds = search_mod.recall(
            records,
            query,
            limit=limit,
            semantic=semantic,
            hybrid=hybrid,
            embed=embed,
            embedder=embedder if embedder is not None else self._embedder,
            store_path=store_path,
            include_superseded=include_superseded or filtered,
        )
        if graph:
            expanded = graph_mod.expand(all_records, seeds)
            if not include_superseded:
                outdated = conflict_mod.superseded_ids(all_records)
                expanded = [
                    r for r in expanded if str(r.get("id", "")).strip().lower() not in outdated
                ]
            return expanded
        return seeds

    def extract(
        self,
        text: str,
        *,
        dry_run: bool = False,
        tags: list | None = None,
        session: str | None = None,
        source: str | None = None,
        extractor=None,
        use_ollama: bool = True,
        fallback: bool = True,
        model: str | None = None,
        ollama_url: str | None = None,
    ) -> dict:
        """Extract facts from conversation `text` and save each as a note.

        Uses a local Ollama model when reachable (no API key, nothing
        leaves the machine) and falls back to a rule heuristic when it
        is not, unless ``fallback=False``. ``use_ollama=False`` forces
        the rules; an injected ``extractor`` callable replaces both.
        Saved notes are tagged ``extracted`` (plus any `tags` and the
        extractor's own tags) and carry ``source`` / ``extract_method``
        fields. With ``dry_run=True`` nothing is saved, so the facts
        can be previewed first. Returns ``{"method", "model", "facts",
        "saved"}`` where ``saved`` holds the stored records (empty on
        a dry run). Raises ValueError on empty text and
        ``extract.ExtractionUnavailable`` when Ollama is required but
        unreachable.
        """
        result = extract_mod.extract_facts(
            text,
            extractor=extractor,
            use_ollama=use_ollama,
            fallback=fallback,
            url=ollama_url,
            model=model,
        )
        saved = []
        if not dry_run:
            for fact in result["facts"]:
                saved.append(
                    store_mod.append(
                        self.store_path,
                        fact["text"],
                        tags=["extracted", *(tags or []), *fact["tags"]],
                        session=session or self.session,
                        passphrase=self._passphrase,
                        extra={
                            "source": source or "extract",
                            "extract_method": result["method"],
                        },
                    )
                )
        return {**result, "saved": saved}

    def similar(
        self,
        text: str,
        *,
        limit: int = 5,
        threshold: float = 0.3,
        tags: list | None = None,
        include_superseded: bool = False,
    ) -> list:
        """Active notes similar to `text`, most similar first.

        Conflict detection helper: before saving a new fact, check
        which current notes it overlaps; when one is outdated by the
        new fact, save with ``remember(..., supersedes=<id>)``.
        Each item is ``{"note", "similarity", "shared_tokens"}``.
        """
        return conflict_mod.similar_notes(
            self._records(),
            text,
            limit=limit,
            threshold=threshold,
            tags=tags,
            include_superseded=include_superseded,
        )

    # Alias naming the use case: similar active notes are the
    # conflict candidates a new note may need to supersede.
    conflicts = similar

    def graph(self, note_id: str, *, depth: int = 1) -> list:
        """Memory graph neighbours of one note, best first.

        Each item is ``{"note": record, "depth": hops, "weight": w,
        "via": [...]}``. Raises ValueError for an unknown id.
        """
        return graph_mod.neighbours(self._records(), note_id, depth=depth)

    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        session: str | None = None,
        tag: str | None = None,
    ) -> list:
        """Substring search over note text, same ranking as the CLI."""
        records = self._filter(self._records(), session, tag)
        return search_mod.search_text(records, query, limit=limit)

    def list(
        self,
        *,
        limit: int | None = None,
        session: str | None = None,
        tag: str | None = None,
    ) -> list:
        """Return notes in stored order, optionally filtered and limited."""
        records = self._filter(self._records(), session, tag)
        if limit is not None:
            records = records[-limit:] if limit > 0 else []
        return records

    def count(self, *, session: str | None = None, tag: str | None = None) -> int:
        """Count notes, optionally filtered by session or tag."""
        return len(self._filter(self._records(), session, tag))

    def resolve(
        self,
        policy_key: str,
        *,
        at: str | None = None,
        scope: str = "all",
        as_of: str | None = None,
    ) -> dict:
        """Resolve one decision at a point in time.

        Returns the same dict as ``agent-memory resolve``: status
        ``resolved``, ``ambiguous`` or ``insufficient_evidence``.
        """
        return resolve_mod.resolve(self._records(), policy_key, at=at, scope=scope, as_of=as_of)
