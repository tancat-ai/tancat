"""t-1986 / d-0325 + d-0326: evidence search --rerun on the run layout, and truthful failed-row wording.

- d-0325: EvidenceIndex labels run-layout rows by the run id. ``search --rerun``
  used to look only in <workspace>/<run-id> and generated_tests/<run-id>, so a
  run-layout package was reported missing. It now resolves runs/<id>/package
  through src.paths, and a package that is really missing refuses with exit 1.
- d-0326: refresh_package_after_run rewrites verification.label to
  ``failed - not verified`` before report_formatters derives the check kind.
  The line now uses the preserved generation status and reads plainly for
  element and page checks, still saying failed - not verified / not proven.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def _sidecar(name: str, condition_ref: str, status: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "test": {
            "name": f"{name}[chromium]",
            "condition_ref": condition_ref,
            "story_ref": "S01",
            "status": status,
            "duration_s": 1.25,
            "criterion": "add an item to the cart",
            "verification": {
                "test_name": name,
                "status": "verified_by_element",
                "label": "verified by element",
                "checked": "'#add-to-cart'",
                "reason": "",
            },
        },
        "page": {"url": "https://example.test/products"},
        "steps": [
            {
                "step": 1,
                "type": "click",
                "label": "Add to cart",
                "locator": "#add-to-cart",
                "result": {"status": "passed", "run_count": 1},
            }
        ],
    }


def _backend(root: Path, workspace: str) -> Any:
    from src.storage import LocalStorageBackend

    return LocalStorageBackend(root=root, workspace=workspace)


def _run_layout_tree(root: Path, workspace: str, run_id: str, *, with_package: bool = True) -> Path:
    run_dir = root / workspace / "runs" / run_id
    evidence = run_dir / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps({"run_id": run_id, "kind": "generate"}), encoding="utf-8")
    (evidence / "test_tc01_02_cart[chromium].evidence.json").write_text(
        json.dumps(_sidecar("test_tc01_02_cart", "TC01.02", "failed")), encoding="utf-8"
    )
    package = run_dir / "package"
    if with_package:
        package.mkdir(parents=True, exist_ok=True)
        (package / "test_tc01_02_cart.py").write_text(
            "@pytest.mark.evidence(condition_ref='TC01.02', story_ref='S01')\ndef test_tc01_02_cart(page):\n    pass\n",
            encoding="utf-8",
        )
        (package / "package_manifest.json").write_text(
            json.dumps({"package_name": "package", "run_id": run_id}), encoding="utf-8"
        )
    return package


def _index_for_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: Any) -> Any:
    from src import storage as storage_module
    from src.evidence_index import EvidenceIndex
    from src.sqlite_persistence import SQLitePersistence

    monkeypatch.setattr(storage_module, "_storage", backend)
    index = EvidenceIndex(SQLitePersistence(db_path=tmp_path / "evidence_index.sqlite"))
    indexed = index.build_or_refresh()
    assert indexed == 1
    return index


def test_evidence_search_rerun_finds_a_run_layout_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import cli.evidence_cli as cli

    root = tmp_path / "storage"
    workspace = "scout-products"
    run_id = "20261216-133759-generate"
    package = _run_layout_tree(root, workspace, run_id)
    index = _index_for_workspace(tmp_path, monkeypatch, _backend(root, workspace))
    monkeypatch.setattr(cli, "_build_index", lambda: index)
    monkeypatch.setattr(cli, "_save_last_results", lambda results: None)
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=fake_run))
    assert cli.main(["search", "-q", "TC01.02", "--rerun"]) == 0
    out = capsys.readouterr().out
    assert "No test files found" not in out
    assert calls, "pytest was not invoked"
    assert str(package / "test_tc01_02_cart.py") in calls[0]


def test_evidence_search_rerun_reports_an_unfound_package_with_non_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import cli.evidence_cli as cli

    root = tmp_path / "storage"
    workspace = "scout-products"
    run_id = "20261216-000000-missing"
    _run_layout_tree(root, workspace, run_id, with_package=False)
    index = _index_for_workspace(tmp_path, monkeypatch, _backend(root, workspace))
    monkeypatch.setattr(cli, "_build_index", lambda: index)
    monkeypatch.setattr(cli, "_save_last_results", lambda results: None)
    called: list[list[str]] = []

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        called.append(cmd)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=fake_run))
    assert cli.main(["search", "-q", "TC01.02", "--rerun"]) == 1
    out = capsys.readouterr().out
    assert f"No test files found in packages: {run_id}" in out
    assert not called, "pytest must not run when the package folder is missing"


def test_package_dir_for_test_package_resolves_run_and_legacy_layouts(tmp_path: Path) -> None:
    from src.paths import package_dir_for_test_package

    root = tmp_path / "storage"
    workspace = "scout-products"
    run_id = "20261216-133759-generate"
    run_package = _run_layout_tree(root, workspace, run_id)
    backend = _backend(root, workspace)
    assert package_dir_for_test_package(run_id, storage=backend) == run_package

    legacy_root = tmp_path / "legacy"
    legacy_package = legacy_root / "generated_tests" / "test_legacy_pkg"
    legacy_package.mkdir(parents=True)
    legacy_backend = _backend(legacy_root, "default")
    assert package_dir_for_test_package("test_legacy_pkg", storage=legacy_backend) == legacy_package
    assert package_dir_for_test_package("no_such_package", storage=backend) is None


# ---------------------------------------------------------------------------
# d-0326: failed-row wording after refresh_package_after_run
# ---------------------------------------------------------------------------


_TEST_FILE = """import pytest


@pytest.mark.evidence(condition_ref="TC01.01", story_ref="S01")
def test_tc01_01_element_fails(page):
    pass


@pytest.mark.evidence(condition_ref="TC01.02", story_ref="S01")
def test_tc01_02_arrival_fails(page):
    pass
"""


def _failed_sidecar(name: str, condition_ref: str, status: str, label: str, checked: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "test": {
            "name": name,
            "condition_ref": condition_ref,
            "story_ref": "S01",
            "status": "failed",
            "duration_s": 1.0,
            "verification": {
                "test_name": name,
                "status": status,
                "label": label,
                "checked": checked,
                "reason": "",
            },
        },
        "page": {"url": "https://example.test/products"},
        "steps": [
            {
                "step": 1,
                "type": "assertion",
                "label": "assertion",
                "result": {
                    "status": "failed",
                    "error": "assertion failed",
                    "failure_note": "the check failed",
                },
            }
        ],
    }


def _refreshed_package(tmp_path: Path) -> Path:
    from src.generated_conftest import install_into

    package = tmp_path / "package"
    evidence = package / "evidence"
    evidence.mkdir(parents=True)
    (package / "test_tc01.py").write_text(_TEST_FILE, encoding="utf-8")
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "package",
                "created_at": "2026-12-16T10:00:00",
                "source_story": "buy a product",
                "starting_url": "https://example.test/products",
                "additional_urls": [],
                "provider": "openai-local",
                "model": "m",
                "generated_test_files": ["test_tc01.py"],
                "page_object_files": [],
                "scrape_manifest_path": "scrape_manifest.json",
                "reports": [],
                "evidence_paths": [],
                "run_results_count": 0,
                "last_run_at": "",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (evidence / "test_tc01_01_element_fails.evidence.json").write_text(
        json.dumps(
            _failed_sidecar(
                "test_tc01_01_element_fails", "TC01.01", "verified_by_element", "verified by element", "'#submit'"
            )
        ),
        encoding="utf-8",
    )
    (evidence / "test_tc01_02_arrival_fails.evidence.json").write_text(
        json.dumps(
            _failed_sidecar(
                "test_tc01_02_arrival_fails",
                "TC01.02",
                "verified_by_page_arrival",
                "verified by page arrival",
                "'https://example.test/success'",
            )
        ),
        encoding="utf-8",
    )
    install_into(package)
    return package


def _section(markdown: str, index: int) -> str:
    start = markdown.index(f"### {index}.")
    next_marker = f"### {index + 1}."
    end = markdown.index(next_marker) if next_marker in markdown else len(markdown)
    return markdown[start:end]


def test_refreshed_failed_rows_name_the_real_check_kind_and_not_verified(tmp_path: Path) -> None:
    from src.package_report import refresh_package_after_run

    package = _refreshed_package(tmp_path)
    results = [
        {
            "name": "test_tc01_01_element_fails",
            "status": "failed",
            "duration": 1.0,
            "error_message": "element missing",
            "file_path": "test_tc01.py",
        },
        {
            "name": "test_tc01_02_arrival_fails",
            "status": "failed",
            "duration": 1.0,
            "error_message": "page not reached",
            "file_path": "test_tc01.py",
        },
    ]
    written = refresh_package_after_run(package, results, wall_duration_s=2.0, count_run=False)
    assert written["written"] is True
    markdown = (package / "report_local.md").read_text(encoding="utf-8")

    element_block = _section(markdown, 1)
    assert "Intended check:" in element_block
    assert "element check" in element_block
    assert "not verified" in element_block
    assert "was not proven" in element_block
    assert "failed - not verified check" not in element_block
    assert "verified by element" not in element_block

    page_block = _section(markdown, 2)
    assert "Intended check:" in page_block
    assert "page-arrival check" in page_block
    assert "not verified" in page_block
    assert "was not proven" in page_block
    assert "failed - not verified check" not in page_block
    assert "verified by page arrival" not in page_block

    # The JSON label stays truthful (failed - not verified), not the generation badge.
    payload = json.loads((package / "report_local.json").read_text(encoding="utf-8"))
    for row in payload["coverage"]:
        assert row["verification"]["label"] == "failed - not verified"
        assert row["verdict"]["label"] == "failed - not verified"
