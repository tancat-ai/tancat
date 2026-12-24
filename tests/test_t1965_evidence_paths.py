"""t-1965: every reader of a run's evidence uses the one path resolver.

After the move to runs/<run-id>/package + runs/<run-id>/evidence (j-0430) and the
j-0447 export fixes, several readers still joined "<package>/evidence" by hand and
found nothing on a default run. These tests build BOTH layouts in a temp tree:

- a run package: <root>/runs/<run-id>/package beside <root>/runs/<run-id>/evidence,
  with the workspace run-history DB at <root>/evidence/run_results.sqlite;
- a legacy package: <pkg>/evidence holding the sidecars and the DB.

Every listed reader must return the same thing on both.
"""

from __future__ import annotations

import base64
import json
import sqlite3
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tests.apptest_support import APPTEST_TIMEOUT

RUN_ID = "20261216-133759-generate"
SIDECAR_NAME = "test_demo[chromium].evidence.json"
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _sidecar() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "test": {
            "name": "test_demo[chromium]",
            "condition_ref": "TC01.01",
            "story_ref": "S01",
            "status": "failed",
            "duration_s": 3.5,
            "criterion": "The demo page shows its heading",
            "expected": "Meets acceptance criteria.",
            "verdict": {"label": "failed", "status": "failed", "reason": "heading missing"},
        },
        "page": {"url": "https://example.test/page"},
        "run_history": {"total_runs": 1, "passed_runs": 0, "failed_runs": 1},
        "steps": [
            {
                "step": 1,
                "type": "navigate",
                "label": "Navigate to page",
                "value": "https://example.test/page",
                "url": "https://example.test/page",
                "frame_url": "https://example.test/page",
                "frame_doc_width": 800,
                "frame_doc_height": 600,
                "screenshot": "evidence/shot.png",
                "element": {},
                "result": {"status": "passed", "elapsed_ms": 100},
            },
            {
                "step": 2,
                "type": "assertion",
                "label": "heading visible",
                "locator": "h1",
                "url": "https://example.test/page",
                "frame_url": "https://example.test/page",
                "element": {
                    "viewport_pct": {"x": 50.0, "y": 5.0},
                    "doc_width": 800,
                    "doc_height": 600,
                    "tag": "h1",
                },
                "screenshot": "evidence/shot.png",
                "result": {"status": "failed", "elapsed_ms": 2000, "error": "heading missing"},
            },
        ],
    }


def _make_runs_db(path: Path, rows: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY)")
    for i in range(rows):
        conn.execute("INSERT OR IGNORE INTO runs VALUES (?)", (f"run-{i}",))
    conn.commit()
    conn.close()


def _write_package(package: Path, evidence: Path) -> None:
    package.mkdir(parents=True, exist_ok=True)
    (package / "test_demo.py").write_text("def test_demo(page):\n    assert True\n", encoding="utf-8")
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": package.name if package.name != "package" else RUN_ID,
                "run_id": RUN_ID if package.name == "package" else "",
                "created_at": "2026-12-16T13:37:59.000000",
                "source_story": "A shopper sees the demo page heading",
                "starting_url": "https://example.test/page",
                "generated_test_files": ["test_demo.py"],
                "page_object_files": [],
                "reports": [],
                "evidence_paths": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / SIDECAR_NAME).write_text(json.dumps(_sidecar(), indent=1), encoding="utf-8")
    (evidence / "shot.png").write_bytes(PNG_1X1)


@pytest.fixture()
def run_package(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    package = root / "runs" / RUN_ID / "package"
    evidence = root / "runs" / RUN_ID / "evidence"
    _write_package(package, evidence)
    (root / "runs" / RUN_ID / "run.json").write_text(
        json.dumps({"run_id": RUN_ID, "kind": "generate", "workspace": "default"}), encoding="utf-8"
    )
    _make_runs_db(root / "evidence" / "run_results.sqlite", 3)
    (root / "generated_tests").mkdir(parents=True, exist_ok=True)
    return package


@pytest.fixture()
def legacy_package(tmp_path: Path) -> Path:
    package = tmp_path / "legacy" / "test_pkg_a"
    evidence = package / "evidence"
    _write_package(package, evidence)
    _make_runs_db(evidence / "run_results.sqlite", 2)
    return package


@pytest.fixture(params=["run", "legacy"])
def package(request: pytest.FixtureRequest, run_package: Path, legacy_package: Path) -> Path:
    return run_package if request.param == "run" else legacy_package


def _evidence_dir(package: Path) -> Path:
    from src.paths import evidence_dir_for_package

    return evidence_dir_for_package(package)


# ---------------------------------------------------------------------------
# The resolver itself
# ---------------------------------------------------------------------------


def test_the_resolver_prefers_the_sibling_run_evidence_then_the_package(package: Path) -> None:
    if package.name == "package":
        assert _evidence_dir(package) == package.parent / "evidence"
    else:
        assert _evidence_dir(package) == package / "evidence"
    assert (_evidence_dir(package) / SIDECAR_NAME).is_file()


def test_the_resolver_prefers_the_sibling_even_when_a_legacy_folder_also_exists(tmp_path: Path) -> None:
    from src.paths import evidence_dir_for_package

    root = tmp_path / "root"
    package = root / "runs" / RUN_ID / "package"
    sibling = root / "runs" / RUN_ID / "evidence"
    _write_package(package, sibling)
    (package / "evidence").mkdir()
    (root / "runs" / RUN_ID / "run.json").write_text(json.dumps({"run_id": RUN_ID}), encoding="utf-8")
    assert evidence_dir_for_package(package) == sibling


# ---------------------------------------------------------------------------
# Run & Fix "this run's evidence"
# ---------------------------------------------------------------------------


def _run_evidence_panel(package_root: str) -> None:  # pragma: no cover - AppTest
    from src.ui.streamlit_app import _render_run_evidence

    _render_run_evidence(package_root)


@pytest.mark.parametrize("saved_as", ["file", "package"])
def test_run_and_fix_evidence_is_not_empty_on_both_layouts(package: Path, saved_as: str) -> None:
    from streamlit.testing.v1 import AppTest

    saved_path = str(package / "test_demo.py") if saved_as == "file" else str(package)
    at = AppTest.from_function(_run_evidence_panel, default_timeout=APPTEST_TIMEOUT, args=(saved_path,))
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    labels = [str(e.label) for e in at.expander]
    assert any("Evidence" in label and "this run" in label for label in labels), labels
    assert any("test_demo" in label for label in labels), labels


# ---------------------------------------------------------------------------
# Menu evidence exports (CSV / NDJSON / JUnit)
# ---------------------------------------------------------------------------


def test_menu_evidence_exports_write_rows_on_both_layouts(package: Path, tmp_path: Path) -> None:
    from src.cli.pipeline_runner import _export_evidence_formats
    from src.evidence_index import EvidenceIndex
    from src.sqlite_persistence import SQLitePersistence

    db = SQLitePersistence(db_path=tmp_path / "index.sqlite")
    index = EvidenceIndex(db=db)
    if package.name == "package":
        base = package.parents[2] / "generated_tests"
    else:
        base = package.parent
    index.build_or_refresh(base_dir=base)

    written = _export_evidence_formats(package, index=index)

    assert set(written) == {"csv", "ndjson", "junit"}, written
    for key, path in written.items():
        assert Path(path).is_file() and Path(path).stat().st_size > 0, (key, path)
    assert "test_demo" in Path(written["csv"]).read_text(encoding="utf-8-sig")
    assert "test_demo" in Path(written["ndjson"]).read_text(encoding="utf-8")
    assert "<testcase" in Path(written["junit"]).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Menu evidence HTML (gantt + heatmap) and bundle (zip)
# ---------------------------------------------------------------------------


def test_menu_evidence_html_writes_into_the_resolved_evidence_dir(
    package: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import src.cli.pipeline_runner as runner

    monkeypatch.setattr(runner, "pause_nav", lambda *a, **k: None)
    # A fresh generation stores the test FILE path; the old code read it as a folder.
    session = SimpleNamespace(pipeline_saved_path=str(package / "test_demo.py"))

    runner.generate_evidence_html(session)

    evidence = _evidence_dir(package)
    assert (evidence / "gantt.html").is_file()
    assert (evidence / "heatmap.html").is_file()


@pytest.mark.parametrize("saved_as", ["file", "package"])
def test_menu_bundle_zip_is_produced_from_both_layouts(
    package: Path, saved_as: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import src.cli.pipeline_runner as runner

    monkeypatch.setattr(runner, "pause_nav", lambda *a, **k: None)
    saved_path = str(package / "test_demo.py") if saved_as == "file" else str(package)
    session = SimpleNamespace(pipeline_saved_path=saved_path)

    runner.bundle_evidence_zip(session)

    bundle = package / f"{package.name}_evidence.zip"
    assert bundle.is_file(), list(package.iterdir())
    with zipfile.ZipFile(bundle) as archive:
        names = set(archive.namelist())
    assert f"evidence/{SIDECAR_NAME}" in names
    assert "evidence/shot.png" in names


# ---------------------------------------------------------------------------
# Pipeline run service: suite-flow learning reads the resolved evidence dir
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("saved_shape", ["file", "dir"])
def test_suite_flow_learning_reads_the_resolved_evidence_dir(
    package: Path, tmp_path: Path, saved_shape: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from src import flow_memory
    from src.pipeline_run_service import PipelineRunService

    seen: list[Path] = []

    def record(self: Any, evidence_dir: Path) -> int:
        seen.append(Path(evidence_dir))
        return 0

    from src.usage_meter import UsageMeter

    monkeypatch.setattr(flow_memory.FlowMemoryStore, "learn_suite_flows", record)
    monkeypatch.setattr(UsageMeter, "assert_run_allowed", lambda self: None)
    monkeypatch.setattr("src.pipeline_run_service.persist_run_result", lambda *a, **k: None)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(args=a[0], returncode=0, stdout="1 passed in 0.1s", stderr=""),
    )

    target = package / "test_demo.py" if saved_shape == "file" else package
    PipelineRunService().run_saved_test(str(target))

    assert seen and seen[0] == _evidence_dir(package), seen


# ---------------------------------------------------------------------------
# Repair / self-heal / package evidence listing
# ---------------------------------------------------------------------------


def test_repair_step_context_reads_the_sidecar_on_both_layouts(package: Path) -> None:
    from src.locator_repair import repair_step_context

    label, url, step_type = repair_step_context(package / "test_demo.py", "test_demo")
    assert label  # the first replayable step of the sidecar ("Navigate to page")
    assert url == "https://example.test/page"
    assert step_type in ("navigate", "assertion")


def test_self_healing_evidence_context_reads_the_sidecar_on_both_layouts(package: Path) -> None:
    from src.self_healing import SelfHealingRunner

    steps, url = SelfHealingRunner._evidence_context(package / "test_demo.py", "test_demo")
    assert len(steps) == 2
    assert url == "https://example.test/page"


def test_list_evidence_from_package_reads_both_layouts(package: Path) -> None:
    from src.evidence_report import list_evidence_from_package

    evidence = list_evidence_from_package(package)
    assert evidence is not None
    assert len(evidence.tests) == 1


def test_count_run_results_reads_the_resolved_evidence_dir(package: Path) -> None:
    from src.pipeline_artifact_manager import _count_run_results

    # A legacy JSON run record in the resolved evidence folder is found from
    # both layouts (the legacy package's DB takes precedence -> 2; the run
    # package has no in-evidence DB, so the JSON fallback counts 1).
    (_evidence_dir(package) / "run_results_legacy.json").write_text("{}", encoding="utf-8")
    expected = 1 if package.name == "package" else 2
    assert _count_run_results(package) == expected


# ---------------------------------------------------------------------------
# Clean-suite export ships the package's evidence; never the workspace DB
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("export_mode", ["FLAT", "POM"])
def test_clean_suite_export_includes_package_evidence_without_the_workspace_db(
    package: Path, tmp_path: Path, export_mode: str
) -> None:
    from src.export_service import export_clean_suite
    from src.pipeline_models import ExportMode

    mode = ExportMode.FLAT if export_mode == "FLAT" else ExportMode.POM
    result = export_clean_suite(
        source_package_dir=package,
        export_mode=mode,
        output_base_dir=str(tmp_path / "exported"),
    )
    export_dir = Path(result.export_dir)
    assert (export_dir / "evidence" / SIDECAR_NAME).is_file()
    assert (export_dir / "evidence" / "shot.png").is_file()
    if package.name == "package":
        # Run layout: the history DB is the workspace-wide state database, not
        # this run's evidence, so the clean export does not copy it.
        assert not (export_dir / "evidence" / "run_results.sqlite").exists()
    else:
        # Legacy layout: the DB lives inside the source package's evidence and
        # is part of the source package's evidence folder.
        assert (export_dir / "evidence" / "run_results.sqlite").is_file()


# ---------------------------------------------------------------------------
# Nothing in src/ reads "<package>/evidence" outside the resolver / writers
# ---------------------------------------------------------------------------


def test_no_reader_joins_evidence_by_hand() -> None:
    """A guard: the known reader sites must not regress to a literal join."""
    import ast

    root = Path(__file__).resolve().parent.parent
    allowed_join_files = {
        "src/paths.py",  # the resolver itself
        "src/evidence_tracker.py",  # the writer's legacy fallback
        "src/evidence_bundle.py",  # accepts a run folder: (given / "evidence") probe
        "src/ui/ui_evidence.py",  # discovery helpers (accept an evidence dir or package)
        "src/ui_pipeline.py",  # legacy discovery scan (generated_tests/<pkg>/evidence)
        "src/export_service.py",  # export destination <export>/evidence, not a reader
        "src/storage.py",  # the workspace evidence store (not a package)
    }
    offenders: list[str] = []
    for path in sorted((root / "src").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in allowed_join_files:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.BinOp)
                and isinstance(node.op, ast.Div)
                and isinstance(node.right, ast.Constant)
                and node.right.value == "evidence"
            ):
                offenders.append(f"{rel}:{node.lineno}")
    assert offenders == []
