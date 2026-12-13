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


def test_heartbeat_comments_fill_silence_without_changing_data_frames(monkeypatch):
    """While the LLM is silent (first token, fallback switch) the stream sends
    `: ping` comment frames; the `data:` frames are exactly as before."""
    import threading

    def slow(*args, **kwargs):
        threading.Event().wait(0.25)  # silence longer than the test interval
        yield "first"
        yield "second"

    def fast(*args, **kwargs):
        yield "first"
        yield "second"

    monkeypatch.setattr(api, "morph_hint", lambda _: "")
    bodies = {}
    for name, fn, interval in (("slow", slow, 0.05), ("fast", fast, 10.0)):
        monkeypatch.setattr(api, "explain_grammar_stream", fn)
        monkeypatch.setattr(api, "_SSE_HEARTBEAT_S", interval)
        response = TestClient(api.app).post("/explain/stream", json={"sentence": "例です。", "level": "N5"})
        assert response.status_code == 200
        bodies[name] = response.text
    assert bodies["slow"].startswith(": ping\n\n")
    assert ": ping" not in bodies["fast"]

    def data_frames(text: str) -> list[str]:
        frames = [f for f in text.split("\n\n") if f.startswith("data: ")]
        # Drop the volatile ids/latency from the done frame.
        return [f if '"done"' not in f else "done" for f in frames]

    assert data_frames(bodies["slow"]) == data_frames(bodies["fast"])
    assert data_frames(bodies["fast"]) == ['data: {"text": "first"}', 'data: {"text": "second"}', "done"]


def test_heartbeat_stops_the_upstream_generator_when_closed():
    import threading

    closed = threading.Event()

    def chunks():
        try:
            while True:
                yield "x"
        finally:
            closed.set()

    stream = api._with_heartbeat(chunks, 10.0)
    assert next(stream) == "x"
    stream.close()
    assert closed.wait(2)


def test_heartbeat_reraises_upstream_errors():
    def broken():
        yield "partial"
        raise RuntimeError("interrupted")

    stream = api._with_heartbeat(broken, 10.0)
    assert next(stream) == "partial"
    with pytest.raises(RuntimeError, match="interrupted"):
        next(stream)
