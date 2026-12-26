"""Persist and reload generated test package metadata.

Provides a thin persistence layer for package-level metadata (user story,
provider/model, report paths, evidence paths) that complements
``run_result_persistence.py`` which handles pytest run outcomes.

No Streamlit imports — fully unit-testable in isolation.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class PackageManifest:
    """Metadata descriptor for one generated test package.

    Written as ``package_manifest.json`` inside each package directory
    and loaded when the user wants to re-open a previously generated suite.
    """

    package_name: str = ""
    #: j-0430: the run this package belongs to - the same id as run.json, the folder and the
    #: results row (src/paths.py).
    run_id: str = ""
    created_at: str = ""  # ISO-8601 timestamp
    source_story: str = ""
    starting_url: str = ""
    additional_urls: list[str] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    generated_test_files: list[str] = field(default_factory=list)
    page_object_files: list[str] = field(default_factory=list)
    scrape_manifest_path: str = ""
    reports: list[dict[str, Any]] = field(default_factory=list)
    evidence_paths: list[str] = field(default_factory=list)
    run_results_count: int = 0
    last_run_at: str = ""  # ISO-8601, updated by run_result_persistence on each run
    #: Outcome of the latest recorded run (j-0447): counts and pytest wall time.
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    duration_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly representation (page object files deduplicated)."""
        data = asdict(self)
        data["page_object_files"] = list(dict.fromkeys(self.page_object_files))
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PackageManifest:
        """Construct from a plain dict."""
        return cls(
            package_name=data.get("package_name", ""),
            run_id=data.get("run_id", ""),
            created_at=data.get("created_at", ""),
            source_story=data.get("source_story", ""),
            starting_url=data.get("starting_url", ""),
            additional_urls=data.get("additional_urls", []),
            provider=data.get("provider", ""),
            model=data.get("model", ""),
            generated_test_files=data.get("generated_test_files", []),
            page_object_files=data.get("page_object_files", []),
            scrape_manifest_path=data.get("scrape_manifest_path", ""),
            reports=data.get("reports", []),
            evidence_paths=data.get("evidence_paths", []),
            run_results_count=data.get("run_results_count", 0),
            last_run_at=data.get("last_run_at", ""),
            total=data.get("total", 0),
            passed=data.get("passed", 0),
            failed=data.get("failed", 0),
            skipped=data.get("skipped", 0),
            duration_s=data.get("duration_s", 0.0),
        )


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MANIFEST_FILENAME = "package_manifest.json"
SCRAPE_MANIFEST_FILENAME = "scrape_manifest.json"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def save_package_manifest(package_root: Path, manifest: PackageManifest) -> None:
    """Write a ``PackageManifest`` as JSON to *package_root*.

    Args:
        package_root: Directory where the package lives (e.g.
            ``generated_tests/test_20260602_login``).
        manifest: Fully populated manifest to persist.
    """
    filepath = package_root / MANIFEST_FILENAME
    filepath.write_text(
        json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def load_package_manifest(
    manifest_path: Path,
    *,
    reconstruct: bool = False,
) -> PackageManifest:
    """Load a ``PackageManifest`` from disk.

    Args:
        manifest_path: Path to ``package_manifest.json`` (or package root
            when *reconstruct* is True).
        reconstruct: When True and the manifest file is absent, build a
            minimal manifest from on-disk artefacts.

    Returns:
        A populated ``PackageManifest``.

    Raises:
        FileNotFoundError: When the manifest does not exist and
            *reconstruct* is False.
    """
    if reconstruct and not manifest_path.name == MANIFEST_FILENAME:
        # manifest_path is the package root — try canonical file first
        canonical = manifest_path / MANIFEST_FILENAME
        if canonical.exists():
            return _load_from_file(canonical)
        return _reconstruct_manifest(manifest_path)

    if manifest_path.is_dir():
        # Caller passed a package root instead of the manifest file — resolve
        # the canonical manifest, falling back to reconstruction when allowed.
        canonical = manifest_path / MANIFEST_FILENAME
        if canonical.exists():
            return _load_from_file(canonical)
        if reconstruct:
            return _reconstruct_manifest(manifest_path)
        raise FileNotFoundError(
            f"Package manifest not found: {manifest_path}. Use reconstruct=True to build a minimal manifest from disk."
        )

    if not manifest_path.exists():
        raise FileNotFoundError(
            f"Package manifest not found: {manifest_path}. Use reconstruct=True to build a minimal manifest from disk."
        )
    return _load_from_file(manifest_path)


def find_existing_packages(base_dir: Path) -> list[PackageManifest]:
    """Discover previously generated packages under *base_dir*.

    Scans ``base_dir`` for subdirectories that either contain
    ``package_manifest.json`` (preferred) or fall back to directories
    with ``test_*.py`` files (legacy packages without a manifest).

    Returns:
        Manifests sorted by ``created_at`` descending (newest first).
        Legacy packages are reconstructed on-the-fly and marked with
        ``created_at`` derived from the oldest file mtime.
    """
    manifests: list[PackageManifest] = []

    if not base_dir.exists():
        return manifests

    for entry in sorted(base_dir.iterdir()):
        if not entry.is_dir():
            continue

        # Skip helper directories (e.g. __pycache__)
        if entry.name.startswith("__"):
            continue

        canonical = entry / MANIFEST_FILENAME
        if canonical.exists():
            loaded = _load_from_file(canonical)
            # Refresh dynamic fields (B-043): prefer the real run-history DB —
            # per-package JSON/SQLite counting misses evidence-bearing runs and
            # the manifest fields are only bumped by CLI runs.
            _refresh_run_stats(loaded, entry)
            manifests.append(loaded)
        elif _looks_like_package(entry):
            manifests.append(_reconstruct_manifest(entry))

    # Sort by created_at descending (newest first)
    manifests.sort(key=lambda m: m.created_at, reverse=True)
    return manifests


def find_existing_run_packages(workspace_dir: Path) -> list[tuple[PackageManifest, Path]]:
    """Discover generated packages stored under the run layout.

    A fresh product run writes its package to ``<workspace>/runs/<run-id>/package/``
    (j-0430), not ``generated_tests/<name>/``. Callers that want every saved
    package (the sidebar Saved Packages panel) need both layouts and need each
    package's real root: two runs both name their directory ``package``, so a
    manifest-only list cannot tell them apart. Returns ``(manifest, package_root)``
    pairs sorted newest first; ``manifest.run_id`` is filled from ``run.json``
    when the manifest is missing it.
    """
    from src.paths import list_run_package_dirs

    package_roots = list_run_package_dirs(workspace_dir)
    if not package_roots:
        return []

    found: list[tuple[PackageManifest, Path]] = []
    for package_root in package_roots:
        canonical = package_root / MANIFEST_FILENAME
        if canonical.exists():
            manifest = _load_from_file(canonical)
        elif _looks_like_package(package_root):
            manifest = _reconstruct_manifest(package_root)
        else:
            continue
        if not manifest.run_id:
            manifest.run_id = package_root.parent.name
        _refresh_run_stats(manifest, package_root)
        found.append((manifest, package_root))

    found.sort(key=lambda item: item[0].created_at, reverse=True)
    return found


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _load_from_file(filepath: Path) -> PackageManifest:
    """Parse a JSON manifest file."""
    data = json.loads(filepath.read_text(encoding="utf-8"))
    manifest = PackageManifest.from_dict(data)
    # Ensure package_name is populated
    if not manifest.package_name:
        manifest.package_name = filepath.parent.name
    return manifest


def _reconstruct_manifest(package_root: Path) -> PackageManifest:
    """Build a minimal ``PackageManifest`` from on-disk artefacts.

    Used for legacy packages that predate ``package_manifest.json``.
    """
    test_files = _scan_test_files(package_root)
    po_files = _scan_page_object_files(package_root)

    # Derive created_at from oldest file mtime
    all_files = list(package_root.rglob("*.py")) + list(package_root.glob("*.json"))
    created_at = ""
    if all_files:
        oldest = min(all_files, key=lambda f: f.stat().st_mtime)
        created_at = datetime.fromtimestamp(oldest.stat().st_mtime, tz=None).isoformat()

    scrape_path = ""
    scrape_file = package_root / SCRAPE_MANIFEST_FILENAME
    if scrape_file.exists():
        scrape_path = SCRAPE_MANIFEST_FILENAME

    run_count = _count_run_results(package_root)

    manifest = PackageManifest(
        package_name=package_root.name,
        created_at=created_at,
        source_story="unknown",
        starting_url="unknown",
        additional_urls=[],
        provider="unknown",
        model="unknown",
        generated_test_files=test_files,
        page_object_files=po_files,
        scrape_manifest_path=scrape_path,
        reports=[],
        evidence_paths=[],
        run_results_count=run_count,
        last_run_at="",
    )
    # B-043: reconcile against the real run-history DB when it has rows for
    # this package (legacy packages may have been run through the UI since).
    _refresh_run_stats(manifest, package_root)
    return manifest


def _looks_like_package(directory: Path) -> bool:
    """Heuristic: does the directory look like a generated test package?

    A directory is considered a package if it contains at least one
    ``test_*.py`` file or a ``scrape_manifest.json``.
    """
    return bool(list(directory.glob("test_*.py")) or (directory / SCRAPE_MANIFEST_FILENAME).exists())


def _scan_test_files(package_root: Path) -> list[str]:
    """Return relative test file names in the package root."""
    return sorted(f.name for f in package_root.glob("test_*.py"))


def _scan_page_object_files(package_root: Path) -> list[str]:
    """Return relative page-object file names under ``pages/``."""
    pages_dir = package_root / "pages"
    if not pages_dir.is_dir():
        return []
    return sorted(str(f.relative_to(package_root)) for f in pages_dir.glob("*.py") if not f.name.startswith("__"))


def _refresh_run_stats(manifest: PackageManifest, package_root: Path) -> None:
    """Reconcile a manifest's run fields against real run history (B-043).

    Source of truth order:

    1. Workspace SQLite run-history DB (UI runs persist here with a
       ``test_package`` value matching the package directory; the manifest
       fields never see them, so the dropdown showed ``0 runs``).
    2. Legacy per-package JSON / per-package SQLite counting (pre-DB runs).
    3. The manifest's own persisted values (CLI runs bump these via
       ``update_last_run_at`` and never write to the DB).
    """
    db_count, db_last = _db_run_stats_for_package(package_root)
    legacy_count = _count_run_results(package_root)
    if db_count > 0:
        manifest.run_results_count = db_count
        if db_last and db_last > manifest.last_run_at:
            manifest.last_run_at = db_last
    elif legacy_count > 0:
        manifest.run_results_count = legacy_count


def _db_run_stats_for_package(package_root: Path) -> tuple[int, str]:
    """Return ``(run_count, last_run_at)`` for *package_root* from the workspace DB.

    Matches persisted ``test_package`` values against the resolved package
    directory, and against any path beneath it (some callers record the test
    *file* path instead of the directory). Returns ``(0, "")`` when the DB is
    unavailable or holds no rows for this package.
    """
    try:
        from src.run_result_persistence import run_stats_by_package

        stats = run_stats_by_package()
    except Exception:
        # DB unavailable / corrupt — degrade to legacy counting only.
        return (0, "")

    pkg_dir = os.path.normcase(os.path.abspath(str(package_root)))
    prefix = pkg_dir + os.sep
    total = 0
    last_run = ""
    for test_package, (count, last) in stats.items():
        norm = os.path.normcase(os.path.abspath(test_package))
        if norm == pkg_dir or norm.startswith(prefix):
            total += count
            if last and (not last_run or last > last_run):
                last_run = last
    return (total, last_run)


def db_run_stats_for_package(package_root: str | Path) -> tuple[int, str]:
    """Public form of the package's SQLite execution-ledger stats."""
    return _db_run_stats_for_package(Path(package_root))


def sync_manifest_run_stats(package_dir: str | Path) -> int:
    """Make a package manifest's run count/last run match the SQLite ledger.

    Called after a run is persisted, so a subset / failed-only / self-heal
    execution cannot leave ``package_manifest.json`` one behind the execution
    ledger. Leaves packages with no DB rows untouched (direct pytest fallback).
    Returns the synced count, or 0 when there was nothing to sync.
    """
    package_root = Path(package_dir).resolve()
    if not (package_root / "package_manifest.json").is_file():
        return 0
    db_count, db_last = _db_run_stats_for_package(package_root)
    if db_count <= 0:
        return 0
    manifest = load_package_manifest(package_root)
    if manifest is None:
        return 0
    changed = False
    if manifest.run_results_count != db_count:
        manifest.run_results_count = db_count
        changed = True
    if db_last and (not manifest.last_run_at or db_last > manifest.last_run_at):
        manifest.last_run_at = db_last
        changed = True
    if changed:
        save_package_manifest(package_root, manifest)
    return db_count


def _count_run_results(package_root: Path) -> int:
    """Count run results. Prefers SQLite DB, falls back to JSON file count.

    AI-012: SQLite-first approach. If a SQLite database exists with run
    data, return the count from there. Otherwise fall back to counting
    legacy JSON files.
    """
    from src.paths import evidence_dir_for_package

    # t-1965: the package's evidence folder via the one resolver (sibling
    # runs/<id>/evidence for a run package, <package>/evidence for a legacy one).
    package_evidence = evidence_dir_for_package(package_root)
    # Check for SQLite database first (AI-012). B-032: the current DB name is
    # run_results.sqlite; playwright_tests.db is the legacy pre-AI-012 name.
    for db_name in ("run_results.sqlite", "playwright_tests.db"):
        for db_location in (package_evidence / db_name, package_root / db_name):
            if db_location.exists():
                try:
                    conn = sqlite3.connect(str(db_location))
                    # t-2150: count executions when the ledger exists; an old
                    # DB keeps one execution per legacy runs row.
                    has_executions = (
                        conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_executions'"
                        ).fetchone()
                        is not None
                    )
                    table = "run_executions" if has_executions else "runs"
                    cursor = conn.execute(f"SELECT COUNT(*) FROM {table}")
                    count = cursor.fetchone()[0]
                    conn.close()
                    return count
                except sqlite3.OperationalError, sqlite3.DatabaseError:
                    # Database exists but may be empty or corrupted
                    pass
                break

    # Fallback: count JSON files (legacy packages)
    direct = list(package_root.glob("run_results_*.json"))
    evidence_dir = package_evidence
    if evidence_dir.is_dir():
        evidence_dir_results = list(evidence_dir.glob("run_results_*.json"))
        return len(direct) + len(evidence_dir_results)
    return len(direct)


# ---------------------------------------------------------------------------
# Report / evidence helpers
# ---------------------------------------------------------------------------


def add_report_to_manifest(
    manifest: PackageManifest,
    report_format: str,
    report_path: str,
) -> None:
    """Append a report entry to the manifest's report list.

    Args:
        manifest: The manifest to update (modified in-place).
        report_format: One of ``"local"``, ``"jira"``, ``"html"``.
        report_path: Filesystem path to the generated report.
    """
    manifest.reports.append(
        {
            "format": report_format,
            "path": report_path,
            "generated_at": datetime.now(UTC).isoformat(),
        }
    )


def update_last_run_at(manifest: PackageManifest, timestamp: str | None = None) -> None:
    """Set ``last_run_at`` on the manifest to the given or current time.

    Args:
        manifest: The manifest to update (modified in-place).
        timestamp: ISO-8601 string. Defaults to now (UTC).
    """
    manifest.last_run_at = timestamp or datetime.now(UTC).isoformat()
    manifest.run_results_count += 1
