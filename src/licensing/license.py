"""The licence: an activated key cached on this machine, and the tier it grants.

**One mechanism (owner, 2026-11-26).** The entitlement is a licence key the store
issued with the order, activated once through our relay and then cached. Whatever the
cache says is the truth between updates; there is no second verification route and no
token format.

**What this module publishes** (the whole public surface):

- :class:`LicenseStatus` - ``UNLICENSED`` / ``VALID`` / ``INVALID``.
- :class:`LicenseResult` - the status, the tier, the licence id, the reason, and a
  ``headline`` for the UI.
- :func:`license_status` - read the cache (or find none) and report.
- :func:`effective_tier` and :func:`feature_enabled` - the tier the deployment runs
  under, and the feature gates the rest of the product asks for.

**No network calls here.** Activation and the update check live in
``src/licensing/activation.py``; everything else reads the cache.

**Open-core honesty:** this is entitlement/support marking, not DRM. A fork can strip
it. The value is honest tier enforcement for stock builds and an enforceable ToS.
"""

from __future__ import annotations

from datetime import date

__all__ = [
    "LicenseResult",
    "LicenseStatus",
    "effective_tier",
    "feature_enabled",
    "license_status",
]


class LicenseStatus:
    """Enum-ish statuses for the licence state (string constants)."""

    UNLICENSED = "unlicensed"
    VALID = "valid"
    INVALID = "invalid"


class LicenseResult:
    """Outcome of reading the licence cache."""

    def __init__(
        self,
        status: str,
        *,
        tier: str = "free",
        claims: frozenset[str] = frozenset(),
        licence_id: str = "",
        reason: str = "",
        window_end: str = "",
        may_run: bool = True,
        release_date: str = "",
        kind: str = "none",
    ) -> None:
        self.status = status
        self.tier = tier
        # t-1708: the tier is what this version may do; may_run is whether this
        # build may run at all. A closed window keeps the tier and stops a newer
        # build; a key the store ends drops the tier and stops nothing.
        self.may_run = may_run
        self.release_date = release_date
        self.kind = kind
        self.claims = claims
        self.licence_id = licence_id
        self.reason = reason
        self.window_end = window_end

    @property
    def usable(self) -> bool:
        """True when runs/CI are allowed (an active licence, or the free tier).

        False for a build released after the update window ended: that build does
        not run at all, whatever tier its licence carries (t-1708).
        """
        return self.may_run and self.status in (LicenseStatus.VALID, LicenseStatus.UNLICENSED)

    @property
    def headline(self) -> str:
        if not self.may_run:
            # The build is newer than the window: the sentence is the refusal.
            return self.reason or "This version was released after your year of updates ended."
        if self.status == LicenseStatus.VALID and self.tier == "free":
            # A licence that is valid but no longer Pro: the reason says why
            # (window ended, key expired or disabled), so the sentence is the
            # reason rather than a cheerful "active - pro".
            return self.reason or "Licence key active - free tier."
        if self.status == LicenseStatus.VALID:
            return f"Licence key active - {self.tier.capitalize()} tier."
        if self.status == LicenseStatus.INVALID:
            if self.reason.startswith("This licence file could not be verified"):
                return self.reason
            return (
                f"Stored licence could not be used - running on the free tier: {self.reason}"
                if self.reason
                else "This licence file could not be verified, so TanCat is running on the Free tier."
            )
        return "No licence key - running on the free tier."

    def __repr__(self) -> str:  # pragma: no cover - debugging convenience
        return f"LicenseResult(status={self.status!r}, tier={self.tier!r}, licence_id={self.licence_id!r})"


def license_status(build_date: date | None = None, today: date | None = None) -> LicenseResult:
    """The licence this machine holds, with the one decision folded in (t-1708).

    This reads :func:`src.licensing.entitlement.decide`, the single answer every
    surface uses - ``effective_tier()``, ``feature_enabled()``, the usage meter, the
    sidebar, ``tancat licence status`` and ``tancat doctor``. Nothing here re-derives
    the window, so nothing can say Free while another surface says Pro.

    Two independent things come out of it:

    - the **tier** - what this version may do. A licence whose update window has
      closed keeps its full tier for the version it holds; the owner's rule, 2026-12-10.
    - **may_run** - whether this build may run at all. A build released after the
      window ended may not, and the reason is the refusal sentence. A key the store
      disables or expires drops the tier to free and still runs (j-0377).

    ``build_date`` overrides this build's release date for a test or a caller that
    knows better; otherwise :func:`src.licensing.window.release_date` reads it from
    the build. ``today`` is the clock the key's own stored expiry is read against
    (t-1691); the default is the machine's date.
    """
    from src.licensing.entitlement import decide
    from src.licensing.tiers import tier_claims

    decision = decide(build_date=build_date, today=today)
    tier = decision.tier if decision.status == LicenseStatus.VALID else "free"
    reason = decision.message
    if not reason and decision.status == LicenseStatus.VALID:
        reason = "Licence key activated on this machine."
    return LicenseResult(
        decision.status,
        tier=tier,
        claims=frozenset(tier_claims(tier)),
        licence_id=decision.licence_id,
        reason=reason,
        window_end=decision.window_end.isoformat() if decision.window_end else "",
        may_run=decision.may_run,
        release_date=decision.release_date.isoformat() if decision.release_date else "",
        kind=decision.kind,
    )


def effective_tier() -> str:
    """The tier the deployment currently runs under (free when unlicensed)."""
    return license_status().tier


def feature_enabled(feature: str, tier: str | None = None) -> bool:
    """True when *feature* is granted by the current (or given) tier.

    An unlicensed deployment is the free tier; the OSS core claims (generate,
    evidence export, self-heal, RAG learning) are always enabled there. A refused
    licence is *not* a downgrade of the OSS core either - only CI/headless *runs* are
    withheld until a valid licence is present (licence presence is an upgrade, never
    a lockout).
    """
    from src.licensing.tiers import tier_claims

    if tier is None:
        tier = license_status().tier
    return feature in tier_claims(tier)
