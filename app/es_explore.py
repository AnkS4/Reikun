"""Paginated Spanish browse indexes shared by the API and Lite."""

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from unicodedata import normalize

ExploreSection = Literal["verbs", "idioms"]
EXPLORE_PAGE_SIZE = 20
EXPLORE_QUERY_MAX = 120
VERB_ENDINGS = ("ar", "er", "ir", "pronominal")
VERB_PATTERNS = {"e-ie": "e → ie", "o-ue": "o → ue", "e-i": "e → i"}
EXPRESSION_KINDS = ("idiom", "proverb")

_DATA = Path(__file__).resolve().parent.parent / "data/processed/es"
_ACCENTS = str.maketrans("áéíóúü", "aeiouu")
_WORD = re.compile(r"[^\W_]+")
logger = logging.getLogger(__name__)


def _search_key(value: str) -> str:
    return " ".join(_WORD.findall(normalize("NFC", value).casefold().translate(_ACCENTS)))


@lru_cache(maxsize=2)
def _index(section: ExploreSection) -> list[tuple[str, dict]]:
    try:
        rows = json.loads((_DATA / f"{section}.json").read_text(encoding="utf-8"))
    except (ValueError, OSError):
        logger.exception("Could not read the Spanish %s index", section)
        return []
    return [(_search_key(row["word"]), row) for row in rows]


def es_explore_page(
    section: ExploreSection, *, q: str = "", ending: str = "", pattern: str = "",
    kind: str = "idiom", page: int = 1,
) -> dict:
    needle = _search_key(q[:EXPLORE_QUERY_MAX])
    ending = ending if ending in VERB_ENDINGS else ""
    pattern = pattern if pattern in VERB_PATTERNS else ""
    kind = kind if kind in EXPRESSION_KINDS else "idiom"
    matches: list[list[dict]] = [[], [], []]
    for word, row in _index(section):
        if needle not in word:
            continue
        if section == "idioms":
            if row["kind"] != kind:
                continue
        else:
            if ending == "pronominal" and not row.get("pronominal"):
                continue
            if ending in {"ar", "er", "ir"} and ending != row["ending"]:
                continue
            if pattern and pattern != row.get("pattern"):
                continue
        if not needle or word == needle:
            rank = 0
        else:
            rank = 1 if word.startswith(needle) else 2
        matches[rank].append(row)

    rows = [row for group in matches for row in group]
    pages = max(1, (len(rows) + EXPLORE_PAGE_SIZE - 1) // EXPLORE_PAGE_SIZE)
    page = min(max(1, page), pages)
    offset = (page - 1) * EXPLORE_PAGE_SIZE
    return {"results": rows[offset:offset + EXPLORE_PAGE_SIZE], "total": len(rows), "page": page, "pages": pages}
