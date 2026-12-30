# Changelog

Notable changes to agent-memory-mini are recorded here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- `export --format xml` writes selected notes and their tags as one XML document (#397).
- `count --after DATE --before DATE` counts notes in an inclusive UTC date range.
- `graph --format mermaid` exports all notes or a selected note's
  neighbours as a Mermaid flowchart, including isolated note IDs and
  edge reasons and weights; JSON and DOT output are unchanged.
- Return a JSON deletion summary from `forget --format json`.
- Sort `search` matches by relevance, newest stored, or title with `--sort`.
- Sort `workspace list` by name, store path, or current workspace with `--sort`.
- Print just a resolved decision with `resolve --value-only`.
- `export --sort date` and `export --sort title` order the exported notes, oldest first or alphabetically by title. Without `--sort` the store order is kept (#438).
- `summary --format csv` exports summary counts in `section,name,count` columns.
- `import --tags TAGS` adds a comma-separated list of tags to each imported note.
- `extract --limit N` caps the number of facts previewed or saved.
- `stats --format markdown` renders the complete statistics report as Markdown.
- `show ID --format yaml` prints the full note as YAML 1.2, also available through `open` (#398).
- `edit --add-tag TAG` adds a tag without replacing the note's existing tags.
- `backups --json` lists backup names, UTC modification dates and sizes as JSON.
- `export --limit N` exports the first N notes that pass the filters.
- `import --session NAME` assigns every imported note to one session.
- `edit --quiet` updates the note without printing the result.
- `sessions --limit N` shows the first N sessions after sorting.
- `remember --quiet` saves the note without printing it. Warnings and errors still go to stderr.
- `config show <key>` prints a single effective setting (`store` or `session`) as text or JSON (#443).
- `stats --by-session` lists just the note counts per session and works with `--days`, `--top` and `--json` (#394).
- `sync --dry-run` previews a sync from the last fetched branch without contacting the remote or changing the store (#445).
- `graph --session NAME` limits JSON neighbours and DOT graphs to one session (#436).

- One-command setup: `agent-memory start` creates the store,
  detects and configures MCP clients (Claude Code, Cursor, VS Code,
  Codex), installs the auto-capture hooks, and saves one welcome
  note into an empty store so `agent-memory ask` works straight
  away - the same work as `init --setup --hooks`, in one easy word
  for students and new users. Safe to run again: existing configs
  and notes are left unchanged and the welcome note is never added
  twice. `--dry-run` prints the plan and writes nothing, `--no-note`
  skips the welcome note, and `--clients`, `--project`, `--home`
  and `--stop` pass through to the setup and hooks steps. Created
  by Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.
- Plain-language CLI aliases for the everyday commands, with exactly
  the same options and store: `save` for `remember`, `ask` for
  `recall`, `delete` for `forget`, `all` for `list`, `find` for
  `search`, `tell` for `summary`, `download` for `export`, `upload`
  for `import`, `how-many` for `count`, `overview` for `stats`,
  `check` for `doctor`, `change` for `edit`, `open` for `show`,
  `labels` for `tags`, `groups` for `sessions`, `copy` for `backup`
  and `bring-back` for `restore`. Both names stay available - the
  easy forms are simpler for students and new users, the original
  names stay for scripts and existing habits. Help and shell
  completion (bash, zsh, fish, powershell) list both. Created by
  Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

- Nushell completion: `agent-memory completion nushell` generates an
  importable module with native completion declarations for commands,
  aliases, nested commands, flags, choices and paths.

## [0.15.0] - 2026-12-26

### Added

- Pilot pack guide (`docs/PILOT-PACK.md`,
  `examples/packs/pilot_metrics.py`,
  `examples/packs/pilot_checklist.example.json`): shadow mode first
  for sector pack pilots - the pack records would-have actions while
  humans keep deciding - with a 22-item checklist across discovery,
  data and security, shadow run, review and go or no-go, a metrics
  script computing flag rate, precision, recall, false positive and
  false negative rates, label coverage and latency percentiles from
  human-labelled events (unknown labels never enter the confusion
  matrix), example thresholds to agree before a pilot, a weekly
  review cadence and the gate for leaving shadow mode. Synthetic
  data by default, no network, no API key, nothing enforced and no
  compliance or production claim. Created by Umesh Tharuka
  Malaviarachchi at Histic and Xylos Labs.
- Sector pack demo (`examples/packs/demo_packs.py`,
  `docs/DEMO-PACKS.md`): a runnable bank, SOC and coding demo on
  synthetic data only. The bank pack loads from the example JSON
  manifest, SOC and coding use the built-in reference packs, all
  three seed schema-checked records into one store (temporary by
  default, `--store` to keep them), answer one recall question per
  sector, and a guardrail probe shows a `password` field being
  refused before save. `--sector` and `--json` options included.
  No network, no API key, no real customer or incident data, and no
  compliance or production claim. Created by Umesh Tharuka
  Malaviarachchi at Histic and Xylos Labs.
- Pack SDK (`agent_memory.packs`, `docs/PACK-SDK.md`): sector packs as
  versioned, validated manifests on the open-source core - templates,
  record schemas with required and optional fields, policies with
  retention and human-decision flags, hard limits and declarative
  connector specs, a pack registry, JSON manifest load and strict
  validation, and explicit entry-point discovery
  (`agent_memory.packs`) for trusted pack packages. Applying a pack to
  a `Memory` handle schema-checks records, refuses credential-shaped
  fields, and tags and session-scopes them through the normal core
  write path, so redaction and encryption behave as for plain notes.
  Reference packs for coding, SOC and university ship built in, with
  `agent-memory packs list`, `packs show NAME` and
  `packs validate PATH` on the CLI (each with `--json`), a custom-pack
  example and a synthetic bank example manifest in `examples/packs/`.
  The SDK runs no connectors, makes no network calls and claims no
  sector compliance; plain notes and existing behaviour are unchanged.
  Created by Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

## [0.14.0] - 2026-12-26

### Security

- Supply-chain pinning and posture reporting: every GitHub Action in every workflow is pinned to a full commit SHA with a version comment (Dependabot proposes bumps), a weekly OpenSSF Scorecard workflow publishes SARIF to the Security tab and the public Scorecard API, and `docs/SECURITY-SETTINGS.md` is the maintainer checklist for the protections that live in GitHub settings rather than files (branch protection, secret scanning with push protection, Dependabot security updates, private vulnerability reporting, signed-commit trade-offs).
- `SECURITY.md` rewritten to match the current surface: it previously said there is no server and no network, which stopped being true when `serve`, the dashboard, Ollama extraction, Postgres and git sync landed. It now scopes each surface, warns that the dashboard URL is a credential, and states the redaction, passphrase and untrusted-store limits plainly.
- Deterministic property/fuzz-style tests (`tests/test_fuzz_properties.py`, seeded, no new dependency) pin security invariants: redaction never leaves a generated secret behind and is idempotent, secret scanning never reports values, tampered or wrong-passphrase ciphertext never decrypts, absurd PBKDF2 iteration counts are refused, unknown tokens never gain a role, git store merges never lose an added note, extracted facts stay capped and deduped, and server limit parameters stay bounded.
- Signed, verifiable releases: the PyPI publish workflow now creates a GitHub build-provenance attestation for the built distributions (in addition to PyPI Trusted Publishing attestations), the MCP Registry workflow installs a pinned `mcp-publisher` version over HTTPS instead of tracking `latest`, and `docs/RELEASING.md` documents the OIDC release path and how anyone can verify a downloaded wheel.
- Dependency and CI supply-chain tightening: CI runs with a read-only token, checkouts no longer persist credentials, workflow tool installs are version-bounded (`build`, `pip-audit`, dev tools), Dependabot groups updates with a 7-day cooldown, the security workflow also runs when any workflow or Dependabot config changes, and CODEOWNERS covers workflows, `pyproject.toml` and `SECURITY.md`.
- Security audit hardening: `serve` caps request bodies at 1 MB and result limits at 500, rejects non-string text/session values, sends `nosniff`/`no-store` headers, times out idle connections, and now actually wires the opt-in audit log through `serve()`. Ollama extraction only accepts http/https URLs without embedded credentials and caps the model response at 1 MB. Git sync runs git with fsmonitor and repo-configured hooks disabled and the `ext::` transport refused, so a cloned store repo cannot run tracked code, and remote URLs starting with `-` are rejected.

### Added

- Recall speed, same rankings: hybrid recall no longer scores TF-IDF when an embedding ranking exists to fuse, the inverted index caches link neighbours, outdated ids, note epochs, BM25 length norms and prefix-expanded term frequencies on the loaded index object, prefix expansion no longer copies the vocabulary tail per query term, stemming and the embeddings availability check are cached, and embedding rows copy raw float32 bytes. On the LoCoMo retrieval benchmark (1,536 questions) the top-10 results are byte-identical before and after in BM25, semantic and hybrid modes (hybrid hit@10 stays 0.8066); the remaining hybrid latency is mostly the local embedding model itself.
- `recall --offset N` skips the first N ranked matches before applying `--limit` for paging (#407).
- `recall --min-score N` filters out weak matches before applying the result limit (#380).
- `search --offset N` skips the first N ranked matches after filters and before `--limit`, for paging (#406).
- `show <id> --format markdown` prints one note with its full metadata (#379).
- `tags --limit N` shows the first N tags after filtering by session and sorting (#378).
- `tags --min-count N` keeps tags used in at least N notes in the selected sessions, before `--limit` (#395).
- `edit --append TEXT` adds a line to an existing note and can be combined with `--tags` (#381).
- `edit --remove-tag TAG` removes one tag from an existing note and can be combined with `--text` or `--append` (#400).
- `sessions --json` prints session counts on one line and respects `--sort` (#373).
- `export --format txt` exports plain note text separated by blank lines for reading and sharing, without metadata (#377).
- `workspace list --json` prints the workspaces as a single-line JSON array of `name`, `store` and `current` for scripts (#374).

## [0.13.0] - 2026-12-25

### Added

- `config show --json` prints the effective store and session with their sources for scripts (#375).
- Plain text import: `import <file> --format txt` imports blank-line-separated plain text notes (preserving multiline content) using the default session and empty tags, with `--dry-run` support; default suffix detection is unchanged so `.txt` without `--format txt` still reads as JSONL (#382).
- `graph --format dot` exports the memory graph for Graphviz, optionally limited to a note and its neighbours with `--depth` (#376).
- JS/TS client package sketch (#278): `clients/js/` is a typed, zero-dependency client for `agent-memory serve` covering remember, recall, search, list and count, with configurable base URL and token and typed errors for 401, connection failures and other server answers. Hand-written `.d.ts` types, tests against a mock server, npm publishing out of scope.
- VS Code extension outline (#276): `editors/vscode/` adds Remember Selection (with a tags prompt) and Recall Notes (quick-pick) commands that shell out to the CLI, with `agentMemory.storePath` / `cliPath` / `session` settings and a clear error when the CLI is missing. Install from source; Marketplace publishing is out of scope. Tests run with plain `node --test`.
- CrewAI tool wrapper example (#275): `examples/crewai/` exposes remember, recall and search as CrewAI tools on the Python API, with clear names and JSON input schemas. Real `crewai.tools.BaseTool` instances when crewai is installed, plain offline tools with the same surface when it is not, so the demo and tests need no paid API key, no network and no new core dependency.
- MCP `remember` decision-fields parity (#260): the tool accepts `policy_key`, `scope`, `effective_from`, `valid_until` and `supersedes` like the CLI, so decisions saved over MCP are returned by `resolve` at the right point in time. Blank `policy_key`/`scope`, non-string or invalid dates, decision fields without a `policy_key`, `valid_until` not after `effective_from`, and blank or unknown `supersedes` ids are tool errors that save nothing; plain MCP `remember` is unchanged.
- `backup --list` lists the available backups beside the store, newest first, with creation dates and sizes, without creating a backup (#326).
- `list --sort title` orders notes alphabetically (case-insensitive, using the first text line when a note has no title); `--reverse` gives reverse alphabetical order (#324).
- Regression tests pin `stats --json` (valid single-line JSON, no extra prose on stdout, same data as the default output, empty store, `--days`/`--top` combinations); the flag itself shipped with `stats` in #219 (#296).
- Obsidian export: `export --format obsidian --out vault/` writes one Markdown file per note with YAML frontmatter (id, title, created, session, tags) into a vault directory, with safe slug-plus-ID filenames. `--out` is required and must be a directory (#297).
- Tag distribution: `stats --by-tag` lists each tag with its note count (count descending, then tag), reports untagged notes on an `(untagged)` line, and combines with `--days`, `--top` and `--json`. Default stats output is unchanged (#322).
- HTML export: `export --format html` writes a standalone HTML page with each note title or ID, timestamp, session, tags and text, with all note content HTML-escaped. Existing formats and defaults are unchanged (#323).
- `summary --smart`: an extractive summary of the most representative notes, ranked by TF-IDF centrality (cosine similarity to the centroid of the filtered notes, the same weighting as `recall --semantic`), with `--limit` capping how many notes are shown (default 5) and `--session`, `--tag` and `--days` filtering the notes ranked. Ranking is deterministic for the same store, an empty store exits with code 0, `--format markdown` renders the same notes as bullets, and plain `summary` output is unchanged (#283).
- Contradiction detection between decision notes: `doctor` now warns (exit code stays 0, like its other warnings) when two live decision notes share a `policy_key` with overlapping scope and validity period but different content, naming both note ids, and `conflicts` with no policy key reports every such contradiction in the store in the existing conflicts JSON shape. Superseded notes, expired notes and plain non-decision notes never warn; `conflicts <policy_key>` is unchanged (#282).
- Duplicate detection in `doctor`: exact duplicate notes (same text ignoring case, punctuation and whitespace, checked across the whole store) and near-duplicate pairs (TF-IDF cosine similarity of the note text at or above the documented 0.9 threshold) are reported as doctor warnings naming both note ids, with the similarity shown for near-duplicates; warnings alone keep the exit code at 0. As a large-store guard, the near-duplicate pairing covers only the most recent 1000 notes (#281).
- Auto-tag suggestion: `remember --suggest-tags` proposes tags that already exist in the store, ranked by TF-IDF relevance of each tag's notes to the new note text (`--suggest-tags-limit` caps the list, default 5), and saves nothing; the note is saved with the suggested tags only when the user explicitly adds `--apply-suggested-tags` (merged with any `--tags` given). Suggestions are deterministic for the same store and text, and an empty store or a store with no tagged notes prints a clear message and exits with code 0 (#280).

## [0.12.0] - 2026-12-24

### Added

- Local web dashboard: `agent-memory ui` opens a localhost page (127.0.0.1:8766) to search, edit, add and delete memories and to see the memory graph (explicit links plus shared tags) as a clickable visual. Local only: non-local bind hosts are refused, every request needs the generated token from the printed URL, mutations need a dashboard header (CSRF guard), the Host header must name this machine, and note text renders as text only. `--no-open` prints the URL without opening a browser. The Python API gains matching `Memory.update()` and `Memory.delete()`.

- Smart dedupe and supersede on save (opt-in): `remember --dedupe` returns the existing active note (marked `_deduplicated`) instead of saving an exact case/punctuation-insensitive duplicate in the same session, and `remember --supersede-similar` marks very similar active notes (token similarity 0.85 or more, same session or shared tag) as superseded by the new note, so outdated facts stop surfacing in recall while staying as point-in-time evidence. Same options on `Memory.remember(dedupe=..., supersede_similar=...)` and batch writes; auto-capture hooks now dedupe and supersede at a stricter 0.9 threshold. Defaults unchanged.

- Secret redaction before save: note text is scanned on every write path (CLI, API, MCP, hooks, import, queue and edit) and credential-looking values are stored as `[REDACTED]` - known token shapes (AWS, GitHub, OpenAI-style, Slack, JWT, private key blocks), `api_key = ...` / `password: ...` assignments including env-style names, bearer tokens, URL credentials and high-entropy tokens. The record carries `redacted_secrets` with the kinds found, never the values. Set `AGENT_MEMORY_REDACT_SECRETS=0` to opt out. A safety net, not a guarantee; `scan-secrets` still audits older notes.

- Token benchmark in the README: on LoCoMo (1,536 questions), recall top-10 context averages 535 tokens against 28,730 for full history (53.7x smaller) at hit@10 0.8066. Context size measurement only, not a bill saving claim; caveats are stated beside the numbers.

## [0.11.0] - 2026-12-24

### Added

- Auto-capture hooks: `agent-memory init --hooks` (combinable with `--setup`, `--stop` for every-turn capture, `--dry-run` to preview) merges SessionStart recall and SessionEnd auto-capture into `.claude/settings.json` with backups and preserved settings, and adds a git `post-commit` hook that remembers each commit without ever overwriting a foreign hook. New `hooks capture` reads the SessionEnd/Stop payload and transcript, extracts durable facts with the offline rule extractor (`--ollama` opts into the local model), skips facts already stored, and never blocks the session; `hooks capture-commit` dedupes by commit hash. Templates: `hooks install --auto-capture` and `hooks install --cursor`.
- Zero-friction setup: `agent-memory init --setup` detects installed MCP clients (Claude Code, Cursor, VS Code, Codex) by config file, config directory or binary on PATH and adds the agent-memory MCP server to each config, preserving existing settings, backing up every changed file to `<name>.bak`, skipping configs that do not parse, and doing nothing on a second run. `--dry-run` prints the plan and writes nothing; `--clients claude,cursor` configures named clients even when not detected. Plain `init` is unchanged.

- Security scanning in CI: a `security.yml` workflow runs pip-audit over the optional extras and dev tools plus CodeQL for Python (on dependency changes, weekly, and on demand), and Dependabot now watches pip and GitHub Actions weekly.
- `scan-secrets` command: flags notes whose text looks like a stored credential (AWS, GitHub, OpenAI-style, Slack, JWT, private key and generic `api_key = ...` shapes), printing note id and kind only, never the secret. Exit 0 when clean, 1 when findings exist, `--json` for scripts.
- Backup checksums: `backup` (and `backup --out`) now writes a `<backup>.sha256` sidecar, and `backup --verify` and `restore` check it when present, so even a tamper that keeps every line valid JSON is caught. Older backups without a sidecar verify exactly as before, and pruning/cleaning backups removes their sidecars too.
- Optional AES-256-GCM store encryption: `pip install "agent-memory-mini[encryption]"` plus `AGENT_MEMORY_ENCRYPTION=aesgcm` switches new writes to the v2 envelope (same PBKDF2-HMAC-SHA256 600,000-iteration key derivation); decryption reads v1 and v2 either way and the dependency-free v1 envelope stays the default. Decrypt also refuses absurd PBKDF2 iteration counts from a tampered envelope instead of burning CPU on them.
- `recall --format csv` writes ranked notes with the export header and semicolon-separated tags.
- Opt-in audit log for `serve`: set `AGENT_MEMORY_AUDIT_LOG` to a file path and every request appends one JSON line (time, method, path, status, role, client). Tokens, query strings and note text are never logged; off by default.
- Opt-in rate limiting for `serve`: set `AGENT_MEMORY_RATE_LIMIT` to a requests-per-minute budget per client (IP plus token) and over-limit requests get 429 with `Retry-After`; `/health` is never limited and limiting is off by default.
- Role-based bearer tokens for `serve`: `AGENT_MEMORY_TOKENS="reader:read,writer:write"` adds read-only and write tokens beside the existing single token, which keeps working unchanged as admin. A read token can call the GET endpoints but gets 403 on `POST /remember`; an unknown token still gets 401.
- Optional SQLite backend: point `--store` at a `.db`, `.sqlite` or `.sqlite3` path for indexed, transactional storage on larger stores (standard library only). JSONL stays the default and unchanged; SQLite stores cannot be encrypted.
- Scale options, all opt-in with defaults unchanged: optional Postgres backend (`pip install "agent-memory-mini[postgres]"` plus `AGENT_MEMORY_POSTGRES_URL`, notes as JSONB rows for shared multi-machine memory, explicit SQLite paths still win, back up with `pg_dump`); approximate LSH vector index for very large embedding stores (`AGENT_MEMORY_VECTOR_INDEX=1`, exact cosine stays the default); bounded LRU recall cache with TTL (`Memory(cache=True)`); durable write queue (`Memory.remember_queued` / `flush_queue`, spool file survives restarts, batch write in one store operation).
- Add `doctor --store-size` to show the selected store path and its size on disk.

### Changed

- README leads with the benchmark result (LoCoMo retrieval hit@10 0.8066, caveats linked), a one-line reproduce command, and the zero-friction `init --setup --hooks` start.

- README benchmark chart added (`docs/benchmark-chart.png`) with Zep Graphiti and Letta rows in the table.

- README refresh: benchmark table updated with the current-main LoCoMo result (hit@10 0.8066 vs Mem0 OSS infer=False 0.7331 in the same test, with the link caveat stated), framework plugin list added, embeddings install shown in Quick start, contributors welcome section expanded, and the demo GIF regenerated for the current version.

- Hybrid recall quality: reciprocal rank fusion now uses k=10 instead of 60 so the head of each ranking stays decisive, and when the embeddings extra is installed hybrid fuses BM25 with the embedding ranking only (TF-IDF double-counted the keyword signal against the one meaning-based ranking; without the extra it still fuses BM25 plus TF-IDF). Notes mentioning the capitalised names in the query get a boost, a share of a strong match propagates along explicit note links so a linked neighbour can surface beside it, and BGE embedding models get their recommended query instruction prefix (documents stay plain, injected embedders unchanged). On the LoCoMo retrieval benchmark (1,536 questions, same test as the Mem0 comparison in the agent-memory-benchmark repo) hybrid with embeddings improves from hit@10 0.7194 to 0.8066, ahead of Mem0 OSS at 0.7331 in that run; the benchmark ingest links each turn to the previous one, which the link propagation uses, so stores without links see the fusion and name-boost gains only.

## [0.10.0] - 2026-12-23

### Added

- Import Notion database exports with `import --format notion-csv`, including tags, sessions and dry-run previews (#298).

- Rename a workspace with `agent-memory workspace rename <old> <new>`: the store path is kept, renaming the current workspace updates the current pointer, and an unknown old name or an already-used new name (including the implicit `default`) fails with exit code 2 and changes nothing (#259).
- Edit a note in place in the TUI: pressing `e` on the selected note opens its text prefilled, Enter saves through the same store write path as CLI `edit` (id, timestamp, tags and session kept), Esc cancels with no change, and empty text is refused with a visible message; it works on the searched/tag-filtered list and keeps the selection on the edited note (#261).

- Check a backup's integrity without restoring it with `agent-memory backup --verify` (the newest timestamped backup beside the store, or a chosen file with `--out FILE`): prints the note count and exits 0 when valid, exits 2 for a missing or corrupt archive, and never modifies the store or the backup (#300).

- MCP `recall` tool accepts a `semantic` boolean argument to rank matches with TF-IDF cosine similarity over stemmed terms (mirroring `recall --semantic`), combining with existing filters while leaving default BM25 recall unchanged and rejecting non-boolean values or `exact: true` with an MCP tool error (#279).

- Conflict/update handling: `remember --supersedes <id>` (repeatable) now works on plain notes too, not only decisions, so a changed fact replaces the outdated note instead of competing with it. Replaced notes stay in the store stamped `superseded_by`/`superseded_at`, `recall` excludes them by default in every mode (`--include-superseded` brings them back), and point-in-time `resolve` still uses them as evidence for the past. New `similar "<text>"` command finds the active notes a candidate fact overlaps (token-overlap similarity, `--threshold`/`--tags`), so conflicts can be detected before saving. Python API: `Memory.remember(supersedes=...)` (one id or a list), `Memory.recall(include_superseded=...)`, `Memory.similar(...)` / `Memory.conflicts(...)`. MCP `remember` accepts `supersedes` as a string or list without a policy key, and MCP `recall` gains `include_superseded`.

- Fact extraction: `agent-memory extract` pulls short standalone facts out of conversation text (argument, `--from-file` or `--stdin`) and saves each as its own note tagged `extracted`, with `source` and `extract_method` fields for provenance; `--dry-run` previews without saving and `--json` prints the full result. A local Ollama model is used when reachable (no API key, nothing leaves the machine; `AGENT_MEMORY_OLLAMA_URL` / `AGENT_MEMORY_OLLAMA_MODEL` or `--ollama-url` / `--model` override the `http://127.0.0.1:11434` / `llama3.2` defaults), with an honest rule-based heuristic as fallback when Ollama is down; `--rules` forces the heuristic and `--no-fallback` fails instead. Python API: `Memory.extract(text, dry_run=..., extractor=...)`, where an extractor callable can be injected. The core stays dependency-free.
- Optional local embeddings: `pip install "agent-memory-mini[embeddings]"` adds fastembed (ONNX, no torch, no API key, model `BAAI/bge-small-en-v1.5` by default, override with `AGENT_MEMORY_EMBED_MODEL`), then `agent-memory recall --embed "car"` ranks notes by embedding cosine similarity so a note about a vehicle matches with no shared words, and `Memory.recall(embed=True)` does the same from Python (an embedder callable can also be injected). Note vectors cache in a `<store>.embed.bin` sidecar for plain unfiltered stores, keyed by note id and text hash; encrypted and filtered recall never write it. Without the extra, `--embed` fails with the install hint and `--hybrid` keeps its BM25 plus TF-IDF fusion; with the extra, `--hybrid` includes the embedding ranking automatically. The core install stays dependency-free.

- Hybrid recall: `agent-memory recall --hybrid` and `Memory.recall(hybrid=True)` fuse the BM25 keyword ranking and the TF-IDF semantic ranking with reciprocal rank fusion, so exact keyword matches and stemmed concept matches surface together. Default, semantic, fuzzy, regex and exact recall are unchanged.
- Persistent inverted index sidecar (`<store>.index.bin`) for plain unfiltered stores: BM25 and TF-IDF scores come from token postings instead of retokenising every note per query, keyed by store size and modification time with silent fallback to the full scan on any mismatch or corruption. Encrypted and filtered recall never use it. The Python API also caches parsed records while the store file is unchanged.

### Changed

- Recall latency: the index and embedding sidecars are now compact binary files (`<store>.index.bin`, `<store>.embed.bin`) instead of JSON, so a cold start parses arrays instead of a multi-megabyte JSON document; old `.index.json` / `.embed.json` sidecars are read once and migrated automatically. Embedding vectors are stored unit-normalised as float32 in one contiguous block and scored by dot product (through numpy when it is already imported, as fastembed brings it in; the core still imports nothing new), the embedding cache is trusted by store fingerprint like the index instead of re-hashing every note per query, exact-token tie-breaks are only computed for tied scores, and recency timestamps are parsed once and cached. On the LoCoMo retrieval benchmark (1,536 questions, hit@10 unchanged at 0.7194 for hybrid with embeddings) warm hybrid recall is now dominated by embedding the query itself, about 14 ms median on the largest conversation locally, down from about 260 ms mean before.

## [0.9.0] - 2026-12-21

### Added

- Memory graph v1: link notes with `remember --link <note-id>` (repeatable, stored as a `links` list), walk neighbours with `agent-memory graph <note-id> [--depth N]`, and expand recall with `recall --graph`, which appends graph neighbours marked `_graph_via`/`_graph_weight` ranked by a decayed score below the matches. Edges also come from shared tags computed at query time, weighted down as a tag gets common and ignored past half the store. Python API: `Memory.remember(links=[...])`, `Memory.graph(note_id)` and `Memory.recall(graph=True)`. Old notes without links work unchanged; no new dependencies.
- `tags --json` prints single-line JSON output for the `tags` listing command (#295).
- `recall --format jsonl` prints one JSON object per match and writes the same lines to `--out`. No matches produce an empty stream (#293).
- Self-hosted Docker deployment: a `Dockerfile` (python slim, non-root user, `/data` volume for the store, `/health` healthcheck, `agent-memory serve` on port 8765 with the token from `AGENT_MEMORY_TOKEN`) and a `docker-compose.yml` binding the port to `127.0.0.1` on the host, plus a README section with the security warning to set a real token and use a TLS reverse proxy before any public exposure.
- Search note text by pattern with `agent-memory search --regex "TODO|FIXME"`: the query is a case-insensitive regular expression over note text only, ranked by match count then newest stored first; the existing session, tag, date, limit and `--json` filters keep working, an invalid pattern fails with exit code 2, and plain `search` is unchanged (#257).

- MCP registry listing support: `server.json` for the official MCP registry, an `agent-memory-mini` console-script alias so `uvx agent-memory-mini mcp` works, and a publish workflow using GitHub OIDC.

### Changed

- Git sync conflict handling: when both sides diverged, notes merge by id as a union and the same note edited on both sides now resolves to the newest version (`updated_at`, stamped by `edit`, falling back to `recorded_at` then `timestamp`; a tie keeps the local version) instead of aborting the sync - the resolved ids are named in the sync summary and the older version stays in git history. A note deleted on one side but edited on the other is kept in its edited form. `sync --status` also reports the last fetch time (`last_fetch` in `--json`), and fetch/push failures name the likely cause (authentication, missing remote repository, or network) with the fix to try.

## [0.8.0] - 2026-12-21

### Added

- Import a Markdown export back with `agent-memory import notes.md --format markdown`: text, tags and session are preserved, `.md` is auto-detected, malformed sections are reported by line number and skipped (#253).
- Runnable LangChain memory adapter example under `examples/langchain/` wrapping `agent_memory.Memory` with `load_memory_variables` / `save_context`, a short README, and offline fake-chain tests requiring no API key and adding no core dependency (#274).
- Expire a note after a relative span with `agent-memory remember "text" --expires 7d` (also `12h`, `30d`, `2w`): the computed `valid_until` is stored for plain notes and decision notes alike, so `resolve` and retention honour it exactly as with `--valid-until`; an invalid span (`7`, `d7`, `0d`, `-3d`) or combining `--expires` with `--valid-until` fails with exit code 2 (#250).
- Generate PowerShell 7 completions for subcommands, flags and file paths with `agent-memory completion powershell` (#263).

- Serve the store over local HTTP with `agent-memory serve`: stdlib server bound to 127.0.0.1:8765 by default (`--host`, `--port`), bearer token auth on every endpoint except `/health` (`--token`, `AGENT_MEMORY_TOKEN`, or generated and printed at startup), JSON endpoints `POST /remember`, `GET /recall` (with `semantic=true`), `/search`, `/list` and `/count` reusing the Python API, a warning on non-localhost binds, and clean Ctrl-C shutdown (#277).

- Rank recall by meaning with `agent-memory recall --semantic "query"`: TF-IDF cosine similarity over stemmed note terms (deploying, deployment and deployed all match), computed locally from the filtered store with no embeddings and no model download, so a note covering every query concept outranks one repeating a single keyword; it combines with `--session`, `--tag`, `--days`, `--limit`, `--sort` and the output formats, an empty query lists newest first, and default keyword recall is unchanged.
- Public Python API: `from agent_memory import Memory` embeds the store in other tools without shelling out, with `remember`, `recall`, `search`, `list`, `count` and `resolve` over the same store resolution rules as the CLI and no new dependencies.

- Rotate timestamped backups with `agent-memory backup --keep N`: after writing a backup only the newest N stay, older ones are deleted and listed, and `--keep 0` or a negative value fails with exit code 2 and writes nothing (#256).
- Rename a session across every note with `agent-memory sessions rename <old> <new>`; `--dry-run` previews the count, a missing session or the same name exits 0 without changes, and the config session name is not rewritten (#254).
- Filter notes by any of several tags with `agent-memory list --tags-any a,b` (OR, case-insensitive, trimmed); each matching note appears once, it combines with `--tags` and with `--limit`, `--days`, `--reverse` and `--json` (#251).
- Limit the session and tag breakdowns with `stats --top N`. The new `other` object reports the omitted counts when the limit is used. Totals and daily counts stay unchanged (#262).
- Page through notes with `agent-memory list --offset N`: it skips the first N selected notes before `--limit` applies, so `--limit` plus `--offset` walks to older pages; it combines with `--reverse`, `--tag`, `--tags`, `--days` and `--json`, an offset past the end prints an empty list and exits 0, and a negative offset fails with exit code 2 (#252).
- Print recall matches as Markdown with `agent-memory recall "query" --format markdown`, one section per match with timestamp, session, tags and full text; `--out` writes the Markdown to a file, empty results print `No matching notes.` and exit 0, and `--json` cannot be combined with the Markdown format (#248).

### Changed

- `config set` names the config file in validation errors and warns when the store directory is missing without blocking the save (#258).

## [0.7.0] - 2026-12-20

### Added

- Filter the TUI note list by tag: press `t`, type a tag (the prompt lists the tags in the store), and Enter to show only notes with that tag; the header shows the active filter, empty Enter or Esc clears it, and it combines with search (#224).
- Expose `search`, `count` and `tags` as MCP tools from `agent-memory mcp`, mirroring the CLI: `search` uses the CLI ranking with `session`, `tag`, `limit`, `days`, `after` and `before` arguments, `count` supports `session`, `tag` and `days` filters and returns `{"count": N}`, and `tags` returns tag counts with optional `session` and `sort` (`count` or `name`) arguments; invalid arguments return an MCP tool error (#222).
- Rename a tag on every note with `agent-memory tags rename <old> <new>` for bulk tag cleanup: the changed count is printed, renaming into an existing tag merges and deduplicates, `--dry-run` previews without changes, and a missing tag prints a clear message and exits with code 0 (#220).
- Check a git-backed store without syncing with `agent-memory sync --status`: it reports the branch, ahead/behind counts versus the last fetched `origin` branch, and whether the working tree is clean, without fetching, pulling, pushing, or committing; add `--json` for single-line JSON (#223).
- Structure recurring notes with `agent-memory remember --template decision|bug|meeting`: the template puts the text on its first line, adds headings to fill in later, and applies its default tag unless `--tags` overrides it. `remember --template list` shows the templates and saves nothing, and an unknown template name fails with exit code 2 listing the valid names (#221).
- Warn in `agent-memory doctor` on future-dated notes (with their ids and timestamps) and on notes with empty or whitespace-only text (with their ids); warnings alone keep the exit code at 0, corrupt lines still exit non-zero, and `doctor --fix` leaves warned notes unchanged (#218).
- Show store insights with `agent-memory stats`: total notes, sessions, tags, decision notes, oldest and newest note dates, and store file size, plus counts by session, tag and UTC day. `--days N` limits the counts to the last N days and shows notes per day in that window, `--json` prints the same data as single-line JSON, and an empty store prints zeros and exits 0 (#219).
- Save note text from a UTF-8 file with `agent-memory remember --from-file FILE`, with `--tags`, `--session` and the decision flags working as usual; giving both a text argument and `--from-file`, a missing file, or an empty file fails with a clear error and exit code 2 (#213).
- Remove a saved `store` or `session` setting with `agent-memory config unset <key>`: the key is removed from every config file that sets it, unsetting a key that is not set exits 0 and changes nothing, and an unknown key fails with exit code 2 (#215).
- Print the active workspace and its store with `agent-memory workspace current`, or as single-line JSON with `--json`; with no workspace configured as current it says so and exits 0 (#216).
- Write a store backup to a chosen path with `agent-memory backup --out FILE`, creating parent directories and refusing to overwrite an existing file unless `--force` is passed (#217).
- Export a plain list of notes with timestamps, sessions, tags and text using `export --format markdown` (#212).
- Filter notes by date before ranking with `agent-memory search --days`, `--after` and `--before`. As in `list` and `recall`, `--days` sets an inclusive lower bound and keeps future-dated notes (#214).
- Add `agent-memory completion fish` to complete subcommands, flags and file paths in Fish (#211).
- Support `--session` and `--tag` filters (case-insensitive) on `agent-memory count` and combine them with `--days` (#180).
- Import `.csv` notes by column name, with `--dry-run` counts and line numbers for skipped rows (#225).
- Repair safe store problems with `agent-memory doctor --fix`: a missing trailing newline, duplicate ids (the first keeps its id, the rest are reassigned), and unparseable timestamps (replaced with a fallback from file order), backing up the store first; problems it cannot fix safely are reported, not changed (#159).

## [0.6.0] - 2026-12-13

### Fixed

- Make the TUI delete confirmation explicit: only lowercase `y` deletes the selected note; any other key cancels without changing the store.

### Added

- Load memory automatically in Claude Code with session hooks: `agent-memory hooks install` prints the JSON snippet to paste into `.claude/settings.json`, `hooks session-start` prints the session's most relevant notes (same ranking as `recall`, exit 0 on an empty store), and `hooks session-end` prints a handoff brief in the same format as `export --format handoff` (#150).
- Search note text with `agent-memory search <query>`, ranked best match first (more distinct query words, then the exact phrase, then more occurrences, then newest first), with `--session`, `--tag` and `--limit` filters and single-line `--json` output; no match prints a clear message and exits with code 0 (`[]` with `--json`) (#157).
- Rank `recall` by BM25 relevance by default (`--sort relevance` is an alias for `--sort score`): term frequency saturates, rare query words weigh more than common ones, and long notes are normalised down, with the existing recency bonus kept on top; `--exact` still matches only the exact phrase and `--sort recency` still sorts by time (#153).
- Consolidate one session's notes with `agent-memory consolidate --session NAME`: decision notes become one consolidated decision note per `policy_key` and `scope`, keeping the latest source's `effective_from` and `valid_until` so `resolve` answers with it, plain notes become one plain consolidated note, the consolidated ids are printed, and the originals are kept unless `--delete-originals` is passed; a missing or empty session exits with code 2 (#152).
- Expire old notes by age with `agent-memory retention --older-than 180d`: `--dry-run` prints how many notes would expire and changes nothing, `--archive` moves them to the archive file next to the store (the same file and format as `compact`) and removes them from the store, and `--delete` removes them only with `--yes` (without it, the count is previewed). A decision note whose `valid_until` is still in the future is never expired. `--archive` refuses on an encrypted store, because the archive file is plain JSONL (#155).
- Restore the store from a backup file with `agent-memory restore <backup-file>`: the backup is validated first and a corrupt file is refused, confirmation is required unless `--yes` is passed, and the current store is backed up before it is replaced so the restore can itself be undone (#156).
- Prune empty or stale sessions with `agent-memory sessions prune --older-than 30d` or `--empty`: `--dry-run` (or omitting `--yes`) only lists what would be deleted, `--yes` deletes it, and the session named in the config file is never pruned (#158).
- Rotate the store passphrase with `agent-memory encrypt --change-passphrase`: it prompts for the current passphrase, then the new one twice, and re-encrypts the store in place. A wrong current passphrase exits with code 2 and leaves the store untouched. For non-interactive use, set `AGENT_MEMORY_PASSPHRASE` to the current passphrase and `AGENT_MEMORY_NEW_PASSPHRASE` to the new one (#177).
- Expose MCP resources and a prompt from `agent-memory mcp`: `memory://notes`, `memory://sessions`, `memory://tags` and `memory://note/<id>` (unknown ids return an MCP error), plus a `handoff` prompt with an optional `session` argument that returns the same brief as `export --format handoff` (#154).
- Preview a compaction in full with `agent-memory compact --before DATE --dry-run`: the JSON report now carries a flat `would_archive_count` and `would_archive_ids`, and with `--delete-originals` also `would_delete_originals`, `would_delete_originals_count` and `would_delete_originals_ids`, while changing nothing and keeping `archived` at 0 (#175).
- Explain why a point-in-time decision was chosen, ambiguous, or unavailable with `agent-memory resolve --explain` (#174).
- Remove named workspaces with `agent-memory workspace remove <name>`, refusing to remove the currently active workspace or an unknown name (#176).
- Inspect the effective store and session (with source) using `agent-memory config show`, and update `store` or `session` in the config file using `agent-memory config set <key> <value>` (#173).
- Preview JSONL imports without modifying the store using `agent-memory import <file> --dry-run`, printing the count of valid notes and skipped line numbers (#171).
- List timestamped store backups with `agent-memory backups` and prune old files with `--clean --older-than 30d --yes`. Omit `--yes` to preview the deletion (#179).

## [0.5.0] - 2026-12-06

### Added

- Delete notes by tag with `forget --tag <tag>`: without `--yes` it previews how many notes would be deleted, with `--yes` it deletes them and prints the count; a record id and `--tag` (or `--tag` and `--before`) together fail with a clear error (#11).
- Warn on `remember` when the same text (case-insensitive, trimmed) was already saved in the last 24 hours: a warning with the existing note id and timestamp goes to stderr and the note is still saved; `--no-duplicate-check` skips the warning (#7).
- Print `summary` as Markdown headings and bullet lists with `--format markdown`; the default output stays JSON (#10).
- Match recall keywords by prefix: a query word of at least 3 letters matches words it starts (`log` finds `login`, `logout` and `logs`), with an exact match ranking above a prefix match at an equal score; shorter words must match exactly (#6).
- Import notes from a JSONL file with `agent-memory import <file>`; valid records are appended with fresh ids, keeping their text, tags and session, while invalid lines are reported by line number on stderr and skipped (#5).
- Print `recall`, `list`, or `summary` results as single-line JSON with `--json`; the default output stays indented (#13).
- Set the default store and session with a config file, `.agent-memory/config.json` in the project directory or `~/.config/agent-memory/config.json` globally (override with `AGENT_MEMORY_CONFIG`); `--store` / `--session` beat the config, which beats the defaults, and invalid JSON fails with a clear error and exit code 2 (#12).
- Update a note by id (or unique prefix) with `edit <id> --text ... --tags ...`; at least one of `--text` and `--tags` is required, and the id and timestamp are kept (#8).
- Lock the store file for every write, so concurrent `remember` calls from two processes both land with no lost or half-written lines; a lock that cannot be taken within 5 seconds (or `AGENT_MEMORY_LOCK_TIMEOUT`) fails with a clear error and exit code 2 instead of hanging (#33).
- Save the `recall` or `summary` JSON result to a file with `--out`, writing the exact JSON that is printed and creating parent directories when needed (#14).
- Delete every note in one session with `forget --session NAME`: without `--yes` it previews how many notes would be deleted and deletes nothing; with `--yes` it deletes only that session's notes and prints the count. Giving more than one forget target (record id, `--before` or `--session`) fails with exit code 2 (#42).
- Back up the store file to a UTC-timestamped copy with `agent-memory backup` (#15).
- Validate the JSONL store line by line with `agent-memory doctor` (#39).
- Document MCP server config examples for Claude Desktop, Cursor, VS Code and Gemini CLI in the README.

### Fixed

- Normalize tags on remember: mixed-case and spaced tags are lowercased, stripped, deduplicated and sorted, empty tags are dropped, and notes stored before this change are read back normalized too, so `recall`, `list`, `export`, `tags` and `summary` all agree on one spelling (#59).
- Fix the Windows CI run: skip the curses-based TUI tests on Windows (no `_curses` module) and fix Windows-only path-separator and read-only-file test failures, so the full suite passes on Windows (#148).

## [0.4.0] - 2026-12-03

### Added

- Encrypt the store at rest with `init --encrypt`, `encrypt` and `decrypt` (#122). An encrypted store prompts for a passphrase, or uses `AGENT_MEMORY_PASSPHRASE`; a wrong passphrase errors without changing the file. Stdlib-only construction (PBKDF2-HMAC-SHA256, HMAC counter mode, encrypt-then-MAC), documented in `src/agent_memory/crypto.py`.
- Manage named per-project stores with `agent-memory workspace add|use|list`; the current workspace's store is used by all commands, config lives in `~/.config/agent-memory/workspaces.json` (#121).
- Search notes tolerantly with `recall --fuzzy`, so a small typo still matches, and by pattern with `recall --regex`, a case-insensitive regular-expression search over note text (#116).
- Browse, search, add and delete notes in an interactive terminal UI with `agent-memory tui` (stdlib curses, no new dependency) (#123).
- Summarise notes dated before a given date with `agent-memory compact --before DATE`: one summary note per session (or per tag with `--group-by tag`), originals copied to a `.archive.jsonl` file next to the store and kept in the store unless `--delete-originals` is passed; `--dry-run` previews without changing anything (#115).
- Export a markdown handoff brief for the next agent session with `export --format handoff`, covering the last 7 days by default (`--days` controls the window), with recent decisions, notes by session, top tags, and unresolved `resolve` ambiguities; an empty store gives a clear empty brief (#114).
- Serve the store as an MCP server with `agent-memory mcp`, exposing remember, recall, resolve, list and summary as tools over stdio (#113).
- Git-backed sync: `init --git` keeps the store in a git repo with one commit per write, and `agent-memory sync` pulls and pushes it to a remote, merging notes added on both sides and reporting a same-note edit as a conflict instead of overwriting it (#118).
- Weight recall results by recency as well as keyword count, so a recent note can outrank an older note with one more keyword hit (#117).
- Check decision notes for contradictions with `agent-memory conflicts <policy_key>`, listing each conflicting pair with both source ids and the overlap window, ignoring superseded notes (#124).

### Changed

- Run the CI test suite on `windows-latest` (Python 3.12) in addition to `ubuntu-latest` (#40).

## [0.3.0] - 2026-12-03

### Fixed

- Reject non-positive `--days` on `list` and `summary` with the same error and exit code as `recall` and `export` (#103).
### Added

- Document the store file format in STORE.md (#102).
- Choose CSV columns and their order with `export --columns` (#101).
- Sort `sessions` output by count or name with `--sort` (#99).
- Clear the store with `agent-memory init --force --yes`; without `--yes` it previews how many notes would be cleared (#98).
- Count only recent notes with `count --days` (#97).
- Print just the note text with `agent-memory show --format text` (#96).
- Filter exported notes by an inclusive UTC date range with `export --after` and `--before` (#95).
- Filter exported notes by all listed tags with `export --tags` (#94).
- Print a bash or zsh completion script with `agent-memory completion bash|zsh` (#82).

### Changed

- Enforce ruff formatting in CI (#30).

## [0.2.0] - 2026-12-02

### Added

- Look up one decision at a point in time with `agent-memory resolve` (#104).
- Record decision fields on `remember` with `--policy-key`, `--scope`, `--effective-from`, `--valid-until`, and `--supersedes` (#104).
- Filter exported notes to a rolling window with `export --days` (#76).
- Search note text for a case-insensitive exact phrase with `recall --exact` (#77).
- Filter `list` by an inclusive UTC date range with `--after` and `--before` (#75).
- Sort `tags` output by count or name with `--sort` (#79).
- Add `agent-memory count` to print `{"count": N}` with optional `--session` and `--tag` filters (#78).
- Create the store with `agent-memory init` and print its path (#60).
- Filter `recall` by session or tag before scoring matches (#23).
- Export notes to CSV (#24) or JSON Lines (#35).
- Filter `list` to a rolling window with `--days` (#26).
- Read one note by ID or unique prefix with `agent-memory show` (#74).
- Document a session-handoff example, recall filters, and export in the README (#25).
- Add SECURITY.md and a Code of Conduct, and document a `resolve` example in the README (#106).
- Add a pre-commit config with ruff and basic hooks (#107).

### Changed

- Add ruff, mypy, and pytest-cov to the dev extra; CI quality gates now run lint, type checks, and coverage with a 90% fail-under threshold.
- Measure coverage in the CLI subprocesses too, so `__main__.py` is covered by `pytest --cov`.
- Run CI on Python 3.10, 3.11, 3.12, and 3.13 with ruff and mypy jobs and a 90% coverage gate.

### Fixed

- Accept a unique note ID prefix in `forget --dry-run` (#100).
- Remove dead code after `return` in `store.append()` (the file-write block repeated verbatim below the return).
- Fix `for` loop variable reuse in `store.load_all()` (PLW2901).
- Write export output with a context manager in `cmd_export()` (SIM115).
- Pass explicit `check=False` to `subprocess.run` in the CLI test helper (PLW1510).
- Remove an unused `pathlib.Path` import in `tests/test_store.py` (F401).

## [0.1.0] - 2026-11-29

### Added

- Initial CLI for remembering, recalling, listing, summarising, and forgetting notes in a local JSONL store.
- Validate that `recall --limit` and `list --limit` are positive integers (#21).
- Run the test suite in CI on Python 3.10, 3.11, and 3.12 (#22).

[Unreleased]: https://github.com/Xylos-Labs/agent-memory-mini/compare/v0.9.0...main
[0.9.0]: https://github.com/Xylos-Labs/agent-memory-mini/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/Xylos-Labs/agent-memory-mini/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/Xylos-Labs/agent-memory-mini/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/Xylos-Labs/agent-memory-mini/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/Xylos-Labs/agent-memory-mini/releases/tag/v0.5.0
[0.4.0]: https://github.com/Xylos-Labs/agent-memory-mini/releases/tag/v0.4.0
[0.3.0]: https://github.com/Xylos-Labs/agent-memory-mini/releases/tag/v0.3.0
[0.2.0]: https://github.com/Xylos-Labs/agent-memory-mini/releases/tag/v0.2.0
[0.1.0]: https://github.com/Xylos-Labs/agent-memory-mini/releases/tag/v0.1.0
