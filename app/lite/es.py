"""Spanish edition of the JavaScript-free Lite UI.

The Worker serves these pages on the canonical host at browser-visible /es/lite
and forwards X-Reikun-Language-Pack: es. Static CSS/fonts and shared preference
endpoints remain at /lite/*.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, Response

from app.config import RATE_LIMIT_SEARCH, TRUSTED_PROXY_HOPS, QdrantBusy
from app.core.ratelimit import rate_limited
from app.core.telemetry import telemetry
from app.es.explore import (
    EXPLORE_QUERY_MAX,
    EXPRESSION_KINDS,
    VERB_ENDINGS,
    VERB_PATTERNS,
    ExploreSection,
    ExploreUnavailable,
    es_explore_page,
)
from app.es.families import es_families
from app.es.search import es_conjugations, es_etymology_facets, es_etymology_page, search_es
from app.lite import (
    _COOKIE_MAX_AGE,
    _RECENT_COOKIE,
    _about_page,
    _clear_history_form,
    _controls,
    _controls_lang,
    _current_path,
    _fmt_count,
    _href,
    _icon,
    _LiteRoute,
    _read_recent,
    _read_theme,
    _recent_cookie_value,
    _secure_cookie,
    esc,
)
from app.lite import (
    _header as _shared_header,
)
from app.lite import (
    _page as _shared_page,
)
from app.lite.i18n import _t

logger = logging.getLogger("reikun.lite.es")

# Same untranslatable brand line as the full Spanish SPA (pack.ts).
_BRAND_SUBTEXT_ES = "The open Spanish dictionary"

router = APIRouter(tags=["lite"], include_in_schema=False, route_class=_LiteRoute)
_search_limit = Depends(rate_limited(RATE_LIMIT_SEARCH, TRUSTED_PROXY_HOPS, bucket="search"))
_PAGE_SIZE = 20
_DEFAULT_COUNT = 10

# Four pinned searches: a Spanish verb, an English verb (no "to"), a cultural
# Spanish word, and an English phrase — a compact tour of the dictionary.
_EXAMPLES = (
    ("hablar", "es"),
    ("meander", "en"),
    ("sobremesa", "es"),
    ("raining cats and dogs", "en"),
)

_POS = {
    "verb": "Verbo", "noun": "Sustantivo", "adj": "Adjetivo",
    "adv": "Adverbio", "name": "Nombre propio", "phrase": "Frase",
    "prep": "Preposición", "pron": "Pronombre", "conj": "Conjunción",
    "intj": "Interjección", "abbrev": "Abreviatura", "num": "Numeral",
    "article": "Artículo", "proverb": "Refrán", "participle": "Participio",
}


def _header(*, hero: bool, lang: str) -> str:
    """Spanish chrome reuses the shared Lite header (emblem, brand link, note)."""
    note = (
        f'<p class="lite-note">{esc(_t(lang, "lite_note"))} '
        f'<a href="/es/lite/about#lite">{esc(_t(lang, "lite_noteLink"))}</a></p>'
    )
    return _shared_header(
        hero, lang,
        pack="es",
        subtext=_BRAND_SUBTEXT_ES,
        tagline=_t(lang, "es_lite_tagline"),
        note=note,
    )


# Same English-only footer as the full Spanish edition (and the Japanese
# Lite): legal/credit lines stay untranslatable in both variants.
_FOOTER = """<footer>
<p>Reikun © 2026 Aniket Satbhai ·
<a href="/es/lite/about">About</a> ·
<a href="/es/lite/privacy">Privacy</a> ·
<a href="https://github.com/AnkS4/Reikun" target="_blank" rel="noopener noreferrer">GitHub</a> ·
<a href="/es/lite/about#data-sources">Licenses &amp; sources</a></p>
<p>Dictionary data from
<a href="https://es.wiktionary.org/" target="_blank" rel="noopener noreferrer">Spanish Wiktionary</a> and
<a href="https://en.wiktionary.org/" target="_blank" rel="noopener noreferrer">English Wiktionary</a>
(Wiktionary contributors, <a href="https://creativecommons.org/licenses/by-sa/4.0/">CC BY-SA 4.0</a>).
Sentences from <a href="https://tatoeba.org/" target="_blank" rel="noopener noreferrer">Tatoeba</a>
(<a href="https://creativecommons.org/licenses/by/2.0/fr/">CC BY 2.0 FR</a>).</p>
</footer>"""


def _render_page(
    request: Request, title: str, body: str, *, hero: bool = False, status_code: int = 200,
) -> HTMLResponse:
    lang = _controls_lang(request)
    description = _t(lang, "es_lite_description")
    return _shared_page(
        title,
        body,
        status_code=status_code,
        controls=_controls(request),
        theme=_read_theme(request),
        lang=lang,
        furi=False,
        noindex=True,
        header_markup=_header(hero=True, lang=lang) if hero else "",
        brand_markup=_header(hero=False, lang=lang),
        footer_markup=_FOOTER,
        canonical=request.url.path.removeprefix("/es"),
        description=description,
        status_pack="es",
        pack="es",
    )


def _lookup_error(request: Request, lang: str, error: Exception, *, query: str = "") -> HTMLResponse:
    busy = isinstance(error, QdrantBusy)
    unavailable = isinstance(error, ExploreUnavailable)
    if not (busy or unavailable):
        logger.exception("Spanish Lite lookup failed")
    title = _t(lang, "es_lite_search_error_title" if query else "lite_lookupUnavailable")
    message = _t(lang, "es_lite_search_error" if query else "lite_searchUnavailable")
    body = _search_form(query, lang=lang) if query else ""
    body += (
        f'<p class="warn">{esc(message)}</p>'
        f'<p><a href="{esc(_current_path(request))}">{esc(_t(lang, "retry"))}</a></p>'
    )
    response = _render_page(request, title, body, status_code=503 if busy or unavailable else 502)
    if busy:
        response.headers["Retry-After"] = "1"
    return response


def _search_form(query: str = "", *, autofocus: bool = False, lang: str = "es", show_examples: bool = False) -> str:
    focus = " autofocus" if autofocus else ""
    hint = esc(_t(lang, "esSearchHint" if show_examples else "es_lite_placeholder"))
    return (
        '<form class="search" action="/es/lite/search" method="get" role="search">'
        f'<input type="search" name="q" value="{esc(query)}" placeholder="{hint}" '
        f'aria-label="{esc(_t(lang, "search"))}" autocomplete="off" autocapitalize="none" spellcheck="false"{focus}>'
        f'<button type="submit">{esc(_t(lang, "search"))}</button></form>'
    )


def _origin_links(origins: list[str]) -> str:
    return " ".join(
        f'<a class="pill" rel="nofollow" href="/es/lite/etymology?lang={quote(origin, safe="")}" '
        f'lang="es">{esc(origin)}</a>'
        for origin in origins
    )


def _wiktionary_sources(word: str, lang: str) -> str:
    title = quote(word.replace(" ", "_"), safe="")
    return (
        '<p class="es-lite-credit">'
        f'<a href="https://es.wiktionary.org/wiki/{title}#Español" '
        f'target="_blank" rel="noopener noreferrer">{esc(_t(lang, "es_lite_wiktionary"))}</a> · '
        f'<a href="https://en.wiktionary.org/wiki/{title}#Spanish" '
        'target="_blank" rel="noopener noreferrer">English Wiktionary</a></p>'
    )


def _result_card(result: dict, lang: str = "es") -> str:
    reading = result.get("reading") or ""
    ipa = result.get("ipa")
    meanings = result.get("meanings") or []
    definitions = result.get("definitions_es") or []
    native_only = len(meanings) == len(definitions) and meanings == definitions
    english = "" if native_only or not meanings else (
        f'<section class="es-lite-defs"><p class="es-defs-label">{esc(_t(lang, "es_lite_english"))}</p><ul>'
        + "".join(f"<li>{esc(item)}</li>" for item in meanings)
        + "</ul></section>"
    )
    spanish = "" if not definitions else (
        f'<section class="es-lite-defs es-lite-native">'
        f'<p class="es-defs-label">{esc(_t(lang, "es_lite_spanish_defs"))}</p><ul lang="es">'
        + "".join(f"<li>{esc(item)}</li>" for item in definitions[:6])
        + "</ul></section>"
    )
    pos = list(dict.fromkeys(
        tag for sense in (result.get("senses") or []) for tag in (sense.get("pos") or [])
    ))
    badges = "".join(f'<span class="badge pos">{esc(_POS.get(tag, tag))}</span>' for tag in pos[:3])
    etymology = "".join(f'<p lang="es">{esc(item)}</p>' for item in result.get("etymology_es") or [])
    origins = result.get("origin_languages") or []
    origin_html = _origin_links(origins) if origins else ""
    forms = result.get("inflected_forms") or []
    conjugations = ""
    if forms:
        href = "/es/lite/conjugations?" + quote("word", safe="") + "=" + quote(reading, safe="")
        conjugations = (
            f'<p><a class="conj-toggle" href="{href}">{esc(_t(lang, "conjugations"))} '
            f'<span class="conj-count">{len(forms)}</span> →</a></p>'
        )
    ipa_html = f'<span class="es-ipa" lang="es">{esc(ipa)}</span>' if ipa else ""
    audio_source_url = result.get("audio_source_url")
    audio_html = (
        f'<a class="es-lite-credit" href="{esc(audio_source_url)}" target="_blank" rel="noopener noreferrer">'
        f'{esc(_t(lang, "esAudio"))} · Wikimedia Commons</a>'
    ) if audio_source_url else ""
    examples_html = ""
    if examples := result.get("examples_es") or []:
        rows = []
        for item in examples:
            if not isinstance(item, dict):
                continue
            spanish_id, english_id = item.get("spanish_id"), item.get("english_id")
            rows.append(
                f'<li><p lang="es">{esc(item.get("spanish"))}</p><p lang="en">{esc(item.get("english"))}</p>'
                f'<p class="es-lite-credit">{esc(_t(lang, "es_lite_tatoeba"))} '
                f'<a href="https://tatoeba.org/en/sentences/show/{esc(spanish_id)}" rel="noopener">'
                f'#{esc(spanish_id)}</a> ({esc(item.get("spanish_author")) or "?"}) · '
                f'<a href="https://tatoeba.org/en/sentences/show/{esc(english_id)}" rel="noopener">'
                f'#{esc(english_id)}</a>'
                f' ({esc(item.get("english_author")) or "?"}) · {esc(item.get("license"))}</p></li>'
            )
        if rows:
            examples_html = (
                f'<section class="es-lite-examples"><p class="es-defs-label">'
                f'{esc(_t(lang, "es_lite_examples"))}</p><ul>{"".join(rows)}</ul></section>'
            )
    return (
        '<article class="result-card"><div class="result-head">'
        f'<span class="headword es-headword" lang="es">{esc(reading)}</span>{ipa_html}{audio_html}{badges}</div>'
        f'{english}{spanish}{examples_html}{conjugations}'
        + (
            f'<section class="es-lite-etymology"><p class="es-defs-label">'
            f'{esc(_t(lang, "es_lite_etymology"))}</p>{etymology}{origin_html}</section>'
            if etymology or origins else ""
        )
        + _wiktionary_sources(reading, lang) + '</article>'
    )


@router.get("/es/lite", response_class=HTMLResponse)
@router.get("/es/lite/", response_class=HTMLResponse)
def es_lite_home(request: Request) -> HTMLResponse:
    lang = _controls_lang(request)
    chips = "".join(
        f'<a class="pill" rel="nofollow" href="/es/lite/search?q={quote(query, safe="")}">'
        f'<span lang="{example_lang}">{esc(query)}</span></a>'
        for query, example_lang in _EXAMPLES
    )
    body = _search_form(autofocus=True, lang=lang, show_examples=True) + (
        f'<p class="pills-label">{esc(_t(lang, "es_lite_examples"))}</p>'
        f'<div class="pills">{chips}</div>'
        f'<section class="es-lite-browse"><p class="pills-label">{esc(_t(lang, "es_lite_explore"))}</p>'
        '<div class="browse-grid">'
        '<a class="browse-tile" href="/es/lite/etymology">'
        f'<span class="browse-icon">{_icon("blend")}</span>'
        f'<span class="browse-name">{esc(_t(lang, "es_lite_etymology"))}</span>'
        f'<span class="browse-desc">{esc(_t(lang, "es_lite_browse_etymology"))}</span></a>'
        '<a class="browse-tile" href="/es/lite/families">'
        f'<span class="browse-icon">{_icon("school")}</span>'
        f'<span class="browse-name">{esc(_t(lang, "es_lite_families"))}</span>'
        f'<span class="browse-desc">{esc(_t(lang, "es_lite_browse_families"))}</span></a>'
        '<a class="browse-tile" href="/es/lite/verbs">'
        f'<span class="browse-icon">{_icon("pen-line")}</span>'
        f'<span class="browse-name">{esc(_t(lang, "es_explore_verbs"))}</span>'
        f'<span class="browse-desc">{esc(_t(lang, "es_explore_verbs_desc"))}</span></a>'
        '<a class="browse-tile" href="/es/lite/idioms">'
        f'<span class="browse-icon">{_icon("book-open-text")}</span>'
        f'<span class="browse-name">{esc(_t(lang, "es_explore_idioms"))}</span>'
        f'<span class="browse-desc">{esc(_t(lang, "es_explore_idioms_desc"))}</span></a></div></section>'
    )
    return _render_page(request, _t(lang, "es_lite_title"), body, hero=True)


@router.get("/es/lite/search", response_class=HTMLResponse, dependencies=[_search_limit])
def es_lite_search(request: Request, q: str = "") -> Response:
    query = q.strip()
    lang = _controls_lang(request)
    if not query:
        return _render_page(request, _t(lang, "search"), _search_form(autofocus=True, lang=lang))
    try:
        response = search_es(query, _DEFAULT_COUNT)
    except Exception as exc:
        return _lookup_error(request, lang, exc, query=query)
    top = response.results[0] if response.results else {}
    telemetry().search(
        query, rewritten_query=response.rewrite.query, rewrite_method=response.rewrite.method,
        mode=response.mode, num_results=_DEFAULT_COUNT, result_count=len(response.results),
        top_result=top.get("reading"), latency_ms=response.latency_ms,
        cached=bool(response.meta.get("cached")), route=None, embed_ms=None, retrieve_ms=None,
    )
    body = _search_form(query, lang=lang)
    body += (
        f'<p class="pills-label">'
        f'{esc(_t(lang, "es_lite_result_count", count=len(response.results)))} '
        f'· {response.latency_ms} ms</p>'
    )
    too_long = response.meta.get("too_long")
    if isinstance(too_long, int):
        shown = query if len(query) <= 24 else f"{query[:24]}…"
        body += f'<p class="warn">{esc(_t(lang, "tooLong", shown=shown, max=_fmt_count(too_long, lang)))}</p>'
    elif response.results:
        body += "".join(_result_card(result, lang) for result in response.results)
    else:
        body += f'<p class="notice">{esc(_t(lang, "es_lite_no_results"))}</p>'
    page = _render_page(request, _t(lang, "lite_resultsTitle", query=query), body)
    page.set_cookie(
        _RECENT_COOKIE,
        _recent_cookie_value(request.cookies.get(_RECENT_COOKIE, ""), query),
        max_age=_COOKIE_MAX_AGE,
        samesite="lax",
        secure=_secure_cookie(request),
    )
    return page


@router.get("/es/lite/history", response_class=HTMLResponse)
def es_lite_history(request: Request) -> HTMLResponse:
    lang = _controls_lang(request)
    recent = _read_recent(request)
    body = f'<h1>{esc(_t(lang, "recentSearches"))}</h1>'
    if recent:
        # Plain pills, matching the Spanish Lite home's pinned searches.
        items = "".join(
            f'<a class="pill" rel="nofollow" href="/es/lite/search?q={quote(query, safe="")}">{esc(query)}</a>'
            for query in recent
        )
        label = esc(_t(lang, "recentSearches"))
        body += (
            f'<div class="pills" aria-label="{label}">{items}</div>'
            f'{_clear_history_form("/es/lite/history", lang)}'
        )
    else:
        body += f'<p>{esc(_t(lang, "noRecentSearches"))}</p>'
    return _render_page(request, _t(lang, "recentSearches"), body)


@router.get("/es/lite/conjugations", response_class=HTMLResponse, dependencies=[_search_limit])
def es_lite_conjugations(request: Request, word: str = Query(default="", max_length=150)) -> HTMLResponse:
    lang = _controls_lang(request)
    query = word.strip()
    body = ""
    if not query:
        body += f'<p class="notice">{esc(_t(lang, "es_lite_conj_no_word"))}</p>'
        return _render_page(request, _t(lang, "conjugations"), body)
    try:
        table = es_conjugations(query)
    except Exception as exc:
        return _lookup_error(request, lang, exc)
    if not table:
        body += f'<p class="notice">{esc(_t(lang, "es_lite_conj_no_data", word=query))}</p>'
        return _render_page(request, f"{_t(lang, 'conjugations')} — {query}", body)
    body += (
        f'<h1 lang="es">{esc(table["word"])}</h1><p class="pills-label">'
        f'{esc(_t(lang, "conjugations"))} ({len(table["inflected_forms"])})</p>'
    )
    body += _wiktionary_sources(table["word"], lang) + _conjugation_tables(table["inflected_forms"], lang)
    return _render_page(request, f"{_t(lang, 'conjugations')} — {table['word']}", body)


def _conjugation_tables(rows: list[dict], lang: str) -> str:
    labels = (
        ("combined-form", _t(lang, "es_lite_conj_clitics")),
        ("imperative", _t(lang, "es_lite_conj_imperative")),
        ("subjunctive", _t(lang, "es_lite_conj_subjunctive")),
        ("conditional", _t(lang, "es_lite_conj_conditional")),
        ("indicative", _t(lang, "es_lite_conj_indicative")),
        ("infinitive", _t(lang, "es_lite_conj_nonfinite")),
        ("gerund", _t(lang, "es_lite_conj_nonfinite")),
        ("participle", _t(lang, "es_lite_conj_nonfinite")),
    )
    buckets: dict[str, list[dict]] = {}
    for row in rows:
        surface = row.get("surface") or ""
        if not any(char.isalpha() for char in surface):
            continue
        form = row.get("form") or ""
        label = next((name for needle, name in labels if needle in form), None)
        if label:
            buckets.setdefault(label, []).append(row)
    parts = []
    for label, grouped in buckets.items():
        parts.append(
            f'<table class="conj-page-table"><caption>{esc(label)}</caption><thead><tr>'
            f'<th>{esc(_t(lang, "form"))}</th><th>{esc(_t(lang, "written"))}</th></tr></thead><tbody>'
        )
        parts.extend(
            f'<tr><th scope="row">{esc((row.get("form") or "").replace("-", " "))}</th>'
            f'<td lang="es">{esc(row.get("surface"))}</td></tr>'
            for row in grouped
        )
        parts.append('</tbody></table>')
    return "".join(parts)


@router.get("/es/lite/about", response_class=HTMLResponse)
def es_lite_about(request: Request) -> HTMLResponse:
    """Same About document as Japanese Lite, with Spanish pack chrome/credits."""
    lang = _controls_lang(request)
    return _about_page(
        request,
        brand_markup=_header(hero=False, lang=lang),
        footer_markup=_FOOTER,
        canonical=request.url.path.removeprefix("/es"),
    )


@router.get("/es/lite/privacy", response_class=HTMLResponse)
def es_lite_privacy(request: Request) -> HTMLResponse:
    lang = _controls_lang(request)
    title = _t(lang, "privacy")
    body = f'<h1>{esc(title)}</h1><p>{esc(_t(lang, "es_lite_privacy_text"))}</p>'
    return _render_page(request, title, body)


@router.get("/es/lite/etymology", response_class=HTMLResponse, dependencies=[_search_limit])
def es_lite_etymology(
    request: Request, lang: str = Query(default="", max_length=160), offset: int = Query(default=0, ge=0),
) -> HTMLResponse:
    lang = lang.strip()
    ui_lang = _controls_lang(request)
    title = _t(ui_lang, "es_lite_etymology")
    if not lang:
        try:
            facets = es_etymology_facets()
        except Exception as exc:
            return _lookup_error(request, ui_lang, exc)
        cards = "".join(
            f'<li class="kg-card"><a href="/es/lite/etymology?lang={quote(item["lang"], safe="")}">'
            f'<span class="kv-value">{esc(item["name"])}</span><span class="kg-meta">'
            f'{esc(_t(ui_lang, "es_lite_entries", count=_fmt_count(item["count"], ui_lang)))}</span></a></li>'
            for item in facets
        )
        body = (
            f'<h1 class="kgroup-title">{esc(title)}</h1>'
            f'<p class="kgroup-sub">{esc(_t(ui_lang, "es_lite_origin_intro"))}</p>'
            f'<ul class="kg-grid">{cards}</ul>'
        )
        return _render_page(request, title, body)
    try:
        page = es_etymology_page(lang, offset, _PAGE_SIZE)
    except Exception as exc:
        return _lookup_error(request, ui_lang, exc)
    if not page:
        body = (
            f'<h1 class="kgroup-title">{esc(title)}</h1>'
            f'<p class="notice">{esc(_t(ui_lang, "es_lite_no_origins"))}</p>'
        )
        return _render_page(request, title, body)
    cards = "".join(_result_card(item, ui_lang) for item in page["results"])
    base = f"/es/lite/etymology?lang={quote(lang, safe='')}"
    paging = []
    if offset:
        previous = max(0, offset - _PAGE_SIZE)
        paging.append(f'<a class="btn" href="{base}&offset={previous}">{esc(_t(ui_lang, "previous"))}</a>')
    pages = (page["total"] + _PAGE_SIZE - 1) // _PAGE_SIZE
    if pages > 1:
        label = _t(
            ui_lang, "pageOf",
            page=_fmt_count(offset // _PAGE_SIZE + 1, ui_lang), pages=_fmt_count(pages, ui_lang),
        )
        paging.append(f'<span class="kg-pager-label">{esc(label)}</span>')
    if offset + _PAGE_SIZE < page["total"]:
        following = offset + _PAGE_SIZE
        paging.append(f'<a class="btn" href="{base}&offset={following}">{esc(_t(ui_lang, "next"))}</a>')
    pager = (
        f'<nav class="kg-pager" aria-label="{esc(_t(ui_lang, "groupPages"))}">{" ".join(paging)}</nav>'
        if len(paging) > 1 else ""
    )
    body = (
        f'<h1 class="kgroup-title"><span lang="es">{esc(page["name"])}</span> '
        f'<span class="kgroup-total">{_fmt_count(page["total"], ui_lang)}</span></h1>'
        f'<p class="kgroup-sub">{esc(_t(ui_lang, "es_lite_entries", count=_fmt_count(page["total"], ui_lang)))}</p>'
        f'{cards}{pager}'
    )
    return _render_page(request, f"{page['name']} — {title}", body)


@router.get("/es/lite/families", response_class=HTMLResponse)
def es_lite_families(request: Request, word: str = "") -> HTMLResponse:
    """Word families derived from Wiktionary etymology links."""
    ui_lang = _controls_lang(request)
    title = _t(ui_lang, "familiesTitle")
    families = es_families()
    chosen = next((f for f in families if f["word"].lower() == word.strip().lower()), None) if word else None
    if chosen:
        cards = "".join(
            f'<li class="kg-card"><a href="{_href("/es/lite/search", q=member["word"])}">'
            f'<span class="kv-value" lang="es">{esc(member["word"])}</span>'
            f'<span class="kg-meta">{esc(member["gloss"])}</span></a></li>'
            for member in chosen["members"]
        )
        count = _fmt_count(len(chosen["members"]), ui_lang)
        label = esc(_t(ui_lang, "familiesMembers", count=count))
        body = (
            f'<h1 class="kgroup-title"><span lang="es">{esc(chosen["word"])}</span> '
            f'<span class="kgroup-total">{count}</span></h1>'
            f'<p class="kgroup-sub">{label}</p>'
            f'{_wiktionary_sources(chosen["word"], ui_lang)}<ul class="kg-grid">{cards}</ul>'
        )
        return _render_page(request, f"{chosen['word']} — {title}", body)
    def _card(family: dict) -> str:
        count = _fmt_count(len(family["members"]), ui_lang)
        label = esc(_t(ui_lang, "familiesMembers", count=count))
        return (
            f'<li class="kg-card"><a href="{_href("/es/lite/families", word=family["word"])}">'
            f'<span class="kv-value" lang="es">{esc(family["word"])}</span>'
            f'<span class="kg-meta">{label}</span></a></li>'
        )

    cards = "".join(_card(family) for family in families)
    body = (
        f'<h1 class="kgroup-title">{esc(title)} '
        f'<span class="kgroup-total">{_fmt_count(len(families), ui_lang)}</span></h1>'
        f'<p class="kgroup-sub">{esc(_t(ui_lang, "familiesIntro"))} '
        '<a href="https://es.wiktionary.org/" target="_blank" rel="noopener noreferrer">Wiktionary</a>.</p>'
        f'<ul class="kg-grid">{cards}</ul>'
    )
    return _render_page(request, title, body)


def _explore_card(row: dict, section: ExploreSection, lang: str) -> str:
    word = row["word"]
    badge = ""
    if pattern := VERB_PATTERNS.get(row.get("pattern", "")):
        badge = f' <span class="badge">{pattern}: <span lang="es">{esc(row["form"])}</span></span>'
    parts = [f'<article class="entry es-explore-card"><h2 class="es-headword" lang="es">{esc(word)}{badge}</h2>']
    gloss_languages = ("es", "en")
    if section == "verbs":
        show_spanish = bool(row.get("gloss_es")) and (lang == "es" or not row.get("gloss_en"))
        gloss_languages = ("es",) if show_spanish else ("en",)
    parts.extend(
        f'<p lang="{code}">{esc(gloss)}</p>'
        for code in gloss_languages if (gloss := row.get(f"gloss_{code}"))
    )
    if example := row.get("example"):
        label = esc(_t(lang, "es_explore_example"))
        parts.append(f'<p><strong>{label}:</strong> <span lang="es">{esc(example)}</span></p>')
    if section == "verbs":
        # Two actions, mirroring the SPA and the Japanese Lite cards: the
        # sourced conjugation table and Reikun's own entry for the word.
        actions = []
        if row.get("has_conjugations"):
            actions.append(
                f'<a href="{_href("/es/lite/conjugations", word=word)}">{esc(_t(lang, "conjugations"))}</a>'
            )
        actions.append(
            f'<a href="{_href("/es/lite/search", q=word)}">{esc(_t(lang, "es_explore_entry"))}</a>'
        )
        parts.append(f'<p class="conj-link">{" ".join(actions)}</p>')
    else:
        title = quote(word.replace(" ", "_"), safe="")
        source = row.get("source", "es")
        sources = []
        if source == "es":
            sources.append((f"https://es.wiktionary.org/wiki/{title}#Español", "es_lite_wiktionary"))
        if source == "en":
            sources.append((f"https://en.wiktionary.org/wiki/{title}#Spanish", "es_explore_english_source"))
        credits = " · ".join(f'<a href="{url}">{esc(_t(lang, label))}</a>' for url, label in sources)
        if source == "es":
            link = _href("/es/lite/search", q=word)
            credits = f'<a href="{link}">{esc(_t(lang, "es_explore_entry"))}</a> · {credits}'
        parts.append(f'<p class="es-lite-credit">{credits}</p>')
    parts.append("</article>")
    return "".join(parts)


def _explore_select(name: str, label: str, choices: list[tuple[str, str]], selected: str) -> str:
    options = "".join(
        f'<option value="{value}"{" selected" if selected == value else ""}>{esc(text)}</option>'
        for value, text in choices
    )
    return f'<label>{esc(label)}<select name="{name}">{options}</select></label>'


def _render_explore(request: Request, section: ExploreSection) -> HTMLResponse:
    lang = _controls_lang(request)
    title = _t(lang, f"es_explore_{section}")
    path = f"/es/lite/{section}"
    query = request.query_params
    q = query.get("q", "")[:EXPLORE_QUERY_MAX]
    ending = query.get("ending", "")
    pattern = query.get("pattern", "")
    requested_kind = query.get("kind", "")
    kind = requested_kind if requested_kind in EXPRESSION_KINDS else "idiom"
    requested_page = query.get("page", "")
    page_no = 1
    if len(requested_page) <= 5 and requested_page.isascii() and requested_page.isdecimal():
        page_no = min(10_000, int(requested_page))
    try:
        listing = es_explore_page(section, q=q, ending=ending, pattern=pattern, kind=kind, page=page_no)
    except ExploreUnavailable as exc:
        return _lookup_error(request, lang, exc)

    def browse_href(page: int = 1, *, tab: str = kind) -> str:
        params: dict[str, object] = {}
        if q:
            params["q"] = q
        if section == "verbs":
            if ending in VERB_ENDINGS:
                params["ending"] = ending
            if pattern in VERB_PATTERNS:
                params["pattern"] = pattern
        elif tab == "proverb":
            params["kind"] = tab
        if page > 1:
            params["page"] = page
        return _href(path, **params)

    filters = tabs = ""
    if section == "verbs":
        all_option = ("", _t(lang, "es_explore_all"))
        endings = [all_option, *((suffix, f"-{suffix}") for suffix in VERB_ENDINGS[:-1]),
                   ("pronominal", _t(lang, "es_explore_pronominal"))]
        filters = '<div class="es-explore-filters">' + _explore_select(
            "ending", _t(lang, "es_explore_ending"), endings, ending,
        ) + _explore_select(
            "pattern", _t(lang, "es_explore_pattern"), [all_option, *VERB_PATTERNS.items()], pattern,
        ) + "</div>"
    else:
        if kind == "proverb":
            filters = '<input type="hidden" name="kind" value="proverb">'
        links = "".join(
            f'<a class="kana-tab{" sel" if tab == kind else ""}" href="{browse_href(tab=tab)}"'
            f'{" aria-current=\"page\"" if tab == kind else ""}>'
            f'{esc(_t(lang, f"es_explore_{tab}"))}</a>'
            for tab in EXPRESSION_KINDS
        )
        tabs = f'<nav class="kana-tabs" aria-label="{esc(title)}">{links}</nav>'

    search = esc(_t(lang, "search"))
    count = _fmt_count(listing["total"], lang)
    cards = "".join(_explore_card(row, section, lang) for row in listing["results"])
    if not cards:
        cards = f'<p class="notice">{esc(_t(lang, "es_explore_empty"))}</p>'
    paging = ""
    if listing["pages"] > 1:
        current = listing["page"]
        page_label = _t(lang, "pageOf", page=_fmt_count(current, lang), pages=_fmt_count(listing["pages"], lang))
        previous = (
            f'<a class="btn" href="{browse_href(current - 1)}">{esc(_t(lang, "previous"))}</a>'
            if current > 1 else ""
        )
        following = (
            f'<a class="btn" href="{browse_href(current + 1)}">{esc(_t(lang, "next"))}</a>'
            if current < listing["pages"] else ""
        )
        paging = (
            f'<nav class="kg-pager" aria-label="{esc(_t(lang, "groupPages"))}">'
            f'{previous}<span class="kg-pager-label">{esc(page_label)}</span>{following}</nav>'
        )
    desc = esc(_t(lang, f"es_explore_{section}_desc"))
    return _render_page(request, title, (
        f'<h1 class="kgroup-title">{esc(title)} <span class="kgroup-total">{count}</span></h1>'
        f'<p class="kgroup-sub">{desc}</p>{tabs}'
        f'<form class="es-explore-form" method="get" action="{path}" role="search">{filters}'
        f'<div class="search"><input type="search" name="q" value="{esc(q)}" maxlength="{EXPLORE_QUERY_MAX}"'
        f' aria-label="{search}" placeholder="{search}"><button type="submit">{search}</button></div></form>'
        f'{cards}{paging}'
    ))


@router.get("/es/lite/verbs", response_class=HTMLResponse)
def es_lite_verbs(request: Request) -> HTMLResponse:
    return _render_explore(request, "verbs")


@router.get("/es/lite/idioms", response_class=HTMLResponse)
def es_lite_idioms(request: Request) -> HTMLResponse:
    return _render_explore(request, "idioms")
