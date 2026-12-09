"""t-1666: one bad channel must not take RAG out for a whole run.

The Milvus client used to be cached forever with no health check: once the gRPC
channel was throttled ("Too many pings"), every later search in that process
failed, which is why one dropped channel at auto-seed silenced RAG for a run.

These tests drive the store-agnostic fix with stub clients - no Milvus, no
network, no browser: a transport failure rebuilds the client once and retries;
a real error is never retried; a retry that fails degrades exactly as before.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from src.rag_store import EmbeddingMismatchError, MilvusLiteBackend, _is_transport_failure

PINGS = "<MilvusException: (code=1, message=Too many pings)>"


class _DeadClient:
    """A client whose channel is gone: every call fails at the transport."""

    def __init__(self, message: str = PINGS) -> None:
        self.message = message
        self.closed = 0

    def _fail(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(self.message)

    has_collection = _fail
    search = _fail
    query = _fail
    insert = _fail
    upsert = _fail
    delete = _fail
    get_collection_stats = _fail

    def close(self) -> None:
        self.closed += 1


class _WorkingClient:
    """A healthy client that answers each call the backend makes."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.closed = 0

    def has_collection(self, name: str) -> bool:
        self.calls.append("has_collection")
        return True

    def search(self, name: str, vectors: Any, limit: int, output_fields: Any) -> list[Any]:
        self.calls.append("search")
        return [[{"distance": 0.93, "entity": {"selector": "#addressLine1", "entry_type": "learned"}}]]

    def get_collection_stats(self, name: str) -> dict[str, Any]:
        self.calls.append("get_collection_stats")
        return {"row_count": 7}

    def query(self, name: str, **kwargs: Any) -> list[dict[str, Any]]:
        self.calls.append("query")
        return [{"entry_type": "learned", "dedup_key": "k1"}]

    def insert(self, name: str, data: Any) -> dict[str, Any]:
        self.calls.append("insert")
        return {"insert_count": len(data)}

    def upsert(self, name: str, data: Any) -> dict[str, Any]:
        self.calls.append("upsert")
        return {"upsert_count": len(data)}

    def delete(self, name: str, ids: Any) -> dict[str, Any]:
        self.calls.append("delete")
        return {"delete_count": len(ids)}

    def close(self) -> None:
        self.closed += 1


@pytest.fixture()
def backend(tmp_path: Path) -> MilvusLiteBackend:
    return MilvusLiteBackend(str(tmp_path / "rag.db"), dimension=4, embedder_identity="model-a@4")


def _wire(monkeypatch: pytest.MonkeyPatch, backend: MilvusLiteBackend, dead: Any, fresh: Any) -> None:
    """Hand the backend a dead client and a factory that builds the healthy one."""
    backend._client = dead
    monkeypatch.setattr(MilvusLiteBackend, "_new_client", lambda self: fresh)


# ---------------------------------------------------------------------------
# What counts as a transport failure
# ---------------------------------------------------------------------------


def test_a_throttled_channel_is_a_transport_failure() -> None:
    assert _is_transport_failure(RuntimeError(PINGS)) is True
    assert _is_transport_failure(RuntimeError("Received a GOAWAY frame")) is True
    assert _is_transport_failure(RuntimeError("StatusCode.UNAVAILABLE")) is True
    assert _is_transport_failure(RuntimeError("Socket closed")) is True


def test_a_wrapped_grpc_error_is_found_through_its_cause() -> None:
    try:
        try:
            raise RuntimeError("too_many_pings")
        except RuntimeError as transport:
            raise RuntimeError("<MilvusException: (code=1)>") from transport
    except RuntimeError as wrapped:
        assert _is_transport_failure(wrapped) is True


def test_a_real_error_is_not_a_transport_failure() -> None:
    assert _is_transport_failure(ValueError("filter is not valid")) is False
    assert _is_transport_failure(KeyError("row_count")) is False
    assert _is_transport_failure(EmbeddingMismatchError("wrong embedder")) is False


# ---------------------------------------------------------------------------
# The rebuild and the retry
# ---------------------------------------------------------------------------


def test_a_dead_channel_is_rebuilt_once_and_the_search_retried(
    backend: MilvusLiteBackend, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    dead, fresh = _DeadClient(), _WorkingClient()
    _wire(monkeypatch, backend, dead, fresh)

    with caplog.at_level(logging.WARNING, logger="src.rag_store"):
        hits = backend.search([1.0, 0.0, 0.0, 0.0], k=1)

    assert [hit.metadata["selector"] for hit in hits] == ["#addressLine1"]
    assert dead.closed == 1, "the dead client must be closed, not kept"
    assert backend._client is fresh
    assert "rebuilt the client once" in caplog.text
    assert "search" in caplog.text


def test_the_probe_catches_a_dead_channel_before_the_operation(
    backend: MilvusLiteBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure surfaces on the cheap probe, so the query runs on a good client."""
    dead, fresh = _DeadClient(), _WorkingClient()
    _wire(monkeypatch, backend, dead, fresh)

    assert backend.count() == 7
    assert dead.closed == 1
    assert "get_collection_stats" in fresh.calls


def test_a_read_operation_recovers_too(backend: MilvusLiteBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    dead, fresh = _DeadClient(), _WorkingClient()
    _wire(monkeypatch, backend, dead, fresh)

    assert backend.counts_by_type() == {"learned": 1}


def test_a_write_operation_recovers_too(backend: MilvusLiteBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.rag_store import KnowledgeEntry

    dead, fresh = _DeadClient(), _WorkingClient()
    _wire(monkeypatch, backend, dead, fresh)

    inserted = backend.upsert([KnowledgeEntry(vector=[1.0, 0.0, 0.0, 0.0], text="t", metadata={"entry_type": "doc"})])
    assert inserted == 1
    assert dead.closed == 1


def test_a_second_failure_propagates_and_rebuilds_only_once(
    backend: MilvusLiteBackend, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """If the retry fails, the caller degrades exactly as it did before."""
    first, second = _DeadClient(), _DeadClient()
    built: list[Any] = []

    def _factory(self: MilvusLiteBackend) -> Any:
        built.append(second)
        return second

    backend._client = first
    monkeypatch.setattr(MilvusLiteBackend, "_new_client", _factory)

    with caplog.at_level(logging.WARNING, logger="src.rag_store"), pytest.raises(RuntimeError):
        backend.search([1.0, 0.0, 0.0, 0.0], k=1)

    assert len(built) == 1, "one rebuild, never a loop"
    assert caplog.text.count("rebuilt the client once") == 1


def test_a_real_error_is_raised_without_rebuilding(backend: MilvusLiteBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    class _BadFilterClient(_WorkingClient):
        def query(self, name: str, **kwargs: Any) -> list[dict[str, Any]]:
            raise ValueError("filter is not valid")

    live = _BadFilterClient()
    _wire(monkeypatch, backend, _DeadClient(), live)

    with pytest.raises(ValueError):
        backend.counts_by_type()
    assert backend._client is live
    assert live.closed == 0


def test_a_close_that_raises_still_drops_the_client(backend: MilvusLiteBackend) -> None:
    class _StuckClose(_DeadClient):
        def close(self) -> None:
            raise RuntimeError("close failed")

    backend._client = _StuckClose()
    backend._close()
    assert backend._client is None


def test_a_healthy_client_is_never_rebuilt(backend: MilvusLiteBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    fresh = _WorkingClient()
    built: list[int] = []

    def _factory(self: MilvusLiteBackend) -> Any:
        built.append(1)
        return fresh

    monkeypatch.setattr(MilvusLiteBackend, "_new_client", _factory)

    assert backend.count() == 7
    assert backend.count() == 7
    assert len(built) == 1, "the client is built once and kept until it fails"
