"""API smoke tests runnable without Qdrant/LLM.

Everything exercised here is backed by committed data
(data/processed/ja/kanji_table.json + headword_index.marisa) or by request
validation alone. /search and /explain need live services and stay out of
CI scope; /ready is asserted tolerant (503 when Qdrant is absent — a dev
machine with a local Qdrant sees 200 instead).
"""

import asyncio
import json

from fastapi.testclient import TestClient

from app import api
from app.api import APP_VERSION, app

# Plain instantiation — no `with`, so the lifespan never runs and the
# Qdrant/embedder warm-up threads (which could only fail in CI) stay out of
# the test run; every dependency below loads lazily on first use.
client = TestClient(app)


def test_health() -> None:
    r = client.get("/health")
    # version rides along for the web About page (pyproject.toml is the truth).
    assert r.status_code == 200 and r.json() == {"status": "ok", "version": APP_VERSION}


def test_ready_responds() -> None:
    # 503 without Qdrant (CI), 200 if a local one happens to be up.
    assert client.get("/ready").status_code in (200, 503)


class _FakeCount:
    count = 1


class _FakeClient:
    """Qdrant stub for /ready: one entry, scroll healthy."""

    def count(self, *a: object, **k: object) -> _FakeCount:
        return _FakeCount()

    def scroll(self, *a: object, **k: object) -> list:
        return []


def test_ready_200_when_qdrant_and_kanji_table_healthy(monkeypatch) -> None:
    # The committed table is present in CI, so stubbing only Qdrant proves the
    # added kanji-table check keeps the healthy path at 200.
    monkeypatch.setattr(api, "qdrant_client", lambda: _FakeClient())
    r = client.get("/ready")
    assert r.status_code == 200
    assert r.json()["entries"] == 1


def test_ready_503_when_kanji_table_missing(monkeypatch) -> None:
    # The other half of _kanji_unavailable's contract ("the same condition
    # /ready maps to 503"): with Qdrant healthy but the committed table gone
    # or corrupt, /ready must 503 instead of a 200 that defers the failure to
    # the first /kanji request.
    def missing() -> dict[str, dict]:
        raise FileNotFoundError("kanji_table.json not found")

    def corrupt() -> dict[str, dict]:
        raise ValueError("Expecting value: line 1 column 1 (char 0)")  # json.JSONDecodeError

    monkeypatch.setattr(api, "qdrant_client", lambda: _FakeClient())
    for broken in (missing, corrupt):
        monkeypatch.setattr(api, "_load_kanji_table", broken)
        r = client.get("/ready")
        assert r.status_code == 503
        assert r.json() == {"detail": "Kanji metadata table unavailable"}


def test_kanji_card() -> None:
    r = client.get("/kanji/家")
    assert r.status_code == 200
    card = r.json()
    for key in ("meta", "readings", "common_words"):
        assert key in card
    assert card["stroke"] is None  # opt-in via ?strokes=true


def test_kanji_card_strokes_from_committed_data() -> None:
    # strokes.json is committed — no network, no data/raw/ja/kanjivg/ needed.
    stroke = client.get("/kanji/家", params={"strokes": "true"}).json()["stroke"]
    assert stroke["view_box"] == "0 0 109 109"
    assert len(stroke["strokes"]) == len(stroke["numbers"]) == 10
    assert [n["value"] for n in stroke["numbers"]] == list(range(1, 11))


def test_kanji_card_rejects_non_kanji() -> None:
    assert client.get("/kanji/x").status_code == 400


def test_kanji_batch() -> None:
    r = client.get("/kanji", params={"chars": "家猫"})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"家", "猫"}
    assert body["家"] is not None


def test_kanji_batch_rejects_no_kanji() -> None:
    assert client.get("/kanji", params={"chars": "abc"}).status_code == 400


def test_kanji_group() -> None:
    # High stroke count kanji (>30 strokes) must not fail query validation.
    r = client.get("/kanji/group", params={"by": "strokes", "value": 33})
    assert r.status_code == 200
    data = r.json()
    assert data["total"] > 0
    assert any(k["literal"] in ("鱻", "麤", "龗") for k in data["kanjis"])

    # Invalid group or value out of bounds
    assert client.get("/kanji/group", params={"by": "bogus", "value": 5}).status_code == 422
    assert client.get("/kanji/group", params={"by": "strokes", "value": 0}).status_code == 422
    assert client.get("/kanji/group", params={"by": "strokes", "value": 51}).status_code == 422


def test_kanji_group_freq_ceiling() -> None:
    # by=freq accepts a cumulative top-N bound up to 3000.
    r = client.get("/kanji/group", params={"by": "freq", "value": 3000, "n": 1})
    assert r.status_code == 200
    data = r.json()
    assert data["total"] > 0

    # 3001 exceeds the declared bound → 422 in the validator envelope shape.
    r = client.get("/kanji/group", params={"by": "freq", "value": 3001})
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], list)
    assert r.json()["detail"][0]["loc"] == ["query", "value"]

    # Non-freq groupings cap at 50 — with the validator-style envelope
    # (consistent with query-validator 422s), not the detail-string shape.
    r = client.get("/kanji/group", params={"by": "strokes", "value": 51})
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], list)


def test_kanji_groups_facets() -> None:
    r = client.get("/kanji/groups")
    assert r.status_code == 200
    data = r.json()
    # Stroke counts run 1-34 with no kanji at 31; jlpt is the internal 4→1 scale.
    assert [v["value"] for v in data["strokes"]] == [n for n in range(1, 35) if n != 31]
    assert [v["value"] for v in data["jlpt"]] == [4, 3, 2, 1]
    # Frequency bands are cumulative top-N counts across the ranked set.
    assert [v["value"] for v in data["freq"]] == [100, 250, 500, 1000, 1500, 2000, 2500]
    assert [v["count"] for v in data["freq"]] == [100, 250, 500, 1000, 1500, 2000, 2500]
    assert all(v["count"] > 0 for group in data.values() for v in group)


def test_kanji_random() -> None:
    for params in ({}, {"level": "N5"}):
        r = client.get("/kanji/random", params=params)
        assert r.status_code == 200
        assert len(r.json()["kanji"]) == 1


def test_search_requires_q() -> None:
    assert client.get("/search").status_code == 422


def test_search_validates_mode_and_count() -> None:
    assert client.get("/search", params={"q": "cat", "mode": "bogus"}).status_code == 422
    assert client.get("/search", params={"q": "cat", "n": 0}).status_code == 422
    assert client.get("/search", params={"q": "cat", "n": 51}).status_code == 422
    assert client.get("/search", params={"q": "   "}).status_code == 422


def test_search_too_long_short_circuits() -> None:
    # Over-long input is rejected before any embed/Qdrant call, so this is the
    # one /search path that runs end-to-end in CI — including response shaping.
    r = client.get("/search", params={"q": "x" * 151})
    assert r.status_code == 200
    body = r.json()
    assert body["results"] == [] and body["segments"] is None
    assert body["meta"] == {"route": None, "rewrite_ms": None, "embed_ms": None,
                            "retrieve_ms": None, "segment_ms": None,
                            "cached": False, "too_long": 150}


def test_search_result_sense_fields() -> None:
    # Per-sense structure is the public schema — glosses with their own
    # pos/misc/dial badges, s_inf notes, typed xrefs (seq/sno deep-link
    # pointers), form restrictions and examples. The old entry-level
    # pos/misc/xrefs/dial unions are gone.
    fields = api.SearchResult.model_fields
    assert "senses" in fields
    for gone in ("pos", "misc", "xrefs", "dial"):
        assert gone not in fields, gone
    sense_fields = api.SenseResult.model_fields
    for name in ("glosses", "pos", "misc", "field", "dial", "s_inf",
                 "xrefs", "stagk", "stagr", "examples"):
        assert name in sense_fields, name
    xref = api.Xref(seq="1", sno="2", text="お店", type="see")
    assert xref.sno == "2"
    # Variant-forms block: per-keb reading bindings + ke_inf labels +
    # kana-only readings; None when the entry has neither.
    assert "variants" in fields
    variant_fields = api.Variants.model_fields
    for name in ("forms", "readings", "kana_only"):
        assert name in variant_fields, name
    form_fields = api.VariantForm.model_fields
    for name in ("form", "readings", "labels"):
        assert name in form_fields, name


def test_variant_forms_pairings() -> None:
    from app.ja.retrieval import _variant_forms

    # re_restr: each reading binds to exactly one keb.
    out = _variant_forms({
        "kanji_forms": ["ＣＤプレーヤー", "ＣＤプレイヤー"],
        "readings": ["シーディープレーヤー", "シーディープレイヤー"],
        "reading_restrictions": {
            "シーディープレーヤー": ["ＣＤプレーヤー"],
            "シーディープレイヤー": ["ＣＤプレイヤー"],
        },
        "ke_inf": {},
    })
    assert out is not None
    assert out["forms"][0]["readings"] == ["シーディープレーヤー"]
    assert out["forms"][1]["readings"] == ["シーディープレイヤー"]
    assert out["readings"] == [] and out["kana_only"] == []

    # re_nokanji: the katakana reading applies to no written form; the
    # hiragana one is unrestricted and lands in the shared readings line.
    out = _variant_forms({
        "kanji_forms": ["梔子", "巵子", "山梔子", "梔"],
        "readings": ["くちなし", "クチナシ", "しし", "さんしし"],
        "reading_restrictions": {
            "クチナシ": [], "しし": ["梔子", "巵子"], "さんしし": ["山梔子"],
        },
        "ke_inf": {},
    })
    assert out is not None
    assert out["kana_only"] == ["クチナシ"]
    assert out["readings"] == ["くちなし"]  # unrestricted only
    assert out["forms"][0]["readings"] == ["しし"]
    assert out["forms"][2]["readings"] == ["さんしし"]
    assert out["forms"][3]["readings"] == []

    # ke_inf labels ride along per form; unrestricted readings = all.
    out = _variant_forms({
        "kanji_forms": ["明白", "偸閑"],
        "readings": ["あからさま"],
        "reading_restrictions": {},
        "ke_inf": {"明白": ["ateji", "rK"], "偸閑": ["ateji", "rK"]},
    })
    assert out is not None
    assert out["forms"][0]["labels"] == ["ateji", "rK"]
    assert out["readings"] == ["あからさま"]

    # No restrictions and no labels → no block (plain alternates).
    assert _variant_forms({
        "kanji_forms": ["犬"], "readings": ["いぬ"],
        "reading_restrictions": {}, "ke_inf": {},
    }) is None


def test_explain_validates() -> None:
    assert client.post("/explain", json={"sentence": "", "level": "N5"}).status_code == 422
    assert client.post("/explain", json={"sentence": "猫", "level": "N9"}).status_code == 422
    # Transport cap rejects oversized bodies before the handler/LLM sees them
    # (the 200-char rule is enforced later, on whitespace-normalised text).
    assert client.post("/explain", json={"sentence": "猫" * 1601}).status_code == 422
    assert client.post("/explain", json={"sentence": "猫", "english": "x" * 3201}).status_code == 422


def test_feedback_records_and_validates() -> None:
    r = client.post("/feedback", json={"kind": "search", "rating": 1, "query": "cat"})
    assert r.status_code == 201
    assert client.post("/feedback", json={"kind": "search", "rating": 0}).status_code == 422
    assert client.post("/feedback", json={"kind": "bogus", "rating": 1}).status_code == 422
    assert client.post("/feedback", json={"kind": "search", "rating": 1, "query": "x" * 513}).status_code == 422


def test_oversized_body_rejected_with_413_before_parsing() -> None:
    # The transport cap (MAX_BODY_BYTES), not the Field bounds: FastAPI buffers
    # and JSON-parses the whole body before Pydantic runs, so a body over the
    # cap must be answered by the middleware — on the JSON routes and on the
    # SSE one alike.
    for route in ("/explain", "/explain/stream"):
        r = client.post(route, content=b'{"sentence": "' + b"x" * (api.MAX_BODY_BYTES + 1) + b'"}')
        assert r.status_code == 413
        assert r.json() == {"detail": "Request body too large"}
        assert r.headers["connection"] == "close"  # the unread body poisons keep-alive


def test_body_limit_leaves_normal_traffic_alone() -> None:
    # GET carries no body the middleware would touch (and FastAPI registers no
    # HEAD routes to begin with); POSTs under the cap reach FastAPI exactly as
    # before — including the SSE route's normal body-parse (empty sentence →
    # the validator's 422, not a 413).
    assert client.get("/health").status_code == 200
    assert client.get("/lite").status_code == 200
    assert client.post("/feedback", json={"kind": "search", "rating": 1, "query": "x" * 512}).status_code == 201
    assert client.post("/explain/stream", json={"sentence": "", "level": "N5"}).status_code == 422
    # Field caps still fire for bodies under the transport cap: the old 422s
    # are defense-in-depth now, not the primary guard.
    assert client.post("/explain", json={"sentence": "猫" * 1601}).status_code == 422


def test_chunked_body_limit_survives_fastapi_json_parsing() -> None:
    chunk = b" " * (api.MAX_BODY_BYTES // 2)
    r = client.post(
        "/feedback", content=iter([chunk, chunk, b"x"]), headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 413
    assert r.json() == {"detail": "Request body too large"}
    assert r.headers["connection"] == "close"


def test_body_limit_aborts_unsized_oversized_bodies() -> None:
    """Chunked requests carry no Content-Length and httpx's test transport
    always sets one — so drive the middleware at the ASGI layer directly: an
    unsized body is counted as the app pulls it and aborted mid-read once it
    overshoots the cap; one at the cap passes whole."""

    async def scenario(max_bytes: int, chunk: int, n_chunks: int) -> tuple[bool, list[dict], int]:
        called = False
        sent: list[dict] = []
        reads = 0
        pending = [
            {"type": "http.request", "body": b"x" * chunk, "more_body": i < n_chunks - 1}
            for i in range(n_chunks)
        ]

        async def inner_app(scope, receive, send):
            nonlocal called
            called = True
            while (await receive()).get("more_body"):
                pass  # read to the end, the way FastAPI consumes a JSON body

        async def receive() -> dict:
            nonlocal reads
            reads += 1
            return pending[reads - 1] if reads <= len(pending) else {"type": "http.disconnect"}

        async def send(message: dict) -> None:
            sent.append(message)

        middleware = api._BodyLimitMiddleware(inner_app, max_bytes=max_bytes)
        await middleware({"type": "http", "method": "POST", "path": "/", "headers": []}, receive, send)
        return called, sent, reads

    # 4 KiB streamed against a 2 KiB cap: the third chunk overshoots — the app
    # is aborted on it and 413 goes out without the remaining chunk ever read.
    called, sent, reads = asyncio.run(scenario(2048, 1024, 4))
    assert called and reads == 3
    assert sent[0]["status"] == 413 and (b"connection", b"close") in sent[0]["headers"]
    assert json.loads(sent[1]["body"]) == {"detail": "Request body too large"}

    # 2 KiB against a 2 KiB cap: exactly at the limit is fine and fully read.
    called, sent, reads = asyncio.run(scenario(2048, 1024, 2))
    assert called and reads == 2 and sent == []


def test_cache_headers() -> None:
    # Liveness must never be cached; static kanji hover data may be.
    assert client.get("/health").headers["cache-control"] == "no-store"
    batch = client.get("/kanji", params={"chars": "家"})
    assert batch.headers["cache-control"].startswith("public")


def test_loanwords_page_does_not_mutate_shared_index(monkeypatch) -> None:
    # loanwords_page slices the shared TTL index — the endpoint must copy
    # before attaching ruby/related, or per-request keys race readers and
    # permanently bloat the cache.
    shared = {
        "id": 1, "kanji_form": "パン", "reading": "ぱん",
        "kanji_forms": [], "readings": [], "meanings": ["bread"],
        "example_sentences": [], "is_common": True, "text": "",
        "inflected_forms": [], "lsource": [], "reading_restrictions": {},
        "ke_inf": {}, "senses": [], "score": 1.0,
    }
    page = {"lang": "por", "name": "Portuguese", "total": 1, "offset": 0,
            "results": [shared]}
    monkeypatch.setattr(api, "loanwords_page", lambda *a, **k: page)
    r = client.get("/loanwords/por")
    assert r.status_code == 200
    assert "ruby" not in shared and "related" not in shared
    shaped = r.json()["results"][0]
    assert shaped["ruby"] and shaped["related"] is not None


def test_ready_probe_is_cached_between_calls(monkeypatch) -> None:
    """A flood of /ready or /es/ready must not run one Qdrant probe per request."""
    calls: list[tuple[str, dict]] = []

    class _Counting(_FakeClient):
        def count(self, name: str, **k: object):
            calls.append((name, k))
            return super().count(name, **k)

    monkeypatch.setattr(api, "qdrant_client", lambda: _Counting())
    for path in ("/ready", "/ready", "/es/ready", "/es/ready"):
        r = client.get(path)
        assert r.status_code == 200
        assert set(r.json()) == {"status", "collection", "entries", "llm"}
    assert [name for name, _ in calls] == [api.COLLECTION, api.ES_COLLECTION]
    assert all(k.get("exact") is False for _, k in calls)


def test_ready_caches_failures_too(monkeypatch) -> None:
    calls = 0

    class _Down:
        def count(self, *a: object, **k: object):
            nonlocal calls
            calls += 1
            raise ConnectionError("down")

    monkeypatch.setattr(api, "qdrant_client", lambda: _Down())
    assert [client.get("/ready").status_code for _ in range(3)] == [503, 503, 503]
    assert calls == 1


def test_validation_error_with_lone_surrogate_is_a_422_not_a_500() -> None:
    body = b'{"kind":"search","rating":1,"query":"\\ud800"}'
    r = client.post("/feedback", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail and detail[0]["loc"] == ["body", "query"]
    # Ordinary 422s keep FastAPI's standard shape.
    r = client.get("/search", params={"q": "x", "n": "999"})
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["query", "n"]
