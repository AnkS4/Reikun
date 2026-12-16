"""Regression tests for the robustness fixes: loanwords lock timeout, HEAD,
empty-result caching, Qdrant outage status codes, Unicode normalisation,
query logging, headword trie persistence, lazy model loading and blank queries."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client.http.exceptions import ResponseHandlingException

from app import api
from app.common import embedder, telemetry
from app.config import QdrantBusy
from app.es import explore
from app.es import search as es_search
from app.ja import headword_index, loanwords, segment
from app.lite import es as lite_es

client = TestClient(api.app)
def _entry(word: str) -> dict:
    return {"reading": word, "lsource": [{"lang": "eng", "text": word}]}
# ── M2: loanwords lock timeout ───────────────────────────────────────────────
def test_cold_loanwords_waiters_time_out_with_qdrant_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    def slow_build() -> dict:
        started.set()
        time.sleep(0.6)
        return {"eng": [_entry("a")]}
    monkeypatch.setattr(loanwords, "_build", slow_build)
    monkeypatch.setattr(loanwords, "_index", None)
    monkeypatch.setattr(loanwords, "QDRANT_QUEUE_TIMEOUT", 0.05)
    builder = threading.Thread(target=loanwords._loanwords)
    builder.start()
    assert started.wait(2)
    t0 = time.monotonic()
    with pytest.raises(QdrantBusy):
        loanwords._loanwords()
    assert time.monotonic() - t0 < 0.5  # gave up at the timeout, not after the build
    builder.join()
# ── L2: empty results are not cached ─────────────────────────────────────────
def test_empty_loanwords_index_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    builds: list[int] = []
    def build() -> dict:
        builds.append(1)
        return {}
    monkeypatch.setattr(loanwords, "_build", build)
    monkeypatch.setattr(loanwords, "_index", None)
    assert loanwords._loanwords() == {}
    assert loanwords._loanwords() == {}  # inside the failure window: waiters coalesce
    assert len(builds) == 1
    assert loanwords._index is None
    monkeypatch.setattr(loanwords, "_empty_at", time.monotonic() - 10)
    assert loanwords._loanwords() == {}
    assert len(builds) == 2
def test_empty_es_facets_are_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    def query() -> list:
        calls.append(1)
        return []
    monkeypatch.setattr(es_search, "_query_etymology_facets", query)
    assert es_search.es_etymology_facets() == []
    assert es_search.es_etymology_facets() == []
    assert len(calls) == 2
def test_empty_payloads_are_sent_no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "loanword_facets", lambda: [])
    monkeypatch.setattr(api, "es_etymology_facets", lambda: [])
    assert client.get("/loanwords").headers["cache-control"] == "no-store"
    assert client.get("/es/etymology").headers["cache-control"] == "no-store"
    monkeypatch.setattr(api, "loanword_facets", lambda: [{"lang": "eng", "name": "English", "count": 1}])
    assert client.get("/loanwords").headers["cache-control"].startswith("public")
def test_empty_lite_loanwords_page_is_no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.lite as lite
    monkeypatch.setattr(lite, "loanword_facets", lambda: [])
    response = client.get("/lite/loanwords")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
# ── L1: HEAD ─────────────────────────────────────────────────────────────────
def test_head_mirrors_get_without_a_body() -> None:
    for path in ("/health", "/lite"):
        get, head = client.get(path), client.head(path)
        assert head.status_code == get.status_code == 200, path
        assert head.content == b""
        assert head.headers["content-type"] == get.headers["content-type"]
        assert head.headers["x-content-type-options"] == "nosniff"
    assert client.head("/lite/search?q=").status_code == 200
class _RecordingSink:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def search(self, query, **kwargs):
        self.events.append(("search", query))
        return len(self.events)

    def kanji_lookup(self, kanji, source):
        self.events.append(("kanji", kanji))


_SEARCH_PAGES = ("/search?q={q}", "/es/search?q={q}", "/lite/search?q={q}", "/es/lite/search?q={q}")


@pytest.mark.parametrize("q", ["cat", "猫"])
def test_head_search_runs_without_recording_telemetry(monkeypatch: pytest.MonkeyPatch, q: str) -> None:
    from app.ja import retrieval

    sink = _RecordingSink()
    monkeypatch.setattr(telemetry, "telemetry", lambda: sink)
    monkeypatch.setattr(api, "telemetry", lambda: sink)
    monkeypatch.setattr("app.lite.telemetry", lambda: sink)
    monkeypatch.setattr(retrieval, "embed_query", lambda query, **kwargs: (None, None))
    hit = {"id": 1, "kanji_form": "猫", "reading": "ねこ", "meanings": ["cat"]}
    monkeypatch.setattr(retrieval, "_auto_search", lambda *a, **k: [hit])
    monkeypatch.setattr(es_search, "_es_query", lambda query, n: [{"id": 2, "reading": "gato", "meanings": ["cat"]}])
    for page in _SEARCH_PAGES:
        path = page.format(q=q)
        head = client.head(path)
        assert head.status_code == 200, path
        assert head.content == b""
        assert sink.events == [], path
        get = client.get(path)  # control: the same request as GET is recorded
        assert get.status_code == 200, path
        assert ("search", q) in sink.events, path
        sink.events.clear()


def test_head_kanji_pages_do_not_record_a_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    sink = _RecordingSink()
    monkeypatch.setattr(api, "telemetry", lambda: sink)
    monkeypatch.setattr("app.lite.telemetry", lambda: sink)
    for path in ("/kanji/猫", "/lite/kanji/猫"):
        assert client.head(path).status_code == 200, path
        assert sink.events == [], path
        assert client.get(path).status_code == 200, path
        assert sink.events == [("kanji", "猫")], path
        sink.events.clear()


def test_head_on_a_post_only_route_stays_405() -> None:
    assert client.head("/explain").status_code == 405
def test_head_unknown_path_is_404() -> None:
    assert client.head("/nope").status_code == 404
# ── L3: busy / unreachable ───────────────────────────────────────────────────
def test_lite_busy_is_a_503_page_without_traceback(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    import app.lite as lite
    def busy(*args, **kwargs):
        raise QdrantBusy("full")
    monkeypatch.setattr(lite, "search", busy)
    monkeypatch.setattr(lite, "loanword_facets", busy)
    monkeypatch.setattr(lite, "loanwords_page", busy)
    for path in ("/lite/search?q=water", "/lite/conjugations?word=water", "/lite/loanwords", "/lite/loanwords/eng"):
        response = client.get(path)
        assert response.status_code == 503, path
        assert response.headers["retry-after"] == "1"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-type"].startswith("text/html")
    assert not [r for r in caplog.records if r.exc_info]
@pytest.mark.parametrize("error", [
    ResponseHandlingException(httpx.ConnectError("down")),
    ResponseHandlingException(httpx.ReadTimeout("down")),
    ResponseHandlingException(ConnectionResetError("down")),
    ResponseHandlingException(TimeoutError("down")),
    httpx.ConnectError("down"),
    ConnectionRefusedError("x"),
])
def test_unreachable_qdrant_is_503_with_retry_after(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def down(*args, **kwargs):
        raise error
    monkeypatch.setattr(api, "search", down)
    monkeypatch.setattr(api, "loanword_facets", down)
    for path in ("/search?q=water", "/loanwords"):
        response = client.get(path)
        assert response.status_code == 503
        assert response.headers["retry-after"] == "1"
        assert "down" not in response.text
def test_qdrant_response_parse_error_is_a_logged_502(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    # qdrant-client wraps response ValidationErrors (client/server schema
    # mismatch) in the same ResponseHandlingException as transport failures;
    # that is a bug to surface, not a "try again in 1 s" outage.
    from pydantic import BaseModel, ValidationError

    class Shape(BaseModel):
        count: int

    try:
        Shape.model_validate({"count": "many"})
    except ValidationError as exc:
        error = ResponseHandlingException(exc)

    def mismatch(*args, **kwargs):
        raise error

    monkeypatch.setattr(api, "search", mismatch)
    monkeypatch.setattr(api, "loanword_facets", mismatch)
    for path in ("/search?q=water", "/loanwords"):
        response = client.get(path)
        assert response.status_code == 502, path
        assert "retry-after" not in response.headers
        assert "count" not in response.text
    assert [r for r in caplog.records if r.exc_info and r.exc_info[0] is ResponseHandlingException]


def test_unexpected_backend_bug_is_still_502(monkeypatch: pytest.MonkeyPatch) -> None:
    def bug(*args, **kwargs):
        raise KeyError("boom")
    monkeypatch.setattr(api, "search", bug)
    assert client.get("/search?q=water").status_code == 502
# ── L4: Unicode normalisation ────────────────────────────────────────────────
def test_spanish_search_normalises_decomposed_accents(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(es_search, "_es_query", lambda query, n: seen.append(query) or [{"reading": "café"}])
    es_search.search_es("Cafe\u0301")
    cached = es_search.search_es("caf\u00e9")
    assert seen == ["café"]  # one query: both spellings share a cache key
    assert cached.meta["cached"]
def test_spanish_explore_matches_decomposed_and_full_width_input() -> None:
    assert explore._search_key("Cafe\u0301") == explore._search_key("café")
    assert explore._search_key("\uff21\uff22\uff23") == "abc"
# ── L5: oversized queries are truncated in the log ───────────────────────────
def test_oversized_query_is_truncated_before_it_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ja.retrieval import MAX_QUERY_CHARS
    logged: dict = {}
    class Sink:
        def search(self, query, **kwargs):
            logged["query"], logged["rewritten"] = query, kwargs["rewritten_query"]
            return 1
    monkeypatch.setattr(telemetry, "telemetry", lambda: Sink())
    long_query = "water " * 200
    resp = es_search.search_es(long_query)
    assert resp.meta["too_long"]
    telemetry.record_search(resp, long_query, 5)
    assert len(logged["query"]) == MAX_QUERY_CHARS
    assert len(logged["rewritten"]) <= MAX_QUERY_CHARS
# ── L6: headword trie temp file and persistence guard ────────────────────────
def test_trie_temp_name_is_unique_and_cleaned_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[str] = []
    real = headword_index.marisa_trie.BytesTrie
    class Spy(real):
        def save(self, path, *a, **k):
            saved.append(path)
            return super().save(path, *a, **k)
    monkeypatch.setattr(headword_index.marisa_trie, "BytesTrie", Spy)
    target = tmp_path / "idx.marisa"
    headword_index.build_trie({"a": [{"x": 1}]}, target)
    headword_index.build_trie({"a": [{"x": 1}]}, target)
    assert target.exists()
    assert saved[0] != saved[1]
    assert all(str(__import__("os").getpid()) in Path(p).name for p in saved)
    assert [p.name for p in tmp_path.iterdir()] == ["idx.marisa"]
def test_small_scroll_is_not_persisted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(segment, "_scroll_headwords", lambda: {"猫": [{"reading": "ねこ"}]})
    target = tmp_path / "idx.marisa"
    index = segment._build_headword_trie(target)
    assert "猫" in index and index.get("猫") == [{"reading": "ねこ"}]
    assert not target.exists()


def test_small_collection_serves_a_cached_in_memory_trie(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A sub-threshold collection with no shipped trie used to raise on every
    # headword_index() call — a full rescan per request and a 502 for any
    # digit-counter query.
    from app.ja import retrieval

    def entry() -> dict:
        return {"kanji_form": "二十五日", "reading": "にじゅうごにち", "meanings": ["25th day"], "is_common": True}

    scrolls: list[int] = []

    def tiny_scroll() -> dict[str, list[dict]]:
        scrolls.append(1)
        return {"二十五日": [entry()], "にじゅうごにち": [entry()]}

    target = tmp_path / "idx.marisa"
    monkeypatch.setattr(segment, "_HEADWORD_INDEX_PATH", target)
    monkeypatch.setattr(segment, "_headword_index", None)
    monkeypatch.setattr(segment, "_scroll_headwords", tiny_scroll)
    monkeypatch.setattr(retrieval, "embed_query", lambda query, **kwargs: (None, None))
    monkeypatch.setattr(retrieval, "_auto_search", lambda *a, **k: [])
    first = client.get("/search?q=25日&log=false")
    second = client.get("/search?q=25日&n=3&log=false")  # new cache key: runs the pipeline again
    assert first.status_code == second.status_code == 200
    assert second.json()["rewrite"]["query"] == "二十五日"  # the in-memory trie answers the alias
    assert len(scrolls) == 1
    assert list(tmp_path.iterdir()) == []


def test_counter_alias_does_not_build_the_trie(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(segment, "_HEADWORD_INDEX_PATH", tmp_path / "missing.marisa")
    monkeypatch.setattr(segment, "_headword_index", None)
    monkeypatch.setattr(segment, "_scroll_headwords", lambda: pytest.fail("alias lookup scrolled Qdrant"))
    assert segment._counter_alias("25日") is None


# ── L7: a single model load under concurrency ────────────────────────────────
def test_concurrent_first_calls_load_each_model_once(monkeypatch: pytest.MonkeyPatch) -> None:
    loads: list[str] = []
    class Slow:
        def __init__(self, *args, **kwargs) -> None:
            loads.append("load")
            time.sleep(0.1)
    monkeypatch.setattr(embedder, "TextEmbedding", Slow)
    monkeypatch.setattr(embedder, "SparseTextEmbedding", Slow)
    monkeypatch.setattr(embedder, "_dense", None)
    monkeypatch.setattr(embedder, "_sparse", None)
    threads = [threading.Thread(target=f) for f in (embedder.dense_model, embedder.sparse_model) * 4]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(loads) == 2
# ── L8: queries with no letter, number or symbol ─────────────────────────────
@pytest.mark.parametrize("q", ["%CC%81", "%E2%80%8B", "%20%CC%81%E2%80%8B"])
def test_blank_after_normalisation_is_a_422(q: str) -> None:
    assert client.get(f"/search?q={q}").status_code == 422
    assert client.get(f"/es/search?q={q}").status_code == 422
@pytest.mark.parametrize("q", ["%CC%81", "%E2%80%8B"])
def test_lite_treats_blank_queries_like_an_empty_one(monkeypatch: pytest.MonkeyPatch, q: str) -> None:
    import app.lite as lite
    def fail(*args, **kwargs):
        raise AssertionError("searched")
    monkeypatch.setattr(lite, "search", fail)
    monkeypatch.setattr(lite_es, "search_es", fail)
    assert client.get(f"/lite/search?q={q}").status_code == 200
    assert client.get(f"/es/lite/search?q={q}").status_code == 200
# ── L9: unknown Spanish Lite etymology language ──────────────────────────────
def test_spanish_lite_unknown_etymology_language_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lite_es, "es_etymology_page", lambda *a: None)
    response = client.get("/es/lite/etymology?lang=zzz")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
