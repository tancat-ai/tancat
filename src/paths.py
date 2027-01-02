"""One resolver for every output path of a run (j-0430, audit t-1886).

State and artefacts have two roots by default (owner decision 2026-12-19):

* **state** stays in the product data folder (``%LOCALAPPDATA%\\TanCat`` on
  Windows, XDG data elsewhere): licence, settings, config key, last-run record,
  doctor log, ``evidence/run_results.sqlite`` and ``evidence/rag_store.db``;
* **artefacts** default to a visible folder the buyer can open: Windows
  ``Documents\\TanCat`` (the Known Folder Documents, not a guessed profile path;
  ``~/TanCat`` elsewhere): ``<artefacts>/<workspace>/runs/<run-id>/`` and
  ``<artefacts>/<workspace>/generated_tests/``.

The workspace rule is the same for both: the default workspace sits directly
under its root, a named workspace sits under ``<root>/<workspace>/``.

``TANCAT_ARTEFACTS_ROOT`` overrides the artefacts root. Setting
``TANCAT_STORAGE_ROOT`` (or the legacy ``AITEST_STORAGE_ROOT``), or
``TANCAT_DEV_STORAGE=1``, keeps the older single-root behaviour: every path
lives under that one root (tests, dev scripts and CI isolate with these).

One run lives at ``<artefacts>/<workspace>/runs/<run-id>/``:

    run.json        run_id, kind, workspace, story, url, provider, model, created_at
    package/        generated tests, pages/, conftest.py, manifests, reports
    evidence/       per-test evidence sidecars and screenshots (sibling of package/)
    report/         junit.xml (pytest's own run JUnit)
    logs/           run.log (the bird's-eye trace and captured pytest output)

The results database stays in the state root at
``<state>/<workspace>/evidence/run_results.sqlite`` - never inside a run folder,
so clearing a run's evidence leaves the results table alone. It is **never**
``Path.cwd()``: an installed copy must not write wherever it was launched from.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

ENV_ROOT = "TANCAT_STORAGE_ROOT"
ENV_ROOT_LEGACY = "AITEST_STORAGE_ROOT"
ENV_ARTEFACTS_ROOT = "TANCAT_ARTEFACTS_ROOT"
ENV_WORKSPACE = "TANCAT_WORKSPACE"
ENV_DEV_STORAGE = "TANCAT_DEV_STORAGE"

ARTEFACTS_DIR_NAME = "TanCat"
WINDOWS_DOCUMENTS_FOLDER_ID = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"

RUNS_DIRNAME = "runs"
PACKAGE_DIRNAME = "package"
EVIDENCE_DIRNAME = "evidence"
REPORT_DIRNAME = "report"
LOGS_DIRNAME = "logs"
RUN_RECORD = "run.json"
LOG_FILENAME = "run.log"


def default_workspace() -> str:
    """The workspace when none is named: ``TANCAT_WORKSPACE``, else ``default``."""
    return os.environ.get(ENV_WORKSPACE, "").strip() or "default"


def _active_storage() -> object | None:
    """The explicitly initialised storage singleton, if any (never creates the lazy one)."""
    from src import storage as _storage_module

    return getattr(_storage_module, "_storage", None)


def _env_single_root() -> Path | None:
    """The explicit single-root mode: storage env vars or dev switch, else None."""
    for name in (ENV_ROOT, ENV_ROOT_LEGACY):
        value = os.environ.get(name, "").strip()
        if value:
            return Path(value)
    if os.environ.get(ENV_DEV_STORAGE, "").strip() == "1":
        from src.storage import dev_repo_root

        return dev_repo_root()
    return None


def state_root(explicit: str | Path | None = None) -> Path:
    """Resolve the state root: licence/settings, results DB and RAG store.

    Order: explicit argument, active initialised storage (an explicit
    ``init_storage(root=A)`` also carries into a rootless re-init), the
    single-root env (``TANCAT_STORAGE_ROOT`` / ``AITEST_STORAGE_ROOT`` /
    ``TANCAT_DEV_STORAGE=1``), then the product data folder. Never ``Path.cwd()``.
    """
    if explicit is not None and str(explicit).strip():
        return Path(explicit)
    active = _active_storage()
    if active is not None:
        active_state = getattr(active, "state_root", None)
        return Path(active_state) if active_state is not None else Path(active.root)  # type: ignore[attr-defined]
    single = _env_single_root()
    if single is not None:
        return single
    from src.secure_config import data_dir

    return data_dir()


def storage_root(explicit: str | Path | None = None) -> Path:
    """Backward-compatible name for :func:`state_root` (the state root).

    Kept because callers and tests use it for the user data folder. Use
    :func:`artefacts_root` for user-made generated tests, runs and reports.
    """
    return state_root(explicit)


def _is_windows() -> bool:
    """True on Windows; a helper so tests patch this instead of global os.name."""
    return os.name == "nt"


def _windows_documents_dir() -> Path | None:
    """The Windows Known Folder Documents, via SHGetKnownFolderPath; None off Windows/failure."""
    if not _is_windows():
        return None
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        folder_id = uuid.UUID(WINDOWS_DOCUMENTS_FOLDER_ID)
        guid = _GUID(
            folder_id.time_low,
            folder_id.time_mid,
            folder_id.time_hi_version,
            (ctypes.c_ubyte * 8)(*folder_id.bytes[8:]),
        )
        path_ptr = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path_ptr))
        if hr != 0 or not path_ptr.value:
            return None
        try:
            return Path(path_ptr.value)
        finally:
            ole32.CoTaskMemFree(path_ptr)
    except Exception:
        return None


def _default_artefacts_root() -> Path:
    """The visible default artefacts folder: Documents/TanCat on Windows, ~/TanCat elsewhere."""
    if _is_windows():
        documents = _windows_documents_dir()
        if documents is not None:
            return documents / ARTEFACTS_DIR_NAME
        return Path.home() / "Documents" / ARTEFACTS_DIR_NAME
    return Path.home() / ARTEFACTS_DIR_NAME


def artefacts_root(explicit: str | Path | None = None) -> Path:
    """Resolve the artefacts root: generated tests, runs, evidence, reports.

    Order: explicit argument, active initialised storage (an explicit
    ``init_storage(root=A)`` also carries into a rootless re-init), a single-root
    env override (same root as state), ``TANCAT_ARTEFACTS_ROOT``, then the
    visible Documents/TanCat default.
    """
    if explicit is not None and str(explicit).strip():
        return Path(explicit)
    active = _active_storage()
    if active is not None:
        active_art = getattr(active, "artefacts_root", None)
        return Path(active_art) if active_art is not None else Path(active.root)  # type: ignore[attr-defined]
    single = _env_single_root()
    if single is not None:
        return single
    env_art = os.environ.get(ENV_ARTEFACTS_ROOT, "").strip()
    if env_art:
        return Path(env_art)
    return _default_artefacts_root()


def artefact_root(explicit: str | Path | None = None) -> Path:
    """Singular alias returned by the artefacts resolver (used by package readers)."""
    return artefacts_root(explicit)


def make_run_id(kind: str = "run", slug: str = "", when: datetime | None = None) -> str:
    """``YYYYMMDD-HHMMSS-<slug>`` - sortable, readable, one per run.

    The slug is the story's (or the kind's) first words in lower-case; it never carries a path.
    """
    moment = when or datetime.now(UTC)
    tail = re.sub(r"[^a-z0-9]+", "-", (slug or kind or "run").lower()).strip("-")[:40] or "run"
    return f"{moment.strftime('%Y%m%d-%H%M%S')}-{tail}"


@dataclass(frozen=True)
class RunPaths:
    """Every path one run may write, from one id, under one artefacts root and workspace.

    ``root`` is the artefacts root (run folder, package, evidence, report, logs).
    ``state_root`` is where the workspace results database lives; in the older
    single-root mode it equals ``root``.
    """

    root: Path
    workspace: str
    run_id: str
    kind: str = "run"
    state_root: Path | None = None

    @property
    def workspace_dir(self) -> Path:
        return self.root if self.workspace == "default" else self.root / self.workspace

    @property
    def state_workspace_dir(self) -> Path:
        base = self.state_root if self.state_root is not None else self.root
        return base if self.workspace == "default" else base / self.workspace

    @property
    def runs_dir(self) -> Path:
        return self.workspace_dir / RUNS_DIRNAME

    @property
    def run_dir(self) -> Path:
        return self.runs_dir / self.run_id

    @property
    def run_json(self) -> Path:
        return self.run_dir / RUN_RECORD

    @property
    def package_dir(self) -> Path:
        return self.run_dir / PACKAGE_DIRNAME

    @property
    def evidence_dir(self) -> Path:
        return self.run_dir / EVIDENCE_DIRNAME

    @property
    def report_dir(self) -> Path:
        return self.run_dir / REPORT_DIRNAME

    @property
    def logs_dir(self) -> Path:
        return self.run_dir / LOGS_DIRNAME

    @property
    def log_file(self) -> Path:
        return self.logs_dir / LOG_FILENAME

    @property
    def junit_path(self) -> Path:
        return self.report_dir / "junit.xml"

    @property
    def results_db(self) -> Path:
        """The workspace state database - outside every run folder, so clearing evidence cannot lose it."""
        return self.state_workspace_dir / EVIDENCE_DIRNAME / "run_results.sqlite"

    def ensure(self) -> RunPaths:
        for folder in (self.package_dir, self.evidence_dir, self.report_dir, self.logs_dir):
            folder.mkdir(parents=True, exist_ok=True)
        return self

    def record(self, **fields: object) -> Path:
        """Write ``run.json`` - the run's identity, and the place it wrote itself to.

        A later call merges into the existing record: fields not passed stay, and
        ``created_at`` keeps its first value unless *fields* replaces it.
        """
        self.run_dir.mkdir(parents=True, exist_ok=True)
        existing: dict[str, object] = {}
        if self.run_json.is_file():
            try:
                loaded = json.loads(self.run_json.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except OSError, ValueError:
                existing = {}
        data: dict[str, object] = {
            "run_id": self.run_id,
            "kind": self.kind,
            "workspace": self.workspace,
            "created_at": existing.get("created_at") or datetime.now(UTC).isoformat(),
            "run_dir": str(self.run_dir),
            "state_root": str(self.state_root if self.state_root is not None else self.root),
        }
        data.update(existing)
        data.update(
            {
                "run_id": self.run_id,
                "kind": self.kind,
                "workspace": self.workspace,
                "run_dir": str(self.run_dir),
                "state_root": str(self.state_root if self.state_root is not None else self.root),
            }
        )
        data.update({k: v for k, v in fields.items() if v is not None})
        self.run_json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return self.run_json

    def where(self) -> str:
        """The one sentence every command prints so a buyer can find the run."""
        return f"Run {self.run_id} written to {self.run_dir}"


def run_paths(
    run_id: str | None = None,
    kind: str = "run",
    slug: str = "",
    *,
    root: str | Path | None = None,
    workspace: str | None = None,
    artefacts_root: str | Path | None = None,
    state_root: str | Path | None = None,
    create: bool = False,
) -> RunPaths:
    """Return the paths of one run, creating its folders (and run.json) when *create*.

    *root* is the legacy single-root argument: it sets both roots (the way
    tests/eval pass an explicit root). Use *artefacts_root* / *state_root* to
    set one side of the split explicitly.
    """
    active = _active_storage() if (workspace or "").strip() == "" else None
    if root is not None and str(root).strip():
        legacy_root = Path(root)
        resolved_artefacts = Path(artefacts_root) if artefacts_root is not None else legacy_root
        resolved_state = Path(state_root) if state_root is not None else legacy_root
    else:
        resolved_artefacts = globals()["artefacts_root"](artefacts_root)
        resolved_state = globals()["state_root"](state_root)
    explicit_run_id = bool(run_id and str(run_id).strip())
    chosen_run_id = str(run_id).strip() if explicit_run_id and run_id is not None else make_run_id(kind, slug)
    paths = RunPaths(
        root=resolved_artefacts,
        workspace=(workspace or "").strip()
        or (str(getattr(active, "workspace", "")) if active is not None else "")
        or default_workspace(),
        run_id=chosen_run_id,
        kind=kind,
        state_root=resolved_state,
    )
    if create:
        if not explicit_run_id:
            paths = _claim_unique_run_paths(paths)
        paths.ensure()
        if not paths.run_json.exists():
            paths.record()
    return paths


def _claim_unique_run_paths(paths: RunPaths) -> RunPaths:
    """Claim a run folder atomically, suffixing the id if a same-second run took it."""
    base_id = paths.run_id
    counter = 2
    candidate = paths
    while True:
        try:
            candidate.run_dir.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            candidate = replace(paths, run_id=f"{base_id}-{counter}")
            counter += 1


def run_id_for_package(package_dir: str | Path) -> str | None:
    """The run id a package belongs to, read from the ``run.json`` beside it - or None."""
    package = Path(package_dir)
    record = package.parent / RUN_RECORD
    if package.name != PACKAGE_DIRNAME or not record.is_file():
        return None
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    value = str(data.get("run_id", "")).strip()
    return value or None


def generated_tests_dir_for(workspace_dir: str | Path) -> Path:
    """The legacy ``generated_tests`` package folder under one workspace root."""
    return Path(workspace_dir) / "generated_tests"


def list_run_evidence_dirs(workspace_dir: str | Path) -> list[Path]:
    """Every run-layout evidence directory under one workspace, newest run id first (t-1951).

    A run lives at ``<workspace>/runs/<run-id>/`` (see :func:`run_paths`) and its
    sidecars are in ``<run>/evidence/`` - beside the package, not inside
    ``generated_tests/<package>/evidence``. ``workspace_dir`` is the storage's
    workspace directory (``<root>`` for the default workspace). Each directory
    is built through :class:`RunPaths`, the one place that knows the shape.
    """
    folder = Path(workspace_dir)
    runs_dir = folder / RUNS_DIRNAME
    if not runs_dir.is_dir():
        return []
    dirs: list[Path] = []
    for run_dir in sorted((p for p in runs_dir.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
        evidence_dir = RunPaths(root=folder, workspace="default", run_id=run_dir.name).evidence_dir
        if evidence_dir.is_dir():
            dirs.append(evidence_dir)
    return dirs


def list_run_package_dirs(workspace_dir: str | Path) -> list[Path]:
    """Every run-layout package directory under one workspace, newest run id first.

    A run package lives at ``<workspace>/runs/<run-id>/package`` (j-0430).
    Builds each path through :class:`RunPaths`, the one place that knows the
    run layout, instead of joining ``"runs"`` and ``"package"`` by hand
    (t-2000; same shape as :func:`list_run_evidence_dirs`).
    """
    folder = Path(workspace_dir)
    runs_dir = folder / RUNS_DIRNAME
    if not runs_dir.is_dir():
        return []
    packages: list[Path] = []
    for run_dir in sorted((p for p in runs_dir.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
        package_dir = RunPaths(root=folder, workspace="default", run_id=run_dir.name).package_dir
        if package_dir.is_dir():
            packages.append(package_dir)
    return packages


def run_paths_for_package(package_dir: str | Path) -> RunPaths | None:
    """The RunPaths a generated package belongs to (None for a package outside a run folder)."""
    package = Path(package_dir).resolve()
    run_id = run_id_for_package(package)
    if run_id is None:
        return None
    record: dict[str, object] = {}
    try:
        loaded = json.loads((package.parent / RUN_RECORD).read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            record = loaded
    except OSError, ValueError:
        record = {}
    recorded_workspace = str(record.get("workspace") or "").strip()
    try:
        workspace_dir = package.parents[2]  # package -> run -> runs -> workspace dir
        if recorded_workspace:
            if recorded_workspace == "default":
                root = workspace_dir
            else:
                # A workspace name can be nested (the CI action runs under
                # .ai-test-workspace/parity-gate-<id>); strip every workspace
                # component to reach the real root (j-0619).
                workspace_depth = len(Path(recorded_workspace.replace("\\", "/")).parts)
                if workspace_depth < 1 or workspace_depth > len(workspace_dir.parents):
                    return None
                root = workspace_dir.parents[workspace_depth - 1]
            workspace = recorded_workspace
        else:
            root = package.parents[3]
            relative = workspace_dir.relative_to(root)
            workspace = "default" if str(relative) in ("", ".") else relative.as_posix()
        workspace_dir.relative_to(root)
    except ValueError, IndexError:
        return None
    recorded_state_root = str(record.get("state_root") or "").strip()
    if recorded_state_root:
        package_state_root = Path(recorded_state_root)
    else:
        current_artefacts = artefact_root()
        current_state = state_root()

        def same(left: Path, right: Path) -> bool:
            return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(os.path.abspath(str(right)))

        package_state_root = current_state if (same(root, current_artefacts) or same(root, current_state)) else root
    return RunPaths(root=root, workspace=workspace, run_id=run_id, kind="", state_root=package_state_root)


def package_dir_for_test_package(package_name: str, *, storage: object | None = None) -> Path | None:
    """Resolve an evidence-index ``test_package`` label to its package folder.

    ``EvidenceIndex`` labels run-layout rows by the run id (t-1951). The folder
    is then ``<root>/<workspace>/runs/<run-id>/package`` through :func:`run_paths`
    - not ``<workspace>/<run-id>``. Legacy rows keep their package folder under
    ``generated_tests/<name>`` (and the old ``<workspace>/<name>`` fallback).
    Returns ``None`` when no candidate folder exists (d-0325).
    """
    name = str(package_name or "").strip()
    if not name:
        return None
    if storage is None:
        from src.storage import get_storage

        storage = get_storage()
    generated_getter = getattr(storage, "generated_tests_dir", None)
    if not callable(generated_getter):
        return None
    generated_dir = Path(generated_getter())
    workspace_getter = getattr(storage, "workspace_dir", None)
    workspace_dir = Path(workspace_getter()) if callable(workspace_getter) else generated_dir.parent
    artefacts_getter = getattr(storage, "artefacts_root", None)
    root_getter = getattr(storage, "root", None)
    if callable(artefacts_getter):
        root = Path(artefacts_getter())
    elif isinstance(artefacts_getter, (str, Path)):
        root = Path(artefacts_getter)
    else:
        root = Path(str(root_getter)) if root_getter is not None else workspace_dir
    state_getter = getattr(storage, "state_root", None)
    if callable(state_getter):
        state: Path | None = Path(state_getter())
    elif isinstance(state_getter, (str, Path)):
        state = Path(state_getter)
    else:
        state = None
    workspace = str(getattr(storage, "workspace", "") or "default")
    run_candidate = run_paths(run_id=name, root=root, workspace=workspace, state_root=state).package_dir
    for candidate in (run_candidate, generated_dir / name, workspace_dir / name):
        if candidate.is_dir():
            return candidate
    return None


def evidence_dir_for_package(package_dir: str | Path) -> Path:
    """The evidence folder for a package, through the run-path resolver.

    A run package keeps evidence in ``<run>/evidence/`` (sibling of ``package/``);
    a day-one package keeps it in ``<package>/evidence/``. Every report/renderer
    path uses this one resolver instead of joining ``"evidence"`` itself.

    t-1965: the sibling run folder wins when it exists; else the package's own
    ``evidence/`` is used when it exists (an old run whose evidence sits inside
    the package); else the run's sibling path is returned (the place that run
    will write to).
    """
    package = Path(package_dir).resolve()
    run = run_paths_for_package(package)
    if run is not None and run.evidence_dir.is_dir():
        return run.evidence_dir
    legacy = package / "evidence"
    if legacy.is_dir() or run is None:
        return legacy
    return run.evidence_dir
