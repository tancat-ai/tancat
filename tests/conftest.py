"""Pytest configuration and fixtures for test suite."""

import os
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any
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


@pytest.fixture(autouse=True, scope="session")
def _isolated_data_folder(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """j-0411: no test may read, move or write the machine's real data folder.

    The product's folder is ``%LOCALAPPDATA%\\TanCat``, and the one-time migration reads
    ``~/.ai-test-gen``: on a developer machine those hold a live licence. Pointing both at the
    suite's own temp folder lets a test create, migrate and delete as it likes, and the real
    folder is never touched - it was, once, on 2026-12-13, because one test called
    ``_config_dir()`` with the machine's own environment.

    **Session scope on purpose.** A module-scoped fixture runs before a function-scoped autouse
    one, so a module fixture that starts Streamlit would read the real folder first.
    """
    from src import secure_config

    base = tmp_path_factory.mktemp("datafolder")
    previous = {
        name: os.environ.get(name)
        for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "PLAYWRIGHT_BROWSERS_PATH", "HOME", "USERPROFILE")
    }
    # Playwright finds its browsers through the real profile; point it there before the data
    # folder moves, or every browser test errors at setup (and so does a subprocess pytest a
    # test runs).
    # d-0360: find the installed Chromium even when the temp-home rule (or the caller's
    # temp environment) moved LOCALAPPDATA/HOME: prefer an existing ms-playwright dir
    # from the original environment, the real Windows profile (HOMEDRIVE/HOMEPATH) or
    # the OS user database before falling back to the usual temp path.
    candidates: list[Path] = []
    old_browsers = previous["PLAYWRIGHT_BROWSERS_PATH"]
    if old_browsers:
        candidates.append(Path(old_browsers))
    local = previous["LOCALAPPDATA"] or ""
    real_home = previous["USERPROFILE"] or previous["HOME"] or ""
    if local:
        candidates.append(Path(local) / "ms-playwright")
    if real_home:
        candidates.append(Path(real_home) / "AppData" / "Local" / "ms-playwright")
        candidates.append(Path(real_home) / ".cache" / "ms-playwright")
    drive = os.environ.get("HOMEDRIVE", "")
    home_path = os.environ.get("HOMEPATH", "")
    if drive and home_path:
        profile = Path(drive + home_path)
        candidates.append(profile / "AppData" / "Local" / "ms-playwright")
        candidates.append(profile / ".cache" / "ms-playwright")
    try:
        import pwd

        profile = Path(pwd.getpwuid(os.getuid()).pw_dir)  # type: ignore[attr-defined]
        candidates.append(profile / ".cache" / "ms-playwright")
        candidates.append(profile / "AppData" / "Local" / "ms-playwright")
    except Exception:
        pass
    existing = [path for path in candidates if path.is_dir() and any(path.glob("chromium*"))]
    if existing:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(existing[0])
    elif not old_browsers:
        fallback = Path(local) / "ms-playwright" if local else Path(real_home) / ".cache" / "ms-playwright"
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(fallback)
    os.environ["LOCALAPPDATA"] = str(base / "localappdata")
    os.environ["XDG_DATA_HOME"] = str(base / "xdg")
    # The HOME too, not just the data folder: a CHILD process (a test that runs `python -m
    # cli.main`, or a pytest a test starts) inherits the environment but NOT a monkeypatched
    # function, so its `Path.home() / ".ai-test-gen"` was the real one. That is how the owner's
    # folder was moved a third time on 2026-12-13, into this very fixture's temp folder.
    os.environ["HOME"] = str(base / "home")
    os.environ["USERPROFILE"] = str(base / "home")
    (base / "home").mkdir(exist_ok=True)
    original_legacy = secure_config.legacy_dir
    secure_config.legacy_dir = lambda: base / "legacy-data"

    yield

    secure_config.legacy_dir = original_legacy
    for name, value in previous.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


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


# ---------------------------------------------------------------------------
# Known-skips allowlist (d-0361): a new skip fails the session; a stale entry warns
# ---------------------------------------------------------------------------

KNOWN_SKIPS_FILENAME = "known_skips.txt"
_OBSERVED_SKIPS: dict[str, str] = {}


def known_skips_path() -> Path:
    """The allowlist beside this conftest (tests/known_skips.txt)."""
    return Path(__file__).with_name(KNOWN_SKIPS_FILENAME)


def load_known_skips(path: Path | None = None) -> dict[str, str]:
    """Parse the allowlist: one `<node id> - <reason>` per line, # comments allowed."""
    target = path or known_skips_path()
    known: dict[str, str] = {}
    if not target.is_file():
        return known
    for raw in target.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if " - " in line:
            nodeid, reason = line.split(" - ", 1)
        else:
            nodeid, reason = line, ""
        key = nodeid.strip().replace("\\", "/")
        if key:
            known[key] = reason.strip()
    return known


def evaluate_known_skips(observed: dict[str, str], known: dict[str, str]) -> tuple[list[tuple[str, str]], list[str]]:
    """Return (unexpected skips, stale allowlist entries) for one session.

    A skip is allowed only by exact pytest node id. An allowlisted entry that did
    not skip is stale (warn, do not fail); a skip not on the list is unexpected
    (the session fails with the list).
    """
    unexpected = [(nodeid, observed[nodeid]) for nodeid in sorted(observed) if nodeid.replace("\\", "/") not in known]
    stale = sorted(nodeid for nodeid in known if nodeid not in observed)
    return unexpected, stale


def _skip_reason(report: Any) -> str:
    longrepr = getattr(report, "longrepr", None)
    if isinstance(longrepr, tuple) and len(longrepr) >= 3:
        text = str(longrepr[2])
    elif longrepr is not None:
        text = str(longrepr)
    else:
        text = str(getattr(report, "wasxfail", "") or "")
    return " ".join(text.split())


def pytest_sessionstart(session: Any) -> None:
    """Fresh skip ledger for this session (workers are ignored; controller sees all reports)."""
    if not hasattr(session.config, "workerinput"):
        _OBSERVED_SKIPS.clear()


def pytest_runtest_logreport(report: Any) -> None:
    """Record every skipped report's node id and reason (d-0361)."""
    if not report.skipped:
        return
    nodeid = str(getattr(report, "nodeid", "") or "").strip().replace("\\", "/")
    if nodeid:
        _OBSERVED_SKIPS.setdefault(nodeid, _skip_reason(report))


def pytest_sessionfinish(session: Any, exitstatus: int) -> None:
    """Fail on any skip not in tests/known_skips.txt; warn about stale entries.

    With pytest-xdist the workers do not run this gate; the controller receives
    every report via pytest_runtest_logreport and owns the exit status. A plain
    single-process run uses the same controller path.
    """
    if hasattr(session.config, "workerinput"):
        return
    known = load_known_skips()
    unexpected, stale = evaluate_known_skips(dict(_OBSERVED_SKIPS), known)
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")

    def emit(message: str, **kwargs: Any) -> None:
        if reporter is not None:
            reporter.write_line(message, **kwargs)
        else:
            print(message)

    if stale:
        for nodeid in stale:
            message = (
                f"WARNING: known-skips entry is stale (no longer skipped): {nodeid}. "
                f"Remove it from {known_skips_path().as_posix()}."
            )
            emit(message, yellow=True)
            warnings.warn(message, UserWarning, stacklevel=1)
    if unexpected:
        emit("")
        emit(f"Known-skips gate: {len(unexpected)} skipped test(s) are not in {known_skips_path().as_posix()}:")
        for nodeid, reason in unexpected:
            emit(f"  {nodeid} - {reason}")
        emit(
            "Fix the test so it runs, or add an explicit decision line to tests/known_skips.txt: <node id> - <reason>."
        )
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
