"""t-1769 (d-0251, d-0256): a generated package is self-contained.

The wheel ships ``src/`` and ``cli/`` only, so nothing used to write a conftest into a buyer's
package: on a clean machine every generated test errored with ``fixture 'evidence_tracker' not
found``, and - after PR 268 - the package lost its 5 s action and 30 s navigation bounds. The
tracker's bounds travelled with the tracker; the package's did not.

What is held here:

* the template lives in the wheel (``src/generated_conftest.py``), and the repository's own
  ``generated_tests/conftest.py`` imports it, so the two cannot drift;
* a package outside the repository gets a conftest beside it, and its test resolves the fixture with
  no ``PYTHONPATH`` help;
* the writer puts one conftest in the package and none at the storage root (t-1884), so a run
  started at the root or at the package resolves the fixture the same way;
* a second generation leaves an existing conftest alone;
* the page bounds are the numbers the brief names: 5 000 ms per action, 30 000 ms per navigation;
* the wheel built from this branch carries the template (checked in the artefact, not the tree).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, cast

import pytest

from src import generated_conftest
from src.generated_conftest import install_into

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = REPO_ROOT / "src" / "generated_conftest.py"


def _env_without_pythonpath() -> dict[str, str]:
    """A child environment with no PYTHONPATH and none of this suite's pytest state.

    The child must resolve the fixture on its own, and it must not inherit the outer run's
    variables: a nested pytest that sees ``PYTEST_XDIST_WORKER`` or ``PYTEST_CURRENT_TEST``
    behaves as part of this session instead of as a standalone run.
    """
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_CURRENT_TEST"):
        env.pop(name, None)
    for name in [key for key in env if key.startswith("PYTEST_XDIST")]:
        env.pop(name, None)
    return env


def _plan(storage: Path, package: Path, config: Path) -> subprocess.CompletedProcess[str]:
    """Run the package the way a buyer's machine would, and report only the plan.

    Its own config file and rootdir: the child run must not depend on this repository's
    ``pytest.ini`` or on the outer session. ``--setup-plan`` resolves every fixture without running
    a browser, which is exactly what the defect broke.
    """
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--setup-plan",
            "-q",
            "-c",
            str(config),
            "--rootdir",
            str(storage),
            "-p",
            "no:cacheprovider",
            str(package),
        ],
        cwd=str(storage),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
        env=_env_without_pythonpath(),
    )


def test_the_template_is_the_code_the_repository_runs() -> None:
    """One canonical file: the repo's conftest imports the shipped module instead of copying it."""
    repo_conftest = (REPO_ROOT / "generated_tests" / "conftest.py").read_text(encoding="utf-8")

    assert "from src.generated_conftest import *" in repo_conftest, (
        "generated_tests/conftest.py must import the shipped template, or the two drift"
    )
    assert "def evidence_tracker(" not in repo_conftest, (
        "the fixture is defined twice: the shipped module is the only definition"
    )


def test_the_page_bounds_are_five_seconds_and_thirty() -> None:
    """The numbers the brief names, set on the page the fixture hands the test."""
    applied: list[int] = []

    class FakePage:
        def set_default_timeout(self, ms: int) -> None:
            applied.append(ms)

        def set_default_navigation_timeout(self, ms: int) -> None:
            applied.append(ms)

    generated_conftest._bound_every_action(cast("Any", FakePage()))

    assert applied == [5_000, 30_000]
    assert generated_conftest.GENERATED_ACTION_TIMEOUT_MS == 5_000
    assert generated_conftest.GENERATED_NAVIGATION_TIMEOUT_MS == 30_000


def test_a_package_outside_the_repository_resolves_the_fixture(tmp_path: Path) -> None:
    """The failure d-0251: no conftest beside the package, so no ``evidence_tracker`` fixture.

    The negative control is part of the test: without the conftest the same run fails with
    ``fixture 'evidence_tracker' not found``, which is the buyer's error.
    """
    storage = tmp_path / "storage" / "generated_tests"
    package = storage / "test_20261211_demo"
    package.mkdir(parents=True)
    (package / "test_demo.py").write_text(
        "def test_01(evidence_tracker):\n    assert evidence_tracker is not None\n",
        encoding="utf-8",
    )
    config = tmp_path / "child-pytest.ini"
    config.write_text("[pytest]\n", encoding="utf-8")

    before = _plan(storage, package, config)
    assert before.returncode != 0, "the control did not fail, so this test proves nothing"
    assert "fixture 'evidence_tracker' not found" in before.stdout, (
        f"the control failed for another reason:\n{before.stdout[:1200]}"
    )

    assert install_into(storage) == "written"
    assert (storage / "conftest.py").exists()

    after = _plan(storage, package, config)
    assert after.returncode == 0, f"the package still cannot resolve its fixture:\n{after.stdout[:1200]}"
    assert "fixture 'evidence_tracker' not found" not in after.stdout


def test_a_second_generation_leaves_an_existing_conftest_alone(tmp_path: Path) -> None:
    """A buyer's own conftest is not ours to overwrite - and the engine says it kept it."""
    storage = tmp_path / "storage" / "generated_tests"
    storage.mkdir(parents=True)
    mine = storage / "conftest.py"
    mine.write_text("# the buyer's own conftest\n", encoding="utf-8")

    assert install_into(storage) == "kept"
    assert mine.read_text(encoding="utf-8") == "# the buyer's own conftest\n"


def test_the_writer_puts_the_conftest_in_the_package_only(tmp_path: Path) -> None:
    """t-1884: one copy, in the package beside its test file; the storage root gets none.

    pytest walks up from the test file and finds the nearest conftest, so the package
    copy also serves a run started at the storage root.
    """
    from src.orchestrator import PipelineRunResult
    from src.pipeline_writer import PipelineArtifactWriter

    output = tmp_path / "elsewhere" / "generated_tests"
    writer = PipelineArtifactWriter(output_dir=output)
    artifact_set = writer.write_run_artifacts(
        run_result=PipelineRunResult(
            skeleton_code="def test_demo(page, evidence_tracker):\n    assert evidence_tracker is not None\n",
            final_code="def test_demo(page, evidence_tracker):\n    assert evidence_tracker is not None\n",
        ),
        story_text="a visitor opens the products page",
        base_url="https://example.com/",
    )
    package = Path(artifact_set.test_file_path).parent

    assert (package / "conftest.py").is_file(), "no conftest inside the generated package"
    assert not (output / "conftest.py").exists(), "the writer wrote a shared copy at the storage root"
    assert install_into(package) == "kept", "the second run must not overwrite it"

    config = tmp_path / "child-pytest.ini"
    config.write_text("[pytest]\n", encoding="utf-8")
    from_root = _plan(output, package, config)
    assert from_root.returncode == 0, f"a run from the storage root cannot find the fixture:\n{from_root.stdout[:1200]}"
    assert "fixture 'evidence_tracker' not found" not in from_root.stdout


def test_the_built_wheel_contains_the_template(tmp_path: Path) -> None:
    """The source tree is not the product: a wheel built here must carry the template.

    Checks the built artefact, not ``src/``: the defect was that the file existed in the repository
    and not in the wheel, so reading the tree would prove nothing.
    """
    found = shutil.which("uv")
    if not found:
        pytest.skip("uv is not installed here, so no wheel can be built")
    uv = str(found)
    proc = subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"uv build did not run here: {proc.stderr[-400:]}")

    wheels = sorted(tmp_path.glob("*.whl"))
    assert wheels, "uv build produced no wheel"
    with zipfile.ZipFile(wheels[0]) as wheel:
        names = wheel.namelist()
        assert "src/generated_conftest.py" in names, "the wheel does not carry the conftest template"
        shipped = wheel.read("src/generated_conftest.py").decode("utf-8")

    assert "def evidence_tracker(" in shipped
    assert "set_default_timeout" in shipped and "set_default_navigation_timeout" in shipped
    assert "5_000" in shipped and "30_000" in shipped
    # Compared with newlines normalised: this checkout uses CRLF and the wheel keeps the bytes it
    # was given, so a byte comparison here would fail for a reason that is not about the code.
    assert shipped.replace("\r\n", "\n") == TEMPLATE.read_text(encoding="utf-8"), (
        "the wheel's copy is not the file this repository runs"
    )


def test_the_default_workspace_package_carries_its_own_conftest(tmp_path: Path) -> None:
    """d-0300: a package generated into the default workspace has no conftest of its own.

    The CLI's default workspace is ``<root>/ci-workspace/generated_tests`` and the
    writer was reached with no ``output_dir``. The conftest landed in the workspace
    folder only, so the package copied to a buyer's machine (or run from its own
    folder) failed with ``fixture 'evidence_tracker' not found``.
    """
    from src.orchestrator import PipelineRunResult
    from src.pipeline_writer import PipelineArtifactWriter
    from src.storage import init_storage, reset_storage

    storage_root = tmp_path / "repo"
    try:
        init_storage(root=storage_root, workspace="ci-workspace")
        writer = PipelineArtifactWriter()
        artifact_set = writer.write_run_artifacts(
            run_result=PipelineRunResult(
                skeleton_code="def test_demo(page, evidence_tracker):\n    assert evidence_tracker is not None\n",
                final_code="def test_demo(page, evidence_tracker):\n    assert evidence_tracker is not None\n",
            ),
            story_text="a visitor opens the products page",
            base_url="https://example.com/",
        )
    finally:
        reset_storage()

    package = Path(artifact_set.test_file_path).parent
    # j-0430: the default writer owns a run - runs/<run-id>/package under its workspace.
    workspace_root = storage_root / "ci-workspace"
    assert package.name == "package" and package.parent.parent == workspace_root / "runs"
    assert artifact_set.run_id == package.parent.name
    assert (package / "conftest.py").is_file(), (
        "the package in the default workspace has no conftest.py beside its test file"
    )
    assert not (workspace_root / "conftest.py").exists(), (
        "the writer wrote a shared conftest at the default workspace root"
    )

    config = tmp_path / "child-pytest.ini"
    config.write_text("[pytest]\n", encoding="utf-8")

    # A run started at the workspace root finds the package's own conftest by walking up.
    from_root = _plan(workspace_root, package, config)
    assert from_root.returncode == 0, (
        f"a run from the workspace root cannot find the fixture:\n{from_root.stdout[:1200]}"
    )

    # Moved away from the workspace, the package still resolves its fixture.
    moved = tmp_path / "buyer" / "package"
    shutil.copytree(package, moved)
    result = _plan(moved.parent, moved, config)
    assert result.returncode == 0, f"the copied package cannot resolve its fixture:\n{result.stdout[:1200]}"
    assert "evidence_tracker" in result.stdout
    assert "fixture 'evidence_tracker' not found" not in result.stdout


def test_the_eval_custom_output_dir_keeps_one_conftest_beside_its_tests(tmp_path: Path) -> None:
    """t-1884: the eval harness's --test-output path is unaffected.

    Its test files are written directly into test_output_dir and _ensure_conftest
    installs one conftest there, through the same install_into - the same shape as
    a package, nothing at a shared root, so nothing to trim.
    """
    eval_dir = REPO_ROOT / "scripts" / "eval"
    if str(eval_dir) not in sys.path:
        sys.path.insert(0, str(eval_dir))
    from eval_runner import EvalRunner

    out = tmp_path / "custom_out"
    out.mkdir()
    (out / "test_eval-001.py").write_text(
        "def test_x(evidence_tracker):\n    assert evidence_tracker is not None\n", encoding="utf-8"
    )
    runner = EvalRunner(dataset_dir=tmp_path, code_dir=tmp_path, db_path=tmp_path / "db.sqlite", test_output_dir=out)
    runner._ensure_conftest()

    assert (out / "conftest.py").is_file(), "the custom output dir got no conftest"
    assert not (tmp_path / "conftest.py").exists(), "the eval path wrote a second conftest at the parent"
