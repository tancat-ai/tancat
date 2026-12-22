"""Tests for ``scripts/eval/e2e_trigger.py`` (t-2174).

The guide's answers are a release decision, so they are pinned: a matcher
change is E2E, a docs-only change is NONE, a mixed change is E2E because the
worst file wins, and every listed file carries its reason.

The integration cases build a throwaway git repo instead of reading this
repo's history, so they do not depend on what is committed here.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_EVAL_DIR = Path(__file__).resolve().parent.parent / "scripts" / "eval"
sys.path.insert(0, str(_EVAL_DIR))

from e2e_trigger import (  # noqa: E402
    E2E,
    E2E_PACK,
    NONE,
    classify_files,
    classify_path,
    main,
    overall_verdict,
    parse_range,
)


def _levels(paths: list[str]) -> dict[str, str]:
    return {path: decision.level for path, decision in classify_files(paths)}


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def test_a_matcher_change_is_e2e() -> None:
    assert _levels(["src/element_matcher.py"]) == {"src/element_matcher.py": E2E}


def test_a_glob_trigger_matches_a_concrete_module() -> None:
    """``src/rag_*.py`` must cover a real file, not only the literal pattern."""
    assert classify_path("src/rag_store.py").level == E2E
    assert classify_path("src/semantic_rank.py").level == E2E
    assert classify_path("scripts/eval/eval_harness.py").level == E2E
    assert classify_path("scripts/eval/dataset/eval-001_saucedemo.json").level == E2E


def test_a_docs_only_change_is_none() -> None:
    assert classify_path("docs/eval.md").level == NONE
    assert classify_path("README.md").level == NONE


def test_a_mixed_change_is_e2e() -> None:
    """The worst file wins: one matcher change beside docs still needs the compare."""
    decisions = classify_files(["docs/eval.md", "src/element_matcher.py", "tests/test_x.py"])
    assert overall_verdict(decisions).startswith("E2E:")
    assert decisions[1][1].level == E2E


def test_tests_only_is_the_rerun_pack() -> None:
    assert classify_path("tests/test_element_matcher.py").level == E2E_PACK
    assert overall_verdict(classify_files(["tests/test_element_matcher.py"])).startswith("E2E-PACK:")


def test_unlisted_product_code_is_the_rerun_pack() -> None:
    assert classify_path("src/package_report.py").level == E2E_PACK
    assert classify_path("installer/tancat.iss").level == E2E_PACK


def test_the_verdict_is_one_line_and_names_the_worst_answer() -> None:
    assert overall_verdict(classify_files(["docs/eval.md"])).startswith("NONE:")
    verdict = overall_verdict(classify_files(["docs/eval.md", "src/rag_store.py"]))
    assert "\n" not in verdict
    assert verdict.startswith("E2E:")
    assert "1 file(s)" in verdict


def test_every_triggered_file_carries_its_reason() -> None:
    decisions = classify_files(["src/element_matcher.py", "docs/eval.md", "tests/test_x.py"])
    for _path, decision in decisions:
        assert decision.reason, "a level without a reason is not allowed"
    assert "element matching" in decisions[0][1].reason
    assert "documentation" in decisions[1][1].reason


def test_parse_range_forms() -> None:
    assert parse_range([]) == "origin/main..HEAD"
    assert parse_range(["main..feature"]) == "main..feature"
    assert parse_range(["main", "feature"]) == "main..feature"


# ---------------------------------------------------------------------------
# End to end against a throwaway repo
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, timeout=60)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A tiny repo on ``main`` with a matcher commit, then a docs commit on HEAD."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "test")

    (root / "src").mkdir()
    (root / "src" / "element_matcher.py").write_text("# v1\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "eval.md").write_text("# eval\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")

    (root / "src" / "element_matcher.py").write_text("# v2\n", encoding="utf-8")
    _git(root, "commit", "-q", "-am", "matcher change")

    (root / "docs" / "eval.md").write_text("# eval v2\n", encoding="utf-8")
    _git(root, "commit", "-q", "-am", "docs change")
    monkeypatch.chdir(root)
    return root


def test_main_reads_a_git_range_and_reports_e2e(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: ARG001
    assert main(["HEAD~2..HEAD~1"]) == 0  # the matcher commit only
    out = capsys.readouterr().out
    assert "E2E: full 9-story e2e compare required" in out
    assert "src/element_matcher.py" in out
    assert "element matching" in out


def test_main_docs_only_range_is_none(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: ARG001
    assert main(["HEAD~1..HEAD"]) == 0
    out = capsys.readouterr().out
    assert "NONE: no product-path change" in out
    assert "docs/eval.md" in out


def test_main_two_refs_and_bad_ref_still_exit_zero(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: ARG001
    assert main(["HEAD~2", "HEAD"]) == 0  # mixed: matcher + docs -> E2E
    assert "E2E:" in capsys.readouterr().out
    assert main(["no-such-ref..HEAD"]) == 0  # bad ref: a guide, never a failure
    assert "NONE: no changed files found" in capsys.readouterr().out
