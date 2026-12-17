"""Pytest configuration and fixtures for test suite."""

import ast
import contextlib
import os
import tempfile
import time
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
    if not previous["PLAYWRIGHT_BROWSERS_PATH"]:
        local = previous["LOCALAPPDATA"] or ""
        real_home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or ""
        browsers = Path(local) / "ms-playwright" if local else Path(real_home) / ".cache" / "ms-playwright"
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers)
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


# ---------------------------------------------------------------------------
# d-0056: Streamlit AppTest runs are serialized across xdist workers
# ---------------------------------------------------------------------------

_APPTEST_FILE_CACHE: dict[str, bool] = {}
_TESTS_DIR = Path(__file__).resolve().parent


def _tests_module_file(parts: list[str]) -> Path | None:
    """Resolve a module under ``tests/`` to its source file, if it exists."""
    if not parts:
        return None
    candidate = _TESTS_DIR.joinpath(*parts)
    for path in (candidate.with_suffix(".py"), candidate / "__init__.py"):
        if path.is_file():
            return path
    return None


def _local_import_files(source: Path, tree: ast.AST) -> list[Path]:
    """Local test modules imported anywhere in one file (including inside functions)."""
    found: list[Path] = []
    try:
        relative = source.resolve().relative_to(_TESTS_DIR)
        package = list(relative.parts[:-1])
    except ValueError:
        package = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: max(0, len(package) - (node.level - 1))]
                if node.module:
                    base = base + node.module.split(".")
            elif node.module and (node.module == "tests" or node.module.startswith("tests.")):
                base = node.module.split(".")[1:]
            else:
                continue
            direct = _tests_module_file(base)
            if direct is not None:
                found.append(direct)
            if not node.level or node.level == 1:
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    submodule = _tests_module_file(base + alias.name.split("."))
                    if submodule is not None:
                        found.append(submodule)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "tests":
                    target = _tests_module_file(parts[1:])
                    if target is not None:
                        found.append(target)
    return found


def _source_uses_apptest(path: Path, seen: set[Path]) -> bool:
    """True when source names AppTest or imports a local test helper that does."""
    resolved = path.resolve()
    if resolved in seen:
        return False
    seen.add(resolved)
    try:
        tree = ast.parse(resolved.read_text(encoding="utf-8"))
    except OSError, SyntaxError, UnicodeDecodeError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "AppTest":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "AppTest":
            return True
    return any(_source_uses_apptest(target, seen) for target in _local_import_files(resolved, tree))


def _is_apptest_file(item: Any) -> bool:
    """True for tests that build/run a Streamlit AppTest directly or via a test helper."""
    raw = getattr(item, "path", None) or getattr(item, "fspath", None)
    if raw is None:
        return False
    path = Path(str(raw))
    if path.name.startswith("test_streamlit_"):
        return True
    key = str(path)
    cached = _APPTEST_FILE_CACHE.get(key)
    if cached is None:
        cached = _source_uses_apptest(path, set())
        _APPTEST_FILE_CACHE[key] = cached
    return cached


@contextlib.contextmanager
def _apptest_serial_lock() -> Iterator[None]:
    """One AppTest protocol at a time across workers, OS-lock backed.

    d-0056: under `pytest -n 4` several Streamlit AppTest boots overlapped on a
    busy CI runner and hit the 20 s AppTest script timeout. The file lock lives
    in the OS temp dir and is released automatically if a worker dies. The
    timeout ceiling is raised too (`tests/apptest_support.py`).
    """
    lock_path = Path(os.environ.get("TANCAT_APPTEST_LOCK", "") or (Path(tempfile.gettempdir()) / "tancat-apptest.lock"))
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        if lock_path.stat().st_size == 0:
            handle.write(b"tancat")
            handle.flush()
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + 900
            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out waiting for AppTest lock {lock_path}") from None
                    time.sleep(0.1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)  # type: ignore[attr-defined]
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)  # type: ignore[attr-defined]
    finally:
        handle.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: Any, nextitem: Any) -> Any:
    """Serialize AppTest setup/run/teardown across xdist workers (d-0056)."""
    if _is_apptest_file(item):
        with _apptest_serial_lock():
            yield
    else:
        yield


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
