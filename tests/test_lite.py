"""Smoke tests for the JavaScript-free UI (/lite).

Everything here is backed by committed data or request validation, so it runs
without Qdrant or an LLM — /lite/search result rendering and /lite/conjugations
lookups need live services and stay out of CI scope (cookies, toggles and the
hero are verified without them).
"""

import json
import re
import time
from pathlib import Path
from urllib.parse import quote, unquote

import pytest
from fastapi.testclient import TestClient

from app import lite
from app.api import APP_VERSION, app
from app.lite import es as es_lite

client = TestClient(app)


def _lite_css() -> str:
    """The Lite stylesheet (palette included) — served once, cached forever."""
    return client.get("/lite/static/lite.css").text


def test_home_is_html_without_javascript() -> None:
    r = client.get("/lite")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert 'action="/lite/search"' in r.text and 'name="q"' in r.text
    assert "<script" not in r.text.lower()


def test_spanish_lite_home_is_spanish_static_and_branded() -> None:
    page = TestClient(app, base_url="http://localhost:8000").get("/es/lite", headers={"x-reikun-language-pack": "es"})
    assert page.status_code == 200
    assert '<html lang="es"' in page.text
    assert 'action="/es/lite/search"' in page.text
    # Navigation follows the request origin, not a hardcoded production host.
    assert 'href="http://localhost:8000/es"' in page.text
    assert "The open Spanish dictionary" in page.text
    assert 'class="alpha-glyph"' in page.text and ">Lite</span>" in page.text
    assert ">hablar<" in page.text and ">meander<" in page.text
    assert ">sobremesa<" in page.text and ">raining cats and dogs<" in page.text
    assert "/es/lite/etymology" in page.text and "/es/lite/families" in page.text
    assert "/es/lite/conjugations" not in page.text.split("<main", 1)[1]
    assert "kanji" not in page.text.lower()
    assert "About</a>" in page.text and "Licenses &amp; sources" in page.text
    assert "Acerca de" not in page.text and "Wikcionario" not in page.text
    assert "<script" not in page.text.lower()


def test_spanish_lite_carries_all_six_chrome_controls() -> None:
    page = TestClient(app, base_url="http://localhost:8000").get("/es/lite", headers={"x-reikun-language-pack": "es"})
    controls = page.text.split('class="controls"')[1].split("<main", 1)[0]
    markers = ("edition-switch", "icon-full", "icon-history", "status-dot", "theme-toggle", "lang-menu")
    assert all(marker in controls for marker in markers)
    order = [controls.index(marker) for marker in markers]
    assert order == sorted(order)
    # Sister switch stays inside this variant and wears the Japanese emblem.
    assert 'href="http://localhost:8000/lite"' in controls
    assert 'src="/icons/emblem.svg"' in controls


def test_spanish_lite_search_is_server_rendered_and_updates_shared_history(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.common.query_rewrite import Rewrite
    from app.es.search import SearchResponse

    hit = {
        "reading": "hablar", "ipa": "/a\\u02c8blaɾ/", "meanings": ["to speak"],
        "definitions_es": ["Expresar algo usando palabras."],
        "audio_source_url": "https://commons.wikimedia.org/wiki/File:Es-hablar.ogg",
        "etymology_es": ["Del castellano antiguo fablar."],
        "origin_languages": ["castellano antiguo"],
        "senses": [{"pos": ["verb"]}],
        "inflected_forms": [{"form": "indicative present", "surface": "hablo"}],
        "examples_es": [{
            "spanish": "Ayer hablé con Ana.", "english": "I spoke with Ana yesterday.",
            "spanish_id": 101, "english_id": 202, "spanish_author": "autor_es",
            "english_author": "author_en", "license": "CC BY 2.0 FR",
        }],
    }

    monkeypatch.setattr(es_lite, "search_es", lambda query, count: SearchResponse(
        results=(hit,), rewrite=Rewrite(original=query, query=query, method="none"), mode="es", latency_ms=3
    ))
    headers = {"x-reikun-language-pack": "es"}
    page = client.get("/es/lite/search", params={"q": "hablar"}, headers=headers)
    assert page.status_code == 200 and "<script" not in page.text.lower()
    assert "to speak" in page.text and "Expresar algo usando palabras." in page.text
    assert "Del castellano antiguo fablar." in page.text
    assert 'href="https://commons.wikimedia.org/wiki/File:Es-hablar.ogg"' in page.text
    assert "<audio" not in page.text
    assert 'href="/es/lite/etymology?lang=castellano%20antiguo"' in page.text
    assert 'href="/es/lite/conjugations?word=hablar"' in page.text
    assert "Ayer hablé con Ana." in page.text
    assert 'href="https://tatoeba.org/en/sentences/show/101"' in page.text
    assert "lite_recent_es=" in page.headers.get("set-cookie", "")
    assert "wiktionary.org" not in page.text


def test_lite_history_is_separate_by_edition() -> None:
    client.cookies.clear()
    client.cookies.set("lite_recent", quote(json.dumps(["old-mixed-search"]), safe=""))
    client.cookies.set("lite_recent_es", quote(json.dumps(["sobremesa"]), safe=""), domain="testserver.local")
    client.cookies.set("lite_recent_ja", quote(json.dumps(["走る"]), safe=""))
    try:
        history = client.get("/es/lite/history")
        assert history.status_code == 200
        assert "Búsquedas recientes" in history.text
        assert 'href="/es/lite/search?q=sobremesa"' in history.text
        assert '<a class="icon-link" href="/es/lite/history" title="Búsquedas recientes"' in history.text
        assert 'aria-current="page"><span class="icon icon-history"' in history.text
        assert "走る" not in history.text and "old-mixed-search" not in history.text
        japanese = client.get("/lite/history").text
        assert ">走る</a>" in japanese and "sobremesa" not in japanese and "old-mixed-search" not in japanese

        cleared = client.post("/lite/recent/clear", data={"next": "/es/lite/history"})
        assert "sobremesa" not in cleared.text
        assert 'lite_recent_es="[]"' in cleared.history[0].headers["set-cookie"]
        assert ">走る</a>" in client.get("/lite/history").text
    finally:
        client.cookies.clear()


def test_spanish_lite_etymology_and_conjugations_use_pack_data(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.lite import es as es_lite

    monkeypatch.setattr(es_lite, "es_etymology_facets", lambda: [
        {"lang": "latín", "name": "Latín", "count": 100},
    ])
    monkeypatch.setattr(es_lite, "es_etymology_page", lambda lang, offset, limit: {
        "lang": lang, "name": "Latín", "total": 100, "offset": offset,
        "results": [{
            "reading": "casa", "meanings": ["house"],
            "definitions_es": ["Del latín casa."],
            "origin_languages": ["latín"],
            "etymology_es": ["Del latín casa (choza)."],
            "senses": [], "inflected_forms": [],
        }],
    })
    monkeypatch.setattr(es_lite, "es_conjugations", lambda word: {
        "word": "hablar", "inflected_forms": [
            {"form": "indicative present", "surface": "hablo"},
        ],
    })
    headers = {"x-reikun-language-pack": "es"}
    facets = client.get("/es/lite/etymology", headers=headers)
    assert facets.status_code == 200
    assert 'href="/es/lite/etymology?lang=lat%C3%ADn"' in facets.text
    entries = client.get("/es/lite/etymology", params={"lang": "latín"}, headers=headers)
    assert "Del latín casa (choza)." in entries.text and "wiktionary.org" not in entries.text
    conjugations = client.get("/es/lite/conjugations", params={"word": "hablar"}, headers=headers)
    assert conjugations.status_code == 200
    assert "hablo" in conjugations.text and 'lang="es"' in conjugations.text
    assert "wiktionary.org" not in conjugations.text


def test_kanji_group_freq_page_labels(monkeypatch) -> None:
    """The freq listing renders the localized Top-N label (en) and cards."""
    fake_cards = {
        "by": "freq", "value": 100, "label": "Top 100", "total": 2500, "offset": 0,
        "kanjis": [{"literal": "日", "meanings": ["sun"], "on_yomi": ["ニチ"], "kun_yomi": [],
                    "stroke_count": 4, "freq": 1, "jlpt_level": 4, "meta": []}],
    }
    monkeypatch.setattr(lite, "kanji_group_cards", lambda *a, **k: fake_cards)
    r = client.get("/lite/kanji/group", params={"by": "freq", "value": 100})
    assert r.status_code == 200
    assert "Top 100" in r.text


def test_home_browse_links() -> None:
    client.cookies.clear()
    home = client.get("/lite").text
    # Same three browse tiles as the SPA homepage grid — glyph, title,
    # description and link. The kana tile is the Plex JP あ (text, no icon face).
    assert home.count('class="browse-tile"') == 4
    assert 'href="/lite/kanji/group"' in home
    assert 'href="/lite/loanwords"' in home
    assert 'href="/lite/loanwords/wasei"' in home
    assert 'href="/lite/kana"' in home
    assert 'class="browse-icon tile-kana"' in home
    # Tiles draw from the subset icon font like the top-right controls.
    assert home.count('class="icon icon-') >= 4
    assert 'icon-book-open-text' in home and 'icon-lang' in home


def test_lite_top_bar_is_fixed_with_corner_chrome() -> None:
    """Both halves of the top bar are viewport-fixed. The bar used to sit in
    body's centered column, so right-alignment could never reach the corner."""
    css = client.get("/lite/static/lite.css").text
    assert ".header-brand-chip,.controls{position:fixed;top:var(--header-inset);" in css
    assert ".header-brand-chip{left:var(--header-inline);" in css
    assert ".controls{right:var(--header-inline);" in css
    assert "padding:var(--topbar-h) var(--content-gutter) var(--space-8)" in css
    assert "--topbar-h:4rem;" in css
    assert "--section-gap:var(--space-4);--rule-gap:var(--space-4);" in css


def test_lite_serves_the_plex_mirror() -> None:
    client.cookies.clear()
    css = client.get("/lite/fonts/fonts.css")
    assert css.status_code == 200
    assert css.headers["cache-control"] == "public, max-age=31536000, immutable"
    body = css.text
    assert "@font-face" in body
    assert "reikun-sans-jp-w400-japanese" in body
    home = client.get("/lite").text
    marker = '<link rel="stylesheet" href="/lite/fonts/fonts.css'
    assert marker in home
    # The mirror is declared before the lite stylesheet (faces first).
    assert home.index(marker) < home.index('<link rel="stylesheet" href="/lite/static/lite.css')
    sample = client.get("/lite/fonts/files/reikun-sans-jp-w400-japanese-e5e9ee94.woff2")
    assert sample.status_code == 200
    assert sample.headers["content-type"].startswith("font/woff2")
    assert sample.content[:4] == b"wOF2"
    # Traversal and unknown shapes never leave the files dir.
    assert client.get("/lite/fonts/files/../../app/lite/__init__.py").status_code == 404
    assert client.get("/lite/fonts/files/fonts.css").status_code == 404


def test_kana_page_lists_gojuon() -> None:
    client.cookies.clear()
    r = client.get("/lite/kana")
    assert r.status_code == 200
    # Both tabs, hiragana chart by default, every link stays inside lite.
    assert 'href="/lite/kana?variant=hiragana"' in r.text
    assert 'href="/lite/kana?variant=katakana"' in r.text
    assert ">あ<" in r.text and ">ん<" in r.text and ">ぽ<" in r.text
    assert 'href="/kana"' not in r.text
    kata = client.get("/lite/kana?variant=katakana").text
    assert ">ア<" in kata and ">ン<" in kata and ">ポ<" in kata
    # Unknown variant → silent fallback to hiragana (SPA parity), not a 400.
    bad = client.get("/lite/kana?variant=romaji")
    assert bad.status_code == 200
    assert "あ" in bad.text and "ア" not in bad.text


@pytest.mark.parametrize("lang", ["hi", "mr"])
@pytest.mark.parametrize(
    ("variant", "kana"),
    [("hiragana", "ざじずぜぞぢづ"), ("katakana", "ザジズゼゾヂヅ")],
)
def test_kana_page_shows_localized_devanagari_labels(lang: str, variant: str, kana: str) -> None:
    client.cookies.clear()
    response = client.get("/lite/kana", params={"variant": variant}, headers={"Cookie": f"lite_lang={lang}"})
    assert response.status_code == 200
    labels = {
        "hi": ["ज़ा", "जी", "ज़ू", "ज़े", "ज़ो", "जी", "ज़ू"],
        "mr": ["झा", "जी", "झू", "झे", "झो", "जी", "झू"],
    }[lang]
    for glyph, label in zip(kana, labels, strict=True):
        assert (
            f'<span class="kg-glyph" lang="ja">{glyph}</span><span class="kg-meta" lang="{lang}">{label}</span>'
            in response.text
        )


def test_home_mirrors_spa_hero_and_examples() -> None:
    r = client.get("/lite")
    # Same brand subtext and tagline as the Svelte hero (brand.ts / i18n),
    # plus the SPA's example-search pills, the random-kanji button, and the
    # LITE tag next to the title (like the compact header).
    assert "Semantic Japanese Dictionary &amp; Reading Assistant" in r.text
    assert "/lite/kanji/random" in r.text
    assert "咲く" in r.text and "大君" in r.text and "courage" in r.text and "to walk" in r.text
    # The no-JS random button is a formaction submit, not a script.
    assert 'formaction="/lite/kanji/random"' in r.text
    assert '<span class="lite-caps">Lite</span>' in r.text
    assert 'class="tagline"' in r.text


@pytest.mark.parametrize("lang", ["en", "es", "ja", "hi", "mr"])
def test_brand_lockup_follows_page_and_locale(lang: str) -> None:
    def brand_link(path: str) -> str:
        response = client.get(path, headers={"Cookie": f"lite_lang={lang}"})
        assert response.status_code == 200
        if path == "/lite":
            pattern = r'<header class="hero">.*?</header>'
        else:
            pattern = r'<div class="header-brand-chip">.*?</div>'
        match = re.search(pattern, response.text, re.S)
        assert match is not None
        return match.group()

    home = brand_link("/lite")
    inside = brand_link("/lite/kana")
    wordmark = (
        '<span class="brand-wordmark" lang="en">Reikun'
        '<span class="lite-group"><span class="lite-caps">Lite</span></span></span>'
    )
    assert wordmark in home and wordmark not in inside  # hero title, logo-only chip
    assert 'class="brand-icon"' in inside and 'aria-label="' in inside
    assert 'class="brand-kanji"' in home
    assert ">例</a>" in home and ">訓</a>" in home
    assert 'class="brand-kanji"' not in inside
    assert "title=" not in home
    assert f'title="{lite.esc(lite._t(lang, "backToSearch"))}"' in inside


@pytest.mark.parametrize("path", ["theme", "lang", "furigana", "transliterate", "recent/clear"])
def test_preference_actions_reject_get_and_head(path: str) -> None:
    for method in ("GET", "HEAD"):
        response = client.request(method, f"/lite/{path}?v=dark", follow_redirects=False)
        assert response.status_code == 405
        assert "set-cookie" not in response.headers


def test_spanish_preference_form_returns_to_spanish_page() -> None:
    local = TestClient(app)
    home = local.get("/es/lite").text
    assert 'method="post" action="/lite/lang"' in home
    assert 'name="next" value="/es/lite"' in home
    response = local.post("/lite/lang", data={"v": "es", "next": "/es/lite"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/es/lite"
    assert "lite_lang=es" in response.headers["set-cookie"]


def test_search_row_buttons_are_one_consistent_style() -> None:
    home = client.get("/lite").text
    # All text, same .btn treatment — no lone kana glyph sticking out.
    assert ">Search</button>" in home and ">Random kanji</button>" in home
    assert ">Furigana</button>" in home
    assert ">あ</a>" not in home


def test_theme_toggle_is_one_click_and_variant_switch(monkeypatch) -> None:
    from app import lite as lite_module

    monkeypatch.setattr(lite_module, "WEB_BASE_URL", "http://127.0.0.1:5173")
    local = TestClient(app, base_url="http://127.0.0.1:5173")
    home = local.get("/lite").text
    # System default: both directions are rendered as icon buttons but the CSS
    # hides the one matching the OS scheme — exactly one clickable toggle on
    # first visit, no explicit "system" option (as the SPA's popover would need).
    assert 'class="theme-toggle"' in home and "to-light" in home and "to-dark" in home
    assert 'action="/lite/theme"' in home  # both directions present
    assert 'aria-label="Switch to the light theme"' in home
    assert 'aria-label="Switch to the dark theme"' in home
    controls = home.split("<main>")[0].split('class="controls"')[1].split("skip-link")[0]
    # Controls mirror the SPA's header cluster order and icon set — full
    # switch, status dot, theme sun/moon and the languages menu trigger — but
    # the glyphs come from the subset icon font (.icon-*), never SVG:
    # hardened browsers (svg.disabled) blank inline SVG for the no-JS
    # visitors lite serves.
    assert "<svg" not in controls
    assert 'class="icon icon-full"' in controls and 'class="icon icon-db"' in controls
    assert 'class="icon icon-sun"' in controls and 'class="icon icon-moon"' in controls
    assert 'class="icon icon-lang"' in controls
    assert 'class="icon icon-history"' in controls
    assert 'class="icon icon-chevron-down"' in controls
    assert 'aria-label="Switch to the full interface"' in controls
    assert 'class="icon-link"' in controls and 'class="status-dot' in controls
    assert 'class="theme-toggle"' in controls and 'class="lang-menu"' in controls
    # Same cluster order as the full UI: edition, variant, history, status,
    # appearance, language — the variant switch and History were swapped.
    order = [
        controls.index(marker)
        for marker in ("edition-switch", "icon-full", "icon-history", "status-dot", "theme-toggle", "lang-menu")
    ]
    assert order == sorted(order)
    assert "http://127.0.0.1:5173" in controls
    interior = local.get("/lite/history").text
    interior_controls = interior.split('class="controls"')[1].split("<main", 1)[0]
    assert 'class="icon icon-chevron-down"' in interior_controls
    assert 'class="icon icon-full"' in interior_controls and 'class="icon icon-history"' in interior_controls
    assert 'href="http://127.0.0.1:5173/history"' in interior_controls
    monkeypatch.undo()
    assert 'Switch to the full interface' not in client.get("/lite").text  # unset → button hidden


def test_theme_switch_sets_cookie_and_palette() -> None:
    client.cookies.clear()
    try:
        # System (no cookie) uses the media query; explicit dark works on any OS.
        r = client.post("/lite/theme", data={"v": "dark", "next": "/lite/search?q=日"}, follow_redirects=False)
        assert r.status_code == 303
        assert "lite_theme=dark" in r.headers.get("set-cookie", "")
        assert r.headers["location"] == "/lite/search?q=%E6%97%A5"  # starlette encodes
        dark = client.get("/lite")  # client keeps the cookie
        # The palette lives in the cached stylesheet; the page only says which
        # theme to use via data-theme on <html>.
        assert 'data-theme="dark"' in dark.text
        assert "--bg:#0c0c0d" in _lite_css()
        # One-click toggle: a pinned theme shows only the button to the other one.
        assert 'aria-label="Switch to the light theme"' in dark.text
        assert 'aria-label="Switch to the dark theme"' not in dark.text
        assert 'class="theme-toggle"' not in dark.text
        light = client.post("/lite/theme", data={"v": "light"}, follow_redirects=False)
        assert "lite_theme=light" in light.headers.get("set-cookie", "")
        light_page = client.get("/lite")
        assert 'data-theme="light"' in light_page.text
        assert "--bg:#f8f5ef" in _lite_css()
        # Unknown values leave the current choice alone (system is the default,
        # not a stored choice, so there is nothing to reset to).
        same = client.post("/lite/theme", data={"v": "nope"}, follow_redirects=False)
        assert "lite_theme" not in same.headers.get("set-cookie", "")
        assert next(c for c in client.cookies.jar if c.name == "lite_theme").value == "light"
    finally:  # restore the default even on failure — later tests depend on it
        client.cookies.clear()  # no cookie → system preference


def test_legacy_oled_cookie_resolves_to_dark() -> None:
    client.cookies.set("lite_theme", "oled")
    try:
        page = client.get("/lite")
        assert 'data-theme="dark"' in page.text
        assert "--bg:#0c0c0d" in _lite_css()
    finally:
        client.cookies.clear()
    # No cookie at all → "system": light base + media-query dark override.
    home = client.get("/lite")
    assert 'data-theme="system"' in home.text
    css = _lite_css()
    assert "--bg:#f8f5ef" in css and "prefers-color-scheme:dark" in css


def test_stroke_paths_are_outlines_like_the_spa() -> None:
    # KanjiVG `d`s are outlines — lite draws them stroked (fill:none), the way
    # the SPA's StrokeSvg does; filling them yields blobs.
    client.get("/lite/kanji/日")
    css = client.get("/lite/static/lite.css").text
    assert "fill:none;stroke:currentColor" in css


def test_status_chip_is_a_native_disclosure() -> None:
    # The Lite status chip mirrors the SPA's status dot as a <details>
    # disclosure: the summary is the tinted glyph, and the panel carries the
    # same title/state/detail text the SPA's hover popover shows.
    client.cookies.clear()
    home = client.get("/lite")
    assert 'class="status-menu"' in home.text
    assert 'class="status-dot' in home.text
    assert 'class="status-pop"' in home.text
    assert 'class="popover-title"' in home.text
    assert 'class="status-line"' in home.text and 'class="status-sub"' in home.text
    controls = home.text.split('class="controls"')[1]
    assert controls.index("status-dot") < controls.index("theme-toggle") < controls.index("lang-menu")


@pytest.mark.parametrize(("path", "label"), [("/lite", "Header controls"), ("/es/lite", "Controles de la cabecera")])
def test_header_panel_starts_open_with_native_disclosures(path: str, label: str) -> None:
    client.cookies.clear()
    home = client.get(path).text
    panel_start = f'<details class="controls" open><summary class="icon-link" title="{label}" aria-label="{label}">'
    assert f'{panel_start}<span class="icon icon-chevron-down" aria-hidden="true"></span></summary>' in home
    actions = home.split('<div class="header-actions">', 1)[1].split("</main>", 1)[0]
    assert 'class="status-menu" name="header-menu"' in actions
    assert 'class="lang-menu" name="header-menu"' in actions
    assert actions.count('class="icon icon-check"') == 1
    assert "<script" not in home


def test_status_refresh_coalesces_onto_one_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    # While the snapshot is stale every rendered page schedules its own probe
    # as a background task — the single-flight guard must make the concurrent
    # ones no-op, or a burst of traffic after the TTL turns into a burst of
    # identical Qdrant probes. (A held _probe_lock stands in for the in-flight
    # probe; the guard is what the test pins, not the network.) The snapshot
    # is reset wholesale: other tests' requests run real background refreshes,
    # so the module state on entry isn't "never probed".
    monkeypatch.setattr(lite, "_status_snapshot", {"ok": None, "count": None, "at": 0.0, "error": None})
    probes: list[int] = []

    class _Count:
        count = 7

    class _FakeClient:
        def count(self, *a: object, **k: object) -> _Count:
            probes.append(1)
            return _Count()

    monkeypatch.setattr(lite, "qdrant_client", lambda: _FakeClient())
    with lite._probe_lock:  # a probe is "in flight"
        lite._refresh_status()  # the concurrent refresher: must fall back
        assert not probes  # …no probe of its own
        assert lite._status_snapshot["ok"] is None  # snapshot untouched
    lite._refresh_status()  # guard free → the single probe runs
    assert probes == [1]
    assert lite._status_snapshot["ok"] is True and lite._status_snapshot["count"] == 7


def test_spanish_status_chip_probes_the_spanish_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    seen: list[str] = []
    monkeypatch.setattr(lite, "_es_status_snapshot", {"ok": None, "count": None, "at": 0.0, "error": None})

    class _FakeClient:
        def count(self, collection: str, timeout: int = 2) -> SimpleNamespace:
            seen.append(collection)
            return SimpleNamespace(count=42)

    monkeypatch.setattr(lite, "qdrant_client", lambda: _FakeClient())
    lite._refresh_status("es")
    assert seen == ["es_words"]
    assert lite._es_status_snapshot["ok"] is True and lite._es_status_snapshot["count"] == 42
    page = client.get("/es/lite", headers={"x-reikun-language-pack": "es"})
    assert "status-dot" in page.text


def test_recent_cookie_is_only_displayed_on_the_private_history_page() -> None:
    value = quote(json.dumps(["走る"], separators=(",", ":")), safe="")
    client.cookies.set("lite_recent_ja", value)
    try:
        home = client.get("/lite")
        assert 'href="/lite/history"' in home.text
        assert "Example searches" in home.text and "走る" not in home.text
        history = client.get("/lite/history")
        assert history.headers["cache-control"] == "no-store"
        assert 'name="robots" content="noindex"' in history.text
        assert f'class="pill" rel="nofollow" href="/lite/search?q={quote("走る")}">走る</a>' in history.text
    finally:
        client.cookies.clear()


def test_recent_clear_redirects_and_writes_empty_shared_list() -> None:
    # Not a delete_cookie: the shared list is also read by the web UI, where an
    # absent cookie means "no shared state — keep your local copy" and would
    # resurrect the cleared history. An explicit [] clears every reader.
    r = client.post("/lite/recent/clear", data={"next": "/lite/history"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/lite/history"
    assert 'lite_recent_ja="[]"' in r.headers.get("set-cookie", "")  # starlette quotes the value


def test_recent_cookie_shared_shape_stays_within_browser_budget() -> None:
    # The cookie is the shared channel with the web UI (web/src/lib/recent.ts),
    # read on every request by both variants — it must survive the browser's
    # ~4KB per-cookie cap whatever the queries: the encoded value is capped,
    # over-long entries dropped, and the count closes on the SPA's list cap.
    long_items = [f"通{'語' * 120}" for _ in range(4)]  # 4 items x ~121 chars
    value = quote(json.dumps(long_items, separators=(",", ":")), safe="")
    client.cookies.set("lite_recent_ja", value)
    try:
        r = client.get("/lite/search", params={"q": "日"}, follow_redirects=False)
        set_cookie = r.headers.get("set-cookie", "")
        assert "lite_recent_ja=" in set_cookie
        encoded = set_cookie.split("lite_recent_ja=")[1].split(";")[0]
        assert len(encoded) <= 2400  # browsers cap a cookie near 4KB
        stored = json.loads(unquote(encoded))
        assert stored[0] == "日"  # newest entry always kept
        assert len(stored) <= 8 and all(len(i) <= 150 for i in stored)
        # oldest long entries were the ones dropped, never the new search
        assert len(json.loads(unquote(value))) > len(stored)
    finally:
        client.cookies.clear()


def test_recent_cookie_dedupes_duplicate_entries() -> None:
    # web/src/lib/recent.ts dedupes on read: a list written by an older build
    # may hold a duplicate, which would render twice in the pills. The newest
    # occurrence wins (the list is newest-first), order and cap otherwise.
    value = quote(json.dumps(["走る", "犬", "走る", "猫"], separators=(",", ":")), safe="")
    client.cookies.set("lite_recent_ja", value)
    try:
        history = client.get("/lite/history")
        assert history.text.count('>走る</a>') == 1
        assert history.text.count('>犬</a>') == 1
        assert history.text.count('>猫</a>') == 1
        # kept the *first* (most recent) occurrence: 走る still leads the list
        assert history.text.index('>走る</a>') < history.text.index('>犬</a>')
    finally:
        client.cookies.clear()


def test_recent_cookie_drops_lone_surrogates() -> None:
    # A lone UTF-16 surrogate (JSON "\ud83d") in an old or hand-crafted cookie
    # parses fine but explodes encoding the response — /lite/history would 500 on every
    # request until the cookie was cleared. The reader drops what can't survive
    # UTF-8; the valid entries still render.
    value = quote(json.dumps(["\ud83d", "走る", "犬"], separators=(",", ":")), safe="")
    client.cookies.set("lite_recent_ja", value)
    try:
        history = client.get("/lite/history")
        assert history.status_code == 200
        assert history.text.count('>走る</a>') == 1
        assert history.text.count('>犬</a>') == 1
    finally:
        client.cookies.clear()


def test_furigana_toggle_flips_cookie_and_hides_readings() -> None:
    client.cookies.clear()
    try:
        assert "<rt>" in client.get("/lite/kanji/家").text  # on by default
        r = client.post("/lite/furigana", data={"next": "/lite/search?q=家"}, follow_redirects=False)
        assert r.status_code == 303
        assert "lite_furi=0" in r.headers.get("set-cookie", "")
        assert r.headers["location"] == "/lite/search?q=%E5%AE%B6"  # starlette encodes
        card = client.get("/lite/kanji/家")  # client keeps the cookie
        assert card.status_code == 200 and "<rt>" not in card.text
        # And the toggle link reflects + can flip the state back.
        assert "/lite/furigana" in card.text
    finally:  # restore the default even on failure — later tests depend on it
        client.post("/lite/furigana", data={"next": "/lite"}, follow_redirects=False)
    assert "<rt>" in client.get("/lite/kanji/家").text


def test_furigana_next_is_sites_only() -> None:
    r = client.post("/lite/furigana", data={"next": "https://evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/lite"
    r = client.post("/lite/furigana", data={"next": "//evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/lite"


def test_search_without_query_shows_form() -> None:
    r = client.get("/lite/search")
    assert r.status_code == 200 and 'name="q"' in r.text


def test_kanji_page_from_committed_data() -> None:
    client.cookies.clear()  # furigana preference defaults to on
    r = client.get("/lite/kanji/家")
    assert r.status_code == 200
    assert "家" in r.text
    assert "<svg" in r.text and "<ruby" in r.text
    assert "/lite/kanji/group?by=" in r.text
    # The dedicated page gets its Furigana toggle — but no "Search X in the
    # dictionary" / "Random kanji" actions (that row was redundant noise).
    assert ">Furigana</button>" in r.text
    assert "Search 家 in the dictionary" not in r.text
    assert 'href="/lite/kanji/random"' not in r.text


def test_kanji_page_rejects_non_kanji() -> None:
    assert client.get("/lite/kanji/x").status_code == 400


def test_kanji_group_freq_band() -> None:
    # Cumulative Top-N semantics: value=100 → exactly the 100 most frequent
    # kanji; labels localize.
    r = client.get("/lite/kanji/group", params={"by": "freq", "value": 100})
    assert r.status_code == 200
    assert "/lite/kanji/" in r.text
    assert "100" in r.text
    r = client.get("/lite/kanji/group", params={"by": "freq", "value": "abc"})
    assert r.status_code == 200  # non-integer falls back to the picker, not 422
    assert "by=freq&amp;value=100" in r.text  # freq value picker, not a 422


def test_kanji_group_page() -> None:
    r = client.get("/lite/kanji/group", params={"by": "strokes", "value": 10})
    assert r.status_code == 200
    assert "/lite/kanji/" in r.text


def test_kanji_group_category_picker() -> None:
    # No `by` (or an unknown one) renders the category picker — the same
    # browse tiles as the homepage — not an error page.
    for params in ({}, {"by": "color"}):
        r = client.get("/lite/kanji/group", params=params)
        assert r.status_code == 200
        assert r.text.count('class="browse-tile"') == 4
        assert 'href="/lite/kanji/group?by=strokes"' in r.text
        assert 'href="/lite/kanji/group?by=grade"' in r.text
        assert 'href="/lite/kanji/group?by=jlpt"' in r.text
        assert 'href="/lite/kanji/group?by=freq"' in r.text


def test_kanji_group_value_picker() -> None:
    # A `by` without a usable value lists every available value + count,
    # under a title-cased heading, with no back-to-categories button.
    r = client.get("/lite/kanji/group", params={"by": "strokes"})
    assert r.status_code == 200
    assert "by=strokes&amp;value=1" in r.text
    assert "by=strokes&amp;value=34" in r.text
    assert "Strokes" in r.text
    assert "All categories" not in r.text


def test_kanji_group_non_integer_value_shows_picker_not_json() -> None:
    # FastAPI would answer an int parse failure with a bare JSON 422 body —
    # lite promises HTML, so the handler coerces and falls into the picker.
    r = client.get("/lite/kanji/group", params={"by": "strokes", "value": "abc"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "by=strokes&amp;value=" in r.text


def test_error_and_empty_pages_carry_the_controls_row() -> None:
    # Every lite page offers the theme toggle and variant switch — including
    # the empty form and error pages. A missing row would strand a pinned-theme
    # visitor (e.g. hitting /lite/search?q= empty on a stale bookmark).
    empty = client.get("/lite/search", params={"q": ""})
    assert empty.status_code == 200 and 'class="controls"' in empty.text
    client.cookies.clear()  # start from a pinned theme, like a returning visitor
    client.cookies.set("lite_theme", "dark")
    try:
        pinned = client.get("/lite/search", params={"q": ""})
        assert 'data-theme="dark"' in pinned.text and 'class="controls"' in pinned.text
    finally:
        client.cookies.clear()
    bad = client.get("/lite/kanji/x")
    assert bad.status_code == 400 and 'class="controls"' in bad.text


def test_random_kanji_redirects_to_card() -> None:
    r = client.get("/lite/kanji/random", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/lite/kanji/")
    # The pick joins the shared recents cookie — the same channel the SPA
    # reads — so the homepage pills show it after the redirect.
    set_cookie = r.headers.get("set-cookie", "")
    assert "lite_recent_ja=" in set_cookie
    char = unquote(r.headers["location"].rsplit("/", 1)[-1].split("?")[0])
    encoded = set_cookie.split("lite_recent_ja=")[1].split(";")[0].strip('"')
    assert json.loads(unquote(encoded))[0] == char


def test_conjugations_without_word_shows_notice() -> None:
    r = client.get("/lite/conjugations")
    assert r.status_code == 200
    assert "No word given" in r.text


def test_conjugations_carry_no_back_button(monkeypatch: pytest.MonkeyPatch) -> None:
    # Back buttons were removed everywhere: the browser's own Back is the
    # navigation model. The table page must not grow a replacement link.
    class FakeResults:
        def __init__(self) -> None:
            self.results = [
                {
                    "kanji_form": "発見",
                    "reading": "はっけん",
                    "inflected_forms": [
                        {"form": "辞書形", "surface": "発見する", "kana": "はっけんする"}
                    ],
                }
            ]

    monkeypatch.setattr(lite, "search", lambda *args, **kwargs: FakeResults())
    r = client.get("/lite/conjugations", params={"word": "発見"})
    assert r.status_code == 200
    assert 'class="conj-page-back"' not in r.text
    assert 'href="/lite/search?q=' not in r.text


def test_no_explain_in_lite() -> None:
    # Grammar explanations are intentionally absent from lite (LLM cost/ethics):
    # the route must not exist and the search page must not link to it.
    assert client.get("/lite/explain").status_code == 404
    home = client.get("/lite").text
    assert "explain" not in home.lower()


def test_about_page() -> None:
    r = client.get("/lite/about")
    assert r.status_code == 200
    assert "JMdict" in r.text and "KANJIDIC2" in r.text
    # SPA-parity sections and type treatment (mono labels, muted body).
    assert 'class="about"' in r.text
    assert "Data and sources" in r.text and "Privacy" in r.text and "Source" in r.text
    assert 'class="about-sources"' in r.text
    assert "VOICEVOX Nemo" in r.text and "full Japanese edition" in r.text
    assert "<audio" not in r.text
    assert "static stroke-order diagrams" in r.text and "animated stroke-order diagrams" not in r.text
    # Release version, server-rendered from pyproject.toml (no extra request).
    assert f"Reikun v{APP_VERSION}" in r.text
    # The privacy section links the dedicated policy page.
    assert 'href="/lite/privacy"' in r.text
    # Same section order as the SPA About, with a dedicated Version section and
    # the anchor the home page's lite note links to.
    assert '<h2 id="lite">' in r.text and "<h2>Version</h2>" in r.text
    assert 'href="/lite/about#lite"' in client.get("/lite").text


def test_about_page_has_no_external_assets() -> None:
    # Lite stays lean: stylesheet, icon font, the wordmark emblem and the
    # edition-switch emblem — nothing else is fetched from the network.
    r = client.get("/lite/about")
    assert r.text.count("<img") == 2
    assert 'class="brand-icon" src="/icons/emblem.svg"' in r.text
    assert 'class="edition-emblem"' in r.text and 'src="/icons/emblem-es.svg"' in r.text
    assert client.get("/lite/static/emblem.svg").status_code == 404


def test_privacy_page(monkeypatch: pytest.MonkeyPatch) -> None:
    # English in every language (legal text, like the footer), and
    # shared-cacheable like the About page. Pages are only shared once the
    # status chip says "Ready", so pin a fresh ready probe: CI has no Qdrant,
    # and a local one would make the result depend on it.
    monkeypatch.setitem(lite._status_snapshot, "ok", True)
    monkeypatch.setitem(lite._status_snapshot, "count", 1)
    monkeypatch.setitem(lite._status_snapshot, "at", time.monotonic())
    r = client.get("/lite/privacy")
    assert r.status_code == 200
    assert "Privacy Policy" in r.text
    assert "TELEMETRY_RETENTION_DAYS" in r.text
    assert "public" in r.headers["cache-control"]
    # The footer links it from every lite page.
    assert 'href="/lite/privacy"' in client.get("/lite").text


def test_language_toggle_flips_cookie_and_translates_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    client.cookies.clear()
    try:
        r = client.post("/lite/lang", data={"v": "ja", "next": "/lite/search?q=家"}, follow_redirects=False)
        assert r.status_code == 303
        assert "lite_lang=ja" in r.headers.get("set-cookie", "")
        assert r.headers["location"] == "/lite/search?q=%E5%AE%B6"  # starlette encodes
        home = client.get("/lite")  # client keeps the cookie
        assert '<html lang="ja"' in home.text
        assert ">検索</button>" in home.text  # search button
        assert 'class="lang-menu"' in home.text  # <details> disclosure menu
        assert 'aria-label="インターフェースの言語: 日本語"' in home.text  # menu labelled in-page language
        assert 'name="v" value="en"' in home.text  # English entry in the list
        # The About page follows the language (like the SPA's), so with a
        # language cookie it is private. The privacy policy's legal text stays
        # English in every language (like the footer), but its controls row
        # still localizes — so a non-English visitor gets a private copy too.
        # Pages are only shared once the status chip says "Ready", so pin a
        # fresh ready probe: CI has no Qdrant, and a local one would make the
        # result depend on it.
        monkeypatch.setitem(lite._status_snapshot, "ok", True)
        monkeypatch.setitem(lite._status_snapshot, "count", 1)
        monkeypatch.setitem(lite._status_snapshot, "at", time.monotonic())
        about = client.get("/lite/about")
        assert "Reikunについて" in about.text and "バージョン" in about.text
        assert "private" in about.headers["cache-control"]
        privacy = client.get("/lite/privacy")
        assert "Privacy Policy" in privacy.text
        assert "private" in privacy.headers["cache-control"]
        # Unknown values leave the current choice alone (same as /lite/theme).
        same = client.post("/lite/lang", data={"v": "nope"}, follow_redirects=False)
        assert "lite_lang" not in same.headers.get("set-cookie", "")
        assert next(c for c in client.cookies.jar if c.name == "lite_lang").value == "ja"
        # Redirect target stays on /lite paths.
        bad = client.post("/lite/lang", data={"v": "en", "next": "https://evil.example"}, follow_redirects=False)
        assert bad.headers["location"] == "/lite"
    finally:  # restore the default even on failure — later tests depend on it
        client.cookies.clear()



def test_result_card_renders_etymology_line() -> None:
    # lsource arrives raw ([{lang, text}]) from search(); the card enriches it
    # to "From Spanish — tabaco" with a BCP-47 lang tag on the source form.
    result = {
        "id": 1, "kanji_form": "タバコ", "reading": "たばこ",
        "kanji_forms": [], "readings": [], "meanings": ["tobacco, cigaret"],
        "example_sentences": [], "is_common": False, "text": "",
        "inflected_forms": [], "inflection": None, "score": 1.0,
        "lsource": [{"lang": "spa", "text": "tabaco"}],
        "reading_restrictions": {},
    }
    html_out = lite._result_card("", result, True, "en")
    assert "From Spanish" in html_out
    assert 'class="etym-src" lang="es"' in html_out and "tabaco" in html_out


def test_result_card_etymology_no_text_branch() -> None:
    result = {
        "id": 2, "kanji_form": None, "reading": "えるにーにょ",
        "kanji_forms": [], "readings": [], "meanings": ["El Niño"],
        "example_sentences": [], "is_common": False, "text": "",
        "inflected_forms": [], "inflection": None, "score": 1.0,
        "lsource": [{"lang": "spa", "text": ""}],
        "reading_restrictions": {},
    }
    html_out = lite._result_card("", result, True, "en")
    assert "From Spanish" in html_out and "etym-src" not in html_out


def test_loanwords_facet_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        lite, "loanword_facets",
        lambda: [{"lang": "spa", "name": "Spanish", "count": 164}],
    )
    r = client.get("/lite/loanwords")
    assert r.status_code == 200
    assert "Borrowed words" in r.text and "Spanish" in r.text and "164 words" in r.text
    assert 'class="kg-card"' in r.text and 'href="/lite/loanwords/spa"' in r.text


def test_loanwords_lang_page(monkeypatch: pytest.MonkeyPatch) -> None:
    result = {
        "id": 3, "kanji_form": "タバコ", "reading": "たばこ",
        "kanji_forms": [], "readings": [], "meanings": ["tobacco"],
        "example_sentences": [], "is_common": False, "text": "",
        "inflected_forms": [], "inflection": None, "score": 3.0,
        "lsource": [{"lang": "spa", "text": "tabaco", "label": "From Spanish", "tag": "es"}],
        "reading_restrictions": {},
    }
    monkeypatch.setattr(
        lite, "loanwords_page",
        lambda lang, offset, limit: {
            "lang": lang, "name": "Spanish", "total": 164, "offset": offset,
            "results": [result],
        } if lang == "spa" else None,
    )
    r = client.get("/lite/loanwords/spa")
    assert r.status_code == 200
    assert "タバコ" in r.text and "From Spanish" in r.text
    assert "All languages" not in r.text  # no back-to-facets button
    # Unknown language → the HTML 404 page, not a JSON error.
    bad = client.get("/lite/loanwords/zzz")
    assert bad.status_code == 404 and bad.headers["content-type"].startswith("text/html")


def test_loanwords_lang_page_furi_cookie_makes_it_private(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Cards hide readings when the furigana toggle is off — a shared cache
    # must not serve that variant to a visitor who wants them (and vice
    # versa). Same downgrade rule as the search page.
    monkeypatch.setitem(lite._status_snapshot, "ok", True)
    monkeypatch.setitem(lite._status_snapshot, "count", 1)
    monkeypatch.setitem(lite._status_snapshot, "at", time.monotonic())
    result = {
        "id": 3, "kanji_form": "タバコ", "reading": "たばこ",
        "kanji_forms": [], "readings": [], "meanings": ["tobacco"],
        "example_sentences": [], "is_common": False, "text": "",
        "inflected_forms": [], "inflection": None, "score": 3.0,
        "lsource": [{"lang": "spa", "text": "tabaco", "label": "From Spanish", "tag": "es"}],
        "reading_restrictions": {},
    }
    monkeypatch.setattr(
        lite, "loanwords_page",
        lambda lang, offset, limit: {
            "lang": lang, "name": "Spanish", "total": 1, "offset": offset,
            "results": [result],
        },
    )
    client.cookies.set("lite_furi", "0")
    try:
        r = client.get("/lite/loanwords/spa")
        assert r.status_code == 200
        assert "private" in r.headers["cache-control"]
        assert "<rt" not in r.text  # readings hidden
    finally:
        client.cookies.clear()


def _bare_result(**extra) -> dict:
    return {
        "id": 9, "kanji_form": "試験", "reading": "しけん",
        "kanji_forms": [], "readings": [], "meanings": ["exam"],
        "example_sentences": [], "is_common": False, "text": "",
        "inflected_forms": [], "inflection": None, "score": 1.0,
        "lsource": [], "reading_restrictions": {}, **extra,
    }


def test_lite_license_documents_are_available_from_about() -> None:
    page = client.get("/lite/about")
    section = page.text.split('<section id="licenses">', 1)[1].split("</section>", 1)[0]
    assert "<h2>Licenses &amp; credits</h2>" in section
    root = Path(__file__).resolve().parents[1]
    for name, source in (
        ("reikun.txt", "LICENSE"),
        ("third-party.txt", "NOTICE"),
        ("fonts.txt", "web/static/fonts/OFL.txt"),
    ):
        url = f"/lite/licenses/{name}"
        assert f'href="{url}"' in section
        document = client.get(url)
        assert document.status_code == 200
        assert document.headers["content-type"].startswith("text/plain")
        assert document.text == (root / source).read_text(encoding="utf-8")
    assert client.get("/lite/licenses/LICENSE").status_code == 404


def test_result_card_sense_blocks() -> None:
    result = _bare_result(
        senses=[
            {
                "glosses": ["exam"],
                "pos": ["verb", "noun", "adv", "other"],   # capped at 3
                "misc": ["on-mim", "kana", "archaic", "name"],  # tier-1 only
                "dial": [{"code": "ksb", "name": "Kansai-ben"}],
                "s_inf": ["sometimes used for zero"],
                "examples": [{"japanese": "試験を受ける", "english": "take an exam", "tatoeba_id": 12345}],
            },
            {"glosses": ["trial"], "pos": ["adv"], "misc": ["archaic"]},
        ],
    )
    html_out = lite._result_card("", result, True, "en")
    # Sense blocks carry stable fragment ids for xref deep links.
    assert 'id="r9-s1"' in html_out and 'id="r9-s2"' in html_out
    assert ">exam<" in html_out or "exam" in html_out
    assert "trial" in html_out
    # Badges live inside the sense block, not the h2.
    h2 = html_out.split("<h2")[1].split("</h2>")[0]
    assert "badge pos" not in h2 and "Kansai-ben" not in h2
    assert 'class="badge pos"' in html_out and ">Verb<" in html_out and ">Noun<" in html_out
    assert ">Adverb<" in html_out and ">Other<" not in html_out  # 4th pos tag cut
    assert "Onomatopoeia" in html_out and "Kana" in html_out
    assert "Archaic" not in html_out and ">Name<" not in html_out  # tier-2 hidden
    assert "Kansai-ben" in html_out and 'title="Dialect"' in html_out
    # Per-sense usage note renders as English JMdict text.
    assert 'class="sense-note" lang="en"' in html_out and "sometimes used for zero" in html_out
    # Per-sense example renders inside its block.
    assert "試験を受ける" in html_out and "take an exam" in html_out
    assert 'href="https://tatoeba.org/en/sentences/show/12345"' in html_out


def test_result_card_variant_forms() -> None:
    result = _bare_result(
        kanji_form="梔子", reading="くちなし",
        kanji_forms=["梔子", "巵子", "山梔子", "梔"],
        readings=["くちなし", "クチナシ", "しし", "さんしし"],
        reading_restrictions={
            "クチナシ": [], "しし": ["梔子", "巵子"], "さんしし": ["山梔子"],
        },
        variants={
            "forms": [
                {"form": "梔子", "readings": ["しし"], "labels": []},
                {"form": "巵子", "readings": ["しし"], "labels": []},
                {"form": "山梔子", "readings": ["さんしし"], "labels": ["oK"]},
                {"form": "梔", "readings": [], "labels": []},
            ],
            "readings": ["はな", "くちなし"],  # はな unrestricted, くちなし = primary (hidden)
            "kana_only": ["クチナシ"],
        },
    )
    html_out = lite._result_card("", result, True, "en")
    assert 'class="variants"' in html_out and "Variant forms" in html_out
    # Per-form bound readings render on their own rows.
    assert "梔子" in html_out and "しし" in html_out and "さんしし" in html_out
    # ke_inf label → localized tag.
    assert "old form" in html_out
    # Shared unrestricted line skips the primary reading (already in h2).
    assert "read as" in html_out and "はな" in html_out
    # re_nokanji reading gets the kana-only tag.
    assert "kana only" in html_out and "クチナシ" in html_out


def test_result_card_etymology_links_borrowed_words() -> None:
    result = _bare_result(
        lsource=[{"lang": "chi", "text": "你好"}],
    )
    html_out = lite._result_card("", result, True, "en")
    # The "From Chinese" label links to that language's borrowed-words page.
    assert 'class="etym-link"' in html_out
    assert 'href="/lite/loanwords/chi"' in html_out
    assert "From Chinese" in html_out
    # The source form keeps its own lang tag and stays plain text.
    assert 'class="etym-src" lang="zh"' in html_out and "你好" in html_out


def test_result_card_sense_form_restrictions() -> None:
    result = _bare_result(
        senses=[{
            "glosses": ["place"],
            "stagk": ["彼所"],
            "stagr": ["あそこ", "あすこ"],
        }],
    )
    html_out = lite._result_card("", result, True, "en")
    assert 'class="sense-variants"' in html_out
    assert "written forms: 彼所" in html_out
    assert "readings: あそこ · あすこ" in html_out


def test_result_card_sense_blocks_localized() -> None:
    result = _bare_result(
        senses=[{"glosses": ["試験"], "pos": ["verb"], "misc": ["abbr"]}],
    )
    html_out = lite._result_card("", result, True, "ja")
    assert ">動詞<" in html_out and ">略語<" in html_out


def test_result_card_xref_chips_deep_link() -> None:
    result = _bare_result(
        senses=[{
            "glosses": ["store"],
            "xrefs": [
                {"seq": "2409240", "sno": "1", "text": "お店", "type": "see"},
                {"seq": "2409240", "sno": "2", "text": "お店", "type": "see"},
                {"seq": "1", "text": "反対", "type": "ant"},
            ],
        }],
    )
    html_out = lite._result_card("", result, True, "en")
    assert "Antonyms" in html_out and "See also" in html_out
    assert 'class="chip xref-ant"' in html_out
    # Deep link: search for the headword + #r<seq>-s<sno> fragment.
    assert 'href="/lite/search?q=%E3%81%8A%E5%BA%97#r2409240-s1"' in html_out
    assert 'href="/lite/search?q=%E3%81%8A%E5%BA%97#r2409240-s2"' in html_out
    assert 'href="/lite/search?q=%E5%8F%8D%E5%AF%BE#r1"' in html_out  # no sno → card anchor
    # no xrefs → no row at all
    assert "xref-row" not in lite._result_card("", _bare_result(), True, "en")


def test_spanish_lite_families_browse_and_members() -> None:
    from app.es.families import es_families

    headers = {"x-reikun-language-pack": "es"}
    listing = client.get("/es/lite/families", headers=headers)
    assert listing.status_code == 200 and "<script" not in listing.text.lower()
    first = es_families()[0]
    assert f'href="/es/lite/families?word={quote(first["word"], safe="")}"' in listing.text
    detail = client.get("/es/lite/families", params={"word": first["word"]}, headers=headers)
    assert detail.status_code == 200
    assert f'href="/es/lite/search?q={quote(first["members"][0]["word"], safe="")}"' in detail.text
    assert f"{len(first['members'])}" in detail.text or "familiesMembers" not in detail.text


def test_edition_switch_never_carries_a_search_query() -> None:
    for path, pack_headers in (("/lite/search", {}), ("/es/lite/search", {"x-reikun-language-pack": "es"})):
        headers = {"x-reikun-host": "www.reikun.app", **pack_headers}
        page = client.get(path, params={"q": "azahar"}, headers=headers)
        expected = "https://www.reikun.app/lite" if pack_headers else "https://www.reikun.app/es/lite"
        assert f'href="{expected}"' in page.text
        switch = page.text.split('class="icon-link edition-switch"')[1].split(">")[0]
        assert "q=azahar" not in switch


def test_switch_links_follow_the_visited_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Localhost stays localhost; the Worker's public host stays canonical."""
    from app import lite as lite_module

    monkeypatch.setattr(lite_module, "WEB_BASE_URL", "https://www.reikun.app")
    local = TestClient(app, base_url="http://localhost:5173")

    ja = local.get("/lite").text.split('class="controls"')[1].split("<main", 1)[0]
    assert 'href="http://localhost:5173/es/lite"' in ja  # edition switch
    assert 'href="http://localhost:5173"' in ja  # full switch

    es = local.get("/es/lite").text.split('class="controls"')[1].split("<main", 1)[0]
    assert 'href="http://localhost:5173/lite"' in es
    assert 'href="http://localhost:5173/es"' in es

    lan = TestClient(app, base_url="http://192.168.1.5:5173")
    lan_controls = lan.get("/lite", headers={"x-forwarded-proto": "http"}).text.split('class="controls"')[1].split(
        "<main", 1
    )[0]
    assert 'href="http://192.168.1.5:5173/es/lite"' in lan_controls

    prod = client.get("/lite", headers={"x-reikun-host": "www.reikun.app"}).text
    prod_controls = prod.split('class="controls"')[1].split("<main", 1)[0]
    assert 'href="https://www.reikun.app/es/lite"' in prod_controls
    assert 'href="https://www.reikun.app"' in prod_controls


def test_wordmark_is_clickable_and_branded_in_both_lite_editions() -> None:
    for path, headers, emblem in (
        ("/lite", {}, "/icons/emblem.svg"),
        ("/es/lite", {"x-reikun-language-pack": "es"}, "/icons/emblem-es.svg"),
    ):
        page = client.get(path, headers=headers)
        assert f'<a class="title-home" href="{path}"' in page.text
        assert f'class="brand-icon" src="{emblem}"' in page.text
        assert f'data-pack="{"es" if headers else "ja"}"' in page.text
    results = client.get("/es/lite/search", params={"q": "hablar"}, headers={"x-reikun-language-pack": "es"})
    assert '<a class="title-home" href="/es/lite"' in results.text  # not just on the home page


def test_theme_cookie_is_shared_across_editions_and_stays_local_offline() -> None:
    from fastapi.testclient import TestClient

    from app.api import app as api_app

    # The Worker states the browser host in x-reikun-host (it drops `host`).
    def assert_shared_with_legacy_cleanup(response, name: str, value: str) -> None:
        cookies = [c.lower() for c in response.headers.get_list("set-cookie")]
        shared = next(c for c in cookies if "domain=reikun.app" in c)
        assert f"{name}={value}" in shared
        # Old builds wrote this cookie host-only; a Domain write cannot
        # overwrite it, so the response must also delete the host-only copy.
        assert any(
            c.startswith(f"{name}=") and "max-age=0" in c and "domain=" not in c
            for c in cookies
        ), cookies

    for host in ("reikun.app", "es.reikun.app"):
        r = client.post(
            "/lite/theme", data={"v": "dark", "next": "/lite"},
            headers={"x-reikun-host": host}, follow_redirects=False,
        )
        assert r.status_code == 303
        assert_shared_with_legacy_cleanup(r, "lite_theme", "dark")
    # The interface-language cookie uses the same parent domain: picking a
    # language in any variant updates all four.
    for host in ("reikun.app", "es.reikun.app"):
        r = client.post(
            "/lite/lang", data={"v": "hi", "next": "/lite"},
            headers={"x-reikun-host": host}, follow_redirects=False,
        )
        assert_shared_with_legacy_cleanup(r, "lite_lang", "hi")
    local = TestClient(api_app, base_url="http://localhost:8000")
    r = local.post("/lite/theme", data={"v": "dark", "next": "/lite"}, follow_redirects=False)
    # No legacy cleanup locally: dev hosts never used a parent domain.
    assert len(r.headers.get_list("set-cookie")) == 1
    assert "domain=" not in r.headers["set-cookie"].lower()


def test_spanish_explain_feature_is_removed() -> None:
    assert client.post("/es/explain", json={"sentence": "Hola."}).status_code == 404
    assert "/es/explain" not in client.get("/openapi.json").json()["paths"]


def test_lite_chips_match_between_the_corner_and_hero() -> None:
    alpha = (
        '<span class="alpha-glyph" role="img" aria-label="Alpha release" '
        'title="Initial release — the dictionary is still growing">\u03b1</span>'
    )
    for path, headers, chips in (
        (
            "/lite", {},
            '<span class="lite-group"><span class="lite-caps">Lite</span></span>',
        ),
        (
            "/es/lite", {"x-reikun-language-pack": "es"},
            f'<span class="lite-group"><span class="lite-caps">Lite</span>{alpha}</span>',
        ),
    ):
        home = client.get(path, headers=headers).text
        assert home.count(chips) == 1
        assert 'class="header-brand-chip"' not in home
        inside = client.get(f"{path}/about", headers=headers).text
        assert inside.count(chips) == 1 and 'class="header-brand-chip"' in inside


def test_lite_alpha_marker_is_spanish_only() -> None:
    ja = client.get("/lite").text
    es = client.get("/es/lite", headers={"x-reikun-language-pack": "es"}).text
    assert "alpha-glyph" not in ja and ">\u03b1<" not in ja
    assert es.count('aria-label="Alpha release"') == 1  # hero replaces the compact chip


def test_lite_footer_spacing_uses_the_global_token_everywhere() -> None:
    css = client.get("/lite/static/lite.css").text
    assert "main{flex:0 0 auto;padding-bottom:var(--rule-gap)}" in css
    assert "footer{margin-top:0;border-top:1px solid var(--border-soft);padding-top:var(--rule-gap);" in css
    assert "main:has(" not in css


def test_spanish_lite_explore_tiles_have_icons() -> None:
    home = client.get("/es/lite", headers={"x-reikun-language-pack": "es"})
    assert home.text.count('class="browse-icon"') >= 2
    assert "icon icon-blend" in home.text and "icon icon-school" in home.text


def test_spanish_lite_about_reuses_the_shared_document() -> None:
    page = client.get("/es/lite/about", headers={"cookie": "lite_lang=es"})
    assert 'class="about"' in page.text and 'id="lite"' in page.text
    assert "Reikun v" in page.text
    assert "Wiktionary" not in page.text and "Tatoeba" in page.text
    assert 'href="/lite/licenses/third-party.txt"' in page.text
    assert 'class="about-sources"' in page.text and "Wikimedia Commons" in page.text
    assert "VOICEVOX Nemo" not in page.text
    assert "JMdict" not in page.text and "KanjiVG" not in page.text
    assert 'content="Diccionario abierto de español' in page.text
    assert "reconoce lemas y formas flexionadas" in page.text
    assert 'href="/es/lite/families"' in page.text
    assert "furigana" not in page.text and "JLPT" not in page.text
    assert 'class="alpha-glyph"' in page.text  # Spanish chrome, not the generic Japanese header


@pytest.mark.parametrize("path", ["/lite/about", "/es/lite/about"])
def test_about_page_ignores_markup_in_the_query_string(path: str) -> None:
    """The page renderer's markup/canonical arguments are internal: a query
    string must never reach the HTML (reflected XSS)."""
    probe = "<b>injected-probe</b>"
    params = {"header_markup": probe, "brand_markup": probe, "footer_markup": probe, "canonical": probe}
    page = client.get(path, params=params)
    assert page.status_code == 200
    assert probe not in page.text  # the escaped current URL may echo it, the raw tag never
    canonical = re.search(r'<link rel="canonical" href="([^"]*)"', page.text)
    assert canonical and canonical.group(1).endswith(path)


def test_lite_routes_take_no_markup_parameters() -> None:
    """No Lite route may expose an HTML-fragment argument as a query parameter."""
    from fastapi.routing import APIRoute

    for route in [*lite.router.routes, *es_lite.router.routes]:
        if isinstance(route, APIRoute):
            names = {p.name for p in route.dependant.query_params}
            assert not {n for n in names if n.endswith("markup")}, route.path


def test_transliterate_toggle_flips_cookie_and_drives_lite_search(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.common.query_rewrite import Rewrite
    from app.ja.retrieval import SearchResponse

    client.cookies.clear()
    try:
        # Off by default on Japanese Lite, absent from Spanish Lite
        home = client.get("/lite")
        assert "/lite/transliterate" in home.text
        assert 'class="btn translit off"' in home.text
        es_home = client.get("/es/lite", headers={"x-reikun-language-pack": "es"})
        assert "/lite/transliterate" not in es_home.text

        # Open redirect guard mirrors /lite/furigana (test before toggling on,
        # since each /lite/transliterate call flips the persistent client cookie)
        bad = client.post("/lite/transliterate", data={"next": "https://evil.example"}, follow_redirects=False)
        assert bad.headers["location"] == "/lite"
        client.cookies.clear()

        # Toggling sets lite_translit=1 and redirects safely
        r = client.post("/lite/transliterate", data={"next": "/lite/search?q=ohayou"}, follow_redirects=False)
        assert r.status_code == 303
        assert "lite_translit=1" in r.headers.get("set-cookie", "")
        assert r.headers["location"] == "/lite/search?q=ohayou"

        # With lite_translit=1, /lite/search passes transliterate=True and /lite downgrades cache to private
        seen: list[tuple[str, bool]] = []

        def fake_search(query: str, n: int, mode: str, *, rewrite_mode=None, transliterate: bool = False):
            seen.append((query, transliterate))
            return SearchResponse(
                results=({
                    "id": 1, "kanji_form": "お早う", "reading": "おはよう",
                    "kanji_forms": [], "readings": [], "meanings": ["good morning"],
                    "example_sentences": [], "is_common": True, "text": "",
                    "inflected_forms": [], "inflection": None, "score": 1.0,
                    "lsource": [], "reading_restrictions": {}, "senses": [],
                },),
                rewrite=Rewrite(query, "おはよう", "transliterate"),
                mode="auto",
                latency_ms=4,
            )

        monkeypatch.setattr(lite, "search", fake_search)
        page = client.get("/lite/search", params={"q": "ohayou", "log": "false"})
        assert page.status_code == 200
        assert seen == [("ohayou", True)]
        assert "Searched for" in page.text and "<b>おはよう</b>" in page.text
        assert "good morning" in page.text
        assert 'class="btn translit"' in page.text and 'class="btn translit off"' not in page.text

        # Static page with lite_translit=1 marks Cache-Control private
        monkeypatch.setitem(lite._status_snapshot, "ok", True)
        monkeypatch.setitem(lite._status_snapshot, "count", 1)
        monkeypatch.setitem(lite._status_snapshot, "at", time.monotonic())
        kanji = client.get("/lite/kanji/家")
        assert "private" in kanji.headers["cache-control"]
    finally:
        client.cookies.clear()


def test_lite_canonicals_use_the_canonical_host_and_edition_prefix() -> None:
    ja = client.get("/lite/about").text
    assert '<link rel="canonical" href="https://www.reikun.app/lite/about">' in ja
    es = client.get("/es/lite/about", headers={"x-reikun-language-pack": "es"}).text
    assert '<link rel="canonical" href="https://www.reikun.app/es/lite/about">' in es


def test_preference_cookies_are_secure_behind_an_https_proxy() -> None:
    """Cloud Run reaches the app over HTTP; the edge's X-Forwarded-Proto must
    still mark preference cookies Secure."""
    r = client.post("/lite/theme", data={"v": "dark", "next": "/lite"},
                    headers={"x-forwarded-proto": "https"}, follow_redirects=False)
    assert "lite_theme=dark" in r.headers["set-cookie"] and "Secure" in r.headers["set-cookie"]
    plain = client.post("/lite/theme", data={"v": "dark", "next": "/lite"}, follow_redirects=False)
    assert "Secure" not in plain.headers["set-cookie"]


def test_spanish_lite_warns_about_an_overlong_query() -> None:
    page = client.get("/es/lite/search", params={"q": "palabra " * 30},
                      headers={"x-reikun-language-pack": "es"})
    assert page.status_code == 200
    assert 'class="warn"' in page.text and "es_lite_no_results" not in page.text


@pytest.mark.parametrize("path,params", [
    ("/es/lite/etymology", {"lang": "x", "offset": "abc"}),
    ("/es/lite/etymology", {"lang": "x" * 500, "offset": "-1"}),
    ("/lite/search", {"q": "a", "log": "abc"}),
    ("/lite/kanji/日", {"log": "abc"}),
    ("/es/lite/conjugations", {"word": "hablar" * 40}),
])
def test_lite_pages_never_answer_malformed_params_with_json(path: str, params: dict) -> None:
    page = client.get(path, params=params, headers={"x-reikun-language-pack": "es"} if path.startswith("/es") else {})
    assert page.status_code != 422 and page.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("host", ["evil.example", "reikun.app.evil.example", "evil.example/x", "a b"])
def test_untrusted_host_header_falls_back_to_canonical_links(host: str) -> None:
    """A forged x-reikun-host must not be reflected into publicly cached HTML."""
    page = client.get("/lite", headers={"x-reikun-host": host})
    assert page.status_code == 200
    assert "evil.example" not in page.text
    assert 'href="https://www.reikun.app/es/lite"' in page.text


def test_lite_pages_vary_on_edge_headers() -> None:
    page = client.get("/lite/about", headers={"x-reikun-host": "www.reikun.app"})
    vary = {v.strip().lower() for v in page.headers["vary"].split(",")}
    assert {"cookie", "x-reikun-host", "x-reikun-language-pack"} <= vary
    # The Worker only sends the pack header on /es/lite; elsewhere it is
    # caller-supplied and its markup must not land in a shared cache.
    forged = client.get("/lite/about", headers={"x-reikun-language-pack": "es"})
    assert not forged.headers["cache-control"].startswith("public")


def test_lite_http_errors_render_html_and_keep_headers() -> None:
    from app.common import ratelimit

    # 415 / 403 from the preference-form guard.
    r = client.post("/lite/theme", json={"v": "dark"}, follow_redirects=False)
    assert r.status_code == 415 and r.headers["content-type"].startswith("text/html")
    assert "Expected a URL-encoded form" in r.text
    r = client.post(
        "/lite/theme", data={"v": "dark"}, headers={"sec-fetch-site": "cross-site"}, follow_redirects=False
    )
    assert r.status_code == 403 and r.headers["content-type"].startswith("text/html")
    # 429 from the shared search limiter keeps Retry-After.
    limiter = ratelimit._BUCKETS["search"]
    for _ in range(limiter.limit):
        limiter.hit("testclient")
    for path in ("/lite/search?q=x", "/es/lite/search?q=x"):
        r = client.get(path)
        assert r.status_code == 429
        assert r.headers["content-type"].startswith("text/html")
        assert int(r.headers["retry-after"]) >= 1
    # API paths keep the JSON body.
    r = client.get("/search", params={"q": "x"})
    assert r.status_code == 429 and r.json()["detail"].startswith("Too many requests")


@pytest.mark.parametrize(
    ("path", "attr"),
    [
        ("/lite/kanji/家", "kanji_card"),
        ("/lite/kanji/group?by=strokes&value=3", "kanji_group_cards"),
        ("/lite/kanji/group?by=strokes", "kanji_group_facets"),
    ],
)
@pytest.mark.parametrize("error", [FileNotFoundError("kanji_table.json"), ValueError("Expecting value")])
def test_lite_kanji_pages_503_when_kanji_table_unavailable(
    monkeypatch: pytest.MonkeyPatch, path: str, attr: str, error: Exception
) -> None:
    def broken(*a: object, **k: object) -> None:
        raise error

    monkeypatch.setattr(lite, attr, broken)
    r = client.get(path)
    assert r.status_code == 503
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store"


def test_bad_offset_and_host_do_not_crash(monkeypatch):
    monkeypatch.setattr("app.lite.WEB_BASE_URL", "https://reikun.app")
    assert client.get("/lite/about", headers={"x-reikun-host": "[1]"}).status_code == 200
    r = client.get("/lite/loanwords/eng", params={"offset": "²"})
    assert r.status_code != 500


def test_spanish_lite_404_stays_spanish():
    r = client.get("/es/lite/nope")
    assert r.status_code == 404 and 'href="/es/lite/about"' in r.text


def test_emblem_is_served_by_the_api():
    assert client.get("/icons/emblem-es-dark.svg").headers["content-type"].startswith("image/svg")
    assert client.get("/icons/favicon.svg").status_code == 404
