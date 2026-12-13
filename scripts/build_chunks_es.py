#!/usr/bin/env python3
"""Build the Spanish language pack's chunks from the wiktextract extraction.

Reads the verified self-run extract (data/work/es/es-selfrun.jsonl — official
es-Wiktionary Content File Export → scripts/filter_namespaces.py →
`wiktwords --edition es`) and writes data/processed/es/chunks.json in the same
schema as the Japanese chunks (scripts/build_chunks.py), so scripts/ingest.py
consumes it unchanged:  `QDRANT_COLLECTION=es_words python scripts/ingest.py --lang es`.

Lemma selection: wiktextract emits one entry per wiki page — including every
inflected surface (hablo/hablas/habló …) as its own form-of entry. Lemmas are
the entries that are NOT entirely form-of senses; each lemma carries the
inflected surfaces in `infl_forms` (the exact-match arm) so a typed
conjugation ("hablas") resolves to the lemma without ingesting 580k
form-of points.

The same run also rebuilds the files derived from the extract, from what it
already holds in memory (no second pass over the 1.2 GB extract):
families.json (scripts/build_es_families.py), verbs.json and idioms.json
(scripts/build_es_explore.py).

Usage:
    uv run python scripts/build_chunks_es.py            # full run
    uv run python scripts/build_chunks_es.py --limit 5000
"""

import argparse
import hashlib
import logging
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

from wordfreq import zipf_frequency

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import CHUNKS_SCHEMA, DATA_DIR, RAW_DIR, proc_dir, raw_dir
from app.query_rewrite import gloss_keys
from scripts import build_es_families
from scripts._util import iter_jsonl, write_json_atomic
from scripts.build_tatoeba_es import attach_tatoeba_examples

log = logging.getLogger(__name__)

SELF_RUN_PATH = DATA_DIR / "work" / "es" / "es-selfrun.jsonl"
OUT_DIR = proc_dir("es")
# The English-Wiktionary slice (scripts/filter_lang.py output): the same
# Spanish words with ENGLISH glosses — the layer English→Spanish search needs
# (JMdict's whole point: Japanese words explained in English; the es edition
# only explains them in Spanish).
EN_RAW_PATH = RAW_DIR / "en" / "raw-wiktextract-es.jsonl.gz"

# A sense whose glosses read like a form-of definition ("plural of casa") is
# the fallback signal when wiktextract's form-of tag is absent.
_FORM_OF_GLOSS = re.compile(
    r"^(plural|singular|feminine|masculine|neuter|combining|gerund|past|present|"
    r"inflection|inflected|abbreviated|contraction|alternative|misspelling|"
    r"superlative|comparative|participle|vocative|accusative|genitive|dative)\b[^;]*\bof\b",
    re.IGNORECASE,
)
_ORIGIN_PREFIX = "ES:Palabras provenientes del "
_FORM_METADATA = {"inflection-template", "table-tags"}
_VERB_FORMS = {
    "indicative", "subjunctive", "conditional", "imperative",
    "infinitive", "gerund", "participle",
}


def _is_form_of(sense: dict) -> bool:
    tags = set(sense.get("tags") or [])
    if "form-of" in tags:
        return True
    glosses = sense.get("glosses") or sense.get("raw_glosses") or []
    return bool(glosses) and all(_FORM_OF_GLOSS.match(g) for g in glosses)


def _stable_id(word: str, pos: str) -> int:
    """u63-safe stable id from word+pos — Qdrant point ids are u64; the JMdict
    pack uses ent_seq ints, so this mirrors that with a hash."""
    digest = hashlib.md5(f"{word}#{pos}".encode()).digest()
    return int.from_bytes(digest[:8], "big") >> 1


def _add_unique(out: list[str], glosses, *, cap: int | None = None) -> None:
    """Append stripped, case-insensitively new glosses to `out` (in place),
    stopping once it holds `cap` items."""
    seen = {g.lower() for g in out}
    for g in glosses:
        if cap is not None and len(out) >= cap:
            return
        g = g.strip()
        if g and g.lower() not in seen:
            seen.add(g.lower())
            out.append(g)


def _clean_glosses(sense: dict, cap: int = 3) -> list[str]:
    out: list[str] = []
    for g in (sense.get("glosses") or sense.get("raw_glosses") or [])[:cap]:
        g = g.strip()
        if g and g not in out:
            out.append(g)
    return out


def _gloss_key_set(glosses: list[str]) -> list[str]:
    """Normalised exact-match keys for a gloss list — the ja pipeline's
    `gloss_keys` contract. Each semicolon-separated fragment is treated as
    its own gloss, so "to talk; to speak" yields "talk"/"speak" keys instead
    of one long phrase. Only English glosses feed this: native definitions
    would let "red social" match an English "red" query."""
    keys: set[str] = set()
    for gloss in glosses:
        for part in gloss.split(";"):
            keys.update(gloss_keys(part))
    return sorted(keys)[:20]


def _form_entries(forms: list[dict]):
    """Real forms only; Wiktionary tables also emit template markers and empty cells."""
    for item in forms:
        surface = (item.get("form") or "").strip()
        tags = item.get("tags") or []
        if any(ch.isalpha() for ch in surface) and not _FORM_METADATA.intersection(tags):
            yield surface, tags


def _verb_rows(forms: list[dict], *, seen: set[tuple[str, tuple[str, ...]]] | None = None):
    if seen is None:
        seen = set()
    for surface, tags in _form_entries(forms):
        key = surface, tuple(sorted(tags))
        if _VERB_FORMS.intersection(tags) and key not in seen:
            seen.add(key)
            yield {"form": " ".join(tags), "surface": surface, "kana": None}


def _chunk(entry: dict) -> dict:
    word = entry["word"]
    pos = entry.get("pos") or ""
    senses = entry.get("senses") or []

    sense_rows = []
    all_glosses: list[str] = []
    for s in senses:
        glosses = _clean_glosses(s)
        if not glosses:
            continue
        sense_rows.append({"glosses": glosses, "pos": [pos] if pos else []})
        _add_unique(all_glosses, glosses)
    meanings = all_glosses[:6]
    text = f"{word}: {'; '.join(meanings)}"
    sounds = entry.get("sounds") or []
    ipa = next((s.get("ipa") for s in sounds if s.get("ipa")), None)
    # Wikimedia-hosted pronunciation (hotlinked, no local audio cache). Prefer
    # mp3, then ogg/wav — all reachable by browsers without extra storage.
    audio_url = next(
        (url for sound in sounds for url in (
            sound.get("mp3_url"), sound.get("ogg_url"), sound.get("wav_url")
        ) if isinstance(url, str) and url.startswith("https://")),
        None,
    )
    chunk = {
        "id": _stable_id(word, pos),
        "kanji_form": None,
        "reading": word,
        "meanings": meanings,
        # English exact-match keys are filled by _merge_en; native gloss
        # tokens would pollute the English arm ("red social" -> "red").
        "gloss_keys": [],
        "primary_gloss_keys": [],
        "head_gloss_keys": [],
        "example_sentences": [],
        "text": text,
        "sparse_text": f"{word}: {'; '.join(all_glosses[:12])}",
        "is_common": False,
        "commonness": 0.0,
        "wf_score": round(max(zipf_frequency(word, "es"), 0.0), 3),
        "senses": sense_rows[:12],
        "pos": pos,
        "ipa": ipa,
        **({"audio_url": audio_url} if audio_url else {}),
    }

    etymology = list(dict.fromkeys(t.strip() for t in entry.get("etymology_texts", []) if t.strip()))
    if etymology:
        chunk["etymology_es"] = etymology
    # The native extract's source categories belong to this very entry.
    # Etymology links also point to cognates and should not become facets.
    origins = sorted({
        c.removeprefix(_ORIGIN_PREFIX).strip()
        for c in entry.get("categories", []) if c.startswith(_ORIGIN_PREFIX)
    } - {""})
    if origins:
        chunk["origin_languages"] = origins

    forms = entry.get("forms") or []
    surfaces = sorted({surface for surface, _ in _form_entries(forms)} - {word})
    if surfaces:
        chunk["infl_forms"] = surfaces
    if pos == "verb":
        rows = list(_verb_rows(forms))
        if rows:
            chunk["inflected_forms"] = rows
    return chunk


def _load_en_glosses(idiom_candidates: list[dict] | None = None) -> dict[tuple[str, str], dict]:
    """(word.lower(), pos) → best English-Wiktionary entry (the lemma-shaped
    one with the most senses), from the raw en-edition Spanish slice.
    Records the idiom index can use are appended to `idiom_candidates`
    during the same pass."""
    from scripts.build_es_explore import is_english_candidate  # imports this module

    index: dict[tuple[str, str], tuple[int, dict]] = {}
    if not EN_RAW_PATH.exists():
        log.warning("No en-gloss slice at %s — chunks stay native-Spanish only.", EN_RAW_PATH)
        return {}
    for entry in iter_jsonl(EN_RAW_PATH, lang_code="es"):
        if idiom_candidates is not None and is_english_candidate(entry):
            idiom_candidates.append(entry)
        senses = entry.get("senses") or []
        key = (entry["word"].lower(), entry.get("pos") or "")
        rank = (len(senses), 0 if (senses and _is_form_of(senses[0])) else 1)
        if key not in index or rank > index[key][0]:
            index[key] = (rank, entry)
    log.info("en-gloss index: %s (word, pos) keys", f"{len(index):,}")
    return index


def _merge_en(chunk: dict, en_entry: dict | None) -> None:
    """Fold English glosses + en-edition forms into a native-Spanish chunk.

    `meanings` become the English glosses (what the dense model embeds — it
    only ever sees English queries, exactly like Japanese/JMdict) with the
    native definitions preserved in `definitions_es` for display.
    """
    if not en_entry:
        chunk["definitions_es"] = chunk["meanings"]
        return
    en_senses = en_entry.get("senses") or []
    en_glosses: list[str] = []
    for s in en_senses:
        _add_unique(en_glosses, s.get("glosses") or s.get("raw_glosses") or [], cap=6)
    chunk["definitions_es"] = chunk["meanings"]
    if en_glosses:
        chunk["meanings"] = en_glosses
        chunk["gloss_keys"] = _gloss_key_set(en_glosses)
        chunk["primary_gloss_keys"] = _gloss_key_set(en_glosses[:1])
        chunk["head_gloss_keys"] = chunk["primary_gloss_keys"]
        chunk["text"] = f"{chunk['reading']}: {'; '.join(en_glosses)}"
        # The BM25 sparse index serves BOTH directions: the English tokens
        # join the native ones (Spanish queries keep matching the native
        # text; English queries gain their gloss tokens).
        chunk["sparse_text"] = f"{chunk['sparse_text']} {'; '.join(en_glosses)}"
    # Preserve the native table (including compound tenses). English
    # Wiktionary supplements it with tagged negative commands, clitic forms
    # and the simple infinitive, and supplies a fallback when no native
    # paradigm was extracted. Both editions feed surface lookup.
    en_forms = en_entry.get("forms") or []
    en_surfaces = {surface for surface, _ in _form_entries(en_forms)} - {chunk["reading"]}
    if en_surfaces:
        chunk["infl_forms"] = sorted(set(chunk.get("infl_forms") or []) | en_surfaces)
    if chunk.get("pos") == "verb" and en_forms:
        rows = chunk.get("inflected_forms", [])
        keys = {(row["surface"], tuple(sorted(row["form"].split()))) for row in rows}
        moods = {tag for _, tags in keys for tag in tags}
        if {"indicative", "subjunctive"} <= moods:
            en_forms = [
                f for f in en_forms
                if {"combined-form", "negative"}.intersection(f.get("tags") or [])
                or (f.get("form") == chunk["reading"] and "infinitive" in (f.get("tags") or []))
            ]
        combined = rows + list(_verb_rows(en_forms, seen=keys))
        if combined:
            chunk["inflected_forms"] = combined


def assign_freq_bands(chunks: list[dict]) -> None:
    """Add a frequency-derived rank band 1-6 (proxy, not a CEFR label).

    Cumulative cutoffs mirror common learner-list sizes: 1k / 2k / 4k / 7k /
    11k words, then band 6. Chunks must already be sorted by descending
    `wf_score`; the field is for filtering/display only, never a licensed
    CEFR classification.
    """
    cutoffs = (1_000, 2_000, 4_000, 7_000, 11_000)
    for rank, chunk in enumerate(chunks, start=1):
        chunk["freq_band"] = next((i for i, cutoff in enumerate(cutoffs, start=1) if rank <= cutoff), 6)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Build Spanish chunks from the wiktextract self-run.")
    parser.add_argument("--limit", type=int, default=None,
                        help="keep only the N most frequent lemmas in the output (testing; "
                             "the whole extract is still scanned)")
    args = parser.parse_args()

    src = Path(SELF_RUN_PATH)
    if not src.exists():
        raise FileNotFoundError(
            f"Missing: {src}\nRe-run the wiktextract extraction before building Spanish chunks."
        )

    from scripts.build_es_explore import is_spanish_candidate, write_indexes  # imports this module

    t0 = time.time()
    seen: dict[tuple[str, str], tuple[int, dict]] = {}
    scanned = form_of = 0
    # One pass feeds all three outputs: the families index needs every es
    # record (affixes included), the idiom index only a few hundred.
    families = build_es_families.Collector()
    es_idioms: list[dict] = []
    for entry in iter_jsonl(src, lang_code="es"):
        families.add(entry)
        if is_spanish_candidate(entry):
            es_idioms.append(entry)
        if entry.get("pos") in (None, "suffix", "prefix", "infix"):
            continue
        scanned += 1
        senses = entry.get("senses") or []
        if not senses or all(_is_form_of(s) for s in senses):
            form_of += 1
            continue
        key = (entry["word"], entry.get("pos") or "")
        rank = (len(senses), bool(entry.get("sounds")))
        if key not in seen or rank > seen[key][0]:
            seen[key] = (rank, entry)

    chunks = [_chunk(e) for _, e in seen.values()]
    en_idioms: list[dict] = []
    en_index = _load_en_glosses(en_idioms)
    if en_index:
        merged = 0
        for c in chunks:
            en_entry = en_index.get((c["reading"].lower(), c["pos"]))
            if en_entry:
                _merge_en(c, en_entry[1])
                merged += 1
        log.info("English glosses merged into %s of %s chunks", f"{merged:,}", f"{len(chunks):,}")
    tatoeba_examples = 0
    try:
        tatoeba_examples = attach_tatoeba_examples(chunks, Path(raw_dir("es")))
    except FileNotFoundError as exc:
        log.warning("Tatoeba examples skipped: %s", exc)

    chunks.sort(key=lambda c: (-c["wf_score"], c["reading"]))
    assign_freq_bands(chunks)
    if args.limit:
        chunks = chunks[: args.limit]

    out_dir = Path(OUT_DIR)
    write_json_atomic(out_dir / "chunks.json", chunks, compact=True)
    write_json_atomic(out_dir / "chunks.meta.json", {
        "schema": CHUNKS_SCHEMA,
        "entries": len(chunks),
        "tatoeba_entries": tatoeba_examples,
        "source": (
            "eswiktionary content export 2026-11-01 via wiktextract --edition es; "
            "English Wiktionary Spanish entries (kaikki raw extract) for English glosses; "
            "official Tatoeba spa/eng linked detailed exports"
        ),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
    })

    log.info("Scanned %s es entries (%s form-of skipped) → %s lemma chunks in %.0fs",
             f"{scanned:,}", f"{form_of:,}", f"{len(chunks):,}", time.time() - t0)
    by_pos: dict[str, int] = defaultdict(int)
    for c in chunks:
        by_pos[c["pos"]] += 1
    log.info("POS: %s", dict(sorted(by_pos.items(), key=lambda kv: -kv[1])))

    if args.limit:  # a test-sized chunks file must not overwrite the shipped indexes
        log.info("--limit set: families.json, verbs.json and idioms.json left unchanged.")
        return
    # Derived indexes, from the chunks just written and the records collected above.
    build_es_families.write(
        families.families(build_es_families.readings_of(chunks), limit=build_es_families.LIMIT,
                          min_members=build_es_families.MIN_MEMBERS,
                          max_members=build_es_families.MAX_MEMBERS),
        out_dir / "families.json", src)
    write_indexes(out_dir, chunks, es_idioms, en_idioms)


if __name__ == "__main__":
    main()
