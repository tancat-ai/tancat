"""Serialization utilities for evidence sidecar files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"


class EvidenceSerializer:
    """Read and write evidence JSON sidecar files."""

    @staticmethod
    def serialize(
        *,
        test_name: str,
        condition_ref: str,
        story_ref: str,
        status: str,
        page_url: str,
        run_history: dict[str, int],
        steps: list[dict[str, Any]],
        page_expectations: list[dict[str, Any]] | None = None,
        duration_s: float = 0.0,
        verification: dict[str, Any] | None = None,
        selector_reuses: list[dict[str, Any]] | None = None,
        journey: dict[str, Any] | None = None,
        criterion: str = "",
        criterion_expected: str = "",
        run_id: str = "",
        started_at: str = "",
        finished_at: str = "",
        skip_reason: str = "",
        outcome: str = "",
        verdict: dict[str, Any] | None = None,
    ) -> str:
        """Return JSON payload for an evidence sidecar.

        B-100: ``verification`` is the emit-time verdict for this test
        (``verified_by_element`` / ``verified_by_page_arrival`` / ``unverified``
        plus a reason), written under ``test.verification``. Empty when the
        test package carried no ``verification_strength.json``.

        t-1656: ``selector_reuses`` are the fields this plan bound to more than one
        criterion, written under ``test.selector_reuses`` with the sentence the
        report quotes. Empty for a plan with no reuse and for an older package.
        """
        return json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "run_id": run_id,
                "started_at": started_at,
                "finished_at": finished_at,
                "timestamp": finished_at or started_at,
                "test": {
                    "name": test_name,
                    "condition_ref": condition_ref,
                    "story_ref": story_ref,
                    "status": status,
                    "outcome": outcome or status,
                    "duration_s": round(duration_s, 3),
                    "criterion": criterion,
                    "expected": criterion_expected,
                    "skip_reason": skip_reason,
                    "verdict": verdict or {},
                    "verification": verification or {},
                    "verification_scope": "generation-time",
                    "selector_reuses": selector_reuses or [],
                },
                "page": {"url": page_url},
                "run_history": run_history,
                "steps": steps,
                # t-0929: the page the assertion expected, the observed step it
                # was checked against, its timestamp, and which producer chose
                # the candidate. Empty for older packages.
                "page_expectations": page_expectations or [],
                # t-1063: what failed and what the journey did afterwards, so the
                # report can name it. Empty for a clean test and for older
                # packages.
                "journey": journey or {},
            },
            indent=2,
            ensure_ascii=False,
        )

    @staticmethod
    def load(sidecar_path: Path) -> dict[str, Any]:
        """Load and return sidecar contents."""
        return json.loads(sidecar_path.read_text(encoding="utf-8"))

    @staticmethod
    def load_run_history(sidecar_path: Path) -> dict[str, int]:
        """Extract run history from a sidecar file."""
        data = EvidenceSerializer.load(sidecar_path)
        return data.get("run_history", {"total_runs": 0, "passed_runs": 0, "failed_runs": 0})

    @staticmethod
    def load_steps(sidecar_path: Path) -> list[dict[str, Any]]:
        """Extract steps from a sidecar file."""
        data = EvidenceSerializer.load(sidecar_path)
        return data.get("steps", [])

    @staticmethod
    def validate(payload: dict[str, Any]) -> bool:
        """Check that required keys are present."""
        return all(k in payload for k in ("schema_version", "test", "steps"))
