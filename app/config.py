"""
Central configuration shared by the app, scripts and eval tooling.

All values can be overridden through environment variables (or a `.env` file
at the project root). Defaults match docker-compose.yml.
"""

import logging
import os
import threading
import tomllib
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import cache, wraps
from pathlib import Path

import httpx
from dotenv import find_dotenv, load_dotenv
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException

from app.common.llm import PROVIDERS

load_dotenv(find_dotenv(usecwd=True))


def _env(name: str, default: str) -> str:
    """os.getenv with whitespace stripped, so a stray space in .env doesn't
    silently break equality checks (e.g. QUERY_REWRITE=heuristic )."""
    return os.getenv(name, default).strip()


def _env_int(name: str, default: int) -> int:
    """Integer-valued env override with a named error message — a bare
    `int(_env(...))` at import time dies with an unattributed ValueError."""
    raw = _env(name, str(default))
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name}={raw!r} invalid; expected an integer") from None


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
PROC_DIR = DATA_DIR / "processed"
MODELS_DIR = Path(_env("MODELS_DIR", str(ROOT / "models" / "fastembed")))
MONITORING_DB = Path(_env("MONITORING_DB", str(DATA_DIR / "monitoring" / "reikun.db")))


def raw_dir(lang: str = "ja") -> Path:
    """Per-language raw downloads: data/raw/<lang>/ (e.g. the EDRDG XMLs under
    ja/, the Wiktionary Content File Exports and Tatoeba exports under es/)."""
    return RAW_DIR / lang


def proc_dir(lang: str = "ja") -> Path:
    """Per-language processed artifacts: data/processed/<lang>/ (chunks.json,
    the kanji/hanzi table, the headword index, …) — the files the Docker image
    COPYs and the ingest consumes."""
    return PROC_DIR / lang


# KanjiVG stroke-order SVGs — a Japanese-only source dataset.
KANJIVG_DIR = raw_dir("ja") / "kanjivg"

# Origin of the full JavaScript UI, used only by the Lite UI's variant-switch
# link — in development the SPA (web) and API (lite) run on separate ports.
# Empty string hides the switch (e.g. Lite-only deployments); docker-compose
# sets it to the web service's published loopback port.
WEB_BASE_URL = _env("WEB_BASE_URL", "")

# Release version, read from pyproject.toml so the FastAPI schema (and the
# generated docs/api/openapi.json) can't drift from the package metadata.
# A non-editable (wheel) install ships no pyproject.toml, so fall back to the
# installed distribution metadata rather than failing at import.
def _read_version() -> str:
    pyproject = ROOT / "pyproject.toml"
    if pyproject.is_file():
        return tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("reikun")
    except PackageNotFoundError:  # source tree without metadata at all
        return "0.0.0"


APP_VERSION = _read_version()

# Ensure directories we write to actually exist (first-run safety). Best
# effort: serving reads none of them at import, and a bind mount Docker
# created root-owned (./data/raw on a fresh Linux clone) must not crash-loop
# the non-root container — the writer that needs a directory fails there.
for _dir in (RAW_DIR, PROC_DIR, raw_dir("ja"), proc_dir("ja"), KANJIVG_DIR,
             MODELS_DIR, MONITORING_DB.parent):
    try:
        _dir.mkdir(parents=True, exist_ok=True)
    except OSError as _exc:
        logging.getLogger(__name__).warning("Can't create %s (%s) — continuing without it", _dir, _exc)

# Schema stamp for data/processed/<lang>/chunks.json — build_chunks writes it into
# chunks.meta.json and startup's check_state() refuses to ingest files that
# lack it, so a stale pre-v2 chunks.json can't crash-loop ingest on missing
# keys. Bump when the chunk payload shape changes.
# v4: added head_gloss_keys (first gloss of the first sense) for HEAD_BONUS.
CHUNKS_SCHEMA = 4

# ── Qdrant ───────────────────────────────────────────────────────────────────
# QDRANT_URL wins (e.g. a Qdrant Cloud endpoint); otherwise host/port are used.
QDRANT_URL = os.getenv("QDRANT_URL") or (
    f"http://{os.getenv('QDRANT_HOST', 'localhost')}:{os.getenv('QDRANT_PORT', '6333')}"
)
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY") or None
COLLECTION = os.getenv("QDRANT_COLLECTION", "jmdict_chunks")

# Cloud inference: when set, Qdrant Cloud handles embedding (dense + sparse) via
# models.Document, removing FastEmbed/ONNX from the container. Requires QDRANT_URL
# (Cloud) and the free tier's request budget (1 fused call per /search).
QDRANT_CLOUD_INFERENCE = _env("QDRANT_CLOUD_INFERENCE", "false").lower() == "true"

# ── Models ───────────────────────────────────────────────────────────────────
# all-MiniLM-L6-v2 beat bge-small-en-v1.5 and snowflake-arctic-embed-xs on the
# gold set (eval/embed_model_bench.py writes eval/results/; the recorded run is
# the curated copy eval/reports/embed_model_bench.json):
# both alternatives are English-only tuned and score ~0 on Japanese-typed
# queries, while this corpus mixes English glosses with Japanese kanji/kana.
EMBED_MODEL = os.getenv("EMBED_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
SPARSE_MODEL = os.getenv("SPARSE_MODEL", "Qdrant/bm25")

# Grammar / rewrite LLM — OpenAI-compatible providers (see app/common/llm.py).
# Switch with LLM_PROVIDER=nebius|groq|gemini|cohere; set the matching *_API_KEY.
_VALID_LLM_PROVIDERS = frozenset(PROVIDERS)
LLM_PROVIDER = _env("LLM_PROVIDER", "nebius").lower()
if LLM_PROVIDER not in _VALID_LLM_PROVIDERS:
    raise ValueError(
        f"LLM_PROVIDER={LLM_PROVIDER!r} invalid; expected one of {sorted(_VALID_LLM_PROVIDERS)}"
    )

GROQ_API_KEY = os.getenv("GROQ_API_KEY") or None
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY") or None
COHERE_API_KEY = os.getenv("COHERE_API_KEY") or None
NEBIUS_API_KEY = os.getenv("NEBIUS_API_KEY") or None

_prov = PROVIDERS[LLM_PROVIDER]
# Env overrides win; otherwise use the active provider's defaults so flipping
# LLM_PROVIDER alone does not leave another provider's model id in place.
LLM_MODEL = (os.getenv("LLM_MODEL") or _prov.default_model).strip()
LLM_MODEL_FALLBACK = (os.getenv("LLM_MODEL_FALLBACK") or _prov.default_fallback).strip()

# Key required by the active provider (None if unset: app.common.llm.client()
# then refuses, which the explain routes answer with a 502).
LLM_API_KEY = {
    "groq": GROQ_API_KEY,
    "gemini": GEMINI_API_KEY,
    "cohere": COHERE_API_KEY,
    "nebius": NEBIUS_API_KEY,
}[LLM_PROVIDER]

# Default "heuristic": free regex normalisation only. "auto" additionally
# spends one LLM call on long English sentence-like queries (best MRR in
# eval/reports/retrieval_eval.md, but costs trial-tier tokens per query).
_VALID_QUERY_REWRITE = {"auto", "heuristic", "off"}
QUERY_REWRITE = _env("QUERY_REWRITE", "heuristic").lower()
if QUERY_REWRITE not in _VALID_QUERY_REWRITE:
    raise ValueError(
        f"QUERY_REWRITE={QUERY_REWRITE!r} invalid; expected one of {sorted(_VALID_QUERY_REWRITE)}"
    )
if QUERY_REWRITE == "auto" and not LLM_API_KEY:
    raise ValueError(
        f"QUERY_REWRITE=auto requires {_prov.api_key_env} "
        f"(LLM_PROVIDER={LLM_PROVIDER})"
    )

DENSE_VECTOR = "dense"
SPARSE_VECTOR = "bm25"

# ── Serving ──────────────────────────────────────────────────────────────────
# Usage/event telemetry sink: "stdout" (one JSON line per event — the
# stateless-instance default) or "sqlite" (the monitoring DB in app/common/telemetry.py).
# Checked at import, like LLM_PROVIDER: a typo would otherwise fail every
# request that records an event.
TELEMETRY = _env("TELEMETRY", "stdout").lower()
if TELEMETRY not in {"stdout", "sqlite"}:
    raise ValueError(f"TELEMETRY={TELEMETRY!r} invalid; expected 'sqlite' or 'stdout'")

# Rows older than this many days are purged from the SQLite monitoring DB
# (purged at sink init and then once a day). The stdout sink keeps nothing
# locally — server-log retention is the platform's (Cloud Logging's default
# is 30 days). Default 0 keeps rows forever: dictionary queries and hashed
# feedback are low-sensitivity data, and the knob exists for operators who
# want an automatic window.
TELEMETRY_RETENTION_DAYS = _env_int("TELEMETRY_RETENTION_DAYS", 0)

# Comma-separated allowed origins for CORS (the standalone API serves a
# different-origin frontend). "*" is the permissive dev default; deployment
# pins it to the site origin.
CORS_ORIGINS = _env("CORS_ORIGINS", "*")


# Per-request HTTP budget for the shared client. The app is the only user: a
# read that cannot finish in this window is better failed than left holding a
# Cloud Run request (and a concurrency slot) for half a minute. Bulk writers
# (ingest) build their own client with QDRANT_INGEST_TIMEOUT.
QDRANT_TIMEOUT = _env_int("QDRANT_TIMEOUT", 10)
# Write-side budget for ingestion/backfills — uploads and index builds are
# legitimately slow, so they must not inherit the request-path timeout.
QDRANT_INGEST_TIMEOUT = _env_int("QDRANT_INGEST_TIMEOUT", 120)

# ── Qdrant concurrency ───────────────────────────────────────────────────────
# Cloud Run caps in-flight requests per instance (--concurrency), but those
# requests all share one 0.5 vCPU Qdrant process across both editions. Cap the
# number of Qdrant operations this process runs at once so a burst queues here
# (cheaply, with a short timeout) instead of stacking threads on the database.
# 0 disables the cap.
QDRANT_MAX_CONCURRENCY = _env_int("QDRANT_MAX_CONCURRENCY", 8)
# How long a request waits for a free slot before failing fast.
QDRANT_QUEUE_TIMEOUT = _env_int("QDRANT_QUEUE_TIMEOUT", 5)


class QdrantBusy(RuntimeError):
    """The process-wide Qdrant concurrency budget stayed full past the queue
    timeout. Callers translate this into a retryable 503, not a 500."""


_UNREACHABLE = (httpx.TransportError, ConnectionError, TimeoutError)


def is_unreachable(exc: BaseException) -> bool:
    """A transport failure, bare or as qdrant-client wraps it. The client's
    ResponseHandlingException also wraps response *parsing* errors (a pydantic
    ValidationError on a schema/version mismatch) — that is a bug to log in
    full, not a retryable outage, so only its transport `source` counts."""
    if isinstance(exc, ResponseHandlingException):
        return isinstance(exc.source, _UNREACHABLE)
    return isinstance(exc, _UNREACHABLE)


_qdrant_slots = threading.BoundedSemaphore(max(1, QDRANT_MAX_CONCURRENCY))


@contextmanager
def qdrant_slot() -> Generator[None]:
    """Hold one of QDRANT_MAX_CONCURRENCY Qdrant slots for the duration of the
    block. The slot is taken for a whole retrieval pipeline, not a single HTTP
    call: an uncached search issues several queries back-to-back, and letting
    eight pipelines each interleave three queries would still put 24 calls on
    the database."""
    if QDRANT_MAX_CONCURRENCY <= 0:
        yield
        return
    if not _qdrant_slots.acquire(timeout=QDRANT_QUEUE_TIMEOUT):
        raise QdrantBusy(
            f"Qdrant is busy ({QDRANT_MAX_CONCURRENCY} concurrent operations); retry shortly"
        )
    try:
        yield
    finally:
        _qdrant_slots.release()


def qdrant_limited[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Mark a retrieval pipeline as occupying one Qdrant slot for its whole
    run. Applied at the public entry points (search, conjugations, etymology,
    loanwords) so every nested query is covered by a single acquisition."""

    @wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        with qdrant_slot():
            return fn(*args, **kwargs)

    return wrapper

# ── Abuse protection ─────────────────────────────────────────────────────────
# Requests per minute per client, enforced in memory per instance (0 disables).
# /explain* spends the shared LLM quota; /search costs CPU (embedding).
RATE_LIMIT_EXPLAIN = _env_int("RATE_LIMIT_EXPLAIN", 10)
RATE_LIMIT_SEARCH = _env_int("RATE_LIMIT_SEARCH", 120)
# /feedback writes a telemetry row per click; the UI sends at most a handful
# per session, so a generous cap only catches scripted spam.
RATE_LIMIT_FEEDBACK = _env_int("RATE_LIMIT_FEEDBACK", 60)
# Trust the platform's appended hop on Cloud Run. On a directly served app,
# forwarded headers are untrusted unless the operator configures a proxy.
TRUSTED_PROXY_HOPS = _env_int("TRUSTED_PROXY_HOPS", 1 if os.getenv("K_SERVICE") else 0)

# Shared secret between the app and its own edge proxy (the Cloudflare Worker
# that fronts it, setting X-Reikun-Client to the exact client IP). Every hop
# between proxy and app *appends* to X-Forwarded-For, so once traffic flows
# through the Worker the XFF chain ends with the shared egress address the
# proxy connects from, not the client — XFF alone can no longer name the caller.
# The proxy signs its identity header with this token, and client identity
# falls back to X-Forwarded-For when unset (empty value keeps the legacy path).
PROXY_IDENTITY_TOKEN = _env("PROXY_IDENTITY_TOKEN", "")


@cache
def qdrant_client() -> QdrantClient:
    """Process-wide Qdrant client (cheap to share; thread-safe for REST).

    Deliberately parameterless: it is cached once per process, so a per-call
    timeout would silently be decided by whoever called first. Code that
    needs a different timeout (a boot-time reachability probe) builds its
    own short-lived client from QDRANT_URL / QDRANT_API_KEY.
    """
    return QdrantClient(
        url=QDRANT_URL,
        api_key=QDRANT_API_KEY,
        timeout=QDRANT_TIMEOUT,
        cloud_inference=QDRANT_CLOUD_INFERENCE,
        check_compatibility=False,  # skip the version probe (warns when Qdrant is unreachable)
    )
