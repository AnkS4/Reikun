#!/usr/bin/env python3
"""Build compact browse indexes from the existing Spanish data refresh."""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from unicodedata import normalize

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.build_chunks_es import EN_RAW_PATH, OUT_DIR, SELF_RUN_PATH, _clean_glosses, _is_form_of

_PRESENT_YO = {"first-person", "singular", "indicative", "present"}
_PATTERNS = {"e-ie": ("e", "ie"), "o-ue": ("o", "ue"), "e-i": ("e", "i")}
_UNACCENT = str.maketrans("áéíóúü", "aeiouu")

# Reviewed starter senses and original usage examples. Match the beginning
# of the reviewed gloss so a Wiktionary sense reorder cannot swap its meaning.
_STARTER = {
    "meter la pata": (
        "idiom", "Cometer un error", "to mess up", "Metí la pata al enviar el mensaje al grupo equivocado.",
    ),
    "estar en las nubes": (
        "idiom", "Estar distraído", "to be daydreaming", "Estabas en las nubes y no oíste tu nombre.",
    ),
    "tirar la toalla": (
        "idiom", "Rendirse", "to give up", "Falló dos veces, pero no quiso tirar la toalla.",
    ),
    "costar un ojo de la cara": (
        "idiom", "Ser extremadamente caro", "to cost a fortune", "La reparación me costó un ojo de la cara.",
    ),
    "ponerse las pilas": (
        "idiom", "Ejecutar o afrontar una tarea", "to get one's act together",
        "Nos queda una semana: hay que ponerse las pilas.",
    ),
    "más vale tarde que nunca": (
        "proverb", "Es mejor hacer algo tarde", "better late than never",
        "Por fin pediste disculpas. Más vale tarde que nunca.",
    ),
    "de tal palo, tal astilla": (
        "proverb", "El hijo o hija", "like parent, like child",
        "Su hija comparte su amor por la música; de tal palo, tal astilla.",
    ),
    "no hay mal que por bien no venga": (
        "proverb", "Que lo malo que sucede", "every cloud has a silver lining",
        "Perdí el tren, pero conocí a mi mejor amiga en la estación. No hay mal que por bien no venga.",
    ),
}


def _stem_pattern(infinitive: str, forms: list[dict]) -> tuple[str, str] | None:
    """Only recognize this exact change in an attested simple present yo form."""
    stem = infinitive[:-2]
    for row in forms:
        tags = set(row["form"].split())
        if tags - {"pronominal", "reflexive"} != _PRESENT_YO:
            continue
        surface = row["surface"]
        bare = surface.removeprefix("me ")
        for key, (original, changed) in _PATTERNS.items():
            index = stem.rfind(original)
            if index >= 0 and bare == stem[:index] + changed + stem[index + 1:] + "o":
                return key, surface
    return None


def build_verbs(chunks: list[dict]) -> list[dict]:
    result = []
    for entry in chunks:
        word = entry["reading"]
        if entry.get("pos") != "verb" or not word.isalpha():
            continue
        pronominal = word.endswith("se")
        base = word.removesuffix("se") if pronominal else word
        ending = base[-2:].translate(_UNACCENT)
        if ending not in {"ar", "er", "ir"}:
            continue
        forms = entry.get("inflected_forms") or []
        gloss_es = (entry.get("definitions_es") or [""])[0]
        gloss_en = (entry.get("meanings") or [""])[0]
        if gloss_en == gloss_es or not entry.get("gloss_keys"):
            gloss_en = ""
        row = {"word": word, "ending": ending, "gloss_es": gloss_es}
        if gloss_en:
            row["gloss_en"] = gloss_en
        if pronominal:
            row["pronominal"] = True
        if forms:
            row["has_conjugations"] = True
            if pattern := _stem_pattern(base, forms):
                row["pattern"], row["form"] = pattern
        result.append((entry["wf_score"], row))
    result.sort(key=lambda item: (-item[0], item[1]["word"]))
    return [row for _, row in result]


def _entries(path: Path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            entry = json.loads(line)
            if entry.get("lang_code") == "es":
                yield entry


def build_idioms(spanish, english) -> list[dict]:
    records: dict[tuple[str, str], dict] = {}
    for entry in spanish:
        word = normalize("NFC", entry["word"].strip()).casefold()
        starter = _STARTER.get(word)
        if not starter and entry.get("pos") != "proverb":
            continue
        for sense in entry.get("senses") or []:
            if _is_form_of(sense) or not (gloss := _clean_glosses(sense, cap=1)):
                continue
            kind = starter[0] if starter else "proverb"
            if starter and not gloss[0].startswith(starter[1]):
                continue
            row = {
                "word": entry["word"], "kind": kind, "gloss_es": gloss[0],
                "source": "es",
            }
            if starter:
                _, _, row["gloss_en"], row["example"] = starter
            records.setdefault((word, kind), row)
            break
    for entry in english:
        word = normalize("NFC", entry["word"].strip()).casefold()
        if len(word.split()) < 2:
            continue
        for sense in entry.get("senses") or []:
            kind = "proverb" if entry.get("pos") == "proverb" else "idiom"
            tags = set(sense.get("tags") or [])
            if kind == "idiom" and "idiomatic" not in tags:
                continue
            if _is_form_of(sense) or not (gloss := _clean_glosses(sense, cap=1)):
                continue
            # Do not match English and Spanish senses based on spelling alone.
            records.setdefault((word, kind), {
                "word": entry["word"], "kind": kind, "gloss_en": gloss[0], "source": "en",
            })
            break
    featured = [records.pop((word, kind)) for word, (kind, *_) in _STARTER.items()
                if (word, kind) in records]
    return featured + sorted(
        records.values(), key=lambda row: (row["word"].casefold().translate(_UNACCENT), row["kind"]),
    )


def main() -> None:
    output = Path(OUT_DIR)
    with (output / "chunks.json").open(encoding="utf-8") as stream:
        verbs = build_verbs(json.load(stream))
    idioms = build_idioms(_entries(Path(SELF_RUN_PATH)), _entries(EN_RAW_PATH))
    for name, entries in (("verbs", verbs), ("idioms", idioms)):
        if not entries:
            raise RuntimeError(f"No {name} generated; check the input extracts")
        tmp = output / f"{name}.json.tmp"
        # One entry per line keeps generated diffs reviewable.
        with tmp.open("w", encoding="utf-8") as stream:
            stream.write("[\n")
            for i, row in enumerate(entries):
                if i:
                    stream.write(",\n")
                stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
            stream.write("\n]\n")
        tmp.replace(output / f"{name}.json")
        print(f"{name}: {len(entries):,} entries")


if __name__ == "__main__":
    main()
