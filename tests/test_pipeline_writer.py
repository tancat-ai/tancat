"""Tests for structured intelligent-pipeline artifact writing."""

from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from src.orchestrator import PipelineRunResult
from src.pipeline_models import GeneratedPageObject, PageRequirement, ScrapedPage, TestJourney, TestStep
from src.pipeline_run_service import PipelineRunService
from src.pipeline_writer import PipelineArtifactWriter


@pytest.fixture(autouse=True)
def _no_free_tier_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are about the run service, not the tier.

    The suite's licence now comes from its isolated data folder, which holds none - so the
    product is Free and the five-run cap bites a test that runs the service a few times. Before
    the isolation that cap was hidden by this machine's own Pro licence, which is exactly the
    kind of dependence the isolation was meant to remove. Enforcement is off here; the cap has
    its own tests in tests/test_usage_meter.py.
    """
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "0")


def test_write_run_artifacts_creates_package_with_manifest_and_pages(tmp_path: Path) -> None:
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(
        skeleton_code="def test_checkout(page):\n    pass",
        final_code="from playwright.sync_api import Page\n\ndef test_checkout(page: Page):\n    pass",
        pages_to_scrape=["https://example.com/", "https://example.com/cart"],
        scraped_pages={"https://example.com/": [], "https://example.com/cart": []},
        page_requirements=[
            PageRequirement(keyword="home", description="home"),
            PageRequirement(keyword="cart", description="cart"),
        ],
        journeys=[
            TestJourney(
                test_name="test_checkout",
                start_line=1,
                end_line=2,
                page_object_names=["HomePage", "CartPage"],
                steps=[TestStep(line_number=2, raw_line="pass")],
            )
        ],
        scraped_page_records=[
            ScrapedPage(url="https://example.com/", element_count=2, elements=[]),
            ScrapedPage(url="https://example.com/cart", element_count=1, elements=[]),
        ],
        generated_page_objects=[
            GeneratedPageObject(
                class_name="HomePage",
                module_name="home_page",
                file_path="generated_tests/pages/home_page.py",
                url="https://example.com/",
                methods=["goto"],
                module_source='from playwright.sync_api import Page\n\nclass HomePage:\n    URL = "https://example.com/"\n',
            ),
            GeneratedPageObject(
                class_name="CartPage",
                module_name="cart_page",
                file_path="generated_tests/pages/cart_page.py",
                url="https://example.com/cart",
                methods=["goto", "proceed_to_checkout"],
                module_source='from playwright.sync_api import Page\n\nclass CartPage:\n    URL = "https://example.com/cart"\n',
            ),
        ],
        unresolved_placeholders=["pytest.skip(\"Locator for 'checkout button' not found on scraped pages.\")"],
        pom_mode=True,
    )

    artifact_set = writer.write_run_artifacts(
        run_result=run_result,
        story_text="Checkout flow",
        base_url="https://example.com/",
    )

    package_dir = Path(artifact_set.test_file_path).parent
    assert package_dir.exists()
    assert Path(artifact_set.test_file_path).exists()
    assert Path(artifact_set.manifest_path).exists()
    assert (package_dir / "coverage_summary.json").exists()
    assert (package_dir / "pages" / "__init__.py").exists()
    assert len(artifact_set.page_object_paths) == 2
    assert all(Path(path).exists() for path in artifact_set.page_object_paths)

    saved_test = Path(artifact_set.test_file_path).read_text(encoding="utf-8")
    assert "from pages.home_page import HomePage" not in saved_test

    manifest = json.loads(Path(artifact_set.manifest_path).read_text(encoding="utf-8"))
    assert manifest["base_url"] == "https://example.com/"
    assert manifest["run_command"].endswith('" -v')
    assert manifest["coverage_summary_path"].endswith("coverage_summary.json")
    assert manifest["page_requirements"][0]["description"] == "home"
    assert manifest["journeys"][0]["test_name"] == "test_checkout"
    assert manifest["page_objects"][1]["class_name"] == "CartPage"
    assert manifest["records"][0]["kind"] == "unresolved_placeholder"

    coverage_summary = json.loads((package_dir / "coverage_summary.json").read_text(encoding="utf-8"))
    assert coverage_summary["journey_count"] == 1
    assert coverage_summary["page_object_count"] == 2
    assert coverage_summary["unresolved_placeholder_count"] == 1


def test_write_run_artifacts_rejects_invalid_python(tmp_path: Path) -> None:
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(
        skeleton_code="",
        final_code="def broken(",
        pages_to_scrape=[],
        scraped_pages={},
    )

    try:
        writer.write_run_artifacts(run_result=run_result, story_text="Broken flow")
        raise AssertionError("Expected invalid code to raise ValueError")
    except ValueError as exc:
        assert "syntax validation" in str(exc)


def test_write_run_artifacts_rewrites_inline_page_objects_to_package_imports(tmp_path: Path) -> None:
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(
        skeleton_code="",
        final_code="""
from playwright.sync_api import Page

class HomePage:
    def __init__(self, page: Page) -> None:
        self.page = page

def test_checkout(page: Page) -> None:
    home_page = HomePage(page)
    home_page.goto()
""".strip(),
        pages_to_scrape=["https://example.com/"],
        scraped_pages={"https://example.com/": []},
        journeys=[
            TestJourney(
                test_name="test_checkout",
                start_line=1,
                end_line=8,
                page_object_names=["HomePage"],
                steps=[TestStep(line_number=7, raw_line="home_page.goto()")],
            )
        ],
        scraped_page_records=[ScrapedPage(url="https://example.com/", element_count=1, elements=[])],
        generated_page_objects=[
            GeneratedPageObject(
                class_name="HomePage",
                module_name="home_page",
                file_path="generated_tests/pages/home_page.py",
                url="https://example.com/",
                methods=["goto"],
                module_source='from playwright.sync_api import Page\n\nclass HomePage:\n    URL = "https://example.com/"\n',
            )
        ],
        pom_mode=True,
    )

    artifact_set = writer.write_run_artifacts(run_result=run_result, story_text="Checkout flow")
    saved_test = Path(artifact_set.test_file_path).read_text(encoding="utf-8")

    assert "from pages.home_page import HomePage" in saved_test
    assert "class HomePage:" not in saved_test


def test_packaged_pipeline_artifacts_can_be_handed_to_run_service(tmp_path: Path) -> None:
    """Mock end-to-end check: writer output → PipelineRunService."""
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(
        skeleton_code="""
from playwright.sync_api import Page

class HomePage:
    def __init__(self, page: Page) -> None:
        self.page = page

def test_checkout(page: Page) -> None:
    home_page = HomePage(page)
    home_page.goto()
""".strip(),
        final_code="""
from playwright.sync_api import Page

class HomePage:
    def __init__(self, page: Page) -> None:
        self.page = page

def test_checkout(page: Page) -> None:
    home_page = HomePage(page)
    home_page.goto()
""".strip(),
        pages_to_scrape=["https://example.com/"],
        scraped_pages={"https://example.com/": []},
        page_requirements=[PageRequirement(keyword="home", description="home")],
        journeys=[
            TestJourney(
                test_name="test_checkout",
                start_line=1,
                end_line=8,
                page_object_names=["HomePage"],
                steps=[TestStep(line_number=7, raw_line="home_page.goto()")],
            )
        ],
        scraped_page_records=[ScrapedPage(url="https://example.com/", element_count=1, elements=[])],
        generated_page_objects=[
            GeneratedPageObject(
                class_name="HomePage",
                module_name="home_page",
                file_path="generated_tests/pages/home_page.py",
                url="https://example.com/",
                methods=["goto"],
                module_source="""
from playwright.sync_api import Page


class HomePage:
    URL = "https://example.com/"

    def __init__(self, page: Page) -> None:
        self.page = page

    def goto(self) -> None:
        self.page.goto(self.URL)
""".strip(),
            )
        ],
        pom_mode=True,
    )

    artifact_set = writer.write_run_artifacts(run_result=run_result, story_text="Checkout flow")
    saved_test = Path(artifact_set.test_file_path).read_text(encoding="utf-8")

    assert "from pages.home_page import HomePage" in saved_test
    assert "class HomePage:" not in saved_test

    stdout = f"""
{artifact_set.test_file_path}::test_checkout PASSED [100%]
============================== 1 passed in 1.20s ==============================
"""
    with patch("src.pipeline_run_service.subprocess.run") as mock_run:
        mock_run.return_value = CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")
        execution = PipelineRunService().run_saved_test(artifact_set.test_file_path, cwd=str(tmp_path))

    assert execution.command[:3] == ["python", "-m", "pytest"] or execution.command[1:3] == ["-m", "pytest"]
    assert artifact_set.test_file_path in execution.command
    assert execution.run_result.passed == 1


def test_write_run_artifacts_rejects_python_only_regex_in_a_playwright_call(tmp_path: Path) -> None:
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(
        skeleton_code="",
        final_code=(
            "import re\n"
            "from playwright.sync_api import Page\n\n"
            "def test_checkout(page: Page) -> None:\n"
            '    page.get_by_text(re.compile(r"(?i)cart"))\n'
        ),
        pages_to_scrape=[],
        scraped_pages={},
    )

    with pytest.raises(ValueError) as excinfo:
        writer.write_run_artifacts(run_result=run_result, story_text="Checkout flow")

    message = str(excinfo.value)
    assert "Python-only regex syntax" in message
    assert "JavaScript" in message
    assert list(tmp_path.iterdir()) == [], "a rejected package must leave no half-written folder behind"


def test_write_run_artifacts_accepts_a_js_compatible_regex(tmp_path: Path) -> None:
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(
        skeleton_code="",
        final_code=(
            "import re\n"
            "from playwright.sync_api import Page\n\n"
            "def test_checkout(page: Page) -> None:\n"
            '    page.get_by_text(re.compile(r"^Cart$"))\n'
        ),
        pages_to_scrape=[],
        scraped_pages={},
    )

    artifact_set = writer.write_run_artifacts(run_result=run_result, story_text="Checkout flow")

    saved_test = Path(artifact_set.test_file_path).read_text(encoding="utf-8")
    assert 're.compile(r"^Cart$")' in saved_test


def test_write_run_artifacts_rejects_an_async_generated_test(tmp_path: Path) -> None:
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(
        skeleton_code="",
        final_code="async def test_checkout(page):\n    pass\n",
        pages_to_scrape=[],
        scraped_pages={},
    )

    with pytest.raises(ValueError, match="async def"):
        writer.write_run_artifacts(run_result=run_result, story_text="Checkout flow")

    assert list(tmp_path.iterdir()) == []


def test_flat_package_without_page_objects_has_no_pages_dir(tmp_path: Path) -> None:
    """A flat package with no page objects stays one test file, no pages/ (j-0617)."""
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(
        skeleton_code="",
        final_code="from playwright.sync_api import Page\n\ndef test_flat(page: Page):\n    pass\n",
        pages_to_scrape=["https://example.com/"],
        scraped_pages={"https://example.com/": []},
        pom_mode=False,
    )

    artifact_set = writer.write_run_artifacts(run_result=run_result, story_text="Flat flow")
    package_dir = Path(artifact_set.test_file_path).parent

    assert not (package_dir / "pages").exists()
    assert artifact_set.page_object_paths == []


def test_flat_package_with_page_objects_still_has_no_pages_dir(tmp_path: Path) -> None:
    """A flat run must not ship page objects or pages/, even if a caller passes them (j-0619)."""
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    page = GeneratedPageObject(
        class_name="HomePage",
        module_name="home_page",
        file_path="generated_tests/pages/home_page.py",
        url="https://example.com/",
        methods=["goto"],
        module_source='from playwright.sync_api import Page\n\nclass HomePage:\n    URL = "https://example.com/"\n',
    )
    run_result = PipelineRunResult(
        skeleton_code="",
        final_code="from playwright.sync_api import Page\n\ndef test_flat(page: Page):\n    pass\n",
        pages_to_scrape=["https://example.com/"],
        scraped_pages={"https://example.com/": []},
        generated_page_objects=[page],
        pom_mode=False,
    )

    artifact_set = writer.write_run_artifacts(run_result=run_result, story_text="Flat flow")
    package_dir = Path(artifact_set.test_file_path).parent
    manifest = json.loads((package_dir / "package_manifest.json").read_text(encoding="utf-8"))
    scrape_manifest = json.loads((package_dir / "scrape_manifest.json").read_text(encoding="utf-8"))
    coverage = json.loads((package_dir / "coverage_summary.json").read_text(encoding="utf-8"))

    assert not (package_dir / "pages").exists()
    assert artifact_set.page_object_paths == []
    assert manifest["page_object_files"] == []
    assert scrape_manifest["page_objects"] == []
    assert coverage["page_object_count"] == 0
    assert "from pages." not in (package_dir / "test_flat_flow.py").read_text(encoding="utf-8")


def test_pom_package_keeps_pages_dir_even_without_page_objects(tmp_path: Path) -> None:
    """POM keeps the pages/ layout; only flat without page objects drops it."""
    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(
        skeleton_code="",
        final_code="from playwright.sync_api import Page\n\ndef test_pom(page: Page):\n    pass\n",
        pages_to_scrape=["https://example.com/"],
        scraped_pages={"https://example.com/": []},
        pom_mode=True,
    )

    artifact_set = writer.write_run_artifacts(run_result=run_result, story_text="POM flow")
    package_dir = Path(artifact_set.test_file_path).parent

    assert (package_dir / "pages" / "__init__.py").is_file()
