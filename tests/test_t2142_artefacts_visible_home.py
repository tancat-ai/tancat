"""t-2142: state stays in the data folder, user artefacts default to Documents/TanCat."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from src import paths as paths_mod
from src.paths import artefacts_root, run_paths, run_paths_for_package, state_root, storage_root
from src.pipeline_models import GeneratedPageObject
from src.pipeline_writer import PipelineArtifactWriter
from src.secure_config import data_dir
from src.storage import get_storage, reset_storage

_STORAGE_ENV = (
    "TANCAT_STORAGE_ROOT",
    "AITEST_STORAGE_ROOT",
    "TANCAT_DEV_STORAGE",
    "TANCAT_ARTEFACTS_ROOT",
    "TANCAT_WORKSPACE",
)


@pytest.fixture(autouse=True)
def _clean_singletons() -> Iterator[None]:
    from src.run_result_persistence import _reset_db

    reset_storage()
    _reset_db()
    yield
    reset_storage()
    _reset_db()


def _clear_storage_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _STORAGE_ENV:
        monkeypatch.delenv(name, raising=False)


def _split_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Product default: temp LOCALAPPDATA + temp visible artefacts root."""
    _clear_storage_env(monkeypatch)
    local = tmp_path / "localappdata"
    artefacts = tmp_path / "Documents" / "TanCat"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("TANCAT_ARTEFACTS_ROOT", str(artefacts))
    reset_storage()
    return local, artefacts


def test_artefacts_root_default_uses_the_windows_known_folder_and_honours_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_storage_env(monkeypatch)
    fake_documents = tmp_path / "OneDrive" / "Documents"
    monkeypatch.setattr(paths_mod, "_windows_documents_dir", lambda: fake_documents)
    monkeypatch.setattr(paths_mod, "_is_windows", lambda: True)
    assert artefacts_root() == fake_documents / "TanCat"

    override = tmp_path / "custom-artefacts"
    monkeypatch.setenv("TANCAT_ARTEFACTS_ROOT", str(override))
    assert artefacts_root() == override


def test_artefacts_root_falls_back_to_home_documents_when_known_folder_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_storage_env(monkeypatch)
    monkeypatch.setattr(paths_mod, "_windows_documents_dir", lambda: None)
    monkeypatch.setattr(paths_mod, "_is_windows", lambda: True)
    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(paths_mod.Path, "home", classmethod(lambda cls: home))
    assert artefacts_root() == home / "Documents" / "TanCat"


def test_artefacts_root_non_windows_is_home_tancat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_storage_env(monkeypatch)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(paths_mod, "_is_windows", lambda: False)
    monkeypatch.setattr(paths_mod.Path, "home", classmethod(lambda cls: home))
    assert artefacts_root() == home / "TanCat"


@pytest.mark.parametrize("env_name", ["TANCAT_STORAGE_ROOT", "AITEST_STORAGE_ROOT"])
def test_single_root_env_keeps_everything_under_one_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_name: str
) -> None:
    _clear_storage_env(monkeypatch)
    root = tmp_path / "single-root"
    monkeypatch.setenv(env_name, str(root))
    # A TANCAT_ARTEFACTS_ROOT must not split a single-root test/dev run.
    monkeypatch.setenv("TANCAT_ARTEFACTS_ROOT", str(tmp_path / "ignored"))
    reset_storage()
    storage = get_storage()
    assert storage.root == root
    assert storage.state_root == root
    assert storage.artefacts_root == root
    assert storage.generated_tests_dir() == root / "generated_tests"
    assert storage.evidence_dir() == root / "evidence"
    assert storage.db_path() == root / "evidence" / "run_results.sqlite"
    assert storage.rag_path() == root / "evidence" / "rag_store.db"
    paths = run_paths(kind="generate", slug="single root", create=True)
    assert paths.root == root
    assert paths.state_root == root
    assert paths.run_dir == root / "runs" / paths.run_id
    assert paths.results_db == root / "evidence" / "run_results.sqlite"


def test_dev_storage_env_keeps_the_checkout_as_one_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_storage_env(monkeypatch)
    monkeypatch.setenv("TANCAT_DEV_STORAGE", "1")
    assert storage_root() == artefacts_root()
    assert artefacts_root() == paths_mod.artefacts_root()
    assert (artefacts_root() / "pyproject.toml").is_file()


def test_default_layout_splits_visible_artefacts_from_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local, artefacts = _split_env(tmp_path, monkeypatch)
    state = local / "TanCat"
    assert state_root() == data_dir() == state
    assert storage_root() == state
    storage = get_storage()
    assert storage.root == state
    assert storage.state_root == state
    assert storage.artefacts_root == artefacts
    assert storage.workspace_dir() == artefacts
    assert storage.generated_tests_dir() == artefacts / "generated_tests"
    assert storage.runs_dir() == artefacts / "runs"
    assert storage.evidence_dir() == state / "evidence"
    assert storage.db_path() == state / "evidence" / "run_results.sqlite"
    assert storage.rag_path() == state / "evidence" / "rag_store.db"
    assert (artefacts / "generated_tests").is_dir()
    assert (state / "evidence").is_dir()

    paths = run_paths(kind="generate", slug="login flow", create=True)
    assert paths.root == artefacts
    assert paths.state_root == state
    assert paths.run_dir == artefacts / "runs" / paths.run_id
    assert paths.package_dir == paths.run_dir / "package"
    assert paths.evidence_dir == paths.run_dir / "evidence"
    assert paths.report_dir == paths.run_dir / "report"
    assert paths.log_file == paths.run_dir / "logs" / "run.log"
    assert paths.results_db == state / "evidence" / "run_results.sqlite"
    assert not paths.results_db.exists(), "creating a run must not create the state DB"


def test_named_workspace_splits_under_both_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, artefacts = _split_env(tmp_path, monkeypatch)
    state = tmp_path / "localappdata" / "TanCat"
    monkeypatch.setenv("TANCAT_WORKSPACE", "shop")
    reset_storage()
    storage = get_storage()
    assert storage.workspace == "shop"
    assert storage.workspace_dir() == artefacts / "shop"
    assert storage.state_workspace_dir() == state / "shop"
    assert storage.generated_tests_dir() == artefacts / "shop" / "generated_tests"
    assert storage.db_path() == state / "shop" / "evidence" / "run_results.sqlite"
    paths = run_paths(kind="generate", slug="ws", create=True)
    assert paths.run_dir == artefacts / "shop" / "runs" / paths.run_id
    assert paths.results_db == state / "shop" / "evidence" / "run_results.sqlite"


def test_readers_resolve_both_run_and_legacy_packages_on_the_split_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.evidence_index import EvidenceIndex
    from src.paths import (
        evidence_dir_for_package,
        list_run_package_dirs,
        package_dir_for_test_package,
    )
    from src.pipeline_artifact_manager import find_existing_run_packages
    from src.sqlite_persistence import SQLitePersistence

    _, artefacts = _split_env(tmp_path, monkeypatch)
    state = tmp_path / "localappdata" / "TanCat"
    writer = PipelineArtifactWriter()
    page = GeneratedPageObject(
        class_name="HomePage",
        module_name="home_page",
        file_path="generated_tests/pages/home_page.py",
        url="https://example.com/",
        methods=["goto"],
        module_source="from playwright.sync_api import Page\n\nclass HomePage:\n    pass\n",
    )
    run_result = type(
        "RunResult",
        (),
        {
            "skeleton_code": "def test_home(page):\n    pass",
            "final_code": "from playwright.sync_api import Page\n\ndef test_home(page: Page) -> None:\n    assert page\n",
            "generated_page_objects": [page],
            "scraped_page_records": [],
            "page_requirements": [],
            "journeys": [],
            "unresolved_placeholders": [],
            "test_resolution_counts": [],
            "selector_reuses": [],
            "test_verification_verdicts": [],
            "pom_mode": True,
        },
    )()
    artifact = writer.write_run_artifacts(run_result=run_result, story_text="home", base_url="https://example.com/")
    package_dir = Path(artifact.test_file_path).parent
    assert artifact.run_dir.startswith(str(artefacts / "runs"))
    assert package_dir == artefacts / "runs" / artifact.run_id / "package"
    run = run_paths_for_package(package_dir)
    assert run is not None
    assert run.root == artefacts
    assert run.state_root == state
    assert run.results_db == state / "evidence" / "run_results.sqlite"
    assert evidence_dir_for_package(package_dir) == package_dir.parent / "evidence"
    assert list_run_package_dirs(artefacts) == [package_dir]
    assert [root for _manifest, root in find_existing_run_packages(artefacts)] == [package_dir]
    assert package_dir_for_test_package(artifact.run_id) == package_dir

    sidecar = package_dir.parent / "evidence" / "test_home.evidence.json"
    sidecar.write_text(json.dumps({"test": {"name": "test_home"}}), encoding="utf-8")
    legacy = artefacts / "generated_tests" / "test_legacy"
    (legacy / "evidence").mkdir(parents=True)
    (legacy / "evidence" / "legacy.evidence.json").write_text(
        json.dumps({"test": {"name": "test_legacy"}}), encoding="utf-8"
    )
    assert evidence_dir_for_package(legacy) == legacy / "evidence"
    assert package_dir_for_test_package("test_legacy") == legacy

    index = EvidenceIndex(SQLitePersistence(db_path=state / "index.sqlite"))
    assert index.build_or_refresh(force=True) == 2
    assert SQLitePersistence().db_path == state / "evidence" / "run_results.sqlite"


def test_old_runs_in_the_state_folder_are_left_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, artefacts = _split_env(tmp_path, monkeypatch)
    state = tmp_path / "localappdata" / "TanCat"
    old_run = state / "runs" / "20250101-old" / "package"
    old_run.mkdir(parents=True)
    marker = old_run / "keep.txt"
    marker.write_text("old", encoding="utf-8")
    new_paths = run_paths(kind="generate", slug="new", create=True)
    assert new_paths.root == artefacts
    assert marker.read_text(encoding="utf-8") == "old"
    assert old_run not in new_paths.run_dir.parents


def test_user_docs_describe_the_state_and_visible_artefacts_split() -> None:
    root = Path(__file__).resolve().parent.parent
    install = (root / "docs" / "user" / "getting-started" / "install.md").read_text(encoding="utf-8")
    evidence = (root / "docs" / "user" / "guides" / "evidence.md").read_text(encoding="utf-8")
    pipeline = (root / "docs" / "user" / "guides" / "pipeline.md").read_text(encoding="utf-8")
    landing = (root / "landing" / "install.html").read_text(encoding="utf-8")
    for text in (install, evidence, pipeline, landing):
        assert "Documents\\TanCat" in text
        assert "%LOCALAPPDATA%\\TanCat" in text
    admin = (root / "docs" / "user" / "reference" / "administrator-setup.md").read_text(encoding="utf-8")
    assert "TANCAT_ARTEFACTS_ROOT" in admin
    assert "TANCAT_STORAGE_ROOT" in admin
    assert "TANCAT_ARTEFACTS_ROOT" not in install, "install duplicates the Administrator setup variable table"
    assert "administrator-setup.md" in install
    assert "TANCAT_ARTEFACTS_ROOT" in evidence
    assert "not moved" in evidence or "left untouched" in install


def test_explicit_active_init_storage_beats_a_single_root_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.storage import get_storage, init_storage

    _clear_storage_env(monkeypatch)
    env_root = tmp_path / "env-root"
    active_root = tmp_path / "active-root"
    monkeypatch.setenv("TANCAT_STORAGE_ROOT", str(env_root))
    reset_storage()
    init_storage(root=active_root, workspace="default")
    storage = get_storage()
    assert storage.state_root == active_root
    assert storage.artefacts_root == active_root
    assert state_root() == active_root
    assert artefacts_root() == active_root
    paths = run_paths(kind="generate", slug="p", create=True)
    assert paths.root == active_root
    assert paths.state_root == active_root
    assert paths.results_db == active_root / "evidence" / "run_results.sqlite"


def test_rootless_reinit_after_explicit_root_keeps_the_explicit_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.storage import get_storage, init_storage, reset_storage

    _clear_storage_env(monkeypatch)
    active_root = tmp_path / "active-root"
    monkeypatch.setenv("TANCAT_STORAGE_ROOT", str(tmp_path / "env-root"))
    reset_storage()
    init_storage(root=active_root, workspace="default")
    init_storage(workspace="shop")
    storage = get_storage()
    assert storage.workspace == "shop"
    assert storage.state_root == active_root
    assert storage.artefacts_root == active_root
    assert state_root() == active_root
    assert artefacts_root() == active_root
    paths = run_paths(kind="generate", slug="shop", create=True)
    assert paths.root == active_root
    assert paths.state_root == active_root
    assert paths.run_dir == active_root / "shop" / "runs" / paths.run_id
    assert paths.results_db == active_root / "shop" / "evidence" / "run_results.sqlite"


def test_explicit_run_paths_state_root_is_persisted_for_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.paths import evidence_dir_for_package

    _clear_storage_env(monkeypatch)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    reset_storage()
    art = tmp_path / "explicit-art"
    state = tmp_path / "explicit-state"
    paths = run_paths(kind="generate", slug="explicit", root=None, artefacts_root=art, state_root=state, create=True)
    assert paths.root == art
    assert paths.state_root == state
    record = json.loads(paths.run_json.read_text(encoding="utf-8"))
    assert record["state_root"] == str(state)
    again = run_paths_for_package(paths.package_dir)
    assert again is not None
    assert again.root == art
    assert again.state_root == state
    assert again.results_db == state / "evidence" / "run_results.sqlite"
    assert evidence_dir_for_package(paths.package_dir) == paths.evidence_dir


def test_test_generator_and_cli_orchestrator_default_to_the_artefacts_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.cli.test_case_orchestrator import TestCaseOrchestrator
    from src.test_generator import TestGenerator

    _, artefacts = _split_env(tmp_path, monkeypatch)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    generator = TestGenerator(client=object())  # type: ignore[arg-type]
    assert Path(generator.output_dir) == artefacts / "generated_tests"
    assert not (cwd / "generated_tests").exists()
    orchestrator = TestCaseOrchestrator()
    assert orchestrator._resolve_output_dir(None) == str(artefacts / "generated_tests")
    orchestrator._generate_test_files([], output_dir=None)
    assert not (cwd / "generated_tests").exists()


def test_nested_action_workspace_resolves_to_the_real_root_and_evidence_sibling(tmp_path: Path) -> None:
    """The CI action's nested workspace (.ai-test-workspace/<gate>) resolves evidence correctly (j-0619).

    run_paths_for_package used to assume the recorded workspace was one path
    component.  A nested workspace doubled the prefix in the resolver, so the
    action's sidecars landed in .ai-test-workspace/.ai-test-workspace/... and
    the copied run's evidence/ sibling was empty.
    """
    from src.paths import evidence_dir_for_package

    nested = ".ai-test-workspace/parity-gate-20270101T230242Z"
    paths = run_paths(run_id="nested-run", kind="generate", root=tmp_path, workspace=nested, create=True)
    paths.record(kind="generate")
    assert paths.package_dir == tmp_path / nested / "runs" / "nested-run" / "package"
    assert paths.evidence_dir == tmp_path / nested / "runs" / "nested-run" / "evidence"

    resolved = run_paths_for_package(paths.package_dir)
    assert resolved is not None
    assert resolved.root == paths.root
    assert resolved.workspace == nested
    assert resolved.evidence_dir == paths.evidence_dir
    assert evidence_dir_for_package(paths.package_dir) == paths.evidence_dir
    assert not (tmp_path / ".ai-test-workspace" / ".ai-test-workspace").exists()
