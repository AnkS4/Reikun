#!/usr/bin/env python3
"""
Download KanjiVG stroke-order SVGs (GitHub releases) into data/raw/ja/kanjivg/.

Picks the newest stable (non-draft, non-prerelease) release — tag rYYYYMMDD
is the version marker; a re-run on the same tag AND filter scope skips.
Extracts only standard kanji/<hex>.svg files (the -Kaisho/-VtLst/etc. variants
are skipped — they're alternate glyph styles and stroke-order variants of the
same codepoint, not extra kanji), limited to KANJIDIC2 codepoints when
data/raw/ja/kanjidic2.xml exists. Writes kanjivg.meta.json with release tag, publish time, sha256,
filter scope and SVG count — the same provenance-sidecar convention as
scripts/ja/fetch_edrdg.py.

Then packs the stroke paths + number labels of every SVG into
data/processed/ja/strokes.json — the runtime artifact (committed, shipped in the
image; see app.ja.kanji). The SVGs themselves stay local.

Usage:
    python -m scripts.ja.fetch_kanjivg
"""

import hashlib
import io
import json
import logging
import os
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import httpx

from app.config import KANJIVG_DIR, raw_dir
from app.ja.kanji import STROKES_PATH, parse_stroke_svg
from scripts.common.util import no_args_cli, read_json, retry, write_json_atomic, write_text_atomic

# kanjidic2.xml (and the KanjiVG SVGs) are Japanese sources under data/raw/ja/.
RAW_DIR = raw_dir("ja")


log = logging.getLogger(__name__)

RELEASES_API = "https://api.github.com/repos/KanjiVG/kanjivg/releases"
ASSET_SUFFIX = "-all.zip"  # -main is a subset, -stripped drops stroke metadata
MAX_ATTEMPTS, RETRY_DELAY = 3, 5  # seconds x attempt
META_PATH = KANJIVG_DIR / "kanjivg.meta.json"
_HEX_SVG_RE = re.compile(r"^kanji/([0-9a-f]{5,6})\.svg$")


class Release(NamedTuple):
    tag: str          # e.g. r20250816 — the version marker
    published_at: str
    asset_name: str
    url: str


def _github_token() -> str | None:
    """GITHUB_TOKEN from the environment; importing app.config has already
    loaded the project .env into it (without overriding exported values)."""
    return os.environ.get("GITHUB_TOKEN")


def github_headers() -> dict[str, str]:
    """Authenticate with GITHUB_TOKEN when available — unauthenticated API
    calls are limited to 60 req/hr per IP."""
    headers = {"Accept": "application/vnd.github+json"}
    if token := _github_token():
        headers["Authorization"] = f"Bearer {token}"
    return headers


def latest_release() -> Release:
    """Newest stable release carrying an -all.zip asset. The /releases list is
    ordered newest-first; drafts and prereleases are skipped explicitly rather
    than relying on the /latest shortcut."""
    log.info("Fetching KanjiVG releases from GitHub…")

    def fetch() -> list[dict]:
        resp = httpx.get(RELEASES_API, headers=github_headers(), params={"per_page": 20}, timeout=30)
        resp.raise_for_status()
        return resp.json()

    releases = retry(fetch, name="KanjiVG release list", attempts=MAX_ATTEMPTS, delay_s=RETRY_DELAY,
                     retry_on=httpx.HTTPError)
    for rel in releases:
        if rel["draft"] or rel["prerelease"]:
            log.info("  Skipping %s (draft=%s, prerelease=%s)",
                     rel["tag_name"], rel["draft"], rel["prerelease"])
            continue
        for a in rel["assets"]:
            if a["name"].endswith(ASSET_SUFFIX):
                log.info("  Release %s (%s) → %s", rel["tag_name"], rel["published_at"], a["name"])
                return Release(rel["tag_name"], rel["published_at"], a["name"],
                               a["browser_download_url"])
        log.warning("  %s has no %s asset — trying next release", rel["tag_name"], ASSET_SUFFIX)
    raise RuntimeError(f"no stable release with a {ASSET_SUFFIX} asset")


def load_wanted_codepoints() -> set[str] | None:
    """Codepoints to keep, from KANJIDIC2 when present; None means 'all
    standard SVGs' (no filtering)."""
    kd = RAW_DIR / "kanjidic2.xml"
    if not kd.exists():
        log.info("  kanjidic2.xml not found — extracting all standard SVGs")
        return None
    import xml.etree.ElementTree as ET

    # Streamed the same way as build_chunks.iter_elements: clear the root
    # after each <character> or the 15 MB tree is held whole for a set of
    # ~13k five-character strings.
    wanted: set[str] = set()
    events = ET.iterparse(kd, events=("start", "end"))
    _, root = next(events)
    for event, char in events:
        if event == "end" and char.tag == "character":
            if literal := char.findtext("literal"):
                wanted.add(f"{ord(literal):05x}")
            root.clear()
    return wanted


def already_current(tag: str, wanted: set[str] | None) -> bool:
    """Skip when the meta sidecar records this tag, the SAME filter scope
    (all vs. KANJIDIC2-limited), and SVGs are on disk. Filter scope must
    match too, or a run that adds/removes kanjidic2.xml after the first
    download would wrongly skip and leave stale/incomplete SVGs behind."""
    meta = read_json(META_PATH)
    if not isinstance(meta, dict):
        return False
    count = len(list(KANJIVG_DIR.glob("*.svg")))
    same_tag = meta.get("release_tag") == tag
    same_scope = meta.get("filtered") == (wanted is not None)
    if same_tag and same_scope and count:
        log.info("  Skipping KanjiVG (already at %s, %s SVGs)", tag, f"{count:,}")
        return True
    return False


def download_zip(url: str) -> bytes:
    """Download with retry/backoff and a progress line."""

    def attempt() -> bytes:
        log.info("  Downloading %s", url.rsplit("/", 1)[-1])
        buf, done = io.BytesIO(), 0
        with httpx.stream("GET", url, headers=github_headers(), follow_redirects=True, timeout=300) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length", 0))
            total_mb = f" / {total / 2**20:.1f}" if total else ""
            for chunk in r.iter_bytes(chunk_size=1024 * 1024):
                buf.write(chunk)
                done += len(chunk)
                print(f"\r    {done / 2**20:.1f}{total_mb} MB", end="", flush=True)
        print()
        return buf.getvalue()

    return retry(attempt, name="KanjiVG download", attempts=MAX_ATTEMPTS, delay_s=RETRY_DELAY,
                 retry_on=(httpx.HTTPError, OSError))


def extract_svgs(blob: bytes, wanted: set[str] | None) -> int:
    """Verify the zip and extract standard per-codepoint SVGs. Clears any
    previously extracted SVGs first, so a narrowed or widened filter (or a
    changed release) never leaves stale files mixed in with the new set."""
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        if bad := zf.testzip():  # integrity check — same role as `closing` in EDRDG
            raise ValueError(f"corrupt zip — first bad member: {bad}")
        KANJIVG_DIR.mkdir(parents=True, exist_ok=True)
        for stale in KANJIVG_DIR.glob("*.svg"):
            stale.unlink()
        saved = 0
        for m in zf.infolist():
            if (mm := _HEX_SVG_RE.match(m.filename)) and (wanted is None or mm[1] in wanted):
                (KANJIVG_DIR / Path(m.filename).name).write_bytes(zf.read(m))
                saved += 1
    if not saved:
        raise RuntimeError("extracted 0 SVGs — check the member-name filter")
    return saved


def pack_strokes() -> int:
    """data/raw/ja/kanjivg/*.svg → strokes.json ({kanji: {view_box, strokes, numbers}}).
    Sorted keys + compact separators so re-runs on the same release produce a
    byte-identical file (no spurious git churn)."""
    packed = {}
    for svg in KANJIVG_DIR.glob("*.svg"):
        text = svg.read_text(encoding="utf-8")
        packed[chr(int(svg.stem, 16))] = parse_stroke_svg(text[text.find("<svg"):])
    write_text_atomic(STROKES_PATH, json.dumps(packed, ensure_ascii=False, sort_keys=True,
                                               separators=(",", ":")) + "\n")
    log.info("  Packed %s stroke diagrams → %s (%.1f MB)",
             f"{len(packed):,}", STROKES_PATH.name, STROKES_PATH.stat().st_size / 2**20)
    return len(packed)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if not _github_token():
        log.warning("  No GITHUB_TOKEN set — unauthenticated GitHub API calls are limited to 60/hr")

    rel = latest_release()
    wanted = load_wanted_codepoints()
    if already_current(rel.tag, wanted):
        if not STROKES_PATH.exists():  # SVGs predate the packed artifact — backfill it
            pack_strokes()
        return

    blob = download_zip(rel.url)
    saved = extract_svgs(blob, wanted)
    # Pack before stamping the sidecar: the sidecar is what makes the next run
    # skip, so it must only exist once strokes.json matches the new SVGs.
    pack_strokes()

    # Atomic, so a crash mid-write can't leave a corrupt sidecar.
    write_json_atomic(META_PATH, {
        "remote_file": rel.asset_name,
        "release_tag": rel.tag,
        "published_at": rel.published_at,
        "synced_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "sha256": hashlib.sha256(blob).hexdigest(),
        "svg_count": saved,
        "filtered": wanted is not None,
        "licence": "CC BY-SA 3.0 — https://kanjivg.tagaini.net/",
    })
    log.info("  Saved %s SVGs → %s", f"{saved:,}", KANJIVG_DIR)


if __name__ == "__main__":
    no_args_cli(__doc__)
    main()
