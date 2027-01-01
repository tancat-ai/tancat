"""t-2115 / d-0298: the evidence package must not list the same page object twice."""

from __future__ import annotations

from pathlib import Path

from src.pipeline_artifact_manager import PackageManifest, load_package_manifest, save_package_manifest
from src.pipeline_models import ScrapedPage
from src.pom_helpers import build_page_object_artifacts


def _page(url: str, count: int = 4) -> ScrapedPage:
    elements = [
        {"selector": f"#item-{index}", "text": f"Item {index}", "role": "button", "tag": "button"}
        for index in range(count)
    ]
    return ScrapedPage(url=url, element_count=len(elements), elements=elements)


def test_page_object_artifacts_are_unique_per_module_file() -> None:
    pages = [
        _page("https://www.saucedemo.com/"),
        _page("https://www.saucedemo.com/"),
        _page("https://automationexercise.com/#google_vignette"),
        _page("https://automationexercise.com/products"),
    ]
    generated = build_page_object_artifacts(pages)
    paths = [Path(obj.file_path).name for obj in generated]
    assert paths == list(dict.fromkeys(paths)), paths
    assert paths == ["home_page.py", "products_page.py"]


def test_saved_package_manifest_never_lists_a_page_object_file_twice(tmp_path: Path) -> None:
    manifest = PackageManifest(
        package_name="pkg",
        page_object_files=["home_page.py", "home_page.py", "cart_page.py", "home_page.py"],
    )
    save_package_manifest(tmp_path, manifest)
    loaded = load_package_manifest(tmp_path / "package_manifest.json")
    assert loaded is not None
    assert loaded.page_object_files == ["home_page.py", "cart_page.py"]


def test_writer_dedupes_duplicate_page_object_files_in_both_manifests(tmp_path: Path) -> None:
    import json

    from src.orchestrator import PipelineRunResult
    from src.pipeline_models import GeneratedPageObject
    from src.pipeline_writer import PipelineArtifactWriter

    page = GeneratedPageObject(
        class_name="HomePage",
        module_name="home_page",
        file_path="generated_tests/pages/home_page.py",
        url="https://example.com/",
        methods=["goto"],
        module_source="from playwright.sync_api import Page\n\nclass HomePage:\n    pass\n",
    )
    run_result = PipelineRunResult(
        skeleton_code="def test_home(page):\n    pass",
        final_code="from playwright.sync_api import Page\n\ndef test_home(page: Page) -> None:\n    assert page\n",
        generated_page_objects=[page, page],
        pom_mode=True,
    )
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    artifact_set = writer.write_run_artifacts(
        run_result=run_result,
        story_text="home",
        base_url="https://example.com/",
    )
    package_dir = Path(artifact_set.test_file_path).parent
    package_manifest = json.loads((package_dir / "package_manifest.json").read_text(encoding="utf-8"))
    scrape_manifest = json.loads((package_dir / "scrape_manifest.json").read_text(encoding="utf-8"))
    coverage = json.loads((package_dir / "coverage_summary.json").read_text(encoding="utf-8"))
    assert package_manifest["page_object_files"] == ["home_page.py"]
    assert [po["file_path"] for po in scrape_manifest["page_objects"]] == ["pages/home_page.py"]
    assert len(artifact_set.page_object_paths) == 1
    assert coverage["page_object_count"] == 1
