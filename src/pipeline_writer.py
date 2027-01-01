"""Write intelligent-pipeline outputs as a structured artifact package."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.code_validator import validate_generated_test_code, validate_python_syntax
from src.file_utils import slugify
from src.generated_conftest import install_into
from src.paths import RunPaths
from src.pipeline_artifact_manager import PackageManifest, save_package_manifest
from src.pipeline_models import ManifestRecord, PipelineArtifactSet

if TYPE_CHECKING:
    from src.orchestrator import PipelineRunResult

logger = logging.getLogger(__name__)


class PipelineArtifactWriter:
    """Persist final code, page objects, and a manifest as one package."""

    def __init__(self, output_dir: str | Path | None = None) -> None:
        """Persist one generated package under *output_dir*.

        ``None`` (the default) resolves through the AI-029 storage layer
        (``get_storage().generated_tests_dir()``), so workspace isolation
        actually holds — previously the hardcoded ``"generated_tests"``
        default silently ignored named workspaces (the UI path called this
        with no arguments, so per-workspace runs landed in the repo root).
        Explicit callers (CLI, debug scripts) keep passing ``output_dir``.
        """
        #: j-0430: when no output_dir is named the writer owns one RUN - run_paths() decides the
        #: folder, and the package, its evidence, its report and run.json share one run id.
        self._run_paths: RunPaths | None = None
        if output_dir is None:
            from src.paths import run_paths as _run_paths

            self._run_paths = _run_paths(kind="generate", create=True)
            self.output_dir = self._run_paths.package_dir
        else:
            self.output_dir = Path(output_dir)

    def write_run_artifacts(
        self,
        *,
        run_result: PipelineRunResult,
        story_text: str,
        base_url: str = "",
        provider: str = "",
        model: str = "",
        additional_urls: list[str] | None = None,
    ) -> PipelineArtifactSet:
        """Write one structured artifact package for a pipeline run.

        Args:
            run_result: Pipeline run output from orchestrator.
            story_text: Original user story / requirements text.
            base_url: Starting URL the pipeline was run against.
            provider: LLM provider used (e.g. "ollama", "lm-studio").
            model: LLM model name used (e.g. "qwen3.5:35b").
            additional_urls: Extra URLs beyond the base_url.
        """
        validation_error = validate_python_syntax(run_result.final_code)
        if validation_error:
            raise ValueError(f"Generated code failed syntax validation: {validation_error}")
        generated_code_error = validate_generated_test_code(run_result.final_code)
        if generated_code_error:
            raise ValueError(f"Generated code failed validation: {generated_code_error}")

        # t-1769 (d-0251, d-0256): a generated package is self-contained. The evidence fixture and
        if self._run_paths is not None:
            self._run_paths.record(
                story=str(story_text or "")[:4000],
                url=base_url or "",
                provider=provider or "",
                model=model or "",
            )
            self.output_dir = self._run_paths.package_dir
        # j-0430: inside a run the package folder IS runs/<id>/package - not another
        # test_<ts>_<slug> level below it.
        package_dir = (
            self._run_paths.package_dir if self._run_paths is not None else self._build_package_dir(story_text)
        )
        package_dir.mkdir(parents=True, exist_ok=True)
        # t-1881 (d-0300), t-1884: one copy, in the package only, beside its test file. pytest
        # walks up from the test file and finds the nearest conftest, so this copy also serves a
        # run started at the storage root; the shared copy at the storage root is not written.
        installed = install_into(package_dir)
        if installed != "written":
            logger.info("conftest.py in %s: %s", package_dir, installed)
        pom_mode = getattr(run_result, "pom_mode", False)
        unique_page_objects = self._emitted_page_objects(run_result)
        pages_dir = package_dir / "pages"
        # docs/parity.md Axis 1: POM packages carry pages/; flat packages stay one test file.
        # Even if a caller passes page objects, a non-POM run must not ship them (j-0619).
        if pom_mode:
            pages_dir.mkdir(parents=True, exist_ok=True)
            (pages_dir / "__init__.py").write_text("", encoding="utf-8")
        page_object_paths: list[str] = []
        for page_object in unique_page_objects:
            page_object_path = pages_dir / Path(page_object.file_path).name
            page_object_path.write_text(page_object.module_source, encoding="utf-8")
            page_object_paths.append(str(page_object_path.absolute()))

        test_file_path = package_dir / f"test_{slugify(story_text[:50])}.py"
        package_test_code = self._build_packaged_test_code(
            run_result.final_code,
            generated_page_objects=unique_page_objects,
        )
        test_file_path.write_text(self._build_test_file_content(package_test_code, base_url), encoding="utf-8")

        coverage_summary_path = package_dir / "coverage_summary.json"
        coverage_summary_path.write_text(
            json.dumps(self._build_coverage_summary_dict(run_result), indent=2),
            encoding="utf-8",
        )

        # B-100: the per-test verification strength, written as its own evidence
        # artifact beside the tests. The manifest and coverage summary also
        # carry it so a reader never has to open a second file to find it.
        verification_strength_path = package_dir / "verification_strength.json"
        verification_strength_path.write_text(
            json.dumps(self._build_verification_strength_dict(run_result), indent=2),
            encoding="utf-8",
        )

        records = self._build_manifest_records(run_result)
        manifest_path = package_dir / "scrape_manifest.json"
        manifest_path.write_text(
            json.dumps(
                self._build_manifest_dict(
                    run_result=run_result,
                    base_url=base_url,
                    page_object_paths=[f"pages/{Path(path).name}" for path in page_object_paths],
                    test_file_path=test_file_path.name,
                    coverage_summary_path=coverage_summary_path.name,
                    verification_strength_path=verification_strength_path.name,
                    records=records,
                ),
                indent=2,
            ),
            encoding="utf-8",
        )

        # Persist package manifest (metadata companion to scrape_manifest.json)
        self._save_package_manifest(
            package_dir=package_dir,
            run_result=run_result,
            story_text=story_text,
            base_url=base_url,
            provider=provider,
            model=model,
            additional_urls=additional_urls or [],
            test_file_path=test_file_path,
            page_object_paths=page_object_paths,
        )

        return PipelineArtifactSet(
            run_id=self._run_paths.run_id if self._run_paths is not None else package_dir.name,
            run_dir=str(self._run_paths.run_dir) if self._run_paths is not None else "",
            test_file_path=str(test_file_path.absolute()),
            page_object_paths=page_object_paths,
            manifest_path=str(manifest_path.absolute()),
            pages=run_result.scraped_page_records,
            records=records,
            pom_mode=getattr(run_result, "pom_mode", False),
            verification_strength_path=str(verification_strength_path.absolute()),
        )

    def _save_package_manifest(
        self,
        *,
        package_dir: Path,
        run_result: PipelineRunResult,
        story_text: str,
        base_url: str,
        provider: str,
        model: str,
        additional_urls: list[str],
        test_file_path: Path,
        page_object_paths: list[str],
    ) -> None:
        """Persist a PackageManifest alongside the generated artifacts."""
        # Derive test file names from absolute paths
        test_files = [Path(f).name for f in [str(test_file_path)]]
        po_files = list(dict.fromkeys(Path(f).name for f in page_object_paths))

        run_id_value = self._run_paths.run_id if self._run_paths is not None else ""
        manifest = PackageManifest(
            package_name=run_id_value if package_dir.name == "package" and run_id_value else package_dir.name,
            run_id=run_id_value,
            created_at=datetime.now().isoformat(),
            source_story=story_text,
            starting_url=base_url,
            additional_urls=additional_urls,
            provider=provider,
            model=model,
            generated_test_files=test_files,
            page_object_files=po_files,
            scrape_manifest_path="scrape_manifest.json",
        )
        save_package_manifest(package_root=package_dir, manifest=manifest)
        logger.info("Saved package_manifest.json in %s", package_dir.name)

    def _build_package_dir(self, story_text: str) -> Path:
        """Return a unique directory path for one generated package.

        The timestamp has one-second resolution; the folder is claimed with
        ``mkdir(exist_ok=False)`` and suffixed when a same-second write already
        took the name, so two packages never share or overwrite one folder.
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        story_slug = slugify(story_text[:50]) if story_text else "test"
        base_name = f"test_{timestamp}_{story_slug}"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        counter = 1
        while True:
            name = base_name if counter == 1 else f"{base_name}_{counter}"
            candidate = self.output_dir / name
            try:
                candidate.mkdir()
                return candidate
            except FileExistsError:
                counter += 1

    @staticmethod
    def _build_test_file_content(test_code: str, base_url: str) -> str:
        """Return the final saved test file contents with header."""
        return f'''"""
Auto-generated Playwright test package entrypoint
Generated: {datetime.now().isoformat()}
Base URL:  {base_url or "Not specified"}
"""

{test_code}
'''

    @staticmethod
    def _unique_page_objects(generated_page_objects: list[Any]) -> list[Any]:
        """One page object per module file (d-0298: never list home_page.py twice)."""
        seen: set[str] = set()
        unique: list[Any] = []
        for page_object in generated_page_objects:
            key = Path(str(getattr(page_object, "file_path", "") or "")).name.lower()
            if key in seen:
                continue
            seen.add(key)
            unique.append(page_object)
        return unique

    @staticmethod
    def _emitted_page_objects(run_result: Any) -> list[Any]:
        """Page objects a package emits: POM only, unique, and never in flat mode."""
        if not getattr(run_result, "pom_mode", False):
            return []
        return PipelineArtifactWriter._unique_page_objects(run_result.generated_page_objects)

    def _build_packaged_test_code(
        self,
        test_code: str,
        *,
        generated_page_objects: list[Any],
    ) -> str:
        """Return test code rewritten to import generated page objects from `pages/`."""
        rewritten = test_code
        import_lines: list[str] = []

        for page_object in generated_page_objects:
            class_name = str(page_object.class_name)
            module_name = str(page_object.module_name)
            if f"class {class_name}:" in rewritten:
                rewritten = self._remove_class_definition(rewritten, class_name)
            if class_name in rewritten:
                import_lines.append(f"from pages.{module_name} import {class_name}")

        if not import_lines:
            return rewritten

        unique_imports = "\n".join(dict.fromkeys(import_lines))
        if unique_imports in rewritten:
            return rewritten

        lines = rewritten.splitlines()
        insert_at = 0
        while insert_at < len(lines) and (
            lines[insert_at].startswith("from __future__ import")
            or lines[insert_at].startswith("import ")
            or lines[insert_at].startswith("from ")
            or not lines[insert_at].strip()
        ):
            insert_at += 1
        lines.insert(insert_at, unique_imports)
        return "\n".join(lines)

    @staticmethod
    def _remove_class_definition(code: str, class_name: str) -> str:
        """Remove one top-level class block from generated code."""
        pattern = re.compile(rf"(?ms)^class\s+{re.escape(class_name)}\b.*?(?=^\S|\Z)")
        return re.sub(pattern, "", code).strip() + "\n"

    @staticmethod
    def _build_manifest_records(run_result: PipelineRunResult) -> list[ManifestRecord]:
        """Return manifest records built from unresolved placeholders."""
        records: list[ManifestRecord] = []
        for unresolved in run_result.unresolved_placeholders:
            records.append(
                ManifestRecord(
                    kind="unresolved_placeholder",
                    message=unresolved,
                )
            )
        return records

    def _build_manifest_dict(
        self,
        *,
        run_result: PipelineRunResult,
        base_url: str,
        page_object_paths: list[str],
        test_file_path: str,
        coverage_summary_path: str,
        records: list[ManifestRecord],
        verification_strength_path: str = "",
    ) -> dict[str, Any]:
        """Return the JSON-serializable manifest structure."""
        return {
            "generated_at": datetime.now().isoformat(),
            "base_url": base_url,
            "test_file_path": test_file_path,
            "coverage_summary_path": coverage_summary_path,
            "verification_strength_path": verification_strength_path,
            "run_command": f'pytest "{test_file_path}" -v',
            "pages_scraped": [page.to_dict() for page in run_result.scraped_page_records],
            "page_requirements": [page_requirement.to_dict() for page_requirement in run_result.page_requirements],
            "journeys": [journey.to_dict() for journey in run_result.journeys],
            "page_objects": [
                {
                    "class_name": page_object.class_name,
                    "module_name": page_object.module_name,
                    "file_path": page_path,
                    "url": page_object.url,
                    "methods": page_object.methods,
                }
                for page_object, page_path in zip(
                    self._emitted_page_objects(run_result), page_object_paths, strict=False
                )
            ],
            "records": [record.to_dict() for record in records],
            # B-097: per-test resolved/unresolved counts, so a test that was
            # skipped as a whole still reports the steps that did resolve.
            "test_resolution_counts": [counts.to_dict() for counts in run_result.test_resolution_counts],
            # t-1656: the selectors that ended up answering more than one criterion,
            # beside the per-test counts, with the sentence a report can quote.
            "selector_reuses": [reuse.to_dict() for reuse in run_result.selector_reuses],
            # B-100: what each test provably checked, decided at emit time.
            "test_verification_verdicts": [verdict.to_dict() for verdict in run_result.test_verification_verdicts],
        }

    @staticmethod
    def _placeholder_name(raw: str) -> str:
        """A placeholder's human name, not the raw pytest.skip(...) code line."""
        import re

        text = str(raw or "")
        match = re.search(r"unresolved[^:]*:\s*'([^']+)'", text)
        if not match:
            match = re.search(r"for:\s*'([^']+)'", text)
        if not match:
            match = re.search(r"'([^']+)'", text)
        if match:
            return match.group(1).strip()
        return re.sub(r"^pytest\.skip\(['\"]?|['\"]?\)$", "", text).strip()

    @staticmethod
    def _build_coverage_summary_dict(run_result: PipelineRunResult) -> dict[str, Any]:
        """Return a lightweight package coverage summary."""
        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "journey_count": len(run_result.journeys),
            "page_count": len(run_result.scraped_page_records),
            "page_object_count": len(PipelineArtifactWriter._emitted_page_objects(run_result)),
            "unresolved_placeholder_count": len(run_result.unresolved_placeholders),
            "unresolved_placeholders": [
                PipelineArtifactWriter._placeholder_name(item) for item in run_result.unresolved_placeholders
            ],
            "tests": [journey.test_name for journey in run_result.journeys],
            # B-097: a test skipped as a whole still resolves most of its steps;
            # carry the resolved/unresolved split beside the test list.
            "test_resolution_counts": [counts.to_dict() for counts in run_result.test_resolution_counts],
            # t-1656: reuse is a property of the plan, so the summary carries it
            # beside the same counts, in the words the tester reads.
            "selector_reuses": [reuse.to_dict() for reuse in run_result.selector_reuses],
            # B-100: a passing test must name what it checked, and an unverified
            # criterion must name its reason -- never silence.
            "test_verification_verdicts": [verdict.to_dict() for verdict in run_result.test_verification_verdicts],
        }

    @staticmethod
    def _build_verification_strength_dict(run_result: PipelineRunResult) -> dict[str, Any]:
        """Return the per-test verification strength (B-100).

        ``verified by element`` / ``verified by page arrival`` / ``unverified``
        with a reason. Decided at emit time, where the resolver still knows the
        page each locator resolved against and whether the emitted check is an
        element check or a page arrival -- so a customer can audit a pass from
        the artifact they keep.
        """
        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "scope": "generation-time",
            "verdicts": [verdict.to_dict() for verdict in run_result.test_verification_verdicts],
            # t-1656: written beside the verdicts so the evidence sidecar, which
            # reads this file at run time, can carry the reuse to the report.
            "selector_reuses": [reuse.to_dict() for reuse in run_result.selector_reuses],
        }
