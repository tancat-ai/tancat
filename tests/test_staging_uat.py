"""t-2261: staging UAT workflow, OIDC token exchange, eval args and drift classification.

No live paid model calls: the tests parse the workflow, build the eval command,
exercise the token-free failure path and classify fixture/mock results.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent
_EVAL_DIR = _ROOT / "scripts" / "eval"
if str(_EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(_EVAL_DIR))

import eval_e2e  # noqa: E402
import staging_uat  # noqa: E402

WORKFLOW = _ROOT / ".github" / "workflows" / "staging-uat.yml"
BASELINE_FIXTURE = _ROOT / "fixtures" / "heldout_runs" / "2026-12-24-staging-uat" / "baseline.json"
MODEL = "deepseek-v4.1-flash"
MODEL_URL = "https://opencode.ai/inference/go/openai/v1"


def _workflow() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _triggers(doc: dict[Any, Any]) -> dict[str, Any]:
    triggers = doc.get("on", doc.get(True))
    assert isinstance(triggers, dict)
    return triggers


def _story(
    story_id: str = "eval-007",
    *,
    matched: int = 2,
    placeholders: int = 2,
    conditions_total: int = 2,
    conditions_covered: int = 2,
    tests_generated: int = 2,
    tests_executed: int = 2,
    tests_passed: int = 2,
    tests_failed: int = 0,
    tests_skipped: int = 0,
    tests_errors: int = 0,
    false_positives: int = 0,
    e2e_status: str = "ok",
    e2e_error: str = "",
) -> dict[str, Any]:
    return {
        "story_id": story_id,
        "site": "banking_mock",
        "total_criteria": conditions_total,
        "resolutions": [
            {"matched": index < matched, "action": "CLICK", "description": f"d{index}"} for index in range(placeholders)
        ],
        "conditions_total": conditions_total,
        "conditions_covered": conditions_covered,
        "tests_generated": tests_generated,
        "tests_executed": tests_executed,
        "tests_passed": tests_passed,
        "tests_failed": tests_failed,
        "tests_skipped": tests_skipped,
        "tests_errors": tests_errors,
        "tests_false_positive": false_positives,
        "e2e_status": e2e_status,
        "e2e_error": e2e_error,
    }


def _write_run(
    root: Path,
    stories: list[dict[str, Any]],
    *,
    name: str = "run",
    model: str = MODEL,
    model_url: str = MODEL_URL,
    provider: str = "opencode-go",
    commit: str = "abc1234",
    dataset_key: str = "9:dummy",
    dataset_size: int = 114,
) -> Path:
    run_dir = root / name
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "results.json").write_text(json.dumps({"stories": stories}), encoding="utf-8")
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "mode": "e2e",
                "provider": provider,
                "model": model,
                "model_url": model_url,
                "git_commit": commit,
                "dataset_key": dataset_key,
                "dataset_size": dataset_size,
            }
        ),
        encoding="utf-8",
    )
    return run_dir


def _recorded_baseline(tmp_path: Path, stories: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    run_dir = _write_run(tmp_path, stories or [_story()], name="baseline-run")
    return staging_uat.record_baseline(run_dir, tmp_path / "baseline.json", mode="full")


def test_workflow_shape_triggers_pinned_model_oidc_and_bounds() -> None:
    doc = _workflow()
    triggers = _triggers(doc)
    assert "workflow_dispatch" in triggers
    assert "schedule" in triggers
    assert "pull_request" in triggers
    assert triggers["pull_request"]["types"] == ["labeled"]
    dispatch_mode = triggers["workflow_dispatch"]["inputs"]["mode"]
    assert dispatch_mode["options"] == ["smoke", "full"]

    env = doc["env"]
    assert env["STAGING_UAT_PROVIDER"] == "opencode-go"
    assert env["STAGING_UAT_MODEL"] == MODEL
    assert env["STAGING_UAT_MODEL_URL"] == MODEL_URL
    assert env["STAGING_UAT_BASELINE"] == "fixtures/heldout_runs/2026-12-24-staging-uat/baseline.json"
    assert doc["permissions"] == {"contents": "read", "id-token": "write"}

    job = doc["jobs"]["staging-uat"]
    assert job["timeout-minutes"] == 60
    job_if = str(job["if"])
    assert "github.event_name != 'pull_request'" in job_if
    assert "github.event.label.name == 'uat'" in job_if
    # Fork PRs have no OIDC trust and must skip rather than fail.
    assert "github.event.pull_request.head.repo.full_name == github.repository" in job_if

    steps = job["steps"]
    oidc_step = next(step for step in steps if step.get("id") == "opencode-token")
    assert oidc_step["env"]["CLIENT_ID"] == "${{ secrets.OPENCODE_CLIENT_ID }}"
    oidc_run = oidc_step["run"]
    assert "https://opencode.ai/console" in oidc_run
    assert '--oauth2-bearer "$ACTIONS_ID_TOKEN_REQUEST_TOKEN"' in oidc_run
    assert "Staging UAT setup: set repository secret OPENCODE_CLIENT_ID" in oidc_run
    assert "OpenCode Console > API > Service accounts > Tancat CI" in oidc_run
    assert '"$ACTIONS_ID_TOKEN_REQUEST_URL&audience=$AUDIENCE"' in oidc_run
    assert "https://opencode.ai/console/auth/oauth/token" in oidc_run
    assert "grant_type=urn:ietf:params:oauth:grant-type:token-exchange" in oidc_run
    assert "subject_token_type=urn:ietf:params:oauth:token-type:jwt" in oidc_run
    assert "client_id=$CLIENT_ID" in oidc_run
    assert "subject_token=$ID_TOKEN" in oidc_run
    assert ".access_token" in oidc_run
    assert 'echo "::add-mask::$ACCESS_TOKEN"' in oidc_run
    assert 'echo "OPENCODE_GO_API_KEY=$ACCESS_TOKEN" >> "$GITHUB_ENV"' in oidc_run
    assert "OPENCODE_CLIENT_ID" in oidc_run
    # Every token value is masked before use, and nothing prints a token.
    assert oidc_run.index("::add-mask::$ID_TOKEN") < oidc_run.index("subject_token=$ID_TOKEN")
    assert oidc_run.index("::add-mask::$ACCESS_TOKEN") < oidc_run.index("$GITHUB_ENV")

    secret_step = next(step for step in steps if step.get("id") == "secret")
    assert "check-secret" in secret_step["run"]
    assert "OPENCODE_GO_API_KEY" not in secret_step.get("env", {})

    eval_step = next(step for step in steps if step.get("id") == "uat")
    assert eval_step["timeout-minutes"] == 45
    assert "OPENCODE_GO_API_KEY" not in eval_step.get("env", {})
    assert eval_step["env"]["OPENCODE_GO_BASE_URL"] == "${{ env.STAGING_UAT_MODEL_URL }}"
    assert "staging_uat.py run" in eval_step["run"]
    assert "--model-url" in eval_step["run"]
    assert "eval_harness.py" not in eval_step["run"]
    upload = next(step for step in steps if str(step.get("uses", "")).startswith("actions/upload-artifact"))
    assert "staging_uat.sqlite" in str(upload["with"]["path"])
    assert "staging_uat_evidence/" in str(upload["with"]["path"])

    text = WORKFLOW.read_text(encoding="utf-8")
    # The model is pinned once in the top-level env and referenced everywhere else.
    assert text.count(MODEL) == 1
    # Only the client id comes from a GitHub secret; the API token comes from the OIDC step.
    assert "vars.OPENCODE_CLIENT_ID" not in text
    assert set(re.findall(r"secrets\.([A-Z0-9_]+)", text)) == {"OPENCODE_CLIENT_ID"}
    assert "secrets.OPENCODE_GO_API_KEY" not in text
    assert "OPENCODE_GO_API_KEY=${{" not in text
    assert "Staging UAT skipped" not in text
    for step in steps:
        assert "secrets." not in str(step.get("run", ""))
    assert "echo $OPENCODE_GO_API_KEY" not in text
    assert "set -x" not in text


def test_pending_baseline_fixture_is_configuration_not_a_score() -> None:
    fixture = json.loads(BASELINE_FIXTURE.read_text(encoding="utf-8"))
    assert fixture["baseline_status"] == "pending"
    assert fixture["provider"] == "opencode-go"
    assert fixture["model"] == MODEL
    assert fixture["model_url"] == MODEL_URL
    assert fixture["metrics"] is None
    assert len(fixture["story_ids"]) == 9


def test_check_secret_absent_reports_missing_token_without_printing_a_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    github_output = tmp_path / "github-output.txt"
    rc = staging_uat.main(["check-secret", "--github-output", str(github_output)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "OPENCODE_GO_API_KEY is not configured" in out
    assert "repository secret" not in out
    assert "Staging UAT skipped" not in out
    assert "configured=false" in github_output.read_text(encoding="utf-8")


def test_check_secret_present_and_run_without_token_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "super-secret-value-123")
    github_output = tmp_path / "github-output.txt"
    assert staging_uat.main(["check-secret", "--github-output", str(github_output)]) == 0
    out = capsys.readouterr().out
    assert "configured=true" in github_output.read_text(encoding="utf-8")
    assert "super-secret-value-123" not in out

    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    rc = staging_uat.main(
        [
            "run",
            "--mode",
            "smoke",
            "--run-group",
            "should-not-run",
            "--evidence-dir",
            str(tmp_path / "ev"),
            "--db",
            str(tmp_path / "db.sqlite"),
        ]
    )
    out = capsys.readouterr().out
    assert rc == 2
    assert "OPENCODE_GO_API_KEY is not configured" in out
    assert "Staging UAT skipped" not in out
    assert not (tmp_path / "ev").exists()


def test_build_eval_command_smoke_and_full_arguments() -> None:
    smoke = staging_uat.build_eval_command(
        mode="smoke",
        run_group="staging-uat-smoke",
        repeat_group="staging-uat-smoke",
        evidence_dir="ev/smoke",
        db="db.sqlite",
    )
    joined = " ".join(smoke)
    assert "eval_harness.py" in joined
    assert "--mode e2e" in joined
    assert "--provider opencode-go" in joined
    assert f"--model {MODEL}" in joined
    assert f"--model-url {MODEL_URL}" in joined
    assert "--repeats 1" in joined
    assert "--run-group staging-uat-smoke" in joined
    assert "--repeat-group staging-uat-smoke" in joined
    assert "--story-filter eval-007" in joined
    assert "--evidence-dir ev/smoke" in joined
    assert "--db db.sqlite" in joined

    full = staging_uat.build_eval_command(
        mode="full",
        run_group="staging-uat-full",
        evidence_dir="ev/full",
        db="db.sqlite",
    )
    assert "--story-filter" not in full
    assert "eval-007" not in " ".join(full)
    assert staging_uat.build_eval_command(
        mode="weekly", run_group="staging-uat-weekly", evidence_dir="ev", db="db.sqlite"
    ) == staging_uat.build_eval_command(mode="full", run_group="staging-uat-weekly", evidence_dir="ev", db="db.sqlite")


def test_run_dry_run_prints_command_and_enforces_wall_cap(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "fake-key-value")
    rc = staging_uat.main(
        [
            "run",
            "--mode",
            "smoke",
            "--run-group",
            "dry-run-group",
            "--evidence-dir",
            str(tmp_path / "ev"),
            "--db",
            str(tmp_path / "db.sqlite"),
            "--dry-run",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "--mode e2e" in out
    assert "--repeats 1" in out
    assert "--story-filter eval-007" in out
    assert "fake-key-value" not in out

    too_large = staging_uat.main(
        [
            "run",
            "--mode",
            "smoke",
            "--wall-timeout",
            "99999",
            "--dry-run",
        ]
    )
    assert too_large == 2
    assert "wall timeout" in capsys.readouterr().err


def test_record_baseline_writes_metrics_and_per_story_rows(tmp_path: Path) -> None:
    run_dir = _write_run(
        tmp_path,
        [_story("eval-007"), _story("eval-008", matched=1, placeholders=2, tests_passed=1, tests_failed=1)],
        name="full-run",
    )
    out = tmp_path / "fixtures" / "baseline.json"
    baseline = staging_uat.record_baseline(run_dir, out, mode="full")
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded == baseline
    assert loaded["baseline_status"] == "recorded"
    assert loaded["model"] == MODEL
    assert loaded["model_url"] == MODEL_URL
    assert loaded["git_commit"] == "abc1234"
    assert loaded["metrics"]["stories"] == 2
    assert loaded["metrics"]["placeholders_total"] == 4
    assert loaded["metrics"]["placeholders_correct"] == 3
    assert loaded["metrics"]["resolution_accuracy"] == 75.0
    assert loaded["stories"]["eval-007"]["resolution_accuracy"] == 100.0
    assert loaded["stories"]["eval-008"]["resolution_accuracy"] == 50.0
    assert loaded["tolerances"]["false_positive_jump"] == 1


def test_drift_match_and_score_variation_is_warning_only(tmp_path: Path) -> None:
    baseline = _recorded_baseline(tmp_path)
    same = staging_uat.load_run_summary(
        _write_run(tmp_path, [_story()], name="same-run"),
        mode="full",
    )
    match = staging_uat.classify_drift(same, baseline, mode="full")
    assert match["status"] == "match"
    assert match["exit"] == 0
    assert "STAGING UAT MATCH" in match["text"]

    changed = staging_uat.load_run_summary(
        _write_run(
            tmp_path,
            [_story(tests_passed=1, tests_failed=1)],
            name="changed-run",
        ),
        mode="full",
    )
    drift = staging_uat.classify_drift(changed, baseline, mode="full")
    assert drift["status"] == "possible_model_update"
    assert drift["exit"] == 0
    assert "POSSIBLE MODEL UPDATE" in drift["headline"]
    assert "tests_passed" in drift["changes"]
    assert "not failed" in drift["text"]
    assert "e2e-compare staging-uat-pre staging-uat-post" in drift["text"]
    assert "flagged" in drift["text"].lower()


def test_drift_broken_on_crash_missed_condition_and_false_pass_jump(tmp_path: Path) -> None:
    baseline = _recorded_baseline(tmp_path)

    crash = staging_uat.summarize_results(
        {
            "stories": [
                _story(
                    e2e_status="generation_error",
                    e2e_error="model returned no code",
                )
            ]
        },
        {
            "provider": "opencode-go",
            "model": MODEL,
            "model_url": MODEL_URL,
            "git_commit": "abc1234",
            "dataset_key": "9:dummy",
        },
    )
    broken = staging_uat.classify_drift(crash, baseline, mode="full")
    assert broken["status"] == "broken"
    assert broken["exit"] == 2
    assert any("did not finish" in reason for reason in broken["reasons"])

    missed = staging_uat.load_run_summary(
        _write_run(tmp_path, [_story(conditions_covered=1)], name="missed-run"),
        mode="full",
    )
    broke_missed = staging_uat.classify_drift(missed, baseline, mode="full")
    assert broke_missed["status"] == "broken"
    assert broke_missed["exit"] == 2
    assert any("missed conditions" in reason for reason in broke_missed["reasons"])

    fp_jump = staging_uat.load_run_summary(
        _write_run(tmp_path, [_story(false_positives=2)], name="fp-jump-run"),
        mode="full",
    )
    broke_fp = staging_uat.classify_drift(fp_jump, baseline, mode="full")
    assert broke_fp["status"] == "broken"
    assert any("false-positive jump" in reason for reason in broke_fp["reasons"])

    one_fp = staging_uat.load_run_summary(
        _write_run(tmp_path, [_story(false_positives=1)], name="fp-one-run"),
        mode="full",
    )
    within_tolerance = staging_uat.classify_drift(one_fp, baseline, mode="full")
    assert within_tolerance["status"] == "possible_model_update"
    assert within_tolerance["exit"] == 0


def test_drift_pending_baseline_and_small_story_comparison(tmp_path: Path) -> None:
    pending = json.loads(BASELINE_FIXTURE.read_text(encoding="utf-8"))
    healthy = staging_uat.load_run_summary(
        _write_run(tmp_path, [_story("eval-007")], name="pending-healthy", dataset_key="9:f618e7b1155f"),
        mode="smoke",
    )
    result = staging_uat.classify_drift(healthy, pending, mode="smoke")
    assert result["status"] == "baseline_pending"
    assert result["exit"] == 0
    assert "record-baseline" in result["text"]

    broken = staging_uat.load_run_summary(
        _write_run(
            tmp_path,
            [_story("eval-007", conditions_covered=1)],
            name="pending-broken",
            dataset_key="9:f618e7b1155f",
        ),
        mode="smoke",
    )
    assert staging_uat.classify_drift(broken, pending, mode="smoke")["status"] == "broken"

    recorded = _recorded_baseline(tmp_path, [_story("eval-007"), _story("eval-008")])
    small = staging_uat.load_run_summary(
        _write_run(tmp_path, [_story("eval-007")], name="small-recorded"),
        mode="smoke",
    )
    matched = staging_uat.classify_drift(small, recorded, mode="smoke")
    assert matched["status"] == "match"
    assert matched["exit"] == 0


def test_drift_not_comparable_on_model_or_endpoint_change(tmp_path: Path) -> None:
    baseline = _recorded_baseline(tmp_path)
    other_model = staging_uat.load_run_summary(
        _write_run(tmp_path, [_story()], name="other-model", model="other-model"),
        mode="full",
    )
    result = staging_uat.classify_drift(other_model, baseline, mode="full")
    assert result["status"] == "not_comparable"
    assert result["exit"] == 6
    assert any("model changed" in reason for reason in result["not_comparable"])

    other_endpoint = staging_uat.load_run_summary(
        _write_run(
            tmp_path,
            [_story()],
            name="other-endpoint",
            model_url="https://opencode.ai/inference/go/other/v1",
        ),
        mode="full",
    )
    endpoint_result = staging_uat.classify_drift(other_endpoint, baseline, mode="full")
    assert endpoint_result["status"] == "not_comparable"
    assert any("endpoint changed" in reason for reason in endpoint_result["not_comparable"])


def test_code_change_is_not_called_model_drift(tmp_path: Path) -> None:
    baseline = _recorded_baseline(tmp_path)
    changed_code = staging_uat.load_run_summary(
        _write_run(
            tmp_path,
            [_story(tests_passed=1, tests_failed=1)],
            name="new-code-run",
            commit="def5678",
        ),
        mode="full",
    )
    result = staging_uat.classify_drift(changed_code, baseline, mode="full")
    assert result["status"] == "code_changed"
    assert result["exit"] == 0
    assert "not a model-only comparison" in result["headline"]


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def test_e2e_preflight_sends_opencode_go_auth_and_attribution_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "preflight-secret-value")
    seen: list[Any] = []

    def fake_urlopen(request: Any, timeout: float = 0) -> _Response:
        seen.append((request, timeout))
        raw_url = getattr(request, "full_url", request)
        if str(raw_url).endswith("/props"):
            return _Response({})
        return _Response({"data": [{"id": MODEL}]})

    monkeypatch.setattr(eval_e2e.urllib.request, "urlopen", fake_urlopen)
    from src.llm_headers import OPENCODE_CLIENT_HEADER, OPENCODE_SESSION_HEADER

    config = eval_e2e.E2EConfig(
        dataset_dir=Path("scripts/eval/dataset"),
        db_path=Path("unused.sqlite"),
        provider="opencode-go",
        model_name=MODEL,
        model_url=MODEL_URL,
    )
    info = eval_e2e.preflight_model_endpoint(config)

    assert info["models"] == [MODEL]
    assert info["served_model"] == MODEL
    assert seen and str(seen[0][0].full_url) == f"{MODEL_URL}/models"
    headers = {key.lower(): value for key, value in seen[0][0].header_items()}
    assert headers["authorization"] == "Bearer preflight-secret-value"
    assert headers[OPENCODE_CLIENT_HEADER]
    assert headers[OPENCODE_SESSION_HEADER]
    assert "preflight-secret-value" not in json.dumps(info)


def test_e2e_preflight_missing_opencode_key_names_env_not_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    config = eval_e2e.E2EConfig(
        dataset_dir=Path("scripts/eval/dataset"),
        db_path=Path("unused.sqlite"),
        provider="opencode-go",
        model_name=MODEL,
        model_url=MODEL_URL,
    )
    with pytest.raises(eval_e2e.E2EModelUnavailableError) as exc:
        eval_e2e.preflight_model_endpoint(config)
    assert "OPENCODE_GO_API_KEY" in str(exc.value)
