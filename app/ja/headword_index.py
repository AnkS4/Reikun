"""
Headword index: every written form of a JMdict entry → its candidate entries.

Backed by a marisa BytesTrie (`data/processed/ja/headword_index.marisa`, ~26 MB)
that is mmap'd at runtime and built either by scripts/ja/build_chunks.py (from
chunks) or by app.ja.segment as a fallback (from a Qdrant payload scroll).
Both builders feed the same `add_entry` / `build_trie` so the on-disk format
and the dedup rules can't drift apart.

Deliberately light — json + marisa_trie only — so the build script can import
it without pulling in Sudachi, Qdrant or fastembed.
"""

import json
import os
import uuid
from pathlib import Path

import marisa_trie

PAYLOAD_FIELDS = ("kanji_form", "reading", "meanings", "kanji_forms", "readings", "is_common", "wf_score")


class TrieIndex:
    """form → candidate list, served from an mmap'd marisa BytesTrie.

    ~3µs lookups with only the touched pages resident (~30MB) — the in-memory
    dict this replaced held ~340MB, and its 70MB JSON source spiked to ~600MB
    while parsing, OOM-killing 512MB hosts at boot."""

    __slots__ = ("_t",)

    def __init__(self, path: Path | str) -> None:
        self._t = marisa_trie.BytesTrie()
        self._t.mmap(str(path))

    @classmethod
    def in_memory(cls, index: dict[str, list[dict]]) -> TrieIndex:
        """Same lookups from a trie built in RAM and never written to disk —
        for an index too small to trust as the on-disk fallback."""
        self = cls.__new__(cls)
        self._t = marisa_trie.BytesTrie(_trie_items(index))
        return self

    def get(self, form: str) -> list[dict] | None:
        if r := self._t.get(form):
            return json.loads(r[0])
        return None

    def __contains__(self, form: str) -> bool:
        return form in self._t



def add_entry(index: dict[str, list[dict]], pay: dict) -> None:
    """Index one entry (a chunk or a Qdrant payload — same keys) under every
    written form. A form shared by several entries (東 belongs to ひがし,
    あずま, トン…) keeps them all as a candidate list in ingest order — the
    morphological analyzer's contextual reading picks the right one; a JMdict
    popularity rank can't be trusted to."""
    entry = {
        "kanji_form": pay.get("kanji_form"),
        "reading": pay.get("reading", ""),
        # 5 senses, not 3: minor senses get picked contextually often enough
        # (吹かす "to rev an engine" is sense #4) that a 3-cap cut them out of
        # the segment tooltip entirely.
        "meanings": (pay.get("meanings") or [])[:5],
        "is_common": bool(pay.get("is_common")),
        # Corpus Zipf (~0-7) — orders ambiguous candidate lists inside
        # _ambiguous() so the tooltip leads with the entry people actually
        # say (Issues.md S2); is_common alone left ingest order for ties.
        "wf": round(float(pay.get("wf_score") or 0.0), 3),
    }
    # Meanings are part of the identity: homographs such as the two グル entries
    # share both spelling and reading.
    identity = (entry["kanji_form"], entry["reading"], entry["meanings"])
    keys = (pay.get("kanji_form"), pay.get("reading"), *(pay.get("kanji_forms") or ()), *(pay.get("readings") or ()))
    for key in dict.fromkeys(filter(None, keys)):
        cands = index.setdefault(key, [])
        if all((c["kanji_form"], c["reading"], c["meanings"]) != identity for c in cands):
            cands.append(entry)


def _trie_items(index: dict[str, list[dict]]) -> list[tuple[str, bytes]]:
    return [(k, json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode()) for k, v in index.items()]


def build_trie(index: dict[str, list[dict]], path: Path | str) -> None:
    """Pack form → candidates into a BytesTrie and save it to `path`."""
    items = _trie_items(index)
    # Save beside the target, then rename: the app mmaps this file, and a
    # crash mid-save must not leave a truncated trie that still "exists".
    path = Path(path)
    # PID + random suffix: two processes booting at once must not write the
    # same temp file, or one rename could publish the other's half-written trie.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        marisa_trie.BytesTrie(items).save(str(tmp))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
