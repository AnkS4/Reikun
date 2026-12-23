# Japanese counter coverage

[Coverage matrix](counter_coverage.tsv) · [reviewed cases](counter_cases.tsv)

The inventory covers **267 JMdict entries with a `ctr` sense**, including POS inherited
from the preceding sense. It keeps entry IDs separate for homographs and respects
`stagk`, `stagr`, `re_restr` and `re_nokanji`. These entries contribute 546 distinct
written or kana forms. Adding the app's registered forms (including time units) brings
the total to **567 forms**. That is a count of spellings, not of distinct counters.

Every form is probed with **1, 3, 8 and 10**, both alone and in a sentence. Additional
cases exercise hundreds, thousands, decimals, ranges, notation variants, and compounds.
The inventory is exhaustive for the stated source and tag; the reviewed pronunciations
are not exhaustive.

## Baseline

| Result | Standalone | Sentence |
|---|---:|---:|
| Whole target has an accepted reading | 34 | 30 |
| Only the counter suffix has an accepted reading | 22 | 28 |
| Mix of expected and other readings, or a required sense missing | 5 | 0 |
| Expected reading not supplied | 10 | 13 |
| No reviewed expectation yet | 2,219 | 2,219 |

These are **2,290 probes per path**, of which 71 have explicit expectations.
The matrix records actual output for the unreviewed probes too. Among them, 318 have
kanji-number compound readings in the headword trie to use as a starting point for
review. Those candidates aren't automatically correct: `十二分` (“more than enough”)
and `12分` (twelve minutes) illustrate why.

The gaps have different consequences. In `100本` and `1000本` the number and counter
are left unread. In `12分の1`, the breakdown actually supplies the **minutes** reading
`じゅうにふん` for `12分` instead of `じゅうにぶん`. And while `3ヶ月` annotates
`ヶ月` correctly, `3個月` produces `3こがつ`. Each can be reproduced from its row.

## Reading the matrix

- **Dictionary evidence:** `JMdict_ctr_ID:readings` lists the entry IDs and allowed
  lexical readings for the spelling. `compound_candidates` lists readings of the
  corresponding kanji-number headword when present in the shipped trie. Neither
  column is a pronunciation rule.
- **Standalone:** check the production counter alias and exact headword candidates
  in the shipped trie, then use the production segmenter if no headword matches.
  `lookup_headword` records which headword was found. This is an offline check of
  readings available to lookup, not a measurement of Qdrant ranking or live UI.
- **Sentence:** run `segment_japanese` and `segment_chip`, transcribing the displayed
  ruby over the target span. Unannotated characters are retained: `3かげつ` means
  the suffix is readable but the numeral isn't annotated. `-` means no transcription
  could be aligned. A whole-expression probe scores the entire expression, so
  `だい3かい` does not pass as `だいさんかい`.
- **Expectations:** `?` is unreviewed. In the case file, `|` permits alternate
  pronunciations, `;` requires a reading from each meaning group, and `=` reuses
  the standalone expectation in context. For example, standalone `1日` has two
  required senses; `来月1日に着く` specifically expects `ついたち`. A `mixed`
  result flags candidates for review, not necessarily incorrect dictionary entries.

## Reproduce or extend

From the repository root with the shipped headword trie and the JMdict source
used by the Japanese data build:

```sh
uv run python -m eval.counter_coverage > /tmp/counter_coverage.tsv
diff -u eval/counter_coverage.tsv /tmp/counter_coverage.tsv
uv run pytest -q tests/test_counter_coverage.py
```

The snapshot uses JMdict **2026-12-12** (XML SHA-256 on the first line of the TSV)
and SudachiDict-small **20261015**. To review a probe, add the expected readings
to `counter_cases.tsv`, using `{}` for the target in its sentence. An optional
`query` overrides `number + form` for complete expressions such as `2泊3日`.
Regenerate and inspect the diff before replacing the snapshot. The regression
test exercises reviewed probes without requiring the raw XML or a running server.

Dictionary spellings and readings in the matrix are extracted and adapted from
[JMdict](https://www.edrdg.org/wiki/JMdict-EDICT_Dictionary_Project.html),
© Electronic Dictionary Research and Development Group. The derived matrix is
distributed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/);
see [NOTICE](../NOTICE).
