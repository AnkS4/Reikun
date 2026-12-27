"""Paginated Spanish browse indexes shared by the API and Lite."""

import json
import logging
import re
from collections import defaultdict
from functools import lru_cache
from itertools import chain, islice
from typing import Literal
from unicodedata import normalize

from app.config import proc_dir

ExploreSection = Literal["verbs", "idioms"]
EXPLORE_PAGE_SIZE = 20
EXPLORE_QUERY_MAX = 120
VERB_ENDINGS = ("ar", "er", "ir", "pronominal")
VERB_PATTERNS = {"e-ie": "e → ie", "o-ue": "o → ue", "e-i": "e → i"}
EXPRESSION_KINDS = ("idiom", "proverb")

_DATA = proc_dir("es")
_ACCENTS = str.maketrans("áéíóúü", "aeiouu")
_WORD = re.compile(r"[^\W_]+")
logger = logging.getLogger(__name__)


class ExploreUnavailable(RuntimeError):
    """The offline browse data could not be loaded."""


def _search_key(value: str) -> str:
    return " ".join(_WORD.findall(normalize("NFKC", value).casefold().translate(_ACCENTS)))


@lru_cache(maxsize=2)
def _index(section: ExploreSection) -> dict[tuple[str, str], list[tuple[str, dict]]]:
    buckets: dict[tuple[str, str], list[tuple[str, dict]]] = defaultdict(list)
    try:
        rows = json.loads((_DATA / f"{section}.json").read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not rows:
            raise ValueError("Explore data is empty or not a list")
        for row in rows:
            item = (_search_key(row["word"]), row)
            if section == "idioms":
                buckets[row["kind"], ""].append(item)
                continue
            endings = ["", row["ending"]]
            if row.get("pronominal"):
                endings.append("pronominal")
            for ending in endings:
                buckets[ending, ""].append(item)
                if pattern := row.get("pattern"):
                    buckets[ending, pattern].append(item)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        logger.exception("Could not read the Spanish %s index", section)
        raise ExploreUnavailable(section) from exc
    return buckets


def es_explore_page(
    section: ExploreSection, *, q: str = "", ending: str = "", pattern: str = "",
    kind: str = "idiom", page: int = 1,
) -> dict:
    needle = _search_key(q[:EXPLORE_QUERY_MAX])
    ending = ending if ending in VERB_ENDINGS else ""
    pattern = pattern if pattern in VERB_PATTERNS else ""
    kind = kind if kind in EXPRESSION_KINDS else "idiom"
    key = (kind, "") if section == "idioms" else (ending, pattern)
    rows = _index(section).get(key, [])
    if q.strip() and not needle:  # "!?" folds to nothing: no match, not "no filter"
        rows = []
    matches: list[list[dict]] = [[], [], []]
    if needle:
        for word, row in rows:
            if word == needle:
                matches[0].append(row)
            elif word.startswith(needle):
                matches[1].append(row)
            elif needle in word:
                matches[2].append(row)
        total = sum(map(len, matches))
    else:
        total = len(rows)
    pages = max(1, (total + EXPLORE_PAGE_SIZE - 1) // EXPLORE_PAGE_SIZE)
    page = min(max(1, page), pages)
    offset = (page - 1) * EXPLORE_PAGE_SIZE
    end = offset + EXPLORE_PAGE_SIZE
    results = list(islice(chain.from_iterable(matches), offset, end)) if needle else [
        row for _, row in rows[offset:end]
    ]
    return {"results": results, "total": total, "page": page, "pages": pages}
