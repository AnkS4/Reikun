#!/usr/bin/env python3
"""Trim the two raw Wiktionary dumps the Spanish pack starts from.

Both are manual preparation steps (hours on the full dumps), run before
scripts/es/build_chunks.py. Each streams line by line in constant memory.

lang — kaikki's raw English-Wiktionary extract (raw-wiktextract-data.jsonl.gz,
    ~24.8 GB decompressed) holds every language's entries; keep only the
    `lang_code == "es"` slice, the English-glossed Spanish entries:

        uv run python -m scripts.es.filter_dumps lang \\
            data/raw/en/raw-wiktextract-data.jsonl.gz \\
            data/raw/en/raw-wiktextract-es.jsonl.gz

namespaces — a Spanish-Wiktionary Content File Export (XML, .bz2): keep the
    <page> blocks whose <ns> is main (0), MediaWiki (8), Template (10) or
    Module (828), dropping Usuario:/Wikcionario:/Apéndice:/Categoría: pages —
    including spam user pages whose runaway Lua expansions each cost 5-9
    minutes during extraction (wiktwords warns "PARSING PAGE TOOK …"). The
    output feeds `wiktwords --edition es`, whose result is
    data/work/es/es-selfrun.jsonl:

        uv run python -m scripts.es.filter_dumps namespaces in.xml.bz2 out.xml.bz2
"""

import argparse
import bz2
import gzip
import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress

KEEP_NS = {"0", "8", "10", "828"}
_NS = re.compile(r"<ns>(-?\d+)</ns>")


@contextmanager
def _replacing(dst: str) -> Iterator[str]:
    """Write beside `dst` and rename on success: an interrupted run must not leave
    a well-formed but truncated archive for the next step to accept."""
    tmp = f"{dst}.tmp"
    try:
        yield tmp
        os.replace(tmp, dst)
    finally:
        with suppress(FileNotFoundError):
            os.remove(tmp)


def filter_lang(src: str, dst: str, lang: str) -> None:
    t0 = time.time()
    total = kept = 0
    # Cheap byte check before json.loads: lang_code sits early in each object,
    # so most lines are skipped unparsed.
    needles = (f'"lang_code":"{lang}"'.encode(), f'"lang_code": "{lang}"'.encode())
    with gzip.open(src, "rb") as f, _replacing(dst) as tmp, gzip.open(tmp, "wb") as out:
        for line in f:
            total += 1
            if total % 2_000_000 == 0:
                print(f"  {total:,} lines, {kept:,} kept ({time.time() - t0:.0f}s)", flush=True)
            if not any(n in line for n in needles):
                continue
            if json.loads(line).get("lang_code") == lang:
                out.write(line)
                kept += 1
    print(f"done: {kept:,} / {total:,} lines kept in {time.time() - t0:.0f}s -> {dst}")


def filter_namespaces(src: str, dst: str) -> None:
    kept = dropped = 0
    page: list[str] = []
    in_page = False
    with (bz2.open(src, "rt", encoding="utf-8") as f, _replacing(dst) as tmp,
          bz2.open(tmp, "wt", encoding="utf-8") as out):
        for line in f:
            if in_page:
                page.append(line)
                if "</page>" in line:
                    block = "".join(page)
                    m = _NS.search(block)
                    if m and m.group(1) in KEEP_NS:
                        out.write(block)
                        kept += 1
                    else:
                        dropped += 1
                    page, in_page = [], False
            elif "<page>" in line:
                in_page, page = True, [line]
            else:
                out.write(line)
    print(f"kept {kept:,} pages, dropped {dropped:,} pages -> {dst}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    lang = sub.add_parser("lang", help="keep one language's records of a wiktextract JSONL.gz dump")
    lang.add_argument("src")
    lang.add_argument("dst")
    lang.add_argument("--lang", default="es")
    ns = sub.add_parser("namespaces", help="keep dictionary namespaces of a Wiktionary XML.bz2 export")
    ns.add_argument("src")
    ns.add_argument("dst")
    args = parser.parse_args()
    if args.cmd == "lang":
        filter_lang(args.src, args.dst, args.lang)
    else:
        filter_namespaces(args.src, args.dst)


if __name__ == "__main__":
    main()
