"""
Standalone HTTP API over the retrieval, kanji-lookup and grammar-explanation
modules — the serving half of the app (the frontend is a separate static site).

    uvicorn app.api:app --host 0.0.0.0 --port 8000          # what Docker runs
    uvicorn app.api:app --reload                            # dev

Routes sit at the root (the old combined app mounted them under /api).
Rendering is JSON, not HTML: results carry furigana `ruby` parts, the kanji
card carries badge/readings/common-word structure, and stroke order ships as
sanitized path data — see app/ja/render.py.

A JavaScript-free, server-rendered UI is mounted at /lite (see app/lite/).

Docs: /docs (Swagger) · /redoc · /openapi.json.
"""

import contextvars
import json
import logging
import queue
import threading
import time
from collections.abc import Callable, Generator
from contextlib import asynccontextmanager, closing, contextmanager
from typing import Annotated, Any, Literal, cast, get_args

import httpx
from anyio import CancelScope
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import StreamingResponse
from pydantic import AfterValidator, BaseModel, Field
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.common.query_text import require_content
from app.common.ratelimit import rate_limited
from app.common.telemetry import HEAD_REQUEST, is_head_request, record_search, telemetry
from app.config import (
    APP_VERSION,
    COLLECTION,
    CORS_ORIGINS,
    LLM_MODEL,
    LLM_PROVIDER,
    RATE_LIMIT_EXPLAIN,
    RATE_LIMIT_FEEDBACK,
    RATE_LIMIT_SEARCH,
    TRUSTED_PROXY_HOPS,
    QdrantBusy,
    qdrant_client,
    qdrant_slot,
)
from app.es.explore import EXPLORE_QUERY_MAX, ExploreSection, ExploreUnavailable, es_explore_page
from app.es.families import es_families as load_es_families
from app.es.search import ES_COLLECTION, es_conjugations, es_etymology_facets, es_etymology_page, search_es
from app.ja.etymology import enrich_lsource
from app.ja.grammar import (
    JLPT_LEVELS,
    MAX_ENGLISH_CHARS,
    MAX_HINT_CHARS,
    MAX_SENTENCE_CHARS,
    ExplanationRun,
    explain_grammar,
    explain_grammar_stream,
    validate_input,
)
from app.ja.kanji import _load_kanji_table, is_kanji, jlpt_kanji, kanji_group_facets, random_kanji
from app.ja.loanwords import loanword_facets, loanwords_page
from app.ja.render import (
    furigana_parts,
    kanji_card,
    kanji_group_cards,
    kanji_hover,
    related_words,
    segment_chip,
)
from app.ja.retrieval import MAX_QUERY_CHARS, MODES, search
from app.ja.segment import is_headword, morph_hint, warm_headword_index
from app.lite import http_error_page as lite_http_error_page
from app.lite import is_lite_path
from app.lite import router as lite_router
from app.lite.es import router as es_lite_router


def _kanji_unavailable(exc: Exception) -> HTTPException:
    """Shared translation for "the committed kanji table is missing/broken" —
    the same condition /ready maps to 503; log with context, fail honestly."""
    logger.exception("kanji metadata table unavailable", exc_info=exc)
    return HTTPException(503, "Kanji metadata table unavailable")


def _database_busy() -> HTTPException:
    return HTTPException(
        503, "The dictionary is busy. Please try again shortly.",
        headers={"Retry-After": "1", "Cache-Control": "no-store"},
    )


logger = logging.getLogger("reikun.api")


_UNREACHABLE = (httpx.TransportError, ConnectionError, TimeoutError)


def _unreachable(exc: BaseException) -> bool:
    """A transport failure, bare or as qdrant-client wraps it. The client's
    ResponseHandlingException also wraps response *parsing* errors (a pydantic
    ValidationError on a schema/version mismatch) — that is a bug to log in
    full, not a retryable outage, so only its transport `source` counts."""
    if isinstance(exc, ResponseHandlingException):
        return isinstance(exc.source, _UNREACHABLE)
    return isinstance(exc, _UNREACHABLE)
@contextmanager
def _backend_errors(what: str, detail: str, status: int = 502) -> Generator[None]:
    """Map a dictionary-backend failure to an HTTP error: a full Qdrant queue
    is a retryable 503; anything else is logged in full and answered with a
    generic `detail`, so no backend internals (hostnames, stack text) reach
    the client. HTTPExceptions raised inside pass through."""
    try:
        yield
    except QdrantBusy as exc:
        raise _database_busy() from exc
    except HTTPException:
        raise
    except Exception as exc:
        if _unreachable(exc):
            # Same verdict as /ready: a retryable dependency outage, not a bad gateway.
            logger.warning("%s: Qdrant unreachable (%s)", what, type(exc).__name__)
            raise HTTPException(
                503, detail, headers={"Retry-After": "1", "Cache-Control": "no-store"},
            ) from None
        logger.exception(what)
        raise HTTPException(status, detail) from None

# Standalone `uvicorn app.api:app` doesn't configure the root logger, so do it
# here unless something else already did (scripts/startup.py, pytest…).
if not logging.root.handlers:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

Mode = Literal["auto", "hybrid", "vector", "text"]
Level = Literal["N5", "N4", "N3", "N2", "N1"]
# Kept as an explicit check (not `assert`) so optimized (`-O`) deploys still
# catch the literal types drifting from retrieval/grammar_explain.
if set(get_args(Mode)) != set(MODES) or set(get_args(Level)) != set(JLPT_LEVELS):
    raise RuntimeError(
        "Mode/Level literals drifted: sync them with app.ja.retrieval.MODES "
        "and app.ja.grammar.JLPT_LEVELS"
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Warm the headword trie, Sudachi dictionary and ONNX sessions on daemon
    # threads - returns immediately so /health is live during the ~2-5 s load.
    warm_headword_index()
    yield


# Request-body cap for the transport guard below. The largest legitimate body
# is a Field-capped /explain request: 1600 + 3200 chars (200x8 + 400x8), each
# char at worst 3-byte UTF-8 that JSON-escapes to \uXXXX (6 bytes) — ~30 KB of
# adversarially escaped JSON. 64 KiB leaves headroom for syntax and whitespace
# while keeping every real payload well under it and megabyte floods out.
MAX_BODY_BYTES = 64 * 1024
# Pre-encoded 413 body: the middleware answers without entering FastAPI, so it
# can't go through HTTPException's JSONResponse — hand-roll the same shape.
_BODY_LIMIT_BODY = json.dumps({"detail": "Request body too large"}).encode()


class _BodyTooLarge(HTTPException):
    """Raised by the guarded receive once an unsized body overshoots the cap —
    FastAPI's body parser preserves HTTPException instead of turning it into 400."""

    def __init__(self) -> None:
        super().__init__(413, "Request body too large", headers={"Connection": "close"})


class _BodyLimitMiddleware:
    """Reject oversized request bodies with 413 before FastAPI reads them.

    Why a middleware: FastAPI buffers and JSON-decodes the entire request body
    before Pydantic's Field bounds run, and the rate-limit dependencies only
    resolve after that — so the Field caps and rate limits never kept a
    megabyte POST from being read, decoded and parsed. This runs first:
    a declared Content-Length is checked for free, and a body without one
    (chunked) is counted as the app pulls it and aborted the moment it
    overshoots — the connection is closed, not drained forever.
    """

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length")
        if declared is not None:
            try:
                oversized = int(declared) > self.max_bytes
            except ValueError:
                oversized = False  # a malformed header is the server's 400, not ours
            if oversized:
                await self._reject(send)
                return
        # Count actual bytes as the app reads them, even if a declared size
        # was present. Bodyless requests do not consume the channel.
        received = 0
        responded = False

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLarge
            return message

        async def watching_send(message: Message) -> None:
            nonlocal responded
            if message["type"] == "http.response.start":
                responded = True
            await send(message)

        try:
            await self.app(scope, counting_receive, watching_send)
        except _BodyTooLarge:
            if responded:  # a response is already out — only the server can clean up now
                raise
            await self._reject(send)

    async def _reject(self, send: Send) -> None:
        # connection: close — the request body was not consumed, so the
        # connection is not reusable; both uvicorn protocols end it here
        # instead of draining a body nobody wants.
        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_BODY_LIMIT_BODY)).encode("ascii")),
                (b"connection", b"close"),
            ],
        })
        await send({"type": "http.response.body", "body": _BODY_LIMIT_BODY})


class _HeadAsGetMiddleware:
    """Answer HEAD by running the matching GET route and dropping the body.
    Starlette routes GET only, so every HEAD was a 405, which breaks uptime
    monitors and link-preview fetchers. The status and headers (including
    Content-Length and the lite ETag) are the GET response's; body bytes are
    replaced by empty chunks that keep the original `more_body` flag, so a
    streaming route still runs to completion instead of stalling. A POST-only
    route has no GET handler, so HEAD there stays a 405.
    The replayed GET carries `request.state.head_request` (a fresh state dict,
    so nothing shared is mutated): search and kanji routes skip telemetry for
    it. Rate limiting still applies, as for any GET.
    Pure ASGI (not BaseHTTPMiddleware): no extra task or body buffering."""
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "HEAD":
            await self.app(scope, receive, send)
            return
        async def headless_send(message: Message) -> None:
            if message["type"] == "http.response.body":
                message = {"type": "http.response.body", "body": b"", "more_body": message.get("more_body", False)}
            elif message["type"] in {"http.response.pathsend", "http.response.zerocopysend"}:
                message = {"type": "http.response.body", "body": b""}  # file send: headers are already out
            await send(message)
        state = {**scope.get("state", {}), HEAD_REQUEST: True}
        await self.app({**scope, "method": "GET", "state": state}, receive, headless_send)
app = FastAPI(
    title="Reikun API",
    version=APP_VERSION,
    description=(
        "Semantic Japanese Dictionary & Reading Assistant — hybrid dense + BM25 search, "
        "kanji details and JLPT-calibrated grammar explanations.\n\n"
        "Apache-2.0 applies to the API implementation. Dictionary text, examples, and "
        "stroke diagrams in responses retain their source licences. See the "
        "[third-party notices](https://www.reikun.app/licenses/third-party.txt)."
    ),
    license_info={"name": "Apache License 2.0 (Reikun code)", "identifier": "Apache-2.0"},
    lifespan=lifespan,
)

# Added before CORS so CORS stays outermost (error responses keep their CORS
# headers). Starlette's GZip skips text/event-stream, so /explain/stream is
# unaffected; small payloads (< 1 KB) aren't worth compressing.
app.add_middleware(GZipMiddleware, minimum_size=1024)

# Same position (inside CORS/security-headers, outside the router): a 413 from
# the body cap keeps its headers, and no handler, validator or rate limiter
# ever sees a body byte past MAX_BODY_BYTES.
app.add_middleware(_BodyLimitMiddleware, max_bytes=MAX_BODY_BYTES)

_origins = [o.strip() for o in CORS_ORIGINS.split(",") if o.strip()] or ["*"]
# Security headers for the server-rendered surface and the API, mirroring
# the static bundle's _headers. Added with setdefault so a handler can still
# override. CORS is added after it and therefore wraps it; both only set headers.
_LITE_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in _LITE_SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if request.url.path in {"/ready", "/es/ready"}:
        response.headers["Cache-Control"] = "no-store"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    # '*' + credentials is an invalid combo (Starlette would echo the request
    # origin with credentials allowed). Check for '*' anywhere: a mixed list is
    # just as unsafe as the bare wildcard.
    allow_credentials="*" not in _origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Outermost, so the HEAD response carries the same CORS/security/gzip headers as GET.
app.add_middleware(_HeadAsGetMiddleware)
@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError) -> Response:
    """FastAPI's 422 body, serialised ASCII-safe: the errors echo the input, and
    a lone surrogate (JSON "\\ud800") cannot be encoded as UTF-8, which turned
    the 422 into a 500. Escaping keeps the standard `detail` shape."""
    body = json.dumps({"detail": jsonable_encoder(exc.errors())}, ensure_ascii=True, separators=(",", ":"))
    return Response(body, status_code=422, media_type="application/json")


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
    """Lite pages answer errors (429 rate limit, 403/415 preference forms, 404)
    with the lite HTML error page; every other path keeps FastAPI's JSON."""
    if is_lite_path(request.url.path):
        return lite_http_error_page(request, exc.status_code, str(exc.detail), exc.headers)
    return await http_exception_handler(request, exc)


# JavaScript-free, server-rendered UI (/lite, /lite/search, /lite/kanji…).
app.include_router(lite_router)
app.include_router(es_lite_router)



# Per-client request limits (see app/common/ratelimit.py) — 429 + Retry-After when exceeded.
_explain_limit = Depends(rate_limited(RATE_LIMIT_EXPLAIN, TRUSTED_PROXY_HOPS))
_search_limit = Depends(rate_limited(RATE_LIMIT_SEARCH, TRUSTED_PROXY_HOPS, bucket="search"))
_feedback_limit = Depends(rate_limited(RATE_LIMIT_FEEDBACK, TRUSTED_PROXY_HOPS))

# Static dictionary data: safe for browsers/CDNs to reuse for a day.
_CACHE_STATIC = "public, max-age=86400, stale-while-revalidate=604800"


# ── Schemas ──────────────────────────────────────────────────────────────────

class ErrorResponse(BaseModel):
    """FastAPI's HTTPException body — declared so non-422 errors show up in the schema."""
    detail: str


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    # Release version (pyproject.toml) — the web About page reads it here, so
    # the UI never carries a hand-written version string.
    version: str


class ReadyResponse(BaseModel):
    status: Literal["ready"] = "ready"
    collection: str
    entries: int
    llm: str


class RubyPart(BaseModel):
    """One display segment of a headword: `rt` carries the furigana when set."""
    text: str
    rt: str | None = None


class ExampleSentence(BaseModel):
    japanese: str
    english: str = ""
    tatoeba_id: int | None = None


class EsExampleSentence(BaseModel):
    spanish: str
    english: str
    spanish_id: int
    english_id: int
    spanish_author: str = ""
    english_author: str = ""
    license: str = "CC BY 2.0 FR"


class CommonWord(BaseModel):
    kanji_form: str | None = None
    reading: str = ""
    meanings: list[str] = []
    gloss: str = ""
    ruby: list[RubyPart] = []


class InflectionRow(BaseModel):
    """One row of a verb/adjective conjugation table."""
    form: str            # English row label: "Past", "Te-form", …
    surface: str         # written form: 走った
    kana: str | None = None


class EtymologySource(BaseModel):
    """One JMdict ``lsource`` item, display-enriched: ``label`` is the English
    phrase ("From Portuguese"), ``tag`` the BCP-47 ``lang`` attribute for the
    source form (None → render without a lang tag). ``wasei`` is set for
    Japanese-made (Japanglish) coinages."""
    lang: str
    text: str = ""
    label: str
    tag: str | None = None
    wasei: bool | str | None = None


class Xref(BaseModel):
    """One JMdict ``<xref>`` — a dictionary cross-reference. ``type`` is
    ``see`` (general), ``ant`` (antonym) or ``syn`` (synonym); ``text`` is the
    referenced headword, searchable as-is. ``seq``/``sno`` are the target
    entry's sequence number and sense number — the deep-link pointer."""
    seq: str
    text: str
    type: str
    sno: str | None = None


class DialectLabel(BaseModel):
    """One JMdict ``<dial>`` dialect tag: entity ``code`` (ksb, rkb, …) and
    its English ``name`` ("Kansai-ben")."""
    code: str
    name: str


class SenseResult(BaseModel):
    """One JMdict ``<sense>`` — a single meaning with everything JMdict
    scopes to it. ``glosses`` are the English translations; ``pos``/``misc``
    are the coarse tag lists (badge-priority ordered); ``field`` domain
    labels; ``dial`` dialect labels; ``s_inf`` usage notes; ``xrefs``
    dictionary cross-references; ``stagk``/``stagr`` the kanji/reading
    forms this sense is restricted to; ``examples`` sentence pairs."""
    glosses: list[str] = []
    pos: list[str] = []
    misc: list[str] = []
    field: list[str] = []
    dial: list[DialectLabel] = []
    s_inf: list[str] = []
    xrefs: list[Xref] = []
    stagk: list[str] = []
    stagr: list[str] = []
    examples: list[ExampleSentence] = []


class VariantForm(BaseModel):
    """One written form (k_ele) in the variant-forms block: ``form`` is the
    keb, ``readings`` the readings JMdict binds *specifically* to it
    (re_restr — empty when unrestricted), ``labels`` its ``ke_inf`` codes
    (sK search-only / rK rare / ateji / io / iK / oK / ik)."""
    form: str
    readings: list[str] = []
    labels: list[str] = []


class Variants(BaseModel):
    """Written-form ↔ reading pairings (JMdict re_restr/re_nokanji +
    ke_inf), computed in retrieval so both UIs render identically.
    ``forms`` one row per keb; ``readings`` the unrestricted readings that
    apply to every form; ``kana_only`` the re_nokanji readings that apply
    to no written form."""
    forms: list[VariantForm] = []
    readings: list[str] = []
    kana_only: list[str] = []


class SearchResult(BaseModel):
    id: int | None
    kanji_form: str | None = None
    reading: str = ""
    kanji_forms: list[str] = []
    readings: list[str] = []
    meanings: list[str] = []
    example_sentences: list[ExampleSentence] = []
    # Tatoeba Spanish-English pairs with sentence IDs/authors for CC BY attribution.
    examples_es: list[EsExampleSentence] = []
    is_common: bool = False
    text: str = ""
    score: float = 0.0
    ruby: list[RubyPart] = []
    related: list[CommonWord] = []
    inflected_forms: list[InflectionRow] = []
    # Etymology source languages ("From Portuguese espada") — empty for the
    # ~213k entries JMdict tags no lsource for.
    lsource: list[EtymologySource] = []
    # reading → kanji forms it may appear with (JMdict re_restr/re_nokanji);
    # raw passthrough — the display-ready pairings live in `variants`.
    # Pronunciation (IPA) — the es pack's furigana slot (alphabetic language);
    # JMdict entries carry none.
    ipa: str | None = None
    # es pack: original pronunciation media URL and Commons file description page.
    audio_url: str | None = None
    audio_source_url: str | None = None
    # es pack: frequency-derived rank band 1-6 (proxy, not a CEFR label).
    freq_band: int | None = None
    # Native-Spanish definitions (es pack) — the display glosses beneath the
    # English `meanings`; JMdict entries carry none.
    definitions_es: list[str] = []
    etymology_es: list[str] = []
    origin_languages: list[str] = []
    reading_restrictions: dict[str, list[str]] = {}
    # Variant-forms block: per-keb reading bindings + ke_inf labels +
    # kana-only readings; None when the entry carries no restrictions or
    # labels (plain alternates need no annotation).
    variants: Variants | None = None
    # Per-sense structure — the canonical display data. Each sense carries
    # its own glosses, pos/misc/field/dial badges, s_inf notes, typed xrefs
    # (with seq/sno deep-link pointers), stagk/stagr form restrictions and
    # examples. Replaces the old entry-level pos/misc/xrefs/dial unions,
    # which mislabeled minor senses.
    senses: list[SenseResult] = []
    # when the *query itself* is one of the entry's inflected forms, its row
    # label ("走った searching 走る → "Past")
    inflection: str | None = None


class RewriteInfo(BaseModel):
    original: str
    query: str
    method: str  # e.g. none, heuristic, llm, transliterate, kana, counter
    changed: bool


class Segment(BaseModel):
    """One word unit of a parsed Japanese sentence (a chip)."""
    text: str
    kanji_form: str | None = None
    reading: str = ""
    meanings: list[str] = []
    gloss: str = ""
    ruby: list[RubyPart] = []
    options: list[str] = []
    approx: bool = False


class SearchMeta(BaseModel):
    """Per-request diagnostics. `route` is set in auto mode. On a cache hit
    the timing fields describe the original computation; on a `too_long`
    rejection they are absent — the pipeline never ran."""
    route: Literal["ja", "en_word", "en_sentence"] | None = None
    rewrite_ms: int | None = None
    embed_ms: int | None = None
    retrieve_ms: int | None = None
    segment_ms: int | None = None
    cached: bool = False
    too_long: int | None = Field(default=None, description="The character cap the query exceeded")


class SearchResponseModel(BaseModel):
    search_id: int | None = None
    results: list[SearchResult]
    rewrite: RewriteInfo
    mode: str
    latency_ms: int
    segments: list[Segment] | None = None
    meta: SearchMeta = Field(default_factory=SearchMeta)


class ReadingChip(BaseModel):
    """One on/kun reading; `okurigana` is the part after KANJIDIC2's dot (た.べる)."""
    stem: str
    okurigana: str | None = None


class MetaBadgeGroup(BaseModel):
    """Browse key for a *clickable* badge — strokes/grade/JLPT badges link to
    /kanji/group so the card can list words of the same metadata group."""
    by: Literal["strokes", "grade", "jlpt"]
    value: int


class MetaBadge(BaseModel):
    label: str
    tip: str
    group: MetaBadgeGroup | None = None
    # Localization-grade discriminator for the frontend — both variants render
    # the badge from `key` + `n` (formatted per locale) instead of the baked
    # English `label`, which stays as a fallback for un-keyed consumers.
    key: str | None = None
    n: int | None = None
    level: str | None = None


class StrokeNumber(BaseModel):
    x: float
    y: float
    value: int


class StrokeData(BaseModel):
    """KanjiVG stroke order as sanitized data — the frontend draws the SVG."""
    view_box: str
    strokes: list[str]
    numbers: list[StrokeNumber]


class KanjiGroupEntry(BaseModel):
    """One kanji of a same-metadata group (strokes/grade/JLPT) on the
    /kanji-group browse page — glyph, gloss and enough metadata for a grid
    card; the full card is a click away (search the literal)."""
    literal: str
    meanings: list[str] = []
    on_yomi: list[str] = []
    kun_yomi: list[str] = []
    stroke_count: int | None = None
    freq: int | None = None
    jlpt_level: int | None = None
    meta: list[MetaBadge] = []


class KanjiGroupValue(BaseModel):
    """One selectable value of a /kanji/group facet (stroke count, grade,
    JLPT level or a cumulative frequency band) with its kanji count — drives
    the browse pickers."""
    value: int
    count: int


class KanjiGroupsResponse(BaseModel):
    strokes: list[KanjiGroupValue]
    grade: list[KanjiGroupValue]
    jlpt: list[KanjiGroupValue]
    freq: list[KanjiGroupValue]


class KanjiGroupResponse(BaseModel):
    by: Literal["strokes", "grade", "jlpt", "freq"]
    value: int
    label: str
    total: int
    offset: int
    kanjis: list[KanjiGroupEntry]


class KanjiCard(BaseModel):
    literal: str | None = None
    codepoint_hex: str | None = None
    stroke_count: int | None = None
    grade: int | None = None
    freq: int | None = None
    jlpt_level: int | None = None
    meanings: list[str] = []
    meta: list[MetaBadge] = []
    on_yomi: list[str] = []
    kun_yomi: list[str] = []
    readings: dict[str, list[ReadingChip]] = {}
    common_words: list[CommonWord] = []
    stroke: StrokeData | None = None


class KanjiHover(BaseModel):
    """Compact card for kanji-in-text hover tooltips (batch endpoint)."""
    literal: str
    meanings: list[str] = []
    on_yomi: list[str] = []
    kun_yomi: list[str] = []
    meta: list[MetaBadge] = []


class LoanwordFacet(BaseModel):
    lang: str
    name: str
    count: int


class LoanwordsResponse(BaseModel):
    sources: list[LoanwordFacet]


class LoanwordsPageResponse(BaseModel):
    lang: str
    name: str
    total: int
    offset: int
    results: list[SearchResult]


class EsConjugationsResponse(BaseModel):
    word: str
    inflected_forms: list[InflectionRow]


class EsFamilyMember(BaseModel):
    word: str
    gloss: str = ""


class EsFamily(BaseModel):
    word: str
    members: list[EsFamilyMember]


class EsFamiliesResponse(BaseModel):
    families: list[EsFamily]


class EsExploreEntry(BaseModel):
    word: str
    gloss_es: str = ""
    gloss_en: str = ""
    source: Literal["es", "en"] = "es"
    example: str = ""
    pattern: str = ""
    form: str = ""
    has_conjugations: bool = False


class EsExploreResponse(BaseModel):
    results: list[EsExploreEntry]
    total: int
    page: int
    pages: int


class ExplainRequest(BaseModel):
    # Defense-in-depth, not the primary guard: the transport cap
    # (_BodyLimitMiddleware / MAX_BODY_BYTES) is what stops a megabyte body
    # from being read — FastAPI buffers and JSON-parses the whole body before
    # these bounds run. They shape the validation error and give the handler's
    # validate_input() (whitespace-trim + the real 200/400-char limits)
    # headroom for input that collapses downstream.
    sentence: str = Field(
        min_length=1, max_length=MAX_SENTENCE_CHARS * 8, description="Japanese example sentence"
    )
    english: str = Field(
        "",
        max_length=MAX_ENGLISH_CHARS * 8,
        description="English translation (improves the explanation)",
    )
    level: Level = "N5"


class ExplainResponse(BaseModel):
    explanation_id: int | None = None
    level: str
    provider: str
    model: str
    latency_ms: int
    text: str


class FeedbackRequest(BaseModel):
    kind: Literal["search", "explanation"]
    ref_id: int | None = Field(None, description="`search_id` from /search or `explanation_id` from /explain")
    rating: Literal[1, -1]
    # Bounded like the explain inputs (and under the MAX_BODY_BYTES transport
    # cap): the row stores the query, so an unbounded string is a storage one.
    query: str | None = Field(None, max_length=512)


class FeedbackResponse(BaseModel):
    feedback_id: int | None = None


# ── Meta ─────────────────────────────────────────────────────────────────────

@app.get("/health", tags=["meta"], response_model=HealthResponse)
def health(response: Response) -> dict:
    """Liveness only — the process is up. Dependencies are checked by /ready."""
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ok", "version": APP_VERSION}


_READY_TTL_S = 10.0
_ready_locks = {"ja": threading.Lock(), "es": threading.Lock()}
_ready_cache: dict[str, tuple[float, int | Exception]] = {}


def _cached_readiness(pack: str, probe: Callable[[], int]) -> int:
    """Run a readiness probe at most once per `_READY_TTL_S` per pack.

    /ready and /es/ready are unauthenticated and each probe holds a Qdrant
    slot, so a flood of them would starve searches. The entry count or the
    failure is shared for a few seconds (callers queue on one probe instead of
    each taking a slot). A full Qdrant queue is not cached: it says nothing
    about readiness and clears on its own.
    """
    with _ready_locks[pack]:
        hit = _ready_cache.get(pack)
        if hit is None or hit[0] <= time.monotonic():
            try:
                result: int | Exception = probe()
            except QdrantBusy:
                raise
            except Exception as exc:
                result = exc
            hit = (time.monotonic() + _READY_TTL_S, result)
            _ready_cache[pack] = hit
    result = hit[1]
    if isinstance(result, Exception):
        raise result.with_traceback(None)
    return result


def _probe_ja_collection() -> int:
    """Entry count of the Japanese collection (approximate), after one read."""
    with qdrant_slot():  # readiness counts against the same budget as searches
        client = qdrant_client()
        count = client.count(COLLECTION, exact=False).count
        if count:
            # Exercise the read path, not just the counter — a collection
            # can exist but be too unhealthy to serve points.
            client.scroll(COLLECTION, limit=1, with_payload=False, with_vectors=False)
    return count


def _probe_es_collection() -> int:
    with qdrant_slot():
        return qdrant_client().count(ES_COLLECTION, exact=False).count


@app.get(
    "/ready",
    tags=["meta"],
    response_model=ReadyResponse,
    responses={
        503: {"model": ErrorResponse, "description": "Qdrant unreachable, or the collection is missing/empty"}
    },
)
def ready(response: Response) -> dict:
    """Readiness: the kanji table is validated first (load + JSON parse),
    then a real query runs against the Qdrant collection.
    503 when the table is missing/corrupt, Qdrant is unreachable,
    or the collection is missing/empty."""
    # (The docstring is verbatim on purpose — FastAPI copies it into the
    # OpenAPI description. The check covers the kanji table too: it loads and
    # JSON-parses here, so a missing/corrupt table is 503 before the Qdrant
    # round-trip, the same condition the kanji endpoints translate through
    # _kanji_unavailable. functools.cache keeps it a no-op after first success.)
    response.headers["Cache-Control"] = "no-store"
    try:  # local and cheap, so check the table before paying the Qdrant round-trip
        _load_kanji_table()
    except (FileNotFoundError, ValueError, KeyError, IndexError) as exc:
        raise _kanji_unavailable(exc) from exc
    try:  # one round-trip: a missing collection is a 404 from count, not a second request
        count = _cached_readiness("ja", _probe_ja_collection)
    except UnexpectedResponse as exc:
        if exc.status_code != 404:
            raise HTTPException(503, f"Qdrant error: {exc.status_code}") from exc
        count = 0
    except QdrantBusy as exc:
        raise _database_busy() from exc
    except Exception as exc:  # connection refused, DNS, …
        raise HTTPException(503, f"Qdrant unreachable: {type(exc).__name__}") from exc
    if not count:
        raise HTTPException(503, f"Collection {COLLECTION!r} missing or empty — run python -m scripts.common.ingest")
    return {"status": "ready", "collection": COLLECTION, "entries": count, "llm": LLM_MODEL}


# ── Search ───────────────────────────────────────────────────────────────────

@app.get("/search", tags=["search"], response_model=SearchResponseModel, dependencies=[_search_limit])
def search_endpoint(
    request: Request,
    background: BackgroundTasks,
    # pattern=\S: whitespace-only input is a 422, not an embed of "".
    q: Annotated[
        str,
        Query(min_length=1, pattern=r"\S", description="English or Japanese word, or a natural-language question"),
        AfterValidator(require_content),
    ],
    n: Annotated[int, Query(ge=1, le=50, description="Number of results")] = 10,
    mode: Annotated[
        Mode,
        Query(description="auto routes the query to the best plan; the rest are fixed pipelines"),
    ] = "auto",
    rewrite: Annotated[
        bool,
        Query(description="Normalise natural-language queries to a dictionary gloss first"),
    ] = True,
    transliterate: Annotated[
        bool,
        Query(description="Transliterate Latin romaji input into Japanese kana before searching"),
    ] = False,
    log: Annotated[bool, Query(description="Record the search in the telemetry sink")] = True,
) -> dict:
    """Same pipeline as the dictionary UI: rewrite → route → retrieve.
    Results carry `ruby` parts for furigana rendering; Japanese sentences that
    decompose into word units come back in `segments` (the "parsed as" chips)."""
    q = q.strip()
    with _backend_errors("search failed", "Search is temporarily unavailable. Please try again."):
        resp = search(q, n, mode, rewrite_mode=None if rewrite else "off", transliterate=transliterate)
    search_id = None
    if log and not is_head_request(request):
        # The search row id is part of the response, so it's recorded inline;
        # the kanji-lookup event isn't, so it's written after the response is sent.
        search_id = record_search(resp, q, n)
        if is_kanji(q):
            background.add_task(telemetry().kanji_lookup, q, source="search")
    meta = dict(resp.meta)
    # "segments" is the pipeline's tuple of segment dicts (or absent).
    raw_segments = cast("tuple[dict, ...] | None", meta.pop("segments", None))
    results = []
    for r in resp.results:
        head = r.get("kanji_form") or r.get("reading") or r.get("text") or ""
        forms = (head, *(r.get("kanji_forms") or ()), *(r.get("readings") or ()))
        entry = {
            **r,
            "ruby": furigana_parts(head, r.get("reading")),
            # Enrich the raw payload lsource ([{lang, text}]) into display
            # dicts ({lang, text, label, tag}) for the EtymologySource model.
            "lsource": enrich_lsource(r.get("lsource")),
            # Whole-entry-card only: every written form joins the exclusion
            # set so the word can't recommend itself.
            "related": related_words(forms, forms) if head else [],
        }
        results.append(entry)
    return {
        "search_id": search_id,
        "results": results,
        "rewrite": {
            "original": resp.rewrite.original,
            "query": resp.rewrite.query,
            "method": resp.rewrite.method,
            "changed": resp.rewrite.changed,
        },
        "mode": resp.mode,
        "latency_ms": resp.latency_ms,
        "segments": [segment_chip(s) for s in raw_segments] if raw_segments else None,
        "meta": meta,
    }


# ── Spanish pack (es_words) ──────────────────────────────────────────────────

@app.get(
    "/es/conjugations",
    tags=["conjugations"],
    dependencies=[_search_limit],
    response_model=EsConjugationsResponse,
    responses={404: {"model": ErrorResponse, "description": "No sourced table for this verb"}},
)
def es_conjugations_endpoint(
    word: Annotated[str, Query(pattern=r"\S", max_length=MAX_QUERY_CHARS, description="Spanish verb or inflection")],
) -> dict:
    """Load a Wiktionary conjugation table without running a dictionary search."""
    with _backend_errors("Spanish conjugations failed", "Spanish conjugations are temporarily unavailable."):
        table = es_conjugations(word)
    if table is None:
        raise HTTPException(404, "No conjugations available for this word.")
    return table


@app.get("/es/search", tags=["search"], response_model=SearchResponseModel, dependencies=[_search_limit])
def es_search_endpoint(
    request: Request,
    # pattern=\S: whitespace-only input is a 422, not an embed of "".
    q: Annotated[
        str,
        Query(min_length=1, pattern=r"\S", description="English or Spanish word, or a natural-language question"),
        AfterValidator(require_content),
    ],
    n: Annotated[int, Query(ge=1, le=50, description="Number of results")] = 10,
    log: Annotated[bool, Query(description="Record the search in the telemetry sink")] = True,
) -> dict:
    """Spanish pack search (es_words): Spanish words explained in English
    (meanings) with native definitions (definitions_es), conjugation tables
    (inflected_forms) and inflection exact matching (hablas → hablar)."""
    q = q.strip()
    with _backend_errors("es search failed", "Search is temporarily unavailable. Please try again."):
        resp = search_es(q, n)
    search_id = None
    if log and not is_head_request(request):
        search_id = record_search(resp, q, n)
    results = [
        {
            **r,
            # No furigana in an alphabetic language; no related-words pass yet.
            "ruby": [],
            "related": [],
        }
        for r in resp.results
    ]
    return {
        "search_id": search_id,
        "results": results,
        "rewrite": {
            "original": resp.rewrite.original,
            "query": resp.rewrite.query,
            "method": resp.rewrite.method,
            # method, not string equality: case/spacing normalisation (Casa →
            # casa) is not a rewrite, the same rule as the Japanese route.
            "changed": resp.rewrite.changed,
        },
        "mode": resp.mode,
        "latency_ms": resp.latency_ms,
        "segments": None,
        "meta": dict(resp.meta),
    }


@app.get("/es/ready", tags=["meta"], response_model=ReadyResponse)
def es_ready(response: Response) -> dict:
    """Readiness for the Spanish pack: a real count against es_words.
    503 when the collection is missing/empty (or the cluster is down)."""
    response.headers["Cache-Control"] = "no-store"
    with _backend_errors("es_words unavailable", "Spanish dictionary unavailable", status=503):
        count = _cached_readiness("es", _probe_es_collection)
    if not count:
        raise HTTPException(503, "Spanish dictionary unavailable")
    return {"status": "ready", "collection": ES_COLLECTION, "entries": count, "llm": LLM_MODEL}


# ── Kanji ────────────────────────────────────────────────────────────────────

class RandomKanji(BaseModel):
    kanji: str


# Declared before /kanji/{char} so "random" isn't parsed as a kanji path param.
@app.get("/kanji/random", tags=["kanji"], response_model=RandomKanji)
def kanji_random_endpoint(

    response: Response,
    level: Annotated[
        Level | None,
        Query(description="Prefer kanji tagged at this JLPT level (falls back to the common pool)"),
    ] = None,
) -> dict:
    """A random kanji that is itself a JMdict headword — the shuffle button's
    pick. Same rules as the UI: frequency-ranked pool, optionally restricted
    to a JLPT level, up to 8 headword-verified tries then an unchecked pick."""
    response.headers["Cache-Control"] = "no-store"  # a cached "random" would repeat itself
    try:
        pool = jlpt_kanji(level) if level else None
        for _ in range(8):
            if is_headword(c := random_kanji(within=pool)):
                return {"kanji": c}
        # Headword check never matched (Qdrant reachable): unchecked pick.
        return {"kanji": random_kanji(within=pool)}
    except Exception:
        # Qdrant unreachable (or the kanji table is missing/empty): answer with
        # whatever the local table can offer, not a 500.
        logger.warning("kanji random headword check failed; using unchecked pick", exc_info=True)
        try:
            return {"kanji": random_kanji(within=None)}
        except Exception:
            # The local table itself is unavailable — the absolute last resort.
            logger.error("kanji table unavailable for random pick", exc_info=True)
            return {"kanji": "日"}


GroupKey = Literal["strokes", "grade", "jlpt", "freq"]


@app.get(
    "/kanji/groups",
    tags=["kanji"],
    response_model=KanjiGroupsResponse,
    responses={503: {"model": ErrorResponse, "description": "Kanji metadata table unavailable"}},
)
def kanji_groups_endpoint() -> dict:
    """Selectable values + counts for each /kanji/group key — the data behind
    the browse pickers on the kanji-group page (stroke counts 1-34, school
    grades, JLPT levels, cumulative top-N frequency bands)."""
    try:
        return kanji_group_facets()
    except (FileNotFoundError, ValueError, KeyError, IndexError) as exc:
        raise _kanji_unavailable(exc) from exc


@app.get("/kanji/group", tags=["kanji"], response_model=KanjiGroupResponse)
def kanji_group_endpoint(
    response: Response,
    by: Annotated[GroupKey, Query(description="Kanji metadata grouping key")],
    value: Annotated[
        int,
        Query(
            ge=1,
            le=3000,
            description=(
                "Group value - stroke count (1-34), KANJIDIC2 grade (1-6), "
                "old-scale JLPT level (1-4), or a cumulative frequency band "
                "(top-N kanji by corpus rank, for by=freq)"
            ),
        ),
    ],
    n: Annotated[int, Query(ge=1, le=100)] = 40,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    """Browse the KANJI of one metadata group — the click target of the kanji
    card's badges ("8 strokes", "Grade 3", "JLPT N4"). Pages of characters,
    frequency-ranked most-common first; `total` drives Prev/Next pagination."""
    if by != "freq" and value > 50:
        # Stroke counts are ≤34, grades ≤6, JLPT ≤4 — 50 is a generous ceiling.
        # Frequencies are cumulative top-N up to the ranked set size. Raise
        # the same envelope query validators produce so clients see one 422.
        raise RequestValidationError([{
            "type": "less_than_equal",
            "loc": ("query", "value"),
            "msg": "Input should be less than or equal to 50",
            "input": value,
        }])
    try:
        cards = kanji_group_cards(by, str(value), n, offset)
    except (FileNotFoundError, ValueError, KeyError, IndexError) as exc:
        raise _kanji_unavailable(exc) from exc
    if cards is None or cards["total"] == 0:
        raise HTTPException(404, f"No kanji in group {by}={value}")
    response.headers["Cache-Control"] = _CACHE_STATIC
    return cards


@app.get("/kanji", tags=["kanji"], response_model=dict[str, KanjiHover | None])
def kanji_batch_endpoint(
    response: Response,
    chars: Annotated[
        str,
        Query(
            min_length=1,
            max_length=100,
            description="Kanji characters to look up (deduped; every char is treated as one kanji)",
        ),
    ],
) -> dict:
    """Compact hover-card data for several kanji at once — one round-trip per
    sentence of tooltips. Unknown kanji map to null."""
    try:
        seen = {c: kanji_hover(c) for c in dict.fromkeys(chars) if is_kanji(c)}
    except (FileNotFoundError, ValueError, KeyError, IndexError) as exc:
        raise _kanji_unavailable(exc) from exc
    if not seen:
        raise HTTPException(400, "Provide at least one kanji character")
    response.headers["Cache-Control"] = _CACHE_STATIC
    return seen


@app.get("/kanji/{char}", tags=["kanji"], response_model=KanjiCard)
def kanji_endpoint(
    request: Request,
    response: Response,
    char: str,
    background: BackgroundTasks,
    strokes: Annotated[
        bool,
        Query(description="Include KanjiVG stroke order as structured data (viewBox, path d's, number labels)"),
    ] = False,
    log: Annotated[bool, Query()] = True,
) -> dict:
    """KANJIDIC2 details (meta badges, readings with okurigana parts, common
    words with ruby parts) for one kanji — the frontend renders the card."""
    try:
        if not is_kanji(char):
            raise HTTPException(400, "Provide exactly one kanji character")
        card = kanji_card(char, strokes=strokes)
    except HTTPException:
        raise
    except (FileNotFoundError, ValueError, KeyError, IndexError) as exc:
        raise _kanji_unavailable(exc) from exc
    if not card:
        raise HTTPException(404, f"No KANJIDIC2 entry for {char!r}")
    # Kanji details are static data — let browsers/CDNs reuse them.
    response.headers["Cache-Control"] = _CACHE_STATIC
    if log and not is_head_request(request):
        background.add_task(telemetry().kanji_lookup, char, source="api")
    return card


# ── Loanwords (JMdict lsource etymology) ─────────────────────────────────────

# The in-process index rebuilds every ~10 min; HTTP caches can be shorter.
_CACHE_LOANWORDS = "public, max-age=300"


@app.get("/es/families", tags=["es"], response_model=EsFamiliesResponse)
def es_families_endpoint() -> dict:
    """Etymology-link word families, built offline from the Spanish extract."""
    return {"families": load_es_families()}


@app.get("/es/explore/{section}", tags=["es"], response_model=EsExploreResponse)
def es_explore_endpoint(
    section: ExploreSection, q: Annotated[str, Query(max_length=EXPLORE_QUERY_MAX)] = "",
    ending: str = "", pattern: str = "", kind: str = "idiom",
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
) -> dict:
    """Browse frequency-ranked verbs or source-labeled idioms and proverbs."""
    try:
        return es_explore_page(section, q=q, ending=ending, pattern=pattern, kind=kind, page=page)
    except ExploreUnavailable:
        raise HTTPException(
            503, "Spanish Explore is temporarily unavailable.", headers={"Cache-Control": "no-store"},
        ) from None


@app.get("/es/etymology", tags=["etymology"], response_model=LoanwordsResponse, dependencies=[_search_limit])
def es_etymology_facets_endpoint(response: Response) -> dict:
    """Source-language categories and counts from Spanish Wiktionary."""
    with _backend_errors("Spanish etymology facets failed", "Spanish etymology is temporarily unavailable."):
        sources = es_etymology_facets()
    response.headers["Cache-Control"] = _CACHE_LOANWORDS if sources else "no-store"
    return {"sources": sources}


@app.get(
    "/es/etymology/entries", tags=["etymology"], response_model=LoanwordsPageResponse,
    dependencies=[_search_limit],
    responses={404: {"model": ErrorResponse, "description": "Unknown source language"}},
)
def es_etymology_entries_endpoint(
    response: Response,
    lang: Annotated[str, Query(pattern=r"\S", max_length=160, description="Spanish Wiktionary source label")],
    n: Annotated[int, Query(ge=1, le=50, description="Page size")] = 25,
    offset: Annotated[int, Query(ge=0, description="Items to skip")] = 0,
) -> dict:
    """Spanish entries with this source-language tag, most frequent first."""
    with _backend_errors("Spanish etymology listing failed", "Spanish etymology is temporarily unavailable."):
        listing = es_etymology_page(lang.strip(), offset, n)
    if listing is None:
        raise HTTPException(404, "Unknown source language.")
    response.headers["Cache-Control"] = _CACHE_LOANWORDS if listing["results"] else "no-store"
    return listing


@app.get(
    "/loanwords",
    tags=["loanwords"],
    response_model=LoanwordsResponse,
    dependencies=[_search_limit],
    responses={503: {"model": ErrorResponse, "description": "Qdrant unreachable or busy building the facet index"}},
)
def loanwords_facets_endpoint(response: Response) -> dict:
    """Facet list of source languages for the borrowed-words browse —
    lang code, English name and entry count, most common first."""
    with _backend_errors("loanwords facets failed", "The borrowed-words index is temporarily unavailable."):
        sources = loanword_facets()
    response.headers["Cache-Control"] = _CACHE_LOANWORDS if sources else "no-store"
    return {"sources": sources}


@app.get(
    "/loanwords/{lang}",
    tags=["loanwords"],
    response_model=LoanwordsPageResponse,
    dependencies=[_search_limit],
    responses={
        404: {"model": ErrorResponse, "description": "Unknown source-language code"},
        503: {"model": ErrorResponse, "description": "Qdrant unreachable or busy while building the facet index"},
    },
)
def loanwords_lang_endpoint(
    response: Response,
    lang: str,
    n: Annotated[int, Query(ge=1, le=50, description="Page size")] = 50,
    offset: Annotated[int, Query(ge=0, description="Items to skip")] = 0,
) -> dict:
    """One page of Japanese words borrowed from `lang` (a JMdict lsource code,
    e.g. `spa`, `eng`, `chi`), ranked by corpus frequency."""
    with _backend_errors("loanwords page failed", "The borrowed-words index is temporarily unavailable."):
        page = loanwords_page(lang, offset, n)
    if page is None:
        raise HTTPException(404, f"No borrowed words from {lang!r}")
    # Same display shaping /search applies per result — ruby furigana parts
    # (the card headword renders from them) and the related-words row — so
    # cards look identical on this page. lsource is already enriched by
    # app.ja.loanwords' index build. Copy each dict: page["results"] slices the
    # shared TTL index, and mutating it would race other readers and bloat
    # the cache with per-request keys.
    results = []
    for r in page["results"]:
        head = r.get("kanji_form") or r.get("reading") or r.get("text") or ""
        forms = (head, *(r.get("kanji_forms") or ()), *(r.get("readings") or ()))
        results.append({
            **r,
            "ruby": furigana_parts(head, r.get("reading")),
            # Whole-entry-card only: every written form joins the exclusion
            # set so the word can't recommend itself.
            "related": related_words(forms, forms) if head else [],
        })
    response.headers["Cache-Control"] = _CACHE_LOANWORDS if results else "no-store"
    return {**page, "results": results}


# ── Grammar explanations ─────────────────────────────────────────────────────

EXPLAIN_UNAVAILABLE = "The grammar explanation service is busy or unavailable. Please try again in a moment."


@app.post("/explain", tags=["grammar"], response_model=ExplainResponse, dependencies=[_explain_limit])
def explain_endpoint(req: ExplainRequest) -> dict:
    """JLPT-level-calibrated grammar explanation (LLM). Markdown bullets."""
    try:
        sentence, english, _ = validate_input(req.sentence, req.english)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    hint = morph_hint(sentence)[:MAX_HINT_CHARS]
    run = ExplanationRun(LLM_MODEL)
    t0 = time.perf_counter()
    text, ok = "", True
    try:
        text = explain_grammar(sentence, english, req.level, hint=hint, run=run)
    except Exception:
        # The provider's error text can carry org/model/quota details — log it, don't relay it.
        logger.exception("explain failed")
        ok = False
    latency_ms = int((time.perf_counter() - t0) * 1000)
    expl_id = telemetry().explanation(sentence, req.level, model=run.model, latency_ms=latency_ms, ok=ok)
    if not ok:
        raise HTTPException(502, EXPLAIN_UNAVAILABLE)
    return {
        "explanation_id": expl_id,
        "level": req.level,
        "provider": LLM_PROVIDER,
        "model": run.model,
        "latency_ms": latency_ms,
        "text": text,
    }


# An SSE comment frame (ignored by EventSource and by the SPA's `data: `
# parser) sent while no text arrives: waiting for the first token, a retry
# backoff or the switch to the fallback model would otherwise leave the
# connection silent long enough for client and proxy idle timers to fire.
_SSE_PING = ": ping\n\n"
_SSE_HEARTBEAT_S = 10.0


def _with_heartbeat(make_chunks: Callable[[], Generator[str]], interval: float) -> Generator[str | None]:
    """Yield `make_chunks()`'s items, produced on a worker thread, and None
    whenever `interval` seconds pass without one. The worker's exception is
    re-raised here. Closing this generator (client gone) tells the worker to
    stop and close the upstream generator after its current chunk."""
    items: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
    stop = threading.Event()

    def produce() -> None:
        try:
            with closing(make_chunks()) as chunks:
                for chunk in chunks:
                    if stop.is_set():
                        return
                    items.put(("chunk", chunk))
        except Exception as exc:
            items.put(("error", exc))
        finally:
            items.put(("end", None))

    worker = threading.Thread(target=contextvars.copy_context().run, args=(produce,), daemon=True)
    worker.start()
    try:
        while True:
            try:
                kind, value = items.get(timeout=interval)
            except queue.Empty:
                yield None
                continue
            if kind == "chunk":
                yield value
            elif kind == "error":
                raise value
            else:
                return
    finally:
        stop.set()


class _ExplanationResponse(StreamingResponse):
    def __init__(self, events: Generator[str]) -> None:
        self._events = events
        super().__init__(
            events, media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            # Starlette's threadpool iterator does not close the sync
            # generator when sending to a disconnected client fails.
            with CancelScope(shield=True):
                await run_in_threadpool(self._events.close)


@app.post("/explain/stream", tags=["grammar"], dependencies=[_explain_limit])
def explain_stream_endpoint(req: ExplainRequest) -> StreamingResponse:
    """
    Server-sent events: `data: {"text": "…"}` chunks as the LLM streams them,
    then `data: {"done": true, "explanation_id": …, "latency_ms": …}`.
    """
    try:
        sentence, english, _ = validate_input(req.sentence, req.english)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    hint = morph_hint(sentence)[:MAX_HINT_CHARS]
    run = ExplanationRun(LLM_MODEL)
    t0 = time.perf_counter()

    def events():
        ok = False
        try:
            stream = _with_heartbeat(
                lambda: explain_grammar_stream(sentence, english, req.level, hint=hint, run=run), _SSE_HEARTBEAT_S
            )
            with closing(stream) as chunks:
                for chunk in chunks:
                    if chunk is None:
                        yield _SSE_PING
                        continue
                    yield f"data: {json.dumps({'text': chunk}, ensure_ascii=False)}\n\n"
            ok = True
        except Exception:
            logger.exception("explain stream failed")
            yield f"data: {json.dumps({'error': EXPLAIN_UNAVAILABLE})}\n\n"
            return
        finally:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            expl_id = telemetry().explanation(sentence, req.level, model=run.model, latency_ms=latency_ms, ok=ok)
        payload = {
            "done": True,
            "explanation_id": expl_id,
            "latency_ms": latency_ms,
            "provider": LLM_PROVIDER,
            "model": run.model,
        }
        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    return _ExplanationResponse(events())


@app.post(
    "/feedback",
    tags=["meta"],
    status_code=201,
    response_model=FeedbackResponse,
    dependencies=[_feedback_limit],
)
def feedback_endpoint(req: FeedbackRequest) -> dict:
    """Thumbs up (+1) / down (-1) on a search or an explanation."""
    return {"feedback_id": telemetry().feedback(req.kind, req.ref_id, req.rating, req.query)}
