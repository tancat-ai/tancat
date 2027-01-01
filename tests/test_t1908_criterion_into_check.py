"""t-1908: the criterion travels into the check, and the evidence says so.

Three parts, one theme: the requirement sentence used to be dropped at the
{{ASSERT:<phrase>}} token. These tests pin that the criterion reaches the
resolver, that the chosen element is compared with the claim before a verdict
may say ``verified by element``, and that the evidence record carries the
criterion with expected/actual beside the check.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

from src import generated_conftest
from src.evidence_tracker import EvidenceTracker
from src.orchestrator import TestOrchestrator
from src.pipeline_models import (
    PageRequirement,
    PlaceholderUse,
    TestJourney,
    TestResolutionCounts,
    TestStep,
    VerificationStatus,
)
from src.placeholder_orchestrator import PlaceholderOrchestrator
from src.placeholder_resolver import PlaceholderResolver
from src.spec_analyzer import TestCondition
from src.test_plan import TestPlan
from src.ui_pipeline import plan_rows_from_plan, resolved_targets_from_verdicts
from src.verification_strength import ResolvedAssertion, compute_test_verification_verdicts

CONDITION = TestCondition(
    id="TC01.04",
    type="happy_path",
    text="Verify a confirmation message appears indicating the product was added to cart",
    expected="Confirmation message visible",
    source="Criterion 4",
)


def _journey(test_name: str, action: str, description: str, line: int = 2) -> TestJourney:
    token = f"{{{{{action}:{description}}}}}"
    placeholder = PlaceholderUse(action=action, description=description, token=token, line_number=line, raw_line=token)
    return TestJourney(
        test_name=test_name,
        start_line=1,
        end_line=line + 1,
        steps=[TestStep(line_number=line, raw_line=token, placeholders=[placeholder])],
    )


def _counts(test_name: str, resolved: int = 1, unresolved: int = 0) -> TestResolutionCounts:
    return TestResolutionCounts(test_name=test_name, resolved=resolved, unresolved=unresolved)


# ---------------------------------------------------------------------------
# Part 2 — the correspondence check at the verdict
# ---------------------------------------------------------------------------


class TestCorrespondenceCheck:
    def _verdict(self, assertion: ResolvedAssertion) -> Any:
        journey = _journey("test_tc01_04_add_to_cart", "ASSERT", assertion.description)
        verdicts = compute_test_verification_verdicts(
            [journey],
            {"test_tc01_04_add_to_cart": [assertion]},
            {},
            {"test_tc01_04_add_to_cart": _counts("test_tc01_04_add_to_cart")},
        )
        return verdicts[0]

    def test_unrelated_element_is_refused_as_verified(self) -> None:
        """The planted defect: 'success message' resolved to the newsletter box."""
        verdict = self._verdict(
            ResolvedAssertion(
                description="success message",
                resolved_value="'#success-subscribe'",
                page_url="https://example.com/products",
                criterion=CONDITION.text,
                expected=CONDITION.expected,
                element_text="You have been successfully subscribed!",
                element_id="success-subscribe",
                element_label="newsletter",
                element_tag="div",
                element_section="newsletter signup",
                element_visible=True,
            )
        )

        assert verdict.status == VerificationStatus.UNVERIFIED
        assert "may not match the criterion" in verdict.reason
        assert "#success-subscribe" in verdict.checked

    def test_genuinely_matching_element_still_passes(self) -> None:
        verdict = self._verdict(
            ResolvedAssertion(
                description="success message",
                resolved_value="'#cartModal'",
                page_url="https://example.com/products",
                criterion=CONDITION.text,
                expected=CONDITION.expected,
                element_text="Added to cart",
                element_id="cartModal",
                element_label="Confirmation",
                element_tag="div",
                element_section="Your product was added to cart",
                element_visible=True,
            )
        )

        assert verdict.status == VerificationStatus.VERIFIED_BY_ELEMENT
        assert verdict.checked == "'#cartModal'"
        assert verdict.reason == ""

    def test_a_hidden_element_with_no_shared_term_names_that_reason(self) -> None:
        verdict = self._verdict(
            ResolvedAssertion(
                description="out of stock message",
                resolved_value="'#cartModal'",
                criterion="Verify an out of stock message appears for the product",
                expected="Out of stock message visible",
                element_text="",
                element_id="cartModal",
                element_tag="div",
                element_visible=False,
            )
        )

        assert verdict.status == VerificationStatus.UNVERIFIED
        assert "recorded hidden" in verdict.reason

    def test_a_shared_term_in_the_aria_label_is_enough_to_pass(self) -> None:
        verdict = self._verdict(
            ResolvedAssertion(
                description="notice",
                resolved_value="'#notice-7'",
                criterion=CONDITION.text,
                expected=CONDITION.expected,
                element_text="",
                element_id="notice-7",
                element_label="confirmation",
                element_tag="div",
                element_visible=True,
            )
        )

        assert verdict.status == VerificationStatus.VERIFIED_BY_ELEMENT

    def test_no_criterion_keeps_the_old_behaviour(self) -> None:
        verdict = self._verdict(ResolvedAssertion(description="success message", resolved_value="'#success-subscribe'"))
        assert verdict.status == VerificationStatus.VERIFIED_BY_ELEMENT


# ---------------------------------------------------------------------------
# Part 1 — the criterion reaches the resolver
# ---------------------------------------------------------------------------


class TestCriterionReachesResolver:
    def test_orchestrator_passes_criterion_and_expected_to_the_element_matcher(self) -> None:
        skeleton = "def test_tc01_04(page):\n    page.assert_visible('{{ASSERT:success message}}')\n"
        scraped_data = {"https://example.com/": [{"selector": "#cartModal", "tag": "div", "text": "Added to cart"}]}
        journey = _journey("test_tc01_04", "ASSERT", "success message")
        orch = PlaceholderOrchestrator(starting_url="https://example.com/")
        matcher = AsyncMock(return_value=[{"selector": "#cartModal", "tag": "div", "text": "Added to cart"}])
        orch._element_matcher.find_best_elements_batch = matcher  # type: ignore[method-assign]

        async def run() -> str:
            return await orch._replace_placeholders_sequentially(
                skeleton_code=skeleton,
                journeys=[journey],
                page_requirements=[PageRequirement(keyword="home")],
                seed_urls=["https://example.com/"],
                scraped_data=scraped_data,
                scraped_errors={},
                conditions=[CONDITION],
            )

        asyncio.run(run())
        request = matcher.call_args.kwargs["requests"][0]
        assert request["criterion"] == CONDITION.text
        assert request["expected"] == CONDITION.expected

    def test_the_verdict_uses_the_criterion_from_conditions(self) -> None:
        skeleton = "def test_tc01_04(page):\n    page.assert_visible('{{ASSERT:success message}}')\n"
        scraped_data = {
            "https://example.com/": [
                {
                    "selector": "#success-subscribe",
                    "tag": "div",
                    "id": "success-subscribe",
                    "text": "You have been successfully subscribed!",
                }
            ]
        }
        journey = _journey("test_tc01_04", "ASSERT", "success message")
        orch = PlaceholderOrchestrator(starting_url="https://example.com/")
        orch._element_matcher.find_best_elements_batch = AsyncMock(  # type: ignore[method-assign]
            return_value=[scraped_data["https://example.com/"][0]]
        )

        async def run() -> str:
            return await orch._replace_placeholders_sequentially(
                skeleton_code=skeleton,
                journeys=[journey],
                page_requirements=[PageRequirement(keyword="home")],
                seed_urls=["https://example.com/"],
                scraped_data=scraped_data,
                scraped_errors={},
                conditions=[CONDITION],
            )

        asyncio.run(run())
        verdict = orch.test_verification_verdicts[0]
        assert verdict.status == VerificationStatus.UNVERIFIED
        assert "may not match the criterion" in verdict.reason

    def test_rank_candidates_uses_the_criterion_to_choose_between_ambiguous_phrase_matches(self) -> None:
        """Phrase 'success message' matches the newsletter box; the criterion names cart/product."""
        elements = [
            {
                "selector": "#success-subscribe",
                "tag": "div",
                "id": "success-subscribe",
                "text": "success message: you have been successfully subscribed",
                "role": "div",
            },
            {
                "selector": "#cartModal",
                "tag": "div",
                "id": "cartModal",
                "text": "Added to cart",
                "role": "div",
                "parent_text": "Your product was added to cart",
            },
        ]
        resolver = PlaceholderResolver()
        phrase_only = resolver.rank_candidates("ASSERT", "success message", elements)
        with_criterion = resolver.rank_candidates(
            "ASSERT", "success message", elements, criterion=f"{CONDITION.text} {CONDITION.expected}"
        )

        assert phrase_only[0][1]["selector"] == "#success-subscribe"
        assert with_criterion[0][1]["selector"] == "#cartModal"

    def test_element_matcher_forwards_the_criterion_to_rank_candidates(self) -> None:
        from src.element_matcher import ElementMatcher

        matcher = ElementMatcher(PlaceholderResolver())
        seen: list[str] = []

        def _rank(
            action: str,
            description: str,
            elements: list[dict[str, Any]],
            golden_patterns: list[Any] | None = None,
            site_hash: str | None = None,
            criterion: str = "",
        ) -> list[tuple[int, dict[str, Any]]]:
            seen.append(criterion)
            return []

        matcher._resolver.rank_candidates = _rank  # type: ignore[assignment]
        elements = {"https://example.com/": [{"selector": "#cartModal", "tag": "div", "text": "Added to cart"}]}
        asyncio.run(
            matcher.find_best_elements_batch(
                requests=[
                    {
                        "action": "ASSERT",
                        "description": "success message",
                        "criterion": CONDITION.text,
                        "expected": CONDITION.expected,
                    }
                ],
                current_url="https://example.com/",
                pages_data=elements,  # type: ignore[arg-type]
            )
        )
        assert CONDITION.text in seen[0]
        assert CONDITION.expected in seen[0]

    def test_semantic_ranker_prompt_carries_criterion_and_expected(self) -> None:
        from src.semantic_candidate_ranker import SemanticCandidateRanker

        prompt = SemanticCandidateRanker._build_prompt(
            action="ASSERT",
            description="success message",
            current_url="https://example.com/",
            candidates=[{"selector": "#cartModal", "text": "Added to cart"}],
            criterion=CONDITION.text,
            expected=CONDITION.expected,
        )
        assert CONDITION.text in prompt
        assert CONDITION.expected in prompt


# ---------------------------------------------------------------------------
# Part 3 — the evidence carries the criterion, expected beside actual
# ---------------------------------------------------------------------------


class TestEvidenceCarriesTheCriterion:
    def test_sidecar_records_criterion_and_expected_beside_actual(self, tmp_path: Path) -> None:
        page = MagicMock()
        tracker = EvidenceTracker(
            page,
            "test_tc01_04",
            "TC01.04",
            "S04",
            test_package_dir=tmp_path,
            criterion=CONDITION.text,
            criterion_expected=CONDITION.expected,
        )
        tracker.journey_hooked = True

        tracker._record_step(
            "assertion",
            "success message",
            locator="#cartModal",
            matched_text="Added to cart",
            fast_fail=True,
        )
        tracker.write(status="passed")

        payload = json.loads(tracker.sidecar_path.read_text(encoding="utf-8"))
        assert payload["test"]["criterion"] == CONDITION.text
        assert payload["test"]["expected"] == CONDITION.expected
        step = payload["steps"][0]
        assert step["criterion"] == CONDITION.text
        assert step["criterion_expected"] == CONDITION.expected
        assert step["result"]["expected"] == CONDITION.expected
        assert step["result"]["actual"] == "Added to cart"

    def test_generated_fixture_reads_criterion_from_the_module_mapping(self) -> None:
        marker = SimpleNamespace(kwargs={"condition_ref": "TC01.04", "story_ref": "S04"})
        module = SimpleNamespace(
            EVIDENCE_CRITERIA={
                "TC01.04": {"criterion": CONDITION.text, "expected": CONDITION.expected},
            }
        )
        request = SimpleNamespace(
            node=SimpleNamespace(get_closest_marker=lambda name: marker if name == "evidence" else None),
            module=module,
        )

        refs = generated_conftest._get_evidence_refs(cast("Any", request))

        assert refs.condition_ref == "TC01.04"
        assert refs.criterion == CONDITION.text
        assert refs.expected == CONDITION.expected

    def test_existing_mismatched_marker_ref_is_mapped_by_position(self) -> None:
        """A prebuilt skeleton marker TC-01 maps to condition TC-001's criterion (j-0617)."""
        import ast

        from src.orchestrator import TestOrchestrator
        from src.spec_analyzer import TestCondition

        condition = TestCondition(
            id="TC-001",
            type="happy_path",
            text="Open the Products page and verify the product list shows Blue Top.",
            expected="Meets acceptance criteria.",
            source="parity_gate_fixed",
        )
        code = (
            '@pytest.mark.evidence(condition_ref="TC-01", story_ref="S01")\n'
            "def test_01_products(page, evidence_tracker):\n"
            "    pass\n"
        )
        out = TestOrchestrator._inject_evidence_markers(code, [condition])
        criteria_map = None
        for node in ast.parse(out).body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "EVIDENCE_CRITERIA":
                        criteria_map = ast.literal_eval(node.value)
        assert criteria_map is not None
        assert criteria_map["TC-01"]["criterion"] == condition.text
        assert criteria_map["TC-001"]["criterion"] == condition.text

    def test_evidence_markers_inject_the_criterion_mapping_and_assembler_keeps_it(self) -> None:
        from src.test_structure_assembler import rebuild_test_structure

        code = '@pytest.mark.evidence(condition_ref="TC01.04", story_ref="S04")\ndef test_tc01_04(page, evidence_tracker):\n    pass\n'
        with_markers = TestOrchestrator._inject_evidence_markers(code, [CONDITION])

        assert "EVIDENCE_CRITERIA" in with_markers
        assert CONDITION.text in with_markers
        assert CONDITION.expected in with_markers
        rebuilt = rebuild_test_structure(with_markers)
        assert "EVIDENCE_CRITERIA" in rebuilt
        assert CONDITION.text in rebuilt


# ---------------------------------------------------------------------------
# Part 3 — the plan screen shows the resolved target beside the criterion
# ---------------------------------------------------------------------------


class TestPlanScreenShowsResolvedTarget:
    def _plan(self) -> TestPlan:
        return TestPlan.from_conditions(story_ref="s", sprint="Backlog", conditions=[CONDITION])

    def test_plan_rows_carry_the_resolved_target(self) -> None:
        rows = plan_rows_from_plan(self._plan(), resolved_targets={"TC01.04": "'#cartModal'"})
        assert rows[0]["resolved_target"] == "'#cartModal'"
        assert rows[0]["text"] == CONDITION.text

    def test_resolved_targets_map_a_verdict_by_condition_ref(self) -> None:
        verdicts = [
            {
                "test_name": "test_tc01_04_add_blue_top_to_cart",
                "status": "verified_by_element",
                "checked": "'#cartModal'",
                "reason": "",
            }
        ]
        targets = resolved_targets_from_verdicts(self._plan(), verdicts)
        assert targets == {"TC01.04": "'#cartModal'"}

    def test_an_unverified_verdict_shows_unverified_and_its_reason(self) -> None:
        verdicts = [
            {
                "test_name": "test_tc01_04_add_blue_top_to_cart",
                "status": "unverified",
                "checked": "'#success-subscribe'",
                "reason": "element may not match the criterion",
            }
        ]
        targets = resolved_targets_from_verdicts(self._plan(), verdicts)
        assert "#success-subscribe" in targets["TC01.04"]
