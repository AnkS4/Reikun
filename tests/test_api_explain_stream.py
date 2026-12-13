import asyncio

import pytest
from fastapi.testclient import TestClient

from app import api


def test_error_frame_is_not_followed_by_done(monkeypatch):
    def interrupted(*args, **kwargs):
        yield "partial"
        raise RuntimeError("interrupted")

    monkeypatch.setattr(api, "explain_grammar_stream", interrupted)
    monkeypatch.setattr(api, "morph_hint", lambda _: "")
    response = TestClient(api.app).post("/explain/stream", json={"sentence": "例です。", "level": "N5"})
    assert response.status_code == 200
    assert '"text": "partial"' in response.text
    assert '"error":' in response.text
    assert '"done":' not in response.text


def test_done_frame_uses_the_model_of_this_request(monkeypatch):
    def generate(*args, run, **kwargs):
        run.model = "fallback-for-this-request"
        yield "complete"

    monkeypatch.setattr(api, "explain_grammar_stream", generate)
    monkeypatch.setattr(api, "morph_hint", lambda _: "")
    response = TestClient(api.app).post("/explain/stream", json={"sentence": "例です。", "level": "N5"})
    assert '"model": "fallback-for-this-request"' in response.text


def test_client_disconnect_closes_the_sync_stream():
    closed = False

    def chunks():
        nonlocal closed
        try:
            yield "partial"
            yield "second"
        finally:
            closed = True

    async def send(message):
        if message["type"] == "http.response.body":
            raise OSError("disconnected")

    with pytest.raises(OSError):
        asyncio.run(api._ExplanationResponse(chunks()).stream_response(send))
    assert closed
