"""Pytest configuration and fixtures for test suite."""

import ast
import contextlib
import json
import os
import re
import tempfile
import time
import warnings
from collections.abc import Iterator
from dataclasses import dataclass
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
        for name in (
            "LOCALAPPDATA",
            "XDG_DATA_HOME",
            "PLAYWRIGHT_BROWSERS_PATH",
            "HOME",
            "USERPROFILE",
            "TANCAT_ARTEFACTS_ROOT",
        )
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
    # t-2142: user-made artefacts default to a visible Documents/TanCat folder.
    # The suite must never create or scan the real Documents folder, so point
    # the artefacts root at the suite's temp tree (the split still applies:
    # state stays under the temp LOCALAPPDATA above, artefacts here).
    os.environ["TANCAT_ARTEFACTS_ROOT"] = str(base / "artefacts")
    (base / "artefacts").mkdir(exist_ok=True)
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
def _restore_llm_client_session() -> Iterator[None]:
    """Undo any class-level LLM session state a test leaves behind.

    A Streamlit AppTest can rerun after ``build_sidebar_app``'s patch context has
    exited, so selecting opencode-go in the sidebar reaches the real ``LLMClient``.
    Without this teardown, the next test in the same worker builds an LLMClient with
    opencode-go and no key/base URL (PR 368 CI). Snapshot and restore the provider
    session, extra headers and the provider key env vars around every test.
    """
    from src import llm_headers
    from src.llm_client import LLMClient
    from src.provider_config import SUPPORTED_PROVIDERS, api_key_env_var

    header_values = LLMClient._session_extra_headers
    previous_headers = dict(header_values) if isinstance(header_values, dict) else header_values
    previous = {
        "_session_provider": LLMClient._session_provider,
        "_session_base_url": LLMClient._session_base_url,
        "_session_model": LLMClient._session_model,
    }
    previous_session_id = llm_headers._session_id
    env_names = {api_key_env_var(provider) for provider in SUPPORTED_PROVIDERS}
    previous_env = {name: os.environ.get(name) for name in env_names}

    yield

    for name, value in previous.items():
        setattr(LLMClient, name, value)
    LLMClient._session_extra_headers = previous_headers
    llm_headers._session_id = previous_session_id
    for name, value in previous_env.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@pytest.fixture(autouse=True)
def _isolated_settings_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """t-2432: no test may see a provider or setting saved by an earlier test.

    The settings store lives under the suite's shared temp data folder for the
    whole session, so a sidebar/CLI test that selected ``opencode-go`` leaked
    that provider into a later version-line test. Point every test at its own
    settings file; tests that patch ``_settings_path`` themselves still win.
    """
    from src import settings_store

    monkeypatch.setattr(settings_store, "_settings_path", lambda: tmp_path / "settings.enc")
    yield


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


# ---------------------------------------------------------------------------
# Known-skips allowlist (d-0361): a new skip fails the session; a stale entry warns;
# every entry names a tracked defect that must still be open (d-0364/d-0365)
# ---------------------------------------------------------------------------

KNOWN_SKIPS_FILENAME = "known_skips.txt"
DEFECT_ID_RE = re.compile(r"^d-\d{4}$")
_OBSERVED_SKIPS: dict[str, str] = {}


class KnownSkipsError(ValueError):
    """A tests/known_skips.txt line does not have the required three fields."""


@dataclass(frozen=True)
class KnownSkip:
    reason: str
    defect: str


def known_skips_path() -> Path:
    """The allowlist beside this conftest (tests/known_skips.txt)."""
    return Path(__file__).with_name(KNOWN_SKIPS_FILENAME)


def parse_known_skips_text(text: str, source: str = KNOWN_SKIPS_FILENAME) -> dict[str, KnownSkip]:
    """Parse allowlist lines: `<node id> | <reason> | <d-XXXX>`; # comments allowed."""
    known: dict[str, KnownSkip] = {}
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != 3:
            raise KnownSkipsError(
                f"{source}:{lineno}: expected '<node id> | <reason> | <defect id (d-XXXX)>', got: {line!r}"
            )
        nodeid, reason, defect = parts
        if not nodeid or not reason:
            raise KnownSkipsError(f"{source}:{lineno}: node id and reason must not be empty: {line!r}")
        if not DEFECT_ID_RE.fullmatch(defect):
            raise KnownSkipsError(
                f"{source}:{lineno}: missing or invalid tracked defect id {defect!r}; "
                "every allowlist line must end with '| d-XXXX'"
            )
        key = nodeid.replace("\\", "/")
        known[key] = KnownSkip(reason=reason, defect=defect.lower())
    return known


def load_known_skips(path: Path | None = None) -> dict[str, KnownSkip]:
    """Read the allowlist; malformed lines (including a missing defect id) raise KnownSkipsError."""
    target = path or known_skips_path()
    if not target.is_file():
        return {}
    return parse_known_skips_text(target.read_text(encoding="utf-8"), target.as_posix())


def defects_record_path() -> Path | None:
    """Locate the clowder defects record when this machine has one.

    Explicit test override first, then CLOWDER_STATE (defects.json sits beside the
    state file), then the real user profile via HOMEDRIVE/HOMEPATH or pwd. The
    suite moves HOME/USERPROFILE/LOCALAPPDATA to a temp folder, so checking the
    real profile first keeps the defect-state check working under the temp-home rule.
    """
    for name in ("TANCAT_DEFECTS_FILE", "CLOWDER_DEFECTS_FILE"):
        value = os.environ.get(name, "").strip()
        if value:
            candidate = Path(value)
            return candidate if candidate.is_file() else None
    state = os.environ.get("CLOWDER_STATE", "").strip()
    if state:
        candidate = Path(state).with_name("defects.json")
        if candidate.is_file():
            return candidate
    profiles: list[Path] = []
    drive = os.environ.get("HOMEDRIVE", "")
    home_path = os.environ.get("HOMEPATH", "")
    if drive and home_path:
        profiles.append(Path(drive + home_path))
    try:
        import pwd

        profiles.append(Path(pwd.getpwuid(os.getuid()).pw_dir))  # type: ignore[attr-defined]
    except Exception:
        pass
    for name in ("USERPROFILE", "HOME"):
        value = os.environ.get(name, "").strip()
        if value:
            profiles.append(Path(value))
    for profile in profiles:
        candidate = profile / ".clowder" / "defects.json"
        if candidate.is_file():
            return candidate
    return None


def load_defect_states(path: Path | None = None) -> dict[str, str] | None:
    """Read defect id -> state from the clowder defects record; None if unavailable."""
    target = path or defects_record_path()
    if target is None or not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    defects = data.get("defects") if isinstance(data, dict) else None
    if not isinstance(defects, dict):
        return None
    states: dict[str, str] = {}
    for defect_id, record in defects.items():
        if isinstance(record, dict):
            states[str(defect_id).lower()] = str(record.get("state", "")).strip().lower()
    return states


def evaluate_known_defects(known: dict[str, KnownSkip], states: dict[str, str] | None) -> list[tuple[str, str, str]]:
    """Return (nodeid, defect id, state) entries whose defect is missing or no longer open."""
    if states is None:
        return []
    problems: list[tuple[str, str, str]] = []
    for nodeid, entry in sorted(known.items()):
        state = states.get(entry.defect)
        if state != "open":
            problems.append((nodeid, entry.defect, state or "not in the defects record"))
    return problems


def evaluate_known_skips(
    observed: dict[str, str], known: dict[str, KnownSkip]
) -> tuple[list[tuple[str, str]], list[str]]:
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
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")

    def emit(message: str, **kwargs: Any) -> None:
        if reporter is not None:
            reporter.write_line(message, **kwargs)
        else:
            print(message)

    try:
        known = load_known_skips()
    except (OSError, KnownSkipsError) as exc:
        emit("")
        emit(f"Known-skips allowlist is invalid: {exc}")
        emit("Every line must be '<node id> | <reason> | <d-XXXX>' with a tracked defect id.")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        return

    unexpected, stale = evaluate_known_skips(dict(_OBSERVED_SKIPS), known)
    if stale:
        for nodeid in stale:
            message = (
                f"WARNING: known-skips entry is stale (no longer skipped): {nodeid}. "
                f"Remove it from {known_skips_path().as_posix()}."
            )
            emit(message, yellow=True)
            warnings.warn(message, UserWarning, stacklevel=1)
    defect_problems = evaluate_known_defects(known, load_defect_states())
    for nodeid, defect_id, state in defect_problems:
        message = (
            f"WARNING: known-skips entry {nodeid} names defect {defect_id}, which is not open "
            f"(state is {state}). Remove the entry or reopen {defect_id}."
        )
        emit(message, yellow=True)
        warnings.warn(message, UserWarning, stacklevel=1)
    if unexpected:
        emit("")
        emit(f"Known-skips gate: {len(unexpected)} skipped test(s) are not in {known_skips_path().as_posix()}:")
        for nodeid, reason in unexpected:
            emit(f"  {nodeid} - {reason}")
        emit(
            "Fix the test so it runs, or add an explicit decision line to tests/known_skips.txt: "
            "<node id> | <reason> | <d-XXXX>."
        )
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
