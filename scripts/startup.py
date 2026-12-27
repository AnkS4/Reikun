#!/usr/bin/env python3
"""Docker entrypoint + ingestion pipeline.

The serving container only serves: uvicorn runs app.api:app. Ingestion is a
separate job/command (the flags below), not part of every boot.

Pipeline: wait for Qdrant → decide what work is needed → (download → build →)
ingest → launch the API. Each data stage wraps an existing script's entry
point, so every step stays independently runnable for debugging:
    uv run python -m scripts.ja.fetch_edrdg      # JMdict NG + KANJIDIC2 XML
    uv run python -m scripts.ja.fetch_kanjivg    # KanjiVG stroke-order SVGs
    uv run python -m scripts.ja.build_chunks
    uv run python -m scripts.common.ingest

Plain Python, no orchestrator: a four-step linear pipeline doesn't need one,
and on memory-tight hosts a workflow engine's ~150-350
MB overhead plus a cloud dependency is the difference between fitting and
timing out.

Usage:
    reikun                                 # console script (container CMD): serve the API
    python -m scripts.startup              # boot the API (ingestion is opt-in)
    python -m scripts.startup --ingest     # run the pipeline, then serve (env: INGEST_VIA_DOCKER=1)
    python -m scripts.startup --ingest-only  # run the pipeline, don't launch the API
"""

import argparse
import logging
import os
import sys
import time
from datetime import UTC, datetime
from functools import partial

from qdrant_client import QdrantClient

from app.config import CHUNKS_SCHEMA, COLLECTION, QDRANT_API_KEY, QDRANT_URL, proc_dir, qdrant_client
from scripts.common import ingest
from scripts.common.util import read_json, retry, write_json_atomic
from scripts.ja import fetch_edrdg, fetch_kanjivg

log = logging.getLogger(__name__)

# The Japanese pipeline's outputs and sidecars (chunks.json, *.meta.json,
# kanji_table.json) live in the per-language directory.
JA_PROC = proc_dir("ja")


def wait_for_qdrant(retries: int = 30, delay_s: float = 2.0) -> None:
    """Fail until Qdrant answers — retries give the container time to boot.

    Uses a throwaway short-timeout client: the shared `qdrant_client()` is
    cached per process, and ingest needs its full timeout for bulk uploads."""
    probe = QdrantClient(url=QDRANT_URL, api_key=QDRANT_API_KEY, timeout=2)
    for attempt in range(1, retries + 1):
        try:
            probe.get_collections()
            return
        except Exception as exc:
            if attempt == retries:
                raise
            log.info("Waiting for Qdrant (%d/%d): %s", attempt, retries, exc)
            time.sleep(delay_s)


def check_state() -> str:
    """'full' (no processed data), 'ingest' (current chunks, empty collection),
    'build' (populated but a runtime artifact is missing), or 'ready'.

    Qdrant is checked first: on hosts with ephemeral disks (e.g. Render) the
    container filesystem is wiped on each deploy, but a populated collection in
    Qdrant Cloud means ingestion can be skipped entirely. The app only needs
    kanji_table.json at runtime; it is baked into the image from the repo.
    """
    count = _collection_count()
    if count:
        # Prefer ingest.meta.json's stamped post-run count — an intentional
        # --common/--limit subset is legitimately smaller than the corpus, so
        # comparing against chunks.meta.json's full entries would misfire on
        # every boot. The chunks sidecar is the fallback for collections that
        # predate the stamp.
        expected = (_meta_json("ingest.meta.json") or {}).get("points") \
            or (_meta_json("chunks.meta.json") or {}).get("entries")
        if expected and count < expected:
            # A mid-upload crash leaves a partial collection that would serve
            # silently truncated results. Warn-only rather than self-heal:
            # we can't distinguish a crash from a deliberately small scope.
            log.warning("Collection looks partial — %s points < %s entries; "
                        "`python -m scripts.common.ingest --force` rebuilds it.", f"{count:,}", f"{expected:,}")
        return "ready" if (JA_PROC / "kanji_table.json").exists() else "build"
    return "ingest" if _chunks_current() else "full"


def _collection_count(attempts: int = 3, delay_s: float = 5) -> int:
    """Live point count — 0 only when the collection is missing or genuinely
    empty. A Qdrant error is retried, then re-raised: reading a transient
    failure as "empty" would send the pipeline into ingest.run(), which drops
    and recreates a populated production collection."""
    def probe() -> int:
        client = qdrant_client()
        return client.count(COLLECTION).count if client.collection_exists(COLLECTION) else 0
    return retry(probe, attempts=attempts, delay_s=delay_s, name="check-state: Qdrant count")


def _meta_json(name: str) -> dict | None:
    """A data/processed/ja/*.meta.json sidecar — absent on pre-stamping builds,
    unparseable on a truncated write."""
    meta = read_json(JA_PROC / name)
    return meta if isinstance(meta, dict) else None


def _chunks_current() -> bool:
    """chunks.json exists AND its sidecar says the current schema wrote it.

    Existence alone is not enough — a pre-v2 file crash-looped ingest on
    KeyError ('gloss_keys'), restarting until restart: on-failure gave up
    Missing/unparseable sidecar → rebuild instead."""
    meta = _meta_json("chunks.meta.json")
    return ingest.CHUNKS_PATH.exists() and meta is not None and meta.get("schema") == CHUNKS_SCHEMA


# Persisted so a run of soft-failed refreshes is inspectable (and could feed a
# dashboard tile) — WARNING logs alone get missed over time.
REFRESH_STATUS = JA_PROC / "refresh_status.json"


def _refresh_status(outcome: str, detail: str = "") -> None:
    try:
        write_json_atomic(REFRESH_STATUS, {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "outcome": outcome, "detail": detail,
        })
    except OSError:
        pass


def _scoped_update() -> partial | None:
    """The refresh's ingest.run(update=True) call, limited to the scope the
    collection was built with. A full-corpus update on a --common/--limit
    collection would silently grow it to the whole corpus, so a "subset"
    stamp re-applies its recorded parameters; a subset stamp from before
    the parameters were recorded can't be reproduced → None (skip)."""
    meta = _meta_json("ingest.meta.json") or {}
    if meta.get("scope") != "subset":
        return partial(ingest.run, update=True)
    if "common_only" not in meta and "limit" not in meta:
        log.info("Refresh update skipped — the collection is a --common/--limit subset whose "
                 "parameters ingest.meta.json doesn't record; re-run that ingest with --update by hand.")
        return None
    log.info("Refresh update limited to the collection's subset scope (common=%s, limit=%s).",
             meta.get("common_only", False), meta.get("limit"))
    return partial(ingest.run, update=True, common_only=bool(meta.get("common_only")), limit=meta.get("limit"),
                   freq_band_max=meta.get("freq_band_max", ingest.FREQ_BAND_MAX))


def _refresh_in_place() -> None:
    """Top-up path for a populated collection: rsync refreshes the EDRDG XML
    (delta — near-instant when unchanged), and only an upstream change
    rebuilds chunks and upserts the new entry ids. Soft-fails throughout:
    a host without rsync (or without the ingest dependency group) just logs
    and keeps serving what it already has."""
    previous = read_json(REFRESH_STATUS)
    owed = isinstance(previous, dict) and previous.get("outcome") in ("failed", "pending")
    try:
        fetch_edrdg.check_rsync_available()
    except RuntimeError as exc:
        log.info("Refresh skipped — %s", exc)
        if not owed:  # keep the record of an update still to be applied
            _refresh_status("skipped", str(exc))
        return
    try:
        changed = fetch_edrdg.main()  # rsync retries each file itself
    except Exception as exc:
        log.warning("EDRDG refresh failed (%s) — serving existing data.", exc)
        _refresh_status("failed", str(exc))
        return
    # The fetch records the new upstream version before the update runs, so a
    # refresh that failed or was killed after it would otherwise read "unchanged"
    # on every later boot and never reach the collection: retry until it succeeds.
    if not changed and not owed:
        log.info("Upstream unchanged — collection already current.")
        _refresh_status("unchanged")
        return
    _refresh_status("pending")
    try:
        from scripts.ja import build_chunks  # wordfreq/Sudachi are ingest-group deps
        if not build_chunks.outputs_current():
            build_chunks.main()
        update = _scoped_update()
        if update is None:
            _refresh_status("skipped", "subset collection without recorded scope parameters")
            return
        retry(update, attempts=2, delay_s=60, backoff=False, name="ingest-update")
    except Exception as exc:
        log.warning("Refresh update failed (%s) — serving existing data.", exc)
        _refresh_status("failed", str(exc))
        return
    _refresh_status("updated")


def ingest_pipeline() -> None:
    wait_for_qdrant()
    state = check_state()
    if state == "ready":
        _refresh_in_place()
        return
    if state == "build":
        # Populated collection but a runtime artifact (kanji_table.json) is
        # missing — rebuild just the outputs; the collection is healthy, so
        # never run an ingest against it. A wiped ephemeral disk takes
        # data/raw/ too — re-fetch it first so this path self-heals instead
        # of degrading until the next full ingest.
        try:
            from scripts.ja import build_chunks
            missing = [x for x in (build_chunks.JMDICT_XML, build_chunks.KANJIDIC_XML)
                       if not (build_chunks.RAW_DIR / x).exists()]
            if missing:
                log.info("Raw XML missing (%s) — re-fetching from EDRDG …", ", ".join(missing))
                try:
                    fetch_edrdg.main()
                except Exception as exc:
                    log.warning("EDRDG re-fetch failed (%s)", exc)
            build_chunks.main()
        except Exception as exc:
            log.warning("Couldn't rebuild runtime artifacts (%s) — serving anyway; kanji lookups will fail.", exc)
        return
    if state == "full":
        # build_chunks needs wordfreq/Sudachi from the ingest dependency
        # group (the Docker image installs it; a bare `uv sync` does not).
        from scripts.ja import build_chunks

        # Both downloads retry their own network calls; the build is a
        # deterministic local parse, so retrying it wouldn't help.
        fetch_edrdg.main()
        try:
            # Optional here: strokes.json (the runtime artifact) is committed,
            # so a GitHub API/download failure must not abort the ingest.
            fetch_kanjivg.main()
        except Exception as exc:
            log.warning("KanjiVG fetch failed (%s) — keeping the committed strokes.json.", exc)
        build_chunks.main()
    # ingest drops and recreates the collection on every run, so it's safe to
    # retry. force=True: check_state() just verified the collection is missing
    # or empty, which is the only case ingest's non-empty guard protects.
    retry(partial(ingest.run, force=True), attempts=2, delay_s=60, backoff=False, name="ingest-qdrant")


def _env_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--ingest", action="store_true",
        help="check/populate Qdrant before launching (env: INGEST_VIA_DOCKER=1)",
    )
    parser.add_argument("--ingest-only", action="store_true", help="run the pipeline, don't launch the API")
    args = parser.parse_args()

    log.info("Starting Reikun …")

    if args.ingest or args.ingest_only or _env_truthy(os.getenv("INGEST_VIA_DOCKER")):
        try:
            ingest_pipeline()
        except Exception:
            log.exception("Ingestion pipeline failed")
            sys.exit(1)
    else:
        log.info("Ingestion off (set INGEST_VIA_DOCKER=1 or --ingest to enable) — booting straight to the app.")

    if args.ingest_only:
        return

    port = os.getenv("PORT", "8000")
    log.info("Launching the API (uvicorn app.api:app) on 0.0.0.0:%s …", port)
    # exec, don't spawn: uvicorn replaces this process (PID 1 in Docker), so
    # `docker stop`'s SIGTERM reaches it directly and it shuts down cleanly
    # instead of being orphaned until the SIGKILL timeout.
    # One worker: embedding/Sudachi are per-process — N workers would load N
    # copies of the models. FastAPI runs the plain-def endpoints on its
    # threadpool, so a single process still serves concurrent requests; the
    # platform scales by adding instances.
    os.execvp("uvicorn", [
        "uvicorn", "app.api:app",
        "--host", "0.0.0.0",
        "--port", port,
        # Open SSE streams would otherwise hold SIGTERM until Cloud Run's
        # SIGKILL (10 s); drop them after 8 s.
        "--timeout-graceful-shutdown", "8",
    ])


if __name__ == "__main__":
    main()
