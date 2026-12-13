"""push_snapshot's upload: a ReadTimeout (recovery still running on the
target) must not re-POST the snapshot; errors before the body landed retry."""
import httpx
import pytest

from scripts.common import push_snapshot


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.common.util.time.sleep", lambda _s: None)
    path = tmp_path / "x.snapshot"
    path.write_bytes(b"snap")
    return path


def _posts(monkeypatch, error: Exception) -> list[dict]:
    calls: list[dict] = []

    def fake_post(url, **kw):
        calls.append(kw)
        raise error

    monkeypatch.setattr(push_snapshot.httpx, "post", fake_post)
    return calls


def test_read_timeout_is_not_retried(snapshot, monkeypatch) -> None:
    calls = _posts(monkeypatch, httpx.ReadTimeout("slow recovery"))
    push_snapshot.upload_snapshot("http://target.invalid", None, "c", snapshot)  # no raise: main() verifies
    assert len(calls) == 1
    assert calls[0]["timeout"].read is None


def test_connect_errors_are_retried(snapshot, monkeypatch) -> None:
    calls = _posts(monkeypatch, httpx.ConnectError("refused"))
    with pytest.raises(httpx.ConnectError):
        push_snapshot.upload_snapshot("http://target.invalid", None, "c", snapshot)
    assert len(calls) == push_snapshot.MAX_ATTEMPTS


class _Target:
    def __init__(self, counts: list[int]) -> None:
        self.counts = counts

    def collection_exists(self, _c: str) -> bool:
        return True

    def count(self, _c: str):
        return type("C", (), {"count": self.counts.pop(0) if len(self.counts) > 1 else self.counts[0]})()

    def get_collection(self, _c: str):
        return type("I", (), {"status": push_snapshot.CollectionStatus.GREEN})()


def test_wait_for_target_polls_until_the_count_matches(monkeypatch) -> None:
    monkeypatch.setattr(push_snapshot.time, "sleep", lambda _s: None)
    assert push_snapshot.wait_for_target(_Target([0, 5, 10]), "c", 10, timeout_s=60) == 10


def test_wait_for_target_gives_up_with_the_last_count(monkeypatch) -> None:
    monkeypatch.setattr(push_snapshot.time, "sleep", lambda _s: None)
    assert push_snapshot.wait_for_target(_Target([3]), "c", 10, timeout_s=0) == 3
