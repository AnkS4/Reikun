"""startup.py's in-place refresh: a refresh that failed after the fetch is retried."""

import json
import sys
import types

import pytest

import scripts.ja
from scripts import startup


@pytest.fixture
def refresh(tmp_path, monkeypatch):
    status = tmp_path / "refresh_status.json"
    monkeypatch.setattr(startup, "REFRESH_STATUS", status)
    monkeypatch.setattr(startup.fetch_edrdg, "check_rsync_available", lambda: None)
    monkeypatch.setattr(startup.fetch_edrdg, "main", lambda: False)  # upstream already fetched
    runs: list[str] = []
    fake_build = types.SimpleNamespace(outputs_current=lambda: True, main=lambda: runs.append("build"))
    monkeypatch.setitem(sys.modules, "scripts.ja.build_chunks", fake_build)
    # `from scripts.ja import build_chunks` reads the package attribute first,
    # which is set once any other test has imported the real module.
    monkeypatch.setattr(scripts.ja, "build_chunks", fake_build, raising=False)
    monkeypatch.setattr(startup.ingest, "run", lambda **kw: runs.append("ingest"))
    return status, runs


def test_unchanged_upstream_skips_the_update(refresh) -> None:
    status, runs = refresh
    startup._refresh_in_place()
    assert runs == [] and json.loads(status.read_text())["outcome"] == "unchanged"


def test_a_failed_refresh_is_retried_on_the_next_boot(refresh) -> None:
    status, runs = refresh
    status.write_text(json.dumps({"outcome": "failed"}))
    startup._refresh_in_place()
    assert runs == ["ingest"] and json.loads(status.read_text())["outcome"] == "updated"
