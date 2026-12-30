"""t-2450 / j-0603: release package hygiene guards.

Pins the three launch package fixes:
- ``tancat run --help`` and the top help state the Pro licence requirement;
- the built wheel carries LICENSE and NOTICE;
- README uses absolute GitHub URLs so sdist and PyPI metadata links work;
- the sdist include list is narrow and excludes dev-only scripts and .gitignore.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RUN_DESCRIPTION = "Headless AI test generation (the same pipeline the UI and menu use). Requires a valid Pro licence."
MARKDOWN_TARGET = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
REFERENCE_TARGET = re.compile(r"^\s*\[[^\]]+\]:\s*(\S+)", re.MULTILINE)


def markdown_targets(text: str) -> list[str]:
    return [*MARKDOWN_TARGET.findall(text), *REFERENCE_TARGET.findall(text)]


def test_run_help_states_pro_requirement_and_top_help_names_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from src.cli import headless
    from src.cli import main as cli_main

    standalone = " ".join(headless.build_parser().format_help().split())
    assert RUN_DESCRIPTION in standalone

    assert cli_main.main(["run", "--help"]) == 0
    product_help = " ".join(capsys.readouterr().out.split())
    assert RUN_DESCRIPTION in product_help

    assert cli_main.main(["--help"]) == 0
    top_help = capsys.readouterr().out
    run_lines = [line.strip() for line in top_help.splitlines() if line.strip().startswith("tancat run ")]
    assert any("(needs a Pro licence)" in line for line in run_lines), run_lines

    assert cli_main.main(["check-llm", "--help"]) == 0
    check_help = " ".join(capsys.readouterr().out.split())
    assert "Check that your model server answers before you generate tests." in check_help
    assert "Pro licence" not in check_help


def test_pyproject_packages_licence_and_notice() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert config["project"]["license-files"] == ["LICENSE", "NOTICE"]


def test_sdist_include_is_narrow_and_excludes_dev_only_scripts() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    sdist = config["tool"]["hatch"]["build"]["targets"]["sdist"]
    include = list(sdist["include"])
    exclude = list(sdist["exclude"])

    assert "/scripts" not in include
    for required in (
        "/scripts/eval/dataset",
        "/scripts/installer",
        "/scripts/maintenance/licence_record.py",
        "/scripts/maintenance/vendor_ocr_models.py",
        "/scripts/rag_ingest.py",
    ):
        assert required in include, f"sdist dropped public script path {required}"
    assert "/scripts/maintenance/make_landing_assets.py" not in include
    assert "/scripts/maintenance/make_landing_assets.py" in exclude

    for dev_only in (
        "/scripts/archive",
        "/scripts/debug",
        "/scripts/eval/captures",
        "/scripts/eval/captures_graph_final",
        "/scripts/eval/captures_graph_v2",
        "/scripts/eval/captures_linear_final",
        "/scripts/eval/captures_linear_regenerated",
        "/scripts/train_27b_qlora.py",
        "/scripts/build_finetune_dataset.py",
        "/scripts/export_27b_gguf.py",
        "/scripts/fake_llm.py",
        "/scripts/mock_server.py",
        "/scripts/serve_mock_site.py",
        "/.gitignore",
    ):
        assert dev_only in exclude, f"sdist exclude is missing {dev_only}"
        assert not any(inc == dev_only or inc.startswith(f"{dev_only}/") for inc in include), (
            f"dev-only path is under an sdist include: {dev_only}"
        )

    assert "custom" in sdist.get("hooks", {})
    assert (ROOT / "hatch_build.py").is_file()


def test_readme_has_only_absolute_markdown_links_and_images() -> None:
    targets = markdown_targets((ROOT / "README.md").read_text(encoding="utf-8"))
    assert targets, "README.md has no markdown links or images"
    relative = [target for target in targets if not re.match(r"^https?://", target)]
    assert relative == [], f"README.md still has relative links or images: {relative}"


def test_every_readme_repo_link_resolves_on_main() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    blob_prefix = "https://github.com/tancat-ai/tancat/blob/main/"
    raw_prefix = "https://raw.githubusercontent.com/tancat-ai/tancat/main/"
    repo_targets: list[str] = []
    for target in markdown_targets(text):
        if target.startswith(blob_prefix):
            repo_targets.append(target.removeprefix(blob_prefix))
        elif target.startswith(raw_prefix):
            repo_targets.append(target.removeprefix(raw_prefix))
    assert repo_targets, "README.md has no absolute repository file links or images"
    missing = [path for path in repo_targets if not (ROOT / path).is_file()]
    assert missing == [], f"README.md links to missing repository files: {missing}"
