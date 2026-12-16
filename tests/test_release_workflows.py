"""Workflow-shape guards for the release path and the CI review fixes (t-0453).

These read the workflow YAML directly — no GitHub, no network. They pin the
decisions the CI review (t-0408) called out, so a later edit cannot silently
undo them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def _load(name: str) -> dict[Any, Any]:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{name} did not parse to a mapping"
    return data


def _triggers(doc: dict[Any, Any]) -> dict[str, Any]:
    # PyYAML parses the bare key ``on:`` as the boolean True (YAML 1.1), so the
    # mapping's keys are Any rather than str.
    triggers = doc.get("on", doc.get(True))
    return triggers if isinstance(triggers, dict) else {}


def test_release_workflow_is_tag_driven_and_gated() -> None:
    doc = _load("release.yml")
    tags = _triggers(doc)["push"]["tags"]
    assert "v*" in tags
    # The moving Action tag must not re-trigger a release when it is re-pointed.
    assert "!v1" in tags
    jobs = doc["jobs"]
    assert jobs["gates"]["uses"] == "./.github/workflows/ci.yml"
    assert jobs["full-self-test"]["uses"] == "./.github/workflows/action-self-test-full.yml"
    for job in ("build", "release", "move-v1"):
        assert job in jobs, f"release.yml is missing the {job} job"
    assert jobs["build"]["needs"] == ["gates", "full-self-test"]
    # j-0313: the GitHub Release now waits for the PyPI publish, so a public
    # release page cannot exist without a published package.
    assert jobs["release"]["needs"] == ["build", "publish"]
    assert "publish" in jobs
    assert jobs["move-v1"]["needs"] == "release"


def test_ci_is_reusable_and_graph_freshness_is_gone() -> None:
    doc = _load("ci.yml")
    assert "workflow_call" in _triggers(doc)
    # graphify-out/ is gitignored, so the job could never see a graph on CI.
    assert "graph-freshness" not in doc["jobs"]


def test_ci_test_job_builds_and_exercises_the_wheel() -> None:
    doc = _load("ci.yml")
    steps = doc["jobs"]["test"]["steps"]
    runs = "\n".join(str(step.get("run", "")) for step in steps)
    assert "uv build" in runs
    assert "tancat --help" in runs


def test_action_selftest_runs_on_prs_with_per_job_permissions() -> None:
    doc = _load("ci-cd-action.yml")
    assert "pull_request" in _triggers(doc)
    core = doc["jobs"]["action-self-test-core"]
    assert "pull_request" in core["if"]
    assert core["permissions"] == {"contents": "read"}
    full = doc["jobs"]["action-self-test-full"]
    # t-0768: the six modes are a reusable workflow now; the caller job has no
    # permissions of its own, and the nightly issue step moved to its own job.
    assert full["uses"] == "./.github/workflows/action-self-test-full.yml"
    issue = doc["jobs"]["nightly-issue-on-failure"]
    assert issue["permissions"] == {"contents": "read", "issues": "write"}
    assert issue["needs"] == ["action-self-test-full"]
    assert issue["if"] == "failure()"


def test_release_requires_the_full_six_mode_self_test() -> None:
    """t-0768: a release must run the full six-mode self-test on the tag and
    depend on it, and the nightly path must keep working."""
    release = _load("release.yml")
    jobs = release["jobs"]
    assert jobs["full-self-test"]["uses"] == "./.github/workflows/action-self-test-full.yml"
    assert "full-self-test" in jobs["build"]["needs"]
    assert "gates" in jobs["build"]["needs"]

    reusable = _load("action-self-test-full.yml")
    assert "workflow_call" in _triggers(reusable)
    assert "action-self-test-full" in reusable["jobs"]

    # Nightly + manual unchanged: ci-cd-action.yml keeps both triggers and
    # calls the same reusable workflow.
    action = _load("ci-cd-action.yml")
    triggers = _triggers(action)
    assert "schedule" in triggers
    assert "workflow_dispatch" in triggers
    caller = action["jobs"]["action-self-test-full"]
    assert caller["uses"] == "./.github/workflows/action-self-test-full.yml"
    assert "schedule" in caller["if"]


def test_mypy_parity_uses_the_merge_base_and_full_history() -> None:
    """t-1924: compare against the merge-base, not the moved base branch tip."""
    doc = _load("ci.yml")
    steps = doc["jobs"]["type-check"]["steps"]
    body = "\n".join(str(step.get("run", "")) for step in steps)
    assert "mypy_changed_files.py" in body
    assert '--base "$BASE" --head HEAD' in body
    assert "github.event.pull_request.base.ref" in body
    checkout = next(step for step in steps if str(step.get("uses", "")).startswith("actions/checkout"))
    assert checkout["with"]["fetch-depth"] == 0


def test_licence_record_autofix_is_guarded_and_never_force_pushes() -> None:
    """The record refreshes itself only on metadata-only PRs, with plain push."""
    doc = _load("licence-record-autofix.yml")
    triggers = _triggers(doc)
    assert "pull_request" in triggers
    assert "pull_request_target" not in triggers
    pr = triggers["pull_request"]
    assert "main" in pr["branches"]
    assert {"opened", "synchronize", "reopened"} <= set(pr["types"])
    assert "uv.lock" in pr["paths"]
    assert "pyproject.toml" in pr["paths"]
    assert doc["permissions"] == {"contents": "read"}
    assert "pull_request_target" not in (WORKFLOWS / "licence-record-autofix.yml").read_text(encoding="utf-8")

    job = doc["jobs"]["refresh-licence-record"]
    assert job["permissions"] == {"contents": "write", "actions": "write"}
    assert job["if"] == "github.event.pull_request.head.repo.full_name == github.repository"
    steps = job["steps"]
    names = [str(step.get("name", "")) for step in steps]
    body = "\n".join(str(step.get("run", "")) for step in steps)

    assert "licence_autofix.py path-guard" in body
    assert "licence_record.py --write" in body
    assert "licence_autofix.py verify-worktree" in body
    assert "git push origin" in body
    assert "--force" not in body
    assert "gh workflow run ci.yml" in body

    guard_index = next(i for i, name in enumerate(names) if "Guard - dependency metadata only" in name)
    generate_index = next(i for i, name in enumerate(names) if "Regenerate the licence record" in name)
    assert guard_index < generate_index, "the path guard must run before the generator"


def test_the_adapt_gate_reports_before_it_asserts() -> None:
    """t-1426: a red nightly must say why in its own log, not just fail.

    The /adapt gate now prints the adaptation summary and every candidate status
    with ``if: always()`` before the stub assertion runs, so the next failure (if
    any) carries a reason instead of "adapted: 0".
    """
    reusable = _load("action-self-test-full.yml")
    steps = reusable["jobs"]["action-self-test-full"]["steps"]
    names = [step.get("name") for step in steps]

    assert "Report the adaptation result" in names, "the nightly has no step that explains an adaptation failure"
    report = next(step for step in steps if step.get("name") == "Report the adaptation result")
    assert report["if"] == "always()", "the report step must run when /adapt fails too"
    body = str(report["run"])
    assert "adaptation summary" in body
    assert "no candidates" in body, "the report does not explain the empty-candidate case"

    # And the stub assertion carries the report in its message.
    stub = next(step for step in steps if step.get("name") == "Assert verified adaptation (stub step)")
    assert "no adaptation was kept" in str(stub["run"])
    assert "candidates" in str(stub["run"])


def test_the_release_notes_job_checks_out_before_it_calls_gh_release() -> None:
    """t-1548 (d-0180): the release-notes job called gh with no repository.

    It downloaded the dist artifact and nothing else, so on v0.1.1
    ``gh release create --generate-notes`` died with "fatal: not a git repository"
    - after PyPI had already published, which left that release with no GitHub
    Release. The checkout must come before the call, and it must fetch the
    history the generated notes are built from. A publish step must not reappear
    here: publishing belongs to the job that already does it.
    """
    steps = _load("release.yml")["jobs"]["release"]["steps"]
    uses = [str(step.get("uses", "")) for step in steps]
    names = [str(step.get("name", "")) for step in steps]

    checkout_index = next(
        (index for index, use in enumerate(uses) if use.startswith("actions/checkout")),
        None,
    )
    assert checkout_index is not None, "the GitHub Release job never checks out the repository"

    gh_index = next(index for index, name in enumerate(names) if "Create the GitHub Release" in name)
    assert checkout_index < gh_index, "the checkout must run before gh release create"

    checkout = steps[checkout_index]
    assert str(checkout.get("uses")) == "actions/checkout@v7", "use the version every other job uses"
    # --generate-notes reads the earlier tags; a shallow clone has neither.
    assert checkout.get("with", {}).get("fetch-depth") == 0, (
        "the release-notes job needs the tags, so the checkout must fetch full history"
    )

    # The call is unchanged, and nothing in this job can publish a second time.
    gh_body = str(steps[gh_index]["run"])
    assert "gh release create" in gh_body
    assert "--generate-notes" in gh_body
    assert "dist/*.whl" in gh_body
    assert not any("pypi" in use.lower() for use in uses), "publishing must stay in the publish job"


def _generate_only_steps() -> list[dict[Any, Any]]:
    reusable = _load("action-self-test-full.yml")
    return reusable["jobs"]["action-self-test-full"]["steps"]


def _contract_script() -> str:
    step = next(s for s in _generate_only_steps() if s.get("name") == "Assert generate-only contract (stub step)")
    return str(step["run"]).split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]


def test_the_action_self_test_reads_the_package_from_the_run_folder() -> None:
    """t-1898 (gate 2): PR 294 moved the package to <workspace>/runs/<run-id>/package.

    The generate-only contract stub, the upload path and the run-existing ``tests``
    input all still named the flat ai-test-workspace/generated_tests/ folder.
    """
    steps = _generate_only_steps()
    assert "generated_tests" not in yaml.safe_dump(steps), "a step still reads the old flat workspace path"

    contract = next(s for s in steps if s.get("name") == "Assert generate-only contract (stub step)")
    assert contract.get("id") == "contract"
    script = _contract_script()
    assert "runs_dir = ws / 'runs'" in script
    assert "*/package" in script
    assert "GITHUB_OUTPUT" in script and "package=" in script

    upload = next(s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact"))
    assert upload["with"]["path"] == "${{ steps.contract.outputs.package }}/"

    run_existing = next(s for s in steps if s.get("id") == "run")
    assert run_existing["with"]["tests"] == "${{ steps.contract.outputs.package }}"


def test_the_generate_only_stub_finds_the_run_package_and_emits_its_path(tmp_path: Path) -> None:
    """Run the workflow's own stub script against a fake workspace.

    It must accept the run-folder layout, emit ``package=`` for the later steps, and
    refuse the old flat folder when it is the only one present.
    """
    script = _contract_script()
    ws = tmp_path / "ai-test-workspace"
    results = ws / "results"
    results.mkdir(parents=True)
    (results / "generate.json").write_text(
        json.dumps({"ok": True, "exit_code": 0, "mode": "generate-only", "test_count": 2, "conditions": 1}) + "\n",
        encoding="utf-8",
    )
    package = ws / "runs" / "20261215-120000-demo" / "package"
    package.mkdir(parents=True)
    (package / "test_demo.py").write_text("def test_demo():\n    pass\n", encoding="utf-8")
    output = tmp_path / "github-output.txt"
    output.write_text("", encoding="utf-8")

    env = dict(os.environ, GITHUB_OUTPUT=str(output))
    ok = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=60, env=env
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "package=ai-test-workspace/runs/20261215-120000-demo/package" in output.read_text(encoding="utf-8")

    # The old flat layout alone is no longer accepted.
    flat = tmp_path / "flat"
    flat_ws = flat / "ai-test-workspace"
    (flat_ws / "results").mkdir(parents=True)
    (flat_ws / "results" / "generate.json").write_text(
        json.dumps({"ok": True, "exit_code": 0, "mode": "generate-only", "test_count": 1, "conditions": 1}) + "\n",
        encoding="utf-8",
    )
    old_pkg = flat_ws / "generated_tests" / "test_old"
    old_pkg.mkdir(parents=True)
    (old_pkg / "test_old.py").write_text("def test_old():\n    pass\n", encoding="utf-8")
    stale = subprocess.run(
        [sys.executable, "-c", script], cwd=flat, capture_output=True, text=True, timeout=60, env=env
    )
    assert stale.returncode != 0, "the stub still accepted the old flat generated_tests/ layout"
