import pytest

from app.ja import retrieval, segment


@pytest.mark.parametrize(("query", "katakana"), [
    ("こんぴゅーたー", "コンピューター"),
    ("こおひい", "コーヒー"),
])
@pytest.mark.parametrize("transliterate", [False, True])
def test_hiragana_search_matches_attested_katakana(
    monkeypatch: pytest.MonkeyPatch, query: str, katakana: str, transliterate: bool,
) -> None:
    calls: list[str] = []

    def fake_search(word, *args, **kwargs):
        calls.append(word)
        return [{"reading": katakana}] if word == katakana else []

    monkeypatch.setattr(retrieval, "embed_query", lambda *args, **kwargs: None)
    monkeypatch.setattr(retrieval, "_auto_search", fake_search)
    retrieval._search_cached.cache_clear()
    try:
        result = retrieval.search(f"{query}?", transliterate=transliterate)
        assert calls == [query, katakana]
        assert result.rewrite.original == f"{query}?"
        assert result.rewrite.query == katakana
        assert result.rewrite.method == "kana"
        assert result.results[0]["reading"] == katakana
    finally:
        retrieval._search_cached.cache_clear()


@pytest.mark.parametrize("query", [
    "せんせい", "はし", "たべました", "きのうべんとうをたべました", "コーヒー", "coffee",
])
def test_hiragana_fallback_does_not_redirect_normal_queries(query: str) -> None:
    assert segment._hiragana_alias(query) is None


def test_hiragana_sentence_keeps_its_breakdown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval, "embed_query", lambda *args, **kwargs: None)
    monkeypatch.setattr(retrieval, "_auto_search", lambda *args, **kwargs: [])
    retrieval._search_cached.cache_clear()
    try:
        query = "きのうべんとうをたべました"
        result = retrieval.search(query)
        assert result.rewrite.query == query
        assert not result.rewrite.changed
        assert [s["text"] for s in result.meta["segments"]] == ["きのう", "べんとう", "を", "たべました"]
    finally:
        retrieval._search_cached.cache_clear()


@pytest.mark.parametrize("inflection", [None, "past"])
def test_hiragana_fallback_preserves_live_results(
    monkeypatch: pytest.MonkeyPatch, inflection: str | None,
) -> None:
    calls: list[str] = []
    original_hit = {"reading": "こひ", "inflection": inflection}

    def fake_search(query, *args, **kwargs):
        calls.append(query)
        # A stale trie knows コーヒー but the live collection only returned a
        # fuzzy hit. If there was an exact inflection, don't try the alias.
        return [original_hit] if query == "こおひい" else [{"reading": "ミルク"}]

    monkeypatch.setattr(retrieval, "embed_query", lambda *args, **kwargs: None)
    monkeypatch.setattr(retrieval, "_auto_search", fake_search)
    monkeypatch.setattr(retrieval, "segment_japanese", lambda query: ())
    retrieval._search_cached.cache_clear()
    try:
        result = retrieval.search("こおひい")
        assert calls == (["こおひい"] if inflection else ["こおひい", "コーヒー"])
        assert result.rewrite.query == "こおひい"
        assert not result.rewrite.changed
        assert result.results == (original_hit,)
    finally:
        retrieval._search_cached.cache_clear()
