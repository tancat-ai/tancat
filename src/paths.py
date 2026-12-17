"""One resolver for every output path of a run (j-0430, audit t-1886).

Before this module every writer picked its own default: the generator wrote under
``<repo>/generated_tests`` (or ``<repo>/<workspace>/generated_tests``), the eval harness wrote under
its script checkout's ``generated_tests`` while its ``--db`` pointed at another store, evidence sat
beside the package or in the workspace, and the log was a shell redirect into ``%TEMP%``. One run
could scatter its files across four trees.

Now one function decides: :func:`run_paths` returns the paths of one run, and every writer takes
that record instead of building a path itself:

``<root>/<workspace>/runs/<run-id>/``
    ``run.json``        the run's identity: run_id, kind, workspace, story, url,
                        provider, model, created_at
    ``package/``        the generated tests, pages/, conftest.py, package_manifest.json,
                        scrape_manifest.json, coverage_summary.json, verification_strength.json,
                        report.html, report_local.md/json
    ``evidence/``       per-test evidence sidecars and screenshots (sibling of package/)
    ``report/``         junit.xml (pytest's own run JUnit)
    ``logs/``           run.log (the run's captured pytest output)

``<root>/<workspace>/evidence/run_results.sqlite`` holds the run results and the eval history and
is never inside a run folder - clearing a run's evidence leaves the results table alone.

Where the root comes from, in order: an explicit argument, then ``TANCAT_STORAGE_ROOT`` (or the
older ``AITEST_STORAGE_ROOT``), then the user data folder (``%LOCALAPPDATA%\\TanCat`` on Windows,
the XDG data location elsewhere - see :func:`src.secure_config.data_dir`). It is **never**
``Path.cwd()``: an installed copy must not write wherever it happened to be launched from.

The one exception is the repository's own tests and dev scripts: with ``TANCAT_DEV_STORAGE=1`` the
root is the checkout that holds this file (the old ``_find_repo_root`` walk). The walk lives in
``src/storage.py`` as :func:`src.storage.dev_repo_root`; nothing in the product sets that
variable.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ENV_ROOT = "TANCAT_STORAGE_ROOT"
ENV_ROOT_LEGACY = "AITEST_STORAGE_ROOT"
ENV_WORKSPACE = "TANCAT_WORKSPACE"
ENV_DEV_STORAGE = "TANCAT_DEV_STORAGE"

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


def storage_root(explicit: str | Path | None = None) -> Path:
    """Resolve the storage root - explicit, then the initialised storage, then env, then user data.

    Never ``Path.cwd()``. ``TANCAT_DEV_STORAGE=1`` is the repository's own dev/test escape hatch
    and points at the checkout that holds this module.
    """
    if explicit is not None and str(explicit).strip():
        return Path(explicit)
    active = _active_storage()
    if active is not None:
        return Path(active.root)  # type: ignore[attr-defined]
    for name in (ENV_ROOT, ENV_ROOT_LEGACY):
        value = os.environ.get(name, "").strip()
        if value:
            return Path(value)
    if os.environ.get(ENV_DEV_STORAGE, "").strip() == "1":
        from src.storage import dev_repo_root

        return dev_repo_root()
    from src.secure_config import data_dir

    return data_dir()


def make_run_id(kind: str = "run", slug: str = "", when: datetime | None = None) -> str:
    """``YYYYMMDD-HHMMSS-<slug>`` - sortable, readable, one per run.

    The slug is the story's (or the kind's) first words in lower-case; it never carries a path.
    """
    moment = when or datetime.now(UTC)
    tail = re.sub(r"[^a-z0-9]+", "-", (slug or kind or "run").lower()).strip("-")[:40] or "run"
    return f"{moment.strftime('%Y%m%d-%H%M%S')}-{tail}"


@dataclass(frozen=True)
class RunPaths:
    """Every path one run may write, from one id, under one root and workspace."""

    root: Path
    workspace: str
    run_id: str
    kind: str = "run"

    @property
    def workspace_dir(self) -> Path:
        return self.root if self.workspace == "default" else self.root / self.workspace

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
        """The workspace database - outside every run folder, so clearing evidence cannot lose it."""
        return self.workspace_dir / EVIDENCE_DIRNAME / "run_results.sqlite"

    def ensure(self) -> RunPaths:
        for folder in (self.package_dir, self.evidence_dir, self.report_dir, self.logs_dir):
            folder.mkdir(parents=True, exist_ok=True)
        return self

    def record(self, **fields: object) -> Path:
        """Write ``run.json`` - the run's identity, and the place it wrote itself to."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        data: dict[str, object] = {
            "run_id": self.run_id,
            "kind": self.kind,
            "workspace": self.workspace,
            "created_at": datetime.now(UTC).isoformat(),
            "run_dir": str(self.run_dir),
        }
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
    create: bool = False,
) -> RunPaths:
    """Return the paths of one run, creating its folders (and run.json) when *create*."""
    active = _active_storage() if (workspace or "").strip() == "" else None
    paths = RunPaths(
        root=storage_root(root),
        workspace=(workspace or "").strip()
        or (str(getattr(active, "workspace", "")) if active is not None else "")
        or default_workspace(),
        run_id=run_id or make_run_id(kind, slug),
        kind=kind,
    )
    if create:
        paths.ensure()
        if not paths.run_json.exists():
            paths.record()
    return paths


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
    try:
        workspace_dir = package.parents[2]  # package -> run -> runs -> workspace dir
        root = package.parents[3]
        relative = workspace_dir.relative_to(root)
    except ValueError, IndexError:
        return None
    workspace = "default" if str(relative) in ("", ".") else relative.as_posix()
    return RunPaths(root=root, workspace=workspace, run_id=run_id, kind="")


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
    root_getter = getattr(storage, "root", None)
    root = Path(str(root_getter)) if root_getter is not None else workspace_dir
    workspace = str(getattr(storage, "workspace", "") or "default")
    run_candidate = run_paths(run_id=name, root=root, workspace=workspace).package_dir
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
