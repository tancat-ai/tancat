"""Per-deployment usage meter + free-tier cap (Phase 6e, spec §5.5).

A "run" = one pytest execution of a generated package (the value moment). The
meter reads the **existing** ``evidence/run_results.sqlite`` (every execution is
in the ``run_executions`` ledger, with an old ``runs`` row counted once until
back-filled) plus a small local ledger for **evidence exports** (which had no
persisted record). Storage used is computed
on demand from the workspace. LLM tokens are reported as ``None`` (the customer
may run a provider that reports no ``usage`` — §9 Q6 accepts unknown).

Free tier: N runs + M evidence exports per 30 days. At the limit, new **runs**
block with an upgrade prompt; evidence **exports** block the non-core formats
(CSV/NDJSON/JUnit are core; the Jira-ready Markdown report is the gated one - a clear, honest
line). Configuration, all local, no network:

- ``AITEST_FREE_TIER_RUNS`` (default 5) — monthly run cap on the free tier.
- ``AITEST_FREE_TIER_EXPORTS`` (default 3) — monthly evidence-export cap.
- ``AITEST_ENFORCE_FREE_TIER=0`` — disable the hard stop (self-hoster override).
- ``AITEST_GRACE_DAYS`` is handled by the license layer.

The gate never fires for paid tiers (a valid license's tier has no caps).

The same entitlement helper also gates POM mode (the Pro ``pom`` claim) through
:func:`pom_allowed` / :func:`pom_refusal`, so every surface reads one answer.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.licensing.license import effective_tier, license_status
from src.licensing.tiers import is_paid_tier, limit_for

logger = logging.getLogger(__name__)

__all__ = [
    "JIRA_REQUIRES_PRO_MESSAGE",
    "POM_REQUIRES_PRO_MESSAGE",
    "FreeTierLimitError",
    "UsageMeter",
    "UsageSummary",
    "free_tier_limit_line",
    "free_tier_line",
    "jira_key_allowed",
    "monthly_window",
    "pom_allowed",
    "pom_refusal",
]


def monthly_window(now: datetime | None = None) -> tuple[str, str]:
    """Return (start_iso, end_iso) of the current 30-day usage window (UTC)."""
    end = now or datetime.now(UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    start = end - timedelta(days=30)
    return start.isoformat(), end.isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


_UPGRADE_PROMPT = (
    "Buy a licence at tancat.dev to remove the cap and add the Jira-ready Markdown report, "
    "Page Object Model mode and CI runs."
)

#: The one sentence every surface shows when POM mode is asked for on a licence
#: without the Pro ``pom`` claim.
POM_REQUIRES_PRO_MESSAGE = (
    "Page Object Model mode is a Pro feature. Buy a licence at tancat.dev, then run 'tancat licence activate <KEY>'."
)

#: The one sentence every surface shows for the Pro-only Jira project key.
#: Neutral wording: the CLI menu and the UI show the same sentence, and it names
#: no screen that only the browser UI has.
JIRA_REQUIRES_PRO_MESSAGE = "The Jira-ready Markdown report is a Pro feature. Buy a licence at tancat.dev to use it."

#: The one sentence for the Pro-only local headless commands (``tancat run`` and
#: ``tancat run-tests``). Free keeps the interactive CLI and the browser UI.
CI_REQUIRES_PRO_MESSAGE = (
    "This command needs a Pro licence. Buy a licence at tancat.dev, then run 'tancat licence activate <KEY>'."
)


def ci_runs_allowed() -> bool:
    """True when the local headless commands may run: a valid Pro licence.

    ``tancat run`` and ``tancat run-tests`` are Pro-only. The internal
    ``AITEST_SELF_TEST=1`` path is set by the Action's own entrypoint in its
    hermetic self-test mode only; ``AITEST_ENFORCE_FREE_TIER=0`` remains the
    self-hoster override used by the existing gates.
    """
    if os.environ.get("AITEST_ENFORCE_FREE_TIER", "1") == "0":
        return True
    if os.environ.get("AITEST_SELF_TEST", "") == "1":
        return True
    from src.licensing.license import license_status

    status = license_status()
    return status.may_run and "ci_runs" in status.claims


def ci_runs_refusal() -> str:
    """The sentence that refuses a local headless run without Pro, or "" when allowed."""
    return "" if ci_runs_allowed() else CI_REQUIRES_PRO_MESSAGE


def jira_key_allowed() -> bool:
    """True when the Jira project key may be shown, edited or used.

    Same gate as the UI field and the Jira-ready Markdown export: the Pro
    ``jira_export`` claim, or the self-hoster ``AITEST_ENFORCE_FREE_TIER=0``
    override. A stale saved key never unlocks the menu item on Free.
    """
    if os.environ.get("AITEST_ENFORCE_FREE_TIER", "1") == "0":
        return True
    from src.licensing.license import feature_enabled

    return feature_enabled("jira_export")


def pom_allowed() -> bool:
    """True when POM mode may run under this deployment's licence.

    Page Object Model is the Pro ``pom`` claim, read through the one entitlement
    helper (``feature_enabled``) - not a second tier check. ``AITEST_ENFORCE_FREE_TIER=0``
    is the self-hoster override the Jira gate already honours.
    """
    if os.environ.get("AITEST_ENFORCE_FREE_TIER", "1") == "0":
        return True
    from src.licensing.license import feature_enabled

    return feature_enabled("pom")


def pom_refusal() -> str:
    """The sentence that refuses POM on a licence without the claim, or "" when allowed."""
    return "" if pom_allowed() else POM_REQUIRES_PRO_MESSAGE


class FreeTierLimitError(RuntimeError):
    """Raised when a free-tier run/export cap is exceeded and enforcement is on."""

    def __init__(self, message: str, *, run_remaining: int = 0, export_remaining: int = 0) -> None:
        super().__init__(message)
        self.run_remaining = run_remaining
        self.export_remaining = export_remaining

    @property
    def upgrade_prompt(self) -> str:
        return _UPGRADE_PROMPT


@dataclass
class UsageSummary:
    """One view into the deployment's usage (the Usage panel / --json)."""

    tier: str
    license_status: str
    windows_start: str
    windows_end: str
    runs_used: int = 0
    runs_limit: int | None = None
    exports_used: int = 0
    exports_limit: int | None = None
    storage_bytes: int = 0
    llm_tokens: int | None = None
    enforcement_on: bool = True
    #: When the oldest run/export leaves the rolling 30-day window. Empty when
    #: that counter has no usage yet.
    next_run_free_at: str = ""
    next_export_free_at: str = ""

    @property
    def runs_remaining(self) -> int | None:
        if self.runs_limit is None:
            return None
        return max(0, self.runs_limit - self.runs_used)

    @property
    def exports_remaining(self) -> int | None:
        if self.exports_limit is None:
            return None
        return max(0, self.exports_limit - self.exports_used)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "license_status": self.license_status,
            "window_start": self.windows_start,
            "window_end": self.windows_end,
            "runs": {
                "used": self.runs_used,
                "limit": self.runs_limit,
                "remaining": self.runs_remaining,
                "next_free_at": self.next_run_free_at,
            },
            "evidence_exports": {
                "used": self.exports_used,
                "limit": self.exports_limit,
                "remaining": self.exports_remaining,
                "next_free_at": self.next_export_free_at,
            },
            "storage_bytes": self.storage_bytes,
            "llm_tokens": self.llm_tokens,
            "enforcement_on": self.enforcement_on,
        }


class UsageMeter:
    """Local usage accounting: executions (from run_results.sqlite), exports (ledger)."""

    def __init__(
        self,
        *,
        run_db_path: str | Path | None = None,
        ledger_path: str | Path | None = None,
        storage_root: str | Path | None = None,
        now: datetime | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        # Resolved lazily so a bare UsageMeter() works without storage config.
        self._run_db_path: Path | None = Path(run_db_path) if run_db_path else None
        self._ledger_path: Path | None = Path(ledger_path) if ledger_path else None
        self._storage_root: Path | None = Path(storage_root) if storage_root else None
        self._now = now
        self._env = env if env is not None else os.environ

    # -- paths ---------------------------------------------------------------
    def _db_path(self) -> Path:
        if self._run_db_path is not None:
            return self._run_db_path
        try:
            from src.storage import get_storage

            return get_storage().db_path()
        except Exception:  # pragma: no cover - fallback
            return Path("evidence/run_results.sqlite")

    def _ledger(self) -> Path:
        if self._ledger_path is not None:
            return self._ledger_path
        try:
            from src.storage import get_storage

            return get_storage().evidence_dir() / ".usage_ledger.json"
        except Exception:  # pragma: no cover - fallback
            return Path("evidence/.usage_ledger.json")

    def _root(self) -> Path:
        if self._storage_root is not None:
            return self._storage_root
        try:
            from src.storage import get_storage

            return get_storage().root
        except Exception:  # pragma: no cover - fallback
            return Path(".")

    # -- configuration -------------------------------------------------------
    def _int_env(self, key: str, default: int) -> int:
        try:
            return int(self._env.get(key, str(default)))
        except TypeError, ValueError:
            return default

    @property
    def runs_limit(self) -> int | None:
        tier = effective_tier()
        if is_paid_tier(tier):
            return None
        return self._int_env("AITEST_FREE_TIER_RUNS", limit_for("free", "runs_per_month", 5) or 5)

    @property
    def exports_limit(self) -> int | None:
        tier = effective_tier()
        if is_paid_tier(tier):
            return None
        return self._int_env("AITEST_FREE_TIER_EXPORTS", limit_for("free", "evidence_exports_per_month", 3) or 3)

    @property
    def enforcement_on(self) -> bool:
        return self._env.get("AITEST_ENFORCE_FREE_TIER", "1") != "0"

    # -- runs ----------------------------------------------------------------
    def count_runs_this_month(self, now: datetime | None = None) -> int:
        start_iso, _end = monthly_window(now or self._now)
        db = self._db_path()
        if not db.exists():
            return 0
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            try:
                return self._count_run_executions(conn, start_iso)
            finally:
                conn.close()
        except sqlite3.Error as exc:  # pragma: no cover - defensive
            logger.warning("UsageMeter cannot read run history at %s: %s", db, exc)
            return 0

    @staticmethod
    def _count_run_executions(conn: sqlite3.Connection, start_iso: str) -> int:
        """Count executions in the window, plus un-migrated legacy ``runs`` rows.

        t-2150: new DBs keep every execution in ``run_executions`` and the
        latest package snapshot in ``runs``. An old DB has no execution table
        (or old rows not yet back-filled): each such ``runs`` row counts once,
        never twice once an execution exists for its ``run_id``.
        """
        has_executions = (
            conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_executions'").fetchone()
            is not None
        )
        if not has_executions:
            row = conn.execute(
                "SELECT COUNT(*) FROM runs WHERE created_at >= ?",
                (start_iso,),
            ).fetchone()
            return int(row[0]) if row else 0
        row = conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM run_executions WHERE created_at >= ?)
                + (
                    SELECT COUNT(*) FROM runs r
                    WHERE r.created_at >= ?
                      AND NOT EXISTS (
                          SELECT 1 FROM run_executions e WHERE e.run_id = r.run_id
                      )
                )
            """,
            (start_iso, start_iso),
        ).fetchone()
        return int(row[0]) if row else 0

    # -- evidence exports (local ledger) --------------------------------------
    def _load_ledger(self) -> dict[str, Any]:
        path = self._ledger()
        if not path.exists():
            return {"exports": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and "exports" in data else {"exports": []}
        except OSError, ValueError:
            return {"exports": []}

    def _save_ledger(self, data: dict[str, Any]) -> None:
        path = self._ledger()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def record_export(self, format_name: str, output_path: str | Path = "", content_hash: str = "") -> None:
        """Record one successful evidence export in the local ledger.

        Idempotent within the rolling window: an export with the same format,
        destination and content hash as an entry already in the window adds
        nothing, so a retry or a rebuilt report does not spend the allowance
        (t-2152). A different format, destination or content is a new export,
        and an identical export after the old entry left the window counts anew.
        Entries written before content hashing carry no ``content_hash``; a
        keyed call never matches them.
        """
        data = self._load_ledger()
        exports = data.setdefault("exports", [])
        now = self._now or datetime.now(UTC)
        start_iso, _end = monthly_window(now)
        start_dt = _parse_iso(start_iso)
        new_key = (str(format_name), str(output_path), str(content_hash))
        for entry in exports:
            if not isinstance(entry, dict):
                continue
            at = _parse_iso(entry.get("at"))
            if at is None or start_dt is None or at < start_dt:
                continue
            existing_key = (
                str(entry.get("format", "")),
                str(entry.get("output", "")),
                str(entry.get("content_hash", "")),
            )
            if existing_key == new_key:
                return
        exports.append(
            {
                "format": format_name,
                "output": str(output_path),
                "content_hash": content_hash,
                "at": now.isoformat(),
            }
        )
        self._save_ledger(data)

    def count_exports_this_month(self, now: datetime | None = None) -> int:
        start, _end = monthly_window(now or self._now)
        start_dt = _parse_iso(start)
        count = 0
        for entry in self._load_ledger().get("exports", []):
            at = _parse_iso(entry.get("at"))
            if at is not None and start_dt is not None and at >= start_dt:
                count += 1
        return count

    def _oldest_run_at(self, now: datetime | None = None) -> datetime | None:
        """When the oldest run still inside the window happened, if any."""
        start_iso, _end = monthly_window(now or self._now)
        db = self._db_path()
        if not db.exists():
            return None
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            try:
                has_executions = (
                    conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_executions'").fetchone()
                    is not None
                )
                if has_executions:
                    row = conn.execute(
                        """
                        SELECT MIN(created_at) FROM (
                            SELECT created_at FROM run_executions WHERE created_at >= ?
                            UNION ALL
                            SELECT r.created_at FROM runs r
                            WHERE r.created_at >= ?
                              AND NOT EXISTS (
                                  SELECT 1 FROM run_executions e WHERE e.run_id = r.run_id
                              )
                        )
                        """,
                        (start_iso, start_iso),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT MIN(created_at) FROM runs WHERE created_at >= ?",
                        (start_iso,),
                    ).fetchone()
                return _parse_iso(row[0]) if row and row[0] else None
            finally:
                conn.close()
        except sqlite3.Error as exc:  # pragma: no cover - defensive
            logger.warning("UsageMeter cannot read run history at %s: %s", db, exc)
            return None

    def _oldest_export_at(self, now: datetime | None = None) -> datetime | None:
        """When the oldest export still inside the window happened, if any."""
        start, _end = monthly_window(now or self._now)
        start_dt = _parse_iso(start)
        times: list[datetime] = []
        for entry in self._load_ledger().get("exports", []):
            at = _parse_iso(entry.get("at"))
            if at is not None and start_dt is not None and at >= start_dt:
                times.append(at)
        return min(times) if times else None

    # -- storage --------------------------------------------------------------
    def storage_bytes(self) -> int:
        if self._storage_root is not None:
            from src.storage import LocalStorageBackend

            explicit = LocalStorageBackend(root=self._storage_root)
            dirs = [explicit.generated_tests_dir(), explicit.evidence_dir()]
        else:
            from src.storage import get_storage

            storage = get_storage()
            dirs = [storage.generated_tests_dir(), storage.runs_dir(), storage.evidence_dir()]
        total = 0
        for d in dirs:
            if not d.exists():
                continue
            for p in d.rglob("*"):
                try:
                    if p.is_file():
                        total += p.stat().st_size
                except OSError:  # pragma: no cover - race
                    pass
        return total

    # -- summary + gates -------------------------------------------------------
    def summary(self) -> UsageSummary:
        now = self._now or datetime.now(UTC)
        # The licence has no clock of its own: its status comes from the stored key
        # (2026-11-26), so only the usage window is measured against *now*.
        status = license_status()
        tier = effective_tier()
        start, end = monthly_window(now)
        oldest_run = self._oldest_run_at(now)
        oldest_export = self._oldest_export_at(now)
        return UsageSummary(
            tier=tier,
            license_status=status.status,
            windows_start=start,
            windows_end=end,
            runs_used=self.count_runs_this_month(now),
            runs_limit=self.runs_limit,
            exports_used=self.count_exports_this_month(now),
            exports_limit=self.exports_limit,
            storage_bytes=self.storage_bytes(),
            llm_tokens=None,
            enforcement_on=self.enforcement_on,
            next_run_free_at=(oldest_run + timedelta(days=30)).isoformat() if oldest_run else "",
            next_export_free_at=(oldest_export + timedelta(days=30)).isoformat() if oldest_export else "",
        )

    def assert_run_allowed(self) -> None:
        """Raise :class:`FreeTierLimitError` when a free-tier run is disallowed."""
        if not self.enforcement_on:
            return
        summary = self.summary()
        remaining = summary.runs_remaining
        if remaining is not None and remaining <= 0:
            reset_day = _day_month(summary.next_run_free_at)
            resets = f" Your next free run returns on {reset_day}." if reset_day else ""
            raise FreeTierLimitError(
                f"Free tier run limit reached ({summary.runs_used}/{summary.runs_limit} runs in the last 30 days)."
                f"{resets} {_UPGRADE_PROMPT}",
                run_remaining=remaining,
                export_remaining=summary.exports_remaining or 0,
            )

    def assert_export_allowed(self, format_name: str) -> None:
        """Refuse a paid-gated export when the deployment's tier does not grant it.

        **This is a packaging choice, not a security gate.** The product is
        source-available under BSL 1.1 and runs on the customer's own machine, so
        anyone can fork
        the code and remove this check. It exists so the paid tier means
        something - a nudge, not a lock.

        The Jira-ready Markdown report is the one paid-gated format and requires the ``jira_export``
        claim (Pro). It gets **no free allowance**: a free deployment is refused
        it outright, not merely once a monthly cap is spent. Every other format
        (HTML / CSV / NDJSON / JUnit) is free and always passes.
        """
        if not self.enforcement_on:
            return
        from src.licensing.license import feature_enabled

        if format_name.lower() not in ("jira",):
            # j-0311: the 10-a-month Free cap is a real cap, not a sentence. A Free
            # deployment that has spent it is refused every further export; a paid
            # tier has no limit here.
            summary = self.summary()
            if summary.exports_limit is not None and summary.exports_used >= summary.exports_limit:
                reset_day = _day_month(summary.next_export_free_at)
                resets = f" Your next free export returns on {reset_day}." if reset_day else ""
                raise FreeTierLimitError(
                    f"Free tier evidence-export limit reached "
                    f"({summary.exports_used}/{summary.exports_limit} exports in the last 30 days)."
                    f"{resets} {_UPGRADE_PROMPT}",
                    run_remaining=summary.runs_remaining or 0,
                    export_remaining=0,
                )
            return
        if feature_enabled("jira_export"):
            return
        summary = self.summary()
        raise FreeTierLimitError(
            "The Jira-ready Markdown report is a Pro feature. Buy a licence at tancat.dev to use it.",
            run_remaining=summary.runs_remaining or 0,
            export_remaining=summary.exports_remaining or 0,
        )


_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _day_month(value: str | None) -> str:
    """An ISO timestamp as ``12 January`` for the sidebar and the CLI."""
    dt = _parse_iso(value)
    if dt is None:
        return ""
    return f"{dt.day} {_MONTHS[dt.month - 1]}"


def free_tier_line(summary: UsageSummary) -> str:
    """The one line that says how much free capacity is left, and when it returns."""
    if summary.runs_limit is None:
        return ""
    remaining = f"Free tier: {summary.runs_remaining} of {summary.runs_limit} runs left in the last 30 days"
    if summary.exports_limit is not None:
        remaining += f"; {summary.exports_remaining} of {summary.exports_limit} evidence exports left"
    line = f"{remaining}."
    resets: list[str] = []
    run_day = _day_month(summary.next_run_free_at)
    if run_day:
        resets.append(f"Next free run slot returns on {run_day}.")
    export_day = _day_month(summary.next_export_free_at)
    if export_day:
        resets.append(f"Next free export slot returns on {export_day}.")
    if resets:
        line += " " + " ".join(resets)
    return line


def free_tier_limit_line(summary: UsageSummary) -> str:
    """The one sentence shown at a limit: when it returns, and what Pro changes."""
    if summary.runs_limit is None:
        return ""
    returns: list[str] = []
    run_day = _day_month(summary.next_run_free_at)
    if summary.runs_remaining == 0:
        returns.append(
            f"your next free run returns on {run_day}"
            if run_day
            else "your next free run returns when the oldest run leaves the 30-day window"
        )
    export_day = _day_month(summary.next_export_free_at)
    if summary.exports_limit is not None and summary.exports_remaining == 0:
        returns.append(
            f"your next free export returns on {export_day}"
            if export_day
            else "your next free export returns when the oldest export leaves the 30-day window"
        )
    if not returns:
        return ""
    if "run" in " ".join(returns):
        lead = f"Free tier run limit reached ({summary.runs_used}/{summary.runs_limit} runs in the last 30 days)."
    else:
        lead = (
            f"Free tier evidence-export limit reached "
            f"({summary.exports_used}/{summary.exports_limit} exports in the last 30 days)."
        )
    returns_text = " and ".join(returns)
    return f"{lead} {returns_text[:1].upper()}{returns_text[1:]}".rstrip(".") + f". {_UPGRADE_PROMPT}"


def _epoch(now: datetime | None) -> int | None:
    if now is None:
        return None
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return int(now.timestamp())
