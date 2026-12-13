#!/usr/bin/env python3
"""Generate a human-review shortlist of the 1,000 most frequent Spanish lemmas.

The plan calls for hand-curating the top ~1,000 entries: this script only
builds the worksheet (rank, word, POS, missing-data flags, Wiktionary link).
Review itself stays a human step — do not auto-edit senses from this file.

Usage:
    uv run python scripts/review_es_top.py
    uv run python scripts/review_es_top.py --count 100 --out /tmp/top.tsv
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import DATA_DIR, proc_dir

CHUNKS = proc_dir("es") / "chunks.json"
OUTPUT = DATA_DIR / "work" / "es" / "top1000-review.tsv"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--out", type=Path, default=OUTPUT)
    args = parser.parse_args()

    with CHUNKS.open(encoding="utf-8") as stream:
        # Every chunk is already a lemma (build_chunks_es.py drops form-of
        # entries) and sorted by descending wf_score; keep that order.
        lemmas = json.load(stream)
    rows = ["rank\tword\tpos\twf_score\tfreq_band\tflags\twiktionary"]
    for rank, chunk in enumerate(lemmas[: args.count], start=1):
        missing = [
            name for name, ok in (
                ("no_ipa", bool(chunk.get("ipa"))),
                ("no_native_defs", bool(chunk.get("definitions_es"))),
                ("no_etymology", bool(chunk.get("etymology_es") or chunk.get("origin_languages"))),
                ("no_tatoeba", bool(chunk.get("examples_es"))),
                ("no_audio", bool(chunk.get("audio_url"))),
            ) if not ok
        ]
        url = f"https://es.wiktionary.org/wiki/{quote(chunk['reading'], safe='')}#Español"
        rows.append("\t".join(map(str, (
            rank, chunk["reading"], chunk.get("pos") or "", chunk.get("wf_score", 0),
            chunk.get("freq_band", ""), ",".join(missing), url,
        ))))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(rows) + "\n", encoding="utf-8")
    print(f"wrote {min(args.count, len(lemmas))} rows to {args.out}")


if __name__ == "__main__":
    main()
