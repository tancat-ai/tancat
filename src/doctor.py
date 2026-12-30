"""``tancat doctor`` - is this machine ready, in one command (t-1649).

The buyer is a manual tester: no Python habit, no PATH habit, no terminal habit.
When something is wrong the product must say **which** thing, in one sentence, and
name the exact command that fixes it. This module is that answer, and it is also the
entry point the Windows installer calls (``tancat doctor --json``) before it claims a
successful install.

The seven checks, one line each:

- ``uv`` - present, and which version;
- ``python`` - the interpreter running TanCat, and whether it is the uv tool install;
- ``browser`` - whether the Chromium files Playwright installs are present: the paths come
  from Playwright's own dry-run, never from a folder name (reported, never downloaded);
- ``model`` - the local model endpoint, through :mod:`src.llm_discovery` rather than a
  second probe of the same local endpoints;
- ``licence`` - the key in force and the end of its update window; running on the free
  tier is a legitimate state and passes, because the exit code means "something is
  broken", not "this machine has not bought anything";
- ``workspace`` - the folder the generated tests and evidence are written to;
- ``ui-port`` - free, already TanCat, or taken by something else.

Two rules shape the code:

1. **No raw traceback on the low-code path.** A check that raises becomes one FAIL
   line with a one-sentence summary; the traceback goes to a log file and nowhere
   else. The same is true for the command as a whole.
2. **Nothing in the tests touches a socket, a browser or the network.** Every fact a
   check reads arrives through an injected callable with a real default, so the tests
   drive missing uv, a missing browser, an unreachable endpoint, an occupied port, an
   absent licence and an unwritable workspace without leaving the process.

The doctor never downloads anything and never activates anything. It reports, and it
names the command that fixes what it found. ``--json`` prints the same checks as
``[{check, ok, detail, fix}, ...]`` for the installer and CI, and the exit code is 0
when every check passes and 1 when any fails. A machine with no licence is not a
failure: that is the free tier, and most installs start there.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import traceback
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from src.licensing.entitlement import LicenceState
from src.licensing.window import RENEWAL_COPY
from src.llm_discovery import LOCAL_ENDPOINTS, LOCAL_PORTS_LABEL, Suggestion, discover_local_endpoint

__all__ = [
    "DEFAULT_UI_PORT",
    "LOCAL_PROVIDERS",
    "LOG_FILENAME",
    "CheckResult",
    "PythonFacts",
    "check_browser",
    "check_licence",
    "check_model",
    "check_port",
    "check_python",
    "check_uv",
    "check_workspace",
    "default_log_path",
    "render",
    "results_as_json",
    "run_checks",
]

#: The port ``tancat ui`` serves on when nothing overrides it (``_ui_command``).
DEFAULT_UI_PORT = 8501

#: The file that keeps the traceback the operator never has to read on screen.
LOG_FILENAME = "doctor.log"

#: The providers whose endpoint is one of the local ports we can probe.
LOCAL_PROVIDERS = frozenset(endpoint.provider for endpoint in LOCAL_ENDPOINTS)

#: How many ports past the default we offer when the UI port is taken.
PORT_WALK = 10

#: The instructions a fix line may name. A command, not a link.
FIX_UV_WINDOWS = 'powershell -c "irm https://astral.sh/uv/install.ps1 | iex"'
FIX_UV_POSIX = "curl -LsSf https://astral.sh/uv/install.sh | sh"
FIX_WORKSPACE = (
    "Set the project folder in Settings, or set TANCAT_WORKSPACE to a folder you can write to, "
    "then run 'tancat doctor' again."
)


@dataclass(frozen=True)
class CheckResult:
    """One line of the report, in both the human and the JSON output."""

    check: str
    ok: bool
    detail: str
    fix: str = ""
    details: str = ""

    def as_dict(self) -> dict[str, object]:
        """The JSON shape the installer and CI read: check, ok, detail, fix."""
        return {"check": self.check, "ok": self.ok, "detail": self.detail, "fix": self.fix}


@dataclass(frozen=True)
class PythonFacts:
    """The interpreter running TanCat, and whether it is the uv tool install."""

    version: str
    prefix: Path
    tool_dir: Path | None
    from_tool_install: bool


# ---------------------------------------------------------------------------
# Checks. Each one reads only what it is handed, so a test can hand it a state.
# ---------------------------------------------------------------------------


def check_uv(version: str | None) -> CheckResult:
    """uv present and its version - the engine ``uv tool install`` and upgrades use."""
    if version:
        return CheckResult("uv", True, f"uv {version} is installed.")
    return CheckResult(
        "uv",
        False,
        "uv is not on PATH, so the installer and 'tancat update' cannot run.",
        FIX_UV_WINDOWS if sys.platform == "win32" else FIX_UV_POSIX,
    )


def check_python(facts: PythonFacts) -> CheckResult:
    """The interpreter running TanCat, and whether it came from the tool install."""
    if facts.from_tool_install:
        return CheckResult(
            "python",
            True,
            f"Python {facts.version} is running TanCat from the uv tool install ({facts.prefix}).",
        )
    where = f"the uv tool install folder, {facts.tool_dir}" if facts.tool_dir else "the uv tool install"
    return CheckResult(
        "python",
        False,
        f"Python {facts.version} is running TanCat from {facts.prefix}, which is not {where}.",
        'uv tool install "tancat[pdf,ocr]"',
    )


def check_browser(locations: Sequence[Path]) -> CheckResult:
    """Whether the Chromium files Playwright installs are present. Reported only; nothing is downloaded.

    *locations* are Playwright's own install locations, from its ``install --dry-run``.
    A folder that merely begins with ``chromium-`` is not enough: a headless test
    launches a second build (the headless shell) and fails on the first test when that
    one is absent, while the folder scan said OK (d-0204).
    """
    if not locations:
        return CheckResult(
            "browser",
            False,
            "Playwright did not say where its Chromium belongs, so the browser step cannot be checked.",
            "tancat install-browser",
        )
    missing = [location for location in locations if not _has_files(location)]
    if missing:
        # Name the headless shell first when it is the one missing: a headless test
        # launches that build, so that is the file the buyer is about to trip over.
        missing.sort(key=lambda location: not location.name.startswith("chromium_headless_shell"))
        names = ", ".join(location.name for location in missing)
        parent = missing[0].parent
        if len(missing) == 1:
            detail = f"Chromium browser files are missing: {names}."
        else:
            detail = f"Chromium browser files are missing: {len(missing)} of them ({names})."
        return CheckResult("browser", False, detail, "tancat install-browser", f"folder: {parent}")
    build = next((location.name for location in locations if location.name.startswith("chromium-")), locations[0].name)
    return CheckResult(
        "browser",
        True,
        "Chromium files are installed (not launched).",
        details=f"{build} in {locations[0].parent}",
    )


def _has_files(directory: Path) -> bool:
    """True when the path is a folder with something in it - a launch needs a payload."""
    try:
        return directory.is_dir() and any(directory.iterdir())
    except OSError:
        return False


def check_model(suggestion: Suggestion | None, provider: str = "") -> CheckResult:
    """The model endpoint, through the same discovery the app's first screen uses.

    ``provider`` is the one TanCat is set to use. When it is not one of the local
    endpoints, nothing here was probed and the line says so rather than claiming a
    server was checked: ``tancat check-llm`` is the end-to-end probe for that case.
    """
    if suggestion is not None:
        endpoint = suggestion.endpoint
        return CheckResult(
            "model",
            True,
            f"{endpoint.label} answered at {endpoint.base_url} with model {suggestion.model}.",
        )
    if provider and provider not in LOCAL_PROVIDERS:
        return CheckResult(
            "model",
            True,
            f"TanCat is set to use {provider}, which is not one of the local endpoints, so this check did not probe it.",
            "tancat check-llm",
        )
    return CheckResult(
        "model",
        False,
        f"No local AI model answered on {LOCAL_PORTS_LABEL}.",
        "Start LM Studio, Ollama or llama.cpp, or choose a cloud provider in Configure LLM, then run 'tancat doctor' again.",
    )


def check_licence(state: LicenceState, build: date | None = None) -> CheckResult:
    """The licence in force and whether this build may run under it (t-1708).

    The same decision every other surface reads - :func:`src.licensing.entitlement.decide`:

    - **no licence at all** - the free tier. OK, with the tier named and the command
      to activate a key if the tester has one. This is where most installs start, so
      calling it a failure would make the exit code mean "nobody bought anything"
      instead of "something is broken";
    - **a licence file that cannot be used here** - present but unreadable, or written
      by a version this build does not understand. FAIL;
    - **a key the store no longer calls active** (released, disabled, expired, or
      activated elsewhere and copied here) - FAIL, because reactivating asks the
      store again;
    - **a build released after the licence's year of updates ended** - FAIL with the
      refusal, naming both dates. The licence keeps its tier, but this build may not run;
    - **a closed window on a build inside it** - OK. The buyer keeps what they paid
      for: full tier for the version they hold.
    """
    from src.licensing.entitlement import decide

    decision = decide(build_date=build, state=state)
    licence = state.activation
    if state.source == "none":
        if state.path is None:
            return CheckResult(
                "licence",
                True,
                "TanCat is running on the Free tier, with no licence key; "
                "run 'tancat licence activate <KEY>' if you have one.",
            )
        problem = state.problem.strip().rstrip(".") or "the file could not be read"
        lower = problem.lower()
        if "damaged or unreadable" in lower or "could not be read" in lower or "incomplete" in lower:
            return CheckResult(
                "licence",
                False,
                "Licence file could not be read. Activate your key again.",
                "tancat licence activate <KEY>",
            )
        # The loader's sentence usually names the path already; prefix it only when
        # it does not, so the line never reads the same path twice.
        where = "" if str(state.path) in problem else f" at {state.path}"
        return CheckResult(
            "licence",
            False,
            f"TanCat cannot use the licence{where}: {problem}.",
            "tancat licence activate <KEY>",
        )
    masked = licence.masked_key if licence is not None else "(unknown key)"
    # The decision's `kind` is the verdict, so doctor cannot word a store-ended or
    # expired key differently from the sidebar, the meter or the startup gate.
    if decision.kind == "store":
        return CheckResult("licence", False, decision.message, "tancat licence activate <KEY>")
    if decision.kind in ("expiry", "expiry+window"):
        # The key's own expiry lowered the tier (t-1691, ported from j-0377).
        return CheckResult("licence", False, decision.message, RENEWAL_COPY)
    if not decision.may_run:
        # The refusal is the decision's own sentence, so doctor cannot word it
        # differently from the startup gate the tester will meet.
        return CheckResult("licence", False, decision.message, RENEWAL_COPY)
    if state.window_end is None:
        return CheckResult("licence", True, f"Licence {masked} is active; its update window is not recorded.")
    window = state.window_end.isoformat()
    if build is not None and build > state.window_end:
        # Unreachable while may_run is true; kept for a caller passing a later build.
        return CheckResult("licence", False, decision.message, RENEWAL_COPY)
    return CheckResult(
        "licence",
        True,
        f"Licence {masked} is active; updates run to {window}, and this build is inside that window.",
    )


def check_workspace(path: Path, write_probe: Callable[[Path], str] | None = None) -> CheckResult:
    """The workspace folder exists and is writable.

    A missing folder is created, because that is exactly what the first run does and
    a failed creation is the only version of "missing" that matters. Nothing in an
    existing workspace is touched.
    """
    probe = write_probe or _write_probe
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return CheckResult(
            "workspace",
            False,
            f"The files folder {path} could not be created: {_plain_reason(exc)}.",
            FIX_WORKSPACE,
        )
    reason = probe(path)
    if reason:
        return CheckResult(
            "workspace",
            False,
            f"The files folder {path} cannot be written to: {reason}.",
            FIX_WORKSPACE,
        )
    return CheckResult("workspace", True, f"The files folder exists and can be written to ({path}).")


def check_port(port: int, port_state: Callable[[int], str] | None = None) -> CheckResult:
    """The UI port: free, already TanCat, or taken by something else."""
    state = port_state or _port_state
    found = state(port)
    if found == "free":
        return CheckResult("ui-port", True, f"Port {port} is free for the UI.")
    if found == "tancat":
        return CheckResult("ui-port", True, f"TanCat is already running on port {port}.")
    candidate = _next_free_port(port, state)
    return CheckResult(
        "ui-port",
        False,
        f"Port {port} is in use by another program.",
        f"tancat ui --port {candidate}",
    )


# ---------------------------------------------------------------------------
# The real machine. Every function here is a default the tests replace.
# ---------------------------------------------------------------------------


def _plain_reason(exc: BaseException) -> str:
    """One clause describing a failure, with no traceback and no module path."""
    text = str(exc).strip().splitlines()
    return text[0] if text else exc.__class__.__name__


def _uv_version() -> str | None:
    """The installed uv version, or None when uv is not on PATH."""
    executable = shutil.which("uv")
    if not executable:
        return None
    try:
        result = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=10)
    except OSError, subprocess.SubprocessError:
        return None
    if result.returncode != 0:
        return None
    parts = result.stdout.strip().split()
    return parts[1] if len(parts) > 1 else result.stdout.strip() or None


def _uv_tool_dir() -> Path | None:
    """The folder ``uv tool install`` puts the package's environment in."""
    override = os.environ.get("UV_TOOL_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "").strip()
        return Path(appdata) / "uv" / "tools" if appdata else None
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "uv" / "tools"


def _python_facts() -> PythonFacts:
    """The running interpreter, and whether it is the one uv installed the tool into."""
    prefix = Path(sys.prefix)
    tool_dir = _uv_tool_dir()
    return PythonFacts(
        version=platform.python_version(),
        prefix=prefix,
        tool_dir=tool_dir,
        from_tool_install=_is_under(prefix, tool_dir),
    )


def _is_under(prefix: Path, parent: Path | None) -> bool:
    """True when *prefix* is inside *parent*, compared on resolved paths."""
    if parent is None:
        return False
    try:
        return prefix.resolve().is_relative_to(parent.resolve())
    except OSError, ValueError:
        return False


#: The line Playwright's dry-run prints for every path a launch needs.
_INSTALL_LOCATION = re.compile(r"^\s*Install location:\s*(?P<path>.+?)\s*$", re.MULTILINE)


def install_locations_from(output: str) -> tuple[Path, ...]:
    """The install paths in Playwright's own dry-run output, in the order it names them."""
    return tuple(Path(match.group("path")) for match in _INSTALL_LOCATION.finditer(output or ""))


def _playwright_browser_locations() -> tuple[Path, ...]:
    """Ask Playwright where its Chromium belongs - its own answer, and no download.

    ``playwright install --dry-run chromium`` names every path a launch needs (the
    browser, the headless shell, FFmpeg and, on Windows, winldd) and installs nothing.
    An empty answer means the question could not be asked; the check says so.
    """
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "playwright", "install", "--dry-run", "chromium"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return ()
    if completed.returncode != 0:
        _append_log(f"[browser] playwright install --dry-run failed:\n{completed.stderr}")
        return ()
    return install_locations_from(completed.stdout)


def _find_local_model() -> Suggestion | None:
    """The local model server that answered, through the app's own discovery.

    The client writes diagnostics to stderr; doctor owns the screen, so they go to the
    log instead of appearing above doctor's own lines (d-0205).
    """
    noise = io.StringIO()
    with contextlib.redirect_stderr(noise):
        suggestion = discover_local_endpoint()
    captured = noise.getvalue().strip()
    if captured:
        _append_log(captured)
    return suggestion


def _configured_provider() -> str:
    """The provider TanCat will use: the saved setting, then $LLM_PROVIDER, then the default."""
    from src.cli.session import resolve_session_provider

    try:
        return resolve_session_provider()
    except ValueError:
        return ""


def _licence_state() -> LicenceState:
    """The licence in force on this machine - the cache, never the relay."""
    from src.licensing.entitlement import resolve

    return resolve()


def _workspace_path() -> Path:
    """The artefacts workspace folder generated tests and evidence go to (src.paths/storage)."""
    from src.storage import get_storage

    return get_storage().workspace_dir()


def _write_probe(directory: Path) -> str:
    """Write and remove one small file; "" when that worked, the reason when it did not."""
    probe = directory / f".tancat-doctor-{os.getpid()}.tmp"
    try:
        probe.write_text("ok", encoding="utf-8")
    except OSError as exc:
        return _plain_reason(exc)
    try:
        probe.unlink()
    except OSError as exc:
        return _plain_reason(exc)
    return ""


def _ui_port() -> int:
    """The port the UI would take: ``TANCAT_UI_PORT``, else 8501."""
    raw = os.environ.get("TANCAT_UI_PORT", "").strip()
    if not raw:
        return DEFAULT_UI_PORT
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_UI_PORT


def _port_state(port: int) -> str:
    """Free, already TanCat, or taken - asked of the real machine, once."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return "tancat" if _answers_as_tancat(port) else "taken"
    return "free"


def _answers_as_tancat(port: int) -> bool:
    """True when the Streamlit health endpoint on this port answers.

    Loopback only, one short timeout: this is how the doctor tells our own running
    instance from an unrelated program holding the port.
    """
    url = f"http://127.0.0.1:{port}/_stcore/health"
    try:
        with urllib.request.urlopen(url, timeout=1.0) as response:  # noqa: S310 - loopback address only
            return response.status == 200 and b"ok" in response.read(64).lower()
    except Exception:  # noqa: BLE001 - a port that does not answer is simply not ours
        return False


def _next_free_port(port: int, port_state: Callable[[int], str]) -> int:
    """The next port that is free, so the fix names a port that will work."""
    candidate = port
    for _ in range(PORT_WALK):
        candidate += 1
        if port_state(candidate) == "free":
            return candidate
    return port + 1


def _build_date() -> date:
    """The date this build was released, read from the build itself (t-1708)."""
    from src.licensing.window import release_date

    return release_date()


def default_log_path() -> Path:
    """Where the detail goes: the product's own settings folder, next to the licence."""
    from src.secure_config import _config_dir

    return Path(_config_dir()) / LOG_FILENAME


def _append_log(text: str) -> None:
    """Append one block to the log. Best effort: a log that fails never stops a check."""
    try:
        path = default_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text.rstrip() + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# The run: every check behind one guard, so no check can raise at a buyer
# ---------------------------------------------------------------------------


def run_checks(
    *,
    uv_version: Callable[[], str | None] = _uv_version,
    python_facts: Callable[[], PythonFacts] = _python_facts,
    browser_locations: Callable[[], Sequence[Path]] = _playwright_browser_locations,
    find_model: Callable[[], Suggestion | None] = _find_local_model,
    configured_provider: Callable[[], str] = _configured_provider,
    licence_state: Callable[[], LicenceState] = _licence_state,
    workspace: Callable[[], Path] = _workspace_path,
    write_probe: Callable[[Path], str] | None = None,
    ui_port: Callable[[], int] = _ui_port,
    port_state: Callable[[int], str] | None = None,
    build_date: Callable[[], date] = _build_date,
    log: Callable[[str], None] = _append_log,
) -> list[CheckResult]:
    """Run the seven checks in order, with every fact injectable.

    A check that raises is reported as one FAIL line, and its traceback goes to the
    log alone. The defaults are the real machine; the tests pass fakes and open
    nothing.
    """

    def _model() -> CheckResult:
        provider = configured_provider()
        suggestion = find_model() if provider in LOCAL_PROVIDERS else None
        return check_model(suggestion, provider=provider)

    runners: list[tuple[str, Callable[[], CheckResult]]] = [
        ("uv", lambda: check_uv(uv_version())),
        ("python", lambda: check_python(python_facts())),
        ("browser", lambda: check_browser(browser_locations())),
        ("model", _model),
        ("licence", lambda: check_licence(licence_state(), build=build_date())),
        ("workspace", lambda: check_workspace(workspace(), write_probe)),
        ("ui-port", lambda: check_port(ui_port(), port_state)),
    ]

    results: list[CheckResult] = []
    for name, runner in runners:
        try:
            results.append(runner())
        except Exception as exc:  # noqa: BLE001 - a broken check is a FAIL line, never a traceback
            results.append(_failed_by_exception(name, exc, log))
    return results


def _failed_by_exception(name: str, exc: BaseException, log: Callable[[str], None]) -> CheckResult:
    """Summarise a check that raised: one sentence on screen, the detail in the log."""
    try:
        log(f"[{name}] {traceback.format_exc()}")
    except Exception:  # noqa: BLE001 - logging must never be the thing that fails
        pass
    return CheckResult(
        name,
        False,
        f"The {name} check could not be completed: {_plain_reason(exc)}.",
        "Run 'tancat doctor' again, and send the log file with a bug report.",
    )


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def render(results: Sequence[CheckResult], *, log_path: Path | None = None, header: bool = True) -> str:
    """The human output: OK or FAIL, one sentence, and the fix under each failure.

    ``header=False`` is for a caller that printed the title itself before the checks
    ran, so the wait has a line on screen while it happens.
    """
    lines = ["tancat doctor - checking this machine", ""] if header else []
    for result in results:
        status = "OK" if result.ok else "FAIL"
        lines.append(f"{status:<4}  {result.check:<9}  {result.detail}")
        if result.details:
            lines.append(f"      {'details':<9}  {result.details}")
        if not result.ok and result.fix:
            lines.append(f"      {'fix':<9}  {result.fix}")
    passed = sum(1 for result in results if result.ok)
    failed = len(results) - passed
    lines.append("")
    lines.append(f"{len(results)} checks: {passed} passed, {failed} failed.")
    if failed:
        lines.append("Fix the lines marked FAIL, then run 'tancat doctor' again.")
    else:
        lines.append("Nothing to do: this machine is ready.")
    if log_path is not None and log_path.exists():
        lines.append(f"Details of any internal error: {log_path}")
    return "\n".join(lines)


def results_as_json(results: Sequence[CheckResult]) -> str:
    """The machine output the installer and CI read: a list of four-field objects."""
    return json.dumps([result.as_dict() for result in results], indent=2)
