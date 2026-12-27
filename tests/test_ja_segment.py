"""segment_japanese() behavior tests — run offline (the headword trie is
committed), so only the parse is covered; the promoted-results path that
reads `_stem` lives behind a Qdrant-bound search."""

import pytest

from app.ja import retrieval, segment
from app.ja.headword_index import add_entry
from app.ja.segment import segment_japanese


@pytest.mark.parametrize(
    "inflected,root,reading",
    [
        ("走った", "走る", "はしる"),
        ("食べました", "食べる", "たべる"),
        ("行かなかった", "行く", "いく"),
        ("泳げます", "泳ぐ", "およぐ"),
        ("見ました", "見る", "みる"),
        ("高かった", "高い", "たかい"),
    ],
)
def test_inflected_word_carries_root_entry(inflected: str, root: str, reading: str) -> None:
    """The inflection group embeds the committed dictionary entry of its
    stem — the root verb/adjective the conjugated surface derives from."""
    segments = segment_japanese(inflected)
    assert segments and len(segments) == 1
    stem = segments[0].get("_stem")
    assert stem, f"{inflected}: no _stem on {segments}"
    assert stem["kanji_form"] == root
    assert stem["reading"] == reading
    assert stem["meanings"]


def test_sentence_inflected_chips_carry_stems() -> None:
    """Inside a full sentence, chips rooted in a resolved verb still embed
    the stem entry (事情があって休んだ → 休んだ → 休む); chips whose stem is
    a particle/auxiliary get none."""
    segments = segment_japanese("事情があって休んだ")
    assert segments
    stems = [s.get("_stem") for s in segments]
    assert any(stems)  # at least the main verb resolves


def test_stem_does_not_leak_into_chip_whitelist_fields() -> None:
    """segment_chip() shapes the API chip payload; _stem is internal-only."""
    from app.ja.render import segment_chip

    chip = segment_chip(next(s for s in segment_japanese("走った")))
    assert set(chip) == {"text", "kanji_form", "reading", "meanings",
                         "gloss", "ruby", "options", "approx"}


# ---- Number x counter reading table ----

@pytest.mark.parametrize(
    "num,counter,reading",
    [
        ("2", "日", "ふつか"),
        ("3", "日", "みっか"),
        ("7", "日", "なのか"),
        ("9", "日", "ここのか"),
        ("13", "日", "じゅうさんにち"),
        ("23", "日", "にじゅうさんにち"),
        ("14", "日", "じゅうよっか"),
        ("20", "日", "はつか"),
        ("12", "日", "じゅうににち"),
        ("25", "日", "にじゅうごにち"),
        ("1", "日", ""),  # ついたち vs いちにち: leave to the entry
        ("1", "人", "ひとり"),
        ("2", "人", "ふたり"),
        ("4", "人", "よにん"),
        ("7", "人", "しちにん"),
        ("4", "時", "よじ"),
        ("9", "時", "くじ"),
        ("3", "時", "さんじ"),
        ("20", "歳", "はたち"),
        ("10", "分", "じゅっぷん"),
        ("15", "分", "じゅうごふん"),
        ("25", "歳", "にじゅうごさい"),
        ("あ", "日", ""),  # not a numeral
    ],
)
def test_counter_reading_table(num: str, counter: str, reading: str) -> None:
    from app.ja.segment import _counter_reading

    assert _counter_reading(num, counter) == reading


def test_counter_chip_in_sentence_and_alone() -> None:
    """The table reading lands on the fused chip both inside a sentence and
    as a bare query; a trailing copula after a counter still rides along
    (2日です is the previous/merged behaviour)."""
    sentence = segment_japanese("2日です")
    assert [s["text"] for s in sentence] == ["2日です"]
    assert sentence[0]["reading"] == "ふつかです"
    bare = segment_japanese("2日")
    assert bare and bare[0]["text"] == "2日" and bare[0]["reading"] == "ふつか"


@pytest.mark.parametrize("surface,reading", [
    ("3本", "さんぼん"), ("11本", "じゅういっぽん"), ("30本", "さんじゅっぽん"),
    ("六匹", "ろっぴき"), ("8杯", "はっぱい"), ("3杯", "さんばい"),
    ("4つ", "よっつ"), ("24日間", "にじゅうよっかかん"), ("10日", "とおか"),
    ("34日", "さんじゅうよんにち"), ("1日間", "いちにちかん"), ("3分間", "さんぷんかん"),
    ("14人", "じゅうよにん"), ("9月", "くがつ"), ("21才", "にじゅういっさい"),
    ("3階", "さんがい"), ("6階", "ろっかい"), ("3軒", "さんげん"), ("1泊", "いっぱく"),
    ("0時", "れいじ"),
    ("1日", ""), ("2.5本", ""), ("01本", ""), ("1234杯", ""),
])
def test_counter_readings_in_sentence(surface, reading):
    chip = next(p for p in segment_japanese(surface + "です") if p["text"].startswith(surface))
    expected = reading + chip["text"][len(surface):] if reading else ""
    assert chip["reading"] == expected


def test_calendar_breakdown_agrees_with_dictionary_dates():
    from app.ja.segment import _kanji_number, headword_index

    index = headword_index()
    for day in range(2, 32):  # 1日 has two contextual readings
        segments = segment_japanese(f"{day}日に行く")
        expected = {entry["reading"] for entry in index.get(_kanji_number(day) + "日")}
        assert segments[0]["reading"] in expected, day


@pytest.mark.parametrize(
    "sentence,number,counter,reading",
    [
        ("4ヶ月前", "4", "ヶ月", "かげつ"),
        ("もう12ヵ月前です", "12", "ヵ月", "かげつ"),
        ("約12カ月後", "12", "カ月", "かげつ"),
        ("約１２カ月後", "\uff11\uff12", "カ月", "かげつ"),
        ("1ケ月間", "1", "ケ月", "かげつ"),
        ("10か月", "10", "か月", "かげつ"),
        ("6箇月前", "6", "箇月", "かげつ"),
        ("もう4ｹ月前", "4", "ｹ月", "かげつ"),
        ("3か所で", "3", "か所で", "かしょで"),
        ("2カ国から", "2", "カ国", "かこく"),
        ("4時間前", "4", "時間", "じかん"),
        ("123枚です", "123", "枚です", "まいです"),
        ("3曲を歌う", "3", "曲", "きょく"),
    ],
)
def test_fused_counter_has_suffix_ruby(sentence, number, counter, reading) -> None:
    from app.ja.render import segment_chip

    segments = segment_japanese(sentence)
    chip = segment_chip(next(s for s in segments if s["text"] == number + counter))
    prefix, *suffix = chip["ruby"]
    assert prefix == {"text": number, "rt": None}
    assert "".join(p["text"] for p in chip["ruby"]) == number + counter
    assert "".join(p["rt"] or p["text"] for p in suffix) == reading
    assert chip["reading"] == ""  # The suffix isn't a pronunciation for the whole chip.


def test_counter_and_ordinal_glosses_are_contextual() -> None:
    chips = segment_japanese("3本目の本")
    assert chips[0]["meanings"] == ["3 · counter for long, cylindrical things"]
    assert chips[1]["meanings"] == ["ordinal suffix (Nth)"]
    assert "book" in chips[-1]["meanings"]
    assert "eye" in segment_japanese("目が痛い")[0]["meanings"]


@pytest.mark.parametrize(
    "sentence,chips",
    [
        # Content word + terminal copula: the copula is its own chip.
        ("学生です", ["学生", "です"]),
        ("学生だ", ["学生", "だ"]),
        ("学生だった", ["学生", "だった"]),
        ("学生でした", ["学生", "でした"]),
        ("静かです", ["静か", "です"]),
        ("元気です", ["元気", "です"]),
        ("水です", ["水", "です"]),
        ("静かな部屋です", ["静かな", "部屋", "です"]),
        ("有名な人です", ["有名な", "人", "です"]),
        # Pronouns are content words too — the merged chip (何です) matches
        # no dictionary entry, so the copula splits off after them as well.
        ("何ですか", ["何", "です", "か"]),
        ("誰ですか", ["誰", "です", "か"]),
        ("それですね", ["それ", "です", "ね"]),
        ("あの店のケーキはとても美味しいです", None),
        # Auxiliary / particle / non-independent / continuative: merge as
        # before — the split must not disturb these.
        ("食べました", ["食べました"]),
        ("行かなかった", ["行かなかった"]),
        ("行きませんでした", ["行きませんでした"]),
        ("行かなかったです", ["行かなかったです"]),
        ("美しくないです", ["美しく", "ないです"]),
        ("美味しくなかったです", ["美味しく", "なかったです"]),
        ("食べるんです", ["食べる", "んです"]),
        ("学生じゃないです", ["学生じゃ", "ないです"]),
        ("2日です", ["2日です"]),
        ("7人でした", ["7人でした"]),
        ("山で", ["山で"]),
        ("学生で", ["学生で"]),
        # Past-tense auxiliary だ (助動詞-タ) must still merge.
        ("休んだ", ["休んだ"]),
        ("読んだ", ["読んだ"]),
        ("飲んだ", ["飲んだ"]),
    ],
)
def test_copula_is_its_own_chip(sentence: str, chips: list[str] | None) -> None:
    """です/だ are words after a content word, not inflection tails:
    美味しいです must not become a pseudo-headword that matches no dictionary
    entry or result card. Every auxiliary/particle case keeps the previous
    merged grouping."""
    segments = segment_japanese(sentence) or []
    texts = [s["text"] for s in segments]
    if chips is None:
        assert texts[-2:] == ["美味しい", "です"], texts
        assert all(s["text"] != "美味しいです" for s in segments)
    else:
        assert texts == chips, texts


def test_iteration_mark_stays_inside_the_japanese_run() -> None:
    """々 (U+3005) is part of the word, not a Latin suffix: a sentence like
    我々は… must reach Sudachi whole. Treating it as mixed text split the
    query into 我 + 々は… and every chip lost its furigana."""
    segments = segment_japanese("我々は祖父の名前を息子に名付けた")
    assert segments
    texts = [s["text"] for s in segments]
    assert texts[0] == "我々", texts
    assert "祖父" in texts and "名前" in texts and "息子" in texts, texts
    assert segments[0]["reading"] == "われわれ"
    assert not any(text.startswith("々") for text in texts), texts


def test_mixed_query_leading_english_still_segments() -> None:
    """"JavaScript不要のLite版へ切り替え" starts with Latin, so is_japanese
    routes it en_* — but it is mostly Japanese content and must still
    decompose (regression: the breakdown was gated on route == "ja")."""
    segments = segment_japanese("javascript不要のlite版へ切り替え")
    assert segments
    texts = [s["text"] for s in segments]
    assert "不要" in texts and "切り替え" in texts, texts


def test_arrow_separated_japanese_phrase_segments() -> None:
    """A →-separated suffix is another Japanese phrase, not an English gloss:
    the whole query must reach Sudachi so 語を検索できます decomposes too."""
    segments = segment_japanese("検索可能な単語やフレーズ → 語を検索できます")
    assert segments
    texts = [s["text"] for s in segments]
    assert "フレーズ" in texts
    assert "語" in texts and "を" in texts and "できます" in texts
    assert not any("→" in text for text in texts)


@pytest.mark.parametrize(
    "n,kanji",
    [
        (10, "十"), (25, "二十五"), (13, "十三"), (300, "三百"),
        (4000, "四千"), (1111, "千百十一"), (100, "百"), (1000, "千"), (101, "百一"), (1, "一"), (20, "二十"),
    ],
)
def test_kanji_number(n: int, kanji: str) -> None:
    from app.ja.segment import _kanji_number

    assert _kanji_number(n) == kanji


@pytest.mark.parametrize(
    "query,alias",
    [
        ("25日", "二十五日"),  # ２５日/二十五日 entries exist for both readings
        ("1人", "一人"),
        ("2日", "二日"),
        ("4時", "四時"),
        ("100円", "百円"),
        ("1000年", "千年"),
        ("1ヶ月", "一ヶ月"),
        ("1ｹ月", "一箇月"),
        ("1つ", "一つ"),
        ("12分", None),  # 十二分 is じゅうにぶん "more than enough"
        ("49日", None),  # 四十九日 names a Buddhist observance
        ("0本", None),
        ("01回", None),
        ("25kg", None),  # untabled counter unit
        ("12345日", None),  # beyond the alias ε-range
        ("二十五日", None),  # already kanji-spelled
        ("train", None),
    ],
)
def test_counter_alias(query: str, alias: str | None) -> None:
    from app.ja.segment import _counter_alias

    assert _counter_alias(query) == alias


@pytest.mark.parametrize("query", ["²日", "⑤人"])
def test_non_decimal_digit_counter_does_not_fall_back(query: str) -> None:
    """``"²".isdigit()`` is true but ``int("²")`` raises; the counter chip must
    still come from the Sudachi parse, not the approximate greedy fallback."""
    segments = segment_japanese(query)
    assert segments
    assert not any(s.get("approx") for s in segments)


def test_counter_reading_accepts_fullwidth_digits() -> None:
    from app.ja.segment import _counter_reading

    assert _counter_reading("\uff12", "日") == _counter_reading("2", "日") == "ふつか"
    assert _counter_reading("²", "日") == ""


def test_tokenizer_is_safe_under_concurrency() -> None:
    """One shared Sudachi tokenizer raises 'Tokenizer is already in use' under
    concurrent calls, silently degrading parses; results must match serial."""
    from concurrent.futures import ThreadPoolExecutor

    from app.ja.segment import morph_hint

    sentences = ["事情があって休んだ", "日本語を勉強しています", "昨日は雨が降りました", "美味しいです"]
    expected = {s: (segment_japanese(s), morph_hint(s)) for s in sentences}
    assert all(hint for _, hint in expected.values())
    work = sentences * 25
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda s: (s, segment_japanese(s), morph_hint(s)), work))
    for s, segs, hint in results:
        assert (segs, hint) == expected[s]


@pytest.mark.parametrize("query", ["Ｔシャツ", "ｔシャツ", "Tシャツ", "tシャツ"])
def test_latin_headwords_match_their_capitalised_spelling(query):
    assert segment._latin_alias(query) == "Ｔシャツ"
    assert retrieval.route_query(query) == "ja"


@pytest.mark.parametrize("query", ["日本のAIを学ぶ", "私はTVを見る"])
def test_particles_glued_to_latin_are_parsed(query: str) -> None:
    texts = [s["text"] for s in segment_japanese(query)]
    assert "を" in texts and "".join(texts) == query


@pytest.mark.parametrize("query", ["猫が好き。", "元気ですか\uff1f"])
def test_trailing_punctuation_makes_no_chip(query: str) -> None:
    assert all(any(c.isalnum() for c in s["text"]) for s in segment_japanese(query))


@pytest.mark.parametrize(("query", "reading"), [("3分の1", "さんぶん"), ("2分の1", "にぶん")])
def test_fraction_is_not_read_as_minutes(query: str, reading: str) -> None:
    assert segment_japanese(query)[0]["reading"] == reading


def test_index_keeps_homographs_with_the_same_reading() -> None:
    index: dict[str, list[dict]] = {}
    for meaning in ("accomplice", "guru", "guru"):
        add_entry(index, {"reading": "グル", "meanings": [meaning]})
    assert [e["meanings"] for e in index["グル"]] == [["accomplice"], ["guru"]]
