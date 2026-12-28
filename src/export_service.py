"""Export generated test packages with EvidenceTracker stripped."""

from __future__ import annotations

import ast
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from .code_postprocessor import strip_evidence_from_pom, strip_evidence_from_test_code
from .pipeline_models import ExportMode

# B-032: AI-012 (2026-06-15) swapped the JSON-dir run history for a single
# SQLite file named ``run_results.sqlite`` (src/sqlite_persistence.py). The
# export service kept copying ``playwright_tests.db`` — a name nothing in the
# repo ever creates — so the run-history copy was a silent no-op. Export
# prefers the current name and falls back to the legacy one for old packages.
_DB_FILENAMES: tuple[str, ...] = ("run_results.sqlite", "playwright_tests.db")


def _is_docstring_statement(stmt: ast.stmt) -> bool:
    """Return True for a bare string-expression statement (docstring)."""
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def _is_stub_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return True when a test function body contains no real test logic.

    A function is a stub when every non-docstring statement is ``pass``,
    ``...`` (Ellipsis), or a bare ``pytest.skip(...)`` call. B-031 found 34 of
    35 exports were exactly this shape (``def test_x(page): pass``) — exports
    run against empty/stub source packages with no guard.
    """
    body = [stmt for stmt in node.body if not _is_docstring_statement(stmt)]
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            func = stmt.value.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "skip"
                and isinstance(func.value, ast.Name)
                and func.value.id == "pytest"
            ):
                continue
        return False
    return True


def _count_stub_functions(source: Path) -> tuple[int, int]:
    """Return ``(stub_test_count, total_test_count)`` across ``test_*.py`` files."""
    stub_count = 0
    total_count = 0
    for test_file in sorted(source.glob("test_*.py")):
        try:
            tree = ast.parse(test_file.read_text(encoding="utf-8"))
        except OSError, SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                total_count += 1
                if _is_stub_function(node):
                    stub_count += 1
    return stub_count, total_count


def _guard_stub_source(source: Path) -> None:
    """Raise ValueError when the source package has nothing runnable to export.

    B-031: guard against stub/empty source packages — without this, exporting
    an empty/stub package silently produces a non-runnable suite (the exact
    failure mode that left 34/35 exports in exported_tests/ as ``pass``
    stubs).
    """
    stub_count, total_count = _count_stub_functions(source)
    if total_count == 0:
        raise ValueError(
            f"Refusing to export '{source.name}': no test functions found in any test_*.py file. "
            "Generate a real package before exporting."
        )
    if stub_count == total_count:
        raise ValueError(
            f"Refusing to export '{source.name}': all {total_count} test function(s) are stubs "
            "(bodies are only `pass` / `...` / `pytest.skip()`). Generate a real package before exporting."
        )


def resolve_source_package_dir(source_package_dir: str | Path) -> Path:
    """Return the package directory for a package directory or a test-file path.

    The UI stores the generated test file path in ``pipeline_saved_path``; export
    works on the package directory that contains it. Accepting either path here
    keeps every caller (UI, CLI, scripts) from repeating the conversion and from
    accidentally globbing ``test_*.py`` inside one file.
    """
    source = Path(source_package_dir)
    if not source.exists():
        raise FileNotFoundError(f"Source package directory does not exist: {source}")
    if source.is_file():
        source = source.parent
    return source


def export_clean_suite(
    *,
    source_package_dir: str | Path,
    export_mode: ExportMode,
    output_base_dir: str = "exported_tests",
    story_slug: str = "",
) -> ExportResult:
    """Export a clean test suite from a generated package.

    Args:
        source_package_dir: Path to the generated_tests package directory or a
            test file inside it.
        export_mode: Either ExportMode.POM or ExportMode.FLAT.
        output_base_dir: Base directory for exported suites.
        story_slug: Slug for the output directory name.

    Returns:
        ExportResult with paths to exported artifacts.
    """
    source = resolve_source_package_dir(source_package_dir)

    # B-031: refuse to export stub/empty source packages.
    _guard_stub_source(source)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = story_slug or "_".join(source.name.split("_")[1:]) if len(source.name.split("_")) > 1 else source.name
    # Guard against same-second collisions (e.g. back-to-back exports in a
    # gate script): never silently overwrite an existing export directory.
    export_dir = Path(output_base_dir) / f"{timestamp}_{slug}"
    counter = 1
    while export_dir.exists():
        export_dir = Path(output_base_dir) / f"{timestamp}_{slug}_{counter}"
        counter += 1
    export_dir.mkdir(parents=True, exist_ok=True)

    test_files_exported: list[str] = []
    page_objects_exported: list[str] = []

    # Process POM classes (POM mode only)
    if export_mode == ExportMode.POM:
        pages_dir = source / "pages"
        if pages_dir.exists():
            export_pages_dir = export_dir / "pages"
            export_pages_dir.mkdir(parents=True, exist_ok=True)
            (export_pages_dir / "__init__.py").write_text("", encoding="utf-8")

            for po_file in sorted(pages_dir.glob("*.py")):
                if po_file.name == "__init__.py":
                    continue
                raw_pom = po_file.read_text(encoding="utf-8")
                clean_pom = strip_evidence_from_pom(raw_pom)
                out_path = export_pages_dir / po_file.name
                out_path.write_text(clean_pom, encoding="utf-8")
                page_objects_exported.append(str(out_path))

    # Process test files
    for test_file in source.glob("test_*.py"):
        raw_test = test_file.read_text(encoding="utf-8")

        if export_mode == ExportMode.POM:
            # POM mode: keep POM imports/instantiations/method calls, strip
            # only the evidence_tracker layer (decorators, calls, param, and
            # the tracker argument in POM instantiations).
            clean_test = strip_evidence_from_test_code(raw_test, preserve_pom_calls=True)
        else:
            # Flat mode: strip all evidence tracker calls and inline the
            # resolved selectors (POM → flat conversion).
            clean_test = strip_evidence_from_test_code(raw_test)

        out_path = export_dir / test_file.name
        out_path.write_text(clean_test, encoding="utf-8")
        test_files_exported.append(str(out_path))

    # Generate clean conftest.py
    _write_clean_conftest(export_dir, export_mode)

    # Copy scrape_manifest.json
    manifest_src = source / "scrape_manifest.json"
    if manifest_src.exists():
        shutil.copy2(str(manifest_src), str(export_dir / "scrape_manifest.json"))

    # Ship only the evidence that belongs to this source package (t-1965,
    # t-2262). A run package keeps its evidence in runs/<id>/evidence and a
    # legacy package in <package>/evidence; copy files from that resolved folder
    # and nowhere else. Do not fall back to the workspace results DB (which can
    # hold history for other runs).
    from src.paths import evidence_dir_for_package

    evidence_dest = export_dir / "evidence"
    evidence_source = evidence_dir_for_package(source)
    if evidence_source.is_dir():
        for item in sorted(evidence_source.rglob("*")):
            if not item.is_file():
                continue
            target = evidence_dest / item.relative_to(evidence_source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(item), str(target))

    # Update package_manifest.json with export info
    _update_package_manifest(source, export_dir, export_mode)

    # Generate README.md
    _generate_export_readme(export_dir, export_mode, source)

    return ExportResult(
        export_dir=str(export_dir),
        test_files=test_files_exported,
        page_objects=page_objects_exported,
        conftest=str(export_dir / "conftest.py"),
        readme=str(export_dir / "README.md"),
    )


class ExportResult:
    """Result of an export operation."""

    def __init__(
        self,
        *,
        export_dir: str,
        test_files: list[str],
        page_objects: list[str],
        conftest: str,
        readme: str,
    ) -> None:
        self.export_dir = export_dir
        self.test_files = test_files
        self.page_objects = page_objects
        self.conftest = conftest
        self.readme = readme

    def summary(self) -> str:
        """Return a human-readable summary of the export."""
        lines = [
            f"Exported to: {self.export_dir}",
            f"  Tests: {len(self.test_files)}",
            f"  Page Objects: {len(self.page_objects)}",
            "  Conftest: 1",
            "  README: 1",
        ]
        return "\n".join(lines)


def _write_clean_conftest(export_dir: Path, export_mode: ExportMode) -> None:
    """Write a clean conftest.py without evidence_tracker fixture."""
    mode_label = "POM" if export_mode == ExportMode.POM else "Flat"
    conftest_content = f'''"""Auto-generated conftest for exported test suite.
Exported: {datetime.now().isoformat()}
Mode: {mode_label}
"""

# Standard Playwright fixtures are provided by pytest-playwright.
# No custom fixtures needed for clean export.
'''
    (export_dir / "conftest.py").write_text(conftest_content, encoding="utf-8")


def _update_package_manifest(source: Path, export_dir: Path, export_mode: ExportMode) -> None:
    """Copy and update package_manifest.json with export metadata."""
    manifest_src = source / "package_manifest.json"
    if not manifest_src.exists():
        return

    try:
        manifest_data: dict[str, Any] = json.loads(manifest_src.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        shutil.copy2(str(manifest_src), str(export_dir / "package_manifest.json"))
        return

    mode_label = "pom" if export_mode == ExportMode.POM else "flat"
    manifest_data["export_mode"] = mode_label
    manifest_data["exported_at"] = datetime.now().isoformat()

    (export_dir / "package_manifest.json").write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")


def _ascii(value: object) -> str:
    """Return a value as ASCII text for the generated README."""
    return str(value or "").encode("ascii", "replace").decode("ascii")


def _exported_evidence_lines(export_dir: Path) -> list[str]:
    """Describe exactly which evidence files were copied into the export."""
    evidence_dir = export_dir / "evidence"
    files = (
        sorted(path.relative_to(export_dir).as_posix() for path in evidence_dir.rglob("*") if path.is_file())
        if evidence_dir.is_dir()
        else []
    )
    if not files:
        return ["- No evidence or screenshots were copied (the source package had no evidence files)."]
    sidecars = [path for path in files if path.endswith(".evidence.json")]
    image_suffixes = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    screenshots = [path for path in files if Path(path).suffix.lower() in image_suffixes]
    databases = [path for path in files if Path(path).name in _DB_FILENAMES]
    other = [path for path in files if path not in sidecars and path not in screenshots and path not in databases]
    lines = [
        "- Copied from the source package under `evidence/`: "
        f"{len(sidecars)} evidence sidecar(s), {len(screenshots)} screenshot(s), "
        f"{len(databases)} run-history database file(s), {len(other)} other file(s)."
    ]
    lines.append("- Copied files: " + ", ".join(f"`{path}`" for path in files))
    return lines


def _generate_export_readme(export_dir: Path, export_mode: ExportMode, source: Path) -> None:
    """Generate an ASCII README describing only files actually in the export."""
    mode_label = "POM" if export_mode == ExportMode.POM else "Flat"

    source_story = ""
    base_url = ""
    provider = ""
    model = ""
    generated_at = "Unknown"

    manifest_path = source / "package_manifest.json"
    if manifest_path.exists():
        try:
            data: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
            source_story = _ascii(data.get("source_story", ""))
            base_url = _ascii(data.get("starting_url", ""))
            provider = _ascii(data.get("provider", ""))
            model = _ascii(data.get("model", ""))
            generated_at = _ascii(data.get("created_at", "Unknown"))
        except json.JSONDecodeError:
            pass

    contents = ["- `test_*.py` - Generated test files"]
    if export_mode == ExportMode.POM and (export_dir / "pages").is_dir():
        contents.append("- `pages/` - Page object modules")
    if (export_dir / "scrape_manifest.json").is_file():
        contents.append("- `scrape_manifest.json` - Original scrape data from the source package")
    if (export_dir / "package_manifest.json").is_file():
        contents.append("- `package_manifest.json` - Package metadata")
    evidence_lines = _exported_evidence_lines(export_dir)
    if (export_dir / "evidence").is_dir() and any(path.is_file() for path in (export_dir / "evidence").rglob("*")):
        contents.append("- `evidence/` - Files copied from the source package (listed below)")

    readme = f"""# Exported Test Suite: {_ascii(export_dir.name)}

**Generated:** {generated_at}
**Exported:** {datetime.now().isoformat()}
**Export Mode:** {mode_label}
**Source Story:** {source_story}
**Base URL:** {base_url}
**LLM Provider:** {provider} / {model}

## Contents
{chr(10).join(contents)}

## Evidence in this export
{chr(10).join(evidence_lines)}

## Running Tests
```bash
pytest test_*.py -v
```

## Notes
- EvidenceTracker dependency has been stripped.
- Tests use standard Playwright locators.
- New runs of these exported tests do not record screenshot evidence or failure diagnostics because the tracker is stripped; the files under `evidence/` are the ones copied from the source package.
"""
    (export_dir / "README.md").write_text(_ascii(readme), encoding="utf-8")
