import re
from datetime import datetime, timedelta, timezone

import pytest

from agent_memory import search as search_mod


def _rec(text, tags=None):
    return {
        "id": "x",
        "timestamp": "2026-11-29T00:00:00+00:00",
        "session": "default",
        "text": text,
        "tags": tags or [],
    }


def _rec_at(text, when, tags=None):
    rec = _rec(text, tags)
    rec["timestamp"] = when.isoformat()
    return rec


def test_recall_min_score_before_recency_limit():
    strong, weak = _rec("login bug"), _rec("login")
    args = dict(sort="recency", limit=1, fuzzy=True)
    assert search_mod.recall([strong, weak], "login bug", **args) == [weak]
    assert search_mod.recall([strong, weak], "login bug", min_score=2, **args) == [strong]
    assert search_mod.recall([strong, weak], "login bug", min_score=2.001, **args) == []


def test_recall_min_score_includes_boundary_and_does_not_create_matches():
    recs = [_rec("login"), _rec("other")]
    scores = search_mod.bm25_scores(recs, ["login"])
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    threshold = scores[0] + search_mod.recency_bonus(recs[0], now)
    assert search_mod.recall(recs, "login", now=now, min_score=threshold) == recs[:1]
    assert search_mod.recall(recs, "login", now=now, min_score=threshold + 1e-8) == []
    assert search_mod.recall(recs, "login", now=now, min_score=0) == recs[:1]
    assert search_mod.recall(recs, "", min_score=0.5) == []


def test_recall_ranks_best_match_first():
    recs = [_rec("login bug fixed"), _rec("login page style"), _rec("database migration")]
    out = search_mod.recall(recs, "login bug")
    assert [r["text"] for r in out] == ["login bug fixed", "login page style"]


def test_recall_matches_tags():
    recs = [_rec("something else", tags=["auth"])]
    assert search_mod.recall(recs, "auth") == recs


def test_recall_no_match_is_empty():
    assert search_mod.recall([_rec("hello")], "zzz") == []


def test_recall_empty_query_is_newest_first():
    recs = [_rec("first"), _rec("second")]
    assert [r["text"] for r in search_mod.recall(recs, "", limit=2)] == ["second", "first"]


def test_recall_sort_recency_newest_first_ignoring_score():
    recs = [_rec("login bug fixed"), _rec("login page style")]
    out = search_mod.recall(recs, "login bug", sort="recency")
    assert [r["text"] for r in out] == ["login page style", "login bug fixed"]


def test_recall_sort_score_is_default():
    recs = [_rec("login bug fixed"), _rec("login page style")]
    out = search_mod.recall(recs, "login bug", sort="score")
    assert [r["text"] for r in out] == ["login bug fixed", "login page style"]
    assert [r["text"] for r in search_mod.recall(recs, "login bug")] == [
        "login bug fixed",
        "login page style",
    ]


@pytest.mark.parametrize("query", ["login bug", "LOGIN BUG"])
def test_recall_exact_matches_phrase_in_text_only(query):
    match = _rec("fixed the Login Bug today")
    recs = [
        match,
        _rec("bug in the login flow"),
        _rec("login page"),
        _rec("unrelated", tags=["login bug"]),
    ]
    assert search_mod.recall(recs, query, exact=True) == [match]


@pytest.mark.parametrize(
    "query, matching, other",
    [
        ("C++", "use C++ here", "use C here"),
        ("!!!", "done!!!", "done!"),
        ("CAFÉ", "meet at the café", "meet at the cafe"),
        ("STRASSE", "die Straße", "die Gasse"),
        ("login  bug", "fixed login  bug", "fixed login bug"),
    ],
)
def test_recall_exact_preserves_punctuation_whitespace_and_unicode(query, matching, other):
    match = _rec(matching)
    assert search_mod.recall([match, _rec(other)], query, exact=True) == [match]


@pytest.mark.parametrize("sort", ["score", "recency"])
def test_recall_exact_orders_matches_newest_first_and_limits(sort):
    recs = [
        _rec("login bug first"),
        _rec("login bug second"),
        _rec("login bug third"),
        _rec("bug in login"),
    ]
    assert search_mod.recall(recs, "login bug", limit=2, sort=sort, exact=True) == [
        recs[2],
        recs[1],
    ]


def test_recall_exact_empty_query_lists_newest():
    recs = [_rec("first"), _rec("second")]
    assert search_mod.recall(recs, "", exact=True) == recs[::-1]


def test_recall_exact_no_match_is_empty():
    assert search_mod.recall([_rec("hello")], "zzz", exact=True) == []


def test_recall_recency_ranks_newer_first_on_equal_keyword_score():
    now = datetime.now(timezone.utc)
    recs = [
        _rec_at("old login note", now - timedelta(days=90)),
        _rec_at("new login note", now),
    ]
    out = search_mod.recall(recs, "login", now=now)
    assert [r["text"] for r in out] == ["new login note", "old login note"]


def test_recall_recency_bonus_halves_every_30_days():
    now = datetime.now(timezone.utc)
    assert search_mod.recency_bonus(_rec_at("login note", now), now) == 2.0
    assert search_mod.recency_bonus(_rec_at("login note", now - timedelta(days=30)), now) == 1.0
    assert search_mod.recency_bonus(_rec_at("login note", now - timedelta(days=90)), now) == 0.25


def test_recall_recency_outranks_older_note_with_more_keyword_hits():
    now = datetime.now(timezone.utc)
    recs = [
        _rec_at("login bug fixed long ago", now - timedelta(days=90)),
        _rec_at("login page style", now),
    ]
    out = search_mod.recall(recs, "login bug", now=now)
    assert [r["text"] for r in out] == ["login page style", "login bug fixed long ago"]


def test_recall_recency_bonus_never_creates_a_match():
    now = datetime.now(timezone.utc)
    recs = [_rec_at("unrelated note", now)]
    assert search_mod.recall(recs, "login", now=now) == []


def test_recall_recency_sort_ignores_score_and_bonus():
    now = datetime.now(timezone.utc)
    recs = [
        _rec_at("login page style", now),
        _rec_at("login bug fixed long ago", now - timedelta(days=90)),
    ]
    out = search_mod.recall(recs, "login bug", sort="recency", now=now)
    assert [r["text"] for r in out] == [
        "login bug fixed long ago",
        "login page style",
    ]


def test_recall_record_without_timestamp_ranks_on_keywords_only():
    now = datetime.now(timezone.utc)
    undated = {"id": "x", "session": "default", "text": "login page", "tags": []}
    assert search_mod.recency_bonus(undated, now) == 0.0
    assert search_mod.score_record(undated, ["login"], now) == pytest.approx(
        search_mod.bm25_scores([undated], ["login"])[0]
    )
    assert search_mod.recall([undated], "login", now=now) == [undated]


def test_recall_recency_falls_back_to_recorded_at():
    now = datetime.now(timezone.utc)
    rec = _rec_at("login page", now)
    rec["timestamp"] = "not-a-date"
    rec["recorded_at"] = now.isoformat()
    assert search_mod.recency_bonus(rec, now) == 2.0


def test_recall_recency_treats_naive_timestamp_as_utc():
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    rec = _rec_at("login page", now)
    rec["timestamp"] = "2026-11-29T00:00:00"
    assert search_mod.recency_bonus(rec, now) == 2.0


@pytest.mark.parametrize(
    "a, b, distance",
    [
        ("logni", "login", 1),
        ("login", "logout", 3),
        ("kitten", "sitting", 3),
        ("bug", "bog", 1),
        ("same", "same", 0),
        ("", "abc", 3),
    ],
)
def test_edit_distance_counts_transposition_as_one(a, b, distance):
    assert search_mod.edit_distance(a, b) == distance


def test_recall_fuzzy_matches_transposed_typo():
    recs = [_rec("login bug fixed"), _rec("database migration")]
    assert search_mod.recall(recs, "logni bug", fuzzy=True) == [recs[0]]


def test_recall_fuzzy_matches_substituted_typo():
    recs = [_rec("login bug fixed"), _rec("database migration")]
    assert search_mod.recall(recs, "bog", fuzzy=True) == [recs[0]]


def test_recall_fuzzy_matches_tags():
    recs = [_rec("something else", tags=["auth"])]
    assert search_mod.recall(recs, "auht", fuzzy=True) == recs


def test_recall_fuzzy_is_case_insensitive():
    recs = [_rec("login bug fixed")]
    assert search_mod.recall(recs, "LOGNI BUG", fuzzy=True) == recs


def test_recall_fuzzy_ranks_best_match_first():
    recs = [_rec("login page style"), _rec("login bug fixed")]
    out = search_mod.recall(recs, "logni bug", fuzzy=True)
    assert [r["text"] for r in out] == ["login bug fixed", "login page style"]


def test_recall_fuzzy_no_match_is_empty():
    assert search_mod.recall([_rec("hello")], "zzz", fuzzy=True) == []


def test_recall_fuzzy_short_tokens_need_exact_match():
    # One edit in two letters is a different word, not a typo.
    assert search_mod.recall([_rec("go to the shop")], "og", fuzzy=True) == []


def test_recall_fuzzy_empty_query_lists_newest():
    recs = [_rec("first"), _rec("second")]
    assert search_mod.recall(recs, "", fuzzy=True) == recs[::-1]


def test_recall_fuzzy_sort_recency_newest_first_ignoring_score():
    recs = [_rec("login page style"), _rec("login bug fixed")]
    out = search_mod.recall(recs, "logni bug", sort="recency", fuzzy=True)
    assert [r["text"] for r in out] == ["login bug fixed", "login page style"]


def test_recall_regex_matches_pattern_in_text():
    recs = [_rec("fixed bug #42 in login"), _rec("login page style")]
    assert search_mod.recall(recs, "bug #[0-9]+", regex=True) == [recs[0]]


def test_recall_regex_is_case_insensitive():
    recs = [_rec("fixed Bug #42 in login")]
    assert search_mod.recall(recs, "BUG #[0-9]+", regex=True) == recs


def test_recall_regex_does_not_search_tags():
    recs = [_rec("nothing here", tags=["bug #42"])]
    assert search_mod.recall(recs, "bug #[0-9]+", regex=True) == []


def test_recall_regex_no_match_is_empty():
    assert search_mod.recall([_rec("hello")], "bug #[0-9]+", regex=True) == []


@pytest.mark.parametrize("sort", ["score", "recency"])
def test_recall_regex_orders_matches_newest_first_and_limits(sort):
    recs = [
        _rec("fixed bug #1 first"),
        _rec("fixed bug #2 second"),
        _rec("fixed bug #3 third"),
        _rec("bug without number"),
    ]
    assert search_mod.recall(recs, "bug #[0-9]+", limit=2, sort=sort, regex=True) == [
        recs[2],
        recs[1],
    ]


def test_recall_regex_invalid_pattern_raises():
    with pytest.raises(re.error):
        search_mod.recall([_rec("hello")], "bug [", regex=True)


def test_recall_prefix_matches_words_starting_with_query():
    recs = [
        _rec("login page style"),
        _rec("logout flow"),
        _rec("check the logs"),
        _rec("database migration"),
    ]
    out = search_mod.recall(recs, "log", limit=10)
    # All three match once, so BM25 length normalisation ranks the
    # shortest note first; the two longer notes tie and break newest first.
    assert [r["text"] for r in out] == [
        "logout flow",
        "check the logs",
        "login page style",
    ]


def test_recall_short_query_does_not_prefix_match():
    recs = [_rec("login page style"), _rec("logout flow"), _rec("check the logs")]
    assert search_mod.recall(recs, "lo") == []


def test_recall_exact_match_ranks_above_prefix_match():
    recs = [_rec("login page"), _rec("log entry")]
    out = search_mod.recall(recs, "log")
    assert [r["text"] for r in out] == ["log entry", "login page"]


def test_recall_prefix_matches_tags():
    recs = [_rec("something else", tags=["logging"])]
    assert search_mod.recall(recs, "log") == recs


def test_recall_three_char_token_matches_exact_and_prefix():
    recs = [_rec("bug in the code"), _rec("bugs in the code"), _rec("unrelated")]
    out = search_mod.recall(recs, "bug", limit=10)
    assert [r["text"] for r in out] == ["bug in the code", "bugs in the code"]


def test_recall_short_token_still_matches_exactly():
    assert search_mod.recall([_rec("go to the shop")], "go") == [_rec("go to the shop")]


def test_search_text_ranks_more_query_words_first():
    recs = [
        _rec("login page style"),
        _rec("login bug fixed"),
        _rec("database migration"),
    ]
    out = search_mod.search_text(recs, "login bug")
    assert [r["text"] for r in out] == ["login bug fixed", "login page style"]


def test_search_text_distinct_words_beat_repetition():
    recs = [_rec("login login login"), _rec("login bug")]
    out = search_mod.search_text(recs, "login bug")
    assert [r["text"] for r in out] == ["login bug", "login login login"]


def test_search_text_phrase_beats_scattered_words():
    recs = [_rec("bug in the login flow"), _rec("login bug fixed")]
    out = search_mod.search_text(recs, "login bug")
    assert [r["text"] for r in out] == ["login bug fixed", "bug in the login flow"]


def test_search_text_more_occurrences_rank_first():
    recs = [_rec("login page"), _rec("login login page")]
    out = search_mod.search_text(recs, "login")
    assert [r["text"] for r in out] == ["login login page", "login page"]


def test_search_text_ties_break_newest_first():
    recs = [_rec("login first"), _rec("login second")]
    out = search_mod.search_text(recs, "login")
    assert [r["text"] for r in out] == ["login second", "login first"]


def test_search_text_is_case_insensitive_substring_of_text_only():
    recs = [
        _rec("Fixed the LOGIN flow"),
        _rec("unrelated note", tags=["login"]),
    ]
    assert search_mod.search_text(recs, "log") == [recs[0]]
    assert search_mod.search_text(recs, "LOGIN") == [recs[0]]


def test_search_text_regex_matches_pattern_case_insensitively():
    recs = [
        _rec("todo: fix the login flow"),
        _rec("FIXME and TODO both listed"),
        _rec("unrelated note", tags=["TODO"]),
    ]
    out = search_mod.search_text(recs, "TODO|FIXME", regex=True)
    # More matches rank first; the tag-only note never matches.
    assert [r["text"] for r in out] == [
        "FIXME and TODO both listed",
        "todo: fix the login flow",
    ]


def test_search_text_regex_ties_break_newest_first_and_limit():
    recs = [_rec("error 500"), _rec("error 404"), _rec("error 503")]
    out = search_mod.search_text(recs, r"error \d+", regex=True, limit=2)
    assert [r["text"] for r in out] == ["error 503", "error 404"]
    assert search_mod.search_text(recs, "zzz", regex=True) == []
    assert search_mod.search_text(recs, "  ", regex=True) == []


def test_search_text_regex_invalid_pattern_raises():
    with pytest.raises(re.error):
        search_mod.search_text([_rec("login")], "[unclosed", regex=True)


def test_search_text_limit_and_no_match():
    recs = [_rec("login one"), _rec("login two"), _rec("login three")]
    assert len(search_mod.search_text(recs, "login", limit=2)) == 2
    assert search_mod.search_text(recs, "zzz") == []
    assert search_mod.search_text(recs, "  ") == []


def test_recall_bm25_all_query_terms_beat_repeated_single_term():
    # Fixed store, same timestamp: only BM25 separates the notes. The
    # note matching every term wins over one repeating a single term.
    recs = [
        _rec("login login login login login login"),
        _rec("login rate limit exceeded"),
        _rec("database migration plan"),
    ]
    out = search_mod.recall(recs, "login rate limit")
    assert [r["text"] for r in out] == [
        "login rate limit exceeded",
        "login login login login login login",
    ]


def test_recall_bm25_short_note_beats_long_note_with_same_matches():
    recs = [
        _rec("login rate limit " + " ".join(["filler"] * 30)),
        _rec("login rate limit"),
    ]
    out = search_mod.recall(recs, "login rate limit")
    assert [r["text"] for r in out] == [
        "login rate limit",
        "login rate limit " + " ".join(["filler"] * 30),
    ]


def test_recall_bm25_rare_term_beats_common_term():
    # "login" is in almost every note, "zebra" in one, so inverse
    # document frequency makes the zebra note win despite being older
    # in file order and matching the same number of query terms.
    recs = [
        _rec("zebra crossing"),
        _rec("login page"),
        _rec("login form"),
        _rec("login button"),
        _rec("login screen"),
    ]
    out = search_mod.recall(recs, "login zebra", limit=10)
    assert out[0]["text"] == "zebra crossing"


def test_bm25_term_frequency_saturates():
    recs = [
        _rec("login alpha beta gamma"),
        _rec("login login beta gamma"),
        _rec("login login login gamma"),
        _rec("unrelated note here now"),
    ]
    one, two, three, none = search_mod.bm25_scores(recs, ["login"])
    assert none == 0.0
    assert 0 < one < two < three
    # Each extra repetition adds less than the previous one.
    assert two - one > three - two


def test_bm25_repeated_query_token_counts_once():
    recs = [_rec("login page"), _rec("database migration")]
    assert search_mod.bm25_scores(recs, ["login", "login"]) == search_mod.bm25_scores(
        recs, ["login"]
    )


def test_bm25_empty_inputs_score_zero():
    assert search_mod.bm25_scores([], ["login"]) == []
    assert search_mod.bm25_scores([_rec("login page")], []) == [0.0]
    assert search_mod.bm25_scores([_rec(""), _rec("")], ["login"]) == [0.0, 0.0]


def test_bm25_counts_tags_and_prefix_matches():
    tagged = _rec("something else", tags=["login"])
    prefix_twice = _rec("login logout")
    prefix_once = _rec("login page")
    scores = search_mod.bm25_scores([tagged, prefix_twice, prefix_once], ["log"])
    assert scores[0] > 0
    assert scores[1] > scores[2] > 0


def test_recall_sort_relevance_is_alias_for_default_bm25():
    recs = [
        _rec("login login login login login login"),
        _rec("login rate limit exceeded"),
    ]
    expected = ["login rate limit exceeded", "login login login login login login"]
    for sort in ("score", "relevance"):
        out = search_mod.recall(recs, "login rate limit", sort=sort)
        assert [r["text"] for r in out] == expected
    out = search_mod.recall(recs, "login rate limit")
    assert [r["text"] for r in out] == expected


def test_recall_exact_with_relevance_sort_still_phrase_only_newest_first():
    recs = [
        _rec("login bug first"),
        _rec("bug in the login flow"),
        _rec("login bug second"),
    ]
    out = search_mod.recall(recs, "login bug", sort="relevance", exact=True)
    assert [r["text"] for r in out] == ["login bug second", "login bug first"]


def test_score_record_is_bm25_plus_recency_bonus():
    now = datetime.now(timezone.utc)
    recs = [
        _rec_at("login rate limit exceeded", now),
        _rec_at("login page style", now - timedelta(days=30)),
        _rec_at("database migration", now),
    ]
    bm25 = search_mod.bm25_scores(recs, ["login", "rate", "limit"])
    for rec, base in zip(recs, bm25):
        assert search_mod.score_record(
            rec, ["login", "rate", "limit"], now, corpus=recs
        ) == pytest.approx(base + search_mod.recency_bonus(rec, now))
