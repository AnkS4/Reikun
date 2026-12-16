"""Static kana tables for /lite/kana — single-sourced from
``data/processed/ja/kana.json``, which the SPA also imports at build time.
This module loads it at import time and re-exports it; edit the JSON, never
this file."""

import json
from pathlib import Path

# app/lite/kana.py -> repo root locally, /app in the container image.
_ROOT = Path(__file__).resolve().parents[2]
_DATA = json.loads((_ROOT / "data" / "processed" / "ja" / "kana.json").read_text(encoding="utf-8"))

HIRAGANA = _DATA["hiragana"]
KATAKANA = _DATA["katakana"]
ROMAJI_TO_DEVANAGARI = _DATA["romajiToDevanagari"]
ROMAJI_TO_MARATHI = {**ROMAJI_TO_DEVANAGARI, **_DATA["marathiOverrides"]}


def kana_meta_label(romaji: str, lang: str) -> str:
    """The kana chart's meta label for one cell — Devanagari under hi/mr,
    Latin romaji otherwise (same phonetic content, the chart's own script)."""
    if lang == "mr":
        return ROMAJI_TO_MARATHI.get(romaji, romaji)
    if lang == "hi":
        return ROMAJI_TO_DEVANAGARI.get(romaji, romaji)
    return romaji
