"""Run & Fix suite identity: package, run id, date, test count and path.

The page used to show only ``Current suite: <folder>`` (for a run package that was
``package``, or an opaque folder name). These tests pin the readable identity line
and the collapsed details expander.
"""

from __future__ import annotations

import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from src.ui.ui_results import build_suite_identity


def _write_package(
    package: Path,
    *,
    manifest: dict[str, object] | None = None,
    test_source: str = "def test_one():\n    assert True\n",
) -> Path:
    package.mkdir(parents=True, exist_ok=True)
    if manifest is not None:
        (package / "package_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (package / "test_demo.py").write_text(test_source, encoding="utf-8")
    return package


def test_identity_reads_manifest_and_counts_test_functions(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path / "generated_tests" / "double.package",
        manifest={
            "package_name": "double.package",
            "run_id": "20261223-140200-generate",
            "created_at": "2026-12-23T14:02:00",
            "generated_test_files": ["test_demo.py"],
        },
        test_source=(
            "def test_first():\n    assert True\n\n"
            "def test_second():\n    assert True\n\n"
            "def test_third():\n    assert True\n"
        ),
    )

    identity = build_suite_identity(str(package))

    assert identity is not None
    assert identity.package_name == "double.package"
    assert identity.run_id == "20261223-140200-generate"
    assert identity.date_text == "23 Dec 2026"
    assert identity.test_count == 3
    assert identity.full_path == str(package.resolve())
    assert "double.package" in identity.short_path


def test_run_record_supplies_id_and_date_and_test_file_resolves_package(tmp_path: Path) -> None:
    run_id = "20261221-133939-generate"
    package = _write_package(
        tmp_path / "runs" / run_id / "package",
        manifest={"package_name": "", "generated_test_files": ["test_demo.py"]},
        test_source="def test_only():\n    assert True\n",
    )
    (package.parent / "run.json").write_text(
        json.dumps({"run_id": run_id, "created_at": "2026-12-21T13:39:39+00:00"}),
        encoding="utf-8",
    )

    identity = build_suite_identity(str(package / "test_demo.py"))

    assert identity is not None
    assert identity.package_name == run_id
    assert identity.run_id == run_id
    assert identity.date_text == "21 Dec 2026"
    assert identity.test_count == 1
    assert identity.full_path == str(package.resolve())


def test_date_falls_back_to_run_id_and_counts_files_without_a_manifest(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path / "generated_tests" / "legacy.package",
        manifest={"package_name": "legacy.package", "run_id": "20261223-140200-generate"},
        test_source="def test_a():\n    assert True\n\ndef test_b():\n    assert True\n",
    )
    identity = build_suite_identity(str(package))

    assert identity is not None
    assert identity.date_text == "23 Dec 2026"
    assert identity.test_count == 2

    no_manifest = _write_package(
        tmp_path / "generated_tests" / "older.package",
        test_source="def test_a():\n    assert True\n",
    )
    older = build_suite_identity(str(no_manifest))
    assert older is not None
    assert older.package_name == "older.package"
    assert older.run_id == ""
    assert older.date_text == ""
    assert older.test_count == 1


def _render_identity() -> None:  # pragma: no cover - executed by AppTest
    import streamlit as st

    from src.ui.ui_results import render_suite_identity

    render_suite_identity(st.session_state["test_suite_path"])


def test_render_shows_one_readable_line_and_a_collapsed_details_expander(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path / "generated_tests" / "double.package",
        manifest={
            "package_name": "double.package",
            "run_id": "20261223-140200-generate",
            "created_at": "2026-12-23T14:02:00",
            "generated_test_files": ["test_demo.py"],
        },
        test_source="def test_one():\n    assert True\n\ndef test_two():\n    assert True\n",
    )
    at = AppTest.from_function(_render_identity, default_timeout=20)
    at.session_state["test_suite_path"] = str(package)
    at.run(timeout=20)

    assert not at.exception, at.exception
    captions = [c.value for c in at.caption]
    line = next(c for c in captions if c.startswith("Current suite:"))
    assert "double.package" in line
    assert "20261223-140200-generate" not in line
    assert "23 Dec 2026" in line
    assert "2 tests" in line
    assert "generated_tests" not in line
    assert str(package.resolve()) not in line, "the long path belongs in the expander"

    assert [box.label for box in at.expander] == ["Suite details"]
    assert at.expander[0].proto.expanded is False
    assert [code.value for code in at.code] == ["20261223-140200-generate", str(package.resolve())]
    copy = " ".join([c.value for c in at.caption] + [m.value for m in at.markdown] + [t.value for t in at.text])
    assert "Saved Packages" in copy
    assert "Test Generator" in copy
    assert "on **Run & Fix**" not in copy
    assert "above" in copy
