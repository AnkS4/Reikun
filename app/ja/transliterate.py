"""Romaji-to-kana transliteration for the Japanese edition's opt-in search mode.

Converts Latin romaji queries (Hepburn, Kunrei-shiki, and Wapuro IME variants)
into Japanese hiragana/katakana so learners can search words and sentences
without switching OS keyboard layouts.

Design choices:
- Whole-run strictness: a Latin run only converts when every letter in it
  maps to kana (no half-mangled tokens like "do" + "walk" → "ど walk").
  The table is deliberately Hepburn/Kunrei/Wapuro only, so ordinary English
  ("courage", "walk", "how") returns the query unchanged instead of being
  turned into plausible-looking nonsense.
- Dictionary-aware resolution: the converted run is checked against the
  headword trie (the dictionary's own written forms and readings), including
  katakana loanwords and long-vowel respellings. Japanese drops or stretches
  long vowels in romanisation ("bento" → べんとう, "ramen" → ラーメン,
  "tokyo" → とうきょう, "ohayo" → おはよう), so a strict letter-for-letter
  conversion alone misses common words; the trie supplies the attested
  reading. An "ee"/"ē" long e (sensee, keeken, ēgo) also maps to the えい
  spelling (せんせい, けいけん, えいご) when the literal conversion finds no
  headword. Candidates whose
  indexed key is only an alternative reading of an unrelated kanji word are
  rejected, so "tokei" stays とけい (clock) rather than expanding to 東京.
- Multi-word particle normalization: standalone ``wa`` / ``o`` / ``e`` between
  words become the particles ``は`` / ``を`` / ``へ`` before spaces between
  adjacent Japanese tokens are collapsed, so Sudachi parses sentences cleanly.
"""

import re
from collections.abc import Callable
from functools import lru_cache
from itertools import combinations, product

_ROMAJI_MAP: dict[str, str] = {
    # Vowels
    "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お",
    # Small kana (Wapuro x-/l- prefixes)
    "xtsu": "っ", "ltsu": "っ", "xtu": "っ", "ltu": "っ",
    "xya": "ゃ", "lya": "ゃ", "xyu": "ゅ", "lyu": "ゅ", "xyo": "ょ", "lyo": "ょ",
    "xwa": "ゎ", "lwa": "ゎ",
    "xka": "ゕ", "lka": "ゕ", "xke": "ゖ", "lke": "ゖ",
    "xa": "ぁ", "la": "ぁ", "xi": "ぃ", "li": "ぃ", "xu": "ぅ", "lu": "ぅ",
    "xe": "ぇ", "le": "ぇ", "xo": "ぉ", "lo": "ぉ",
    # K-row
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ",
    "kya": "きゃ", "kyi": "きぃ", "kyu": "きゅ", "kye": "きぇ", "kyo": "きょ",
    "kwa": "くぁ", "kwi": "くぃ", "kwu": "くぅ", "kwe": "くぇ", "kwo": "くぉ",
    # G-row
    "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ", "go": "ご",
    "gya": "ぎゃ", "gyi": "ぎぃ", "gyu": "ぎゅ", "gye": "ぎぇ", "gyo": "ぎょ",
    "gwa": "ぐぁ", "gwi": "ぐぃ", "gwu": "ぐぅ", "gwe": "ぐぇ", "gwo": "ぐぉ",
    # S-row
    "sa": "さ", "si": "し", "shi": "し", "su": "す", "se": "せ", "so": "そ",
    "sha": "しゃ", "shu": "しゅ", "she": "しぇ", "sho": "しょ",
    "sya": "しゃ", "syi": "しぃ", "syu": "しゅ", "sye": "しぇ", "syo": "しょ",
    "swa": "すぁ", "swi": "すぃ", "swu": "すぅ", "swe": "すぇ", "swo": "すぉ",
    # Z/J-row
    "za": "ざ", "zi": "じ", "zu": "ず", "ze": "ぜ", "zo": "ぞ",
    "zya": "じゃ", "zyi": "じぃ", "zyu": "じゅ", "zye": "じぇ", "zyo": "じょ",
    "ja": "じゃ", "ji": "じ", "ju": "じゅ", "je": "じぇ", "jo": "じょ",
    "jya": "じゃ", "jyi": "じぃ", "jyu": "じゅ", "jye": "じぇ", "jyo": "じょ",
    # T/Ch/Ts-row
    "ta": "た", "ti": "ち", "chi": "ち", "tu": "つ", "tsu": "つ", "te": "て", "to": "と",
    "cha": "ちゃ", "chu": "ちゅ", "che": "ちぇ", "cho": "ちょ",
    "tya": "ちゃ", "tyi": "ちぃ", "tyu": "ちゅ", "tye": "ちぇ", "tyo": "ちょ",
    "cya": "ちゃ", "cyi": "ちぃ", "cyu": "ちゅ", "cye": "ちぇ", "cyo": "ちょ",
    "tsa": "つぁ", "tsi": "つぃ", "tse": "つぇ", "tso": "つぉ",
    "tha": "てゃ", "thi": "てぃ", "thu": "てゅ", "the": "てぇ", "tho": "てょ",
    "twa": "とぁ", "twi": "とぃ", "twu": "とぅ", "twe": "とぇ", "two": "とぉ",
    # D-row
    "da": "だ", "di": "ぢ", "dji": "ぢ", "du": "づ", "dzu": "づ", "de": "で", "do": "ど",
    "dya": "ぢゃ", "dyi": "ぢぃ", "dyu": "ぢゅ", "dye": "ぢぇ", "dyo": "ぢょ",
    "dha": "でゃ", "dhi": "でぃ", "dhu": "でゅ", "dhe": "でぇ", "dho": "でょ",
    "dwa": "どぁ", "dwi": "どぃ", "dwu": "どぅ", "dwe": "どぇ", "dwo": "どぉ",
    # N-row
    "na": "な", "ni": "に", "nu": "ぬ", "ne": "ね", "no": "の",
    "nya": "にゃ", "nyi": "にぃ", "nyu": "にゅ", "nye": "にぇ", "nyo": "にょ",
    # H/F-row
    "ha": "は", "hi": "ひ", "hu": "ふ", "fu": "ふ", "he": "へ", "ho": "ほ",
    "hya": "ひゃ", "hyi": "ひぃ", "hyu": "ひゅ", "hye": "ひぇ", "hyo": "ひょ",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ",
    "fya": "ふゃ", "fyi": "ふぃ", "fyu": "ふゅ", "fye": "ふぇ", "fyo": "ふょ",
    # B-row
    "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ",
    "bya": "びゃ", "byi": "びぃ", "byu": "びゅ", "bye": "びぇ", "byo": "びょ",
    # P-row
    "pa": "ぱ", "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ",
    "pya": "ぴゃ", "pyi": "ぴぃ", "pyu": "ぴゅ", "pye": "ぴぇ", "pyo": "ぴょ",
    # M-row
    "ma": "ま", "mi": "み", "mu": "む", "me": "め", "mo": "も",
    "mya": "みゃ", "myi": "みぃ", "myu": "みゅ", "mye": "みぇ", "myo": "みょ",
    # Y-row
    "ya": "や", "yi": "い", "yu": "ゆ", "ye": "いぇ", "yo": "よ",
    # R-row
    "ra": "ら", "ri": "り", "ru": "る", "re": "れ", "ro": "ろ",
    "rya": "りゃ", "ryi": "りぃ", "ryu": "りゅ", "rye": "りぇ", "ryo": "りょ",
    # W-row
    "wa": "わ", "wi": "うぃ", "wu": "う", "we": "うぇ", "wo": "を",
    "wha": "うぁ", "whi": "うぃ", "whu": "う", "whe": "うぇ", "who": "うぉ",
    # V-row
    "va": "ゔぁ", "vi": "ゔぃ", "vu": "ゔ", "ve": "ゔぇ", "vo": "ゔぉ",
    "vya": "ゔゃ", "vyi": "ゔぃ", "vyu": "ゔゅ", "vye": "ゔぇ", "vyo": "ゔょ",
    # Q-row
    "qa": "くぁ", "qi": "くぃ", "qu": "く", "qe": "くぇ", "qo": "くぉ",
}

_MAX_KEY_LEN = max(len(k) for k in _ROMAJI_MAP)
_VOWELS = frozenset("aiueo")
_SOKUON_CONSONANTS = frozenset("bcdfghjklmpqrstvwxyz")

_MACRONS = str.maketrans({
    "ā": "aa", "â": "aa",
    "ī": "ii", "î": "ii",
    "ū": "uu", "û": "uu",
    "ē": "ee", "ê": "ee",
    "ō": "ou", "ô": "ou",
})

_MACRONS_OO = str.maketrans({
    "ā": "aa", "â": "aa",
    "ī": "ii", "î": "ii",
    "ū": "uu", "û": "uu",
    "ē": "ee", "ê": "ee",
    "ō": "oo", "ô": "oo",
})

_HIRA_TO_KATA = str.maketrans({chr(c): chr(c + 0x60) for c in (*range(0x3041, 0x3097), 0x309D, 0x309E)})

_KATA_VOWEL_ROW = {
    "ア": frozenset("アカサタナハマヤラワガザダバパァャヵ"),
    "イ": frozenset("イキシチニヒミリギジヂビピィ"),
    "ウ": frozenset("ウクスツヌフムユルグズヅブプヴゥュ"),
    "エ": frozenset("エケセテネヘメレゲゼデベペェヶ"),
    "オ": frozenset("オコソトノホモヨロヲゴゾドボポォョ"),
}

_LATIN_RUN = re.compile(r"[A-Za-zāīūēōâîûêôĀĪŪĒŌÂÎÛÊÔ'\u2019-]+")
_SPACE_BETWEEN_JA = re.compile(
    r"(?<=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fffー])\s+(?=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fffー])"
)

# Every hiragana that carries one of the five vowels. The small kana carry the
# vowel of the mora they complete (きょ is one mora with /o/), so a base kana
# directly before one is not an insertion point.
_VOWEL_ROWS = {
    "a": "あかさたなはまやらわがざだばぱゃぁゎゕ",
    "i": "いきしちにひみりゐぎじぢびぴぃ",
    "u": "うくすつぬふむゆるぐずづぶぷゅぅゔ",
    "e": "えけせてねへめれゑげぜでべぺぇゖ",
    "o": "おこそとのほもよろをごぞどぼぽょぉを",
}
_VOWEL_BY_KANA = {ch: vowel for vowel, chars in _VOWEL_ROWS.items() for ch in chars}
_SMALL_KANA = frozenset("ゃゅょぁぃぅぇぉゎゕゖ")

# Deterministic order matters: "ー" first keeps らーめん ahead of らあめん.
_LONG_VOWEL_INS = {
    "a": ("ー", "あ"),
    "i": ("ー", "い"),
    "u": ("ー", "う"),
    "e": ("ー", "い", "え"),
    "o": ("ー", "う", "お"),
}
_MAX_LONG_VOWEL_INS = 2
_MAX_LONG_VOWEL_POSITIONS = 6
# Runs longer than this skip the headword-trie search: no headword is that long,
# and the variant fan-out grows combinatorially with the run length.
_MAX_RESOLVE_RUN = 24


_KATA_TO_HIRA = str.maketrans({chr(c): chr(c - 0x60) for c in (*range(0x30A1, 0x30F7), 0x30FD, 0x30FE)})


def katakana_to_hiragana(text: str) -> str:
    """Fold katakana (and its iteration marks ヽヾ) to hiragana; other text is unchanged."""
    return text.translate(_KATA_TO_HIRA)


def hiragana_to_katakana(text: str) -> str:
    """Convert hiragana characters in ``text`` to katakana."""
    return text.translate(_HIRA_TO_KATA)


def katakana_prolonged(kata: str) -> str:
    """Collapse long-vowel katakana pairs (コオヒイ → コーヒー, スウパア → スーパー)."""
    out: list[str] = []
    for ch in kata:
        row = _KATA_VOWEL_ROW.get(ch)
        if row and out and out[-1] in row:
            out.append("ー")
        else:
            out.append(ch)
    return "".join(out)


def _convert_romaji_core(s: str) -> str | None:
    """Convert a lowercase, macron-expanded romaji string to hiragana; None on invalid input."""
    if not s or not any(ch.isalpha() for ch in s):
        return None
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch in ("-", "ー"):
            if not out:
                return None
            out.append("ー")
            i += 1
            continue
        if ch in ("'", "\u2019"):
            return None

        # Syllabic 'n' and n-row
        if ch == "n":
            if i + 1 < n and s[i + 1] in ("'", "\u2019"):
                out.append("ん")
                i += 2
                continue
            if i + 1 < n and s[i + 1] == "n":
                # "nn" before a vowel or 'y' (konna, konnichiwa, konnyaku) →
                # emit ん and leave the second 'n' for na/ni/nya.
                # "nn" at end, before consonant, or 3-n Wapuro (konnna) → ん and advance 2.
                if i + 2 < n and (s[i + 2] in _VOWELS or s[i + 2] == "y"):
                    out.append("ん")
                    i += 1
                else:
                    out.append("ん")
                    i += 2
                continue
            if i + 1 == n or (s[i + 1] not in _VOWELS and s[i + 1] != "y"):
                out.append("ん")
                i += 1
                continue

        # Traditional Hepburn 'm' before b/p/m (shimbun, tempura, amma)
        if ch == "m" and i + 1 < n and s[i + 1] in ("b", "p", "m"):
            out.append("ん")
            i += 1
            continue

        # Sokuon (small っ): tch → っ + ch…, or geminate consonant (kk, tt, pp, ss, cch…)
        if s.startswith("tch", i):
            out.append("っ")
            i += 1
            continue
        if (
            ch in _SOKUON_CONSONANTS
            and i + 1 < n
            and s[i + 1] == ch
        ):
            out.append("っ")
            i += 1
            continue

        # Longest match in _ROMAJI_MAP
        matched = False
        for size in range(min(_MAX_KEY_LEN, n - i), 0, -1):
            piece = s[i : i + size]
            if kana := _ROMAJI_MAP.get(piece):
                out.append(kana)
                i += size
                matched = True
                break
        if not matched:
            return None

    return "".join(out)


def romaji_to_hiragana(text: str) -> str | None:
    """Convert one romaji run to hiragana, or ``None`` if it contains non-romaji."""
    lowered = text.lower().translate(_MACRONS)
    return _convert_romaji_core(lowered)


def _is_katakana(text: str) -> bool:
    return any("\u30a0" <= ch <= "\u30ff" for ch in text)


def _vowel_positions(kana: str) -> list[tuple[int, str]]:
    """Indexes after which a long-vowel mark can be inserted, with the vowel."""
    positions: list[tuple[int, str]] = []
    for i, ch in enumerate(kana):
        vowel = _VOWEL_BY_KANA.get(ch)
        if vowel is None:
            continue
        # A base kana before a small kana (きょ, しゃ, ふぁ) is not a mora end;
        # the small kana's own vowel is the insertion point.
        if i + 1 < len(kana) and kana[i + 1] in _SMALL_KANA:
            continue
        # A long "e" is already spelled ええ in the converted base (sensee,
        # keeken). Adding another vowel there produces noise like けいえいけん;
        # _long_e_variants handles the え → い respelling instead.
        if vowel == "e" and i + 1 < len(kana) and kana[i + 1] == "え":
            continue
        if ch == "え" and i > 0 and _VOWEL_BY_KANA.get(kana[i - 1]) == "e":
            continue
        positions.append((i, vowel))
    return positions[: _MAX_LONG_VOWEL_POSITIONS]


@lru_cache(maxsize=1024)
def _long_vowel_variants(kana: str) -> tuple[str, ...]:
    """Original kana plus every one- or two-mark long-vowel respelling.

    Romanisation commonly drops or stretches a long vowel ("bento" for べんとう,
    "ramen" for ラーメン, "tokyo" for とうきょう). Generating the attested-looking
    expansions and checking them against the headword trie is more reliable than
    guessing a single spelling rule.
    """
    variants = [kana]
    positions = _vowel_positions(kana)
    for n in range(1, min(_MAX_LONG_VOWEL_INS, len(positions)) + 1):
        for combo in combinations(positions, n):
            for extras in product(*(_LONG_VOWEL_INS[vowel] for _, vowel in combo)):
                pieces: list[str] = []
                last = 0
                for (idx, _), extra in zip(combo, extras, strict=True):
                    pieces.append(kana[last : idx + 1])
                    pieces.append(extra)
                    last = idx + 1
                pieces.append(kana[last:])
                variants.append("".join(pieces))
    return tuple(dict.fromkeys(variants))


@lru_cache(maxsize=1024)
def _long_e_variants(kana: str) -> tuple[str, ...]:
    """Respellings of an existing ええ long-e sequence as えい.

    ``sensee``, ``keeken`` and ``eego`` convert literally to せんせえ,
    けえけん and ええご. The dictionary spells those long vowels えい, so
    replacing the second え of each pair with い recovers the headword.
    Combinations of up to two marks are produced because a word can have
    more than one long e (meeree → めいれい); marks are capped like the
    long-vowel positions so a run of ``e`` cannot fan out combinatorially.
    """
    marks = [
        i
        for i, ch in enumerate(kana)
        if ch == "え" and i > 0 and _VOWEL_BY_KANA.get(kana[i - 1]) == "e"
    ][:_MAX_LONG_VOWEL_POSITIONS]
    if not marks:
        return ()
    variants: list[str] = []
    for n in range(1, min(len(marks), 2) + 1):
        for combo in combinations(marks, n):
            chars = list(kana)
            for i in combo:
                chars[i] = "い"
            variants.append("".join(chars))
    return tuple(dict.fromkeys(variants))


@lru_cache(maxsize=1024)
def _candidate_forms(bases: tuple[str, ...]) -> tuple[str, ...]:
    """Hiragana bases, their long-vowel variants, and the katakana mirrors."""
    forms: list[str] = []
    for base in bases:
        forms.extend(_long_vowel_variants(base))
    for form in tuple(forms):
        kata = hiragana_to_katakana(form)
        forms.append(kata)
        prolonged = katakana_prolonged(kata)
        if prolonged != kata:
            forms.append(prolonged)
    return tuple(dict.fromkeys(forms))


def _resolve_kana(
    raw_run: str,
    bases: tuple[str, ...],
    lookup: Callable[[str], list[dict]] | None,
) -> str:
    """Pick the best attested reading for one converted run.

    Ranking follows the dictionary's own signals: corpus frequency first, then
    the common flag, then the katakana form for ALL-CAPS input (HOTERU), then
    the unexpanded spelling, then the smallest amount of added length.
    Frequency leads because it keeps meaning-changing pairs apart: a learner
    typing ``obasan`` means おばさん (aunt), not the more-common おばあさん
    (grandmother), while ``ohayo`` still expands to おはよう because that form
    is genuinely more frequent.
    """
    if lookup is None or len(bases[0]) > _MAX_RESOLVE_RUN:
        return bases[0]
    base_set = frozenset(bases)
    best_score: tuple[float, bool, bool, bool, int] | None = None
    best_form = bases[0]
    best_entry: dict[str, object] = {}

    def score(form: str, entry: dict) -> tuple[float, bool, bool, bool, int]:
        return (
            float(entry.get("wf") or 0.0),
            bool(entry.get("is_common")),
            bool(raw_run.isupper()) and _is_katakana(form),
            form in base_set,
            -abs(len(form) - len(bases[0])),
        )

    def matching(form: str):
        """Entries whose indexed reading really is this kana spelling.

        The trie also indexes alternative readings (東京 is reachable under
        とうけい), and taken at face value ``tokei`` would expand to that key
        and return とうきょう (Tokyo) instead of とけい (clock). Comparing the
        candidate with the entry's own reading through a script-neutral
        normalisation rejects those collisions while still accepting kana
        entries stored in katakana (かたかな → カタカナ).
        """
        for entry in lookup(form) or ():
            reading = str(entry.get("reading") or "")
            # Kana-only entries (loanwords, interjections) legitimately carry
            # a variant reading: ヴィデオ is filed under ビデオ. Only kanji
            # entries need the strict check that rules out とうけい → 東京.
            if not entry.get("kanji_form") or hiragana_to_katakana(form) == hiragana_to_katakana(reading):
                yield entry

    for form in _candidate_forms(bases):
        for entry in matching(form):
            entry_score = score(form, entry)
            if best_score is None or entry_score > best_score:
                best_score = entry_score
                best_form = form
                best_entry = entry
    if best_score is None:
        # A long "e" is commonly typed "ee" (sensee, keeken) or "ē" (sensē)
        # but spelled えい in the dictionary. Try the ええ → えい respelling
        # only when the literal conversion found nothing, so "sake" stays
        # さけ (酒) rather than becoming さき (先), and loanword katakana
        # (kēki → ケーキ) keeps its already-attested form.
        for base in bases:
            for alt in _long_e_variants(base):
                for form in _candidate_forms((alt,)):
                    for entry in matching(form):
                        entry_score = score(form, entry)
                        if best_score is None or entry_score > best_score:
                            best_score = entry_score
                            best_form = form
                            best_entry = entry
    if best_score is None or best_form in base_set:
        return best_form
    # The winning form is a respelling (bentō, rāmen): return the dictionary's
    # reading so the retrieval pipeline sees a canonical headword form.
    return str(best_entry.get("reading") or best_form)


def _run_kana(
    raw_run: str,
    hira: str,
    lookup: Callable[[str], list[dict]] | None,
) -> str:
    """Resolve one run, keeping macron-ō alternatives in the candidate set."""
    if len(hira) <= 1:
        return hira
    bases = [hira]
    if any(ch in "ōôŌÔ" for ch in raw_run):
        oo_hira = _convert_romaji_core(raw_run.lower().translate(_MACRONS_OO))
        if oo_hira and oo_hira != hira:
            bases.append(oo_hira)
    return _resolve_kana(raw_run, tuple(bases), lookup)


def _default_lookup(term: str) -> list[dict]:
    from app.ja.segment import headword_index

    try:
        return headword_index().get(term) or []
    except Exception:
        return []


def transliterate_query(
    query: str,
    *,
    lookup: Callable[[str], list[dict]] | None = _default_lookup,
) -> str:
    """Transliterate a romaji query to Japanese kana, returning ``query`` unchanged
    when it has no romaji or when any Latin run is not valid romaji."""
    runs = list(_LATIN_RUN.finditer(query))
    if not runs:
        return query

    converted: list[str] = []
    for m in runs:
        hira = romaji_to_hiragana(m.group(0))
        if hira is None:
            return query
        converted.append(hira)

    # Multi-token particle adjustments (wa → は, o → を, e → へ) when separated
    # by whitespace/punctuation in a multi-part query.
    pieces: list[str] = []
    pos = 0
    total_runs = len(runs)
    for idx, (m, hira) in enumerate(zip(runs, converted, strict=True)):
        if m.start() > pos:
            pieces.append(query[pos : m.start()])
        raw = m.group(0)
        low = raw.lower()
        has_prev = idx > 0 or bool(query[: m.start()].strip())
        has_next = idx < total_runs - 1 or bool(query[m.end() :].strip())
        if has_prev or has_next:
            if low == "wa" and has_prev:
                kana = "は"
            elif low == "o" and has_prev:
                kana = "を"
            elif low == "e" and has_prev and has_next:
                kana = "へ"
            else:
                kana = _run_kana(raw, hira, lookup)
        else:
            kana = _run_kana(raw, hira, lookup)
        pieces.append(kana)
        pos = m.end()
    if pos < len(query):
        pieces.append(query[pos:])

    # Collapse spaces between adjacent Japanese-script tokens (e.g. "ohayou gozaimasu"
    # → "おはようございます", "東京 e iku" → "東京へいく").
    return _SPACE_BETWEEN_JA.sub("", "".join(pieces))
