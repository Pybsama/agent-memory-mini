# agent-memory-mini

<!-- mcp-name: io.github.Xylos-Labs/agent-memory-mini -->

[![CI](https://github.com/Xylos-Labs/agent-memory-mini/actions/workflows/ci.yml/badge.svg)](https://github.com/Xylos-Labs/agent-memory-mini/actions/workflows/ci.yml)
[![GitHub stars](https://img.shields.io/github/stars/Xylos-Labs/agent-memory-mini?style=flat)](https://github.com/Xylos-Labs/agent-memory-mini/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/Xylos-Labs/agent-memory-mini?style=flat)](https://github.com/Xylos-Labs/agent-memory-mini/network/members)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/Xylos-Labs/agent-memory-mini/badge)](https://securityscorecards.dev/viewer/?uri=github.com/Xylos-Labs/agent-memory-mini)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

Tiny file-based session memory for coding agents: remember, recall, list, summarise. No server, no API key, no GPU. Embeddings optional and local.

Created by Umesh Tharuka Malaviarachchi at Histic and [Xylos Labs](https://github.com/Xylos-Labs) as an open-source, reproducible project. The store is one JSONL file, one record per line, so you can read it, grep it, and back it up like any other file.

![agent-memory-mini terminal demo](docs/demo.gif)

**Benchmark:** LoCoMo retrieval hit@10 **0.8066** at 16.8 ms p50,
ahead of Mem0 (0.7331), Zep Graphiti and Letta (0.6621) in the same
1,536-question test - retrieval only, caveats and full results in
[Benchmarks](#benchmarks). Reproduce it in one line:
`git clone https://github.com/Xylos-Labs/agent-memory-benchmark && cd agent-memory-benchmark && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python benchmark.py`

Zero-friction start: `pip install agent-memory-mini && agent-memory start`

One command does the whole setup: it creates the memory store,
detects and configures your MCP clients (Claude Code, Cursor,
VS Code, Codex), installs the auto-capture hooks, and saves one
welcome note into an empty store so `agent-memory ask` works
straight away. Safe to run again - existing configs and notes are
left as they are. `agent-memory start --dry-run` prints the plan
and writes nothing, `--no-note` skips the welcome note. Then save
your first note in plain words:

```bash
agent-memory save "supervisor said change the model"
agent-memory ask "what did the supervisor say"
```

## Quick start

Install from PyPI:

```bash
pip install agent-memory-mini
```

The core install has no dependencies. For optional local embeddings
(meaning-based recall with a small ONNX model, no API key, no torch),
install the embeddings extra instead:

```bash
pip install "agent-memory-mini[embeddings]"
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

# Verify a backup's integrity without restoring it (exit 0 valid, 2 corrupt):
# the newest timestamped backup, or a chosen file with --out
python -m agent_memory backup --verify
python -m agent_memory backup --verify --out snapshots/memory.jsonl

# List backups by modification time, newest first, with UTC dates and sizes
python -m agent_memory backup --list  # same listing, read-only, creates nothing
python -m agent_memory backups --json  # a JSON array with name, modified_at and size_bytes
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
# Future-dated notes, notes with empty or whitespace-only text, and live
# contradictions between decision notes (same policy_key, overlapping
# scope and validity, different content, both ids named) are reported
# as warnings; warnings alone still exit 0, while corrupt lines exit
# non-zero. Superseded and expired decision notes do not warn.
# Future-dated notes, notes with empty or whitespace-only text, exact
# duplicate notes, and near-duplicate pairs (TF-IDF cosine similarity
# 0.9 or more, checked among the most recent 1000 notes so large
# stores stay fast; exact duplicates are checked across the whole
# store) are reported as warnings naming both note ids; warnings
# alone still exit 0, while corrupt lines exit non-zero
python -m agent_memory doctor

# Fix safe problems (missing trailing newline, duplicate ids, unparseable
# timestamps), backing up the store first; anything it cannot fix safely
# is reported, not changed. Warned notes are left unchanged too
python -m agent_memory doctor --fix

# Save a note
python -m agent_memory remember "fixed login bug" --tags bug,auth

# Plain-language aliases, same commands and options:
# save is remember, ask is recall
agent-memory save "supervisor said change the model"
agent-memory ask "what did the supervisor say"

# Every everyday command has an easy name too, and both names work:
#
# | Original   | Easy       | Original  | Easy       |
# | ---------- | ---------- | --------- | ---------- |
# | remember   | save       | export    | download   |
# | recall     | ask        | import    | upload     |
# | forget     | delete     | count     | how-many   |
# | list       | all        | stats     | overview   |
# | search     | find       | doctor    | check      |
# | summary    | tell       | edit      | change     |
# | show       | open       | tags      | labels     |
# | sessions   | groups     | backup    | copy       |
# | restore    | bring-back |           |            |
#
# list is "all" and stats is "overview" because show and count are
# already commands of their own. Use whichever name you like - the
# options and the store are exactly the same either way.

# Secrets are redacted before save: api_key = ..., bearer tokens, URL
# credentials, known token shapes and high-entropy values are stored as
# [REDACTED] on every write path (CLI, API, MCP, hooks, import, edit).
python -m agent_memory remember "note for later" --quiet  # save without printing the note
# The record lists the kinds in redacted_secrets, never the values.
# AGENT_MEMORY_REDACT_SECRETS=0 opts out; scan-secrets audits old notes.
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

# Suggest tags for a note from the tags already in the store, ranked by
# TF-IDF relevance to the note text. Suggesting saves nothing; add
# --apply-suggested-tags to save the note with the suggested tags
# applied (merged with any --tags given). --suggest-tags-limit caps
# how many tags are suggested (default 5). An empty store, or a store
# with no tagged notes, prints a clear message and exits with code 0.
python -m agent_memory remember "login token refresh issue" --suggest-tags
python -m agent_memory remember "login token refresh issue" --suggest-tags --apply-suggested-tags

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

# Print the note and its metadata as Markdown
python -m agent_memory show a1b2c3d4 --format markdown

# Write the full record as YAML 1.2. Quoting keeps timestamps and tags
# such as "yes" or "01" as strings. The default format is still JSON.
python -m agent_memory show a1b2c3d4 --format yaml > note.yaml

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
# matches and stemmed concept matches surface together; with the
# embeddings extra installed it fuses BM25 with the embedding ranking
# instead. Notes mentioning the names in the query are boosted, and a
# share of a strong match propagates along explicit note links. Plain stores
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
python -m agent_memory extract --from-file chat.txt --dry-run --limit 3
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
python -m agent_memory remember "User lives in Kandy" --dedupe
# --dedupe returns the existing note instead of saving an exact duplicate
# in the same session; --supersede-similar marks very similar active
# notes (similarity 0.85+) as superseded by the new one. Both opt-in,
# also on Memory.remember(dedupe=True, supersede_similar=True).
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

# List notes alphabetically by title (or first text line); add --reverse for Z-A
python -m agent_memory list --sort title
# List sessions and their note counts
python -m agent_memory sessions
python -m agent_memory sessions --sort count   # most notes first, ties by name
python -m agent_memory sessions --sort name    # alphabetical
python -m agent_memory sessions --sort count --limit 5  # five most active sessions
python -m agent_memory sessions --json         # same counts on one line, for scripts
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
python -m agent_memory count --after 2026-01-01 --before 2026-01-31  # UTC dates, inclusive
python -m agent_memory count --session auth-refactor --tag bug --days 7

# Recall within one session or tag only
python -m agent_memory recall "login" --session auth
python -m agent_memory recall "login" --tag bug
python -m agent_memory recall "login" --days 7

# Sort recall by BM25 relevance (the default) or by recency,
# or filter by an inclusive UTC date range
python -m agent_memory recall "login rate limit" --sort relevance
python -m agent_memory recall "login" --min-score 0.5
python -m agent_memory recall "login" --limit 5 --offset 5
python -m agent_memory recall "login" --sort recency
python -m agent_memory recall "login" --after 2026-11-01 --before 2026-11-30

# Save the recall result as JSON as well as printing it
python -m agent_memory recall "login" --out results.json

# Print one JSON object per matching note in ranked order. No matches print nothing.
python -m agent_memory recall "login" --format jsonl
python -m agent_memory recall "login" --format jsonl --out results.jsonl
# Ranked matches with the same columns as CSV export, even when only the header remains.
python -m agent_memory recall "login" --format csv --out results.csv

# Print recall matches as Markdown sections instead of JSON
python -m agent_memory recall "login" --format markdown
python -m agent_memory recall "login" --format markdown --out results.md

# Search note text only, best match first (tags do not count as matches;
# a note matching more query words ranks above one repeating a single word,
# then an exact phrase, then more occurrences, then newest first)
python -m agent_memory search "login bug"
python -m agent_memory search "login" --session auth --tag bug --limit 5
python -m agent_memory search "login" --session auth --tag bug --limit 5 --offset 5  # next page
python -m agent_memory search "login" --sort title  # sort before limiting or paging
python -m agent_memory search "login" --days 7
python -m agent_memory search "login" --after 2026-11-01 --before 2026-11-30
python -m agent_memory search "login" --json   # one line, for scripts
python -m agent_memory search "TODO|FIXME" --regex   # pattern over note text
# No match prints: No notes found matching 'zzz'. (exit code 0;
# with --json it prints [] instead, so scripts always get JSON)

# Count tags across all sessions or in one session
python -m agent_memory tags
python -m agent_memory tags --session auth
# Keep tags used in at least two notes in auth, then show the five most frequent
python -m agent_memory tags --session auth --min-count 2 --sort count --limit 5
python -m agent_memory tags --json   # one line, for scripts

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
# Add tags while preserving tags already present in the imported notes.
python -m agent_memory import notes.csv --tags migrated,archive
python -m agent_memory import notes.csv
# Notion database CSV requires Name or Title. Optional Text follows the title
# after a blank line. Tags are comma-separated and Session defaults to default.
# Headers ignore case and surrounding spaces. Other properties are ignored.
# Rename a custom title column to Name first. Page files are not imported.
python -m agent_memory import notion.csv --format notion-csv --dry-run
python -m agent_memory import notion.csv --format notion-csv
# Other file extensions are read as JSONL, while .md is read as the Markdown export format.
python -m agent_memory import notes.jsonl
python -m agent_memory import notes.jsonl --session imported  # override the input sessions
# Round-trip a Markdown export back in: text, tags and session are preserved.
python -m agent_memory import notes.md --format markdown
# Import plain text notes separated by blank lines (multiline notes supported).
# Notes use the default session and empty tags; explicit --format txt is required
# (without it, .txt files are still read as JSONL).
python -m agent_memory import notes.txt --format txt
# Preview how many notes would import and which lines would be skipped, without writing
python -m agent_memory import notes.jsonl --dry-run

# Export a JSON array, or filter exported notes by tag
python -m agent_memory export --format json --out notes.json
python -m agent_memory export --tag auth --out auth-tagged.csv
python -m agent_memory export --format json --tag auth --limit 10

# Export one session as an XML document
python -m agent_memory export --format xml --session auth --out notes.xml

# Export a standalone HTML page to view or share in a browser
# (note text, tags and titles are HTML-escaped)
python -m agent_memory export --format html --out notes.html

# Export readable plain text (note text separated by one blank line, no metadata)
python -m agent_memory export --format txt --out notes.txt

# Export a markdown handoff brief for the next agent session
python -m agent_memory export --format handoff --out HANDOFF.md
# Covers the last 7 days by default; use --days 30 for a longer window
python -m agent_memory export --format handoff --days 30 --out HANDOFF.md

# Export only some CSV columns, in the order given
python -m agent_memory export --columns text,tags --out slim-notes.csv
# Export only notes having every listed tag
python -m agent_memory export --tags bug,auth --out bug-auth.csv
# Order exported notes by date (oldest first) or alphabetically by title;
# without --sort they keep the order they have in the store
python -m agent_memory export --sort title --out by-title.csv

# Counts only, no invented content
python -m agent_memory summary --days 7
python -m agent_memory summary --session auth

# Print the result on one line for scripts (also available on recall and list)
python -m agent_memory summary --json

# Print the same counts as Markdown headings and bullet lists, for pasting
# into a README, issue, or daily note
python -m agent_memory summary --format markdown
# Save Markdown with shell redirection.
python -m agent_memory summary --format markdown > summary.md
# Export total and recent counts and counts by tag, session and UTC day.
python -m agent_memory summary --format csv --out summary.csv

# Show only the top three tags
python -m agent_memory summary --top 3

# Extractive smart summary: the most representative notes, ranked by
# TF-IDF centrality (no LLM, the notes themselves, best first).
# --limit caps how many are shown (default 5); --session, --tag and
# --days filter the notes ranked. An empty store exits with code 0.
python -m agent_memory summary --smart
python -m agent_memory summary --smart --limit 3 --session auth --tag bug --days 30
python -m agent_memory summary --smart --format markdown

# Save the summary as JSON as well as printing it
python -m agent_memory summary --out summary.json

# Store insights: total notes, sessions, tags, decision notes, oldest and
# newest note, store file size, plus counts by session, tag and UTC day
python -m agent_memory stats
# Limit the counts to the last 30 days (notes per day covers that window;
# the store file size is always the whole file)
python -m agent_memory stats --days 30
python -m agent_memory stats --days 30 --top 5
python -m agent_memory stats --by-session --days 7 --top 3
python -m agent_memory stats --json   # one line, for scripts
python -m agent_memory stats --format markdown
# An empty store prints zeros (oldest/newest are null) and exits with code 0

# Preview a date-based deletion without changing the store
python -m agent_memory forget --before 2026-11-30 --dry-run

# Preview deleting every note carrying a tag without changing the store
python -m agent_memory forget --tag old

# Delete every note carrying a tag
python -m agent_memory forget --tag old --yes
# Get matched, deleted and dry_run in a single JSON object
python -m agent_memory forget --tag old --yes --format json

# Preview a note by unique ID prefix without deleting it
python -m agent_memory forget a1b2 --dry-run

# Delete by id (or unique prefix)
python -m agent_memory forget a1b2c3d4

# Preview deleting every note in one session, then confirm it
python -m agent_memory forget --session old
python -m agent_memory forget --session old --yes
# Update a note's text and/or tags by id (or unique prefix); id and timestamp are kept
python -m agent_memory edit a1b2c3d4 --text "fixed login bug properly"
# Append a line without replacing the original text
python -m agent_memory edit a1b2c3d4 --append "verified in staging"
python -m agent_memory edit a1b2 --tags bug,auth
# Add one tag while keeping existing tags
python -m agent_memory edit a1b2 --add-tag release
# Remove one tag while keeping the remaining tags
python -m agent_memory edit a1b2 --remove-tag auth
python -m agent_memory edit a1b2 --append "tested locally" --quiet  # update without printing the note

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

Tab-complete subcommands and flags in bash, zsh, Fish, PowerShell and Nushell. Run the command for your shell.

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

For Nushell, generate a native completion module and import its extern declarations.
Use a different filename from the command itself.

```nu
agent-memory completion nushell | save --force agent-memory-completions.nu
use agent-memory-completions.nu *
```

Nushell completes command names (including aliases and nested commands), flags,
supported shell names and file paths. Add a `use` statement with the module's
full path to your Nushell configuration to load it in future sessions.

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
agent-memory graph a1b2c3d4 --session work  # neighbours within work
agent-memory graph --session work --format dot > work.dot
agent-memory graph --format dot > memory.dot  # export the whole graph
agent-memory graph a1b2c3d4 --depth 2 --format dot > nearby.dot
agent-memory graph --format mermaid > memory.mmd  # export for Mermaid
agent-memory recall "rate limit" --graph
```

`graph` still prints JSON for a note by default. Use `--format dot` to
render the graph with Graphviz, for example `dot -Tsvg memory.dot -o memory.svg`.
Use `--format mermaid` to export the same graph as a Mermaid flowchart; paste
the output into a Mermaid-compatible viewer. Both formats show note IDs,
including isolated notes, and label edges with their weight and link or tag
reason, but do not include note text.
The DOT file includes note IDs (even isolated ones), edge weights and link
or tag labels, not note text. Review IDs and tags before sharing it.

By default `graph` includes all sessions. With `--session NAME`, only notes
in that session count when resolving ID prefixes, weighing tags and walking
links. A starting note outside the session gives an error. Without a starting
note, DOT includes every note in the selected session, even isolated ones.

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

## Pack SDK - sector packs

One core, sector packs as data. A pack manifest describes templates,
record schemas, policies, hard limits and expected connectors, so the
same local-first engine can serve coding, SOC, university, bank,
hospital, government and law deployments without forking the core:

```python
from agent_memory import Memory, apply_pack, builtin_registry

soc = apply_pack(Memory(), builtin_registry().get("soc"))
soc.remember("incident", "Credential stuffing wave against the portal",
             fields={"severity": "high", "status": "investigating"})
hits = soc.recall("credential stuffing", schema_name="incident")
```

```bash
agent-memory packs list
agent-memory packs show soc
agent-memory packs validate examples/packs/bank_pack.example.json
python examples/packs/demo_packs.py
python examples/packs/pilot_metrics.py
```

Reference packs for coding, SOC and university ship with the SDK.
Records are schema-checked, credential-shaped fields are refused,
and connectors are declarations a deployment wires up itself - the
SDK makes no network calls and no compliance claim. Full guide:
`docs/PACK-SDK.md`, runnable bank, SOC and coding demo on synthetic
data in `docs/DEMO-PACKS.md`, and the shadow-mode pilot guide -
checklist, metrics and go or no-go gate - in `docs/PILOT-PACK.md`.
Examples in `examples/packs/`.
Created by Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

## Local dashboard

See what your agent remembers, without reading JSONL:

```bash
agent-memory ui                 # opens http://127.0.0.1:8766/?token=...
agent-memory ui --no-open       # print the URL only
```

Search, edit, add and delete memories, and see the memory graph
(explicit links plus shared tags) as a clickable visual. Local only
by design: it refuses non-local bind hosts, every request needs the
generated token from the printed URL (or `--token` /
`AGENT_MEMORY_TOKEN`), mutations need a dashboard header as a CSRF
guard, and note text is rendered as text, never markup. Created by
Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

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

Roles: the single `--token` / `AGENT_MEMORY_TOKEN` value is an admin
token, exactly as before. Add weaker tokens with
`AGENT_MEMORY_TOKENS="reader-token:read,writer-token:write"` - a
`read` token can call the GET endpoints but gets 403 on
`POST /remember`, a `write` token can do both, and an unknown token
gets 401. Give dashboards and read-only tools a `read` token instead
of the admin one.

Rate limiting is opt-in: `AGENT_MEMORY_RATE_LIMIT=120` allows 120
requests per minute per client (IP plus token), then answers 429
with a `Retry-After` header. `/health` is never limited, and with
the variable unset nothing changes.

Audit log is opt-in too: `AGENT_MEMORY_AUDIT_LOG=audit.jsonl`
appends one JSON line per request (time, method, path, status,
role, client). Tokens, query strings and note text are never
logged, so the log is safe to keep for debugging.

A typed JS/TS client sketch for these endpoints lives in `clients/js/` (`createClient({ baseUrl, token })` with remember, recall, search, list and count, plus typed 401 and connection errors; tests run against a mock server, npm publishing is out of scope). Created by Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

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

Point the client at `agent-memory mcp` (or `python -m agent_memory mcp`). It uses the same store as the CLI: pass `--store PATH` before `mcp`, set `AGENT_MEMORY_STORE`, or switch workspace with `workspace use`. Each tool mirrors its CLI command and returns the same JSON - including `recall` with `"semantic": true` for TF-IDF cosine ranking over stemmed terms alongside the existing `session`, `tag`, `tags`, `days`, `after`, `before`, `limit` and `sort` filters (mutually exclusive with `"exact": true`). Stdlib only, no new dependency. MCP is an open standard, so any MCP client works, not just Claude:

The server also exposes resources and a prompt, for clients that prefer to attach context instead of calling a tool. `resources/list` offers `memory://notes` (all notes as a JSON array), `memory://sessions` and `memory://tags` (note counts by session and by tag, as JSON objects), plus one `memory://note/<id>` resource per note; `resources/templates/list` advertises the `memory://note/{id}` template, and reading a note id (or unique prefix) returns that one note as JSON. Reading an unknown note or resource URI returns an MCP error (code -32002) instead of an empty result. `prompts/list` offers one prompt, `handoff`, with an optional `session` argument; `prompts/get` for it returns the same markdown brief as `export --format handoff` (last 7 days), narrowed to that session when one is given.

The MCP `remember` tool accepts the same decision fields as the CLI - `policy_key`, `scope`, `effective_from`, `valid_until` and `supersedes` (one id or prefix, or a list) - validated the same way, so an agent can record a point-in-time decision over MCP and `resolve` can answer for it later. Invalid dates, a blank `policy_key` or `scope`, decision fields without a `policy_key`, a `valid_until` that is not after `effective_from`, or an unknown `supersedes` id return a tool error and save nothing. Plain `remember` without decision fields is unchanged. Created by Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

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

Or skip the hand-editing: one command detects the MCP clients you
have installed (Claude Code, Cursor, VS Code, Codex) and adds
agent-memory to each config, backing up any file it changes and
leaving unparseable configs untouched:

```bash
agent-memory init --setup            # detect and configure
agent-memory init --setup --dry-run  # print the plan, write nothing
agent-memory init --setup --clients claude,cursor  # force these
```

Created by Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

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

### Auto-capture: memory without being asked

Install capture hooks with the same one command (combine with
`--setup` for the full zero-friction setup):

```bash
agent-memory init --setup --hooks        # MCP configs + capture hooks
agent-memory init --hooks --stop         # also capture every turn
agent-memory init --hooks --dry-run      # print the plan, write nothing
```

That merges SessionStart recall and SessionEnd auto-capture into
`.claude/settings.json` (existing settings preserved, backup written
first) and, in a git repo, adds a `post-commit` hook that remembers
each commit (a foreign hook is never overwritten). At session end the
transcript is read and durable facts are saved tagged `auto-capture`
with the fast offline rule extractor (`hooks capture --ollama` opts
into the local model); facts already stored are skipped, so Stop
capture does not duplicate notes. Templates for other clients:
`agent-memory hooks install --auto-capture` (Claude Code) and
`agent-memory hooks install --cursor` (Cursor `.cursor/hooks.json`).

Created by Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

## Git-backed sync

Memory should follow you across machines. Git is the sync transport, and history comes free:

```bash
# On the first machine: keep the store in a git repo, one commit per write
python -m agent_memory init --git --remote /path/to/remote.git
python -m agent_memory remember "decided: use sqlite for the prototype"
python -m agent_memory sync --dry-run  # preview the plan before syncing
python -m agent_memory sync   # pulls, then pushes
python -m agent_memory sync --status   # read-only: branch, ahead/behind, clean?

# On the second machine: clone the store as .agent-memory and sync
git clone /path/to/remote.git .agent-memory
python -m agent_memory sync
```

`sync --dry-run` previews a pending store commit and whether sync would push, fast-forward,
merge and push, or leave an up-to-date branch alone. It reads the last fetched branch
without writing files or contacting `origin`. If another machine has pushed since then,
the next real sync may find different changes. The preview requires a local branch with
a commit and an `origin` remote. Use it separately from `--status` and `--json`.

The repo lives in the store's directory (`.agent-memory/` for the default store), and only the store file is ever committed, so a store inside a project repo never commits into that project. Every write commits: `remember`, `forget`, `init --force --yes`, and the MCP `remember` tool each create one commit. If a commit fails (for example git was removed after setup) the note is still saved and a warning is printed. `sync` commits any uncommitted store change, fetches `origin`, fast-forwards when one side is ahead, and when both sides added notes it merges them (notes are matched by id, a note deleted on one side stays deleted). If the same note was edited differently on both sides, sync keeps the newest version (edits stamp `updated_at`; a tie keeps the local version), names the resolved note ids in its summary, and the older version stays in git history - so a note is never lost to a conflict, and a note deleted on one side but edited on the other survives in its edited form. `sync --status` reports the branch, ahead/behind counts versus the last fetched `origin` branch, the last fetch time, and whether the working tree is clean, without fetching, pulling, pushing, or committing (`--json` prints it as single-line JSON); on a store that is not git-backed it fails with the same error as `sync`. Without a remote, `sync` says so instead of failing obscurely, `sync --status` reports the ahead/behind counts as unknown, and fetch or push failures name the likely cause - authentication, a missing remote repository, or no network - with the fix to try. If `user.name` / `user.email` are not set anywhere, the store repo gets a local identity of `agent-memory` / `agent-memory@localhost` so auto-commits work out of the box. Git must be installed: without it, `init --git` and `sync` fail with a clear error. Stdlib only, no new dependency.

## How it works

**Store.** Default `.agent-memory/memory.jsonl` in the current directory. Override with `--store PATH`, `AGENT_MEMORY_STORE`, a workspace, or the config file (see below). Each record has `id`, `timestamp`, `session`, `text`, `tags`. See [STORE.md](STORE.md) for the full file format. `init --force` without `--yes` only previews how many notes would be cleared; add `--yes` to clear them. Plain `init` never deletes notes. With `init --git`, the store is git-backed: the repo lives in the store directory, every write commits, and `sync` pulls and pushes it (see Git-backed sync).

## Scaling

JSONL is the default and stays dependency-free. For larger or shared stores, opt in per need:

- **SQLite** (single machine, larger stores): point `--store` at a `.db`, `.sqlite` or `.sqlite3` path. Standard library only, transactional writes.
- **Postgres** (several machines sharing one memory): `pip install "agent-memory-mini[postgres]"`, then set `AGENT_MEMORY_POSTGRES_URL=postgresql://user:pass@host:5432/agent_memory`. Notes live in a `notes` table as JSONB; an explicit SQLite `--store` path still wins over the environment. Back up with `pg_dump`.
- **Vector index** (very large embedding stores): `AGENT_MEMORY_VECTOR_INDEX=1` switches embedding scoring to an approximate locality-sensitive-hashing index with exact reranking of the top candidates. Off by default; exact cosine is the default.
- **Recall cache** (repeated identical queries): `Memory(cache=True)` keeps a bounded LRU cache with a TTL, keyed by the store contents and the full query shape.
- **Write queue** (high-volume writers): `memory.remember_queued(text)` spools notes to a durable file beside the store and `memory.flush_queue()` writes the batch in one store operation; the spool survives a restart.

Created by Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

## Workspaces

One store per project, without passing `--store` every time:

```bash
agent-memory workspace add myproject --store ~/projects/myproject/.agent-memory/memory.jsonl
agent-memory workspace use myproject
agent-memory workspace list
#   default (.agent-memory/memory.jsonl)
# * myproject (/home/user/projects/myproject/.agent-memory/memory.jsonl)
agent-memory workspace list --json

# Show the current workspace first, then sort the rest by name
agent-memory workspace list --sort current
# [{"name": "default", "store": ".agent-memory/memory.jsonl", "current": false}, {"name": "myproject", "store": "/home/user/projects/myproject/.agent-memory/memory.jsonl", "current": true}]
agent-memory workspace current
# myproject (store: /home/user/projects/myproject/.agent-memory/memory.jsonl)
agent-memory workspace current --json
# {"workspace": "myproject", "store": "/home/user/projects/myproject/.agent-memory/memory.jsonl"}
agent-memory workspace rename myproject renamed-project
# Renamed workspace 'myproject' to 'renamed-project' (store: /home/user/projects/myproject/.agent-memory/memory.jsonl)
agent-memory workspace use default
agent-memory workspace remove renamed-project
# Removed workspace renamed-project.
```

`workspace rename <old> <new>` renames a workspace in the config, keeping its store path; renaming the current workspace updates the current pointer, and an unknown old name or an already-used new name fails with exit code 2 and changes nothing.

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
python -m agent_memory config show --json
python -m agent_memory config show session
python -m agent_memory config show store --json
python -m agent_memory config set session work
python -m agent_memory config set store ~/.local/share/agent-memory/memory.jsonl
python -m agent_memory config unset session
```

`config show --json` prints a single JSON object with `store`, `store_source`, `session` and `session_source`. It uses the same precedence as the text output and omits unrelated configuration keys.

`config show <key>` prints just the effective value of `store` or `session`. With `--json`, it prints that value as a JSON string. An unknown key exits with code 2.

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
| e | Edit the selected note in place (prefilled, Enter saves, Esc cancels) |
| d | Ask to delete the selected note (only lowercase y confirms; any other key cancels) |
| q | Quit (Esc goes back from a note) |

Pressing `t` prompts for a tag and lists the tags in the store; the header shows the active tag filter and how many notes it shows, and it combines with `/` search.

Pressing `e` opens the selected note's text for editing in place; Enter saves through the same write path as CLI `edit` (id, timestamp, tags and session are kept), Esc cancels with no change, and empty text is refused with a message. It works on the searched/tag-filtered list and keeps the selection on the edited note.

Pressing `d` shows `Delete this note? (y/n)` with the selected note. Press `y` to delete it; any other key cancels and leaves the store unchanged.

It uses the same store as the CLI: pass `--store PATH` before `tui`, or set `AGENT_MEMORY_STORE`. Stdlib curses only, no new dependency. Quitting restores the terminal; without an interactive terminal it exits with a clear error instead of hanging.

## How it works

**Store.** Default `.agent-memory/memory.jsonl` in the current directory. Override with `--store PATH`, `AGENT_MEMORY_STORE`, a workspace, or the config file (see above). Each record has `id`, `timestamp`, `session`, `text`, `tags`. See [STORE.md](STORE.md) for the full file format. `init --force` without `--yes` only previews how many notes would be cleared; add `--yes` to clear them. Plain `init` never deletes notes.

**List date range.** `--after` and `--before` include their boundary dates, using each note's UTC day. Use either flag alone or both together; they combine with the other filters before `--limit` and `--reverse`.

**Minimum score.** Use `recall "login" --min-score 0.5` to keep matches scoring at least 0.5.
The threshold must be finite and non-negative. Scores depend on the search mode.
Filtering happens before `--limit`, even with `--sort recency`. With `--graph`, only
qualifying matches seed the expansion. If none qualify, a message goes to stderr
and the selected output format stays unchanged.

**Paging through matches.** `recall "login" --limit 5 --offset 5` skips the first
five ranked matches and returns up to five more. The offset defaults to zero and
must be a non-negative integer. Filters and `--min-score` apply before paging.
With `--graph`, only matches on the selected page trigger expansion.

**Recall.** By default (`--sort score`, alias `--sort relevance`), notes rank by BM25 over the notes being searched (after any session, tag or date filters): repeated query words saturate instead of counting without limit, rare query words weigh more than common ones, and long notes are normalised down, so a note matching every query word beats one repeating a single word and a short matching note beats a long one with the same matches. A recency bonus stays on top of the BM25 score (2 points for a note from today, halving every 30 days), so a recent note can still outrank an older one; ties break newest first, and `--sort recency` ignores the score and sorts by time only. A query word of 3 or more letters also matches a word it starts, so `log` finds `login`, `logout` and `logs`, while a shorter word such as `lo` must match exactly; at an equal score an exact match ranks above a prefix match. With `--exact`, the whole query must appear in the note text, ignoring case but preserving punctuation and whitespace. Tags do not count as phrase matches. Exact matches have equal scores and appear newest first with every `--sort` mode; an empty query lists newest notes. With `--fuzzy`, each query word scores 1 when it matches a word in the text or tags exactly or with a small typo (one edit, or two edits for words of 6 or more letters, where an insert, delete, substitute or swapped pair of letters each count as one edit; words shorter than 3 letters must match exactly). With `--regex`, the query is a regular expression searched over note text only, ignoring case; tags do not count, matches have equal scores and appear newest first, and an invalid pattern fails with a clear error and exit code 2. `--exact`, `--fuzzy` and `--regex` cannot be combined. All existing filters and `--limit` still apply. With `--format markdown`, matches print as Markdown sections like `export --format markdown` (a heading per note with its timestamp, session, tags and full text); when nothing matches it prints `No matching notes.` and exits 0. `--json` keeps single-line JSON and cannot be combined with `--format markdown`. `--out` writes the chosen format (JSON or Markdown) to a file as well as printing it. No embeddings, no LLM, so results are explainable and offline.

**Search.** `search <query>` searches note text only, ignoring case. Tags never make a note match, so use `--tag` to narrow by tag. The query is split into words and matched as substrings, so `log` finds `login`, and a note needs only one query word to appear. Results rank by the number of distinct query words found, then the whole query as a phrase, then total occurrences, then newest stored first. With `--regex`, the query is a regular expression searched over note text only, ignoring case, ranked by match count then newest stored first; an invalid pattern fails with a clear error and exit code 2, and the `--session`, `--tag`, `--days`, `--after`, `--before`, `--limit` and `--json` filters keep working.

Like `recall` and `list`, `--days N` keeps notes timestamped at or after the current UTC time minus N days. A note exactly N days old qualifies. Future-dated notes also qualify and can take a place in the top `--limit` matches (default 10).

Use `--after` and `--before` to set inclusive UTC dates (`YYYY-MM-DD`). For example, `--before` with today's UTC date excludes later days but still includes times later today. Search applies all date, `--session` and `--tag` filters before ranking. Use `--offset N` to skip the first N ranked matches before applying `--limit`. The offset defaults to zero and must be non-negative. Paging past the last match returns `[]`.

The default output is indented JSON like `recall`, and `--json` prints the same result on one line. When nothing matches, search prints a clear `No notes found matching ...` message and exits with code 0. With `--json` it prints `[]` instead, so scripts always get JSON. A blank query, an invalid date or a non-positive value for `--days` or `--limit` fails with a clear error and exit code 2.

**Summary.** Counts by tag, by session and by UTC day for the last N days (default 7), plus the 5 newest notes. It never invents content. With `--format markdown` the same counts print as Markdown headings and bullet lists instead of JSON.

**Stats.** `stats` reports how the whole store is growing: total notes, distinct sessions and tags, decision notes (notes carrying a `policy_key`), the oldest and newest note timestamps, and the store file size in bytes, plus counts by session, by tag and by UTC day. It always covers the whole store, so a config file session does not narrow it. `--days N` limits every count to notes timestamped in the last N days, with the same inclusive lower bound as `list --days` (future-dated notes count, a note whose timestamp does not parse is left out of the window), and `notes_per_day` then covers that window; the store file size is still the whole file. The default output is indented JSON and `--json` prints the same data on one line. An empty store prints zeros with `oldest` and `newest` as null and exits with code 0; a non-positive `--days` fails with a clear error and exit code 2.

Use `stats --top N` to show the N most frequent sessions and the N most frequent tags.
Ties are ordered by name. The limit applies after `--days` and leaves totals and daily counts
unchanged. With `--top`, the result also includes an `other` object. For example,
`"other": {"by_session": 4, "by_tag": 7}` means the omitted sessions account for four notes
and the omitted tags occur seven times. A note can have several tags. Keeping these counts
separate lets you use `other` as a regular tag or session name. N must be a positive integer.

Use `stats --by-session` for just the session counts, ordered by count descending and
then by name. You can combine it with `--days`, `--top` and `--json`. With `--top`,
the text report groups omitted notes under `(other sessions)`. For example, the
one-line JSON report `{"by_session": {"work": 5}, "other": 2}` means five notes
belong to the top session and two to the remaining sessions. Choose either
`--by-session` or `--by-tag` for a single breakdown.

**Compact.** `compact --before DATE` summarises notes dated strictly before the date (a note dated on the date itself is kept) into one extractive summary note per session, or per tag with `--group-by tag`. Each summary note lists the note texts it covers and records their ids in its text and in a `compacted_from` field, and it carries the `compacted` tag. The originals are copied to an archive file next to the store (`memory.archive.jsonl` for the default store) and stay in the live store unless `--delete-originals` is passed, so nothing is lost either way. `--dry-run` prints what would be compacted and changes nothing: alongside the per-group breakdown, the JSON report carries a flat `would_archive_count` and `would_archive_ids` for every original that would be archived, plus `would_delete_originals`, `would_delete_originals_count` and `would_delete_originals_ids` previewing the removal when `--delete-originals` is also passed (all empty or false without it, and when nothing matches). A note in several tag groups is still counted once in these flat lists, and `archived` stays 0 because nothing was written.

**Retention.** `retention --older-than Nd` is the repeatable age policy to run on a schedule (for example from cron), where `compact` is a one-off manual command. A note expires when its `timestamp` is strictly older than N days, so a note exactly N days old is kept; `--older-than` must be a positive number of days, like `180d`. `--dry-run` prints how many notes would expire and changes nothing (on its own it previews archiving; add `--delete` to preview deletion). `--archive` moves the expired notes to the same archive file `compact` uses (`memory.archive.jsonl` for the default store, same JSONL format, notes already archived are not duplicated) and removes them from the store. `--delete` removes them without archiving, and only with confirmation: without `--yes` it previews the count and changes nothing. A decision note whose `valid_until` is still in the future is never expired, however old it is, and neither is a note whose `timestamp` or `valid_until` cannot be parsed. One exception: `--archive` refuses on an encrypted store, because the archive file is plain JSONL and archiving would write the notes out in the clear; `--dry-run` and `--delete` work on an encrypted store as usual.

**Consolidate.** `consolidate --session NAME` folds one session's notes into durable consolidated notes and prints their ids as JSON (`consolidated_ids`, with the source ids for each). Decision notes are grouped by `policy_key` and `scope`: each group becomes one consolidated decision note keeping that `policy_key` and `scope`, the latest source's `effective_from` and `valid_until`, and superseding that latest source, so `resolve` answers with the consolidated note from that effective date on. Plain notes without decision fields become one plain consolidated note for the session, with no policy key invented for them. Every consolidated note lists the source texts and ids, records them in a `consolidated_from` field, and carries the `consolidated` tag plus the sources' tags. The originals stay in the store unless `--delete-originals` is passed. A missing or empty session (or a session holding only consolidated notes) prints a clear error and exits with code 2, and re-running the command reuses the consolidated notes it already wrote instead of duplicating them.

**Resolve.** `resolve <policy_key>` answers "what did we know on this date, for this app, at that time?" A decision note carries `recorded_at` (set automatically when the note is stored, never changed by `remember --date`), `effective_from` (when it takes effect, defaults to `recorded_at`), an optional `valid_until`, a `scope` (`mobile`, `web`, or `all`), and an optional `supersedes` id. `resolve` only trusts notes with these fields, picks the applicable note with the latest `effective_from`, and returns its text plus `source_id`. `--as-of` limits the evidence to what was recorded by that time. If two applicable notes conflict it returns `ambiguous` with both notes; if none applies it returns `insufficient_evidence`. Use `--value-only` to print only the selected text. If there is no unique value, the command prints the status to stderr and exits 1. This option cannot be combined with `--explain`.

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
 Optional AES-256-GCM is available: `pip install "agent-memory-mini[encryption]"` and set `AGENT_MEMORY_ENCRYPTION=aesgcm` and new writes use the v2 envelope (same PBKDF2 key derivation); decryption reads both formats either way, and without the variable nothing changes.

**Concurrent writes.** Two agents (or an agent plus a human) can write to the same store at once: every write takes an exclusive lock on the store file first, so both notes land and no line is half-written. The lock file sits next to the store (`memory.jsonl.lock`) and is left in place after release. A write waits up to 5 seconds for the lock, then fails with a clear error and exit code 2 instead of hanging; set `AGENT_MEMORY_LOCK_TIMEOUT` (seconds) to change the wait. See [STORE.md](STORE.md) for the details.
Add `--explain` for a human-readable trace instead of JSON. It shows the chosen
note and a reason per skipped note, or the candidates when the result is
ambiguous. It also works when no note applies. The trace omits unrelated
policies and notes not yet known at `--as-of`.

```bash
agent-memory resolve login.rate_limit --at 2026-12-12 --scope mobile --explain
agent-memory resolve login.rate_limit --scope mobile --value-only
```

**Conflicts.** `conflicts <policy_key>` finds contradicting decision notes before they bite: pairs with the same `policy_key` whose scopes can apply to the same app (equal scopes, or one of them `all`) and whose effective windows overlap, but with different text. Notes superseded by another note are ignored, and `--scope` narrows the check to one app (default: all scopes). Each conflict lists both `source_ids`, the two notes, and the overlap window (`overlap_from`, `overlap_until`, null when the overlap never ends); with no conflicts it prints an empty list and `count` 0. With no policy key, `conflicts` checks every key in the store and reports only live contradictions: superseded and expired decision notes and plain notes never warn, the same rule `doctor` uses for its contradiction warnings.
**Handoff.** `export --format handoff` writes a markdown brief for the next agent session: recent decisions, notes grouped by session, top tags, and any unresolved `resolve` ambiguities (a decision key `resolve` reports as `ambiguous`, with both source ids). It covers the last 7 days by default; `--days` controls the window. An empty store, or no notes in the window, gives a clear empty brief instead of an error. The other export filters (`--session`, `--tag`, `--tags`, `--after`, `--before`) narrow the brief the same way they narrow CSV and JSON exports.

**Markdown notes.** `export --format markdown` prints one section per note with its ID, timestamp, session, tags and full text. It supports the same `--session`, `--tag`, `--tags`, `--days`, `--after`, `--before` and `--out` options as other exports. When no notes match, it prints `No notes to export.`

**HTML export.** `export --format html` writes a valid, standalone HTML document (inline styles, no external assets) with one section per note: title where a note has one, otherwise its ID, plus timestamp, session, tags and full text. All note content is HTML-escaped, so stored markup cannot break or inject into the page. It supports the same filters and `--out` as the other export formats, and an empty store still produces a valid page saying there are no notes to export.

**XML export.** `export --format xml` writes a `<notes>` document to stdout or a file named by `--out`. Each `<note>` contains its ID, timestamp, session, optional title, text and a `<tags>` element with one `<tag>` per tag. The usual filters, `--sort` and `--limit` apply. An empty selection produces `<notes />`. If a selected note contains a character XML 1.0 cannot represent, the command fails before opening the output file. Use JSONL for backups that need all metadata.

**Plain text export.** `export --format txt` writes the selected notes in order, with a blank line between notes. It preserves line breaks and omits metadata. An empty selection writes nothing. Use JSONL for backups because `import --format txt` treats blank lines within a note as note boundaries.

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
examples/crewai/    CrewAI remember/recall/search tools example (mock model, no paid key, no core dependency)
editors/vscode/     VS Code extension outline: remember selection and recall from the editor (install from source)
tests/              pytest: store, search, CLI subprocess
```

## Framework plugins

Use agent-memory-mini as the memory layer inside your agent framework.
Each plugin is a small separate package that depends on this core, so
core updates flow through on upgrade. Created by Umesh Tharuka
Malaviarachchi at Histic and Xylos Labs.

Python, on PyPI:

- [LangChain](https://github.com/Xylos-Labs/langchain-agent-memory-mini) - `pip install langchain-agent-memory-mini` (also listed in the [LangChain docs](https://docs.langchain.com/oss/python/integrations/providers/all_providers))
- [LlamaIndex](https://github.com/Xylos-Labs/llama-index-memory-agent-memory-mini) - `pip install llama-index-memory-agent-memory-mini`
- [CrewAI](https://github.com/Xylos-Labs/crewai-agent-memory-mini) - `pip install crewai-agent-memory-mini`
- [Haystack](https://github.com/Xylos-Labs/haystack-agent-memory-mini) - `pip install haystack-agent-memory-mini`
- [Pydantic AI](https://github.com/Xylos-Labs/pydantic-ai-agent-memory-mini) - `pip install pydantic-ai-agent-memory-mini`
- [smolagents](https://github.com/Xylos-Labs/smolagents-agent-memory-mini) - `pip install smolagents-agent-memory-mini`
- [AutoGen](https://github.com/Xylos-Labs/autogen-agent-memory-mini) - `pip install autogen-agent-memory-mini`
- [OpenAI Agents SDK](https://github.com/Xylos-Labs/openai-agents-agent-memory-mini) - `pip install openai-agents-agent-memory-mini`
- [Google ADK](https://github.com/Xylos-Labs/google-adk-agent-memory-mini) - `pip install google-adk-agent-memory-mini`
- [Semantic Kernel](https://github.com/Xylos-Labs/semantic-kernel-agent-memory-mini) - `pip install semantic-kernel-agent-memory-mini`
- [Agno](https://github.com/Xylos-Labs/agno-agent-memory-mini) - `pip install agno-agent-memory-mini`
- [LangGraph](https://github.com/Xylos-Labs/langgraph-agent-memory-mini) - `pip install langgraph-agent-memory-mini`

JavaScript / TypeScript, on npm:

- [Mastra](https://www.npmjs.com/package/mastra-agent-memory-mini) - `npm install mastra-agent-memory-mini`
- [n8n](https://www.npmjs.com/package/n8n-nodes-agent-memory-mini) - `npm install n8n-nodes-agent-memory-mini`
- [Flowise](https://www.npmjs.com/package/flowise-agent-memory-mini) - `npm install flowise-agent-memory-mini`

A [Dify plugin](https://github.com/Xylos-Labs/dify-agent-memory-mini) is
also available from its repo while the marketplace listing is under review.

## Contributors welcome

New contributors are very welcome - this project grows one small,
well-tested change at a time.

- Start with a [good first issue](https://github.com/Xylos-Labs/agent-memory-mini/labels/good%20first%20issue)
  or a [help wanted](https://github.com/Xylos-Labs/agent-memory-mini/labels/help%20wanted) issue.
- Read [CONTRIBUTING.md](CONTRIBUTING.md) for setup, tests and the pull
  request checklist.
- Small fixes, docs improvements and new tests all count. If an issue is
  unclear, ask on the issue before you start.
- If agent-memory-mini is useful to you, starring the repo helps other
  developers discover it - thank you.

Thanks to everyone who has contributed!

[![Contributors](https://contrib.rocks/image?repo=Xylos-Labs/agent-memory-mini)](https://github.com/Xylos-Labs/agent-memory-mini/graphs/contributors)

## Licence

Code: MIT (see [LICENSE](LICENSE)).

## Benchmarks

LoCoMo retrieval benchmark (1,536 questions, categories 1-4, one memory
per conversation turn). Same dataset, same questions, same machine:

![LoCoMo retrieval benchmark table: agent-memory-mini hit@10 0.8066 and p50 latency 16.8 ms, ahead of Mem0, Zep Graphiti and Letta in the same test](docs/benchmark-chart.png)

| Benchmark | agent-memory-mini | Mem0 | Zep Graphiti | Letta |
| --- | ---: | ---: | ---: | ---: |
| hit@1 | **0.3945** | 0.3763 | 0.3047 | 0.3047 |
| hit@5 | **0.7148** | 0.6504 | 0.5579 | 0.5579 |
| hit@10 | **0.8066** | 0.7331 | 0.6621 | 0.6621 |
| MRR@10 | **0.5289** | 0.4920 | 0.4141 | 0.4141 |
| p50 latency | **16.8 ms** | 115.9 ms | 181.8 ms | 421.6 ms |

![LoCoMo retrieval graphs: hit@k line chart and p50 latency bars, agent-memory-mini ahead on quality and speed](docs/benchmark-graphs.png)

Honest caveats: this measures retrieval (finding the right turn), not
LLM-judged answer accuracy. Mem0 ran with infer=False, Graphiti
without LLM extraction and Letta archival search without its agent
loop - retrieval layers only, not their default pipelines.
The benchmark ingest links each turn to the previous one and our link
propagation uses those links; stores without links still get the fusion
and name-boost gains (about 0.764 hit@10 offline, still ahead in this
test), just not the full 0.8066. The 0.8066 code ships in v0.11.0; v0.10.0 scored 0.7194 in the same test.

Code, method and full results:
https://github.com/Xylos-Labs/agent-memory-benchmark

### Context tokens: full history vs recall

On the LoCoMo benchmark (10 conversations, 1,536 questions), sending the full conversation history costs a mean of 28,730 context tokens per question. Sending only the top 10 recalled memories costs a mean of 535 tokens, 98.14% less context (53.7x smaller), while still containing at least one gold evidence turn for 80.66% of questions. Top 20 costs 1,053 tokens (96.33% less) at hit@20 0.8646. Tokens counted with tiktoken cl100k_base; question and prompt template excluded from both sides. This is a context size measurement, not a bill saving claim: caching, prompt design, output tokens and pricing decide real cost, and answer quality is not measured by this table. Full method, caveats and reproduce command: https://github.com/Xylos-Labs/agent-memory-benchmark

Created by Umesh Tharuka Malaviarachchi at Histic and Xylos Labs.

