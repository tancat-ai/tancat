"""Pytest configuration and fixtures for test suite."""

import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# B-036 Phase 1: RAG is always-on in production, but unit tests must be
# hermetic — they must not consult the machine-local vector store
# (``evidence/rag_store.db``), whose seed state differs between machines
# (CI has no store; a dev workstation may have a seeded one). Golden-pattern
# retrieval is exercised explicitly by tests/test_rag_retriever.py and by
# the eval harness (scripts/eval/), which is the resolution-accuracy gate.
os.environ.setdefault("RAG_ENABLED", "0")
# AI-042: flow memory must not consult machine-local evidence/flow_memory.json
# in unit tests (same hermeticity principle as RAG_ENABLED=0).
os.environ.setdefault("FLOW_MEMORY_ENABLED", "0")


@pytest.fixture(autouse=True)
def _licence_certificate_is_tested_where_it_lives() -> Iterator[None]:
    """t-1745: every licence test writes a plain cache, and the product now refuses those.

    The certificate and the machine binding have their own module and their own tests
    (``tests/test_licence_signature.py``), which restore the real ``_verified`` and drive it with a
    test key. Everywhere else the suite is about the tier, the window, the meter and the surfaces,
    so the certificate check is stood aside here rather than every fixture in eleven files growing a
    signature. The production functions are never modified, only bypassed for the suite.
    """
    from src.licensing import activation

    # The real implementations stay on the module so tests/test_licence_signature.py can restore
    # them and drive the real path.
    activation._production_verified = activation._verified  # type: ignore[attr-defined]
    activation._production_verified_problem = activation._verified_problem  # type: ignore[attr-defined]
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(activation, "_verified", lambda record: record)
    monkeypatch.setattr(activation, "_verified_problem", lambda record: "")
    yield
    monkeypatch.undo()


@pytest.fixture(autouse=True)
def _isolated_usage_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """j-0311: the Free export cap is enforced, so no test may spend the real ledger.

    The meter's default ledger lives in the machine's storage dir, which on a
    developer machine holds hundreds of exports; without this every export test
    would be refused at the cap. A test that passes ``ledger_path`` explicitly still
    gets its own file.
    """
    from src.usage_meter import UsageMeter

    original = UsageMeter._ledger

    def _ledger(self: UsageMeter) -> Path:
        if self._ledger_path is not None:
            return original(self)
        return tmp_path / "usage_ledger.json"

    monkeypatch.setattr(UsageMeter, "_ledger", _ledger)


@pytest.fixture
def anyio_backend() -> str:
    """Configure anyio backend for async tests."""
    return "asyncio"


@pytest.fixture
def mock_browser() -> MagicMock:
    """Mock Playwright browser for scraper tests."""
    return MagicMock()


@pytest.fixture
def mock_page(mock_browser: MagicMock) -> MagicMock:
    """Mock Playwright Page for screenshot testing."""
    page = MagicMock()
    page.screenshot.return_value = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
        b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    return page


@pytest.fixture
def mock_page_with_elements(mock_page: MagicMock) -> MagicMock:
    """Mock Page with interactive elements and bounding boxes."""
    locator_collection = MagicMock()
    first = MagicMock()
    first.bounding_box.return_value = {"x": 10, "y": 20, "width": 100, "height": 30}
    first.evaluate.return_value = "#submit"
    first.is_visible.return_value = True

    second = MagicMock()
    second.bounding_box.return_value = {"x": 5, "y": 60, "width": 0, "height": 20}
    second.evaluate.return_value = "#hidden"
    second.is_visible.return_value = False

    locator_collection.count.return_value = 2
    locator_collection.nth.side_effect = [first, second]
    mock_page.locator.return_value = locator_collection
    return mock_page
