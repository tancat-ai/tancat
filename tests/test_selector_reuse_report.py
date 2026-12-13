"""t-1656: report when one field has been bound to several criteria.

The product must imitate a person: meet the page, see more fields than the plan
named, say so, and let them choose. These tests pin the report - the line, the
count, the selector, the sentence with both continuations - and pin that it is
ONLY a report: the emitted code, the skips, the counts and the verdicts are what
they were with the report switched off.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from src.cli import pipeline_runner
from src.cli.session import Session
from src.evidence_loader import load_selector_reuses, reuses_for_test
from src.evidence_serializer import EvidenceSerializer
from src.evidence_tracker import EvidenceTracker
from src.orchestrator import PipelineRunResult
from src.pipeline_models import PageRequirement, PlaceholderUse, TestJourney, TestStep
from src.pipeline_writer import PipelineArtifactWriter
from src.placeholder_orchestrator import PlaceholderOrchestrator
from src.selector_reuse import REUSE_ADVICE, SelectorReuse, find_selector_reuses, report_lines, selector_of
from src.ui.shared import PIPELINE_KEYS


def _use(action: str, description: str, resolved: str, page: str = "https://example.com/") -> tuple[Any, ...]:
    """One resolved use, in the shape ``line_resolutions`` already keeps."""
    return (f"{{{{{action}:{description}}}}}", action, resolved, description, "", page, None)


def _reuses(*by_line: list[tuple[Any, ...]]) -> list[SelectorReuse]:
    resolutions = {index + 2: uses for index, uses in enumerate(by_line)}
    owners = {line: f"test_{line}" for line in resolutions}
    return find_selector_reuses(resolutions, owners.get)


# ---------------------------------------------------------------------------
# What counts as a reuse
# ---------------------------------------------------------------------------


def test_one_selector_serving_three_criteria_reports_the_count_and_the_selector() -> None:
    reuses = _reuses(
        [_use("FILL", "postcode", "'#addressLine1'")],
        [_use("FILL", "address line 1", "'#addressLine1'")],
        [_use("FILL", "scheme name", "'#addressLine1'")],
    )

    assert len(reuses) == 1
    reuse = reuses[0]
    assert reuse.selector == "#addressLine1"
    assert reuse.count == 3
    assert reuse.criteria == ("postcode", "address line 1", "scheme name")
    assert reuse.tests == ("test_2", "test_3", "test_4")
    assert reuse.line() == (
        "Reused field: '#addressLine1' on https://example.com/ answers 3 different criteria "
        "(postcode; address line 1; scheme name)."
    )


def test_one_selector_on_two_pages_is_two_reuses_not_one() -> None:
    """d-0207: ``#email`` on two pages is two ordinary fields, not one reused one."""
    reuses = _reuses(
        [_use("FILL", "the customer email", "'#email'", "https://example.com/checkout")],
        [_use("FILL", "the email to send the invoice to", "'#email'", "https://example.com/invoice")],
    )

    assert reuses == []


def test_a_reuse_on_each_of_two_pages_names_its_own_page() -> None:
    reuses = _reuses(
        [_use("FILL", "the customer email", "'#email'", "https://example.com/checkout")],
        [_use("FILL", "confirm the email", "'#email'", "https://example.com/checkout")],
        [_use("FILL", "the email to send the invoice to", "'#email'", "https://example.com/invoice")],
        [_use("FILL", "confirm the invoice email", "'#email'", "https://example.com/invoice")],
    )

    assert [reuse.page for reuse in reuses] == ["https://example.com/checkout", "https://example.com/invoice"]
    assert [reuse.count for reuse in reuses] == [2, 2]
    assert "on https://example.com/checkout" in reuses[0].line()
    assert "on https://example.com/invoice" in reuses[1].line()


def test_identical_text_on_one_selector_does_not_report() -> None:
    """The same step twice is a repeat, not a plan that names one field two ways."""
    reuses = _reuses(
        [_use("FILL", "postcode", "'#addressLine1'")],
        [_use("FILL", "postcode", "'#addressLine1'")],
    )

    assert reuses == []


def test_a_case_or_whitespace_difference_does_not_report() -> None:
    reuses = _reuses(
        [_use("FILL", "Postcode", "'#addressLine1'")],
        [_use("FILL", "  postcode  ", "'#addressLine1'")],
    )

    assert reuses == []


def test_no_reuse_reports_nothing() -> None:
    reuses = _reuses(
        [_use("FILL", "postcode", "'#addressLine1'")],
        [_use("FILL", "scheme name", "'#scheme')")],
    )

    assert reuses == []
    assert report_lines(reuses) == []


def test_a_shared_button_is_not_a_shared_field() -> None:
    """A click repeated for two criteria and two checks on one element are ordinary."""
    reuses = _reuses(
        [_use("CLICK", "submit order", "'#submit'")],
        [_use("CLICK", "place order", "'#submit'")],
        [_use("ASSERT", "order placed", "'#status'")],
        [_use("ASSERT", "status is confirmed", "'#status'")],
    )

    assert reuses == []


def test_a_skip_or_a_url_is_not_a_selector() -> None:
    assert selector_of("'#addressLine1'") == "#addressLine1"
    assert selector_of('pytest.skip("no match for: postcode")') is None
    assert selector_of("'https://example.com/cart'") is None
    assert selector_of("") is None
    assert selector_of("not a literal") is None


def test_report_lines_ends_with_the_one_sentence_that_offers_both_continuations() -> None:
    reuses = _reuses(
        [_use("FILL", "postcode", "'#addressLine1'")],
        [_use("FILL", "address line 1", "'#addressLine1'")],
    )

    lines = report_lines(reuses)

    assert len(lines) == 2
    assert lines[0].startswith("Reused field: '#addressLine1' on https://example.com/ answers 2 different criteria")
    assert lines[1] == REUSE_ADVICE
    assert "add the missing fields as steps at the plan gate" in REUSE_ADVICE
    assert "split this into its own requirement" in REUSE_ADVICE
    assert "may ask for more fields than this plan has" in REUSE_ADVICE


# ---------------------------------------------------------------------------
# It is a report: the same fixture, with the report off and on
# ---------------------------------------------------------------------------

_SKELETON = (
    "def test_01_postcode(page):\n"
    "    page.fill('{{FILL:postcode}}', 'SW1A 1AA')\n"
    "\n"
    "\n"
    "def test_02_address_line_one(page):\n"
    "    page.fill('{{FILL:address line 1}}', '10 Downing St')\n"
)


def _placeholder(action: str, description: str, line_number: int) -> PlaceholderUse:
    token = f"{{{{{action}:{description}}}}}"
    return PlaceholderUse(action=action, description=description, token=token, line_number=line_number, raw_line=token)


def _journey(test_name: str, descriptions: list[tuple[str, str]], start: int) -> TestJourney:
    steps = [
        TestStep(line_number=start + index, raw_line="x", placeholders=[_placeholder(action, text, start + index)])
        for index, (action, text) in enumerate(descriptions)
    ]
    return TestJourney(test_name=test_name, start_line=start - 1, end_line=start + len(steps), steps=steps)


def _run_fixture() -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve one fixture where both criteria land on the same address field."""
    journeys = [
        _journey("test_01_postcode", [("FILL", "postcode")], 2),
        _journey("test_02_address_line_one", [("FILL", "address line 1")], 6),
    ]
    orchestrator = PlaceholderOrchestrator(starting_url="https://example.com/")
    orchestrator._element_matcher.find_best_elements_batch = AsyncMock(  # type: ignore[method-assign]
        return_value=[{"selector": "#addressLine1"}, {"selector": "#addressLine1"}]
    )

    async def run() -> str:
        return await orchestrator._replace_placeholders_sequentially(
            skeleton_code=_SKELETON,
            journeys=journeys,
            page_requirements=[PageRequirement(keyword="home")],
            seed_urls=["https://example.com/"],
            scraped_data={"https://example.com/": [{"selector": "#addressLine1", "tag": "input", "role": "textbox"}]},
            scraped_errors={},
        )

    code = asyncio.run(run())
    return (
        code,
        [reuse.to_dict() for reuse in orchestrator.selector_reuses],
        [counts.to_dict() for counts in orchestrator.test_resolution_counts],
        [verdict.to_dict() for verdict in orchestrator.test_verification_verdicts],
    )


def test_a_fixture_with_reuse_changes_nothing_but_the_report(monkeypatch: Any) -> None:
    import src.placeholder_orchestrator as module

    with monkeypatch.context() as patch:
        # The pre-t-1656 behaviour: everything computed exactly the same way, with
        # no report built from it.
        patch.setattr(module, "find_selector_reuses", lambda *args, **kwargs: [])
        without_code, without_reuses, without_counts, without_verdicts = _run_fixture()

    with_code, with_reuses, with_counts, with_verdicts = _run_fixture()

    assert without_reuses == []
    assert with_reuses == [
        SelectorReuse(
            selector="#addressLine1",
            criteria=("postcode", "address line 1"),
            tests=("test_01_postcode", "test_02_address_line_one"),
            page="https://example.com/",
        ).to_dict()
    ]

    # The proof: the code, the counts and the verdicts are identical.
    assert without_code == with_code
    assert without_counts == with_counts
    assert without_verdicts == with_verdicts


# ---------------------------------------------------------------------------
# It reaches the artifacts, the sidecar and the Scrape Summary
# ---------------------------------------------------------------------------


def _run_result(reuses: list[SelectorReuse]) -> PipelineRunResult:
    return PipelineRunResult(final_code="x", selector_reuses=reuses)


def test_the_coverage_summary_and_manifest_carry_it_beside_the_resolution_counts(tmp_path: Path) -> None:
    reuse = SelectorReuse(selector="#addressLine1", criteria=("postcode", "address line 1"), tests=("test_01",))
    run_result = _run_result([reuse])

    summary = PipelineArtifactWriter._build_coverage_summary_dict(run_result)
    manifest = PipelineArtifactWriter(output_dir=tmp_path)._build_manifest_dict(
        run_result=run_result,
        base_url="https://example.com/",
        page_object_paths=[],
        test_file_path="test_x.py",
        coverage_summary_path="coverage_summary.json",
        records=[],
    )

    for payload in (summary, manifest):
        assert list(payload).index("selector_reuses") == list(payload).index("test_resolution_counts") + 1
        assert payload["selector_reuses"] == [
            {
                "selector": "#addressLine1",
                "page": "",
                "count": 2,
                "criteria": ["postcode", "address line 1"],
                "tests": ["test_01"],
                "line": "Reused field: '#addressLine1' answers 2 different criteria (postcode; address line 1).",
                "advice": REUSE_ADVICE,
            }
        ]


def test_the_evidence_sidecar_carries_it_for_the_test_it_touches(tmp_path: Path) -> None:
    reuse = SelectorReuse(
        selector="#addressLine1",
        criteria=("postcode", "address line 1"),
        tests=("test_01_postcode",),
    )
    (tmp_path / "verification_strength.json").write_text(
        json.dumps({"verdicts": [], "selector_reuses": [reuse.to_dict()]}),
        encoding="utf-8",
    )

    assert load_selector_reuses(tmp_path) == [reuse.to_dict()]
    assert reuses_for_test([reuse.to_dict()], "test_02_other[chromium]") == []

    tracker = EvidenceTracker(
        MagicMock(),
        "test_01_postcode[chromium]",
        condition_ref="C01",
        story_ref="S01",
        test_package_dir=tmp_path,
    )
    assert tracker.selector_reuses == [reuse.to_dict()]

    tracker.steps = []
    tracker._persist_sidecar("passed")
    sidecar = json.loads(tracker.sidecar_path.read_text(encoding="utf-8"))
    assert sidecar["test"]["selector_reuses"] == [reuse.to_dict()]


def test_the_sidecar_writer_always_names_the_field_even_when_empty() -> None:
    payload = json.loads(
        EvidenceSerializer.serialize(
            test_name="test_01",
            condition_ref="",
            story_ref="",
            status="passed",
            page_url="",
            run_history={},
            steps=[],
        )
    )
    assert payload["test"]["selector_reuses"] == []


def test_the_scrape_summary_prints_the_line_and_the_one_sentence(capsys: Any) -> None:
    session = Session()
    session.pipeline_urls = ["https://example.com/"]
    session.pipeline_scraped_pages = {"https://example.com/": [{}] * 6}
    session.pipeline_selector_reuses = report_lines(
        [
            SelectorReuse(
                selector="#addressLine1",
                criteria=("postcode", "address line 1", "scheme name"),
                tests=("test_01", "test_02"),
            )
        ]
    )

    pipeline_runner.show_scrape_summary(session)

    out = capsys.readouterr().out
    assert "Reused field: '#addressLine1' answers 3 different criteria" in out
    assert REUSE_ADVICE in out


def test_the_scrape_summary_says_nothing_when_nothing_is_reused(capsys: Any) -> None:
    session = Session()
    session.pipeline_urls = ["https://example.com/"]

    pipeline_runner.show_scrape_summary(session)

    assert "Reused field" not in capsys.readouterr().out


def test_the_ui_session_carries_the_same_lines() -> None:
    """The UI renders what the CLI prints, so the key must survive the copy whitelist."""
    assert "pipeline_selector_reuses" in PIPELINE_KEYS
    assert hasattr(Session(), "pipeline_selector_reuses")
