"""Phase 6e — usage meter + free-tier cap tests.

Hermetic: monthly run counts from a seeded run_results.sqlite, export ledger,
storage accounting, free-tier hard stop + upgrade prompt, paid-tier no-cap,
env overrides (AITEST_FREE_TIER_RUNS / AITEST_ENFORCE_FREE_TIER).
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from src.usage_meter import (
    FreeTierLimitError,
    UsageMeter,
    UsageSummary,
    free_tier_limit_line,
    free_tier_line,
    monthly_window,
)


@pytest.fixture(autouse=True)
def _no_real_licence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer machine may hold a real Pro licence; these tests need free."""
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))


def _now() -> datetime:
    return datetime.now(UTC)


def _seed_run_db(db_path: Path, count: int, *, days_ago: int = 0, run_id_offset: int = 0) -> None:
    """Create a run_results.sqlite with `count` runs at `days_ago` ago."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, test_package TEXT, total INTEGER, "
        "passed INTEGER, failed INTEGER, skipped INTEGER, errors INTEGER, duration REAL, "
        "raw_output TEXT, created_at TEXT)"
    )
    ts = (_now() - timedelta(days=days_ago)).isoformat()
    for i in range(count):
        conn.execute(
            "INSERT INTO runs (run_id, test_package, total, passed, failed, skipped, errors, duration, raw_output, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"run-{i + run_id_offset}", f"pkg-{i}", 1, 1, 0, 0, 0, 1.0, "", ts),
        )
    conn.commit()
    conn.close()


def _meter(tmp_path: Path, **kw: Any) -> UsageMeter:
    env = {"AITEST_ENFORCE_FREE_TIER": "1", **kw.pop("env", {})}
    return UsageMeter(
        run_db_path=tmp_path / "run_results.sqlite",
        ledger_path=tmp_path / "evidence" / ".usage_ledger.json",
        storage_root=tmp_path,
        env=env,
        **kw,
    )


def test_monthly_window_shape() -> None:
    start, end = monthly_window()
    assert start < end
    assert start.endswith("+00:00") or "Z" in start


def test_count_runs_this_month(tmp_path: Path) -> None:
    db = tmp_path / "run_results.sqlite"
    _seed_run_db(db, 3)
    m = _meter(tmp_path)
    assert m.count_runs_this_month(_now()) == 3


def test_runs_outside_window_excluded(tmp_path: Path) -> None:
    db = tmp_path / "run_results.sqlite"
    _seed_run_db(db, 2, days_ago=0)
    _seed_run_db(db, 5, days_ago=45, run_id_offset=100)
    m = _meter(tmp_path)
    assert m.count_runs_this_month(_now()) == 2


def test_no_run_db_counts_zero(tmp_path: Path) -> None:
    m = _meter(tmp_path)
    assert m.summary().runs_used == 0


def test_export_ledger_roundtrip(tmp_path: Path) -> None:
    m = _meter(tmp_path)
    m.record_export("csv", "evidence/failed.csv")
    m.record_export("ndjson", "evidence/all.ndjson")
    assert m.count_exports_this_month(_now()) == 2
    assert m.summary().exports_used == 2


def test_export_outside_window_excluded(tmp_path: Path) -> None:
    m = _meter(tmp_path)
    m.record_export("csv", "old.csv")
    # Backdate the ledger entry to 45 days ago.
    ledger = tmp_path / "evidence" / ".usage_ledger.json"
    data = json.loads(ledger.read_text(encoding="utf-8"))
    data["exports"][0]["at"] = (_now() - timedelta(days=45)).isoformat()
    ledger.write_text(json.dumps(data), encoding="utf-8")
    assert m.count_exports_this_month(_now()) == 0


def test_free_tier_hard_stop(tmp_path: Path) -> None:
    db = tmp_path / "run_results.sqlite"
    _seed_run_db(db, 5)  # at the limit (AITEST_FREE_TIER_RUNS=5)
    m = _meter(tmp_path)
    with pytest.raises(FreeTierLimitError) as exc:
        m.assert_run_allowed()
    assert "buy a licence at tancat.dev" in exc.value.upgrade_prompt.lower()
    assert "page object model mode" in exc.value.upgrade_prompt.lower()
    assert exc.value.run_remaining == 0


def test_free_tier_runs_remaining(tmp_path: Path) -> None:
    db = tmp_path / "run_results.sqlite"
    _seed_run_db(db, 3)
    m = _meter(tmp_path)
    m.assert_run_allowed()  # 2 remaining — allowed
    summary = m.summary()
    assert summary.runs_remaining == 2


def test_free_tier_cap_configurable(tmp_path: Path) -> None:
    db = tmp_path / "run_results.sqlite"
    _seed_run_db(db, 3)
    m = _meter(tmp_path, env={"AITEST_FREE_TIER_RUNS": "2"})
    with pytest.raises(FreeTierLimitError):
        m.assert_run_allowed()
    m2 = _meter(tmp_path, env={"AITEST_FREE_TIER_RUNS": "6"})
    m2.assert_run_allowed()  # 3 < 6


def test_enforcement_off_disables_cap(tmp_path: Path) -> None:
    db = tmp_path / "run_results.sqlite"
    _seed_run_db(db, 100)
    m = _meter(tmp_path, env={"AITEST_ENFORCE_FREE_TIER": "0"})
    m.assert_run_allowed()  # no hard stop


def _paid_license(monkeypatch: pytest.MonkeyPatch, tier: str = "pro") -> None:
    """An activated licence key cached on this machine (2026-11-26).

    No network: the meter reads the cache, and a paid deployment must never need the
    relay to count its runs.
    """
    import json
    from datetime import date

    path = Path(tempfile.mkdtemp()) / "licence.json"
    created = date.today().isoformat()
    path.write_text(
        json.dumps(
            {
                "key": "00000-00000-00000-00000-00000",
                "instance_id": "lki_test",
                "instance_name": "test",
                "status": "active",
                "created_at": f"{created}T00:00:00+00:00",
                "expires_at": "",
                "activation_limit": 1,
                "last_checked": f"{created}T00:00:00+00:00",
                "tier": tier,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
    for legacy in ("AITEST_LICENSE_KEY", "AITEST_LICENSE_FILE"):
        monkeypatch.delenv(legacy, raising=False)


def test_paid_tier_has_no_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _paid_license(monkeypatch, tier="pro")
    db = tmp_path / "run_results.sqlite"
    _seed_run_db(db, 1000)
    m = _meter(tmp_path)
    m.assert_run_allowed()  # pro tier — no free-tier cap
    assert m.summary().runs_limit is None


def test_storage_bytes(tmp_path: Path) -> None:
    (tmp_path / "generated_tests").mkdir(parents=True, exist_ok=True)
    (tmp_path / "generated_tests" / "a.py").write_text("x" * 100, encoding="utf-8")
    (tmp_path / "evidence").mkdir(parents=True, exist_ok=True)
    (tmp_path / "evidence" / "b.json").write_text("y" * 50, encoding="utf-8")
    m = _meter(tmp_path)
    assert m.storage_bytes() == 150


def test_summary_json_shape(tmp_path: Path) -> None:
    db = tmp_path / "run_results.sqlite"
    _seed_run_db(db, 2)
    m = _meter(tmp_path)
    d = m.summary().to_dict()
    assert d["runs"]["used"] == 2
    assert d["runs"]["limit"] == 5
    assert d["runs"]["remaining"] == 3
    assert d["tier"] == "free"
    assert "storage_bytes" in d


def _summary(**overrides: Any) -> UsageSummary:
    values: dict[str, Any] = {
        "tier": "free",
        "license_status": "unlicensed",
        "windows_start": "2025-12-13T00:00:00+00:00",
        "windows_end": "2026-01-12T00:00:00+00:00",
        "runs_used": 3,
        "runs_limit": 5,
        "exports_used": 2,
        "exports_limit": 3,
        "next_run_free_at": "2026-01-12T00:00:00+00:00",
        "next_export_free_at": "2026-01-14T00:00:00+00:00",
    }
    values.update(overrides)
    return UsageSummary(**values)


def test_the_free_tier_defaults_are_five_runs_and_three_exports(tmp_path: Path) -> None:
    meter = _meter(tmp_path)
    assert meter.runs_limit == 5
    assert meter.exports_limit == 3


def test_the_sidebar_line_shows_what_is_left_and_when_it_returns() -> None:
    line = free_tier_line(_summary())
    assert "2 of 5 runs left" in line
    assert "1 of 3 evidence exports left" in line
    assert "next free run slot returns on 12 january" in line.lower()
    assert "next free export slot returns on 14 january" in line.lower()


def test_the_sidebar_line_is_silent_on_a_paid_tier() -> None:
    assert free_tier_line(_summary(tier="pro", runs_limit=None, exports_limit=None)) == ""


def test_the_limit_line_names_the_return_date_and_what_pro_changes() -> None:
    line = free_tier_limit_line(_summary(runs_used=5, exports_used=3))
    assert "Your next free run returns on 12 January" in line
    assert "your next free export returns on 14 January" in line
    assert "Buy a licence at tancat.dev" in line
    assert "Jira-ready Markdown report, Page Object Model mode and CI runs" in line


def test_the_summary_fills_in_when_the_next_slot_returns(tmp_path: Path) -> None:
    db = tmp_path / "run_results.sqlite"
    _seed_run_db(db, 2)
    summary = _meter(tmp_path).summary()
    assert summary.next_run_free_at, "a used counter must say when its next slot returns"


def test_export_gate_jira_only_on_free(tmp_path: Path) -> None:
    m = _meter(tmp_path)
    # Core formats always pass; they are not gated at all.
    m.assert_export_allowed("csv")
    m.assert_export_allowed("json")
    # Jira is Pro-only: refused at once on free, with no free allowance.
    with pytest.raises(FreeTierLimitError):
        m.assert_export_allowed("jira")


def test_export_never_blocked_on_paid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _paid_license(monkeypatch, tier="self-serve")
    m = _meter(tmp_path)
    for _ in range(100):
        m.record_export("jira", "r.html")
    m.assert_export_allowed("jira")  # self-serve grants jira_export → no cap
