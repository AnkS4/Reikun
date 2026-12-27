"""Japanese sentence segmentation and the headword trie.

Splits a Japanese query into dictionary entries for the sentence breakdown
(Sudachi morphemes merged against the headword trie, with greedy and bare
fallbacks), and answers headword questions from the same trie: is_headword,
the digit-counter and hiragana aliases search() swaps in, and morph_hint
for grammar explanations. The search pipeline itself is app/ja/retrieval.py,
which calls segment_japanese once a Japanese query has been retrieved.
"""

import logging
import re
import threading
from functools import cache
from typing import Any

from qdrant_client.models import FieldCondition, Filter, MatchValue
from sudachipy import Dictionary as _SudachiDictionary
from sudachipy.tokenizer import Tokenizer as _SudachiTokenizer

from app.common.embedder import warm_models
from app.common.query_rewrite import JAPANESE_RANGES, contains_japanese
from app.config import COLLECTION, PROC_DIR, qdrant_client
from app.ja.counters import COUNTER_FORMS, COUNTER_GLOSSES, COUNTER_VARIANTS, SUFFIX_READINGS
from app.ja.counters import counter_reading as _counter_reading
from app.ja.headword_index import PAYLOAD_FIELDS, TrieIndex, add_entry, build_trie
from app.ja.kanji import has_kanji, is_kanji
from app.ja.transliterate import hiragana_to_katakana, katakana_prolonged, katakana_to_hiragana

# SplitMode.B — middle word units (図書館 one token, 位置+し+て+い+ます still
# separate): the granularity that matches dictionary headwords.
_SPLIT_MODE = _SudachiTokenizer.SplitMode.B

log = logging.getLogger(__name__)

MAX_JA_QUERY_CHARS = 100  # post-rewrite ceiling for Japanese input, shared with
                          # segment_japanese: up to it a ja string gets the
                          # morphological parse — multi-clause sentences stay
                          # usable since each morpheme is its own chip.
                          # Sized from data: ~100% of the Tatoeba example corpus
                          # is ≤80 chars (p99 = 55, median 19); the extra room
                          # covers longer multi-clause input — past it the
                          # input is pasted prose, not a lookup. The cap also
                          # kills the old fall-through where too-long ja
                          # queries got a bare "Nothing found".


def is_headword(term: str) -> bool:
    """True if `term` is a written form of any entry.

    Used by the random-kanji button to skip kanji that aren't standalone
    words. Answered from the mmap'd headword trie when it is already loaded
    (~µs, no network — the trie ships in the image and is warmed at boot);
    before the warm-up finishes it falls back to one filtered Qdrant count
    rather than blocking on the trie build.
    """
    if _headword_index is not None:
        return term in _headword_index
    flt = Filter(should=[
        FieldCondition(key="kanji_form", match=MatchValue(value=term)),
        FieldCondition(key="kanji_forms", match=MatchValue(value=term)),
    ])
    return qdrant_client().count(COLLECTION, count_filter=flt, exact=True).count > 0


# ── Japanese compound queries ────────────────────────────────────────────────

_headword_index: TrieIndex | None = None
_headword_lock = threading.Lock()
_HEADWORD_INDEX_PATH = PROC_DIR / "ja" / "headword_index.marisa"


# Particles that are JMdict entries but not useful as the first hit for a
# sentence split. の's entry is 乃; は/に/を/が often match unrelated
# single-kana nouns. These are grammar, shown explicitly so they aren't
# skipped or mislabeled. Readings are the modern pronunciation — は/へ/を
# keep the historical kana (は→わ, へ→え, を→お) when used as particles.
_PARTICLES = {
    "の": ("の", ("possessive particle",)),
    "は": ("わ", ("topic particle",)),
    "が": ("が", ("subject particle",)),
    "を": ("お", ("object particle",)),
    "に": ("に", ("location / time particle",)),
    "へ": ("え", ("direction particle",)),
    "で": ("で", ("location / means particle",)),
    "と": ("と", ("and / with",)),
    "も": ("も", ("also",)),
    "や": ("や", ("and (listing)",)),
    "か": ("か", ("question particle",)),
    "ね": ("ね", ("seeking agreement",)),
    "よ": ("よ", ("emphasis",)),
    "から": ("から", ("from; because",)),
    "まで": ("まで", ("until; as far as",)),
    "より": ("より", ("than; from",)),
    "って": ("って", ("casual quotation / topic",)),
}

# Auxiliary verbs (助動詞), glossed as grammar — the JMdict entry behind the
# same kana is usually unrelated (ます → 升 "measuring box"; た → 他?). Keyed
# by Sudachi's dictionary_form (ます for まし/ます, う for volitional よ…).
_AUX_GLOSSES = {
    "ます": "polite ending",
    "た": "past tense",
    "ない": "negative ending",
    "ぬ": "negative ending (literary)",
    "ん": "negative ending (casual)",
    "う": "volitional — let's / shall",
    "よう": "volitional — let's / shall",
    "だ": "casual copula — is / am / are",
    "です": "polite copula",
    "らしい": "seems like / -ish",
    "そう": "looks like / hearsay",
    "みたい": "like; seems",
    "たい": "want to ~",
    "べし": "should (べき)",
    "まい": "will not / probably not",
    "れる": "passive / potential",
    "られる": "passive / potential",
    "せる": "causative — make/let ~",
    "させる": "causative — make/let ~",
    "たがる": "wants to ~ (of others)",
    "がる": "shows signs of ~",
    "ず": "without ~ing",
}

# Subsidiary verbs after ~て/〜で (Vて + いる/おく/しまう…) — Sudachi tags them
# plain 動詞, but their JMdict homographs mislead (て+いる → 射る "to shoot"
# where it means "is ~ing"). Keyed by dictionary_form; only applied when the
# previous token is the て/で conjunctive particle (a main-verb いる after が
# still gets its dictionary gloss).
_SUBSIDIARY = {
    "いる": "~ing / is ~ (progressive or continuing state)",
    "おく": "~ in advance / leave ~ as is",
    "しまう": "~ completely / regrettably",
    "みる": "try ~ing",
    "いく": "go on ~ing / ~ away",
    "くる": "start / come to ~",
    "くださる": "honorific — please ~",
    "もらう": "~ for me / have ~ done",
    "くれる": "~ for me (favour)",
    "あげる": "~ for someone (favour)",
    "ほしい": "want ~ done",
    "ある": "is ~ed (resulting state)",
}

# Light nouns and honorifics whose dictionary candidates mislead in sentence
# context: ため glosses "good; cesspool" (為/溜め share the reading) where it
# is "for the sake of"; さん contests with 酸 "acid". Applied only to kana
# surfaces — kanji 為/事/山 keep their real entries.
_GRAMMAR = {
    "ため": "for the sake of ~ / because of ~",
    "こと": "abstract thing / nominalizer — ~ing",
    "もの": "thing / (reason) because ~",
    "ところ": "place / just about to ~",
    "はず": "ought to ~ / expected to ~",
    "わけ": "reason / no wonder ~",
    "ほう": "the ~ one (of two) / direction",
    "うち": "within ~ / while ~",
    "まま": "as-is / unchanged state",
    "さん": "honorific suffix — Mr/Ms ~",
    "くん": "honorific suffix — (junior male) ~",
    "ちゃん": "honorific suffix — (affectionate) ~",
    "さま": "honorific suffix — (formal) ~",
}


# Multi-morpheme conjunctive expressions Sudachi decomposes into
# particle + stem + particle — とともに → と("and") + とも("companion") + に,
# について → に + つい("to take a seat") + て — each piece glossed literally,
# which is wrong as a unit. Keyed by the joined surface; kanji spellings
# (と共に, に就いて) are separate keys because the match is on surfaces.
_COLLOCATIONS = {
    "とともに": "together with ~; along with ~",
    "と共に": "together with ~; along with ~",
    "ともに": "together; jointly",
    "共に": "together; jointly",
    "という": "called ~; that ~ (quotative)",
    "と言う": "called ~; that ~ (quotative)",
    "について": "regarding ~; about ~",
    "に就いて": "regarding ~; about ~",
    "によって": "by ~; by means of ~; depending on ~",
    "に依って": "by ~; by means of ~; depending on ~",
    "に因って": "by ~; by means of ~; depending on ~",
    "により": "by ~; due to ~",
    "によれば": "according to ~",
    "にとって": "for ~; from ~'s standpoint",
    "に対して": "toward ~; in contrast to ~",
    "に関して": "concerning ~; regarding ~",
    "に比べて": "compared to ~",
    "に応じて": "in accordance with ~; depending on ~",
    "として": "as ~; in the capacity of ~",
}




def _num_gloss(norm: str) -> str:
    """'100000' → '100,000'; a decimal like '3.5' keeps its point."""
    return f"{float(norm):,}" if "." in norm else f"{int(norm):,}"


_KC = "零一二三四五六七八九"
_COUNTERS_RE = re.compile(r"(\d{1,4})(\D+)")


def _kanji_number(n: int) -> str:
    """25 → 二十五, 10 → 十, 111 → 百十一. Spelling-level conversion only —
    the phonological irregularities (さんびゃく, ろっぴゃく) matter for
    readings, but the kanji JMdict headwords are written with follows plain
    decimal composition, which is all the alias path needs."""
    if not 1 <= n <= 9999:
        return ""
    out = ""
    for scale, digit in ((1000, n // 1000), (100, n // 100 % 10), (10, n // 10 % 10), (1, n % 10)):
        if not digit:
            continue
        # A 1 in the tens, hundreds or thousands place is the bare unit
        # (十, 百, 千: 111 → 百十一, 1000 → 千); only the ones place spells 一.
        if digit != 1 or scale == 1:
            out += _KC[digit]
        if scale > 1:
            out += {10: "十", 100: "百", 1000: "千"}[scale]
    return out


def _counter_alias(query: str) -> str | None:
    """`25日` → `二十五日` when the kanji spelling is itself a headword.

    JMdict writes counter words kanji-spelled (十三日, 一人), so a digit-typed
    counter lands on nothing in the exact arms while its own entry sits one
    numeral conversion away. Digit surface stays as-is when the spelling
    isn't a headword (二十五時間…) — then the fused chip + reading table
    answer instead. Pure digits without a counter unit are untouched."""
    if not (m := _COUNTERS_RE.fullmatch(query)) or m[2] not in COUNTER_FORMS or int(m[1][0]) == 0:
        return None
    # Optional, like _hiragana_alias: never build the trie (a full Qdrant
    # scroll) just to try a spelling swap.
    if _headword_index is None and not _HEADWORD_INDEX_PATH.is_file():
        return None
    number = _kanji_number(int(m[1]))
    index = headword_index()
    alias = number + m[2]
    if entries := index.get(alias):
        # 十二分 is "more than enough", not twelve minutes. Likewise 四十九日
        # names a memorial day. Don't redirect a numeric count to a headword
        # whose readings only support the lexicalized sense.
        if m[2] in ("分", "日") and (reading := _counter_reading(m[1], m[2])):
            if not any(e["reading"] == reading for e in entries):
                return None
        return alias
    canonical = COUNTER_VARIANTS.get(m[2])
    return number + canonical if canonical and number + canonical in index else None


_HIRAGANA_WORD = re.compile(r"[ぁ-ゖ][ぁ-ゖゝゞー]*")


_HALFWIDTH = {c + 0xFEE0: c for c in range(0x21, 0x7F)}
_FULLWIDTH = str.maketrans({chr(c): chr(c + 0xFEE0) for c in range(0x21, 0x7F) if chr(c).isalnum()})


def _latin_alias(query: str) -> str | None:
    """`Tシャツ` / `ｔシャツ` → the `Ｔシャツ` headword. JMdict spells these with
    full-width capitals, which case folding and ASCII input both miss."""
    if not (contains_japanese(query) and any(ch.isalpha() and ch.isascii() for ch in query.translate(_HALFWIDTH))):
        return None
    if _headword_index is None and not _HEADWORD_INDEX_PATH.is_file():
        return None
    index = headword_index()
    spellings = (query, query.translate(_FULLWIDTH), query.upper().translate(_FULLWIDTH))
    return next((s for s in spellings if s in index), None)


def _hiragana_alias(query: str) -> str | None:
    """Find a whole-word katakana spelling without guessing at sentence parts."""
    if not _HIRAGANA_WORD.fullmatch(query):
        return None
    # This optional fallback should never trigger a Qdrant scroll to build the trie.
    if _headword_index is None and not _HEADWORD_INDEX_PATH.is_file():
        return None
    index = headword_index()
    if query in index:
        return None
    katakana = hiragana_to_katakana(query)
    if katakana in index:
        return katakana
    prolonged = katakana_prolonged(katakana)
    return prolonged if prolonged != katakana and prolonged in index else None


# POS major categories that still drop out of a sentence parse instead of
# getting a bare chip: punctuation/symbols (、。) and whitespace. Anything else
# unresolvable (names, %, loanwords JMdict lacks) keeps a chip — its surface
# plus reading is information; an invisible hole isn't.
_SKIP_POS = {"補助記号", "空白"}


def headword_index() -> TrieIndex:
    """
    Every kanji_form/reading in the collection → minimal entry info.

    Served from `data/processed/ja/headword_index.marisa` — a ~26 MB mmap'd trie
    committed to the repo and baked into the image. Missing file → rebuilt
    from one payload-only Qdrant scroll (~44 requests) and saved for the next
    boot; that fallback keeps the old ~340 MB in-memory dict cost, so
    constrained hosts should ship the file. Either way the result is kept for
    the process lifetime — dictionary contents only change on re-ingest,
    which restarts the app. The double-checked lock keeps concurrent first
    callers from paying for a second build. Used to decompose compound
    Japanese queries ("静かな場所" → 静か + 場所) that have no single
    dictionary entry.
    """
    global _headword_index
    if _headword_index is None:
        with _headword_lock:
            if _headword_index is None:  # another thread may have built it while we waited
                path = _HEADWORD_INDEX_PATH
                _headword_index = TrieIndex(path) if path.exists() else _build_headword_trie(path)
    return _headword_index


_MIN_HEADWORDS = 1000  # the real dictionary has ~200k written forms


def _scroll_headwords() -> dict[str, list[dict]]:
    index: dict[str, list[dict]] = {}
    offset = None
    client = qdrant_client()
    while True:
        # 5,000 points/page was fastest in local benchmarks — past ~5k the
        # payload transfer, not the round trips, dominates (~40 MB total).
        points, offset = client.scroll(
            COLLECTION, with_payload=list(PAYLOAD_FIELDS), with_vectors=False, limit=5000, offset=offset,
        )
        for p in points:
            add_entry(index, p.payload or {})
        if offset is None:
            return index


def _build_headword_trie(path) -> TrieIndex:
    """Rebuild headword_index.marisa from a payload-only scroll — the fallback
    when a boot finds no shipped file (self-provisioning hosts). The
    intermediate dict carries the ~340 MB in-memory cost the trie exists to
    avoid, so deploys should ship the file rather than rely on this.
    A scroll under _MIN_HEADWORDS forms (a half-ingested or test collection)
    still serves this process from an in-memory trie, so callers get one
    cached index instead of a rescan per request, but it is never published:
    every later boot would trust a tiny file on disk as the fallback."""
    index = _scroll_headwords()
    if len(index) < _MIN_HEADWORDS:
        log.warning(
            "headword scroll returned only %d forms (< %d); serving an in-memory trie, not persisting it to %s",
            len(index), _MIN_HEADWORDS, path,
        )
        return TrieIndex.in_memory(index)
    build_trie(index, path)
    return TrieIndex(path)


def _pick(cands: list[dict], reading: str = "") -> dict | None:
    """Resolve a contested written form to one entry: the tokenizer's
    contextual reading (ヒガシ) picks the consistent gloss+reading pair.
    Returns None when nothing disambiguates — better to show all candidates
    (_ambiguous) than a silently wrong first pick."""
    if reading:
        # Morpheme readings are hiragana but katakana entries store katakana
        # readings (烏→カラス), and a compound's joined reading can mix both
        # (its parts carry their entries' readings) — compare both sides
        # script-normalised or a katakana part can never be disambiguated.
        reading = katakana_to_hiragana(reading)
        matches = [e for e in cands if katakana_to_hiragana(e["reading"]) == reading]
        if len(matches) == 1:
            return matches[0]
        # Several entries share this exact reading (居る/射る both いる) —
        # still ambiguous, so show all rather than first.
        return cands[0] if len(cands) == 1 and not matches else None
    return cands[0] if len(cands) == 1 else None


def _ambiguous(surf: str, cands: list[dict]) -> dict:
    """A contested form shown with every candidate's reading+gloss — honest
    ambiguity (東 → ひがし/あずま/…) instead of one misleading gloss."""
    # Common headwords first, then corpus frequency — index order otherwise
    # leads with rarer senses (しかし would show 私窩子 "prostitute" before a
    # common candidate). wf is the Zipf estimate stored per trie candidate.
    ordered = sorted(cands, key=lambda e: (not e["is_common"], -e.get("wf", 0.0)))
    options = [f'{e["reading"] or "—"} — {"; ".join(e["meanings"][:2])}' for e in ordered[:8]]
    if len(ordered) > 8:
        options.append(f"… +{len(ordered) - 8} more")
    return {
        "text": surf,
        "kanji_form": surf,
        "reading": "",
        # One gloss per candidate (kappa first, not the alphabetically-first
        # gloss across every candidate).
        "meanings": list(dict.fromkeys(m for e in ordered for m in e["meanings"][:1]))[:4],
        "options": options,
        # The surface is confirmed — the *gloss* is what's contested — so a
        # headword compound still merges (かっぱ+巻き → かっぱ巻き) and thereby
        # resolves the ambiguity contextually.
        "_idx": True,
    }


_warm_started = False


def warm_headword_index() -> None:
    """
    Kick off the headword_index() build on a daemon thread at app startup —
    the first compound Japanese query then hits a warm (or at least
    in-progress, lock-shared) index instead of paying the whole scroll.
    """
    global _warm_started
    if _warm_started:
        return
    _warm_started = True

    def _warm() -> None:
        try:
            headword_index()
            _tokenizer()  # dictionary load is ~1-2 s — warm it too
        except Exception as exc:  # Qdrant not up yet — the first live compound query retries
            log.warning("headword-index warmup failed: %s", exc)

    def _warm_embedders() -> None:
        # The Docker build only *downloads* the fastembed models; loading the
        # ONNX sessions is 1-3 s per process that the first search would pay.
        # Independent of the trie/Sudachi load, so it runs on its own thread.
        try:
            warm_models()
        except Exception as exc:
            log.warning("embedding-model warmup failed: %s", exc)

    for target in (_warm, _warm_embedders):
        threading.Thread(target=target, daemon=True).start()


@cache
def _sudachi_dictionary() -> _SudachiDictionary:
    """Lazy Sudachi dictionary (~1-2 s load once). Runtime pins sudachidict-small
    (pyproject); core is accepted for environments that install that instead."""
    for name in ("small", "core"):
        try:
            return _SudachiDictionary(dict=name)
        except Exception:
            pass
    raise RuntimeError("sudachipy installed but no sudachidict dictionary package found")


_tokenizer_local = threading.local()


def _tokenizer() -> _SudachiTokenizer:
    """Per-thread Sudachi tokenizer over the shared dictionary.

    A Sudachi tokenizer is not reentrant: concurrent ``tokenize`` calls on one
    instance raise ``SudachiError('Tokenizer is already in use')``, which would
    silently degrade the breakdown to the greedy splitter. Tokenizers are cheap
    once the dictionary is loaded, so each request thread gets its own.
    """
    tok = getattr(_tokenizer_local, "tokenizer", None)
    if tok is None:
        tok = _sudachi_dictionary().tokenizer()
        _tokenizer_local.tokenizer = tok
    return tok


_AUX_POS, _PARTICLE_POS = "助動詞", "助詞"
# Copulas are words of their own after a CONTENT word: 美味しいです is
# 美味しい + です (学生です → 学生 + です, それです → それ + です), unlike
# 食べました where まし/た inflect the verb. Sudachi's LEMMA cannot
# distinguish them — the past auxiliary た/だ (休んだ, 助動詞-タ) also
# lemmatises to だ — so match the conjugation type. Pronouns count as
# content words (何ですか → 何 + です + か); the split is otherwise
# deliberately narrow: after an auxiliary or particle keep the old merge
# (んです, 行きませんでした), and keep the continuative/attributive copulas
# as before (山で, 学生じゃないです, 静かな部屋です). The merged surface
# matches no dictionary entry (and no result card).
_COPULA_CTYPES = {"助動詞-ダ", "助動詞-デス"}
_CONTENT_POS = {"名詞", "代名詞", "形容詞", "形状詞"}
_MERGED_COPULA_FORMS = {"で", "じゃ", "な"}


def _copula_starts_word(prev: _Morph, cur: _Morph) -> bool:
    if cur.ctype not in _COPULA_CTYPES or cur.surf in _MERGED_COPULA_FORMS:
        return False
    return (prev.pos in _CONTENT_POS
            and prev.pos_sub not in ("非自立", "非自立可能"))


class _Morph:
    """Plain-Python snapshot of one Sudachi morpheme (reading already in
    hiragana) so the segmentation passes never re-enter the FFI."""

    __slots__ = ("cform", "ctype", "lemma", "norm", "pos", "pos_sub", "pos_sub2", "reading", "surf")

    def __init__(self, m) -> None:
        pos = m.part_of_speech()
        self.surf = m.surface()
        self.pos, self.pos_sub, self.pos_sub2 = pos[0], pos[1], pos[2]
        self.ctype, self.cform = pos[4], pos[5]
        self.lemma = m.dictionary_form()
        self.norm = m.normalized_form()
        self.reading = katakana_to_hiragana(m.reading_form())


def _is_counter(m: _Morph) -> bool:
    return m.pos == "接尾辞" or "助数詞" in m.pos_sub2 or m.surf in SUFFIX_READINGS


def _segment_sudachi(query: str, index: TrieIndex) -> list[dict] | None:
    """
    Real morphological split of a Japanese sentence: Sudachi gives morpheme
    boundaries, lemmas (食べ → 食べる) and POS, so conjugation tails resolve
    to auxiliary glosses and content words to their actual JMdict entries —
    where greedy longest-match picked any dictionary hit (してい "servant").

    Display grouping: a maximal tail of *ending parts* — 助動詞 auxiliaries
    (まし/た/ない), subsidiary verbs after て/で (いる/しまう…), and the
    conjunctive て/で gluing them — merges with its stem token into ONE
    segment (食べ+まし+た → 食べました, し+て+い+ます → しています). Copulas
    (です/だ) are excluded: they are separate words, so 美味しいです stays
    美味しい + です. The badge shows the inflected word; the tooltip keeps
    the per-morpheme breakdown.
    """
    # Snapshot each morpheme's fields once — every accessor is a Rust FFI call
    # and the passes below would otherwise re-read pos/reading several times
    # per token.
    toks = [_Morph(m) for m in _tokenizer().tokenize(query, _SPLIT_MODE)]
    n = len(toks)

    def _is_te(i: int) -> bool:
        return toks[i].pos == _PARTICLE_POS and toks[i].surf in ("て", "で")

    # Ending flags, computed right-to-left: a て/で conjunctive is an ending
    # part only when what follows is one (て働く keeps its て as a connector).
    ending = [False] * n
    for i in range(n - 1, -1, -1):
        if toks[i].pos == _AUX_POS and not (
                i > 0 and _copula_starts_word(toks[i - 1], toks[i])):
            ending[i] = True
        elif (toks[i].pos == "動詞" and i and _is_te(i - 1)
              and toks[i].lemma in _SUBSIDIARY):
            ending[i] = True
        elif _is_te(i) and i + 1 < n and ending[i + 1]:
            ending[i] = True

    groups: list[list[int]] = []
    for i in range(n):
        if ending[i] and groups:
            groups[-1].append(i)
        else:
            groups.append([i])

    def _gloss(i: int, conj: bool = False) -> dict[str, Any] | None:
        """One morpheme → segment fields; None = unresolvable token (skipped).
        conj marks a て/で used as a conjunctive inside an inflection tail —
        glossed as plain "particle", not its case-particle meaning."""
        m = toks[i]
        surf, pos, reading = m.surf, m.pos, m.reading
        if (surf == "目" and pos == "接尾辞" and i >= 2
                and toks[i - 2].pos_sub == "数詞" and _is_counter(toks[i - 1])):
            return {"text": surf, "kanji_form": surf, "reading": reading, "meanings": ["ordinal suffix (Nth)"]}
        if i and _is_te(i - 1) and (g := _SUBSIDIARY.get(m.lemma)):
            return {"text": surf, "kanji_form": surf, "reading": reading, "meanings": [g]}
        if pos == _PARTICLE_POS:
            if conj and surf in ("て", "で"):
                p_reading, meanings = reading, ("particle",)
            else:
                p_reading, meanings = _PARTICLES.get(surf, (reading, ("particle",)))
            return {"text": surf, "kanji_form": surf, "reading": p_reading, "meanings": list(meanings)}
        if pos == _AUX_POS:
            g = _AUX_GLOSSES.get(m.lemma, "auxiliary")
            # A で after a noun is genuinely two words: the case particle
            # (山で "at the mountain") or the copula's conjunctive (山だ→で
            # "it is a mountain, and…"). Sudachi commits to the copula at
            # clause boundaries, so gloss both readings rather than leave a
            # bare "casual copula" on an instrumental で.
            if m.lemma == "だ" and surf == "で":
                g = "casual copula (continuative) — or で at/by-means-of particle"
            return {"text": surf, "kanji_form": surf, "reading": reading, "meanings": [g]}
        # Kana-spelled function words are grammar glosses, not whichever
        # homograph shares the reading — ため is "for the sake of", not 溜め
        # "cesspool". Kanji surfaces keep the dictionary path.
        if (g := _GRAMMAR.get(surf)) and not has_kanji(surf):
            return {"text": surf, "kanji_form": surf, "reading": reading, "meanings": [g]}
        # Person names aren't JMdict headwords (names live in JMnedict, which
        # isn't indexed), so any hit is a coincidental homophone — ジョン
        # resolved to 煎 "jeon", ジョー to "jaw", the surname 林 to "woods".
        # Bare chip, no guessed label: the POS tag isn't proof enough to
        # gloss it as a name either.
        if m.pos_sub == "固有名詞" and m.pos_sub2 == "人名":
            return {"text": surf, "kanji_form": surf, "reading": reading, "meanings": []}
        # Nouns/verbs/adjectives: the lemma (食べ→食べる, 位置し→位置する) is
        # what a dictionary indexes; the token's reading picks the pair
        # (東→ヒガシ → the ひがし "east" entry, not あずま). When the lemma's
        # candidates can't be resolved, Sudachi's normalized form is the
        # tiebreaker for *kana* surfaces — it carries the disambiguated
        # spelling (いい→良い, しかし→然し, また→又) where the lemma only lists
        # the kana homographs. Kanji surfaces don't retry on a tie: a norm
        # lookup can resolve to a rare reading (来そう → らい "next year" over
        # き "to come"), so they stay honest-ambiguous unless the lemma found
        # nothing at all.
        cands = entry = None
        kana_surf = not has_kanji(surf)
        for form in dict.fromkeys((m.lemma, m.norm, surf)):
            found = index.get(form)
            if not found:
                continue
            if cands is None:
                cands = found
            if entry := _pick(found, reading):
                break
            if not kana_surf:
                break
        if not cands:
            # Numerals aren't JMdict headwords but are self-describing — the
            # normalised value is the gloss (10万 → "100,000"). Only digit
            # values reach here: 万/二/億 are headwords resolved above. No
            # furigana — Sudachi reads digits one-by-one (イチレイレイ).
            if m.pos_sub == "数詞" and m.norm.replace(".", "", 1).isdigit():
                return {"text": surf, "kanji_form": surf, "reading": "",
                        "meanings": [_num_gloss(m.norm)], "_num": True}
            if pos in _SKIP_POS:
                return None
            return {"text": surf, "kanji_form": surf, "reading": reading, "meanings": []}
        if entry:
            # Furigana is the surface's own reading when the surface isn't the
            # canonical written form (起こっ → おこっ); an exact headword keeps
            # the entry's principal reading (明日 → あした over Sudachi's あす).
            # The lemma reading moves to _lemma for the compound merge —
            # dictionary compounds match on canonical readings
            # (精進+料理 → しょうじんりょうり).
            return {"text": surf, **entry, "_lemma": entry["reading"],
                    "reading": entry["reading"] if surf == entry["kanji_form"] else reading,
                    "_idx": True}
        amb = _ambiguous(surf, cands)
        amb["reading"] = reading
        return amb

    parts: list[dict[str, Any]] = []
    for g in groups:
        if len(g) == 1:
            if seg := _gloss(g[0]):
                seg["_start"] = seg["_end"] = g[0]
                parts.append(seg)
            continue
        # Inflected word: one badge for the tail, options = per-morpheme lines.
        lines, meanings = [], []
        # The stem's committed dictionary entry, when it resolved (走った's
        # 走っ → 走る) — lets the promoted-results path below surface the ROOT
        # verb instead of the conjugated surface, which no JMdict entry
        # "is". Ambiguous (_ambiguous) stems carry no "_stem": showing a
        # guessed headword would be confidently wrong.
        stem_entry: dict | None = None
        for i in g:
            seg = _gloss(i, conj=ending[i])
            if seg is None:
                continue
            if i == g[0] and i and toks[i - 1].pos_sub == "数詞":
                if counter_gloss := COUNTER_GLOSSES.get(toks[i].norm):
                    seg = {**seg, "meanings": [counter_gloss], "options": []}
            if stem_entry is None and i == g[0] and seg.get("_idx") and "options" not in seg:
                stem_entry = seg
            # One summary gloss per part — except the conjunctive て/で's
            # "particle", a filler line that only evicts a real gloss (the
            # leading chip still needs it when it's all the group has).
            if (seg["meanings"] and seg["meanings"][0] not in meanings
                    and (seg["meanings"][0] != "particle" or not meanings)):
                meanings.append(seg["meanings"][0])
            head = f"→{seg['kanji_form']}" if seg.get("kanji_form") != seg["text"] else ""
            opts = seg.get("options", [])
            if opts:
                # Ambiguous morpheme: first candidate on its line, the rest
                # as indented continuations — no truncation of real options.
                lines.append(f"{seg['text']}{head} — {opts[0]}")
                lines.extend(f"   {o}" for o in opts[1:])
            elif seg["meanings"]:
                # 4 senses, not 2: context picks a minor sense often enough
                # (エンジンを吹かす → "to rev", sense #4) that truncation
                # hides the right one from the tooltip.
                lines.append(f"{seg['text']}{head} — {'; '.join(seg['meanings'][:4])}")
            else:
                lines.append(f"{seg['text']}{head}")
        text = "".join(toks[i].surf for i in g)
        # Whole-word reading = the morphemes' contextual readings joined —
        # 食べ+まし+た → タベマシタ → たべました, so the chip gets furigana.
        reading = "".join(toks[i].reading for i in g)
        chip: dict[str, Any] = {"text": text, "kanji_form": text, "reading": reading,
                                "meanings": meanings[:4], "options": lines,
                                "_start": g[0], "_end": g[-1]}
        if stem_entry:
            # `_lemma` carries the entry's canonical reading (走る → はしる) —
            # the `reading` field was overwritten with the token's inflected
            # one (走っ → はしっ), which pairs badly with the root kanji.
            chip["_stem"] = {
                "kanji_form": stem_entry.get("kanji_form"),
                "reading": stem_entry.get("_lemma") or stem_entry.get("reading") or "",
                "meanings": stem_entry.get("meanings") or [],
                "is_common": bool(stem_entry.get("is_common")),
            }
        parts.append(chip)

    # Fuse a numeral with its adjacent counter; retain any inflection tail.
    fused: list[dict[str, Any]] = []
    for p in parts:
        prev = fused[-1] if fused else None
        if (prev is not None and prev["_start"] == prev["_end"] and toks[prev["_start"]].pos_sub == "数詞"
                and p.get("_start") == prev.get("_end", -2) + 1
                and _is_counter(toks[p["_start"]])):
            num_surf = prev["text"]
            counter = toks[p["_start"]]
            value = toks[prev["_start"]].norm if has_kanji(num_surf) else num_surf
            # 3分の1 is a third, not three minutes.
            after = toks[p["_end"] + 1:p["_end"] + 3]
            fraction = (counter.norm == "分" and len(after) == 2 and after[0].surf == "の"
                        and after[1].pos_sub == "数詞")
            base = _counter_reading(value, "分の" if fraction else counter.norm)
            # Keep the existing compound lookup for indexed forms (e.g. 三本).
            # If no such entry exists, 六 + 匹 still needs the sound change.
            suffix = SUFFIX_READINGS.get(counter.norm)
            if not prev.get("_num") and (not (base or (suffix and num_surf.isdecimal()))
                                         or num_surf + p["text"] in index):
                fused.append(p)
                continue
            # Prefer the counter sense over homonyms like 本 "book". When the
            # counter heads an inflection group (7人です), its endings' glosses
            # trail the fused meaning; a lone counter stays one summary gloss.
            gloss = COUNTER_GLOSSES.get(counter.norm) or next((g for g in p["meanings"] if "counter" in g),
                                                              (p["meanings"] or [counter.surf])[0])
            if fraction:
                gloss = "parts (of a fraction)"
            tail = p["meanings"][1:] if p["_end"] != p["_start"] else []
            tail_reading = "".join(toks[i].reading for i in range(p["_start"] + 1, p["_end"] + 1))
            # The counter portion of 1ヶ月 and 12か月 is always かげつ,
            # even when the numeral contracts or Sudachi reads it digit by
            # digit. Keep that suffix reading separate from a whole-chip reading.
            text = num_surf + p["text"]
            chip = {"text": text, "kanji_form": text, "reading": base + tail_reading if base else "",
                    "meanings": [f"{num_surf} · {gloss}", *tail], "_start": prev["_start"],
                    "_end": p["_end"], "_fused": True}
            if suffix or counter.norm.startswith("箇"):
                chip["_counter_suffix"] = (p["text"], (suffix or counter.reading) + tail_reading)
            if p.get("options"):
                chip["options"] = [f"{num_surf} — {num_surf}"] + p["options"]
            fused[-1] = chip
            continue
        fused.append(p)
    parts = fused

    # Conjunctive collocations: fuse consecutive single-morpheme chips whose
    # joined surface is a fixed expression (と+とも+に → とともに "together
    # with"). Each piece must be its own group — that constraint is the
    # guard: in a real verb chain like ついてくる the て merges into the
    # inflection group, so no collocation ever fires mid-word.
    out2: list[dict] = []
    i = 0
    while i < len(parts):
        hit = None
        for size in (3, 2):
            window = parts[i:i + size]
            if (len(window) == size
                    and all(p["_start"] == p["_end"] for p in window)
                    and all(window[j]["_start"] == window[j - 1]["_end"] + 1
                            for j in range(1, size))):
                joined = "".join(p["text"] for p in window)
                # 行こうとして is "trying to go" — a volitional verb right
                # before と vets the conjunctive reading of として.
                if joined in _COLLOCATIONS and not (
                        joined == "として" and window[0]["_start"]
                        and toks[window[0]["_start"] - 1].pos == "動詞"
                        and toks[window[0]["_start"] - 1].surf.endswith(("おう", "よう"))):
                    hit = (joined, window)
                    break
        if hit is None:
            out2.append(parts[i])
            i += 1
            continue
        joined, window = hit
        out2.append({"text": joined, "kanji_form": joined,
                     "reading": "".join(toks[p["_start"]].reading for p in window),
                     "meanings": [_COLLOCATIONS[joined]],
                     "_start": window[0]["_start"], "_end": window[-1]["_end"]})
        i += len(window)
    parts = out2

    # Compound rescue: two adjacent index-resolved segments whose joined
    # surface is itself a headword merge into the compound's entry
    # (精進+料理 → 精進料理) — Sudachi's dictionary can't know every JMdict
    # compound at any split mode. The joined readings pick the entry just
    # like a single token's reading does. Chains extend naturally.
    # Both parts must be token-adjacent — skipped tokens (punctuation,
    # unresolvable words) leave holes, and 山、川 must not merge into 山川.
    out: list[dict] = []
    for p in parts:
        cands = (index.get(out[-1]["text"] + p["text"])
                 if out and out[-1].get("_idx") and p.get("_idx")
                 and out[-1]["_end"] + 1 == p["_start"] else None)
        if not cands:
            out.append(p)
            continue
        prev = out.pop()
        entry = _pick(cands, (prev.get("_lemma") or prev.get("reading") or "")
                             + (p.get("_lemma") or p.get("reading") or ""))
        span = {"_idx": True, "_start": prev["_start"], "_end": p["_end"]}
        if entry:
            out.append({"text": prev["text"] + p["text"], **entry, **span})
        else:
            out.append({**_ambiguous(prev["text"] + p["text"], cands), **span})
    parts = out

    for p in parts:
        for k in ("_idx", "_start", "_end", "_lemma", "_num"):
            p.pop(k, None)
    # ≥2 segments, or one *merged* segment (a lone inflected word like
    # 食べました), a lone *unresolved* token (田中 isn't a headword but a
    # bare chip still carries the reading, better than "Nothing found"),
    # or one fused counter — a lone 2日 would otherwise parse to nothing and
    # its tabled reading (ふつか) would never surface.
    return parts if len(parts) >= 2 or (
        parts and (any(len(g) > 1 for g in groups) or not parts[0]["meanings"]
                   or parts[0].get("_fused"))) else None


def _segment_greedy(query: str, index: TrieIndex) -> list[dict] | None:
    """Greedy longest-match split — the fallback when Sudachi fails."""
    parts: list[dict] = []
    i = 0
    while i < len(query):
        for size in range(min(8, len(query) - i), 0, -1):
            word = query[i : i + size]
            if word in _PARTICLES:
                # Grammar, not a dictionary headword — the written form stays
                # as kanji_form so cards show は, while reading carries the
                # actual particle pronunciation (は→わ, へ→え, を→お). A longer
                # match (から) wins over a one-char one (か) — longest-first.
                reading, meanings = _PARTICLES[word]
                parts.append({"text": word, "kanji_form": word, "reading": reading, "meanings": list(meanings)})
                i += size
                break
            # A lone kana can be a headword too (な → "greens"), but for a
            # compound it is almost always a particle/suffix — only accept
            # single-character segments that are kanji.
            if (len(word) > 1 or is_kanji(word)) and (cands := index.get(word)):
                if entry := _pick(cands):  # no tokenizer here — contested forms show all
                    parts.append({"text": word, **entry})
                else:
                    parts.append(_ambiguous(word, cands))
                i += size
                break
        else:
            i += 1  # unmatched character (inflection, unknown suffix …) — skip it
    return parts if len(parts) >= 2 else None


def _segment_bare(query: str) -> list[dict] | None:
    """Degraded parse — raw Sudachi tokens with their readings and no
    glosses, for when the rich `_segment_sudachi` pass fails *after*
    tokenization: boundaries and furigana are still the tokenizer's, so
    unlike `_segment_greedy` nothing here can be confidently wrong."""
    parts = [{"text": m.surf, "kanji_form": m.surf, "reading": m.reading, "meanings": []}
             for m in (_Morph(t) for t in _tokenizer().tokenize(query, _SPLIT_MODE))
             if m.pos not in _SKIP_POS]
    return parts if len(parts) >= 2 else None


# A digit run before Japanese text belongs to the phrase (もう4ヶ月前),
# not to an English gloss. Half-width kana include the ｹ in 4ｹ月.
_JA_RUN = re.compile(rf"(?:[0-9\uff10-\uff19]*[{JAPANESE_RANGES}\uff66-\uff9f])+")


def _has_separate_japanese(text: str) -> bool:
    """True when `text` has a Japanese run that starts a separate phrase —
    after whitespace/punctuation (→ 語…, 「語」), at the start, or with a particle
    or other hiragana (AIを学ぶ) — rather than a noun glued to Latin (Lite版, test語)."""
    for m in _JA_RUN.finditer(text):
        if m.start() == 0:
            return True
        prev = text[m.start() - 1]
        if prev.isspace() or not prev.isalnum() or "\u3041" <= m.group()[0] <= "\u309f":
            return True
    return False


def segment_japanese(query: str) -> list[dict] | None:
    """
    Split a Japanese sentence/compound into dictionary segments for the
    "parsed as" note. Sudachi gives real morphemes — lemmas, particles and
    auxiliaries — via `_segment_sudachi`; on failure `_segment_bare` keeps
    the tokenizer's boundaries and readings, and only if tokenizing itself
    fails does the greedy longest-match `_segment_greedy` run.

    For mixed text (Japanese + English), segments the Japanese prefix and
    appends the English suffix as-is. A suffix with a separately delimited
    Japanese run (→ 語…, 「語」) is another phrase, not an English gloss, so
    the whole query goes through the normal Sudachi parse instead.

    Returns [{"text", "kanji_form", "reading", "meanings"}, …] when the query
    decomposes into ≥2 parts. None when the query is itself a headword, is
    too long, or doesn't decompose. Greedy-fallback chips carry
    `"approx": True` — its longest-match picks are dictionary coincidences
    (泥地 "mud" for でいち), not morphology, so the UI marks them.
    """
    if not query or len(query) > MAX_JA_QUERY_CHARS:
        return None

    # Handle mixed text: find where Japanese ends and English begins
    match = _JA_RUN.match(query)
    suffix = query[match.end():].strip() if match else ""
    # Punctuation or digits alone (好き。 3分の1) are no English part: parse the whole query.
    if match and (not any(c.isalpha() for c in suffix) or _has_separate_japanese(suffix)):
        match = None
    if match:
        ja_part = match.group()
        en_part = suffix
        # Only segment if there's non-trivial English after Japanese
        if en_part and len(en_part) > 0:
            # Segment the Japanese part
            index = headword_index()
            if ja_part in index:
                # If Japanese part is a headword, just return the mixed parts
                return [
                    {"text": ja_part, "kanji_form": ja_part, "reading": "", "meanings": []},
                    {"text": en_part, "kanji_form": en_part, "reading": "", "meanings": []}
                ]
            try:
                ja_segments = _segment_sudachi(ja_part, index)
            except Exception as exc:
                log.warning("sudachi segmentation failed: %s", type(exc).__name__)
                try:
                    ja_segments = _segment_bare(ja_part)
                except Exception as exc:
                    log.warning("sudachi tokenizer failed: %s", type(exc).__name__)
                    ja_segments = None
            if not ja_segments:
                if parts := _segment_greedy(ja_part, index):
                    for p in parts:
                        p["approx"] = True
                    ja_segments = parts
            if ja_segments:
                # Append English part as-is
                ja_segments.append({"text": en_part, "kanji_form": en_part, "reading": "", "meanings": []})
                return ja_segments
            # Fallback: return both parts as plain segments
            return [
                {"text": ja_part, "kanji_form": ja_part, "reading": "", "meanings": []},
                {"text": en_part, "kanji_form": en_part, "reading": "", "meanings": []}
            ]

    index = headword_index()
    if query in index:
        return None
    try:
        return _segment_sudachi(query, index)
    except Exception as exc:
        log.warning("sudachi segmentation failed: %s", type(exc).__name__)
    try:
        if parts := _segment_bare(query):
            return parts
    except Exception as exc:
        log.warning("sudachi tokenizer failed: %s", type(exc).__name__)
    if parts := _segment_greedy(query, index):
        for p in parts:
            p["approx"] = True
        return parts
    return None


def morph_hint(sentence: str) -> str:
    """Sudachi analysis for grammar_explain's `hint`: one `surface → lemma
    (POS, conjugation)` line per morpheme — grounds conjugation
    identification so the LLM doesn't guess forms. "" on tokenizer failure;
    explanations simply go ungrounded."""
    try:
        toks = [_Morph(m) for m in _tokenizer().tokenize(sentence, _SPLIT_MODE)]
    except Exception:
        return ""
    lines = []
    for t in toks:
        desc = ", ".join(x for x in (t.pos, t.ctype, t.cform) if x != "*")
        lines.append(f"{t.surf} → {t.lemma} ({desc})" if t.lemma != t.surf else f"{t.surf} ({desc})")
    return "\n".join(lines)
