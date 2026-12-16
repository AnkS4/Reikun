"""
Usage/event logging behind a small interface.

The API is a stateless instance: by default events go to stdout as one JSON
object per line (`TELEMETRY=stdout`), which the platform's log collection can
pick up. `TELEMETRY=sqlite` keeps the existing SQLite sink
(the second half of this module) for self-hosted setups that persist locally.

Both sinks expose the same surface — search / feedback / kanji_lookup /
explanation — returning the row id when the backend has one, else None. Neither
sink can raise: telemetry decorates the request, it must never fail it (a sink
error is logged as a `telemetry_error` JSON line and treated as unrecorded).

Search events carry the raw query and rewritten query text plus a `rewritten`
flag — with `TELEMETRY=stdout` that text lands in the platform's log store.
Feedback and explanation text stays hash-only (12-hex-char SHA-256 prefixes).
"""

import hashlib
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import cache, wraps
from typing import Protocol

from starlette.requests import HTTPConnection

from app.config import MONITORING_DB, TELEMETRY, TELEMETRY_RETENTION_DAYS

# Cleartext query/rewritten text in stdout lines and SQLite rows — feedback
# and explanation rows are already hash-only. Set QUERY_LOG=hash to make
# search rows carry hashes only (privacy-grade logs); anything else keeps
# today's verbatim default.
_QUERY_LOG_HASH = os.environ.get("QUERY_LOG", "full").strip().lower() == "hash"

# Dedicated logger with its own stdout handler — the root logger's
# "%(levelname)s …" format would corrupt the JSON lines.
_log = logging.getLogger("reikun.telemetry")
if not _log.handlers:
    _log.propagate = False
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _log.addHandler(_handler)
    _log.setLevel(logging.INFO)


def _h(text: str | None) -> str | None:
    """SHA-256 prefix — groups identical inputs for counts without storing them."""
    return None if text is None else hashlib.sha256(text.encode()).hexdigest()[:12]


def _emit(event: str, **fields) -> None:
    _log.info(json.dumps({"event": event, "ts": datetime.now(UTC).isoformat(timespec="seconds"),
                          **fields}, ensure_ascii=False))


def _never_raises(fn):
    """Sink failures must never break the request they observe: SQLite that
    can't be written (read-only disk, locked db) is an annotation gone missing,
    not a 500 — the decorated method logs one JSON warning line (scraper-safe,
    like every line of this logger) and returns None, the same shape as a sink
    with no row ids. The stdout sink additionally can't raise: the logging
    framework swallows handler errors, so only the SQLite delegations need it."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            _log.warning(json.dumps(
                {"event": "telemetry_error", "method": fn.__name__, "error": str(exc)}, ensure_ascii=False))
            return None
    return wrapper


class Telemetry(Protocol):
    def search(self, query: str, *, rewritten_query: str, rewrite_method: str, mode: str,
               num_results: int, result_count: int, top_result: str | None, latency_ms: int,
               cached: bool = False, route: str | None = None,
               embed_ms: int | None = None, retrieve_ms: int | None = None) -> int | None: ...
    def feedback(self, kind: str, ref_id: int | None, rating: int, query: str | None = None) -> int | None: ...
    def kanji_lookup(self, kanji: str, source: str = "api") -> int | None: ...
    def explanation(self, sentence: str, jlpt_level: str, *, model: str, latency_ms: int,
                    ok: bool) -> int | None: ...


class _StdoutTelemetry:
    """One JSON line per event on stdout — the stateless default. No ids."""

    def search(self, query: str, *, rewritten_query: str, rewrite_method: str, mode: str,
               num_results: int, result_count: int, top_result: str | None, latency_ms: int,
               cached: bool = False, route: str | None = None,
               embed_ms: int | None = None, retrieve_ms: int | None = None) -> None:
        q_clear = "" if _QUERY_LOG_HASH else query
        rw_clear = "" if _QUERY_LOG_HASH else rewritten_query
        _emit("search", query=q_clear, rewritten_query=rw_clear,
              rewritten=query != rewritten_query, query_hash=_h(query),
              rewritten_query_hash=_h(rewritten_query),
              rewrite_method=rewrite_method, mode=mode, num_results=num_results,
              result_count=result_count, top_result=top_result, latency_ms=latency_ms,
              cached=cached, route=route, embed_ms=embed_ms, retrieve_ms=retrieve_ms)

    def feedback(self, kind: str, ref_id: int | None, rating: int, query: str | None = None) -> None:
        _emit("feedback", kind=kind, ref_id=ref_id, rating=rating, query_hash=_h(query))

    def kanji_lookup(self, kanji: str, source: str = "api") -> None:
        _emit("kanji_lookup", kanji=kanji, source=source)

    def explanation(self, sentence: str, jlpt_level: str, *, model: str, latency_ms: int,
                    ok: bool) -> None:
        _emit("explanation", sentence_hash=_h(sentence), jlpt_level=jlpt_level, model=model,
              latency_ms=latency_ms, ok=ok)


# ── SQLite sink (TELEMETRY=sqlite) ──────────────────────────────────────────
# Lightweight usage + feedback logging to a local SQLite database.
#
#   searches      one row per search request (raw query text + hash, mode, latency, …)
#   feedback      thumbs up/down (+1 / -1) tied to a search or an explanation
#   kanji_lookups one row per kanji detail view
#   explanations  one row per grammar-explanation request (JLPT level, latency)
#
# Search queries are stored raw (query / rewritten_query) alongside their
# 12-hex-char SHA-256 prefixes (text left empty with QUERY_LOG=hash);
# feedback and explanation text stays hash-only. Rows older than
# TELEMETRY_RETENTION_DAYS (default 0 = keep forever) are purged once when the
# sink initialises, then daily on a daemon thread. SQLite in WAL mode is
# plenty for a single-instance deployment.

_SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    query TEXT,                  -- raw user-entered query text
    rewritten_query TEXT,        -- raw post-rewrite query text
    rewritten INTEGER,           -- 1 when the rewrite changed the query
    query_hash TEXT NOT NULL,    -- _h() of the raw query
    rewritten_query_hash TEXT,
    rewrite_method TEXT,
    mode TEXT,
    num_results INTEGER,
    result_count INTEGER,
    top_result TEXT,
    latency_ms INTEGER,
    cached INTEGER,              -- 1 when served from the in-process result cache
    route TEXT,                  -- resolved plan in auto mode: ja | en_word | en_sentence
    embed_ms INTEGER,            -- dense+sparse embedding time
    retrieve_ms INTEGER          -- Qdrant query time
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,          -- 'search' | 'explanation'
    ref_id INTEGER,              -- searches.id or explanations.id
    rating INTEGER NOT NULL,     -- +1 thumbs up, -1 thumbs down
    query_hash TEXT
);
CREATE TABLE IF NOT EXISTS kanji_lookups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kanji TEXT NOT NULL,
    source TEXT                  -- 'search' | 'api' | 'lite' (older rows: 'pill', 'dialog')
);
CREATE TABLE IF NOT EXISTS explanations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    sentence_hash TEXT NOT NULL, -- _h() of the explained sentence
    jlpt_level TEXT NOT NULL,
    model TEXT,
    latency_ms INTEGER,
    ok INTEGER
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


_init_lock = threading.Lock()
_initialised = False


@contextmanager
def _conn() -> Generator[sqlite3.Connection]:
    global _initialised
    # mkdir + WAL + CREATE TABLE IF NOT EXISTS are idempotent, so they run
    # once per process rather than in every request's write path. The
    # journal mode is persistent in the database file. The lock guards
    # concurrent first-writers — uvicorn serves plain-def endpoints on a
    # threadpool, so two simultaneous first requests could otherwise race
    # _migrate(): both ALTER TABLE, one dies on 'duplicate column name'.
    if not _initialised:
        MONITORING_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(MONITORING_DB, timeout=5)
    try:
        if not _initialised:
            with _init_lock:
                if not _initialised:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_SCHEMA)
                    _migrate(conn)
                    _initialised = True
                    # Retention starts with the first write of the process:
                    # expire the backlog once, then keep a daily schedule.
                    # Uses this connection — opening a second one here would
                    # collide with this transaction's write lock.
                    _purge_on(conn, TELEMETRY_RETENTION_DAYS)
                    _start_purge_scheduler()
        yield conn
        conn.commit()
    finally:
        conn.close()


# Columns added after a table's first release: CREATE TABLE IF NOT EXISTS
# leaves an existing database untouched, so they're bolted on here.
_ADDED_COLUMNS = {
    "searches": {"cached": "INTEGER", "route": "TEXT",
                 "embed_ms": "INTEGER", "retrieve_ms": "INTEGER",
                 "query": "TEXT", "rewritten_query": "TEXT", "rewritten": "INTEGER"},
}

# Columns renamed when a hash-only schema replaced raw text. The rename is
# done before _ADDED_COLUMNS so a DB from that era gets its raw columns back;
# existing rows keep the new hash but cannot recover the discarded raw text.
_RENAMED_COLUMNS = {
    "searches": {"query": "query_hash", "rewritten_query": "rewritten_query_hash"},
    "feedback": {"query": "query_hash"},
    "explanations": {"sentence": "sentence_hash"},
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, cols in _RENAMED_COLUMNS.items():
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for old, new in cols.items():
            if old in have and new not in have:
                conn.execute(f"ALTER TABLE {table} RENAME COLUMN {old} TO {new}")
                for rid, raw in conn.execute(f"SELECT id, {new} FROM {table}"):
                    conn.execute(f"UPDATE {table} SET {new} = ? WHERE id = ?", (_h(raw), rid))
    # Runs after the renames so the raw search columns are re-added even when
    # an old DB still had the pre-hash `query`/`rewritten_query` pair.
    for table, cols in _ADDED_COLUMNS.items():
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, sql_type in cols.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")


def _insert(table: str, **values) -> int:
    cols = ", ".join(values)
    marks = ", ".join("?" * len(values))
    with _conn() as conn:
        cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values()))
        assert cur.lastrowid is not None  # always set after a single-row INSERT
        return cur.lastrowid


# ── Retention ────────────────────────────────────────────────────────────────

def purge_expired(days: int | None = None) -> int:
    """Delete rows older than `days` (default: the TELEMETRY_RETENTION_DAYS
    config) from every event table. The `ts` values are ISO-8601 UTC strings
    written by `_now()`, so a lexicographic comparison against the cutoff is
    exact. Returns the number of rows removed; 0 days is "keep forever"."""
    keep = TELEMETRY_RETENTION_DAYS if days is None else days
    with _conn() as conn:
        return _purge_on(conn, keep)


def _purge_on(conn: sqlite3.Connection, days: int) -> int:
    if days <= 0:
        return 0
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    removed = 0
    for table in ("searches", "feedback", "kanji_lookups", "explanations"):
        cur = conn.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff,))
        removed += cur.rowcount
    return removed


def _purge_loop() -> None:
    while True:
        time.sleep(24 * 3600)  # once a day is plenty for log pruning
        try:
            purge_expired()
        except Exception as exc:  # a locked or read-only DB must not end the schedule
            _log.warning(json.dumps({"event": "telemetry_error", "method": "purge_expired",
                                     "error": str(exc)}, ensure_ascii=False))


_purge_thread: threading.Thread | None = None


def _start_purge_scheduler() -> None:
    """One daemon reaper per process, started from the sink's first write."""
    global _purge_thread
    if _purge_thread is None or not _purge_thread.is_alive():
        _purge_thread = threading.Thread(target=_purge_loop, name="telemetry-purge", daemon=True)
        _purge_thread.start()


# ── Writers ──────────────────────────────────────────────────────────────────

def log_search(
    query: str, *, rewritten_query: str, rewrite_method: str, mode: str,
    num_results: int, result_count: int, top_result: str | None, latency_ms: int,
    cached: bool = False, route: str | None = None,
    embed_ms: int | None = None, retrieve_ms: int | None = None, store_text: bool = True,
) -> int:
    """`store_text=False` (QUERY_LOG=hash) keeps only the hashes, like the stdout sink."""
    return _insert(
        "searches", ts=_now(), query=query if store_text else "",
        rewritten_query=rewritten_query if store_text else "",
        rewritten=int(query != rewritten_query),
        query_hash=_h(query), rewritten_query_hash=_h(rewritten_query),
        rewrite_method=rewrite_method, mode=mode, num_results=num_results, result_count=result_count,
        top_result=top_result, latency_ms=latency_ms, cached=int(cached), route=route,
        embed_ms=embed_ms, retrieve_ms=retrieve_ms,
    )


def log_feedback(kind: str, ref_id: int | None, rating: int, query: str | None = None) -> int:
    return _insert("feedback", ts=_now(), kind=kind, ref_id=ref_id, rating=rating, query_hash=_h(query))


def log_kanji_lookup(kanji: str, source: str) -> int:
    return _insert("kanji_lookups", ts=_now(), kanji=kanji, source=source)


def log_explanation(sentence: str, jlpt_level: str, *, model: str, latency_ms: int, ok: bool) -> int:
    return _insert(
        "explanations", ts=_now(), sentence_hash=_h(sentence), jlpt_level=jlpt_level, model=model,
        latency_ms=latency_ms, ok=int(ok),
    )


class _SqliteTelemetry:
    """The SQLite sink: the writers above, wrapped so a write error is logged, not raised."""

    @_never_raises
    def search(self, query: str, *, rewritten_query: str, rewrite_method: str, mode: str,
               num_results: int, result_count: int, top_result: str | None, latency_ms: int,
               cached: bool = False, route: str | None = None,
               embed_ms: int | None = None, retrieve_ms: int | None = None) -> int:
        return log_search(query, rewritten_query=rewritten_query, rewrite_method=rewrite_method,
                          mode=mode, num_results=num_results, result_count=result_count,
                          top_result=top_result, latency_ms=latency_ms, cached=cached,
                          route=route, embed_ms=embed_ms, retrieve_ms=retrieve_ms,
                          store_text=not _QUERY_LOG_HASH)

    @_never_raises
    def feedback(self, kind: str, ref_id: int | None, rating: int, query: str | None = None) -> int:
        return log_feedback(kind, ref_id, rating, query)

    @_never_raises
    def kanji_lookup(self, kanji: str, source: str = "api") -> int:
        return log_kanji_lookup(kanji, source=source)

    @_never_raises
    def explanation(self, sentence: str, jlpt_level: str, *, model: str, latency_ms: int,
                    ok: bool) -> int:
        return log_explanation(sentence, jlpt_level, model=model, latency_ms=latency_ms, ok=ok)


_SINKS = {"stdout": _StdoutTelemetry, "sqlite": _SqliteTelemetry}


# Request-state key app.api's HEAD-as-GET middleware sets on the replayed GET.
HEAD_REQUEST = "head_request"


def is_head_request(request: HTTPConnection) -> bool:
    """True for a HEAD answered by running the GET route (uptime monitors,
    link previews). Its body is dropped, so it is not a search a person made:
    call sites skip telemetry for it. Read from the scope so no State object
    is created just to ask."""
    return bool(request.scope.get("state", {}).get(HEAD_REQUEST))


def record_search(resp, query: str, num_results: int) -> int | None:
    """Record one served search (either pack's SearchResponse) and return its
    row id when the sink has one. The meta keys are the pipeline's own; the
    Spanish pack leaves route and timings unset."""
    from app.ja.retrieval import MAX_QUERY_CHARS  # lazy: telemetry stays importable without the retrieval stack
    top = resp.results[0] if resp.results else {}
    meta = resp.meta
    # Oversized input is rejected upstream (meta.too_long) but still logged:
    # keep the event, cap the stored text so pasted prose never lands in the log.
    query = query[:MAX_QUERY_CHARS]
    return telemetry().search(
        query, rewritten_query=resp.rewrite.query[:MAX_QUERY_CHARS], rewrite_method=resp.rewrite.method, mode=resp.mode,
        num_results=num_results, result_count=len(resp.results),
        top_result=top.get("kanji_form") or top.get("reading"), latency_ms=resp.latency_ms,
        cached=bool(meta.get("cached")), route=meta.get("route"),
        embed_ms=meta.get("embed_ms"), retrieve_ms=meta.get("retrieve_ms"),
    )


@cache
def telemetry() -> Telemetry:
    """Process-wide sink selected by the TELEMETRY env var (default stdout)."""
    try:
        return _SINKS[TELEMETRY]()
    except KeyError:
        raise ValueError(f"TELEMETRY={TELEMETRY!r} invalid; expected one of {sorted(_SINKS)}") from None
