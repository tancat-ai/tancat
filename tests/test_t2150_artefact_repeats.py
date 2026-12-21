"""t-2150 R5: EvidenceTracker reruns leave no orphan screenshots.

Two writes in one evidence root keep only the screenshots the current step list
references, and the sidecar holds one current step list.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image

from src.evidence_tracker import EvidenceTracker


def _png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), (10, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def _fake_page() -> MagicMock:
    page = MagicMock()
    page.url = "https://example.com/cart"
    page.screenshot.return_value = _png_bytes()
    page.evaluate.return_value = {"width": 800, "height": 600}
    page.title.return_value = "Cart"
    return page


def _keep_png(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_encode(data: bytes, image_format: str | None = None) -> tuple[bytes, str]:
        return data, "png"

    monkeypatch.setattr("src.evidence_tracker.encode_evidence_image", fake_encode)


def _image_files(evidence_dir: Path) -> set[str]:
    return {p.name for p in evidence_dir.iterdir() if p.suffix in (".png", ".webp")}


def test_tracker_repeat_removes_old_screenshots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _keep_png(monkeypatch)
    evidence_root = tmp_path / "root"

    first = EvidenceTracker(_fake_page(), "test_repeat", evidence_root=evidence_root)
    first._record_step("navigate", "first run", value="https://example.com/cart", take_screenshot=True)
    first._record_step("click", "old second step", take_screenshot=True)
    first.write("passed")
    assert _image_files(first.evidence_dir) == {
        "test_repeat_0_navigate.png",
        "test_repeat_1_click.png",
    }

    second = EvidenceTracker(_fake_page(), "test_repeat", evidence_root=evidence_root)
    second._record_step("navigate", "second run", value="https://example.com/cart", take_screenshot=True)
    second.write("passed")

    sidecar = json.loads(second.sidecar_path.read_text(encoding="utf-8"))
    referenced = {Path(step["screenshot"]).name for step in sidecar["steps"] if step.get("screenshot")}
    assert _image_files(second.evidence_dir) == referenced
    assert referenced == {"test_repeat_0_navigate.png"}


def test_tracker_repeat_does_not_duplicate_steps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _keep_png(monkeypatch)
    evidence_root = tmp_path / "root"

    for label in ("first run", "second run"):
        tracker = EvidenceTracker(_fake_page(), "test_steps", evidence_root=evidence_root)
        tracker._record_step("navigate", label, value="https://example.com/cart", take_screenshot=True)
        tracker.write("passed")

    sidecar = json.loads(tracker.sidecar_path.read_text(encoding="utf-8"))
    assert len(sidecar["steps"]) == 1
    assert sidecar["steps"][0]["label"] == "second run"
    assert sidecar["run_history"]["total_runs"] == 2
    assert _image_files(tracker.evidence_dir) == {"test_steps_0_navigate.png"}


def test_tracker_repeat_removes_old_timestamped_orphan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _keep_png(monkeypatch)
    evidence_root = tmp_path / "root"
    tracker = EvidenceTracker(_fake_page(), "test_legacy", evidence_root=evidence_root)
    old = tracker.evidence_dir / "test_legacy_0_navigate_1760000000.webp"
    old.write_bytes(b"old")

    tracker._record_step("navigate", "run", value="https://example.com/cart", take_screenshot=True)
    tracker.write("passed")

    assert not old.exists()
    assert _image_files(tracker.evidence_dir) == {"test_legacy_0_navigate.png"}
