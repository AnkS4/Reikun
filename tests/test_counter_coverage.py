"""The counter audit runs offline; CI needs the shipped matrix and trie, not raw JMdict."""

import csv
import xml.etree.ElementTree as ET

from app.ja.counters import COUNTER_FORMS
from app.ja.segment import headword_index
from eval.counter_coverage import CASES, Case, breakdown, counter_forms, lookup, verdict


def test_counter_inventory_respects_sense_and_spelling_restrictions():
    entry = ET.fromstring("""
      <entry><k_ele><keb>甲</keb></k_ele><k_ele><keb>乙</keb></k_ele>
      <r_ele><reb>こう</reb><re_restr>甲</re_restr></r_ele>
      <r_ele><reb>おつ</reb></r_ele><r_ele><reb>かな</reb><re_nokanji/></r_ele>
      <sense><pos>noun</pos></sense>
      <sense><stagk>甲</stagk><stagr>こう</stagr><pos>counter</pos></sense>
      <sense><stagk>乙</stagk><stagr>こう</stagr></sense>
      <sense><stagr>かな</stagr></sense>
      <sense><stagr>おつ</stagr><pos>noun</pos></sense></entry>""")
    assert set(counter_forms(entry)) == {("甲", "こう"), ("かな", "かな")}


def test_counter_matrix_coverage_and_reviewed_baseline():
    with CASES.with_name("counter_coverage.tsv").open(encoding="utf-8") as file:
        next(file)  # source fingerprint
        rows = list(csv.DictReader(file, delimiter="\t"))
    probes = {(r["number"], r["form"]) for r in rows if r["target"] == r["number"] + r["form"]}
    forms = {r["form"] for r in rows} | COUNTER_FORMS
    assert all((n, form) in probes for n in ("1", "3", "8", "10") for form in forms)

    reviewed = {(r["target"], r["sentence"]): r for r in rows if r["expected_lookup"] != "?"}
    index = headword_index()
    with CASES.open(encoding="utf-8") as file:
        for row in csv.DictReader(file, delimiter="\t"):
            case = Case(**row)
            sentence = case.sentence.format(case.target)
            baseline = reviewed.pop((case.target, sentence))
            expected = case.lookup_readings if case.sentence_readings == "=" else case.sentence_readings
            assert (case.lookup_readings, expected, case.suffix) == (
                baseline["expected_lookup"], baseline["expected_sentence"], baseline["accepted_suffix"])
            for path, observed, gold in (
                ("lookup", lookup(case.target, index)[1], case.lookup_readings),
                ("sentence", breakdown(sentence, case.target), expected),
            ):
                status = verdict(observed, gold, case.number, case.suffix)
                previous = baseline[f"{path}_status"]
                # Known gaps may improve without freezing their incorrect readings.
                if previous in ("whole", "suffix", "mixed"):
                    assert status in {previous, "whole"}, (path, sentence, observed, gold)
    assert not reviewed


def test_ambiguity_is_not_the_same_as_pronunciation_variation():
    assert verdict("はっぽん", "はっぽん|はちほん", "8", "-") == "whole"
    assert verdict("ついたち", "ついたち;いちにち", "1", "-") == "mixed"
