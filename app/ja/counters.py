"""Readings in numeric counter context (not standalone kanji readings)."""

# For these units just the suffix can be annotated, even for long numerals.
# This doesn't assume the numeral is unchanged (1週間 starts with いっ).
SUFFIX_READINGS = {
    "枚": "まい", "個": "こ", "回": "かい", "冊": "さつ", "台": "だい", "頭": "とう",
    "着": "ちゃく", "件": "けん", "曲": "きょく", "通": "つう", "隻": "せき",
    "両": "りょう", "膳": "ぜん", "面": "めん", "点": "てん", "名": "めい",
    "番": "ばん", "円": "えん", "度": "ど", "号": "ごう", "秒": "びょう",
    "組": "くみ", "皿": "さら", "粒": "つぶ", "袋": "ふくろ", "箱": "はこ",
    "文字": "もじ", "字": "じ", "語": "ご", "行": "ぎょう", "章": "しょう",
    "巻": "かん", "話": "わ", "問": "もん", "列": "れつ", "席": "せき",
    "年": "ねん", "週": "しゅう", "週間": "しゅうかん", "時間": "じかん", "年間": "ねんかん",
    "箇月": "かげつ", "箇所": "かしょ", "箇国": "かこく", "箇年": "かねん",
}

# After 3 these counters voice; after 1, 6, 8 and multiples of 10 the
# numeral contracts and the counter starts with p.
_H_COUNTERS = {
    "本": ("ほん", "ぼん", "ぽん"),
    "匹": ("ひき", "びき", "ぴき"),
    "杯": ("はい", "ばい", "ぱい"),
}
_DIGITS = ("", "いち", "に", "さん", "よん", "ご", "ろく", "なな", "はち", "きゅう")
_NATIVE_DAYS = ("", "", "ふつか", "みっか", "よっか", "いつか", "むいか", "なのか", "ようか", "ここのか", "とおか")
_NATIVE_THINGS = ("", "ひとつ", "ふたつ", "みっつ", "よっつ", "いつつ", "むっつ", "ななつ", "やっつ", "ここのつ")
_CONTRACTED = {1: "いっ", 6: "ろっ", 8: "はっ"}
_WHOLE_COUNTERS = {"日", "日間", "月", "人", "時", "分", "分間", "歳", "つ", "階", "軒", "泊"}
COUNTER_VARIANTS = {prefix + unit: "箇" + unit
                    for prefix in ("か", "カ", "ケ", "ヶ", "ヵ", "ｹ") for unit in ("月", "所", "国", "年")}
COUNTER_FORMS = SUFFIX_READINGS.keys() | _H_COUNTERS.keys() | _WHOLE_COUNTERS | {
    "才", "羽",
} | COUNTER_VARIANTS.keys()

# Some standalone entries put the noun sense first, or only index that sense.
COUNTER_GLOSSES = {
    "本": "counter for long, cylindrical things", "台": "counter for machines and vehicles",
    "日間": "duration in days", "時間": "duration in hours", "分間": "duration in minutes",
    "件": "counter for cases or matters", "階": "floor (of a building)",
    "箇所": "counter for places", "箇国": "counter for countries",
    "組": "counter for sets or groups", "皿": "counter for plates or servings",
    "番": "number in a sequence", "点": "counter for points or items",
}


def counter_reading(num: str, counter: str) -> str:
    """Whole-chip reading for a supported integer, otherwise leave it open.
    The pseudo-counter "分の" is the 分 of a fraction (3分の1, さんぶんのいち)."""
    if counter != "分の" and counter not in _WHOLE_COUNTERS and counter not in _H_COUNTERS:
        return ""
    if len(num) > 2 or not num.isdecimal():
        return ""
    n = int(num)
    if int(num[0]) == 0:
        return "れいじ" if len(num) == 1 and counter == "時" else ""
    tens, unit = divmod(n, 10)
    prefix = ("" if tens <= 1 else _DIGITS[tens]) + ("じゅう" if tens else "")
    digit = _DIGITS[unit]
    regular = prefix + digit
    contracted = prefix + _CONTRACTED.get(unit, digit) if unit else prefix[:-1] + "っ"

    if counter == "分の":
        return regular + "ぶん"
    if counter in _H_COUNTERS:
        plain, voiced, stopped = _H_COUNTERS[counter]
        if unit in (0, 1, 6, 8):
            return contracted + stopped
        return regular + (voiced if unit == 3 else plain)
    if counter in ("分", "分間"):
        if unit in (0, 1, 6, 8):
            minutes = contracted + "ぷん"
        else:
            minutes = regular + ("ぷん" if unit in (3, 4) else "ふん")
        return minutes + ("かん" if counter == "分間" else "")
    if counter in ("日", "日間"):
        if n == 1:
            return "いちにちかん" if counter == "日間" else ""  # ついたち or いちにち
        if n <= 10:
            days = _NATIVE_DAYS[n]
        elif n in (14, 24):
            days = prefix + "よっか"
        elif n == 20:
            days = "はつか"
        else:
            days = prefix + {7: "しち", 9: "く"}.get(unit, digit) + "にち"
        return days + ("かん" if counter == "日間" else "")
    if counter == "人":
        if n <= 2:
            return ("ひとり", "ふたり")[n - 1]
        return prefix + {4: "よ", 7: "しち"}.get(unit, digit) + "にん"
    if counter == "時":
        return prefix + {4: "よ", 7: "しち", 9: "く"}.get(unit, digit) + "じ"
    if counter == "月" and n <= 12:
        return prefix + {4: "し", 7: "しち", 9: "く"}.get(unit, digit) + "がつ"
    if counter == "歳":
        if n == 20:
            return "はたち"
        return (contracted if unit in (0, 1, 8) else regular) + "さい"
    if counter == "つ" and n < 10:
        return _NATIVE_THINGS[n]
    if counter in ("階", "軒"):
        plain, voiced = ("かい", "がい") if counter == "階" else ("けん", "げん")
        if unit in (0, 1, 6, 8):
            return contracted + plain
        return regular + (voiced if unit == 3 else plain)
    if counter == "泊":
        if unit in (0, 1, 6, 8):
            return contracted + "ぱく"
        return regular + ("ぱく" if unit == 3 else "はく")
    return ""
