"""Tests for romaji-to-kana transliteration and retrieval integration (no Qdrant/LLM)."""

import pytest
from fastapi.testclient import TestClient

from app import api
from app.ja import retrieval
from app.ja.transliterate import hiragana_to_katakana, romaji_to_hiragana, transliterate_query

client = TestClient(api.app)


@pytest.mark.parametrize(
    ("romaji", "expected"),
    [
        ("ohayou", "おはよう"),
        ("ohayō", "おはよう"),
        ("katanaka", "かたなか"),
        ("katakana", "かたかな"),
        ("taberu", "たべる"),
        ("tabeta", "たべた"),
        ("tabemashita", "たべました"),
        ("konnichiwa", "こんにちわ"),
        ("konnichiha", "こんにちは"),
        ("konna", "こんな"),
        ("konnna", "こんな"),
        ("kin'youbi", "きんようび"),
        ("shimbun", "しんぶん"),
        ("tempura", "てんぷら"),
        ("matcha", "まっちゃ"),
        ("kitte", "きって"),
        ("xtsu", "っ"),
        ("ko-hi-", "こーひー"),
    ],
)
def test_romaji_to_hiragana(romaji: str, expected: str) -> None:
    assert romaji_to_hiragana(romaji) == expected


def test_romaji_to_hiragana_rejects_non_romaji() -> None:
    for word in ("courage", "walk", "how", "say", "strength"):
        assert romaji_to_hiragana(word) is None


def test_hiragana_to_katakana() -> None:
    assert hiragana_to_katakana("かたかな") == "カタカナ"
    assert hiragana_to_katakana("こーひー") == "コーヒー"


def test_transliterate_query_resolves_katakana_loanwords() -> None:
    assert transliterate_query("ohayou") == "おはよう"
    assert transliterate_query("katanaka") == "かたなか"
    assert transliterate_query("katakana") == "かたかな"
    assert transliterate_query("terebi") == "テレビ"
    assert transliterate_query("pasokon") == "パソコン"
    assert transliterate_query("koohii") == "コーヒー"
    assert transliterate_query("kōhī") == "コーヒー"
    assert transliterate_query("ko-hi-") == "コーヒー"
    assert transliterate_query("shiitsu") == "シーツ"
    # Common katakana wins over rare hiragana homograph (ホテル vs 火照る, ガス vs 臥す)
    assert transliterate_query("hoteru") == "ホテル"
    assert transliterate_query("gasu") == "ガス"
    # Macron ō → おお when attested in index
    assert transliterate_query("ōkii") == "おおきい"


def test_transliterate_query_resolves_long_vowel_spellings() -> None:
    # Romanisation routinely drops or stretches the long vowel Japanese keeps:
    # the headword trie supplies the attested reading instead of a literal kana
    # transcription. These are the everyday loanwords/place names the opt-in
    # mode exists for.
    assert transliterate_query("bento") == "べんとう"
    assert transliterate_query("ramen") == "ラーメン"
    assert transliterate_query("tofu") == "とうふ"
    assert transliterate_query("judo") == "じゅうどう"
    assert transliterate_query("kendo") == "けんどう"
    assert transliterate_query("shogun") == "しょうぐん"
    assert transliterate_query("kohai") == "こうはい"
    assert transliterate_query("osaka") == "おおさか"
    assert transliterate_query("kyoto") == "きょうと"
    assert transliterate_query("tokyo") == "とうきょう"
    assert transliterate_query("sumo") == "すもう"
    assert transliterate_query("arigato") == "ありがとう"
    assert transliterate_query("sudoku") == "すうどく"
    # The attested spelling runs the other way too: exact words stay exact
    # (and ALL-CAPS still prefers the katakana loanword form).
    assert transliterate_query("sushi") == "すし"
    assert transliterate_query("sensei") == "せんせい"
    assert transliterate_query("katakana") == "かたかな"
    assert transliterate_query("HOTERU") == "ホテル"


def test_transliterate_query_handles_common_spelling_variants() -> None:
    # Casual romaji drops the final long vowel; the dictionary supplies it.
    assert transliterate_query("ohayo") == "おはよう"
    assert transliterate_query("ohayou") == "おはよう"
    assert transliterate_query("ohayō") == "おはよう"
    assert transliterate_query("arigato") == "ありがとう"

    # A long "e" is typed "ee" or "ē" but the dictionary spells it えい.
    # This covers both final (sensei/sensee/sensē) and interior variants.
    assert transliterate_query("sensei") == "せんせい"
    assert transliterate_query("sensee") == "せんせい"
    assert transliterate_query("sensē") == "せんせい"
    assert transliterate_query("gakusee") == "がくせい"
    assert transliterate_query("keeken") == "けいけん"
    assert transliterate_query("kēken") == "けいけん"
    assert transliterate_query("keekaku") == "けいかく"
    assert transliterate_query("kēkaku") == "けいかく"
    assert transliterate_query("meeree") == "めいれい"
    assert transliterate_query("mērei") == "めいれい"
    assert transliterate_query("eego") == "えいご"
    assert transliterate_query("ēgo") == "えいご"
    assert transliterate_query("heesee") == "へいせい"
    assert transliterate_query("seekai") == "せいかい"
    assert transliterate_query("keetai") == "けいたい"
    assert transliterate_query("kētai") == "けいたい"

    # Frequency picks the intended short form for meaning-changing pairs...
    assert transliterate_query("obasan") == "おばさん"
    assert transliterate_query("obaasan") == "おばあさん"
    assert transliterate_query("ojisan") == "おじさん"
    assert transliterate_query("ojiisan") == "おじいさん"
    assert transliterate_query("tokei") == "とけい"
    assert transliterate_query("tōkei") == "とうけい"

    # ...without mangling attested short words or loanword katakana.
    assert transliterate_query("sake") == "さけ"
    assert transliterate_query("kēki") == "ケーキ"
    assert transliterate_query("video") == "ビデオ"


def test_transliterate_query_handles_sentences_and_mixed_input() -> None:
    assert transliterate_query("ohayou gozaimasu") == "おはようございます"
    assert transliterate_query("watashi wa neko ga suki desu") == "わたしはねこがすきです"
    assert transliterate_query("hon o yomu") == "ほんをよむ"
    assert transliterate_query("toukyou e iku") == "とうきょうへいく"
    assert transliterate_query("東京 e iku") == "東京へいく"
    assert transliterate_query("食べru") == "食べる"


def test_transliterate_query_preserves_english_and_japanese() -> None:
    assert transliterate_query("courage") == "courage"
    assert transliterate_query("to walk") == "to walk"
    assert transliterate_query("How do you say rain in Japanese") == "How do you say rain in Japanese"
    assert transliterate_query("光") == "光"


def test_search_with_transliterate_routes_to_japanese_and_separates_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(retrieval, "embed_query", lambda query, **kwargs: ("dense", "sparse"))

    def fake_auto(query: str, num_results: int, *, vectors, route: str) -> list[dict]:
        calls.append((query, route))
        if query == "おはよう":
            return [{
                "id": 1,
                "kanji_form": "お早う",
                "reading": "おはよう",
                "kanji_forms": ["お早う", "御早う"],
                "readings": ["おはよう"],
                "meanings": ["good morning"],
                "example_sentences": [],
                "is_common": True,
                "text": "お早う [おはよう]: good morning",
                "inflected_forms": [],
                "lsource": [],
                "reading_restrictions": {},
                "variants": None,
                "senses": [{"glosses": ["good morning"], "pos": ["intj"]}],
                "inflection": None,
                "score": 10.0,
            }]
        if query == "べんとう":
            return [{
                "id": 2,
                "kanji_form": "弁当",
                "reading": "べんとう",
                "kanji_forms": ["弁当", "辨当"],
                "readings": ["べんとう"],
                "meanings": ["bento", "Japanese box lunch"],
                "example_sentences": [],
                "is_common": True,
                "text": "弁当 [べんとう]: bento",
                "inflected_forms": [],
                "lsource": [],
                "reading_restrictions": {},
                "variants": None,
                "senses": [{"glosses": ["bento"], "pos": ["noun"]}],
                "inflection": None,
                "score": 10.0,
            }]
        return []

    monkeypatch.setattr(retrieval, "_auto_search", fake_auto)
    retrieval._search_cached.cache_clear()
    try:
        # Off by default: 'ohayou' routes as English word, not Japanese
        off_resp = retrieval.search("ohayou", 5, "auto", rewrite_mode="heuristic", transliterate=False)
        assert off_resp.meta["route"] == "en_word"
        assert off_resp.rewrite.query == "ohayou"
        assert off_resp.rewrite.method == "none"
        assert off_resp.results == ()

        # Enabled: 'ohayou' transliterates to 'おはよう' and routes as Japanese (not served from off cache!)
        on_resp = retrieval.search("ohayou", 5, "auto", rewrite_mode="heuristic", transliterate=True)
        assert on_resp.meta["route"] == "ja"
        assert on_resp.rewrite.original == "ohayou"
        assert on_resp.rewrite.query == "おはよう"
        assert on_resp.rewrite.method == "transliterate"
        assert on_resp.rewrite.changed is True
        assert on_resp.results[0]["kanji_form"] == "お早う"

        # 'katanaka' → 'かたなか' routes as Japanese and gets segment-promoted Japanese results
        kata_resp = retrieval.search("katanaka", 5, "auto", rewrite_mode="heuristic", transliterate=True)
        assert kata_resp.meta["route"] == "ja"
        assert kata_resp.rewrite.query == "かたなか"
        assert kata_resp.rewrite.method == "transliterate"
        assert [r["kanji_form"] for r in kata_resp.results] == ["方", "中"]

        # 'bento' needs the dictionary reading (べんとう), not the literal べんと
        # transcription — the exact case the long-vowel resolver fixes.
        bento_resp = retrieval.search("bento", 5, "auto", rewrite_mode="heuristic", transliterate=True)
        assert bento_resp.meta["route"] == "ja"
        assert bento_resp.rewrite.query == "べんとう"
        assert bento_resp.rewrite.method == "transliterate"
        assert bento_resp.results[0]["kanji_form"] == "弁当"
        assert calls == [
            ("ohayou", "en_word"),
            ("おはよう", "ja"),
            ("かたなか", "ja"),
            ("べんとう", "ja"),
        ]
    finally:
        retrieval._search_cached.cache_clear()


def test_api_search_transliterate_param(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval, "embed_query", lambda query, **kwargs: ("dense", "sparse"))
    monkeypatch.setattr(retrieval, "_auto_search", lambda query, num_results, *, vectors, route: [])
    retrieval._search_cached.cache_clear()
    try:
        r = client.get("/search", params={"q": "katanaka", "transliterate": "true", "log": "false"})
        assert r.status_code == 200
        body = r.json()
        assert body["rewrite"] == {
            "original": "katanaka",
            "query": "かたなか",
            "method": "transliterate",
            "changed": True,
        }
        assert body["meta"]["route"] == "ja"
        assert [res["kanji_form"] for res in body["results"]] == ["方", "中"]

        # The everyday case from the feature request: 'bento' resolves to the
        # dictionary reading, not the literal べんと transcription.
        r = client.get("/search", params={"q": "bento", "transliterate": "true", "log": "false"})
        assert r.status_code == 200
        assert r.json()["rewrite"]["query"] == "べんとう"
    finally:
        retrieval._search_cached.cache_clear()


def test_search_keeps_case_for_all_caps_katakana(monkeypatch) -> None:
    """search() must not lowercase before transliterating, or the ALL-CAPS
    katakana preference (KATAKANA → カタカナ) never fires from the search box."""
    import time

    from app.ja import retrieval

    seen: list[str] = []

    def fake(rw, num_results, mode, t0, t1):
        seen.append(rw.query)
        return retrieval.SearchResponse(results=(), rewrite=rw, mode=mode, latency_ms=0), time.perf_counter()

    monkeypatch.setattr(retrieval, "_retrieve_rewritten", fake)
    retrieval._search_cached.cache_clear()
    try:
        retrieval.search("KATAKANA", 5, "auto", rewrite_mode="heuristic", transliterate=True)
        retrieval.search("katakana", 5, "auto", rewrite_mode="heuristic", transliterate=True)
    finally:
        retrieval._search_cached.cache_clear()
    assert seen == ["カタカナ", "かたかな"]


def test_transliterate_query_long_e_run_is_bounded() -> None:
    """A long run of ``e`` (ええ marks) must not fan out combinatorially (CPU DoS)."""
    import time

    calls = 0

    def lookup(term: str) -> list[dict]:
        nonlocal calls
        calls += 1
        return []

    start = time.monotonic()
    assert transliterate_query("e" * 150, lookup=lookup) == "え" * 150
    # Just under the trie-lookup cutoff still exercises the ええ → えい search.
    transliterate_query("e" * 24, lookup=lookup)
    assert time.monotonic() - start < 1.0
    assert calls < 20_000
