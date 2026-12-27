import pytest
from fastapi.testclient import TestClient

from app import api
from app.config import QdrantBusy
from app.lite import es as lite

client = TestClient(api.app)


@pytest.mark.parametrize(("path", "method"), [
    ("/search?q=water", "search"),
    ("/es/search?q=casa", "search_es"),
    ("/es/conjugations?word=ser", "es_conjugations"),
    ("/es/etymology", "es_etymology_facets"),
    ("/es/etymology/entries?lang=latín", "es_etymology_page"),
    ("/loanwords", "loanword_facets"),
])
def test_busy_dictionary_returns_503_with_retry_hint(monkeypatch, path, method):
    def busy(*args, **kwargs):
        raise QdrantBusy("test fixture")

    monkeypatch.setattr(api, method, busy)
    response = client.get(path)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(("path", "method"), [
    ("/es/lite/search?q=casa", "search_es"),
    ("/es/lite/conjugations?word=ser", "es_conjugations"),
    ("/es/lite/etymology", "es_etymology_facets"),
    ("/es/lite/etymology?lang=latín", "es_etymology_page"),
])
def test_spanish_lite_database_error_keeps_html_and_original_url(monkeypatch, path, method):
    def unavailable(*args, **kwargs):
        raise OSError("private host")

    monkeypatch.setattr(lite, method, unavailable)
    response = client.get(path)
    assert response.status_code == 502
    assert response.headers["content-type"].startswith("text/html")
    assert ("href=\"" + path.replace("í", "%C3%AD") + "\"") in response.text
    assert "private host" not in response.text


def test_readiness_does_not_cache_a_busy_response(monkeypatch):
    def busy():
        raise QdrantBusy("test fixture")

    monkeypatch.setattr(api, "_load_kanji_table", lambda: None)
    monkeypatch.setattr(api, "qdrant_slot", busy)
    for path in ("/ready", "/es/ready"):
        response = client.get(path)
        assert response.status_code == 503
        assert response.headers["retry-after"] == "1"
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", ["/lite/search?q=cat", "/lite/loanwords", "/es/lite/search?q=casa"])
def test_lite_answers_an_unreachable_database_with_503(path):
    # conftest pins an unreachable Qdrant
    r = client.get(path)
    assert r.status_code == 503 and r.headers["retry-after"] == "1"


def test_binary_body_is_a_422():
    r = client.post("/feedback", content=b"\xff", headers={"content-type": "text/plain"})
    assert r.status_code == 422
