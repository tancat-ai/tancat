"""t-2000 (A12 regression): ``tancat --version`` names the last run's provider/model.

j-0430 moved fresh packages from ``generated_tests/<name>`` to
``runs/<run-id>/package``. ``_last_run_provider_model`` kept scanning only
``generated_tests``, so --version silently fell back to the saved setting for
every fresh run. It now resolves the run layout through ``src.paths`` and keeps
reading legacy packages; with no saved run it still says it is showing the
saved setting.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.pipeline_artifact_manager import PackageManifest, save_package_manifest


@pytest.fixture(autouse=True)
def _reset_storage_after() -> Iterator[None]:
    from src.storage import reset_storage

    yield
    reset_storage()


def _init(root: Path) -> None:
    from src.storage import init_storage, reset_storage

    reset_storage()
    init_storage(root=root, workspace="default")


def _write_manifest(package: Path, *, created_at: str, provider: str, model: str) -> None:
    package.mkdir(parents=True, exist_ok=True)
    (package / "test_example.py").write_text("def test_example():\n    pass\n", encoding="utf-8")
    save_package_manifest(
        package,
        PackageManifest(
            package_name=package.name,
            created_at=created_at,
            provider=provider,
            model=model,
            source_story="a story",
            starting_url="https://example.test",
            generated_test_files=["test_example.py"],
        ),
    )


def test_version_line_reads_the_last_run_from_the_run_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "storage"
    run_id = "20261216-133759-generate"
    run_package = root / "runs" / run_id / "package"
    _write_manifest(run_package, created_at="2026-12-16T13:37:59", provider="openai", model="gpt-4o-mini")
    (root / "runs" / run_id / "run.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")
    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(root))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    _init(root)
    from src.cli.main import _version_info

    text = _version_info()
    assert "Model: OpenAI (cloud), model gpt-4o-mini (the last run)" in text, text
    assert "not checked yet" not in text


def test_version_line_prefers_a_newer_run_over_an_older_legacy_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "storage"
    legacy = root / "generated_tests" / "test_20261210_legacy"
    _write_manifest(legacy, created_at="2026-12-10T09:00:00", provider="legacy-provider", model="legacy-model")
    run_package = root / "runs" / "20261216-133759-generate" / "package"
    _write_manifest(run_package, created_at="2026-12-16T13:37:59", provider="openai", model="gpt-4o-mini")
    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(root))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    _init(root)
    from src.cli.main import _version_info

    text = _version_info()
    assert "Model: OpenAI (cloud), model gpt-4o-mini (the last run)" in text, text
    assert "legacy-provider" not in text


def test_version_line_still_reads_a_legacy_generated_tests_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "storage"
    legacy = root / "generated_tests" / "test_20261212_login"
    _write_manifest(legacy, created_at="2026-12-12T10:00:00", provider="anthropic", model="claude-sonnet")
    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(root))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    _init(root)
    from src.cli.main import _version_info

    text = _version_info()
    assert "Model: anthropic, model claude-sonnet (the last run)" in text, text
    assert "not checked yet" not in text


def test_version_line_with_no_saved_run_says_saved_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "empty"
    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(root))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    _init(root)
    from src.cli.main import _version_info

    text = _version_info()
    assert "Model: not checked yet (OpenAI-Compatible (local), default model llama)" in text, text
    assert "the last run" not in text
    assert "$LLM_PROVIDER" not in text
