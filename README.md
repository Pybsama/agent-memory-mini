# agent-memory-mini

<!-- mcp-name: io.github.Xylos-Labs/agent-memory-mini -->

[![CI](https://github.com/Xylos-Labs/agent-memory-mini/actions/workflows/ci.yml/badge.svg)](https://github.com/Xylos-Labs/agent-memory-mini/actions/workflows/ci.yml)
[![GitHub stars](https://img.shields.io/github/stars/Xylos-Labs/agent-memory-mini?style=flat)](https://github.com/Xylos-Labs/agent-memory-mini/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/Xylos-Labs/agent-memory-mini?style=flat)](https://github.com/Xylos-Labs/agent-memory-mini/network/members)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

Tiny file-based session memory for coding agents: remember, recall, list, summarise. No server, no API key, no GPU, no embeddings.

Created by Umesh Tharuka Malaviarachchi at [Xylos Labs](https://github.com/Xylos-Labs) as an open-source, reproducible project. The store is one JSONL file, one record per line, so you can read it, grep it, and back it up like any other file.

![agent-memory-mini terminal demo](docs/demo.gif)

## Quick start

Install from PyPI:

```bash
pip install agent-memory-mini
```

Or install from source for development:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

```bash
# Create the store (optional: `remember` creates it on first use)
python -m agent_memory init

# Keep the store in a git repo and sync it to a remote (see Git-backed sync)
python -m agent_memory init --git --remote /path/to/remote.git
python -m agent_memory sync

# Clear all notes: preview first, then confirm (plain `init` never deletes notes)
python -m agent_memory init --force
python -m agent_memory init --force --yes

# Back up the store file to a UTC-timestamped copy in the same directory
python -m agent_memory backup
# Keep only the newest N timestamped backups after a backup
python -m agent_memory backup --keep 5

# Choose a path (parent directories are created); replace it only with --force
python -m agent_memory backup --out snapshots/memory.jsonl
python -m agent_memory backup --out snapshots/memory.jsonl --force

# List backups by modification time, newest first, with UTC dates and sizes
python -m agent_memory backups

# Preview cleanup by file modification time, then confirm deletion
python -m agent_memory backups --clean --older-than 30d
python -m agent_memory backups --clean --older-than 30d --yes

# Restore the store from a backup file. The backup is validated first and
# a corrupt file is refused; without --yes a terminal asks for confirmation
# (a non-terminal run only previews), and the current store is backed up
# first so the restore can itself be undone
python -m agent_memory restore backup-2026-12-05T120000.jsonl
python -m agent_memory restore backup-2026-12-05T120000.jsonl --yes
# Current store backed up to backup-2026-12-05T124500.jsonl
# Restored 128 notes from backup-2026-12-05T120000.jsonl

# Restore into a different store instead (--store goes before the command)
python -m agent_memory --store other/memory.jsonl restore backup-2026-12-05T120000.jsonl --yes

# Validate every line in the store file and report any corrupt records.
# Future-dated notes and notes with empty or whitespace-only text are
# reported as warnings with their ids; warnings alone still exit 0,
# while corrupt lines exit non-zero
python -m agent_memory doctor

# Fix safe problems (missing trailing newline, duplicate ids, unparseable
# timestamps), backing up the store first; anything it cannot fix safely
# is reported, not changed. Warned notes are left unchanged too
python -m agent_memory doctor --fix

# Save a note
python -m agent_memory remember "fixed login bug" --tags bug,auth
# {"id": "a1b2c3d4", "timestamp": "...", "session": "default",
#  "text": "fixed login bug", "tags": ["auth", "bug"]}
# Tags are normalized on remember: lowercased, stripped of surrounding
# whitespace, deduplicated and sorted, so --tags " Bug , AUTH ,bug" stores ["auth", "bug"].

# Saving the same text again within 24 hours prints a warning to stderr
# with the existing note id and when it was saved, but the note is still
# saved. Pass --no-duplicate-check to skip the warning. The comparison is
# exact text, case-insensitive, after trimming.
python -m agent_memory remember "fixed login bug" --tags bug
# warning: duplicate of a1b2c3d4 saved at 2026-12-05T02:00:00+00:00 (2 hours ago)

# Structure a recurring note shape with a built-in template (decision, bug
# or meeting). The template puts your text on its first line, adds headings
# to fill in later with edit, and applies its default tag unless --tags
# overrides it. --template list shows the templates and saves nothing; an
# unknown template name fails with the valid names listed.
python -m agent_memory remember --template decision "use sqlite for the prototype"
# text: "Decision: use sqlite for the prototype\nContext:\nRationale:", tags: ["decision"]
python -m agent_memory remember --template list

# Read one note back by id (full record as JSON), or just its text
python -m agent_memory show a1b2c3d4
python -m agent_memory show a1b2c3d4 --format text
# fixed login bug

# Read a note from standard input, from a UTF-8 file, or assign a UTC date.
# --from-file works the same on Windows; a missing or empty file, or giving
# both a text argument and --from-file, fails with exit code 2.
printf '%s\n' "login review notes" | python -m agent_memory remember --stdin --tags auth --session auth
python -m agent_memory remember --from-file notes.txt --tags auth --session auth
python -m agent_memory remember "login rollout" --date 2026-11-25 --tags auth --session auth

# Expire a short-lived note after a relative span instead of typing a full
# --valid-until date: --expires takes hours, days or weeks (12h, 7d, 2w)
# and stores the computed valid_until. It works on plain notes and on
# decision notes alike; an invalid span, or combining it with
# --valid-until, fails with exit code 2
python -m agent_memory remember "freeze deploys during the launch" --expires 7d

# Find it later by keyword (text + tags, best match first)
python -m agent_memory recall "login bug"

# A keyword of 3 or more letters also matches words it starts,
# so "log" finds login, logout and logs; "lo" matches nothing
python -m agent_memory recall "log"

# Match a phrase in note text, ignoring case (newest match first)
python -m agent_memory recall --exact "login bug"

# Tolerate a typo, or match a pattern in note text (ignoring case)
python -m agent_memory recall --fuzzy "logni bug"
python -m agent_memory recall --regex "bug #[0-9]+"

# Rank by meaning instead of keywords: TF-IDF cosine similarity over
# stemmed terms (deploying/deployment/deployed all match), computed
# locally from the store - no embeddings, no model download. Notes
# covering every query concept outrank one repeating a single keyword.
# Combines with --session, --tag, --days, --limit and --sort as usual
python -m agent_memory recall --semantic "deploying database migration failure"

# Hybrid: fuse keyword (BM25) and semantic (TF-IDF) rankings, so exact
# matches and stemmed concept matches surface together. Plain stores
# also get a persistent binary index sidecar (<store>.index.bin) so recall
# scores candidate notes from postings instead of rescanning the store
python -m agent_memory recall --hybrid "deploying database migration failure"

# Embeddings (optional): rank by meaning with a small local model, so
# "car" finds a note about a "vehicle" with no shared words. Needs the
# optional extra - fastembed (ONNX, no torch), no API key, the model
# (BAAI/bge-small-en-v1.5, override with AGENT_MEMORY_EMBED_MODEL)
# downloads once and then works offline. Note vectors are cached in a
# compact binary <store>.embed.bin sidecar for plain stores
# (unit-normalised float32 vectors, scored by dot product). When the extra is
# installed, --hybrid includes the embedding ranking automatically.
pip install "agent-memory-mini[embeddings]"
python -m agent_memory recall --embed "car"

# Extract facts from a conversation instead of saving the whole chat:
# each fact becomes its own note, tagged "extracted" with its source.
# Uses a local Ollama model when reachable (no API key, nothing leaves
# the machine; AGENT_MEMORY_OLLAMA_URL / AGENT_MEMORY_OLLAMA_MODEL
# override the defaults) and falls back to a rule heuristic when it is
# not. Preview first with --dry-run; --rules forces the heuristic and
# --no-fallback fails instead of falling back
python -m agent_memory extract --from-file chat.txt --dry-run
python -m agent_memory extract --from-file chat.txt
python -m agent_memory extract "I live in Colombo. We decided to use PostgreSQL." --rules

# Conflict / update: when a fact changes, supersede the outdated note.
# The old note stays in the store stamped superseded_by (resolve still
# uses it for point-in-time questions about the past), but recall
# excludes it by default. --supersedes is repeatable and works on
# plain notes, no --policy-key needed. similar finds the active notes
# a candidate fact overlaps, before you save it
python -m agent_memory similar "User lives in Kandy with family"
python -m agent_memory remember "User lives in Kandy" --supersedes a1b2c3d4
python -m agent_memory recall "User lives"                        # current note only
python -m agent_memory recall "User lives" --include-superseded   # outdated too

# Newest notes, or filtered
python -m agent_memory list --limit 10
python -m agent_memory list --tag bug
python -m agent_memory list --tags-any bug,auth   # notes with at least one of these tags (OR)
python -m agent_memory list --days 7
python -m agent_memory list --after 2026-11-01 --before 2026-11-30
python -m agent_memory list --limit 10 --reverse   # show the last 10 matches in store order, not timestamp order
python -m agent_memory list --limit 10 --offset 10  # next page: skip the 10 newest matches, then take 10

# List sessions and their note counts
python -m agent_memory sessions
python -m agent_memory sessions --sort count   # most notes first, ties by name
python -m agent_memory sessions --sort name    # alphabetical
python -m agent_memory sessions rename work office   # move every note in one session

# Prune stale sessions: preview first, then confirm with --yes
# (without --yes nothing is deleted; the config file session is never pruned)
python -m agent_memory sessions prune --older-than 30d --dry-run
python -m agent_memory sessions prune --older-than 30d --yes
# Sessions are derived from notes, so a session with zero notes does not
# normally exist; --empty only ever matches such a session and never
# touches a session that still has notes
python -m agent_memory sessions prune --empty --dry-run

# Count notes, or filter by session, tag (case-insensitive), and/or recent days
python -m agent_memory count
python -m agent_memory count --session auth-refactor
python -m agent_memory count --tag bug
python -m agent_memory count --tag bug --days 7
python -m agent_memory count --session auth-refactor --tag bug --days 7

# Recall within one session or tag only
python -m agent_memory recall "login" --session auth
python -m agent_memory recall "login" --tag bug
python -m agent_memory recall "login" --days 7

# Sort recall by BM25 relevance (the default) or by recency,
# or filter by an inclusive UTC date range
python -m agent_memory recall "login rate limit" --sort relevance
python -m agent_memory recall "login" --sort recency
python -m agent_memory recall "login" --after 2026-11-01 --before 2026-11-30

# Save the recall result as JSON as well as printing it
python -m agent_memory recall "login" --out results.json

# Print one JSON object per matching note in ranked order. No matches print nothing.
python -m agent_memory recall "login" --format jsonl
python -m agent_memory recall "login" --format jsonl --out results.jsonl

# Print recall matches as Markdown sections instead of JSON
python -m agent_memory recall "login" --format markdown
python -m agent_memory recall "login" --format markdown --out results.md

# Search note text only, best match first (tags do not count as matches;
# a note matching more query words ranks above one repeating a single word,
# then an exact phrase, then more occurrences, then newest first)
python -m agent_memory search "login bug"
python -m agent_memory search "login" --session auth --tag bug --limit 5
python -m agent_memory search "login" --days 7
python -m agent_memory search "login" --after 2026-11-01 --before 2026-11-30
python -m agent_memory search "login" --json   # one line, for scripts
# No match prints: No notes found matching 'zzz'. (exit code 0;
# with --json it prints [] instead, so scripts always get JSON)

# Count tags across all sessions or in one session
python -m agent_memory tags
python -m agent_memory tags --session auth

# Rename a tag on every note, for bulk tag cleanup; the changed count is
# printed. Renaming into an existing tag merges them (a note carrying both
# keeps one copy), names are normalized like on remember, and a missing tag
# prints a clear message and exits 0. Preview first with --dry-run
python -m agent_memory tags rename logins login --dry-run
python -m agent_memory tags rename logins login

# Export everything as CSV (or one session)
python -m agent_memory export --out notes.csv
python -m agent_memory export --session auth --out auth-notes.csv

# Export only notes from the last 30 days
python -m agent_memory export --days 30 --out recent-notes.csv

# Export only notes from one month, using an inclusive UTC date range
python -m agent_memory export --after 2026-11-01 --before 2026-11-30 --out november.csv

# Preserve record fields, including the tags array, as JSON Lines
python -m agent_memory export --format jsonl --out notes.jsonl

# Import text, tags, and session from CSV or JSONL. IDs and timestamps are regenerated;
# decision metadata is not restored, and invalid lines are skipped.
# CSV needs a text header. Optional tags use semicolons; session defaults to default.
python -m agent_memory import notes.csv --dry-run
python -m agent_memory import notes.csv
# Other file extensions are read as JSONL, while .md is read as the Markdown export format.
python -m agent_memory import notes.jsonl
# Round-trip a Markdown export back in: text, tags and session are preserved.
python -m agent_memory import notes.md --format markdown
# Preview how many notes would import and which lines would be skipped, without writing
python -m agent_memory import notes.jsonl --dry-run

# Export a JSON array, or filter exported notes by tag
python -m agent_memory export --format json --out notes.json
python -m agent_memory export --tag auth --out auth-tagged.csv

# Export a markdown handoff brief for the next agent session
python -m agent_memory export --format handoff --out HANDOFF.md
# Covers the last 7 days by default; use --days 30 for a longer window
python -m agent_memory export --format handoff --days 30 --out HANDOFF.md

# Export only some CSV columns, in the order given
python -m agent_memory export --columns text,tags --out slim-notes.csv
# Export only notes having every listed tag
python -m agent_memory export --tags bug,auth --out bug-auth.csv

# Counts only, no invented content
python -m agent_memory summary --days 7
python -m agent_memory summary --session auth

# Print the result on one line for scripts (also available on recall and list)
python -m agent_memory summary --json

# Print the same counts as Markdown headings and bullet lists, for pasting
# into a README, issue, or daily note
python -m agent_memory summary --format markdown
# Save Markdown with shell redirection; summary --out applies to JSON output.
python -m agent_memory summary --format markdown > summary.md

# Show only the top three tags
python -m agent_memory summary --top 3

# Save the summary as JSON as well as printing it
python -m agent_memory summary --out summary.json

# Store insights: total notes, sessions, tags, decision notes, oldest and
# newest note, store file size, plus counts by session, tag and UTC day
python -m agent_memory stats
# Limit the counts to the last 30 days (notes per day covers that window;
# the store file size is always the whole file)
python -m agent_memory stats --days 30
python -m agent_memory stats --days 30 --top 5
python -m agent_memory stats --json   # one line, for scripts
# An empty store prints zeros (oldest/newest are null) and exits with code 0

# Preview a date-based deletion without changing the store
python -m agent_memory forget --before 2026-11-30 --dry-run

# Preview deleting every note carrying a tag without changing the store
python -m agent_memory forget --tag old

# Delete every note carrying a tag
python -m agent_memory forget --tag old --yes

# Preview a note by unique ID prefix without deleting it
python -m agent_memory forget a1b2 --dry-run

# Delete by id (or unique prefix)
python -m agent_memory forget a1b2c3d4

# Preview deleting every note in one session, then confirm it
python -m agent_memory forget --session old
python -m agent_memory forget --session old --yes
# Update a note's text and/or tags by id (or unique prefix); id and timestamp are kept
python -m agent_memory edit a1b2c3d4 --text "fixed login bug properly"
python -m agent_memory edit a1b2 --tags bug,auth

# Preview compacting notes dated before a date (changes nothing)
python -m agent_memory compact --before 2026-01-01 --dry-run

# Summarise old notes into one note per session and archive the originals
python -m agent_memory compact --before 2026-01-01

# One summary note per tag instead, and remove the originals from the store
python -m agent_memory compact --before 2026-01-01 --group-by tag --delete-originals

# Consolidate one session's notes into decision note(s), printing their ids;
# the originals stay in the store unless --delete-originals is passed
python -m agent_memory consolidate --session auth-rework
python -m agent_memory consolidate --session auth-rework --delete-originals
# Preview a retention policy: how many notes are older than 180 days
# (changes nothing; a bare --dry-run previews archiving)
python -m agent_memory retention --older-than 180d --dry-run
# 42 notes older than 180 days would be archived.

# Move those notes to the archive file and remove them from the store
python -m agent_memory retention --older-than 180d --archive

# Or delete them instead: preview first, then confirm with --yes
python -m agent_memory retention --older-than 180d --delete
python -m agent_memory retention --older-than 180d --delete --yes

# Record a decision with when it was received and when it takes effect
python -m agent_memory remember "5" --policy-key login.rate_limit --scope all
python -m agent_memory remember "3" --policy-key login.rate_limit --scope mobile \
  --effective-from 2026-12-12

# Ask what the limit was for mobile on Dec 11 (answer: 5, change not yet effective)
python -m agent_memory resolve login.rate_limit --at 2026-12-11 --scope mobile

# Ask what the limit was for mobile on Dec 12 (answer: 3, change now effective)
python -m agent_memory resolve login.rate_limit --at 2026-12-12 --scope mobile

# Proactively check whether two decision notes contradict each other
python -m agent_memory conflicts login.rate_limit
# lists each conflicting pair with both source ids and the overlap window
```

## Shell completion

Tab-complete subcommands and flags in bash, zsh, Fish and PowerShell. Run the command for your shell.

```bash
agent-memory completion bash > ~/.bash_completion.d/agent-memory
agent-memory completion zsh > ~/.zsh/completions/_agent-memory
```

For zsh, make sure `~/.zsh/completions` is on your `fpath` before `compinit` runs, for example by adding `fpath=(~/.zsh/completions $fpath)` to `~/.zshrc`, then restart the shell.

For Fish, run `agent-memory completion fish | source` for the current session. To load completions automatically in future sessions, save the script in Fish's completions directory.

```fish
mkdir -p ~/.config/fish/completions
agent-memory completion fish > ~/.config/fish/completions/agent-memory.fish
```

For PowerShell 7, save the script and dot-source it in the current session.

```powershell
agent-memory completion powershell | Set-Content -Encoding utf8 ./agent-memory-completion.ps1
. ./agent-memory-completion.ps1
```

Press Tab after `agent-memory hooks sess` to complete a nested command, or after
`--store`, `--out` or `--from-file` and a space to complete a path. To load the script
in future sessions, dot-source its full path from your PowerShell profile.

An unsupported shell name prints an error and exits with code 2.

## Memory graph

Notes can link to each other, and recall can walk those links. Link a
note to an earlier one when you save it (`--link` takes an id or unique
prefix and is repeatable), then ask for a note's neighbours or expand
recall results with related notes:

```bash
agent-memory remember "login rate limit is 5" --tags auth
agent-memory remember "mobile login allows 3" --link a1b2c3d4
agent-memory graph a1b2c3d4            # neighbours, with depth and weight
agent-memory graph a1b2c3d4 --depth 2  # walk two hops
agent-memory recall "rate limit" --graph
```

Edges come from explicit links (weight 1.0) and from shared tags,
computed at query time - a shared tag weighs less the more notes carry
it, and a tag on more than half the store is ignored so it cannot wire
everything together. `recall --graph` returns the matches first, then
their graph neighbours marked `_graph_via` (the match they came from)
and `_graph_weight`, ranked by a decayed score so a neighbour of the
top match beats a neighbour of a weak one. Old notes without links
work unchanged, and everything is computed locally from the store - no
embeddings, no model download. The Python API mirrors it:
`memory.remember(text, links=[note_id])`, `memory.graph(note_id)` and
`memory.recall(query, graph=True)`.

## Python API

Embed the store in your own tool without shelling out to the CLI:

```python
from agent_memory import Memory

memory = Memory()  # same store resolution as the CLI
memory.remember("Deploys go through the staging gate first", tags=["ops"])
hits = memory.recall("deploy gate")
print(hits[0]["text"])
```

`Memory(store=path, session="default")` takes an explicit store path or
falls back to the CLI rules (`AGENT_MEMORY_STORE`, current workspace,
config file, then `.agent-memory/memory.jsonl`). Methods: `remember`
(with tags, session and the decision fields), `recall`, `search`,
`list`, `count`, `graph` and `resolve` for point-in-time decisions. Notes
written through the API are visible to the CLI and the MCP server, and
the other way round. No extra dependencies.

## HTTP server

Serve the store over local HTTP for non-Python tools and dashboards:

```bash
agent-memory serve              # 127.0.0.1:8765, prints a generated token
AGENT_MEMORY_TOKEN=secret agent-memory serve --port 9000
curl -H "Authorization: Bearer secret" "http://127.0.0.1:8765/recall?q=deploy"
curl -H "Authorization: Bearer secret" -d '{"text": "note", "tags": ["ops"]}' http://127.0.0.1:8765/remember
```

Endpoints: `POST /remember`, `GET /recall?q=&limit=&semantic=`,
`GET /search?q=`, `GET /list?limit=`, `GET /count`, and
`GET /health` (no auth). Every other endpoint needs the bearer token
(`--token` or `AGENT_MEMORY_TOKEN`; generated and printed when
neither is set). It binds localhost by default - a non-localhost
`--host` prints a warning. Local-first stays the promise: no hosted
service, no account.

## Self-hosted Docker

Run the HTTP server in a container on your own machine or server -
you host it, there is no hosted service and no account:

```bash
AGENT_MEMORY_TOKEN=change-me docker compose up -d
curl -H "Authorization: Bearer change-me" "http://127.0.0.1:8765/recall?q=deploy"
```

Or without Compose:

```bash
docker build -t agent-memory-mini .
docker run -d -p 127.0.0.1:8765:8765 \
  -e AGENT_MEMORY_TOKEN=change-me \
  -v agent-memory-data:/data agent-memory-mini
```

The store lives in the `agent-memory-data` volume at
`/data/memory.jsonl`, so notes survive container rebuilds. The
container runs as a non-root user and has a `/health` healthcheck.

Security: set `AGENT_MEMORY_TOKEN` to a long random value - every
endpoint except `/health` requires it, and without it a generated
token is printed to the container log. The Compose file binds the
port to `127.0.0.1` on the host only. Do not expose the port
publicly as plain HTTP: put a reverse proxy with TLS (and ideally
its own auth) in front first, or reach it over a VPN/SSH tunnel.

## MCP server

Expose the store to MCP clients (Claude Code and others) as tools, so an agent can call the memory directly instead of shelling out to the CLI:

```bash
agent-memory mcp
# JSON-RPC 2.0 on stdio; tools: remember, recall, search, resolve, list, summary, count, tags
# resources: memory://notes, memory://sessions, memory://tags, memory://note/<id>
# prompts: handoff (optional session argument)
```

Point the client at `agent-memory mcp` (or `python -m agent_memory mcp`). It uses the same store as the CLI: pass `--store PATH` before `mcp`, set `AGENT_MEMORY_STORE`, or switch workspace with `workspace use`. Each tool mirrors its CLI command and returns the same JSON — including `recall` with `"semantic": true` for TF-IDF cosine ranking over stemmed terms alongside the existing `session`, `tag`, `tags`, `days`, `after`, `before`, `limit` and `sort` filters (mutually exclusive with `"exact": true`). Stdlib only, no new dependency. MCP is an open standard, so any MCP client works, not just Claude:

The server also exposes resources and a prompt, for clients that prefer to attach context instead of calling a tool. `resources/list` offers `memory://notes` (all notes as a JSON array), `memory://sessions` and `memory://tags` (note counts by session and by tag, as JSON objects), plus one `memory://note/<id>` resource per note; `resources/templates/list` advertises the `memory://note/{id}` template, and reading a note id (or unique prefix) returns that one note as JSON. Reading an unknown note or resource URI returns an MCP error (code -32002) instead of an empty result. `prompts/list` offers one prompt, `handoff`, with an optional `session` argument; `prompts/get` for it returns the same markdown brief as `export --format handoff` (last 7 days), narrowed to that session when one is given.

```bash
# Claude Code
claude mcp add agent-memory -- agent-memory mcp
```

```json
// Claude Desktop (~/.config/Claude/claude_desktop_config.json), Cursor (.cursor/mcp.json),
// Gemini CLI (~/.gemini/settings.json): under "mcpServers"
{
  "mcpServers": {
    "agent-memory": {
      "command": "agent-memory",
      "args": ["mcp"]
    }
  }
}
```

```json
// VS Code (.vscode/mcp.json): under "servers"
{
  "servers": {
    "agent-memory": {
      "command": "agent-memory",
      "args": ["mcp"]
    }
  }
}
```

## Claude Code hooks

Load memory automatically at the start of every Claude Code session, and print a handoff brief when it ends, without the agent having to remember to recall or export. Print the hooks config snippet and paste it into `.claude/settings.json` in your project (or `~/.claude/settings.json` for every project), merging it with any hooks already there:

```bash
agent-memory hooks install
```

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "agent-memory hooks session-start --session current"
          }
        ]
      }
    ],
    "SessionEnd": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "agent-memory hooks session-end --session current"
          }
        ]
      }
    ]
  }
}
```

Nothing is written for you: `hooks install` only prints the snippet, so an existing settings file is never overwritten. Use `--session NAME` to embed a different session name, and `--store PATH` (before or after `hooks install`) to embed a store path in both commands.

On session start, Claude Code adds the hook's output to the agent's context. `hooks session-start` prints the most relevant notes for the session as markdown, ranked the same way as `recall`: pass keywords (`agent-memory hooks session-start "login rate" --session current`) to rank by keyword hits plus recency, or leave them out for the newest notes first. `--limit` caps how many notes print (default 10) and `--json` prints them as JSON instead. An empty store prints a clear "no notes recorded yet" line and still exits with code 0, so the hook never blocks a session from starting. Without `--session`, the config file session applies, and with neither, notes from every session count.

On session end, `hooks session-end` prints a handoff brief in the same format as `export --format handoff`, covering the session's notes from the last 7 days (`--days` controls the window).

To feed the hooks, save notes under the same session name the snippet uses:

```bash
agent-memory remember "login rate limit is 5 attempts per minute" --session current
```

The same two commands work with any agent that supports session hooks: run `session-start` when a session begins and feed its output to the agent, and run `session-end` when it finishes. For an encrypted store, set `AGENT_MEMORY_PASSPHRASE` in the hook's environment, since hooks do not run in a terminal.

## Git-backed sync

Memory should follow you across machines. Git is the sync transport, and history comes free:

```bash
# On the first machine: keep the store in a git repo, one commit per write
python -m agent_memory init --git --remote /path/to/remote.git
python -m agent_memory remember "decided: use sqlite for the prototype"
python -m agent_memory sync   # pulls, then pushes
python -m agent_memory sync --status   # read-only: branch, ahead/behind, clean?

# On the second machine: clone the store as .agent-memory and sync
git clone /path/to/remote.git .agent-memory
python -m agent_memory sync
```

The repo lives in the store's directory (`.agent-memory/` for the default store), and only the store file is ever committed, so a store inside a project repo never commits into that project. Every write commits: `remember`, `forget`, `init --force --yes`, and the MCP `remember` tool each create one commit. If a commit fails (for example git was removed after setup) the note is still saved and a warning is printed. `sync` commits any uncommitted store change, fetches `origin`, fast-forwards when one side is ahead, and when both sides added notes it merges them (notes are matched by id, a note deleted on one side stays deleted). If the same note was edited differently on both sides, sync keeps the newest version (edits stamp `updated_at`; a tie keeps the local version), names the resolved note ids in its summary, and the older version stays in git history - so a note is never lost to a conflict, and a note deleted on one side but edited on the other survives in its edited form. `sync --status` reports the branch, ahead/behind counts versus the last fetched `origin` branch, the last fetch time, and whether the working tree is clean, without fetching, pulling, pushing, or committing (`--json` prints it as single-line JSON); on a store that is not git-backed it fails with the same error as `sync`. Without a remote, `sync` says so instead of failing obscurely, `sync --status` reports the ahead/behind counts as unknown, and fetch or push failures name the likely cause - authentication, a missing remote repository, or no network - with the fix to try. If `user.name` / `user.email` are not set anywhere, the store repo gets a local identity of `agent-memory` / `agent-memory@localhost` so auto-commits work out of the box. Git must be installed: without it, `init --git` and `sync` fail with a clear error. Stdlib only, no new dependency.

## How it works

**Store.** Default `.agent-memory/memory.jsonl` in the current directory. Override with `--store PATH`, `AGENT_MEMORY_STORE`, a workspace, or the config file (see below). Each record has `id`, `timestamp`, `session`, `text`, `tags`. See [STORE.md](STORE.md) for the full file format. `init --force` without `--yes` only previews how many notes would be cleared; add `--yes` to clear them. Plain `init` never deletes notes. With `init --git`, the store is git-backed: the repo lives in the store directory, every write commits, and `sync` pulls and pushes it (see Git-backed sync).
## Workspaces

One store per project, without passing `--store` every time:

```bash
agent-memory workspace add myproject --store ~/projects/myproject/.agent-memory/memory.jsonl
agent-memory workspace use myproject
agent-memory workspace list
#   default (.agent-memory/memory.jsonl)
# * myproject (/home/user/projects/myproject/.agent-memory/memory.jsonl)
agent-memory workspace current
# myproject (store: /home/user/projects/myproject/.agent-memory/memory.jsonl)
agent-memory workspace current --json
# {"workspace": "myproject", "store": "/home/user/projects/myproject/.agent-memory/memory.jsonl"}
agent-memory workspace use default
agent-memory workspace remove myproject
# Removed workspace myproject.
```

`workspace remove` only unregisters a workspace; it does not delete the store file. Switch to another workspace before removing the active one.

`workspace current` prints the configured current workspace and its store, for scripts and prompts that should not have to parse `workspace list`; `--json` prints the same information as single-line JSON. It reports the workspace selection only, so a `--store` flag or `AGENT_MEMORY_STORE` override does not change its output (use `config show` for the effective store). When no workspace is configured as current - the implicit `default` with no entry of its own - it prints `No current workspace configured.` and exits 0, and `--json` prints `{"workspace": null, "store": null}`. An explicitly configured `default` workspace is reported with its saved store.

The current workspace is marked with `*`. Commands that use a store, such as `remember`, `recall`, `list`, and `mcp`, use the selected workspace's store unless you pass `--store PATH` or set `AGENT_MEMORY_STORE`. Switch back with `agent-memory workspace use default`. Re-adding a name updates its store. If `default` has no explicit store, commands fall back to the [config file](#config-file) and then the built-in path.

Workspace config lives in a small JSON file, `~/.config/agent-memory/workspaces.json` (override with `AGENT_MEMORY_WORKSPACES`):

```json
{"current": "myproject", "workspaces": {"myproject": {"store": "/home/user/projects/myproject/.agent-memory/memory.jsonl"}}}
```

Store precedence: `--store PATH`, then `AGENT_MEMORY_STORE`, then the current workspace's configured store, then the [config file](#config-file), then the built-in path (`.agent-memory/memory.jsonl`).

## Config file

Set the default store and session once, instead of repeating `--store` and `--session` on every command. Create `.agent-memory/config.json` in the project directory:

```json
{"store": ".agent-memory/memory.jsonl", "session": "work"}
```

A global config file, `~/.config/agent-memory/config.json`, works the same way when there is no project-local one; the project-local file wins per key when both exist, so a local `session` can sit on top of a global `store`. Point at a different config file with `AGENT_MEMORY_CONFIG`. Either key may be left out, and a missing config file means the defaults are unchanged.

Precedence for the store: `--store PATH` first, then `AGENT_MEMORY_STORE`, then the current workspace, then the config file, then the default path (`.agent-memory/memory.jsonl`). For the session, `--session` beats the config file, which beats the built-in default (`default` for `remember`, no filter for the commands that filter by session). A config file that is not valid JSON, or whose `store` or `session` is not a non-empty string, fails with a clear error and exit code 2.

Inspect the effective settings and update the config file from the CLI:

```bash
python -m agent_memory config show
python -m agent_memory config set session work
python -m agent_memory config set store ~/.local/share/agent-memory/memory.jsonl
python -m agent_memory config unset session
```

`config set` expects a non-empty file path for `store` or a non-empty name for `session`. It reports which config file it updates. A missing store directory triggers a warning on stderr, but the command still saves the path and exits 0. It checks relative paths from the current working directory and expands `~` for the check only.

`config unset <key>` removes `store` or `session` from every config file that sets it (project-local and global), so `config show` afterwards reports the default (or the next source in precedence order) instead of the config file. Unsetting a key that is not set prints a clear message, exits with code 0 and changes nothing; an unknown key fails with exit code 2.

## Terminal UI

Browse notes interactively instead of re-running one-shot commands:

```bash
agent-memory tui
```

| Key | Action |
| --- | ------ |
| Up/Down or j/k | Move the selection |
| Enter | View the selected note in full |
| / | Search (type to filter, Esc or Enter when done, Esc again clears) |
| t | Filter by tag (type a tag, Enter applies, empty Enter or Esc clears, Esc while typing cancels) |
| a | Add a note (type the text, `#tag` words become tags, Enter saves) |
| d | Ask to delete the selected note (only lowercase y confirms; any other key cancels) |
| q | Quit (Esc goes back from a note) |

Pressing `t` prompts for a tag and lists the tags in the store; the header shows the active tag filter and how many notes it shows, and it combines with `/` search.

Pressing `d` shows `Delete this note? (y/n)` with the selected note. Press `y` to delete it; any other key cancels and leaves the store unchanged.

It uses the same store as the CLI: pass `--store PATH` before `tui`, or set `AGENT_MEMORY_STORE`. Stdlib curses only, no new dependency. Quitting restores the terminal; without an interactive terminal it exits with a clear error instead of hanging.

## How it works

**Store.** Default `.agent-memory/memory.jsonl` in the current directory. Override with `--store PATH`, `AGENT_MEMORY_STORE`, a workspace, or the config file (see above). Each record has `id`, `timestamp`, `session`, `text`, `tags`. See [STORE.md](STORE.md) for the full file format. `init --force` without `--yes` only previews how many notes would be cleared; add `--yes` to clear them. Plain `init` never deletes notes.

**List date range.** `--after` and `--before` include their boundary dates, using each note's UTC day. Use either flag alone or both together; they combine with the other filters before `--limit` and `--reverse`.

**Recall.** By default (`--sort score`, alias `--sort relevance`), notes rank by BM25 over the notes being searched (after any session, tag or date filters): repeated query words saturate instead of counting without limit, rare query words weigh more than common ones, and long notes are normalised down, so a note matching every query word beats one repeating a single word and a short matching note beats a long one with the same matches. A recency bonus stays on top of the BM25 score (2 points for a note from today, halving every 30 days), so a recent note can still outrank an older one; ties break newest first, and `--sort recency` ignores the score and sorts by time only. A query word of 3 or more letters also matches a word it starts, so `log` finds `login`, `logout` and `logs`, while a shorter word such as `lo` must match exactly; at an equal score an exact match ranks above a prefix match. With `--exact`, the whole query must appear in the note text, ignoring case but preserving punctuation and whitespace. Tags do not count as phrase matches. Exact matches have equal scores and appear newest first with every `--sort` mode; an empty query lists newest notes. With `--fuzzy`, each query word scores 1 when it matches a word in the text or tags exactly or with a small typo (one edit, or two edits for words of 6 or more letters, where an insert, delete, substitute or swapped pair of letters each count as one edit; words shorter than 3 letters must match exactly). With `--regex`, the query is a regular expression searched over note text only, ignoring case; tags do not count, matches have equal scores and appear newest first, and an invalid pattern fails with a clear error and exit code 2. `--exact`, `--fuzzy` and `--regex` cannot be combined. All existing filters and `--limit` still apply. With `--format markdown`, matches print as Markdown sections like `export --format markdown` (a heading per note with its timestamp, session, tags and full text); when nothing matches it prints `No matching notes.` and exits 0. `--json` keeps single-line JSON and cannot be combined with `--format markdown`. `--out` writes the chosen format (JSON or Markdown) to a file as well as printing it. No embeddings, no LLM, so results are explainable and offline.

**Search.** `search <query>` searches note text only, ignoring case. Tags never make a note match, so use `--tag` to narrow by tag. The query is split into words and matched as substrings, so `log` finds `login`, and a note needs only one query word to appear. Results rank by the number of distinct query words found, then the whole query as a phrase, then total occurrences, then newest stored first.

Like `recall` and `list`, `--days N` keeps notes timestamped at or after the current UTC time minus N days. A note exactly N days old qualifies. Future-dated notes also qualify and can take a place in the top `--limit` matches (default 10).

Use `--after` and `--before` to set inclusive UTC dates (`YYYY-MM-DD`). For example, `--before` with today's UTC date excludes later days but still includes times later today. Search applies all date, `--session` and `--tag` filters before ranking and limiting the results.

The default output is indented JSON like `recall`, and `--json` prints the same result on one line. When nothing matches, search prints a clear `No notes found matching ...` message and exits with code 0. With `--json` it prints `[]` instead, so scripts always get JSON. A blank query, an invalid date or a non-positive value for `--days` or `--limit` fails with a clear error and exit code 2.

**Summary.** Counts by tag, by session and by UTC day for the last N days (default 7), plus the 5 newest notes. It never invents content. With `--format markdown` the same counts print as Markdown headings and bullet lists instead of JSON.

**Stats.** `stats` reports how the whole store is growing: total notes, distinct sessions and tags, decision notes (notes carrying a `policy_key`), the oldest and newest note timestamps, and the store file size in bytes, plus counts by session, by tag and by UTC day. It always covers the whole store, so a config file session does not narrow it. `--days N` limits every count to notes timestamped in the last N days, with the same inclusive lower bound as `list --days` (future-dated notes count, a note whose timestamp does not parse is left out of the window), and `notes_per_day` then covers that window; the store file size is still the whole file. The default output is indented JSON and `--json` prints the same data on one line. An empty store prints zeros with `oldest` and `newest` as null and exits with code 0; a non-positive `--days` fails with a clear error and exit code 2.

Use `stats --top N` to show the N most frequent sessions and the N most frequent tags.
Ties are ordered by name. The limit applies after `--days` and leaves totals and daily counts
unchanged. With `--top`, the result also includes an `other` object. For example,
`"other": {"by_session": 4, "by_tag": 7}` means the omitted sessions account for four notes
and the omitted tags occur seven times. A note can have several tags. Keeping these counts
separate lets you use `other` as a regular tag or session name. N must be a positive integer.

**Compact.** `compact --before DATE` summarises notes dated strictly before the date (a note dated on the date itself is kept) into one extractive summary note per session, or per tag with `--group-by tag`. Each summary note lists the note texts it covers and records their ids in its text and in a `compacted_from` field, and it carries the `compacted` tag. The originals are copied to an archive file next to the store (`memory.archive.jsonl` for the default store) and stay in the live store unless `--delete-originals` is passed, so nothing is lost either way. `--dry-run` prints what would be compacted and changes nothing: alongside the per-group breakdown, the JSON report carries a flat `would_archive_count` and `would_archive_ids` for every original that would be archived, plus `would_delete_originals`, `would_delete_originals_count` and `would_delete_originals_ids` previewing the removal when `--delete-originals` is also passed (all empty or false without it, and when nothing matches). A note in several tag groups is still counted once in these flat lists, and `archived` stays 0 because nothing was written.

**Retention.** `retention --older-than Nd` is the repeatable age policy to run on a schedule (for example from cron), where `compact` is a one-off manual command. A note expires when its `timestamp` is strictly older than N days, so a note exactly N days old is kept; `--older-than` must be a positive number of days, like `180d`. `--dry-run` prints how many notes would expire and changes nothing (on its own it previews archiving; add `--delete` to preview deletion). `--archive` moves the expired notes to the same archive file `compact` uses (`memory.archive.jsonl` for the default store, same JSONL format, notes already archived are not duplicated) and removes them from the store. `--delete` removes them without archiving, and only with confirmation: without `--yes` it previews the count and changes nothing. A decision note whose `valid_until` is still in the future is never expired, however old it is, and neither is a note whose `timestamp` or `valid_until` cannot be parsed. One exception: `--archive` refuses on an encrypted store, because the archive file is plain JSONL and archiving would write the notes out in the clear; `--dry-run` and `--delete` work on an encrypted store as usual.

**Consolidate.** `consolidate --session NAME` folds one session's notes into durable consolidated notes and prints their ids as JSON (`consolidated_ids`, with the source ids for each). Decision notes are grouped by `policy_key` and `scope`: each group becomes one consolidated decision note keeping that `policy_key` and `scope`, the latest source's `effective_from` and `valid_until`, and superseding that latest source, so `resolve` answers with the consolidated note from that effective date on. Plain notes without decision fields become one plain consolidated note for the session, with no policy key invented for them. Every consolidated note lists the source texts and ids, records them in a `consolidated_from` field, and carries the `consolidated` tag plus the sources' tags. The originals stay in the store unless `--delete-originals` is passed. A missing or empty session (or a session holding only consolidated notes) prints a clear error and exits with code 2, and re-running the command reuses the consolidated notes it already wrote instead of duplicating them.

**Resolve.** `resolve <policy_key>` answers "what did we know on this date, for this app, at that time?" A decision note carries `recorded_at` (set automatically when the note is stored, never changed by `remember --date`), `effective_from` (when it takes effect, defaults to `recorded_at`), an optional `valid_until`, a `scope` (`mobile`, `web`, or `all`), and an optional `supersedes` id. `resolve` only trusts notes with these fields, picks the applicable note with the latest `effective_from`, and returns its text plus `source_id`. `--as-of` limits the evidence to what was recorded by that time. If two applicable notes conflict it returns `ambiguous` with both notes; if none applies it returns `insufficient_evidence`.

## Encryption

Notes can contain secrets and private decisions. Encrypt the store so it is safe to back up and sync:

```bash
agent-memory init --encrypt
# prompts for a passphrase (twice), store is encrypted from then on
agent-memory recall "login"
# prompts for the passphrase, then works as today
```

`encrypt` encrypts an existing plain store in place, and `decrypt` reverses it. Every command that reads or writes an encrypted store unlocks it the same way. For scripts, MCP clients and other non-interactive use, set `AGENT_MEMORY_PASSPHRASE` instead of prompting; the MCP server can only use that variable, because stdio is its protocol channel and it can never prompt. A wrong passphrase errors with exit code 2 and never changes the file. There is no passphrase recovery: lose it and the notes are unreadable.

Rotate the passphrase after a leak or a shared-secret change, without decrypting by hand:

```bash
agent-memory encrypt --change-passphrase
# prompts for the current passphrase, then the new one twice
# Passphrase changed.
```

The current passphrase is verified before the new one is asked for, so a wrong current passphrase exits with code 2 and leaves the store untouched. Afterwards the new passphrase unlocks the store and the old one no longer works; the notes themselves are unchanged. For non-interactive rotation, set `AGENT_MEMORY_PASSPHRASE` to the current passphrase and `AGENT_MEMORY_NEW_PASSPHRASE` to the new one. Either variable can be set on its own, and the missing passphrase is then prompted for. Running it on a plain store errors with exit code 2: encrypt the store first.

How it works, in brief: PBKDF2-HMAC-SHA256 with 600,000 iterations derives separate encryption and authentication keys from the passphrase and a random salt; the notes are encrypted with HMAC-SHA256 in counter mode under a fresh random nonce, and authenticated with encrypt-then-MAC, verified before any decryption. This is a documented standard-library construction, not AES: Python's standard library has no AES, and this project has no runtime dependencies. See `src/agent_memory/crypto.py` for the construction and its limits, and [STORE.md](STORE.md) for the encrypted file format.

**Concurrent writes.** Two agents (or an agent plus a human) can write to the same store at once: every write takes an exclusive lock on the store file first, so both notes land and no line is half-written. The lock file sits next to the store (`memory.jsonl.lock`) and is left in place after release. A write waits up to 5 seconds for the lock, then fails with a clear error and exit code 2 instead of hanging; set `AGENT_MEMORY_LOCK_TIMEOUT` (seconds) to change the wait. See [STORE.md](STORE.md) for the details.
Add `--explain` for a human-readable trace instead of JSON. It shows the chosen
note and a reason per skipped note, or the candidates when the result is
ambiguous. It also works when no note applies. The trace omits unrelated
policies and notes not yet known at `--as-of`.

```bash
agent-memory resolve login.rate_limit --at 2026-12-12 --scope mobile --explain
```

**Conflicts.** `conflicts <policy_key>` finds contradicting decision notes before they bite: pairs with the same `policy_key` whose scopes can apply to the same app (equal scopes, or one of them `all`) and whose effective windows overlap, but with different text. Notes superseded by another note are ignored, and `--scope` narrows the check to one app (default: all scopes). Each conflict lists both `source_ids`, the two notes, and the overlap window (`overlap_from`, `overlap_until`, null when the overlap never ends); with no conflicts it prints an empty list and `count` 0.
**Handoff.** `export --format handoff` writes a markdown brief for the next agent session: recent decisions, notes grouped by session, top tags, and any unresolved `resolve` ambiguities (a decision key `resolve` reports as `ambiguous`, with both source ids). It covers the last 7 days by default; `--days` controls the window. An empty store, or no notes in the window, gives a clear empty brief instead of an error. The other export filters (`--session`, `--tag`, `--tags`, `--after`, `--before`) narrow the brief the same way they narrow CSV and JSON exports.

**Markdown notes.** `export --format markdown` prints one section per note with its ID, timestamp, session, tags and full text. It supports the same `--session`, `--tag`, `--tags`, `--days`, `--after`, `--before` and `--out` options as other exports. When no notes match, it prints `No notes to export.`

## Why use it: agent handoff in 30 seconds

A coding agent's context ends when the session ends. This keeps the decisions:

```bash
# End of session: save what was decided
python -m agent_memory remember "use sqlite, not postgres, for the prototype" --tags decision,db --session auth-rework
python -m agent_memory remember "login rate limit is 5 attempts per minute" --tags decision,auth --session auth-rework

# Start of the next session: recall before you code
python -m agent_memory recall "login" --session auth-rework
python -m agent_memory summary --days 7
```

The file is plain JSONL, so the next agent (or you) can read it with `cat`, `grep`, or `export` it to CSV - nothing is locked in a database or a cloud account. For a ready-made brief instead, run `export --format handoff --out HANDOFF.md` at the end of the session and let the next session read that file first.

## Project layout

```
src/agent_memory/   package: store (JSONL), crypto (encryption), search (keyword), summary (counts), resolve (decisions), mcp (server), CLI
tests/              pytest: store, crypto, search, CLI subprocess, MCP client
src/agent_memory/   package: store (JSONL), search (keyword), summary (counts),
                resolve (decisions), gitsync (git sync), mcp (MCP server), CLI
tests/              pytest: store, search, resolve, CLI subprocess, MCP client, git sync
src/agent_memory/   package: store (JSONL), search (keyword), summary (counts), compact, retention, handoff (brief),, tui (curses UI), CLI
examples/langchain/ runnable LangChain-style memory adapter example (no API key, no new dependency)
tests/              pytest: store, search, CLI subprocess
```

## Contributors

Thanks to everyone who has contributed!

[![Contributors](https://contrib.rocks/image?repo=Xylos-Labs/agent-memory-mini)](https://github.com/Xylos-Labs/agent-memory-mini/graphs/contributors)

Want to help? See [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

Code: MIT (see [LICENSE](LICENSE)).
