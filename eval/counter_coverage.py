"""Offline Japanese counter coverage matrix. See eval/counter_coverage.md."""

import csv
import hashlib
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from app.ja.counters import COUNTER_FORMS
from app.ja.render import segment_chip
from app.ja.segment import _HEADWORD_INDEX_PATH, _counter_alias, _kanji_number, headword_index, segment_japanese
from app.ja.transliterate import katakana_to_hiragana
from scripts.ja.build_chunks import JMDICT_XML, RAW_DIR, iter_elements

CASES = Path(__file__).with_name("counter_cases.tsv")


@dataclass(frozen=True)
class Case:
    number: str
    form: str
    lookup_readings: str = "?"
    sentence_readings: str = "?"
    suffix: str = "-"
    sentence: str = "{}と書いた"
    query: str | None = None

    @property
    def target(self):
        return self.query or self.number + self.form


def counter_forms(entry):
    """Yield (spelling, dictionary reading) allowed by a counter sense."""
    if not any(node.text == "counter" for node in entry.iterfind("sense/pos")):
        return
    written = {k.text for k in entry.iterfind("k_ele/keb")}
    pos = set()
    for sense in entry.iterfind("sense"):
        pos = {p.text for p in sense.iterfind("pos")} or pos
        if "counter" not in pos:
            continue
        only_written = {k.text for k in sense.iterfind("stagk")}
        only_readings = {r.text for r in sense.iterfind("stagr")}
        for r in entry.iterfind("r_ele"):
            reading = r.findtext("reb")
            if only_readings and reading not in only_readings:
                continue
            permitted = {k.text for k in r.iterfind("re_restr")} or written
            if r.find("re_nokanji") is not None:
                permitted = set()
            if not only_written:
                yield reading, reading
            for form in permitted & (only_written or written):
                yield form, reading


def breakdown(query, target):
    """Transcribe only the target's visible ruby; retain uncovered characters."""
    start = query.index(target)
    end = start + len(target)
    cursor = 0
    heard = []
    covered = 0
    for seg in segment_japanese(query) or ():
        cursor = query.find(seg["text"], cursor)
        if cursor < 0:
            return "-"
        for part in segment_chip(seg)["ruby"]:
            text = part["text"]
            stop = cursor + len(text)
            lo, hi = max(start, cursor), min(end, stop)
            if lo < hi:
                if part["rt"] and (lo != cursor or hi != stop):
                    return "-"  # Can't assign part of a group ruby to the target.
                heard.append(part["rt"] or text[lo - cursor:hi - cursor])
                covered += hi - lo
            cursor = stop
    return katakana_to_hiragana("".join(heard)) if covered == len(target) else "-"


def lookup(target, index):
    alias = _counter_alias(target)
    entries = index.get(alias or target)
    if entries:
        readings = sorted({katakana_to_hiragana(e["reading"]) for e in entries if e["reading"]})
        return alias or target, "|".join(readings) or "-"
    return "-", breakdown(target, target)


def compound_candidates(case, index):
    """Dictionary evidence even for units not on the runtime alias list."""
    if case.query or not case.number.isdecimal():
        return "-"
    numeral = _kanji_number(int(case.number))
    if numeral and (entries := index.get(numeral + case.form)):
        return "|".join(sorted({e["reading"] for e in entries if e["reading"]})) or "-"
    return "-"


def verdict(observed, expected, number, suffix):
    if expected == "?":
        return "unreviewed"
    actual = set(observed.split("|"))
    senses = [set(group.split("|")) for group in expected.split(";")]
    allowed = set.union(*senses)
    if actual <= allowed and all(actual & group for group in senses):
        return "whole"
    if actual & allowed:
        return "mixed"
    if suffix != "-" and observed in {number + s for s in suffix.split("|")}:
        return "suffix"
    return "gap"


def main():
    if not _HEADWORD_INDEX_PATH.is_file():
        sys.exit("Missing shipped headword trie; this audit must run offline.")
    xml = RAW_DIR / JMDICT_XML
    sources = defaultdict(lambda: defaultdict(set))
    for entry in iter_elements(xml, "entry"):
        for form, reading in counter_forms(entry):
            sources[form][entry.findtext("ent_seq")].add(reading)

    with CASES.open(encoding="utf-8") as file:
        cases = [Case(**row) for row in csv.DictReader(file, delimiter="\t")]
    reviewed = {(case.number, case.form) for case in cases if not case.query}
    cases.extend(Case(n, form)
                 for form in sources.keys() | COUNTER_FORMS for n in ("1", "3", "8", "10")
                 if (n, form) not in reviewed)

    index = headword_index()
    with xml.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    print(f"# JMdict_e_NG_examp.xml sha256={digest}")
    writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
    writer.writerow(("form", "JMdict_ctr_ID:readings", "number", "target", "sentence", "compound_candidates",
                     "expected_lookup", "expected_sentence", "accepted_suffix", "lookup_headword", "lookup_observed",
                     "lookup_status", "sentence_observed", "sentence_status"))
    for case in sorted(cases, key=lambda c: (c.form, c.number, c.target, c.sentence)):
        contextual = case.lookup_readings if case.sentence_readings == "=" else case.sentence_readings
        sentence = case.sentence.format(case.target)
        head, standalone = lookup(case.target, index)
        seen = breakdown(sentence, case.target)
        refs = ";".join(f"{key}:{'|'.join(sorted(values))}" for key, values in sorted(sources[case.form].items()))
        writer.writerow((case.form, refs or "-", case.number, case.target, sentence,
                         compound_candidates(case, index), case.lookup_readings,
                         contextual, case.suffix, head, standalone,
                         verdict(standalone, case.lookup_readings, case.number, case.suffix),
                         seen, verdict(seen, contextual, case.number, case.suffix)))


if __name__ == "__main__":
    main()
