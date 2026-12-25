"""Keyword, fuzzy, regex, exact, semantic, hybrid and embedding recall.

Keyword recall ranks by BM25 over the notes being searched (text + tags):
term frequency saturates instead of counting without limit, rare query
terms weigh more than common ones (inverse document frequency), and long
notes are normalised down so the best note wins instead of the longest one.
The recency bonus from #117 stays on top of the BM25 score: it starts at
2 points for a note from today and halves every 30 days (1 at 30 days,
0.5 at 60 days, 0.25 at 90 days), so a recent note can still outrank an
older note, while BM25 decides between notes of a similar age. Ties break
by file order (newest stored first). Empty query returns newest first.
``--sort relevance`` is an alias for the default score order;
``--sort recency`` ignores the score entirely.

Fuzzy mode tolerates small typos: a query token matches a note token when
their edit distance is small (insert, delete, substitute or an adjacent
transposition each cost 1). Regex mode searches the query as a regular
expression over note text only, ignoring case.

Keyword mode also matches by prefix: a query token of at least 3 characters
matches a note token it starts, so `log` matches `login`, `logout` and
`logs`, while a shorter token such as `lo` must match exactly. An exact
match still ranks above a prefix match at an equal score.

The `search` command is a plain text search over note text only (tags do
not count as matches): see `search_text` for its ranking.

Hybrid mode (`recall --hybrid`) fuses rankings with reciprocal rank
fusion: BM25 plus TF-IDF, or BM25 plus embeddings when the optional
embeddings extra is installed (see `embeddings.py`) - TF-IDF and BM25
are both keyword signals, so fusing all three double-counts keywords
against the one meaning-based ranking. A name boost rewards notes
mentioning the capitalised names in the query, and a share of a
strong match propagates along explicit note links, so a linked
neighbour can surface beside the note that matched. When a plain
store path is passed, BM25 and TF-IDF scores come from the
persistent inverted index sidecar in `index.py`, with a silent
full-scan fallback.

Embedding mode (`recall --embed`) ranks by cosine similarity to a
local embedding model, so a note about a vehicle matches a query
about a car even with no shared words. It needs the optional
``agent-memory-mini[embeddings]`` extra; without it, recall raises
``embeddings.EmbeddingsUnavailable`` with the install hint.

Semantic mode (`recall --semantic`) ranks by TF-IDF cosine similarity
over the whole note vocabulary instead of BM25: every term in a note
contributes to its vector, rare terms weigh more, repeated terms count
with diminishing returns, and a light stemmer folds word forms together
(`deploying`, `deployed` and `deployment` all match). Cosine similarity
rewards notes whose overall term mix resembles the query, so a note
covering every query concept outranks one repeating a single keyword.
It is still pure standard library: no embeddings, no model download.
"""

import math
import re
from datetime import datetime, timezone

_TOKEN = re.compile(r"[a-z0-9]+")

RECENCY_HALF_LIFE_DAYS = 30
RECENCY_MAX_BONUS = 2.0

# Standard BM25 parameters: k1 controls how fast repeated terms saturate,
# b controls how strongly long notes are normalised down.
BM25_K1 = 1.5
BM25_B = 0.75


def tokens(text: str) -> list:
    return _TOKEN.findall((text or "").lower())


_time_cache: dict = {}


def _record_time(record: dict) -> datetime | None:
    """Note time from `timestamp`, falling back to `recorded_at`.

    Naive timestamps are read as UTC. Returns None when neither field parses.
    Parsed values are cached by their raw strings: recall computes a
    recency bonus for every match, and re-parsing the same ISO strings
    on every query was a measurable slice of warm latency.
    """
    cache_key: tuple | None = (record.get("timestamp"), record.get("recorded_at"))
    try:
        return _time_cache[cache_key]
    except KeyError:
        pass
    except TypeError:  # unhashable field values in a hand-edited store
        cache_key = None
    parsed_time = _parse_record_time(record)
    if cache_key is not None:
        if len(_time_cache) > 20000:
            _time_cache.clear()
        _time_cache[cache_key] = parsed_time
    return parsed_time


_epoch_cache: dict = {}


def _record_epoch(record: dict) -> float | None:
    cache_key: tuple | None = (record.get("timestamp"), record.get("recorded_at"))
    try:
        return _epoch_cache[cache_key]
    except KeyError:
        pass
    except TypeError:
        cache_key = None
    noted_at = _parse_record_time(record)
    epoch = noted_at.timestamp() if noted_at is not None else None
    if cache_key is not None:
        if len(_epoch_cache) > 20000:
            _epoch_cache.clear()
        _epoch_cache[cache_key] = epoch
    return epoch


def _parse_record_time(record: dict) -> datetime | None:
    for field in ("timestamp", "recorded_at"):
        raw = record.get(field)
        if not raw:
            continue
        try:
            parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    return None


def recency_bonus(record: dict, now: datetime | None = None) -> float:
    """Recency bonus for one record: up to 2 points, halving every 30 days.

    A note dated in the future counts as new. A record without a usable
    timestamp gets no bonus, so it ranks on keyword hits alone.
    """
    epoch = _record_epoch(record)
    if epoch is None:
        return 0.0
    now = now or datetime.now(timezone.utc)
    age_days = max(0.0, (now.timestamp() - epoch) / 86400)
    return RECENCY_MAX_BONUS * 0.5 ** (age_days / RECENCY_HALF_LIFE_DAYS)


def _prefix_matches(token: str, haystack: set) -> bool:
    """True when `token` matches a haystack token exactly or as its prefix.

    Tokens shorter than 3 characters must match exactly: a two-letter
    prefix matches too many words to be useful.
    """
    if token in haystack:
        return True
    if len(token) < 3:
        return False
    return any(word.startswith(token) for word in haystack)


def keyword_score(record: dict, query_tokens: list) -> int:
    """Number of query tokens found in the record text or tags.

    A query token counts when it matches a record token exactly or as a
    prefix of it (at least 3 characters); each token scores 1 either way.
    """
    haystack = " ".join([record.get("text", ""), " ".join(record.get("tags", []))])
    hay = set(tokens(haystack))
    return sum(1 for t in query_tokens if _prefix_matches(t, hay))


def exact_token_count(record: dict, query_tokens: list) -> int:
    """Number of query tokens that appear exactly in the record text or tags."""
    haystack = " ".join([record.get("text", ""), " ".join(record.get("tags", []))])
    return len(set(query_tokens) & set(tokens(haystack)))


def _record_tokens(record: dict) -> list:
    """Tokens of one note: its text plus its tags, as keyword recall sees it."""
    haystack = " ".join([record.get("text") or "", " ".join(record.get("tags") or [])])
    return tokens(haystack)


def _term_frequency(token: str, doc_tokens: list) -> int:
    """Occurrences of a query token in a note, counting prefix matches.

    A query token of at least 3 characters also counts note tokens it
    starts, exactly as keyword matching has always behaved; shorter
    tokens must match exactly.
    """
    if len(token) < 3:
        return doc_tokens.count(token)
    return sum(1 for word in doc_tokens if word.startswith(token))


def bm25_scores(records: list, query_tokens: list) -> list:
    """BM25 score of every record for the query, aligned with `records`.

    Statistics (document frequency and average note length) come from
    `records` itself, so callers that filter first rank within the
    filtered set. Repeated query tokens count once. The inverse document
    frequency uses the positive form ln(1 + (N - df + 0.5) / (df + 0.5)),
    so a term present in every note still scores a little instead of
    zero or a negative value. No recency bonus is included here.
    """
    terms = list(dict.fromkeys(query_tokens))
    if not records or not terms:
        return [0.0] * len(records)
    docs = [_record_tokens(r) for r in records]
    avg_len = sum(len(d) for d in docs) / len(docs)
    if avg_len == 0:
        return [0.0] * len(records)
    frequencies = [[_term_frequency(t, d) for t in terms] for d in docs]
    idf = []
    for j in range(len(terms)):
        df = sum(1 for row in frequencies if row[j] > 0)
        idf.append(math.log(1 + (len(records) - df + 0.5) / (df + 0.5)))
    scores = []
    for doc, row in zip(docs, frequencies):
        length_norm = 1 - BM25_B + BM25_B * len(doc) / avg_len
        score = 0.0
        for tf, weight in zip(row, idf):
            if tf:
                score += weight * tf * (BM25_K1 + 1) / (tf + BM25_K1 * length_norm)
        scores.append(score)
    return scores


_STEM_SUFFIXES = ("ing", "edly", "ed", "ment", "ness", "ure", "ion", "es", "s")


def _stem(token: str) -> str:
    """Fold a token to a rough stem for semantic matching.

    Strips one common suffix (`deploying`/`deployed`/`deployment` all
    become `deploy`, `migration` and `migrating` become `migrat`,
    `failure` and `failed` become `fail`, `notes` becomes `note`) and
    undoes a doubled final consonant left by `-ing`/`-ed` (`stopping`
    becomes `stop`). Short tokens are left alone, `-es` only strips
    after a sibilant and `-s` never strips from a double `s`, so
    distinct words like `class` never merge into another stem.
    """
    if len(token) <= 4:
        return token
    for suffix in _STEM_SUFFIXES:
        if not token.endswith(suffix) or len(token) - len(suffix) < 3:
            continue
        stem = token[: -len(suffix)]
        if suffix == "ion" and not stem.endswith("t"):
            continue
        if suffix == "es" and not stem.endswith(("s", "x", "z", "ch", "sh")):
            continue
        if suffix == "s" and token.endswith("ss"):
            continue
        if suffix in ("ing", "ed") and len(stem) >= 2 and stem[-1] == stem[-2]:
            stem = stem[:-1]
        return stem
    return token


def tfidf_scores(records: list, query_tokens: list) -> list:
    """TF-IDF cosine similarity of every record to the query, 0.0 to 1.0.

    Aligned with `records`. Document vectors cover the full stemmed
    vocabulary of each note (text plus tags); term frequency is
    sublinear (1 + ln tf) and inverse document frequency is the
    smoothed ln(1 + N / df) over `records`, so callers that filter
    first rank within the filtered set, exactly like BM25. The query
    is weighted the same way. Notes with no usable tokens (empty text
    and no tags) and queries with no tokens score 0.0. No recency
    bonus is included here.
    """
    query_terms = [_stem(t) for t in query_tokens]
    if not records or not query_terms:
        return [0.0] * len(records)
    docs = [[_stem(t) for t in _record_tokens(r)] for r in records]
    doc_freq: dict = {}
    for doc in docs:
        for term in set(doc):
            doc_freq[term] = doc_freq.get(term, 0) + 1

    def idf(term: str) -> float:
        return math.log(1 + len(records) / doc_freq.get(term, len(records)))

    def vector(terms: list) -> dict:
        counts: dict = {}
        for term in terms:
            counts[term] = counts.get(term, 0) + 1
        return {term: (1 + math.log(count)) * idf(term) for term, count in counts.items()}

    query_vec = vector(query_terms)
    query_norm = math.sqrt(sum(w * w for w in query_vec.values()))
    if query_norm == 0:
        return [0.0] * len(records)
    scores = []
    for doc in docs:
        if not doc:
            scores.append(0.0)
            continue
        doc_vec = vector(doc)
        doc_norm = math.sqrt(sum(w * w for w in doc_vec.values()))
        if doc_norm == 0:
            scores.append(0.0)
            continue
        dot = sum(weight * doc_vec.get(term, 0.0) for term, weight in query_vec.items())
        scores.append(dot / (query_norm * doc_norm))
    return scores


# Reciprocal rank fusion constant. The textbook 60 flattens the top
# ranks so much that a note ranked first by one signal barely beats a
# note ranked tenth by both; 10 keeps the head of each ranking
# decisive, which measured better on the LoCoMo retrieval benchmark
# (see the agent-memory-benchmark repo) across every conversation.
RRF_K = 10

# Hybrid name boost: fraction of the query's capitalised names found
# in a note, times this weight, added to the fused score (which spans
# roughly 0.02-0.18 at RRF_K = 10). Names are the strongest exact
# signal in a question - "What did Alice say about the move?" - and
# keyword ranking alone dilutes them among the other query words.
ENTITY_BOOST = 0.04

# Hybrid link propagation: a note inherits this share of the best
# fused score among its explicitly linked neighbours, so context
# stored beside a strong match (the previous turn, a follow-up note)
# can surface with it. Explicit links only, never shared tags: tags
# are too broad to carry relevance.
LINK_PROPAGATION = 0.3

_ENTITY = re.compile(r"\b[A-Z][a-zA-Z]+\b")
_ENTITY_STOP = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "to",
    "in",
    "on",
    "at",
    "for",
    "with",
    "from",
    "is",
    "was",
    "were",
    "did",
    "do",
    "does",
    "when",
    "what",
    "who",
    "where",
    "why",
    "how",
    "which",
    "whom",
    "whose",
    "i",
}


def entity_terms(query: str) -> set:
    """Capitalised name-like terms in the query, lowercased.

    Sentence-starting question words are excluded; everything else
    capitalised (Alice, Berlin, Acme) counts as a name a matching
    note should mention.
    """
    return {w.lower() for w in _ENTITY.findall(query or "")} - _ENTITY_STOP


def _hybrid_boosts(
    records: list, fused: list, query: str, entity_counts: list | None = None
) -> list:
    """Add the name boost and link propagation to fused hybrid scores.

    `entity_counts`, when given, is the per-record count of matched
    query names from the inverted index postings, so the boost does
    not retokenise every note per query.
    """
    names = entity_terms(query)
    scores = list(fused)
    if names and entity_counts is not None:
        for i, matched in enumerate(entity_counts):
            if matched:
                scores[i] += ENTITY_BOOST * matched / len(names)
    elif names:
        pattern = re.compile(
            r"\b(?:" + "|".join(re.escape(name) for name in sorted(names)) + r")\b"
        )
        for i, record in enumerate(records):
            haystack = " ".join(
                [record.get("text") or "", " ".join(record.get("tags") or [])]
            ).lower()
            matched = len(set(pattern.findall(haystack)))
            if matched:
                scores[i] += ENTITY_BOOST * matched / len(names)
    by_id = {}
    for i, record in enumerate(records):
        note_id = str(record.get("id") or "").strip().lower()
        if note_id:
            by_id[note_id] = i
    neighbours: dict = {}
    for i, record in enumerate(records):
        for link in record.get("links") or []:
            j = by_id.get(str(link).strip().lower())
            if j is not None and j != i:
                neighbours.setdefault(i, set()).add(j)
                neighbours.setdefault(j, set()).add(i)
    if neighbours:
        base = list(scores)
        for i, linked in neighbours.items():
            best = max(base[j] for j in linked)
            if best > 0:
                scores[i] += LINK_PROPAGATION * best
    return scores


def hybrid_scores(*score_lists: list) -> list:
    """Reciprocal rank fusion of two or more rankings.

    Only positive scores rank; a note found by several rankings beats
    a note found by one. Ranks are 1-based, ties share file order.
    """
    fused = [0.0] * max((len(scores) for scores in score_lists), default=0)
    for scores in score_lists:
        ranked = sorted(
            ((score, i) for i, score in enumerate(scores) if score > 0),
            reverse=True,
        )
        for rank, (_score, i) in enumerate(ranked, 1):
            fused[i] += 1.0 / (RRF_K + rank)
    return fused


def score_record(
    record: dict,
    query_tokens: list,
    now: datetime | None = None,
    corpus: list | None = None,
) -> float:
    """BM25 score plus recency bonus for one record.

    BM25 needs corpus statistics, so pass the notes being searched as
    `corpus`; without it the record alone is the corpus, which keeps the
    score usable but makes every matched term equally rare.
    """
    records = corpus if corpus is not None else [record]
    try:
        index = records.index(record)
    except ValueError:
        index = None
    bm25 = bm25_scores(records, query_tokens)[index] if index is not None else 0.0
    return bm25 + recency_bonus(record, now)


def edit_distance(a: str, b: str) -> int:
    """Optimal string alignment distance between two strings.

    Insert, delete, substitute and an adjacent transposition each cost 1,
    so a swapped pair of letters (the most common typo) costs 1, not 2.
    """
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev_prev = None
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            best = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and prev_prev is not None and ca == b[j - 2] and a[i - 2] == cb:
                best = min(best, prev_prev[j - 2] + 1)
            cur.append(best)
        prev_prev, prev = prev, cur
    return prev[-1]


def _fuzzy_matches(token: str, haystack: set) -> bool:
    """True when `token` matches a haystack token exactly or with a small typo.

    Tokens shorter than 3 characters must match exactly: one edit in two
    letters is not a typo, it is a different word. Longer tokens allow one
    edit, or two edits once the token is at least 6 characters long.
    """
    if token in haystack:
        return True
    if len(token) < 3:
        return False
    allowance = 2 if len(token) >= 6 else 1
    return any(edit_distance(token, word) <= allowance for word in haystack)


def fuzzy_score_record(record: dict, query_tokens: list) -> int:
    haystack = " ".join([record.get("text", ""), " ".join(record.get("tags", []))])
    hay = set(tokens(haystack))
    return sum(1 for t in query_tokens if _fuzzy_matches(t, hay))


def compile_regex(query: str) -> "re.Pattern":
    """Compile a recall pattern, searching note text ignoring case.

    Raises re.error for an invalid pattern; callers turn that into a
    user-facing error.
    """
    return re.compile(query, re.IGNORECASE)


def recall(
    records: list,
    query: str,
    limit: int = 5,
    sort: str = "score",
    exact: bool = False,
    fuzzy: bool = False,
    regex: bool = False,
    semantic: bool = False,
    hybrid: bool = False,
    embed: bool = False,
    embedder=None,
    store_path=None,
    include_superseded: bool = False,
    now: datetime | None = None,
    min_score: float | None = None,
) -> list:
    """Return up to `limit` records.

    sort="score" (alias "relevance"): best BM25 score plus recency bonus
    first, newest first on ties (default).
    sort="recency": newest first, ignoring score.
    min_score filters matches by their unrounded score before sorting and limiting.
    Keyword ranking is BM25 over `records` (term frequency, inverse
    document frequency and length normalisation), with a recency bonus on
    top: 2 points for a note from today, halving every 30 days. A keyword
    token of at least 3 characters also matches a note token it starts,
    with an exact match ranking above a
    prefix match at an equal score; shorter tokens must match exactly.
    exact=True: match a case-insensitive phrase in text only. All matches have
    equal scores, so both sort modes return newest first.
    fuzzy=True: match query tokens tolerantly, so a small typo still matches.
    Each query token scores 1 when it fuzzy-matches a token in text or tags.
    regex=True: treat the query as a regular expression over note text only,
    ignoring case. All matches have equal scores, so both sort modes return
    newest first. Raises re.error for an invalid pattern.
    hybrid=True: fuse rankings with reciprocal rank fusion - BM25
    plus TF-IDF, or BM25 plus the embedding ranking when the optional
    embeddings extra is installed or an `embedder` callable is
    injected (TF-IDF would double-count the keyword signal). Notes
    mentioning the query's capitalised names get a boost, and a share
    of a strong match propagates along explicit note links.
    store_path enables the
    persistent index sidecar for plain (unfiltered, unencrypted)
    stores, with silent fallback to the full scan.
    embed=True: rank by local embedding cosine similarity (see
    `embeddings.py`); notes with no positive similarity do not match.
    Raises embeddings.EmbeddingsUnavailable when the optional extra
    is missing and no `embedder` callable is injected.
    semantic=True: rank by TF-IDF cosine similarity over stemmed note
    terms (see `tfidf_scores`), with the same recency bonus on top
    scaled to the 0.0-1.0 cosine range. Notes sharing no stemmed term
    with the query do not match. An empty query lists newest first,
    exactly like keyword mode.
    Outdated notes (superseded by another note, see conflict.py) are
    excluded in every mode unless include_superseded=True.
    """
    outdated = set()
    if not include_superseded:
        from . import conflict as conflict_mod

        outdated = conflict_mod.superseded_ids(records)
    query_tokens = tokens(query)
    phrase = query.casefold() if exact else ""
    pattern = compile_regex(query) if regex else None
    now = now or datetime.now(timezone.utc)
    # BM25 statistics cover every record handed in, matched or not; the
    # other modes keep their equal-score behaviour and skip it.
    plain = not (exact or regex or fuzzy)
    index = None
    if query_tokens and plain and store_path is not None:
        try:
            from . import index as index_mod

            index = index_mod.load_or_build(store_path, records)
        except Exception:
            index = None
    if query_tokens and plain and (hybrid or not (semantic or embed)):
        if index is not None:
            from . import index as index_mod

            bm25 = index_mod.bm25_scores(index, len(records), query_tokens)
        else:
            bm25 = bm25_scores(records, query_tokens)
    else:
        bm25 = [0.0] * len(records)
    if query_tokens and plain and (hybrid or semantic):
        if index is not None:
            from . import index as index_mod

            tfidf = index_mod.tfidf_scores(index, len(records), query_tokens)
        else:
            tfidf = tfidf_scores(records, query_tokens)
    else:
        tfidf = [0.0] * len(records)
    embed_scores = [0.0] * len(records)
    if plain and query.strip() and (embed or hybrid):
        from . import embeddings as embeddings_mod

        if embed:
            embed_scores = embeddings_mod.embedding_scores(
                records, query, embedder=embedder, store_path=store_path
            )
        elif embedder is not None or embeddings_mod.available():
            try:
                embed_scores = embeddings_mod.embedding_scores(
                    records, query, embedder=embedder, store_path=store_path
                )
            except embeddings_mod.EmbeddingsUnavailable:
                embed_scores = [0.0] * len(records)
    fused = None
    if hybrid and query_tokens and plain:
        if any(score > 0 for score in embed_scores):
            fused = hybrid_scores(bm25, embed_scores)
        else:
            fused = hybrid_scores(bm25, tfidf)
        entity_counts = None
        names = entity_terms(query)
        if names and index is not None:
            from . import index as index_mod

            entity_counts = index_mod.exact_counts(index, len(records), sorted(names))
        fused = _hybrid_boosts(records, fused, query, entity_counts)
    scored = []
    for i, r in enumerate(records):
        if outdated and str(r.get("id", "")).strip().lower() in outdated:
            continue
        score: float = 0.0
        if exact:
            score = int(phrase in r.get("text", "").casefold())
        elif regex:
            score = int(pattern is not None and pattern.search(r.get("text", "")) is not None)
        elif fuzzy:
            score = fuzzy_score_record(r, query_tokens) if query_tokens else 0
        elif hybrid and query_tokens and plain:
            if fused is None or fused[i] == 0:
                continue
            # RRF scores span roughly 0.02-0.18; scale recency to match.
            score = fused[i] + recency_bonus(r, now) / 100
        elif embed and query.strip():
            if embed_scores[i] == 0:
                continue
            score = embed_scores[i] + recency_bonus(r, now) / 10
        elif semantic and query_tokens:
            # Cosine similarity is 0.0-1.0, so scale the recency bonus
            # down by the same factor BM25 scores roughly span; a note
            # sharing no stemmed term with the query never matches.
            if tfidf[i] == 0:
                continue
            score = tfidf[i] + recency_bonus(r, now) / 10
        elif query_tokens:
            # A record only matches on keyword hits (BM25 above zero);
            # the recency bonus ranks matches, it never turns a
            # non-match into one.
            if bm25[i] == 0:
                continue
            score = bm25[i] + recency_bonus(r, now)
        else:
            score = 0
        if min_score is None or score >= min_score:
            scored.append((score, i, r))
    # Keep only matches when there is a query; empty query lists newest.
    if query_tokens or exact or regex or (embed and query.strip()):
        scored = [s for s in scored if s[0] > 0]
    if sort == "recency":
        scored.sort(key=lambda s: s[1], reverse=True)
    else:
        scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
        if plain and query_tokens:
            # Exact matches rank above prefix matches at an equal
            # score. Scores are floats with a recency bonus, so exact
            # ties are rare; only tied groups pay for the exact-token
            # count instead of every match tokenising its text again.
            exact_counts_list = None
            start = 0
            while start < min(len(scored), limit):
                end = start + 1
                while end < len(scored) and scored[end][0] == scored[start][0]:
                    end += 1
                if end - start > 1:
                    if index is not None and exact_counts_list is None:
                        from . import index as index_mod

                        exact_counts_list = index_mod.exact_counts(
                            index, len(records), query_tokens
                        )
                    group = scored[start:end]
                    group.sort(
                        key=lambda s: (
                            exact_counts_list[s[1]]
                            if exact_counts_list is not None
                            else exact_token_count(s[2], query_tokens),
                            s[1],
                        ),
                        reverse=True,
                    )
                    scored[start:end] = group
                start = end
    return [r for _, _, r in scored[:limit]]


def search_text(records: list, query: str, limit: int = 10, regex: bool = False) -> list:
    """Return up to `limit` records whose text matches *query*, best first.

    Matching is a case-insensitive substring search over note text only;
    tags never make a note match (use the CLI `--tag` filter for that).
    The query is split into words, so `log` finds `login` and a note only
    needs one query word to appear. Ranking, best first:

    1. more distinct query words found in the text;
    2. the whole query appearing as a phrase (whitespace normalised);
    3. more total occurrences of the query words;
    4. newest stored first, so ties break the same way as `recall`.

    With `regex=True` the query is a regular expression searched over
    note text only, ignoring case (tags still never match), ranked by
    match count, then newest stored first. An invalid pattern raises
    `re.error`; callers turn that into a user-facing error.

    A blank query matches nothing and returns an empty list; the CLI
    rejects a blank query before calling this.
    """
    if regex:
        if not query.strip():
            return []
        pattern = compile_regex(query)
        regex_scored: list[tuple[tuple[int, int], dict]] = []
        for i, record in enumerate(records):
            count = sum(1 for match in pattern.finditer(record.get("text") or "") if match.group())
            if count:
                regex_scored.append(((count, i), record))
        regex_scored.sort(key=lambda item: item[0], reverse=True)
        return [record for _score, record in regex_scored[:limit]]
    terms = list(dict.fromkeys(query.casefold().split()))
    if not terms:
        return []
    phrase = " ".join(query.casefold().split())
    scored = []
    for i, record in enumerate(records):
        text = (record.get("text") or "").casefold()
        counts = [text.count(term) for term in terms]
        distinct = sum(1 for count in counts if count)
        if not distinct:
            continue
        phrase_hit = int(phrase in " ".join(text.split()))
        scored.append(((distinct, phrase_hit, sum(counts), i), record))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [record for _score, record in scored[:limit]]


# Doctor duplicate detection: two notes are near-duplicates when the
# TF-IDF cosine similarity of their text reaches this threshold. 0.9 is
# deliberately strict - a note that merely covers the same topic scores
# far below it, while the same note saved again with a word or two
# changed scores above it.
NEAR_DUPLICATE_THRESHOLD = 0.9

# Guard for large stores: exact duplicates are found by hashing, so
# they are checked across the whole store, but near-duplicate pairing
# is quadratic in the worst case, so only the most recent this many
# notes are paired for the near-duplicate check.
NEAR_DUPLICATE_MAX_NOTES = 1000


def duplicate_pairs(
    records: list,
    threshold: float = NEAR_DUPLICATE_THRESHOLD,
    max_near_notes: int = NEAR_DUPLICATE_MAX_NOTES,
) -> list:
    """Exact and near-duplicate note pairs, for `doctor` warnings.

    Exact duplicates share the same normalized text (case, punctuation
    and whitespace ignored) and are found across every record given.
    Near-duplicates are pairs whose text TF-IDF cosine similarity is
    at least `threshold` (default 0.9); to keep large stores fast only
    the most recent `max_near_notes` records are paired for that
    check, and only pairs sharing a term are scored. Exact pairs are
    reported once as exact, never again as near. Notes with empty or
    tokenless text are ignored (doctor already warns about empty
    text). Each entry is {"kind": "exact" or "near", "source_ids":
    [id, id], "notes": [record, record], "similarity": float}, ordered
    by the stored position of the first, then the second note, so the
    output is deterministic for the same store.
    """
    normalized = [" ".join(tokens(str(record.get("text") or ""))) for record in records]
    pairs = []
    exact_pairs = set()
    by_text: dict = {}
    for index, text in enumerate(normalized):
        if text:
            by_text.setdefault(text, []).append(index)
    for indexes in by_text.values():
        for pos, first in enumerate(indexes):
            for second in indexes[pos + 1 :]:
                exact_pairs.add((first, second))
                pairs.append((first, second, "exact", 1.0))

    start = max(0, len(records) - max_near_notes) if max_near_notes > 0 else len(records)
    pool = list(range(start, len(records)))
    docs = {index: tokens(str(records[index].get("text") or "")) for index in pool}
    doc_freq: dict = {}
    for index in pool:
        for term in set(docs[index]):
            doc_freq[term] = doc_freq.get(term, 0) + 1
    total = len(pool)

    def vector(index: int) -> dict:
        counts: dict = {}
        for term in docs[index]:
            counts[term] = counts.get(term, 0) + 1
        weights = {
            term: (1 + math.log(count)) * math.log(1 + total / doc_freq[term])
            for term, count in counts.items()
        }
        norm = math.sqrt(sum(w * w for w in weights.values()))
        if norm == 0:
            return {}
        return {term: w / norm for term, w in weights.items()}

    vectors = {index: vector(index) for index in pool}
    postings: dict = {}
    for index in pool:
        for term in vectors[index]:
            postings.setdefault(term, []).append(index)
    candidates = set()
    for indexes in postings.values():
        for pos, first in enumerate(indexes):
            for second in indexes[pos + 1 :]:
                if (first, second) not in exact_pairs:
                    candidates.add((first, second))
    for first, second in sorted(candidates):
        vec_a, vec_b = vectors[first], vectors[second]
        if len(vec_a) > len(vec_b):
            vec_a, vec_b = vec_b, vec_a
        similarity = sum(weight * vec_b.get(term, 0.0) for term, weight in vec_a.items())
        if similarity >= threshold:
            pairs.append((first, second, "near", round(similarity, 4)))

    pairs.sort(key=lambda item: (item[0], item[1]))
    return [
        {
            "kind": kind,
            "source_ids": [records[first].get("id", ""), records[second].get("id", "")],
            "notes": [records[first], records[second]],
            "similarity": similarity,
        }
        for first, second, kind, similarity in pairs
    ]


def suggest_tags(records: list, text: str, limit: int = 5, exclude=None) -> list:
    """Existing store tags ranked by TF-IDF relevance to `text`.

    Each tag already used in the store becomes one document made of the
    text of every note carrying it, and the tags are ranked by TF-IDF
    cosine similarity of that document to `text` (the same weighting
    as `recall --semantic`). Only tags that already exist can be
    suggested, only scores above 0 are returned, and ties break by tag
    name, so suggestions are deterministic for the same store and
    text. Tags in `exclude` (for example tags the user already gave)
    are left out. An empty store, a store with no tags, or text with
    no usable tokens returns an empty list. Each entry is
    {"tag": name, "score": float}.
    """
    query_tokens = tokens(text or "")
    if not records or not query_tokens or limit < 1:
        return []
    excluded = {str(tag).strip().lower() for tag in exclude or [] if str(tag).strip()}
    texts_by_tag: dict = {}
    for record in records:
        for raw_tag in record.get("tags") or []:
            tag = str(raw_tag).strip().lower()
            if tag and tag not in excluded:
                texts_by_tag.setdefault(tag, []).append(str(record.get("text") or ""))
    if not texts_by_tag:
        return []
    tags = sorted(texts_by_tag)
    documents = [{"text": " ".join(texts_by_tag[tag]), "tags": []} for tag in tags]
    scores = tfidf_scores(documents, query_tokens)
    ranked = sorted(
        ((round(score, 4), tag) for tag, score in zip(tags, scores) if score > 0),
        key=lambda item: (-item[0], item[1]),
    )
    return [{"tag": tag, "score": score} for score, tag in ranked[:limit]]
