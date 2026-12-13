"""Guards that keep the ingest pipeline from dropping or reshaping a live
collection: check_state() on a flaky Qdrant, the scoped refresh update, and
ingest's refusal to rebuild a populated collection without --force."""
import json

import pytest
from qdrant_client import QdrantClient
from qdrant_client.models import SparseVector

from app.common.embedder import VECTOR_DIM
from app.config import COLLECTION
from scripts import startup
from scripts.common import ingest

# ── check_state(): a Qdrant error is never "empty" ────────────────────────────


class _FlakyClient:
    """collection_exists() raises `failures` times, then reports `count` points."""

    def __init__(self, failures: int, count: int, exists: bool = True) -> None:
        self.failures, self._count, self._exists = failures, count, exists
        self.calls = 0

    def collection_exists(self, _name: str) -> bool:
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError("transient")
        return self._exists

    def count(self, _name: str):
        return type("Count", (), {"count": self._count})()


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr("scripts.common.util.time.sleep", lambda _s: None)


def test_check_state_raises_instead_of_ingesting_on_persistent_errors(monkeypatch, no_sleep) -> None:
    client = _FlakyClient(failures=99, count=219_000)
    monkeypatch.setattr(startup, "qdrant_client", lambda: client)
    with pytest.raises(ConnectionError):
        startup.check_state()
    assert client.calls == 3  # retried, then gave up


def test_check_state_retries_a_transient_error(monkeypatch, no_sleep, tmp_path) -> None:
    client = _FlakyClient(failures=1, count=219_000)
    monkeypatch.setattr(startup, "qdrant_client", lambda: client)
    monkeypatch.setattr(startup, "JA_PROC", tmp_path)
    (tmp_path / "kanji_table.json").write_text("{}")
    assert startup.check_state() == "ready"


@pytest.mark.parametrize(("exists", "count"), [(False, 0), (True, 0)])
def test_check_state_needs_ingest_only_when_missing_or_empty(monkeypatch, tmp_path, exists, count) -> None:
    monkeypatch.setattr(startup, "qdrant_client", lambda: _FlakyClient(0, count, exists))
    monkeypatch.setattr(startup, "_chunks_current", lambda: True)
    assert startup.check_state() == "ingest"


def test_pipeline_does_not_ingest_when_qdrant_errors(monkeypatch, no_sleep) -> None:
    monkeypatch.setattr(startup, "wait_for_qdrant", lambda: None)
    monkeypatch.setattr(startup, "qdrant_client", lambda: _FlakyClient(99, 0))

    def refuse(**_kw):
        raise AssertionError("ingest ran on a Qdrant error")

    monkeypatch.setattr(startup.ingest, "run", refuse)
    with pytest.raises(ConnectionError):
        startup.ingest_pipeline()


# ── Refresh update keeps a subset collection a subset ─────────────────────────


def _meta(tmp_path, monkeypatch, meta: dict | None):
    monkeypatch.setattr(startup, "JA_PROC", tmp_path)
    if meta is not None:
        (tmp_path / "ingest.meta.json").write_text(json.dumps(meta))


def test_refresh_update_reapplies_the_recorded_subset(tmp_path, monkeypatch) -> None:
    _meta(tmp_path, monkeypatch, {"scope": "subset", "common_only": True, "limit": None, "freq_band_max": 30})
    update = startup._scoped_update()
    assert update is not None
    assert update.keywords == {"update": True, "common_only": True, "limit": None, "freq_band_max": 30}


def test_refresh_update_skips_a_subset_without_parameters(tmp_path, monkeypatch) -> None:
    _meta(tmp_path, monkeypatch, {"scope": "subset", "points": 1000})
    assert startup._scoped_update() is None


@pytest.mark.parametrize("meta", [None, {"scope": "full"}, {"scope": "update"}])
def test_refresh_update_is_full_corpus_otherwise(tmp_path, monkeypatch, meta) -> None:
    _meta(tmp_path, monkeypatch, meta)
    update = startup._scoped_update()
    assert update is not None and update.keywords == {"update": True}


def test_scope_fields() -> None:
    assert ingest.scope_fields(False, None, 24, {"scope": "subset", "limit": 5}) == {"scope": "full"}
    assert ingest.scope_fields(True, None, 24, None) == {
        "scope": "subset", "common_only": True, "limit": None, "freq_band_max": 24}
    # A subset update in place keeps the stamp it found.
    assert ingest.scope_fields(False, 10, 24, {"scope": "full", "points": 9}) == {"scope": "full"}
    previous = {"scope": "subset", "common_only": True, "limit": None, "freq_band_max": 30, "at": "x"}
    assert ingest.scope_fields(True, None, 24, previous) == {
        "scope": "subset", "common_only": True, "limit": None, "freq_band_max": 30}


# ── ingest.run(): no silent drop of a populated collection ────────────────────


def _chunk(cid: int) -> dict:
    return {"id": cid, "kanji_form": None, "reading": f"r{cid}", "meanings": ["cat"],
            "gloss_keys": ["cat"], "example_sentences": [], "text": f"r{cid}: cat"}


@pytest.fixture
def local_qdrant(monkeypatch, tmp_path):
    client = QdrantClient(":memory:")
    monkeypatch.setattr(ingest, "QdrantClient", lambda **kw: client)
    monkeypatch.setattr(ingest, "load_chunks", lambda *a, **k: [_chunk(1)])
    monkeypatch.setattr(ingest, "proc_dir", lambda lang="ja": tmp_path)  # meta stamp stays in tmp
    return client


_recreate = ingest.recreate_collection  # the real one, before any test patches it


def _populate(client) -> None:
    _recreate(client)
    sparse = SparseVector(indices=[1], values=[1.0])
    client.upsert(COLLECTION, points=[ingest.to_point_reused(_chunk(7), [0.1] * VECTOR_DIM, sparse)])


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
def test_rebuild_refuses_a_populated_collection_without_force(local_qdrant, monkeypatch) -> None:
    _populate(local_qdrant)

    def refuse(*_a, **_k):
        raise AssertionError("ingest dropped the collection")

    monkeypatch.setattr(ingest, "recreate_collection", refuse)
    with pytest.raises(ingest.RefusedRebuild, match="--force"):
        ingest.run()
    assert local_qdrant.count(COLLECTION).count == 1


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
def test_force_and_empty_collections_rebuild(local_qdrant, monkeypatch) -> None:
    rebuilt: list[bool] = []

    def fake_recreate(*_a, **_k):
        rebuilt.append(True)
        raise RuntimeError("stop after the guard")

    monkeypatch.setattr(ingest, "recreate_collection", fake_recreate)
    with pytest.raises(RuntimeError, match="stop after the guard"):
        ingest.run()  # collection missing: no --force needed
    local_qdrant.create_collection(COLLECTION, vectors_config={})
    with pytest.raises(RuntimeError, match="stop after the guard"):
        ingest.run()  # exists but empty: no --force needed
    _populate(local_qdrant)
    with pytest.raises(RuntimeError, match="stop after the guard"):
        ingest.run(force=True)  # populated, but forced
    assert rebuilt == [True, True, True]
