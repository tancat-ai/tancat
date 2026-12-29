"""t-1708: the update window decides WHICH VERSIONS RUN, not what a version may do.

The owner, 2026-12-10: *they keep the updates they've got and they keep what they've
paid for.* The buyer pays for one version plus 12 months of updates, so:

- a licence whose window has **closed** keeps its **full tier** for the version it
  holds - unlimited runs, Jira export - and a release published after the window
  **refuses to run**, naming the release date it compared and the window end it used;
- a key the **store** disables or expires still drops to the free tier: that is the
  store ending the entitlement, not our year of updates (j-0377's path, unchanged);
- a **free** install has the free limits.

Every assertion reads the one decision: ``license_status()`` (and the two surfaces
that consume it - the usage meter and the sidebar), plus ``startup_check`` for the
refusal. Nothing here calls the network.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.licensing import entitlement
from src.licensing.license import effective_tier, feature_enabled, license_status
from src.licensing.window import WINDOW_MONTHS, add_months, release_date


def _write(
    path: Path,
    *,
    created_at: str,
    status: str = "active",
    key: str = "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
    expires_at: str = "",
) -> None:
    path.write_text(
        json.dumps(
            {
                "key": key,
                "instance_id": "lki_testinstance000000000000",
                "instance_name": "ci-runner",
                "status": status,
                "created_at": created_at,
                "expires_at": expires_at,
                "activation_limit": 1,
                "last_checked": created_at,
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def licence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "licence.json"
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
    monkeypatch.setattr(entitlement, "default_last_run_path", lambda: tmp_path / "last_run.json")
    return path


def _purchase_date_for(window_end: date) -> date:
    """A purchase date whose window ends on *window_end*."""
    return add_months(window_end, -WINDOW_MONTHS)


def _closed_window() -> tuple[date, date]:
    """(window_end, a build released inside it) - the window closed after that build."""
    build = release_date()
    window_end = build - timedelta(days=30)
    return window_end, build - timedelta(days=60)


def _inside_window_start() -> str:
    return f"{add_months(release_date(), -1).isoformat()}T09:00:00.000Z"


class TestTheWindowClosedAndTheBuildIsInside:
    """Rule 1: the buyer keeps what they paid for, on the version they hold."""

    def test_the_tier_stays_pro_and_nothing_is_limited(self, licence: Path) -> None:
        window_end, build = _closed_window()
        _write(licence, created_at=f"{_purchase_date_for(window_end).isoformat()}T09:00:00.000Z")

        result = license_status(build_date=build)

        assert result.status == "valid"
        assert result.tier == "pro", "a closed window does not take the paid features away"
        assert result.may_run is True, "the held version is inside the window and runs"
        assert result.usable is True
        assert result.window_end == window_end.isoformat()

    def test_the_meter_has_no_limits_and_the_features_are_granted(self, licence: Path) -> None:
        from src.usage_meter import UsageMeter

        window_end, build = _closed_window()
        _write(licence, created_at=f"{_purchase_date_for(window_end).isoformat()}T09:00:00.000Z")

        assert license_status(build_date=build).tier == "pro"
        assert effective_tier() == "pro"
        assert feature_enabled("jira_export") is True
        assert UsageMeter().runs_limit is None
        assert UsageMeter().exports_limit is None

    def test_the_sentence_is_the_active_one_not_a_downgrade(self, licence: Path) -> None:
        window_end, build = _closed_window()
        _write(licence, created_at=f"{_purchase_date_for(window_end).isoformat()}T09:00:00.000Z")

        headline = license_status(build_date=build).headline

        assert headline == "Licence key active - Pro tier."
        assert "free limits" not in headline


class TestTheWindowClosedAndTheBuildIsNewer:
    """Rule 2: a release published after the window refuses to run, and says why."""

    def test_the_build_is_refused_and_the_message_names_both_dates(self, licence: Path) -> None:
        window_end, _ = _closed_window()
        _write(licence, created_at=f"{_purchase_date_for(window_end).isoformat()}T09:00:00.000Z")
        newer_build = window_end + timedelta(days=1)

        result = license_status(build_date=newer_build)

        assert result.may_run is False
        assert result.usable is False
        assert result.tier == "pro", "the licence keeps its tier - the build is what may not run"
        assert newer_build.isoformat() in result.reason, "the refusal names the release date it compared"
        assert window_end.isoformat() in result.reason, "the refusal names the window end it used"
        assert "Buy the update, or reinstall the version you own" in result.reason

    def test_the_startup_gate_refuses_the_same_build(self, licence: Path) -> None:
        window_end, _ = _closed_window()
        _write(licence, created_at=f"{_purchase_date_for(window_end).isoformat()}T09:00:00.000Z")
        newer_build = window_end + timedelta(days=1)

        decision = entitlement.startup_check(build_date=newer_build)

        assert decision.allowed is False
        assert decision.message == license_status(build_date=newer_build).reason


class TestTheWindowIsOpen:
    """Rule 3: inside the window the licence is Pro and every build runs."""

    def test_pro_and_unlimited(self, licence: Path) -> None:
        from src.usage_meter import UsageMeter

        _write(licence, created_at=_inside_window_start())

        result = license_status()

        assert result.status == "valid"
        assert result.tier == "pro"
        assert result.may_run is True
        assert UsageMeter().runs_limit is None
        assert UsageMeter().exports_limit is None
        assert result.headline == "Licence key active - Pro tier."
        assert "updates to" not in result.headline.lower()


class TestTheStoreEndedTheEntitlement:
    """Rule 4: the store's word still drops the tier - j-0377's path, unchanged."""

    @pytest.mark.parametrize("status", ["disabled", "expired"])
    def test_a_key_the_store_ends_drops_to_free_with_the_free_limits(
        self, licence: Path, monkeypatch: pytest.MonkeyPatch, status: str
    ) -> None:
        from src.usage_meter import UsageMeter

        monkeypatch.delenv("AITEST_FREE_TIER_RUNS", raising=False)
        monkeypatch.delenv("AITEST_FREE_TIER_EXPORTS", raising=False)
        _write(licence, created_at=_inside_window_start(), status=status)

        result = license_status()

        assert result.status == "valid", "the key itself is not in doubt"
        assert result.tier == "free"
        assert result.may_run is True, "the product still runs, on the free tier"
        assert status in result.reason
        meter = UsageMeter()
        assert meter.runs_limit == 5
        assert meter.exports_limit == 3


class TestTheStoreEndedItAndTheBuildIsNewer:
    """t-1721 (B1): the ruling, written down and pinned.

    A store-disabled key answers before the window is consulted, so it also runs a
    build released after the window end. That is deliberate: a free user has no update
    window at all, and may run any version with the free limits. Nothing paid leaks -
    the tier is free. The window only governs a licence that still buys updates.
    """

    def test_a_store_disabled_key_runs_a_build_past_the_window_on_the_free_tier(
        self, licence: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.usage_meter import UsageMeter

        monkeypatch.delenv("AITEST_FREE_TIER_RUNS", raising=False)
        monkeypatch.delenv("AITEST_FREE_TIER_EXPORTS", raising=False)
        # Window ended 2026-01-01; the build is newer; the store disabled the key.
        _write(licence, created_at="2025-01-01T00:00:00+00:00", status="disabled")

        result = license_status(build_date=date(2026, 11, 29))

        assert result.tier == "free", "the disabled key gives the free tier"
        assert result.may_run is True, "a free user has no window, so any version may run"
        assert result.kind == "store"
        assert "disabled" in result.reason
        meter = UsageMeter()
        assert meter.runs_limit == 5
        assert meter.exports_limit == 3


class TestTheKeysOwnExpiry:
    """t-1691 (ported from j-0377): the store's expiry lowers the tier, alone.

    Nothing re-asks the store between updates, so a cached ``status`` of ``active``
    can outlive the key's own ``expires_at``. That key kept Pro with no limits before
    this; it now answers free with the free limits, like a store-ended key.
    """

    def test_a_key_past_its_own_expiry_drops_the_tier_and_names_the_date(self, licence: Path) -> None:
        _write(
            licence,
            created_at="2026-06-01T00:00:00+00:00",
            expires_at="2026-11-01T00:00:00Z",
        )

        result = license_status(today=date(2026, 12, 10))

        assert result.status == "valid", "the key itself is not in doubt"
        assert result.tier == "free"
        assert result.kind == "expiry"
        assert "expired on 2026-11-01" in result.reason

    def test_the_meter_applies_the_free_limits(self, licence: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.usage_meter import UsageMeter

        monkeypatch.delenv("AITEST_FREE_TIER_RUNS", raising=False)
        monkeypatch.delenv("AITEST_FREE_TIER_EXPORTS", raising=False)
        _write(licence, created_at="2026-06-01T00:00:00+00:00", expires_at="2026-11-01T00:00:00Z")

        meter = UsageMeter()

        assert license_status(today=date(2026, 12, 10)).tier == "free"
        assert meter.runs_limit == 5
        assert meter.exports_limit == 3
        assert meter.summary().tier == "free"

    def test_an_expiry_never_blocks_a_version(self, licence: Path) -> None:
        """The expiry lowers the tier; only the window may stop a build (t-1708)."""
        _write(licence, created_at="2026-06-01T00:00:00+00:00", expires_at="2026-11-01T00:00:00Z")

        result = license_status(today=date(2026, 12, 10))

        assert result.tier == "free"
        assert result.may_run is True

    def test_a_key_expiring_today_is_still_inside(self, licence: Path) -> None:
        """The expiry date is the last day the key counts, not the first it does not."""
        _write(licence, created_at="2026-06-01T00:00:00+00:00", expires_at="2026-06-01")

        assert license_status(today=date(2026, 6, 1)).tier == "pro"

    def test_a_future_expiry_keeps_pro(self, licence: Path) -> None:
        _write(licence, created_at="2026-06-01T00:00:00+00:00", expires_at="2027-06-01T00:00:00Z")

        assert license_status(today=date(2026, 12, 10)).tier == "pro"

    def test_an_empty_expiry_is_a_key_that_does_not_expire(self, licence: Path) -> None:
        _write(licence, created_at="2026-06-01T00:00:00+00:00", expires_at="")

        assert license_status(today=date(2026, 12, 10)).tier == "pro"

    def test_a_nonsense_expiry_is_not_read_as_permission_or_refusal(self, licence: Path) -> None:
        """An unparseable date is unknown, and unknown is not expired."""
        _write(licence, created_at="2026-06-01T00:00:00+00:00", expires_at="not-a-date")

        assert license_status(today=date(2026, 12, 10)).tier == "pro"

    def test_the_cli_status_line_reports_the_same_tier(self, licence: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """The CLI must not print the raw cached tier beside a meter that says free."""
        from src.cli import main as cli_main

        _write(licence, created_at="2026-06-01T00:00:00+00:00", expires_at="2020-01-01")

        assert cli_main.main(["licence", "status"]) == 0
        out = capsys.readouterr().out
        assert "Tier:         free" in out
        assert "Why:" in out
        assert "expired on 2020-01-01" in out


class TestBothRulesAtOnce:
    """t-1691 + t-1708: a closed window AND a passed expiry - the tier and the build.

    The two rules are independent, so this licence answers both facts: the tier is
    free (the key expired) and the build is refused (the window closed before it).
    No test on either branch covered the combination.
    """

    def test_a_closed_window_and_a_passed_expiry_give_free_and_refuse_the_build(
        self, licence: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.usage_meter import UsageMeter

        monkeypatch.delenv("AITEST_FREE_TIER_RUNS", raising=False)
        monkeypatch.delenv("AITEST_FREE_TIER_EXPORTS", raising=False)
        # Window: 2025-01-01 + 12 months = 2026-01-01, before this build.
        _write(licence, created_at="2025-01-01T00:00:00+00:00", expires_at="2025-06-01T00:00:00Z")
        build = date(2026, 11, 29)

        result = license_status(build_date=build, today=date(2026, 12, 10))

        assert result.tier == "free", "the expiry lowers the tier"
        assert result.may_run is False, "the window refuses the build"
        assert result.kind == "expiry+window"
        assert "expired on 2025-06-01" in result.reason
        assert "released on 2026-11-29" in result.reason
        assert "year of updates ended on 2026-01-01" in result.reason

        meter = UsageMeter()
        assert meter.runs_limit == 5
        assert meter.exports_limit == 3
        assert meter.summary().tier == "free"

    def test_the_doctor_reads_both_facts_too(self, licence: Path) -> None:
        from src.doctor import check_licence
        from src.licensing.entitlement import resolve

        _write(licence, created_at="2025-01-01T00:00:00+00:00", expires_at="2025-06-01T00:00:00Z")

        check = check_licence(resolve(), date(2026, 11, 29))

        assert check.ok is False
        assert "expired on 2025-06-01" in check.detail


class TestTheFreeTier:
    """Rule 5: no licence at all is the free tier, with the free limits."""

    def test_a_free_install_has_the_free_limits(self, licence: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.usage_meter import UsageMeter

        monkeypatch.delenv("AITEST_FREE_TIER_RUNS", raising=False)
        monkeypatch.delenv("AITEST_FREE_TIER_EXPORTS", raising=False)

        result = license_status()

        assert result.status == "unlicensed"
        assert result.tier == "free"
        assert result.may_run is True
        assert UsageMeter().runs_limit == 5
        assert UsageMeter().exports_limit == 3


class TestOneDecision:
    """Rule 6: every surface reads the same answer, or none of them is trustworthy."""

    def test_a_closed_window_inside_it_reads_pro_everywhere(self, licence: Path) -> None:
        from src.doctor import check_licence
        from src.licensing.entitlement import resolve

        window_end, build = _closed_window()
        _write(licence, created_at=f"{_purchase_date_for(window_end).isoformat()}T09:00:00.000Z")

        result = license_status(build_date=build)
        check = check_licence(resolve(), build)

        assert result.tier == "pro"
        assert check.ok is True, check.detail
        assert "inside that window" in check.detail

    def test_a_newer_build_reads_refused_everywhere(self, licence: Path) -> None:
        from src.doctor import check_licence
        from src.licensing.entitlement import resolve

        window_end, _ = _closed_window()
        _write(licence, created_at=f"{_purchase_date_for(window_end).isoformat()}T09:00:00.000Z")
        newer_build = window_end + timedelta(days=1)

        result = license_status(build_date=newer_build)
        check = check_licence(resolve(), newer_build)

        assert result.may_run is False
        assert check.ok is False
        assert check.detail == result.reason, "doctor repeats the decision's own sentence"
        assert check.fix.startswith("Renew at https://tancat.dev/#pricing")


class TestReleaseDateFromTheBuild:
    """Rule 3 of the brief: the date comes from the build, never from a typed string."""

    def test_a_stamped_build_date_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.licensing import window

        monkeypatch.setenv(window.BUILD_DATE_ENV, "2027-02-03")
        window._RELEASE_DATE_CACHE.clear()

        assert window.release_date() == date(2027, 2, 3)
        window._RELEASE_DATE_CACHE.clear()

    def test_an_unusable_stamp_falls_through_to_the_build(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.licensing import window

        monkeypatch.setenv(window.BUILD_DATE_ENV, "not-a-date")
        monkeypatch.setattr(window, "_date_from_git", lambda version, root=None: None)
        window._RELEASE_DATE_CACHE.clear()

        assert window.release_date() == window.RELEASE_DATE
        window._RELEASE_DATE_CACHE.clear()

    def test_a_source_checkout_reads_the_release_tag(self) -> None:
        """This checkout has a tag for its version, so the date is the tag's, not the constant."""
        from src.licensing import window

        window._RELEASE_DATE_CACHE.clear()
        found = window.release_date()
        window._RELEASE_DATE_CACHE.clear()

        assert isinstance(found, date)
        assert found >= window.RELEASE_DATE, "the tag is at least as new as the recorded date"
