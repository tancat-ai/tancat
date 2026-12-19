"""j-0455: the Evidence page tells the truth and its interactive visuals render.

Pins the two defects found by the t-1981 look plus the saved-package sidebar:

- d-0330: a skipped test must show SKIPPED and its skip reason, never PASSED /
  "all steps passed";
- d-0331: the Evidence page must embed the heatmap/overlay HTML in an iframe
  (st.html strips the SVG/script), and sidecar text must be escaped so it
  cannot break out of the generated script or markup;
- the Saved Packages panel must discover packages in the ``runs/<id>/package``
  layout as well as ``generated_tests/<name>``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.evidence_report import generate_annotated_journey, generate_annotated_screenshot
from src.heatmap_utils import generate_suite_heatmap
from src.pipeline_artifact_manager import (
    PackageManifest,
    find_existing_run_packages,
    save_package_manifest,
)
from src.report_builder import json_for_script
from src.ui import ui_evidence, ui_saved_packages

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_EVIDENCE = ROOT / "fixtures" / "evidence_visuals_fresh_run" / "runs" / "20261216-133759-generate" / "evidence"

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
)


def _sidecar(
    *,
    status: str = "passed",
    skip_reason: str = "",
    step_status: str = "passed",
    label: str = "Navigate to https://example.com/",
    locator: str = "",
    suggested_locators: list[dict[str, Any]] | None = None,
    located_click: bool = False,
) -> dict[str, Any]:
    result: dict[str, Any] = {"status": step_status, "run_count": 1}
    if step_status in ("failed", "error"):
        result["error"] = "boom"
        if suggested_locators:
            result["diagnosis"] = {"suggested_locators": suggested_locators}
    test_block: dict[str, Any] = {
        "name": "test_example[chromium]",
        "condition_ref": "TC01.01",
        "story_ref": "S01",
        "status": status,
        "duration_s": 1.0,
    }
    if skip_reason:
        test_block["verification"] = {
            "status": "unverified",
            "label": "unverified",
            "checked": "",
            "reason": skip_reason,
        }
    steps: list[dict[str, Any]] = [
        {
            "step": 1,
            "type": "navigate",
            "label": label,
            "value": "https://example.com/",
            "screenshot": "evidence/shot.png",
            "element": {},
            "url": "https://example.com/",
            "frame_url": "https://example.com/",
            "frame_doc_width": 1280,
            "frame_doc_height": 900,
            "result": result,
        }
    ]
    if located_click:
        steps.append(
            {
                "step": 2,
                "type": "click",
                "label": "Add to cart",
                "locator": "#add",
                "screenshot": "evidence/shot.png",
                "element": {
                    "viewport_pct": {"x": 40.0, "y": 60.0},
                    "doc_width": 1280,
                    "doc_height": 900,
                },
                "url": "https://example.com/",
                "frame_url": "https://example.com/",
                "frame_doc_width": 1280,
                "frame_doc_height": 900,
                "result": {"status": "passed", "run_count": 1},
            }
        )
    return {
        "schema_version": "1.0",
        "test": test_block,
        "page": {"url": "https://example.com/"},
        "steps": steps,
    }


def _write_evidence(tmp_path: Path, sidecar: dict[str, Any], name: str = "test_example") -> tuple[Path, Path]:
    package = tmp_path / "package"
    evidence = package / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / f"{name}.evidence.json").write_text(json.dumps(sidecar), encoding="utf-8")
    (evidence / "shot.png").write_bytes(_PNG)
    return package, evidence / f"{name}.evidence.json"


def test_fixture_skipped_detail_shows_skipped_and_its_reason() -> None:
    """d-0330: TC01.02 is skipped (only its navigate step passed) - not PASSED."""
    sidecar = FIXTURE_EVIDENCE / "test_tc01_02_add_blue_top_to_cart[chromium].evidence.json"
    html = generate_annotated_journey(sidecar_path=sidecar, title="TC01.02")

    assert ">SKIPPED</span>" in html
    assert "Test skipped" in html
    assert "product added to cart" in html
    assert ">PASSED<" not in html
    assert "All steps passed" not in html
    assert "Final page screenshot (all steps passed)" not in html

    text_report = generate_annotated_journey(sidecar_path=sidecar, bug_report_mode=True)
    assert "Status:        skipped" in text_report
    assert "Skip reason:" in text_report
    assert "product added to cart" in text_report
    assert "All steps passed" not in text_report


@pytest.mark.parametrize(
    ("status", "expected_badge", "expect_success_banner"),
    [
        ("passed", "PASSED", True),
        ("failed", "FAILED", False),
        ("error", "FAILED", False),
        ("skipped", "SKIPPED", False),
        ("partial_pass", "PARTIAL PASS", False),
    ],
)
def test_every_test_status_maps_to_the_right_badge_and_banner(
    tmp_path: Path,
    status: str,
    expected_badge: str,
    expect_success_banner: bool,
) -> None:
    """Every top-level status maps to its own badge; only a real pass says all steps passed."""
    reason = "left unverified for the run" if status == "skipped" else ""
    sidecar = _sidecar(status=status, skip_reason=reason)
    _package, sidecar_path = _write_evidence(tmp_path, sidecar)

    html = generate_annotated_journey(sidecar_path=sidecar_path, title="demo")

    assert f">{expected_badge}</span>" in html
    assert ("All steps passed" in html) is expect_success_banner
    if status == "skipped":
        assert "Test skipped" in html
        assert reason in html


def test_failed_step_beats_skipped_status(tmp_path: Path) -> None:
    """d-0304: a skipped sidecar with a failed step reads FAILED, never a clean skip."""
    sidecar = _sidecar(status="skipped", skip_reason="check not reached", step_status="failed")
    _package, sidecar_path = _write_evidence(tmp_path, sidecar)

    html = generate_annotated_journey(sidecar_path=sidecar_path, title="demo")

    assert ">FAILED</span>" in html
    assert ">SKIPPED</span>" not in html
    assert "Test skipped" not in html
    assert "A step failed before the test skipped" in html
    assert "check not reached" in html
    assert "All steps passed" not in html


def test_sidecar_text_cannot_break_out_of_the_generated_script(tmp_path: Path) -> None:
    """Script payloads escape markup so a sidecar label cannot inject a script."""
    payload = {"a": "</script><script>window.__pwned=1</script>&<>"}
    serialized = json_for_script(payload)
    assert "</script>" not in serialized
    assert "\\u003c/script\\u003e" in serialized
    assert json.loads(serialized) == payload

    hostile = "</script><script>window.__pwned=1</script>"
    sidecar = _sidecar(label=hostile, status="passed")
    package, sidecar_path = _write_evidence(tmp_path, sidecar)

    overlay = generate_annotated_screenshot(sidecar_path=sidecar_path, title="demo")
    heatmap = generate_suite_heatmap(evidence_dir=package / "evidence", page_url="https://example.com/")
    for html in (overlay, heatmap):
        assert "<script>window.__pwned" not in html
        assert "\\u003c/script\\u003e" in html
        # No joined piece of the hostile label survives as raw markup.
        assert "<script>" not in html.replace("<script>\n", "", 1).replace("<script>{script}</script>", "")


def test_suggested_locator_is_not_interpolated_into_inline_javascript(tmp_path: Path) -> None:
    """The copy button reads a data attribute; the locator never becomes JS source."""
    hostile = "'); alert('pwned'); //"
    sidecar = _sidecar(
        status="failed",
        step_status="failed",
        label="pwned element",
        suggested_locators=[{"locator": hostile, "confidence": "high"}],
    )
    _package, sidecar_path = _write_evidence(tmp_path, sidecar)

    html = generate_annotated_journey(sidecar_path=sidecar_path, title="demo")

    assert "navigator.clipboard.writeText(this.dataset.locator)" in html
    assert "navigator.clipboard.writeText('" not in html
    assert "alert('pwned')" not in html
    assert "data-locator=" in html


def test_evidence_page_embeds_interactive_html_in_iframes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """d-0331: overlay and heatmap go through st.iframe so their SVG/script render."""
    package, _sidecar_path = _write_evidence(tmp_path, _sidecar(located_click=True))
    evidence = package / "evidence"
    iframe_calls: list[tuple[str, dict[str, Any]]] = []
    html_calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(ui_evidence.st, "iframe", lambda body, **kw: iframe_calls.append((body, kw)))
    monkeypatch.setattr(ui_evidence.st, "html", lambda body, **kw: html_calls.append((body, kw)))
    monkeypatch.setattr(ui_evidence.st, "caption", lambda *a, **k: None)
    monkeypatch.setattr(ui_evidence.st, "subheader", lambda *a, **k: None)
    monkeypatch.setattr(ui_evidence.st, "info", lambda *a, **k: None)
    monkeypatch.setattr(ui_evidence.st, "error", lambda *a, **k: None)
    monkeypatch.setattr(ui_evidence.st, "selectbox", lambda *a, **k: "https://example.com/")

    viewer = ui_evidence.EvidenceViewer(base_dir=tmp_path)
    viewer._render_annotated_overlay(evidence / "test_example.evidence.json", "test example")
    viewer._render_suite_heatmap(evidence)

    assert html_calls == []
    assert len(iframe_calls) == 2
    overlay_html, overlay_kw = iframe_calls[0]
    heatmap_html, heatmap_kw = iframe_calls[1]
    assert overlay_kw["height"] >= 600 and overlay_kw["alt"].startswith("Annotated overlay")
    assert heatmap_kw["height"] >= 600 and heatmap_kw["alt"].startswith("Suite heatmap")
    # The markup that Streamlit's st.html used to strip must still be present.
    assert 'svg class="ev-svg"' in overlay_html
    assert 'class="ev-timeline"' in overlay_html
    assert "const markers =" in overlay_html
    assert 'svg class="suite-svg"' in heatmap_html
    assert 'class="element-table-body"' in heatmap_html
    assert "const aggregated =" in heatmap_html


def test_saved_packages_panel_finds_the_run_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The sidebar discovers runs/<run-id>/package and keeps its real root path."""
    workspace = tmp_path / "workspace"
    generated = workspace / "generated_tests"
    generated.mkdir(parents=True)
    run_id = "20261216-133759-generate"
    run_package = workspace / "runs" / run_id / "package"
    run_package.mkdir(parents=True)
    manifest = PackageManifest(
        package_name="package",
        created_at="2026-12-16T13:37:59",
        source_story="browse products",
        starting_url="https://example.com/products",
        generated_test_files=["test_example.py"],
        run_results_count=1,
    )
    save_package_manifest(run_package, manifest)
    (run_package / "test_example.py").write_text("def test_example(): pass\n", encoding="utf-8")

    found = find_existing_run_packages(workspace)
    assert len(found) == 1
    found_manifest, found_root = found[0]
    assert found_root == run_package
    assert found_manifest.run_id == run_id

    monkeypatch.setattr(
        ui_saved_packages,
        "get_storage",
        lambda: SimpleNamespace(generated_tests_dir=lambda: generated),
    )
    panel = ui_saved_packages.SavedPackagePanel()
    pairs = panel._discover_packages()
    assert [(m.package_name, root) for m, root in pairs] == [("package", run_package)]
    assert pairs[0][0].run_id == run_id
