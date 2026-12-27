"""
JavaScript-free, server-rendered UI ("lite") — the DuckDuckGo-Lite-style
counterpart of the SvelteKit frontend.

Every page is one small HTML document built here; all interaction is a link or
a native HTML form, so search, kanji pages and kanji browsing work with
JavaScript disabled, in text browsers, and on slow connections. The JSON API
(``app/api.py``) is untouched: this module reuses the same retrieval/render
layer and only replaces the JSON-to-DOM step.

SPA parity: the home page keeps the full interface's hero (badge + brand
wordmark with the LITE qualifier + tagline), example/recent search pills,
random-kanji button and
furigana toggle. None of those need JS: the random button is a plain
``formaction`` submit, and the furigana preference, the recent-searches list
and the theme choice live in first-party cookies that preference forms or the
search response set and flip — no script, storage API or event handler.

Routes (mounted by ``app/api.py``):

    GET /lite                  search box + hero and examples
    GET /lite/search?q=…       results (auto pipeline; single kanji → card)
    GET /lite/history          recent searches from the shared cookie
    POST /lite/furigana         flip the furigana preference, redirect back
    POST /lite/transliterate    flip the romaji transliteration preference, redirect back
    POST /lite/theme            set the theme choice cookie, redirect back
    POST /lite/lang             set the interface language cookie, redirect back
    POST /lite/recent/clear     empty the recent-searches cookie, redirect back
    GET /lite/conjugations     conjugation table for one word
    GET /lite/loanwords        borrowed-words browse: source-language facets
    GET /lite/loanwords/{lang} borrowed words from one source language
    GET /lite/kanji/{char}     KANJIDIC2 card + static KanjiVG stroke diagram
    GET /lite/kanji/random     redirect to a random kanji card
    GET /lite/kanji/group      browse kanji sharing strokes/grade/JLPT
    GET /lite/about            project + data-licence note
    GET /lite/privacy          privacy policy (English, like the footer)

No templating dependency is used on purpose: pages are plain f-strings with
``html.escape`` on every piece of dynamic text, so the lite layer stays as
small and dependency-free as the promise it makes.
"""

import hashlib
import html
import ipaddress
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Coroutine, Generator, Mapping
from contextlib import contextmanager
from http import HTTPStatus
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.routing import APIRoute
from starlette.background import BackgroundTask

from app.common.query_text import has_content
from app.common.ratelimit import rate_limited
from app.common.telemetry import is_head_request, record_search, telemetry
from app.config import (
    APP_VERSION,
    COLLECTION,
    RATE_LIMIT_SEARCH,
    TRUSTED_PROXY_HOPS,
    WEB_BASE_URL,
    QdrantBusy,
    is_unreachable,
    qdrant_client,
)
from app.es.search import ES_COLLECTION
from app.ja.etymology import enrich_lsource
from app.ja.kanji import is_kanji, kanji_group_facets, kanji_in, random_kanji
from app.ja.loanwords import loanword_facets, loanwords_page
from app.ja.render import furigana_parts, kanji_card, kanji_group_cards, related_words, segment_chip
from app.ja.retrieval import SearchResponse, search
from app.ja.segment import MAX_JA_QUERY_CHARS, is_headword

from .assets import (
    _FONT_NAME_RE,
    _FONTS_CSS,
    _FONTS_CSS_HASH,
    _FONTS_FILES_DIR,
    _FONTS_LINK,
    _LITE_CSS_HASH,
    _LITE_CSS_TEXT,
    _LITE_CSS_URL,
    _LITE_FONT_BYTES,
    _LITE_FONT_HASH,
)
from .i18n import _I18N_DIR, _fmt_count, _t
from .kana import HIRAGANA, KATAKANA, kana_meta_label

logger = logging.getLogger("reikun.lite")

_NO_STORE_HOME = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    # Legacy no-cache directives for older browsers/proxies.
    "Pragma": "no-cache",
    "Expires": "0",
}


def _with_etag(request: Request, response: Response) -> Response:
    """ETag + 304 for lite HTML. Lite pages are built as one string, so the
    hash is taken from the finished body — no re-buffering of a stream, and
    only lite routes pay for it (the JSON API never runs this)."""
    body = getattr(response, "body", None)
    if response.status_code != 200 or not isinstance(body, bytes):
        return response
    if not response.headers.get("content-type", "").startswith("text/html"):
        return response
    etag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
    if request.url.path in ("/lite", "/lite/", "/es/lite", "/es/lite/"):
        # The home page depends on the recent-searches cookie, so a 304 could
        # serve a stale "Example searches" copy to someone who has searched
        # since (some browsers/proxies mishandle Vary: Cookie). Always fresh.
        response.headers.update({**_NO_STORE_HOME, "ETag": etag})
        return response
    if request.headers.get("if-none-match") == etag:
        headers = {"ETag": etag, "Vary": response.headers.get("vary", "Cookie")}
        if "cache-control" in response.headers:
            headers["Cache-Control"] = response.headers["cache-control"]
        # Keep the status-probe task: a 304 still counts as a page view.
        return Response(status_code=304, headers=headers, background=response.background)
    response.headers["ETag"] = etag
    return response


_EDGE_VARY = ("X-Reikun-Host", "X-Reikun-Language-Pack")


def _vary_on_edge_headers(request: Request, response: Response) -> Response:
    """Declare the Worker headers that shape lite markup.

    `x-reikun-host` picks the origin of switch links and
    `x-reikun-language-pack` the Spanish chrome, so caches must key on them.
    Some shared caches ignore Vary, and the Worker only sets the pack header on
    /es/lite paths; a pack header on any other path came from the caller, so
    that copy stays private.
    """
    if response.headers.get("content-type", "").startswith("text/html"):
        vary = [v.strip() for v in response.headers.get("vary", "").split(",") if v.strip()]
        known = {v.lower() for v in vary}
        vary += [h for h in _EDGE_VARY if h.lower() not in known]
        response.headers["Vary"] = ", ".join(vary)
        path = request.url.path
        cache = response.headers.get("cache-control", "")
        es_path = path == "/es/lite" or path.startswith("/es/lite/")
        if request.headers.get("x-reikun-language-pack") and not es_path and cache.startswith("public,"):
            response.headers["Cache-Control"] = cache.replace("public,", "private,", 1)
    return response


class _LiteRoute(APIRoute):
    """Route class for the lite router: adds the ETag/304 step to its HTML."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def route(request: Request) -> Response:
            return _with_etag(request, _vary_on_edge_headers(request, await handler(request)))

        return route


# HTML pages, not JSON API surface — keep them out of /docs and the generated
# frontend types.
router = APIRouter(tags=["lite"], include_in_schema=False, route_class=_LiteRoute)

_search_limit = Depends(rate_limited(RATE_LIMIT_SEARCH, TRUSTED_PROXY_HOPS, bucket="search"))

_CACHE_STATIC = "public, max-age=86400, stale-while-revalidate=604800"
_CANONICAL_BASE = "https://www.reikun.app"
_PROJECT_ROOT = Path(__file__).resolve().parents[2]

_BRAND_SUBTEXT = "Semantic Japanese Dictionary & Reading Assistant"
_EXAMPLES = [
    "光", "courage", "咲く", "to walk", "大君",
    "How do you say rain in Japanese",
    "あの山の頂上は雪で覆われています。",
]
_THEMES = ("light", "dark")

_FURI_COOKIE = "lite_furi"
_TRANSLIT_COOKIE = "lite_translit"
_THEME_COOKIE = "lite_theme"
_RECENT_COOKIES = {"ja": "lite_recent_ja", "es": "lite_recent_es"}
_LANG_COOKIE = "lite_lang"
_LANGS = ("en", "es", "hi", "ja", "mr")
# Endonyms — a language is always named in itself, never translated.
_LANG_NAMES = {
    "en": "English", "es": "Español", "hi": "हिन्दी",
    "ja": "日本語", "mr": "मराठी",
}
_COOKIE_MAX_AGE = 2_592_000
MAX_RECENT = 8
_RECENT_MAX_CHARS = 150
_RECENT_COOKIE_BUDGET = 2400



@router.get("/lite/static/lite.css", include_in_schema=False)
def lite_static_css() -> Response:
    return Response(
        content=_LITE_CSS_TEXT,
        media_type="text/css",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "ETag": f'\"{_LITE_CSS_HASH}\"',
        },
    )


@router.get("/lite/static/lite-icons.woff2", include_in_schema=False)
def lite_static_font() -> Response:
    return Response(
        content=_LITE_FONT_BYTES,
        media_type="font/woff2",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "ETag": f'\"{_LITE_FONT_HASH}\"',
        },
    )


# The self-hosted Plex subsets the SPA uses — plain stylesheet, no JS (lite),
# missing files just 404 and the CSS falls back to the system stacks.
@router.get("/lite/fonts/fonts.css", include_in_schema=False)
def lite_fonts_css() -> Response:
    if not _FONTS_CSS:
        return Response(status_code=404)
    return Response(
        content=_FONTS_CSS,
        media_type="text/css",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "ETag": f'"{_FONTS_CSS_HASH}"',
        },
    )


@router.get("/icons/{name}", include_in_schema=False)
def lite_emblem(name: str) -> Response:
    if not re.fullmatch(r"emblem(-es)?(-dark)?\.svg", name):
        return Response(status_code=404)
    try:
        data = (_PROJECT_ROOT / "web" / "static" / "icons" / name).read_bytes()
    except OSError:
        return Response(status_code=404)
    return Response(data, media_type="image/svg+xml", headers={"Cache-Control": _CACHE_STATIC})


@router.get("/lite/licenses/{document}", response_class=PlainTextResponse, include_in_schema=False)
def lite_license_document(document: str) -> Response:
    if document == "fonts.txt":
        path = _FONTS_FILES_DIR.parent / "OFL.txt"
    else:
        name = {"reikun.txt": "LICENSE", "third-party.txt": "NOTICE"}.get(document)
        if name is None:
            return Response(status_code=404)
        path = _PROJECT_ROOT / name
        if not path.is_file():
            # Non-editable installs carry these in wheel metadata (PEP 639).
            try:
                package = distribution("reikun")
            except PackageNotFoundError:
                return Response(status_code=404)
            for file in package.files or ():
                if file.match(f"*.dist-info/licenses/{name}"):
                    path = Path(str(package.locate_file(file)))
                    break
    try:
        return PlainTextResponse(path.read_text(encoding="utf-8"), headers={"Cache-Control": _CACHE_STATIC})
    except FileNotFoundError:
        return Response(status_code=404)


@router.get("/lite/fonts/files/{name}", include_in_schema=False)
def lite_font_file(name: str) -> Response:
    # Strict whitelist — this is the only way files reach the browser.
    if not _FONT_NAME_RE.fullmatch(name):
        return Response(status_code=404)
    try:
        data = (_FONTS_FILES_DIR / name).read_bytes()
    except OSError:
        return Response(status_code=404)
    return Response(
        content=data,
        media_type="font/woff2",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "ETag": f'"{hashlib.sha256(data).hexdigest()[:12]}"',
        },
    )



# The footer stays in English even when the rest of the site is Japanese: the
# copyright, licence name and data attributions are legal/credit lines and are
# intentionally not localised. Keep it that way (see the note in
# web/src/lib/components/Footer.svelte).
_FOOTER = """<footer>
<p>Reikun © 2026 Aniket Satbhai ·
<a href="/lite/about">About</a> ·
<a href="/lite/privacy">Privacy</a> ·
<a href="https://github.com/AnkS4/Reikun" target="_blank" rel="noopener noreferrer">GitHub</a> ·
<a href="/lite/about#data-sources">Licenses &amp; sources</a></p>
<p>Dictionary data powered by
<a href="https://www.edrdg.org/wiki/JMdict-EDICT_Dictionary_Project.html" target="_blank"
rel="noopener noreferrer">JMdict</a> and
<a href="https://www.edrdg.org/wiki/KANJIDIC_Project.html" target="_blank"
rel="noopener noreferrer">KANJIDIC2</a>
(<a href="https://www.edrdg.org/" target="_blank" rel="noopener noreferrer">EDRDG</a>,
<a href="https://www.edrdg.org/edrdg/licence.html" target="_blank" rel="noopener noreferrer">CC BY-SA 4.0</a>).
<a href="https://tatoeba.org/" target="_blank" rel="noopener noreferrer">Tatoeba</a>
examples via JMdict (<a href="https://creativecommons.org/licenses/by/2.0/fr/">CC BY 2.0 FR</a>).
Kanji stroke diagrams from
<a href="https://kanjivg.tagaini.net/" target="_blank" rel="noopener noreferrer">KanjiVG</a>
(Ulrich Apel, <a href="https://creativecommons.org/licenses/by-sa/3.0/">CC BY-SA 3.0</a>).</p>
</footer>"""



def esc(value: object) -> str:
    """Escape any value for HTML text/attribute context."""
    return html.escape("" if value is None else str(value))


def _href(path: str, **params: object) -> str:
    """Build a link with escaped query parameters (empty values omitted)."""
    query = urlencode({k: v for k, v in params.items() if v not in (None, "")})
    return f"{path}?{esc(query)}" if query else path


def _ruby(parts: list[dict], furi: bool = True) -> str:
    """Render furigana parts as native <ruby> — the browser does the rest.
    With the preference off, render base text only (no <rt> annotation)."""
    out = []
    for part in parts:
        text = esc(part.get("text"))
        rt = part.get("rt")
        out.append(f"<ruby>{text}<rt>{esc(rt)}</rt></ruby>" if rt and furi else text)
    return "".join(out)


def _badge(badge: dict, lang: str = "en") -> str:
    key = badge.get("key")
    n = badge.get("n")
    if key == "jlptBadge":
        label = esc(_t(lang, "jlptBadge", level=badge.get("level") or ""))
    elif key and isinstance(n, int):
        label = esc(_t(lang, key, n=_fmt_count(n, lang)))
    else:
        label = esc(badge.get("label"))
    tip = esc(badge.get("tip"))
    group = badge.get("group")
    if group:
        href = _href("/lite/kanji/group", by=group.get("by"), value=group.get("value"))
        return f'<a class="badge" href="{href}" data-group="{esc(group.get("by"))}" title="{tip}">{label}</a>'
    return f'<span class="badge" title="{tip}">{label}</span>'


def _emblem(pack: str = "ja") -> str:
    """The same wordmark emblem as the SPA, per edition; CSS swaps dark art."""
    src = "/icons/emblem.svg" if pack == "ja" else "/icons/emblem-es.svg"
    return f'<img class="brand-icon" src="{src}" alt="" aria-hidden="true">'


def _header(
    hero: bool,
    lang: str = "en",
    *,
    pack: str = "ja",
    subtext: str | None = None,
    tagline: str | None = None,
    note: str = "",
) -> str:
    """Shared Lite header for both editions.

    Both editions get a clickable emblem with the LITE qualifier beside it;
    only the hero also carries the wordmark. The alpha glyph is Spanish-only
    and rides above LITE as a superscript release marker.
    """
    emblem = _emblem(pack)
    home_url = "/es/lite" if pack == "es" else "/lite"
    alpha = (
        '<span class="alpha-glyph" role="img" aria-label="Alpha release" '
        'title="Initial release — the dictionary is still growing">\u03b1</span>'
        if pack == "es" else ""
    )
    lite = f'<span class="lite-group"><span class="lite-caps">Lite</span>{alpha}</span>'
    wordmark = f'<span class="brand-wordmark" lang="en">Reikun{lite}</span>'
    header_tags = f'<span class="header-tags">{lite}</span>'
    if hero:
        # The kanji can't live inside the brand <a> — nested anchors are
        # invalid HTML and the parser would spit the links out of the span.
        kanji = ""
        if pack == "ja":
            kanji = (
                '<span class="brand-kanji" lang="ja">('
                f'<a href="/lite/kanji/{quote("例", safe="")}">例</a>'
                f'<a href="/lite/kanji/{quote("訓", safe="")}">訓</a>)</span>'
            )
        default_note = (
            f'<p class="lite-note">{esc(_t(lang, "lite_note"))} '
            f'<a href="/lite/about#lite">{esc(_t(lang, "lite_noteLink"))}</a></p>'
        )
        return (
            '<header class="hero">'
            f'<p class="hero-badge-tag">{esc(subtext or _BRAND_SUBTEXT)}</p>'
            f'<h1 class="hero-heading"><a class="title-home" href="{home_url}">{emblem}{wordmark}</a>'
            f'{kanji}</h1>'
            f'<p class="tagline">{esc(tagline or _t(lang, "lite_tagline"))}</p>'
            f'{note or default_note}'
            "</header>"
        )
    # Compact top-bar chip: emblem only, like the SPA (the name is redundant
    # in a fixed bar). The hero keeps the full wordmark. aria-label names the
    # link for screen readers since the decorative image has no alt text.
    label = esc(_t(lang, "backToSearch"))
    return (
        f'<div class="header-brand-chip">'
        f'<a class="title-home" href="{home_url}" title="{label}" aria-label="{label}">{emblem}</a>'
        f'{header_tags}</div>'
    )


# ── Dictionary status ───────────────────────────────────────────────────────
# A minimal indicator, not the SPA's hover popup: the page renders from the
# last known snapshot (so a page view never waits on Qdrant) and a background
# task refreshes the snapshot after the response is sent. The chip itself is a
# small pill in the top-right cluster — a dot plus a short word, with the
# detail in a native title tooltip.
_status_lock = threading.Lock()
_status_snapshot: dict[str, object] = {"ok": None, "count": None, "at": 0.0, "error": None}
_es_status_snapshot: dict[str, object] = {"ok": None, "count": None, "at": 0.0, "error": None}
_STATUS_TTL = 60.0  # seconds between probes
# Single-flight guard: while a probe runs, every other refresher no-ops.
_probe_lock = threading.Lock()


def _snapshot_for(pack: str) -> dict[str, object]:
    # Read the module global at call time: tests replace _status_snapshot
    # wholesale when they need a clean probe.
    return _status_snapshot if pack == "ja" else _es_status_snapshot


def _status_state(pack: str = "ja") -> tuple[bool | None, int | None, bool, str | None]:
    """(ok, entry count, stale?, last error) from the last probe — no network call."""
    snapshot = _snapshot_for(pack)
    with _status_lock:
        ok = cast("bool | None", snapshot["ok"])
        count = cast("int | None", snapshot["count"])
        at = cast("float", snapshot["at"])
        error = cast("str | None", snapshot["error"])
    return ok, count, (time.monotonic() - at) > _STATUS_TTL, error


def _refresh_status(pack: str = "ja") -> None:
    """Probe the dictionary catalogue. Runs after the response is sent, so a
    slow or sleeping Qdrant never delays a page.

    Concurrent stale pages each schedule this as a background task; the guard
    coalesces them onto the first — the rest fall back to the snapshot that
    one probe is about to write, which the next render reads (exactly the
    stale-then-fresh flow a single visitor already sees). Without the guard,
    a burst of traffic after the TTL turns into a burst of identical probes.
    """
    if not _probe_lock.acquire(blocking=False):
        return  # a probe is already in flight and will refresh the snapshot
    try:
        count: int | None = None
        ok = False
        error: str | None = None
        try:
            collection = COLLECTION if pack == "ja" else ES_COLLECTION
            result = qdrant_client().count(collection, timeout=2)
            count = result.count
            # Same readiness rule as /ready: an empty collection is not a working
            # dictionary, however reachable the server is.
            ok = bool(count)
        except Exception as exc:  # unreachable, missing collection, timeout, …
            error = type(exc).__name__
            logger.debug("lite status: dictionary unreachable (%s)", error)
        with _status_lock:
            _snapshot_for(pack).update(ok=ok, count=count, at=time.monotonic(), error=error)
    finally:
        _probe_lock.release()


# Top-right controls mirror the SPA's header cluster order and icon set —
# but drawn from a subset icon font (.icon-* classes in lite.css), NOT
# inline SVG: hardened browsers (Tor/LibreWolf "Safest") set
# svg.disabled=true, which blanks inline SVG exactly for the no-JS visitors
# lite serves. scripts/dev/build_lite_icons.py generates the font from the same
# Lucide stroke paths the SPA inlines, so the glyphs match.


def _icon(name: str) -> str:
    return f'<span class="icon icon-{name}" aria-hidden="true"></span>'


def _status_chip(lang: str, pack: str = "ja") -> str:
    """The SPA's database status dot as a no-JS <details> disclosure: the
    summary is the same tinted glyph, and opening it reveals the same status
    panel the SPA's hover popover carries — title, state line with its mark,
    and a detail sub-line (entry count, waking note, or reach error). The
    state comes from the last cached snapshot (refreshed in the background),
    so a page view never waits on Qdrant."""
    ok, count, _, error = _status_state(pack)
    if ok is None:
        state = "checking"
        line = _t(lang, "statusConnecting")
        sub = _t(lang, "statusWaking")
        mark = ""
        aria = _t(lang, "statusAriaConnecting")
    elif ok:
        state = "ok"
        line = _t(lang, "statusConnected")
        sub = _t(lang, "statusReadyWords", count=_fmt_count(count or 0, lang))
        mark = "ok"
        aria = _t(lang, "statusAriaReady", count=_fmt_count(count or 0, lang))
    else:
        state = "err"
        line = _t(lang, "statusOffline")
        sub = _t(lang, "statusReachError", msg=error or _t(lang, "lite_statusUnavailable"))
        mark = "err"
        aria = _t(lang, "statusAriaOffline", msg=error or _t(lang, "lite_statusUnavailable"))
    return (
        f'<details class="status-menu" name="header-menu"><summary class="status-dot {state}" '
        f'aria-label="{esc(aria)}">{_icon("db")}</summary>'
        f'<div class="status-pop"><span class="popover-title">{esc(_t(lang, "statusTitle"))}</span>'
        f'<span class="status-line"><span class="status-mark{" " + mark if mark else ""}"></span>{esc(line)}</span>'
        f'<span class="status-sub">{esc(sub)}</span></div></details>'
    )


# Lite renders the same control row on every page.
#
# Lite's icon language otherwise stays minimal:
#   - wayfinding: typographic arrows in link text (←, →, from lite/i18n.py);
#   - badges/pills/buttons: words, never glyphs.
# Lite has fewer chrome icons than the SPA by design — no AI explanations,
# no thumbs feedback, no hover tips.


def _next_field(next_url: str) -> str:
    return f'<input type="hidden" name="next" value="{esc(next_url)}">'


def _theme_toggle(theme: str, next_url: str, lang: str) -> str:
    """A single-click theme switch, drawn as icon buttons like the SPA's
    appearance control. With no stored choice the OS preference decides the
    palette, so the toggle pointing the opposite way is the only thing a
    first-time visitor can click — both directions are rendered and CSS hides
    the one matching the OS scheme. A pinned theme shows just the button back
    to the other one."""
    light_label = _t(lang, "lite_themeToLight")
    dark_label = _t(lang, "lite_themeToDark")
    def button(value: str, label: str, glyph: str) -> str:
        return (
            f'<button class="icon-link to-{value}" name="v" value="{value}" '
            f'title="{esc(label)}" aria-label="{esc(label)}">{_icon(glyph)}</button>'
        )

    buttons = ""
    if theme != "light":
        buttons += button("light", light_label, "sun")
    if theme != "dark":
        buttons += button("dark", dark_label, "moon")
    css = ' class="theme-toggle"' if theme == "system" else ""
    return f'<form{css} method="post" action="/lite/theme">{_next_field(next_url)}{buttons}</form>'


def _lang_toggle(lang: str, next_url: str) -> str:
    """No-JS language menu: a <details> disclosure — the summary is the same
    languages icon the SPA's popover trigger uses, and each item submits to
    /lite/lang to set the shared lite_lang cookie and redirect back. Works
    without JavaScript and scales to any number of locales; the items carry
    each language's endonym."""
    items = []
    for code in _LANGS:
        name = _LANG_NAMES[code]
        selected = code == lang
        current = ' aria-current="true"' if selected else ""
        check = _icon("check") if selected else ""
        items.append(
            f'<li><button name="v" value="{code}"{current}><span class="opt-check" aria-hidden="true">{check}</span>'
            f'<span lang="{code}">{esc(name)}</span></button></li>'
        )
    label = _t(lang, "languageTitle")
    return (
        f'<details class="lang-menu" name="header-menu"><summary class="icon-link"'
        f' title="{esc(label)}: {esc(_LANG_NAMES[lang])}"'
        f' aria-label="{esc(label)}: {esc(_LANG_NAMES[lang])}">{_icon("lang")}</summary>'
        f'<div class="lang-panel"><p class="popover-title">{esc(_t(lang, "language"))}</p>'
        f'<form method="post" action="/lite/lang">{_next_field(next_url)}'
        f'<ul class="lang-list">{"".join(items)}</ul></form></div></details>'
    )


def _is_es_pack(request: Request) -> bool:
    """Recognize the canonical Spanish Lite routes and the edge pack header."""
    path = request.url.path
    return path == "/es/lite" or path.startswith("/es/lite/") or request.headers.get("x-reikun-language-pack") == "es"


def _controls_lang(request: Request) -> str:
    """Spanish Lite starts in Spanish unless the visitor has a locale cookie."""
    if _is_es_pack(request) and not request.cookies.get(_LANG_COOKIE):
        return "es"
    return _read_lang(request)


_HOST_RE = re.compile(r"^(?:\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::\d{1,5})?$")
_WEB_BASE_HOST = (urlsplit(WEB_BASE_URL).hostname or "").lower() if WEB_BASE_URL else ""


def _allowed_host(host: str) -> bool:
    """Whether a client-stated host may appear in generated links.

    Accepts reikun.app and its subdomains, the WEB_BASE_URL host, and
    loopback/private-network addresses (local and LAN development), each with
    an optional port. Anything else comes from a header a direct caller can
    forge, so it must not reach publicly cached HTML.
    """
    lowered = host.lower()
    if not _HOST_RE.match(lowered):
        return False
    try:
        name = urlsplit(f"//{lowered}").hostname or ""
    except ValueError:  # "[1]" passes _HOST_RE but is no IPv6 address
        return False
    if name in {"reikun.app", "localhost"} or name.endswith(".reikun.app"):
        return True
    if _WEB_BASE_HOST and name == _WEB_BASE_HOST:
        return True
    try:
        addr = ipaddress.ip_address(name)
    except ValueError:
        return False
    return addr.is_loopback or addr.is_private or addr.is_unspecified


def _public_origin(request: Request) -> str:
    """The origin the visitor is actually using, for navigation links.

    The Worker states the original hostname in `x-reikun-host` because Cloud
    Run validates the `Host` header it receives. Local development has no such
    header, so fall back to `Host`. Never derive this from `request.base_url`:
    behind the Worker that is the Cloud Run host, not the public site.
    Lite pages are publicly cacheable, so a host outside `_allowed_host` is
    ignored (callers fall back to the canonical base) rather than reflected
    into shared copies of the markup.
    """
    forwarded = request.headers.get("x-reikun-host", "")
    host = (forwarded or request.headers.get("host", "")).split(",", 1)[0].strip()
    if not host or not _allowed_host(host):
        return ""
    lowered = host.lower()
    local = lowered == "localhost" or lowered.startswith(
        ("localhost:", "127.0.0.1", "[::1]", "0.0.0.0")
    )
    proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    if proto in {"http", "https"}:
        scheme = proto
    elif local:
        scheme = "http"
    elif forwarded or request.url.scheme == "https":
        # The Worker terminates TLS and proxies over HTTP; local proxies
        # state their scheme above so LAN development stays on http.
        scheme = "https"
    else:
        scheme = request.url.scheme
    return f"{scheme}://{host}"


def _spa_query(query: str, page_size: int) -> str:
    """A Lite pager query (`offset`, `n`) as the SPA's 0-based `page`."""
    params = dict(parse_qsl(query))
    params.pop("n", None)
    if (page := _int(params.pop("offset", ""), 0) // page_size) > 0:
        params["page"] = str(page)
    return urlencode(params)


def _full_switch_url(request: Request) -> str:
    """Map the current Lite page to its full-UI equivalent."""
    if _is_es_pack(request):
        base = f"{_public_origin(request) or _CANONICAL_BASE}/es"
        path = request.url.path.removeprefix("/es")
        if path == "/lite":
            return base
        if path == "/lite/search" and (q := request.query_params.get("q", "")):
            return f"{base}?q={quote(q, safe='')}"
        if path == "/lite/history":
            return f"{base}/history"
        if path == "/lite/etymology":
            query = _spa_query(request.url.query, 20)
            return f"{base}/etymology?{query}" if query else f"{base}/etymology"
        if path == "/lite/families":
            return f"{base}/families?{request.url.query}" if request.url.query else f"{base}/families"
        if path in {"/lite/verbs", "/lite/idioms"}:
            query = f"?{request.url.query}" if request.url.query else ""
            return f"{base}{path.removeprefix('/lite')}{query}"
        if path == "/lite/conjugations" and request.query_params.get("word"):
            return f"{base}/conjugations?word={quote(request.query_params['word'], safe='')}"
        return base
    if not WEB_BASE_URL:
        return ""
    # Prefer the host being browsed (localhost, LAN, preview) over the
    # configured production base; WEB_BASE_URL still gates the switch for
    # lite-only deployments that have no full UI.
    base = (_public_origin(request) or WEB_BASE_URL).rstrip("/")
    path = request.url.path
    query = request.url.query
    if path == "/lite":
        return base
    if path == "/lite/search":
        q = request.query_params.get("q", "")
        if q:
            return f"{base}/?q={quote(q, safe='')}"
        return base
    if path == "/lite/kanji/group":
        url = f"{base}/kanji-group"
        if query := _spa_query(query, 48):
            url += f"?{query}"
        return url
    if path == "/lite/kanji/random":
        return base
    if path.startswith("/lite/kanji/"):
        char = path[len("/lite/kanji/"):]
        url = f"{base}/kanji/{char}"
        if query:
            url += f"?{query}"
        return url
    if path == "/lite/conjugations":
        url = f"{base}/conjugations"
        if query:
            url += f"?{query}"
        return url
    if path == "/lite/kana":
        url = f"{base}/kana"
        if query:
            url += f"?{query}"
        return url
    if path == "/lite/loanwords":
        return f"{base}/loanwords"
    if path.startswith("/lite/loanwords/"):
        # SPA pages by ?page= (50/page); lite pages by ?offset= (item count).
        lw_lang = path.rsplit("/", 1)[-1]
        qs = f"lang={quote(lw_lang, safe='')}"
        if (off := _int(request.query_params.get("offset", ""), 0)) > 0:
            qs += f"&page={off // 50}"
        return f"{base}/loanwords?{qs}"
    if path == "/lite/about":
        return f"{base}/about"
    if path == "/lite/privacy":
        return f"{base}/privacy"
    if path == "/lite/history":
        return f"{base}/history"
    return base


def _edition_switch(request: Request) -> tuple[str, str]:
    """The cross-edition control: always the other pack's Lite *home*.

    A query belongs to the dictionary it was typed in — carrying `?q=azahar`
    over to the Japanese dictionary would search a Spanish word there. The
    variant switch (Lite ↔ full) stays context-aware; the edition switch
    deliberately starts fresh. Returns the URL and the other pack.
    """
    other_pack = "ja" if _is_es_pack(request) else "es"
    # Both editions share one host: Japanese /lite, Spanish /es/lite. Stay on
    # the origin the visitor used instead of sending localhost to production.
    origin = _public_origin(request) or _CANONICAL_BASE
    url = f"{origin}/lite" if other_pack == "ja" else f"{origin}/es/lite"
    return url, other_pack


def _controls(request: Request) -> str:
    """Top-right chrome row on every page, using links and native disclosures."""
    lang = _controls_lang(request)
    theme = _read_theme(request)
    next_url = _current_path(request)
    parts = []
    # Same six controls as the full UI, in the same order: other edition,
    # variant switch, history, status, appearance, language.
    edition_url, other_pack = _edition_switch(request)
    edition_label = "Try the Japanese dictionary" if other_pack == "ja" else "Try the Spanish dictionary"
    emblem = "/icons/emblem.svg" if other_pack == "ja" else "/icons/emblem-es.svg"
    parts.append(
        f'<a class="icon-link edition-switch" href="{esc(edition_url)}" data-edition="{other_pack}"'
        f' rel="noopener" title="{esc(edition_label)}" aria-label="{esc(edition_label)}">'
        f'<img class="edition-emblem" src="{emblem}" alt="" aria-hidden="true"></a>'
    )
    full_url = _full_switch_url(request)
    if full_url:
        label = _t(lang, "lite_fullSwitch")
        parts.append(
            '<a class="icon-link" href="' + esc(full_url) + '" rel="noopener"'
            f' title="{esc(label)}" aria-label="{esc(label)}">{_icon("full")}</a>'
        )
    history_url = "/es/lite/history" if other_pack == "ja" else "/lite/history"
    history_label = esc(_t(lang, "recentSearches"))
    current = ' aria-current="page"' if request.url.path.endswith("/lite/history") else ""
    parts.append(
        f'<a class="icon-link" href="{history_url}" title="{history_label}"'
        f' aria-label="{history_label}"{current}>{_icon("history")}</a>'
    )
    parts.append(_status_chip(lang, "es" if _is_es_pack(request) else "ja"))
    parts.extend((_theme_toggle(theme, next_url, lang), _lang_toggle(lang, next_url)))
    label = esc(_t(lang, "lite_headerControls"))
    return (
        f'<details class="controls" open><summary class="icon-link" title="{label}" aria-label="{label}">'
        f'{_icon("chevron-down")}</summary><div class="header-actions">{"".join(parts)}</div></details>'
    )


def _page(
    title: str,
    body: str,
    *,
    status_code: int = 200,
    cache: str | None = None,
    hero: bool = False,
    controls: str = "",
    theme: str = "system",
    lang: str = "en",
    furi: bool = True,
    translit: bool = False,
    canonical: str = "",
    noindex: bool = False,
    cache_lang: str | None = None,
    header_markup: str | None = None,
    brand_markup: str | None = None,
    footer_markup: str | None = None,
    description: str | None = None,
    status_pack: str = "ja",
    pack: str = "ja",
) -> HTMLResponse:
    canonical_href = f'{_CANONICAL_BASE}{"/es" if pack == "es" else ""}{esc(canonical)}' if canonical else ""
    head_extras = (
        f'<meta name="description" content="{esc(description or _t(lang, "lite_tagline"))}">\n'
        + (f'<link rel="canonical" href="{canonical_href}">\n' if canonical else "")
        + ('<meta name="robots" content="noindex">\n' if noindex else "")
    )
    document = f"""<!doctype html>
<html lang="{esc(lang)}" data-theme="{esc(theme)}" data-pack="{esc(pack)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{esc(title)} · Reikun Lite</title>
{head_extras}{_FONTS_LINK}<link rel="stylesheet" href="{_LITE_CSS_URL}">
</head>
<body>
<a class="skip-link" href="#main">{esc(_t(lang, "skipToContent"))}</a>
<div class="page-header">
{brand_markup if brand_markup is not None else ("" if hero else _header(False, lang, pack=pack))}
{controls}
</div>
<main id="main" tabindex="-1">
{header_markup if header_markup is not None else (_header(hero, lang, pack=pack) if hero else "")}
{body}
</main>
{footer_markup if footer_markup is not None else _FOOTER}
</body>
</html>"""
    # cache_lang is the visitor's UI language when it differs from the
    # rendered `lang` (e.g. /lite/privacy keeps English chrome but its
    # controls row still localizes) — the downgrade check must see it.
    if cache and (theme != "system" or (cache_lang or lang) != "en" or not furi or translit):
        # Cookie-specific markup (theme, language, hidden readings): shared
        # caches may ignore Vary: Cookie (Cloudflare does) and serve one
        # visitor's copy to another, so keep it to the browser.
        cache = cache.replace("public,", "private,", 1)
    ok, _, stale, _ = _status_state(status_pack)
    if cache and ok is not True:
        # The status chip is baked into the page: only share a copy that says
        # "Ready", never one that says "Offline" (or has not probed yet).
        cache = None
    headers = {"Cache-Control": cache or "no-store", "Vary": "Cookie"}
    response = HTMLResponse(document, status_code=status_code, headers=headers)
    if stale:
        # Probe the dictionary after the response is sent: the page never waits
        # on Qdrant, and the next view shows a fresh chip.
        response.background = BackgroundTask(_refresh_status, status_pack)
    return response


def _busy_page[R: Response](response: R) -> R:
    """Mark a 503 page as a retryable, uncacheable congestion answer."""
    response.headers["Retry-After"] = "1"
    response.headers["Cache-Control"] = "no-store"
    return response
@contextmanager
def _retryable() -> Generator[None]:
    """Report an unreachable Qdrant like a busy one: a retryable 503, not a 502."""
    try:
        yield
    except Exception as exc:
        if is_unreachable(exc):
            raise QdrantBusy("dictionary unreachable") from exc
        raise


def _error_page(
    title: str,
    message: str,
    status_code: int,
    theme: str = "system",
    controls: str = "",
    lang: str = "en",
) -> HTMLResponse:
    return _page(
        title,
        f'<h1>{esc(title)}</h1><p>{esc(message)}</p>',
        status_code=status_code,
        theme=theme,
        controls=controls,
        lang=lang,
        noindex=True,
    )


def _search_form(
    q: str = "",
    *,
    lang: str = "en",
    furi: bool = True,
    translit: bool = False,
    next_url: str = "/lite",
    autofocus: bool = False,
    show_examples: bool = False,
) -> str:
    """The search row, mirroring the SPA: input, then Search, random kanji
    (a plain ``formaction`` redirect target, no JS), transliteration toggle, and
    the furigana toggle (buttons associated with a separate POST form).
    Dimmed styling marks toggled-off controls."""
    focus = " autofocus" if autofocus else ""
    translit_title = _t(lang, "translitOn" if translit else "translitOff")
    translit_button = (
        f'<button class="btn translit{" off" if not translit else ""}" form="reading-options"'
        f' formaction="/lite/transliterate" title="{esc(translit_title)}">'
        f'{esc(_t(lang, "lite_translitLabel"))}</button>'
    )
    toggle_title = _t(lang, "furiganaShown" if furi else "furiganaHidden")
    kana_button = (
        f'<button class="btn furi{" off" if not furi else ""}" form="reading-options"'
        f' formaction="/lite/furigana" title="{esc(toggle_title)}">{esc(_t(lang, "lite_furiganaLabel"))}</button>'
    )
    search_btn = esc(_t(lang, "search"))
    random_label = esc(_t(lang, "lite_randomKanjiLabel"))
    if show_examples:
        hint_key = "translitHint" if translit else "hint"
    else:
        hint_key = "translitPlaceholder" if translit else "searchPlaceholder"
    ph = esc(_t(lang, hint_key))
    return f"""<form id="reading-options" method="post" hidden>{_next_field(next_url)}</form>
<form class="search" action="/lite/search" method="get" role="search">
<div class="search-pair"><input type="search" name="q" value="{esc(q)}"
placeholder="{ph}" aria-label="{search_btn}"{focus}>
<button type="submit">{search_btn}</button></div>
<button type="submit" formaction="/lite/kanji/random" title="{random_label}">{random_label}</button>
{translit_button}{kana_button}
</form>{f'<p class="search-caption">{esc(_t(lang, "translitSearchNotice"))}</p>' if translit else ""}"""


# ── Search ───────────────────────────────────────────────────────────────────

# Same defaults as the main UI: one query box, the auto pipeline, fixed page size.
_SEARCH_COUNT = 10


@router.get("/lite", response_class=HTMLResponse)
@router.get("/lite/", response_class=HTMLResponse)
def lite_home(request: Request) -> HTMLResponse:
    lang = _read_lang(request)
    furi = _read_furi(request)
    translit = _read_translit(request)
    form = _search_form(
        furi=furi, translit=translit, lang=lang, next_url=_current_path(request), autofocus=True,
        show_examples=True,
    )
    label = f'<p class="pills-label">{esc(_t(lang, "exampleSearches"))}</p>'
    pills = "".join(
        f'<a class="pill" rel="nofollow" href="{_href("/lite/search", q=entry)}">'
        f'{esc(entry)}</a>' for entry in _EXAMPLES
    )

    # Browse tiles — same four destinations as the SPA homepage grid, drawn
    # from the same subset icon font as the top-right controls.
    # The kana tile carries the Plex JP あ directly (like the SPA) — no icon
    # glyph needed; the subset font stays for the chrome controls.
    browse_tiles = (
        ("/lite/kanji/group", {}, "book-open-text", "browseKanji", "browseKanjiDesc"),
        ("/lite/loanwords", {}, "import", "browseLoanwords", "browseLoanwordsDesc"),
        ("/lite/loanwords/wasei", {}, "blend", "loanwordsWaseiTitle", "browseWaseiDesc"),
        ("/lite/kana", {}, "kana", "browseKana", "browseKanaDesc"),
    )
    def _tile(path, params, icon, name_key, desc_key):
        icon_html = (
            '<span class="browse-icon tile-kana" lang="ja" aria-hidden="true">あ</span>'
            if icon == "kana"
            else f'<span class="browse-icon">{_icon(icon)}</span>'
        )
        return f'<a class="browse-tile" href="{_href(path, **params)}">' + icon_html + (
            f'<span class="browse-name">{esc(_t(lang, name_key))}</span>'
            f'<span class="browse-desc">{esc(_t(lang, desc_key))}</span></a>'
        )

    browse = (
        f'<p class="pills-label">{esc(_t(lang, "browse"))}</p>'
        '<div class="browse-grid">'
        + "".join(_tile(p_, prm, ic, nk, dk) for p_, prm, ic, nk, dk in browse_tiles)
        + "</div>"
    )

    body = f"""{form}
{label}
<div class="pills">{pills}</div>
{browse}"""
    return _page(
        _t(lang, "search"),
        body,
        hero=True,
        controls=_controls(request),
        theme=_read_theme(request),
        lang=lang,
        translit=translit,
        canonical="/lite/",
    )


@router.get("/lite/search", response_class=HTMLResponse, dependencies=[_search_limit])
def lite_search(
    background: BackgroundTasks,
    request: Request,
    q: str = "",
    log: str = Query("1", include_in_schema=False),
) -> Response:
    lang = _read_lang(request)
    translit = _read_translit(request)
    query = q.strip()
    if not has_content(query):
        query = ""
    if not query:
        return _page(
            _t(lang, "search"),
            '<h1 class="sr-only">' + esc(_t(lang, "search")) + "</h1>"
            + _search_form(
                lang=lang, furi=_read_furi(request), translit=translit,
                next_url=_current_path(request), autofocus=True,
            ),
            controls=_controls(request),
            theme=_read_theme(request),
            lang=lang,
            translit=translit,
            noindex=True,
        )
    furi = _read_furi(request)
    theme = _read_theme(request)
    current = _current_path(request)

    def _finish(status: int, body: str, title: str) -> Response:
        page = _page(
            title, body, status_code=status, theme=theme, controls=_controls(request),
            lang=lang, translit=translit, noindex=True,
        )
        return _remember(page, request, query, pack="ja")

    try:
        # Heuristic rewrite only: a Lite session is AI-free by construction,
        # whatever QUERY_REWRITE the deployment configured for the SPA.
        with _retryable():
            resp = search(query, _SEARCH_COUNT, "auto", rewrite_mode="heuristic", transliterate=translit)
    except QdrantBusy:
        logger.warning("lite search: dictionary busy")
        busy = _finish(
            503,
            f'<p class="warn">{esc(_t(lang, "lite_searchUnavailable"))}</p>'
            f'<p><a href="{_href("/lite/search", q=query)}">{esc(_t(lang, "retry"))}</a></p>',
            _t(lang, "lite_searchUnavailable"),
        )
        return _busy_page(busy)
    except Exception:
        logger.exception("lite search failed")
        return _finish(
            502,
            f'<p class="warn">{esc(_t(lang, "lite_searchUnavailable"))}</p>'
            f'<p><a href="{_href("/lite/search", q=query)}">{esc(_t(lang, "retry"))}</a></p>',
            _t(lang, "lite_searchUnavailable"),
        )

    if _flag(log) and not is_head_request(request):
        record_search(resp, query, _SEARCH_COUNT)
        if is_kanji(query):
            background.add_task(telemetry().kanji_lookup, query, source="lite")

    body = (
        _search_form(query, lang=lang, furi=furi, translit=translit, next_url=current)
        + _results_html(request, query, resp, lang)
    )
    return _finish(200, body, _t(lang, "lite_resultsTitle", query=query))


def is_lite_path(path: str) -> bool:
    """Paths served by the lite routers (both editions)."""
    return any(path == base or path.startswith(base + "/") for base in ("/lite", "/es/lite"))


def http_error_page(request: Request, status_code: int, detail: str, headers: Mapping[str, str] | None) -> HTMLResponse:
    """HTML for an HTTPException raised on a lite path (rate limit, rejected
    preference form, unknown route): lite visitors never see a JSON body.
    The exception's headers (Retry-After) are kept."""
    lang = _controls_lang(request)
    try:
        title = HTTPStatus(status_code).phrase
    except ValueError:
        title = "Error"
    if _is_es_pack(request):
        from app.lite.es import _render_page  # es imports this module
        body = f'<h1>{esc(title)}</h1><p>{esc(detail or title)}</p>'
        response = _render_page(request, title, body, status_code=status_code)
    else:
        response = _error_page(title, detail or title, status_code, _read_theme(request), _controls(request), lang)
    if headers:
        response.headers.update(headers)
    return response


async def _preference_fields(request: Request) -> dict[str, str]:
    """Only accept native URL-encoded POST bodies, bounded by the app body limit."""
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Cross-site preference change")
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Expected a URL-encoded form")
    try:
        return dict(parse_qsl((await request.body()).decode(), max_num_fields=4))
    except ValueError as exc:
        raise HTTPException(400, "Invalid preference form") from exc


_preference_form = Depends(_preference_fields)


@router.post("/lite/transliterate")
def lite_transliterate(request: Request, fields: dict[str, str] = _preference_form) -> Response:
    """Flip the romaji transliteration preference cookie, then go back where we came from."""
    response = RedirectResponse(_safe_next(fields.get("next")), status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        _TRANSLIT_COOKIE,
        "0" if _read_translit(request) else "1",
        max_age=_COOKIE_MAX_AGE,
        samesite="lax",
        secure=_secure_cookie(request),
    )
    return response


@router.post("/lite/furigana")
def lite_furigana(request: Request, fields: dict[str, str] = _preference_form) -> Response:
    """Flip the furigana preference cookie, then go back where we came from —
    the no-JS furigana toggle behind the Furigana button in the search row."""
    response = RedirectResponse(_safe_next(fields.get("next")), status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        _FURI_COOKIE,
        "0" if _read_furi(request) else "1",
        max_age=_COOKIE_MAX_AGE,
        samesite="lax",
        secure=_secure_cookie(request),
    )
    return response


@router.post("/lite/theme")
def lite_theme(request: Request, fields: dict[str, str] = _preference_form) -> Response:
    """Set the theme-choice cookie, then redirect back — the no-JS theme picker
    along the top of every lite page. Only light/dark exist; without a cookie
    the page follows the system preference, so unknown values leave it alone."""
    response = RedirectResponse(_safe_next(fields.get("next")), status_code=303, headers={"Cache-Control": "no-store"})
    v = fields.get("v", "")
    if v in _THEMES:
        response.set_cookie(
            _THEME_COOKIE, v,
            max_age=_COOKIE_MAX_AGE, samesite="lax", secure=_secure_cookie(request),
            domain=_shared_cookie_domain(request),
        )
        _clear_legacy_host_cookie(response, _THEME_COOKIE, request)
    return response


@router.post("/lite/lang")
def lite_lang(request: Request, fields: dict[str, str] = _preference_form) -> Response:
    """Set the interface-language cookie, then redirect back — the no-JS
    language toggle in the controls row. The SPA mirrors this same cookie
    (web/src/lib/i18n.svelte.ts), so one choice follows you across variants."""
    response = RedirectResponse(_safe_next(fields.get("next")), status_code=303, headers={"Cache-Control": "no-store"})
    v = fields.get("v", "")
    if v in _LANGS:
        response.set_cookie(
            _LANG_COOKIE, v,
            max_age=_COOKIE_MAX_AGE, samesite="lax", secure=_secure_cookie(request),
            domain=_shared_cookie_domain(request),
        )
        _clear_legacy_host_cookie(response, _LANG_COOKIE, request)
    return response


def _clear_history_form(next_url: str, lang: str) -> str:
    return (
        f'<form class="clear-history" method="post" action="/lite/recent/clear">{_next_field(next_url)}'
        f'<button>{esc(_t(lang, "clear"))}</button></form>'
    )


@router.get("/lite/history", response_class=HTMLResponse)
def lite_history(request: Request) -> HTMLResponse:
    """Show cookie-specific queries on a dedicated, non-cacheable page."""
    lang = _read_lang(request)
    title = _t(lang, "recentSearches")
    recent = _read_recent(request, pack="ja")
    body = f'<h1>{esc(title)}</h1>'
    if recent:
        # Plain pills, same as the pinned searches below the Lite search box.
        items = "".join(
            f'<a class="pill" rel="nofollow" href="{_href("/lite/search", q=query)}">'
            f'{esc(query)}</a>' for query in recent
        )
        label = esc(_t(lang, "recentSearches"))
        body += (
            f'<div class="pills" aria-label="{label}">{items}</div>'
            f'{_clear_history_form("/lite/history", lang)}'
        )
    else:
        body += f'<p>{esc(_t(lang, "noRecentSearches"))}</p>'
    return _page(title, body, theme=_read_theme(request), controls=_controls(request), lang=lang, noindex=True)


@router.post("/lite/recent/clear")
def lite_recent_clear(request: Request, fields: dict[str, str] = _preference_form) -> Response:
    """Write an empty list to the shared cookie. Deleting the cookie would
    make the SPA fall back to its localStorage copy and restore the history."""
    next_url = _safe_next(fields.get("next"))
    pack = "es" if urlsplit(next_url).path == "/es/lite/history" else "ja"
    response = RedirectResponse(next_url, status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        _RECENT_COOKIES[pack], "[]", max_age=_COOKIE_MAX_AGE, samesite="lax", secure=_secure_cookie(request),
    )
    return response


def _secure_cookie(request: Request) -> bool:
    """First-party preference cookies don't need HttpOnly (the SPA reads them),
    but in production they must ride HTTPS. Behind the Worker and Cloud Run
    the app itself is reached over plain HTTP (uvicorn only trusts proxy
    headers from loopback), so the edge's X-Forwarded-Proto counts too. A
    spoofed header can only add Secure to the sender's own cookie."""
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded == "https"


def _remember[R: Response](response: R, request: Request, term: str, *, pack: str) -> R:
    """Record the lookup in the edition's shared Full/Lite history."""
    cookie = _RECENT_COOKIES[pack]
    response.set_cookie(
        cookie,
        _recent_cookie_value(request.cookies.get(cookie, ""), term),
        max_age=_COOKIE_MAX_AGE,
        samesite="lax",
        secure=_secure_cookie(request),
    )
    return response


def _shared_cookie_domain(request: Request) -> str | None:
    """Make a shared preference cookie visible to both editions and variants.

    Both editions share one canonical host (`www.reikun.app`), so a host-only
    cookie already spans full and Lite. A parent-domain cookie also covers the
    legacy `es.reikun.app` redirect host and any future subdomain. Local/dev
    hosts stay host-only (browsers reject Domain=reikun.app on localhost).
    """
    # The edge proxy drops `host` (Cloud Run validates its own), so it states
    # the original hostname in x-reikun-host. Fall back to `host` for direct
    # callers and local dev.
    host = (request.headers.get("x-reikun-host") or request.headers.get("host", "")).split(":", 1)[0].lower()
    return "reikun.app" if host == "reikun.app" or host.endswith(".reikun.app") else None


def _clear_legacy_host_cookie(response: Response, name: str, request: Request) -> None:
    """Drop the pre-Domain, host-only copy of a shared preference cookie.

    A Domain-scoped Set-Cookie cannot overwrite a host-only cookie — the
    browser keeps both — so a stale value from an older visit would still be
    sent back and could shadow the newer shared choice when Lite reads it.
    Deletion is scoped to the current host, leaving the Domain cookie intact.
    """
    if _shared_cookie_domain(request):
        response.delete_cookie(name, path="/", samesite="lax")


def _flag(value: str) -> bool:
    """A no-JS boolean query parameter: anything but an explicit off value
    is on, so a malformed value never turns into a JSON 422 page."""
    return value.strip().lower() not in {"0", "false", "no", "off"}


def _int(value: str, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default



def _read_furi(request: Request) -> bool:
    """Furigana is on unless the preference cookie says otherwise."""
    return request.cookies.get(_FURI_COOKIE, "1") != "0"


def _read_translit(request: Request) -> bool:
    """Romaji transliteration is off unless the preference cookie says otherwise."""
    return request.cookies.get(_TRANSLIT_COOKIE, "0") == "1"


def _read_theme(request: Request) -> str:
    """No cookie → system (prefers-color-scheme decides); an explicit choice
    pins the palette. Old "oled" cookies resolve to dark."""
    value = request.cookies.get(_THEME_COOKIE, "")
    if value in ("dark", "oled"):
        return "dark"
    return "light" if value == "light" else "system"


def _read_lang(request: Request) -> str:
    """Interface language — English unless the shared cookie names another."""
    value = request.cookies.get(_LANG_COOKIE, "")
    return value if value in _LANGS else "en"


def _utf8_safe(item: str) -> bool:
    # The writers never store one, but an old or hand-crafted cookie can carry
    # a lone UTF-16 surrogate (JSON "\ud83d"): it parses fine and then blows up
    # encoding the response — a persistent /lite crash until the cookie is
    # cleared. Defensive: drop what can't survive UTF-8.
    try:
        item.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _read_recent(request: Request, *, pack: str) -> list[str]:
    try:
        value = json.loads(unquote(request.cookies.get(_RECENT_COOKIES[pack], "") or "[]"))
    except Exception:
        return []
    if not isinstance(value, list):
        return []
    # Deduped like the web reader (web/src/lib/recent.ts normalize()): a list
    # written by an older build may hold a duplicate, which would render twice
    # in the pills. The list is newest-first, so keeping the *first* occurrence
    # keeps the most recent — then the cap closes over the deduped list.
    return list(dict.fromkeys(
        item for item in value
        if isinstance(item, str) and 0 < len(item) <= _RECENT_MAX_CHARS and _utf8_safe(item)
    ))[:MAX_RECENT]


def _recent_cookie_value(current: str, query: str) -> str:
    """Most-recent-first, de-duplicated, capped — the same shape
    web/src/lib/recent.ts writes. The shared cookie is read by both variants,
    so keep the percent-encoded value inside the budget: drop stale entries
    (oldest first) and over-long inputs instead of risking the browser's
    cookie-size limit, which would silently lose the whole list."""
    try:
        previous = [item for item in json.loads(unquote(current or "[]")) if isinstance(item, str)]
    except Exception:
        previous = []
    items = [item for item in previous if item != query and 0 < len(item) <= _RECENT_MAX_CHARS]
    # Only prepend the fresh entry if it alone fits the budget — an over-long
    # paste must not produce a Set-Cookie the browser rejects wholesale.
    if 0 < len(query) <= _RECENT_MAX_CHARS:
        single = quote(json.dumps([query], separators=(",", ":")), safe="")
        if len(single) <= _RECENT_COOKIE_BUDGET:
            items.insert(0, query)
    items = list(dict.fromkeys(items))[:MAX_RECENT]
    encoded = quote(json.dumps(items, separators=(",", ":")), safe="")
    while len(encoded) > _RECENT_COOKIE_BUDGET and len(items) > 1:
        items.pop()  # oldest last
        encoded = quote(json.dumps(items, separators=(",", ":")), safe="")
    return encoded


def _current_path(request: Request) -> str:
    # Keep the original (already percent-encoded) form of the URL so it can be
    # round-tripped through the `next` form field without being
    # double-encoded (urlencode turns a literal '+' into '%2B').
    if request.url.query:
        return f"{request.url.path}?{request.url.query}"
    return request.url.path


def _safe_next(next_url: str | None) -> str:
    # Local-only redirects: either pack's Lite path may carry a query, never a domain.
    if next_url and (next_url.startswith("/lite") or next_url.startswith("/es/lite")) and not next_url.startswith("//"):
        return next_url
    return "/lite"


def _results_html(request: Request, query: str, resp: SearchResponse, lang: str) -> str:
    """Result list styled like the SPA: caption → Sentence Breakdown chips →
    entry cards. A single-kanji query pins the full kanji card on top, and the
    message texts mirror the SPA's i18n strings."""
    furi = _read_furi(request)
    rewrite = resp.rewrite
    parts: list[str] = []

    if rewrite.changed and rewrite.query and rewrite.query != query:
        parts.append(
            f'<p class="muted">{esc(_t(lang, "searchedForBefore"))}<b>{esc(rewrite.query)}</b>'
            f'{esc(_t(lang, "searchedForAfter"))}</p>'
        )

    too_long_raw = resp.meta.get("too_long")
    too_long = too_long_raw if isinstance(too_long_raw, int) else None
    if too_long:
        shown = query if len(query) <= 24 else f"{query[:24]}…"
        key = "tooLongJa" if too_long == MAX_JA_QUERY_CHARS else "tooLong"
        parts.append(f'<p class="warn">{esc(_t(lang, key, shown=shown, max=_fmt_count(too_long, lang)))}</p>')

    char = query if is_kanji(query) else ""
    if char:
        try:
            card = kanji_card(char, strokes=True)
        except _KANJI_TABLE_ERRORS:
            # The word results still render; only the pinned card is lost.
            logger.exception("kanji metadata table unavailable")
            card = None
        if card:
            # The pinned card for a single-kanji query: no action row — the
            # search header above already has Search / Random kanji / Furigana.
            parts.append(_kanji_body(request, card))

    raw_segments = cast("tuple[dict, ...] | None", dict(resp.meta).pop("segments", None))
    if raw_segments and len(raw_segments) > 1:
        chips = []
        approx = False
        for raw in raw_segments:
            chip = segment_chip(raw)
            approx = approx or bool(chip.get("approx"))
            href = _href("/lite/search", q=chip["text"])
            title = f'{chip["gloss"]} ({chip["reading"]})' if chip["gloss"] else chip["reading"]
            chips.append(
                f'<a class="seg{" approx" if chip.get("approx") else ""}" href="{href}" title="{esc(title)}">'
                f'<span class="seg-word" lang="ja">{_ruby(chip["ruby"], furi)}</span>'
                f'<span class="seg-mean">{esc(chip["gloss"])}</span></a>'
            )
        approx_badge = f' <span class="badge">{esc(_t(lang, "approximate"))}</span>' if approx else ""
        parts.append(
            '<div class="seg-card"><div class="seg-header">'
            f'<p class="seg-title"><span>{esc(_t(lang, "breakdown"))}</span>{approx_badge}</p>'
            f'<span class="stats-meta">{esc(_t(lang, "breakdownHint"))}</span>'
            '</div>'
            f'<div class="seg-row">{"".join(chips)}</div></div>'
        )

    results = resp.results
    if results:
        if len(results) == 1:
            noun = _t(lang, "entryOne")
        else:
            noun = _t(lang, "entryMany", count=_fmt_count(len(results), lang))
        parts.append(
            f'<p class="stats-line"><span class="stats-count">{esc(noun)}</span>'
            f'<span class="stats-meta">{esc(_fmt_count(int(resp.latency_ms or 0), lang))} ms</span></p>'
        )
        parts.extend(_result_card(query, result, furi, lang) for result in results)
    elif not too_long:
        if char:
            parts.append(f'<p class="warn">{esc(_t(lang, "notAWord", char=char))}</p>')
        else:
            parts.append(f'<p>{esc(_t(lang, "nothingFound"))}</p>')

    return "".join(parts)


# Coarse POS/misc tags → i18n keys (built by scripts/ja/build_chunks.py). Misc
# renders tier-1 union-safe labels only; tier-2 register/name tags are
# capture-only until the sense-aware restructure.
_POS_LABEL_KEYS = {
    "verb": "posVerb", "adj-i": "posAdjI", "adj-na": "posAdjNa",
    "noun": "posNoun", "adv": "posAdv", "phrase": "posPhrase",
    "intj": "posIntj", "other": "posOther",
}
_MISC_LABEL_KEYS = {
    "on-mim": "miscOnom", "kana": "kana", "abbr": "miscAbbr", "idiom": "miscIdiom",
}
# ke_inf per-form labels → i18n keys (codes from scripts/ja/build_chunks.py).
_KE_INF_KEYS = {
    "sK": "variantSearchOnly", "rK": "variantRare", "oK": "variantOldForm",
    "ateji": "variantAteji", "io": "variantIrregularOkurigana",
    "iK": "variantIrregularKanji", "ik": "variantIrregularKana",
}


def _sense_block(sense: dict, si: int, entry_id, lang: str) -> str:
    """One JMdict sense: glosses, its own pos/misc/dial badges, usage note,
    typed xrefs (deep-linking to the target entry+sense) and examples.
    ``id="r<entry>-s<n>"`` is the fragment target for xref deep links —
    lite is no-JS, so the browser's native fragment scroll does the work."""
    sid = f' id="r{esc(entry_id)}-s{si + 1}"' if entry_id is not None else ""
    parts = [f'<div class="sense-block"{sid}>']
    glosses = sense.get("glosses") or []

    badges = [
        f'<span class="badge pos">{esc(_t(lang, _POS_LABEL_KEYS[tag]))}</span>'
        for tag in (sense.get("pos") or [])[:3]
        if tag in _POS_LABEL_KEYS
    ]
    misc_shown = 0
    for tag in sense.get("misc") or []:
        if tag in _MISC_LABEL_KEYS:
            badges.append(f'<span class="badge misc">{esc(_t(lang, _MISC_LABEL_KEYS[tag]))}</span>')
            misc_shown += 1
            if misc_shown >= 3:
                break
    badges.extend(
        f'<span class="badge dial" title="{esc(_t(lang, "dialect"))}">{esc(d.get("name") or "")}</span>'
        for d in (sense.get("dial") or [])
    )
    # Glosses and badges share one line — badges right-align like the
    # `common` marker on the headword row, keeping the block compact.
    line = ""
    if glosses:
        line += f'<p class="sense-glosses">{esc("; ".join(glosses))}</p>'
    if badges:
        line += f'<p class="sense-badges">{" ".join(badges)}</p>'
    if line:
        parts.append(f'<div class="sense-line">{line}</div>')

    # Sense-level form restrictions (JMdict stagk/stagr): this meaning only
    # applies to the listed written forms / readings.
    sense_var_notes = []
    if stagk := sense.get("stagk") or []:
        sense_var_notes.append(
            esc(_t(lang, "senseWrittenOnly", forms=" · ".join(stagk))))
    if stagr := sense.get("stagr") or []:
        sense_var_notes.append(
            esc(_t(lang, "senseReadOnly", readings=" · ".join(stagr))))
    if sense_var_notes:
        parts.append(f'<p class="sense-variants">{" ".join(sense_var_notes)}</p>')

    if sinf := sense.get("s_inf") or []:
        parts.append(f'<p class="sense-note" lang="en">{esc(" ".join(sinf))}</p>')

    xrefs = sense.get("xrefs") or []
    xref_ants = [x for x in xrefs if x.get("type") == "ant"]
    xref_sees = [x for x in xrefs if x.get("type") != "ant"][:6]
    if xref_ants or xref_sees:
        groups = []
        for label_key, xs, ant in (
            ("antonyms", xref_ants, True),
            ("seeAlso", xref_sees, False),
        ):
            if not xs:
                continue
            chips = " ".join(
                f'<a class="chip{" xref-ant" if ant else ""}" href="{_xref_href(x)}">'
                f'<span lang="ja">{esc(x.get("text") or "")}'
                + (
                    f'<sup class="xref-sno">{esc(str(x["sno"]))}</sup>'
                    if x.get("sno")
                    else ""
                )
                + '</span></a>'
                for x in xs
            )
            groups.append(
                f'<span class="xref-label">{esc(_t(lang, label_key))}</span>{chips}')
        parts.append(f'<div class="xref-row">{"".join(groups)}</div>')

    parts.extend(_ja_example(example) for example in (sense.get("examples") or [])[:3])
    parts.append("</div>")
    return "".join(parts)


def _ja_example(example: dict) -> str:
    japanese = esc(example.get("japanese") or "")
    english = example.get("english")
    tatoeba_id = example.get("tatoeba_id")
    translation = f'<p class="muted" lang="en">{esc(english)}</p>' if english else ""
    source = (
        f'<p class="muted"><a href="https://tatoeba.org/en/sentences/show/{tatoeba_id}" '
        f'target="_blank" rel="noopener noreferrer">Tatoeba #{tatoeba_id}</a></p>'
        if isinstance(tatoeba_id, int) and tatoeba_id > 0 else ""
    )
    return f'<div class="example"><p lang="ja">{japanese}</p>{translation}{source}</div>'


def _xref_href(x: dict) -> str:
    """Search link for an xref chip; appends the #r<seq>-s<sno> fragment so
    the browser lands on the target entry's sense block natively (no JS)."""
    href = _href("/lite/search", q=x.get("text") or "")
    try:
        seq = int(str(x.get("seq") or 0))
    except (TypeError, ValueError):
        seq = None
    if seq:
        sno = x.get("sno")
        try:
            sno = int(str(sno)) if sno else None
        except (TypeError, ValueError):
            sno = None
        href += f"#r{seq}" + (f"-s{sno}" if sno else "")
    return href


def _result_card(query: str, result: dict, furi: bool, lang: str) -> str:
    """One entry card, structured like the web UI's ResultCard: headword,
    per-sense gloss/badge/note/xref/example blocks, etymology, inflection
    note, conjugations link, kanji links and related words. No collapsed
    sections — everything visible."""
    head = result.get("kanji_form") or result.get("reading") or result.get("text") or ""
    readings = result.get("readings") or []
    kanji_forms = result.get("kanji_forms") or []

    badges = [f'<span class="badge">{esc(_t(lang, "common"))}</span>'] if result.get("is_common") else []
    common = " ".join(badges)
    entry_id = result.get("id")
    anchor = f' id="r{esc(entry_id)}"' if entry_id is not None else ""
    head_html = _ruby(furigana_parts(head, result.get("reading")), furi)

    inflection = result.get("inflection")
    inflection_note = ""
    if inflection:
        inflection_note = (
            f'<p class="inflection-bar">'
            f'{_t(lang, "lite_inflectionNote", query=esc(query), form=esc(inflection), head=esc(head))}</p>'
        )

    parts = [f'<article class="entry"{anchor}><h2>{head_html} {common}</h2>']
    senses = result.get("senses") or []
    if senses:
        for si, sense in enumerate(senses):
            parts.append(_sense_block(sense, si, entry_id, lang))
    else:
        meanings = result.get("meanings") or []
        if meanings:
            parts.append(f'<p class="gloss">{esc("; ".join(meanings[:6]))}</p>')
    # Etymology line ("From Portuguese — espada"): JMdict-authored English,
    # rendered like the glosses — no i18n keys. The source form carries its
    # BCP-47 lang tag so it reads as its real language.
    etym_sources = enrich_lsource(result.get("lsource"))
    if etym_sources:
        etym_html = "; ".join(
            (
                f'<a class="etym-link" href="/lite/loanwords/'
                f'{quote("wasei" if src.get("wasei") else src["lang"], safe="")}">'
                f'{esc(src["label"])}</a>'
                if src.get("lang")
                else esc(src["label"])
            )
            + (
                f' — <span class="etym-src" lang="{esc(src["tag"])}">{esc(src["text"])}</span>'
                if src["text"]
                else ""
            )
            for src in etym_sources
        )
        parts.append(f'<p class="etymology">{etym_html}</p>')
    parts.append(inflection_note)

    # Conjugations live on their own page, reached by click (like /conjugations in the SPA).
    inflections = result.get("inflected_forms") or []
    if inflections and head:
        conj = _href("/lite/conjugations", word=head, reading=result.get("reading"))
        parts.append(
            f'<p class="conj-link"><a href="{conj}">{esc(_t(lang, "lite_conjLink", count=len(inflections)))}</a></p>'
        )

    kanji_chars = kanji_in(head)
    if kanji_chars:
        links = " ".join(
            f'<a class="kanji-link" href="{_href("/lite/kanji/" + quote(char, safe=""))}">'
            f"{esc(char)}</a>"
            for char in kanji_chars
        )
        parts.append(f'<p class="reading-note">{esc(_t(lang, "kanjiBold"))}: {links}</p>')

    # Variant forms: JMdict's reading→kanji bindings (re_restr/re_nokanji)
    # plus per-form ke_inf labels — which spelling goes with which reading.
    variants = result.get("variants") or {}
    vforms = variants.get("forms") or []
    if vforms:
        chips = []
        for f in vforms:
            form = f.get("form") or ""
            tags = "".join(
                f'<span class="v-tag">{esc(_t(lang, _KE_INF_KEYS[c]))}</span>'
                for c in (f.get("labels") or []) if c in _KE_INF_KEYS
            )
            bound = f.get("readings") or []
            read_html = (
                f' <span class="v-read">— {esc(" · ".join(bound))}</span>'
                if bound else ""
            )
            chips.append(
                f'<a class="variant-chip" href="{_href("/lite/search", q=form)}"'
                f' title="{esc(_t(lang, "searchWord", word=form))}">'
                f'<span class="v-form" lang="ja">{esc(form)}</span>'
                f'{tags}{read_html}</a>')
        # Unrestricted readings apply to every form; the primary reading is
        # already in the headword, so only alternates earn the shared line.
        shared = [
            r for r in (variants.get("readings") or [])
            if r and r != result.get("reading")
        ]
        for label_key, reads in (
            ("variantReadAs", shared),
            ("variantKanaOnly", variants.get("kana_only") or []),
        ):
            if not reads:
                continue
            chips.append(
                f'<span class="variant-note">{esc(_t(lang, label_key))}</span>')
            chips.extend(
                f'<a class="variant-chip v-read-chip" lang="ja"'
                f' href="{_href("/lite/search", q=r)}"'
                f' title="{esc(_t(lang, "searchWord", word=r))}">{esc(r)}</a>'
                for r in reads
            )
        parts.append(
            f'<div class="variants"><p class="variants-title">'
            f'{esc(_t(lang, "variantsTitle"))}</p>'
            f'<div class="variant-chips">{"".join(chips)}</div></div>')

    # Related words sit directly under the headword (no collapse), as in the web UI.
    forms = (head, *kanji_forms, *readings)
    related = related_words(forms, forms) if head else []
    if related:
        chips = " ".join(
            f'<a class="chip" href="{_href("/lite/search", q=word.get("kanji_form") or word.get("reading"))}">'
            f'{_ruby(word.get("ruby") or [], furi)} <span class="muted">{esc(word.get("gloss"))}</span></a>'
            for word in related
        )
        parts.append(
            f'<div class="related-row" aria-label="{esc(_t(lang, "relatedWords"))}">{chips}</div>'
        )

    if not senses:
        examples = "".join(_ja_example(example) for example in (result.get("example_sentences") or [])[:3])
        if examples:
            parts.append(f'<div class="example-section">{examples}</div>')

    parts.append("</article>")
    return "".join(parts)


# ── Conjugations ─────────────────────────────────────────────────────────────

@router.get("/lite/conjugations", response_class=HTMLResponse, dependencies=[_search_limit])
def lite_conjugations(request: Request, word: str = "", reading: str = "") -> Response:
    """Conjugation table for one word — the target of the result card's
    "Conjugations (n)" link, mirroring the SPA's /conjugations page.

    The SPA passes pre-loaded rows through navigation state and falls back to
    a search when it lands there directly (bookmark, shared link). A static
    page has no navigation state, so it always does that second path: search
    the word (n=3, same as the SPA), take the entry whose dictionary form
    matches, and render its rows. `reading` only sharpens the heading."""
    theme = _read_theme(request)
    lang = _read_lang(request)
    word = word.strip()
    if not word:
        return _page(
            _t(lang, "conjugations"),
            f'<div class="conj-page"><h1>{esc(_t(lang, "conjugations"))}</h1>'
            f'<p class="muted">{esc(_t(lang, "lite_conjNoWord"))}</p></div>',
            controls=_controls(request),
            theme=theme,
            lang=lang,
            canonical="/lite/conjugations",
        )
    try:
        with _retryable():
            resp = search(word, 3, "auto", rewrite_mode="off")
    except QdrantBusy:
        logger.warning("lite conjugations: dictionary busy")
        return _busy_page(_error_page(
            _t(lang, "lite_lookupUnavailable"),
            _t(lang, "lite_searchUnavailable"),
            503,
            theme,
            _controls(request),
            lang,
        ))
    except Exception:
        logger.exception("lite conjugations failed")
        return _error_page(
            _t(lang, "lite_lookupUnavailable"),
            _t(lang, "lite_searchUnavailable"),
            502,
            theme,
            _controls(request),
            lang,
        )

    rows = None
    headword = word
    for match in resp.results:
        if (match.get("inflected_forms") or []) and word in (match.get("kanji_form"), match.get("reading")):
            rows, headword = match["inflected_forms"], match.get("kanji_form") or match.get("reading") or word
            break
    if rows is None:  # exact form not first: first entry that ships a table wins
        for match in resp.results:
            if match.get("inflected_forms"):
                rows, headword = match["inflected_forms"], match.get("kanji_form") or match.get("reading") or word
                break
    if not rows:
        return _page(
            _t(lang, "conjugations"),
            f'<div class="conj-page"><h1 lang="ja">{esc(headword)}</h1>'
            f'<p class="conj-sub">{_t(lang, "lite_noConjData", word=esc(headword))}</p></div>',
            controls=_controls(request),
            theme=theme,
            lang=lang,
            canonical="/lite/conjugations",
        )

    shown_reading = esc(headword) + (
        f'<span class="conj-reading">【{esc(reading)}】</span>' if reading and reading != word else ""
    )
    table_rows = "".join(
        f'<tr><th scope="row">{esc(row.get("form"))}</th>'
        f'<td lang="ja">{esc(row.get("surface"))}</td>'
        f'<td class="muted" lang="ja">{esc(row.get("kana") or "—")}</td></tr>'
        for row in rows
    )
    table_head = (
        f'<thead><tr><th>{esc(_t(lang, "form"))}</th><th>{esc(_t(lang, "written"))}</th>'
        f'<th>{esc(_t(lang, "kana"))}</th></tr></thead>'
    )
    body = f"""<div class="conj-page"><h1 lang="ja" class="conj-title">{shown_reading}
<span class="conj-label">{esc(_t(lang, "conjugations"))}</span>
<span class="kgroup-total">{_fmt_count(len(rows), lang)}</span></h1>
<p class="conj-sub">{_t(lang, "lite_conjSub", word=f'<span lang="ja">{esc(headword)}</span>')}</p>
<table class="conj">
{table_head}
<tbody>{table_rows}</tbody>
</table>
</div>"""
    return _page(
        _t(lang, "conjPageTitle", word=headword),
        body,
        controls=_controls(request),
        theme=theme,
        lang=lang,
        canonical="/lite/conjugations",
    )


# ── Kanji ────────────────────────────────────────────────────────────────────

# What a missing or corrupt committed kanji table raises (the API's
# _kanji_unavailable catches the same set and answers 503).
_KANJI_TABLE_ERRORS = (FileNotFoundError, ValueError, KeyError, IndexError)


def _kanji_unavailable_page(request: Request, exc: Exception) -> HTMLResponse:
    logger.error("kanji metadata table unavailable", exc_info=exc)
    lang = _read_lang(request)
    return _error_page(
        _t(lang, "lite_lookupUnavailable"),
        _t(lang, "lite_statusUnavailable"),
        503,
        _read_theme(request),
        _controls(request),
        lang,
    )


@router.get("/lite/kanji/random")
def lite_kanji_random(request: Request) -> RedirectResponse:
    """Redirect to a random kanji card. Lite has no JLPT-level picker, so the
    pool is the whole kanji table."""
    try:
        for _ in range(8):
            if is_headword(char := random_kanji()):
                break
        else:
            char = random_kanji()
    except Exception:
        logger.warning("lite kanji random failed; using unchecked pick", exc_info=True)
        try:
            char = random_kanji()
        except Exception:
            logger.error("kanji table unavailable entirely; using literal", exc_info=True)
            char = "日"
    target = f"/lite/kanji/{quote(char, safe='')}"
    response = RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"})
    # A random pick is a lookup too — record it in the shared recent-searches
    # cookie so the homepage pills (and the SPA, which reads the same cookie)
    # show it, matching the full version's pushRecent on shuffle.
    return _remember(response, request, char, pack="ja")



def _jlpt_label(level: int) -> str:
    """KANJIDIC2's JLPT scale (4 = easiest, pre-2010 levels) as today's N-levels."""
    return {4: "N5", 3: "N4", 2: "N2-N3", 1: "N1"}.get(level, f"N{level}")

def _kg_meta(card: dict, lang: str) -> str:
    parts = []
    sc = card.get("stroke_count")
    if sc:
        parts.append(_t(lang, "strokesCount", n=_fmt_count(int(sc), lang)))
    jlpt = card.get("jlpt_level")
    if jlpt:
        parts.append(_jlpt_label(int(jlpt)))
    freq = card.get("freq")
    if freq:
        parts.append(_t(lang, "freq", n=_fmt_count(int(freq), lang)))
    return " · ".join(parts)


def _kg_value_label(by: str, value: int, lang: str) -> str:
    """Picker chip label for one facet value — mirrors the SPA's valueLabel:
    localized stroke/grade counts, JLPT's internal 4→1 scale as N-levels,
    cumulative frequency bands as Top-N."""
    if by == "strokes":
        return _t(lang, "strokesCount", n=_fmt_count(int(value), lang))
    if by == "grade":
        return _t(lang, "gradeCount", n=_fmt_count(int(value), lang))
    if by == "freq":
        return _t(lang, "freqBand", n=_fmt_count(int(value), lang))
    return _jlpt_label(value)


_KG_BROWSE = {
    "strokes": ("pen-line", "browseStrokes", "browseStrokesDesc"),
    "grade": ("school", "browseGrade", "browseGradeDesc"),
    "jlpt": ("award", "jlptLevel", "browseJlptDesc"),
    "freq": ("chart-line", "browseFreq", "browseFreqDesc"),
}


def _kg_pick_page(request: Request, by: str, lang: str, theme: str) -> Response:
    """The /lite/kanji/group picker states — no `by` lists the four groupings
    as browse tiles, a `by` without a usable value lists every available
    value + count."""
    if by not in ("strokes", "grade", "jlpt", "freq"):
        tiles = "".join(
            f'<a class="browse-tile" href="{_href("/lite/kanji/group", by=key)}">'
            f'<span class="browse-icon">{_icon(icon)}</span>'
            f'<span class="browse-name">{esc(_t(lang, name_key))}</span>'
            f'<span class="browse-desc">{esc(_t(lang, desc_key))}</span></a>'
            for key, (icon, name_key, desc_key) in _KG_BROWSE.items()
        )
        title = _t(lang, "browseKanji")
        sub = esc(_t(lang, "pickGroupSub"))
        grid = f'<div class="browse-grid pick-grid">{tiles}</div>'
        canonical = "/lite/kanji/group"
    else:
        name_key = _KG_BROWSE[by][1]
        try:
            facets = kanji_group_facets()[by]
        except _KANJI_TABLE_ERRORS as exc:
            return _kanji_unavailable_page(request, exc)
        items = "".join(
            f'<li class="kg-card"><a href="{_href("/lite/kanji/group", by=by, value=v["value"])}">'
            f'<span class="kv-value">{esc(_kg_value_label(by, v["value"], lang))}</span>'
            f'<span class="kg-meta">{esc(_fmt_count(int(v["count"]), lang))} '
            f'{esc(_t(lang, "kanjiSuffix"))}</span></a></li>'
            for v in facets
        )
        disp = _t(lang, name_key)
        suffix = _t(lang, "kanjiSuffix")
        title = disp if by == "freq" else f'{disp} {suffix[:1].upper() + suffix[1:]}'
        if by == "freq":
            sub = esc(_t(lang, "freqPickSub"))
        else:
            group = _t(lang, by)
            sub = esc(_t(lang, "pickValueSub", group=group.lower() if lang in ("en", "es") else group))
        grid = f'<ul class="kg-grid">{items}</ul>'
        canonical = f"/lite/kanji/group?by={quote(by)}"
    body = f'<h1 class="kgroup-title">{esc(title)}</h1><p class="kgroup-sub">{sub}</p>{grid}'
    return _page(
        title,
        body,
        controls=_controls(request),
        theme=theme,
        lang=lang,
        canonical=canonical,
    )


@router.get("/lite/kanji/group", response_class=HTMLResponse)
def lite_kanji_group(request: Request, by: str = "", value: str = "", n: str = "60",
                     offset: str = "0") -> Response:
    theme = _read_theme(request)
    lang = _read_lang(request)
    # A non-integer `value` must reach the HTML error page below (not a bare
    # FastAPI 422 JSON body) — lite pages are always HTML.
    _int_value = _int(value, 0)
    if by not in ("strokes", "grade", "jlpt", "freq"):
        return _kg_pick_page(request, "", lang, theme)
    if _int_value < 1:
        return _kg_pick_page(request, by, lang, theme)
    size = min(max(_int(n, 60), 1), 100)
    start = max(_int(offset, 0), 0)
    value_label = _kg_value_label(by, _int_value, lang)
    try:
        cards = kanji_group_cards(by, str(_int_value), size, start)
        if cards and cards["total"] and start >= cards["total"]:
            start = (cards["total"] - 1) // size * size
            cards = kanji_group_cards(by, str(_int_value), size, start)
    except _KANJI_TABLE_ERRORS as exc:
        return _kanji_unavailable_page(request, exc)
    if cards is None or cards["total"] == 0:
        return _error_page(
            _t(lang, "lite_noKanjiInGroup"),
            _t(lang, "lite_noGroupMsg", by=by, value=value),
            404,
            theme,
            _controls(request),
            lang,
        )

    items = "".join(
        f'<li class="kg-card">'
        f'<a href="/lite/kanji/{esc(quote(card["literal"], safe=""))}">'
        f'<span class="kg-glyph" lang="ja">{esc(card["literal"])}</span>'
        f'<span class="kg-gloss">{esc((card.get("meanings") or ["—"])[0])}</span>'
        f'<span class="kg-meta">{esc(_kg_meta(card, lang))}</span></a></li>'
        for card in cards["kanjis"]
    )
    nav = []
    if start > 0:
        previous = _href("/lite/kanji/group", by=by, value=value, n=size, offset=max(start - size, 0))
        nav.append(f'<a class="btn" href="{previous}">{esc(_t(lang, "previous"))}</a>')
    if start + size < cards["total"]:
        following = _href("/lite/kanji/group", by=by, value=value, n=size, offset=start + size)
        nav.append(f'<a class="btn" href="{following}">{esc(_t(lang, "next"))}</a>')
    if nav:
        pages = (cards["total"] + size - 1) // size
        label = _t(
            lang,
            "pageOf",
            page=_fmt_count(start // size + 1, lang),
            pages=_fmt_count(pages, lang),
        )
        nav.insert(1, f'<span class="kg-pager-label">{esc(label)}</span>')
        pagination = f'<nav class="kg-pager" aria-label="{esc(_t(lang, "groupPages"))}">{" ".join(nav)}</nav>'
    else:
        pagination = ""

    group_label = esc(value_label)
    suffix = esc(_t(lang, "kanjiSuffix"))
    if by == "freq":
        subtitle = esc(_t(lang, "freqSubtitle", n=_fmt_count(_int_value, lang)))
    else:
        subtitle = esc(_t(lang, "groupSubtitle", group=group_label.lower() if lang in ("en", "es") else group_label))
    body = f"""<h1 class="kgroup-title">{group_label} {suffix}
<span class="kgroup-total">{_fmt_count(int(cards["total"]), lang)}</span></h1>
<p class="kgroup-sub">{subtitle}</p>
<ul class="kg-grid">{items}</ul>
{pagination}"""
    return _page(
        f"{value_label} {_t(lang, 'kanjiSuffix')}",
        body,
        cache=_CACHE_STATIC,
        controls=_controls(request),
        theme=theme,
        lang=lang,
        canonical="/lite/kanji/group",
        furi=_read_furi(request),
    )


def _kanji_body(request: Request, card: dict) -> str:
    """The kanji card used by both /lite/kanji/{char} and the pinned card for a
    single-kanji search — KANJIDIC2 data plus the static KanjiVG SVG. Structured
    like the web UI's KanjiCard: left column with the glyph, stroke diagram and
    badges, right column with meanings, reading chips and a common-words tile
    grid. The dedicated kanji page carries a search row above the card (with the
    Furigana toggle in it), so no action row is rendered here."""
    furi = _read_furi(request)
    lang = _read_lang(request)
    char = card.get("literal") or ""

    badges = " ".join(_badge(badge, lang) for badge in card.get("meta") or [])

    def _chips(key: str) -> str:
        chips = []
        for chip in (card.get("readings") or {}).get(key) or []:
            okurigana = chip.get("okurigana")
            suffix = f'<span class="oku">{esc(okurigana)}</span>' if okurigana else ""
            chips.append(f'<span class="rchip" lang="ja">{esc(chip.get("stem"))}{suffix}</span>')
        return f'<span class="rlist" lang="ja">{"".join(chips)}</span>' if chips else ""

    # Reading labels carry furigana themselves — honouring the same toggle.
    reading_rows = ""
    for key, label_rt, chips in (("readingOn", "おんよみ", _chips("on")), ("readingKun", "くんよみ", _chips("kun"))):
        if not chips:
            continue
        label = _t(lang, key)
        lang_attr = ' lang="ja"' if lang == "ja" else ""
        shown = (
            f"<ruby lang=\"ja\">{label}<rt>{label_rt}</rt></ruby>" if furi and lang == "ja"
            else f'<span{lang_attr}>{esc(label)}</span>'
        )
        reading_rows += f'<div class="rrow"><span class="rlabel">{shown}</span>{chips}</div>'

    meanings = card.get("meanings") or []
    meaning_line = (
        f'<span class="first">{esc(meanings[0])}</span>'
        + (f'<span class="rest">, {esc(", ".join(meanings[1:]))}</span>' if meanings[1:] else "")
    ) if meanings else "—"

    words = "".join(
        f'<li><a class="kword" href="{_href("/lite/search", q=word.get("kanji_form") or word.get("reading"))}">'
        f'<span class="kw-head" lang="ja">{_ruby(word.get("ruby") or [], furi)}</span>'
        f'<span class="kw-gloss">{esc(word.get("gloss"))}</span></a></li>'
        for word in card.get("common_words") or []
    )
    words_html = (
        f'<div class="ksection"><p class="ksection-title">{esc(_t(lang, "commonWords"))}</p>'
        f'<ul class="kwords">{words}</ul></div>'
        if words
        else ""
    )

    stroke = card.get("stroke")
    stroke_html = ""
    if stroke:
        paths = "".join(f'<path d="{esc(d)}"/>' for d in stroke.get("strokes") or [])
        numbers = "".join(
            f'<text x="{esc(number.get("x"))}" y="{esc(number.get("y"))}">{esc(number.get("value"))}</text>'
            for number in stroke.get("numbers") or []
        )
        # Boxed like the SPA's stroke-svg, including its dashed practice-sheet
        # quadrant guides (pure CSS, no JS — the SPA's replay button needs one).
        stroke_html = (
            '<div class="stroke-box">'
            f'<svg class="strokes" viewBox="{esc(stroke.get("view_box"))}" xmlns="http://www.w3.org/2000/svg" '
            f'role="img" aria-label="{esc(_t(lang, "lite_strokeAria", char=char))}">{paths}{numbers}</svg></div>'
        )

    meanings_title = esc(_t(lang, "meanings"))
    return f"""<div class="kanji-card">
<div class="kanji-left">
<p class="kanji-glyph" lang="ja">{esc(card.get("literal"))}</p>
{stroke_html}
<p class="kbadges">{badges}</p>
</div>
<div class="kanji-right">
<div class="ksection"><p class="ksection-title">{meanings_title}</p><p class="meanings">{meaning_line}</p></div>
{f'<div class="ksection">{reading_rows}</div>' if reading_rows else ""}
{words_html}
</div>
</div>"""


@router.get("/lite/kanji/{char}", response_class=HTMLResponse)
def lite_kanji(request: Request, char: str,
               log: str = Query("1", include_in_schema=False)) -> Response:
    theme = _read_theme(request)
    lang = _read_lang(request)
    if not is_kanji(char):
        return _error_page(
            _t(lang, "lite_notKanji"), _t(lang, "lite_notKanjiMsg"), 400, theme, _controls(request), lang
        )
    try:
        card = kanji_card(char, strokes=True)
    except _KANJI_TABLE_ERRORS as exc:
        return _kanji_unavailable_page(request, exc)
    if not card:
        return _error_page(
            _t(lang, "lite_kanjiNotFound"),
            _t(lang, "noKanjiEntry", char=char),
            404,
            theme,
            _controls(request),
            lang,
        )
    if _flag(log) and not is_head_request(request):
        telemetry().kanji_lookup(char, source="lite")
    furi = _read_furi(request)
    translit = _read_translit(request)
    current = _current_path(request)
    search_form = _search_form(lang=lang, furi=furi, translit=translit, next_url=current)
    return _page(
        _t(lang, "lite_kanjiPageTitle", char=char),
        search_form + _kanji_body(request, card),
        cache=_CACHE_STATIC,
        controls=_controls(request),
        theme=theme,
        lang=lang,
        furi=furi,
        translit=translit,
        canonical=f"/lite/kanji/{char}",
    )


# ── Loanwords ────────────────────────────────────────────────────────────────
# Borrowed-words browse (JMdict lsource etymology). The facet list and the
# per-language pages come from app.ja.loanwords' in-process index — the nested
# lsource.lang payload path can't be filtered in Qdrant, so this scrolls the
# ~6.2k tagged points once per TTL instead.

@router.get("/lite/loanwords", response_class=HTMLResponse, dependencies=[_search_limit])
def lite_loanwords(request: Request) -> Response:
    theme = _read_theme(request)
    lang = _read_lang(request)
    try:
        with _retryable():
            facets = loanword_facets()
    except QdrantBusy:
        logger.warning("lite loanwords facets: dictionary busy")
        return _busy_page(_error_page(
            _t(lang, "lite_lookupUnavailable"),
            _t(lang, "lite_searchUnavailable"),
            503,
            theme,
            _controls(request),
            lang,
        ))
    except Exception:
        logger.exception("lite loanwords facets failed")
        return _error_page(
            _t(lang, "lite_lookupUnavailable"),
            _t(lang, "lite_searchUnavailable"),
            502,
            theme,
            _controls(request),
            lang,
        )
    # Same card grid the kanji-group value pickers use: language name in the
    # glyph slot, count + unit in the mono meta line.
    cards_html = "".join(
        f'<li class="kg-card"><a href="/lite/loanwords/{quote(src["lang"], safe="")}">'
        f'<span class="kv-value">{esc(src["name"])}</span>'
        f'<span class="kg-meta">{esc(_fmt_count(int(src["count"]), lang))} '
        f'{esc(_t(lang, "wordsSuffix"))}</span></a></li>'
        for src in facets
    )
    body = (
        f'<h1 class="kgroup-title">{esc(_t(lang, "loanwordsTitle"))}</h1>'
        f'<p class="kgroup-sub">{esc(_t(lang, "loanwordsTagline"))}</p>'
        f'<ul class="kg-grid">{cards_html}</ul>'
    )
    return _page(
        _t(lang, "loanwordsTitle"),
        body,
        cache=_CACHE_STATIC if facets else None,  # an empty index is a build problem, not content
        controls=_controls(request),
        theme=theme,
        lang=lang,
        canonical="/lite/loanwords",
        furi=_read_furi(request),
    )


@router.get("/lite/loanwords/{lang}", response_class=HTMLResponse, dependencies=[_search_limit])
def lite_loanwords_lang(
    request: Request,
    lang: str,
    n: str = "50",
    offset: str = "0",
) -> Response:
    theme = _read_theme(request)
    ui_lang = _read_lang(request)
    size = min(max(_int(n, 50), 1), 50)
    page_n = None if size == 50 else size  # keep a custom page size across the pager
    base = "/lite/loanwords/" + quote(lang, safe="")
    start = max(_int(offset, 0), 0)
    try:
        with _retryable():
            page = loanwords_page(lang, start, size)
            if page and page["total"] and start >= page["total"]:
                start = (page["total"] - 1) // size * size
                page = loanwords_page(lang, start, size)
    except QdrantBusy:
        logger.warning("lite loanwords page: dictionary busy")
        return _busy_page(_error_page(
            _t(ui_lang, "lite_lookupUnavailable"),
            _t(ui_lang, "lite_searchUnavailable"),
            503,
            theme,
            _controls(request),
            ui_lang,
        ))
    except Exception:
        logger.exception("lite loanwords page failed")
        return _error_page(
            _t(ui_lang, "lite_lookupUnavailable"),
            _t(ui_lang, "lite_searchUnavailable"),
            502,
            theme,
            _controls(request),
            ui_lang,
        )
    if page is None:
        return _error_page(
            _t(ui_lang, "loanwordsUnknown"),
            _t(ui_lang, "loanwordsUnknownMsg"),
            404,
            theme,
            _controls(request),
            ui_lang,
        )
    furi = _read_furi(request)
    cards = "".join(_result_card("", result, furi, ui_lang) for result in page["results"])

    nav = []
    if start > 0:
        nav.append(
            f'<a class="btn" href="{_href(base, offset=max(start - size, 0), n=page_n)}">'
            f'{esc(_t(ui_lang, "previous"))}</a>'
        )
    if start + size < page["total"]:
        nav.append(
            f'<a class="btn" href="{_href(base, offset=start + size, n=page_n)}">'
            f'{esc(_t(ui_lang, "next"))}</a>'
        )
    if page["total"] > size:
        pages = (page["total"] + size - 1) // size
        page_label = _t(
            ui_lang,
            "pageOf",
            page=_fmt_count(start // size + 1, ui_lang),
            pages=_fmt_count(pages, ui_lang),
        )
        nav.insert(1, f'<span class="kg-pager-label">{esc(page_label)}</span>')
    pagination = (
        f'<nav class="kg-pager" aria-label="{esc(_t(ui_lang, "groupPages"))}">{" ".join(nav)}</nav>' if nav else ""
    )

    if lang == "wasei":
        name = _t(ui_lang, "loanwordsWaseiTitle")
        sub = _t(ui_lang, "loanwordsWaseiTagline")
        title = name
    else:
        name = page["name"]
        sub = _t(ui_lang, "loanwordsFromTagline", name=name)
        title = _t(ui_lang, "loanwordsTitle")
    body = (
        f'<h1 class="kgroup-title">{esc(name)} '
        f'<span class="kgroup-total">{_fmt_count(int(page["total"]), ui_lang)}</span></h1>'
        f'<p class="kgroup-sub">{esc(sub)}</p>'
        f'{cards}{pagination}'
    )
    return _page(
        title,
        body,
        cache=_CACHE_STATIC if page["results"] else None,
        controls=_controls(request),
        theme=theme,
        lang=ui_lang,
        furi=furi,
        canonical=f"/lite/loanwords/{lang}",
        description=_t(ui_lang, "browseWaseiDesc") if lang == "wasei" else sub,
    )


# ── Kana ──────────────────────────────────────────────────────────────────────
# Mirrors the SPA's /kana chart: gojūon order, basic + dakuten + handakuten,
# hiragana/katakana toggle via ?variant=hiragana|katakana. All 71 cells fit
# on one page, no pagination needed.

@router.get("/lite/kana", response_class=HTMLResponse)
def lite_kana(request: Request, variant: str = "") -> Response:
    theme = _read_theme(request)
    lang = _read_lang(request)
    # The page renders no furigana, but the cookie still forces the shared
    # cache private (the _page downgrade check reads it) — same contract as
    # every other lite page.
    furi = _read_furi(request)
    variant = "katakana" if variant == "katakana" else "hiragana"
    chart_src = KATAKANA if variant == "katakana" else HIRAGANA
    title = _t(lang, "kanaTitle")
    tabs = (
        '<nav class="kana-tabs" aria-label="{}"><a class="kana-tab{}"{} href="/lite/kana?variant=hiragana">{}</a>'
        '<a class="kana-tab{}"{} href="/lite/kana?variant=katakana">{}</a></nav>'.format(
            esc(_t(lang, "kanaScript")),
            " sel" if variant != "katakana" else "",
            ' aria-current="page"' if variant != "katakana" else "",
            esc(_t(lang, "kanaHiragana")),
            " sel" if variant == "katakana" else "",
            ' aria-current="page"' if variant == "katakana" else "",
            esc(_t(lang, "kanaKatakana")),
        )
    )
    sections = []
    sections_iter = (
        ("kanaBasic", chart_src["basic"]),
        ("kanaDakuten", chart_src["dakuten"]),
        ("kanaHandakuten", chart_src["handakuten"]),
    )
    for section_key, rows in sections_iter:

        cells = []
        for row in rows:
            for cell in row:
                if cell:
                    kana, romaji = cell["kana"], cell["romaji"]
                    meta = kana_meta_label(romaji, lang)
                    meta_lang = ' lang="mr"' if lang == 'mr' else (' lang="hi"' if lang == 'hi' else '')
                    cells.append(
                        f'<div class="kg-card kana-cell"><span class="kg-glyph" lang="ja">{kana}</span>'
                        f'<span class="kg-meta"{meta_lang}>{esc(meta)}</span></div>'
                    )
                else:
                    cells.append('<div class="kana-cell-empty" aria-hidden="true"></div>')
        sections.append(
            f'<div class="kana-section"><p class="kana-section-title">{esc(_t(lang, section_key))}</p>'
            f'<div class="kana-grid">{"".join(cells)}</div></div>'
        )
    body = (
        f'<h1 class="kgroup-title">{esc(title)}</h1>'
        f'<p class="kgroup-sub">{esc(_t(lang, "kanaSub"))}</p>'
        f'{tabs}{"".join(sections)}'
    )
    return _page(
        title,
        body,
        cache=_CACHE_STATIC,
        controls=_controls(request),
        theme=theme,
        lang=lang,
        furi=furi,
        canonical="/lite/kana",
    )


# ── About ────────────────────────────────────────────────────────────────────
# Sections and copy mirror web/src/routes/about/+page.svelte (which pulls its
# text from i18n.svelte.ts), adapted to what Lite itself does.

_ABOUT_SOURCES = json.loads((_I18N_DIR / "about" / "sources.json").read_text(encoding="utf-8"))


@router.get("/lite/about", response_class=HTMLResponse)
def lite_about(request: Request) -> HTMLResponse:
    return _about_page(request)


def _about_page(
    request: Request,
    *,
    header_markup: str | None = None,
    brand_markup: str | None = None,
    footer_markup: str | None = None,
    canonical: str = "/lite/about",
) -> HTMLResponse:
    # Match the SPA's sections and source rows, with Lite-specific feature links.
    es_pack = _is_es_pack(request)
    lang = _controls_lang(request) if es_pack else _read_lang(request)
    pack = "es" if es_pack else "ja"
    source_rows = []
    for credit in _ABOUT_SOURCES[pack]:
        links = ", ".join(
            f'<a href="{esc(link["url"])}" target="_blank" rel="noopener noreferrer">{esc(link["name"])}</a>'
            for link in credit["links"]
        )
        source_rows.append(
            f'<li><strong>{esc(_t(lang, credit["label"]))}</strong> — {links}'
            f'<span class="source-detail" lang="en">{esc(credit["detail"])}</span></li>'
        )
    license_rows = [
        f'<li><a href="{esc(license_doc["lite"])}">{esc(_t(lang, license_doc["label"]))}</a></li>'
        for license_doc in _ABOUT_SOURCES["licenses"] if license_doc["lite"]
    ]
    if es_pack:
        heading = esc(_t(lang, "aboutTitle"))
        lede = esc(_t(lang, "es_lite_about_text"))
        features = (
            f'<li><b><a href="/es/lite">{esc(_t(lang, "search"))}</a></b> — {esc(_t(lang, "es_lite_tagline"))}</li>'
            f'<li><b>{esc(_t(lang, "conjugations"))}</b> — {esc(_t(lang, "es_about_conjugations"))}</li>'
            f'<li><b><a href="/es/lite/etymology">{esc(_t(lang, "es_lite_etymology"))}</a></b>'
            f' — {esc(_t(lang, "es_lite_browse_etymology"))}</li>'
            f'<li><b><a href="/es/lite/families">{esc(_t(lang, "es_lite_families"))}</a></b>'
            f' — {esc(_t(lang, "es_lite_browse_families"))}</li>'
            f'<li><b><a href="/es/lite/verbs">{esc(_t(lang, "es_explore_verbs"))}</a></b>'
            f' — {esc(_t(lang, "es_explore_verbs_desc"))}</li>'
            f'<li><b><a href="/es/lite/idioms">{esc(_t(lang, "es_explore_idioms"))}</a></b>'
            f' — {esc(_t(lang, "es_explore_idioms_desc"))}</li>'
        )
        extra_sections = ""
        how = esc(_t(lang, "es_about_how"))
    else:
        heading = f'{esc(_t(lang, "aboutTitle"))} <span lang="ja">(例訓)</span>'
        lede = esc(_t(lang, "aboutLede"))
        features = (
            f'<li><b>{esc(_t(lang, "search"))}</b> — {esc(_t(lang, "searchText"))}</li>'
            f'<li><b>{esc(_t(lang, "breakdownBold"))}</b> — {esc(_t(lang, "lite_aboutBreakdown"))}</li>'
            f'<li><b>{esc(_t(lang, "kanjiBold"))}</b> — {esc(_t(lang, "lite_aboutKanji"))}</li>'
        )
        extra_sections = (
            f'<section><h2>{esc(_t(lang, "loanwordsTitle"))}</h2>'
            f'<p>{esc(_t(lang, "loanwordsAboutText"))} '
            f'<a href="/lite/loanwords">{esc(_t(lang, "loanwordsBrowse"))}</a></p></section>'
        )
        how = esc(_t(lang, "lite_howTextLite"))
    source_para = (
        f'{esc(_t(lang, "sourceBefore"))}'
        '<a href="https://github.com/AnkS4/Reikun" target="_blank" rel="noopener noreferrer">'
        f'{esc(_t(lang, "sourceLink"))}</a>'
        f'{esc(_t(lang, "sourceAfter"))}'
    )
    body = f"""<article class="about">
<h1>{heading}</h1>
<p class="lede">{lede}</p>
<section>
<h2>{esc(_t(lang, "whatItDoes"))}</h2>
<ul>
{features}
</ul>
</section>
<section>
<h2 id="lite">{esc(_t(lang, "liteVsFull"))}</h2>
<p>{esc(_t(lang, "es_about_lite" if es_pack else "liteVsFullText"))}</p>
<p>{esc(_t(lang, "litePreferenceForms"))}</p>
</section>
<section>
<h2>{esc(_t(lang, "howItWorks"))}</h2>
<p>{how}</p>
</section>
<section id="data-sources">
<h2>{esc(_t(lang, "dataSources"))}</h2>
<ul class="about-sources">{"".join(source_rows)}</ul>
</section>
<section id="licenses">
<h2>{esc(_t(lang, "credits"))}</h2>
<ul>{"".join(license_rows)}</ul>
</section>
{extra_sections}
<section>
<h2>{esc(_t(lang, "privacy"))}</h2>
<p>{esc(_t(lang, "es_about_privacy" if es_pack else "privacyText"))}</p>
<p><a href="{'/es' if es_pack else ''}/lite/privacy">{esc(_t(lang, "privacyMore"))}</a></p>
</section>
<section>
<h2>{esc(_t(lang, "source"))}</h2>
<p>{source_para}</p>
</section>
<section>
<h2>{esc(_t(lang, "version"))}</h2>
<p class="version">Reikun v{esc(APP_VERSION)}</p>
</section>
</article>"""
    return _page(
        _t(lang, "aboutTitle"),
        body,
        cache=_CACHE_STATIC,
        controls=_controls(request),
        theme=_read_theme(request),
        lang=lang,
        status_pack=pack,
        pack=pack,
        header_markup=header_markup,
        brand_markup=brand_markup,
        footer_markup=footer_markup,
        description=_t(lang, "es_lite_description" if es_pack else "aboutMeta"),
        canonical=canonical,
    )


# ── Privacy ──────────────────────────────────────────────────────────────────
# English in every language and static copy, mirroring
# web/src/routes/privacy/+page.svelte — legal text is not localised (see the
# note in web/src/lib/components/Footer.svelte). Keep the two documents in
# sync when either changes.

_PRIVACY_BODY = """<article class="about">
<h1>Privacy Policy</h1>
<p class="lede">Reikun is free and needs no account. This page describes exactly what
the service records, what it never records, and how long it is kept. Last updated: November 2026.</p>
<h2>What is never collected</h2>
<ul>
<li>No accounts and no sign-in — the dictionary works fully anonymously.
The only cookies are first-party preference cookies (theme, language,
furigana, transliteration, recent searches).</li>
<li>No cross-site tracking and no advertising: telemetry never records IP
addresses or user-agent strings, and no third-party ad or analytics cookies
are set.</li>
<li>Cloudflare Web Analytics, when enabled, is a cookieless beacon that
reports aggregate page-view metrics only.</li>
</ul>
<h2>What is recorded to improve the dictionary</h2>
<p>Search requests are logged: the query text as you typed it, the
rewritten/translated form used for retrieval, the search mode, result counts
and latency. These logs train better embeddings and ranking. Kanji-detail
views are logged the same way.</p>
<p>Feedback (thumbs up/down) is tied to a one-way SHA-256 hash of the query,
never its raw text. Grammar-explanation requests store the sentence only as a
SHA-256 hash, alongside the JLPT level and latency.</p>
<h2>What is stored in your browser</h2>
<p>Recent searches, theme, language, furigana and transliteration preference are kept in your
browser's local storage and in small first-party cookies, so the full and Lite
versions stay in sync. They are used only to render pages and are not part of
the server-side logs above.</p>
<h2>Third-party LLM providers</h2>
<p>Grammar explanations and English descriptive query rewrites are generated
on demand by an external LLM provider. When you request an explanation, the
Japanese sentence, its English translation and the selected JLPT level are
sent to the provider; long English descriptive queries may also be sent for
rewriting. Provider-side retention is governed by the provider's own terms.</p>
<h2>Where data lives and how long it is kept</h2>
<p>On the hosted deployment, telemetry goes to the platform's log store.
Self-hosted instances can persist events to a local SQLite database instead;
there, rows are kept indefinitely by default — setting
<code>TELEMETRY_RETENTION_DAYS</code> turns on an automatic purge of rows
older than that window. Hashes cannot be reversed.</p>
<h2>Questions</h2>
<p>Open an issue or discussion at
<a href="https://github.com/AnkS4/Reikun" target="_blank"
rel="noopener noreferrer">github.com/AnkS4/Reikun</a>.</p>
</article>"""


@router.get("/lite/privacy", response_class=HTMLResponse, include_in_schema=False)
def lite_privacy(request: Request) -> HTMLResponse:
    # English in every language, like the footer — the policy is legal text,
    # not UI copy. The controls row still follows the visitor's language, so
    # cache_lang keeps the shared-cache downgrade honest.
    return _page(
        "Privacy Policy",
        _PRIVACY_BODY,
        cache=_CACHE_STATIC,
        controls=_controls(request),
        theme=_read_theme(request),
        lang="en",
        cache_lang=_read_lang(request),
        canonical="/lite/privacy",
    )
