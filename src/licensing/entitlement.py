"""The licence this deployment runs under, and when its update window closes.

One source, and it is a **cache on this machine**: the key the buyer activated, the
instance the store knows us by, and the date the key was created (the purchase date,
in practice). Everything else reads that cache.

Three moments, no others (owner, 2026-11-26):

- **activation** - once, at the prompt, through our relay (``activation.py``);
- **update** - once per upgrade, through the same relay;
- **between them** - nothing. Startup, runs and premium features read the cache, so
  the product works offline and a store outage cannot stop a paid deployment.

Accepted trade: with no periodic check, a key the store disables today is noticed at
the next update, not before. That sentence is in the buyer documents, not only here.

**One decision** (t-1708): :func:`decide` is where the tier and the right to run are
settled, and ``license_status``, ``effective_tier``, ``feature_enabled``, the usage
meter, the sidebar, ``tancat licence status`` and ``tancat doctor`` all read it, so no
surface can say Free while another says Pro.

The two things are separate, and this is the rule the owner set on 2026-12-10:

- the **update window** decides WHICH VERSIONS MAY RUN. A licence whose window has
  closed keeps its full tier - unlimited runs, Jira-ready Markdown - for the version it
  holds; it may not run a release published after the window ended, and that build
  refuses to start with :func:`refusal_message`;
- the **store** decides whether the entitlement exists at all. A key the store
  disables, or one whose stored ``expires_at`` has passed, drops to the free tier,
  because that is the store ending the entitlement, not our year of updates
  (t-1691, ported from j-0377).

The two rules never cross: the expiry lowers the **tier** and never blocks a version;
the window blocks a **version** and never lowers the tier. When both apply, both
answers stand - the tier is free and the build is refused.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from src.licensing import activation as store
from src.licensing.activation import Activation
from src.licensing.window import RENEWAL_COPY, WindowDecision, release_date

__all__ = [
    "EntitlementDecision",
    "LicenceState",
    "decide",
    "held_version_sentence",
    "install_command",
    "default_last_run_path",
    "default_licence_path",
    "last_running_version",
    "load_licence",
    "record_running_version",
    "record_this_start",
    "resolve",
    "startup_check",
    "upgrade_check",
]

#: The version that last started inside its window. Written on a good start and read
#: by a refusal, so the message can name a version that actually works (t-1470).
LAST_RUN_FILENAME = "last_run.json"


def default_licence_path() -> Path:
    """The settings-dir path of the stored licence."""
    return store.default_path()


def default_last_run_path() -> Path:
    """The settings-dir record of the last version that started."""
    from src.secure_config import _config_dir

    return Path(_config_dir()) / LAST_RUN_FILENAME


def record_running_version(version: str, path: Path | None = None) -> None:
    """Remember *version* as the one that started (best effort, never raises)."""
    if not version:
        return
    target = path or default_last_run_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"version": version}), encoding="utf-8")
    except OSError:  # a read-only install still runs; the record is a courtesy
        pass


def record_this_start() -> str:
    """Record the version that is starting, from the one place both front ends call (t-1721).

    A refusal names the version that keeps working, and it can only do that if some
    earlier start recorded one (t-1470). The CLI recorded it and the Streamlit UI
    never did, so a UI-only buyer saw "The version you already have keeps working"
    with no version and no command. Both front ends now call this, after the startup
    check allowed them to run - a refused build must not overwrite the good record.

    Returns the version written ("" when there is nothing to record).
    """
    from src.version_info import installed_version

    if resolve().source != "activated":
        return ""
    version = installed_version()
    record_running_version(version)
    return version


def last_running_version(path: Path | None = None) -> str:
    """The last version this machine started, or "" when none is recorded."""
    target = path or default_last_run_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return ""
    return str(data.get("version") or "") if isinstance(data, dict) else ""


def load_licence(path: Path | None = None) -> tuple[Activation | None, Path | None, str]:
    """Read the stored licence. Never touches the network."""
    return store.load(path)


@dataclass(frozen=True)
class LicenceState:
    """The licence this machine holds, and whether a build may run under it."""

    source: str  # "activated" | "none"
    tier: str
    window_end: date | None
    activation: Activation | None = None
    problem: str = ""
    path: Path | None = None

    @property
    def activated_on(self) -> date | None:
        """The date the key was created: the purchase date, in practice."""
        return self.activation.activated_on if self.activation is not None else None

    def allows_build(self, build_date: date) -> bool:
        """True when a build released on *build_date* is inside the update window."""
        return self.window_end is None or build_date <= self.window_end


def resolve() -> LicenceState:
    """The licence in force: the activated key on this machine, or Free."""
    activation, path, problem = load_licence()
    if activation is not None:
        return LicenceState(
            "activated",
            activation.tier,
            activation.window_end,
            activation=activation,
            path=path,
        )
    # path is set when a file was found but unusable, so the caller can say which
    # file and why instead of "not present".
    return LicenceState("none", "free", None, problem=problem, path=path)


@dataclass(frozen=True)
class EntitlementDecision:
    """The one answer every surface reads (t-1708).

    ``tier`` is what the version may do; ``may_run`` is whether this build may run.
    They are separate decisions on purpose: a closed window keeps the tier and stops
    a newer build, while a key the store ends drops the tier and stops nothing.
    """

    tier: str = "free"
    status: str = "unlicensed"
    may_run: bool = True
    message: str = ""
    window_end: date | None = None
    release_date: date | None = None
    licence_id: str = ""
    kind: str = "none"  # none | unlicensed | invalid | store | expiry | window | expiry+window


def expiry_message(expires_on: date) -> str:
    """The sentence when the store's own expiry has passed (t-1691).

    Names the date the key expired, says what the product runs on now, and keeps the
    renewal line the buyer already reads elsewhere.
    """
    return (
        f"Your licence key expired on {expires_on.isoformat()}. Running on the free tier with the free "
        f"limits. {RENEWAL_COPY}"
    )


def refusal_message(build_date: date, window_end: date, installed_version: str = "") -> str:
    """The sentence a buyer reads when this build is newer than their window.

    It names the date it compares, the window end it uses, and the two ways forward:
    buy the update, or reinstall the version they own.
    """
    held = held_version_sentence(installed_version, window_end)
    if not held.endswith("."):
        held += "."
    return (
        f"This version was released on {build_date.isoformat()}, after your year of updates ended on "
        f"{window_end.isoformat()}. Buy the update, or reinstall the version you own. {held} {RENEWAL_COPY}"
    )


def decide(
    *,
    build_date: date | None = None,
    installed_version: str = "",
    state: LicenceState | None = None,
    today: date | None = None,
) -> EntitlementDecision:
    """Settle the tier and the right to run, in one place (t-1708).

    Order matters, and each step is a different question:

    1. **no licence** - unlicensed, free, runs;
    2. **a licence file that cannot be used** - invalid, free, runs (the product still
       works on the free tier);
    3. **the store ended the entitlement** (a stored status that is not ``active``:
       disabled, expired, revoked) - free, runs, with the store's reason. j-0377.
       It runs even when the build also falls outside the window, and that is the
       ruling (t-1721, B1): a free user has no window, so any version may run with the
       free limits. No paid feature leaks - the tier is free;
    4. **the key's own stored expiry has passed** - free, runs, with the expiry date
       named. An unreadable or empty expiry expires nothing: unknown is not expired,
       which is the buyer-safe direction (t-1691);
    5. **this build is newer than the window end** - the tier is untouched, and the
       build may NOT run: the refusal names both dates. The buyer keeps what they
       paid for; they just cannot run a release they did not buy;
    6. everything else - the stored tier, and it runs.

    Rules 4 and 5 are independent, so a licence can hit both: the tier is then free
    AND the build is refused, and the message says both things.
    """
    build = build_date or release_date()
    clock = today or date.today()
    state = state or resolve()

    if state.source != "activated" or state.activation is None:
        if state.problem:
            return EntitlementDecision(
                tier="free",
                status="invalid",
                may_run=True,
                message=state.problem,
                release_date=build,
                kind="invalid",
            )
        return EntitlementDecision(
            tier="free",
            status="unlicensed",
            may_run=True,
            message="",
            release_date=build,
            kind="unlicensed",
        )

    activation = state.activation
    if not installed_version:
        installed_version = last_running_version()
    stored_status = str(activation.status or "").strip().lower()
    # The store ended the entitlement, so this is the free tier - and a free user has
    # no update window at all, so `may_run` is true here without consulting one: any
    # version may run with the free limits. That is deliberate, not an ordering
    # accident (t-1721, B1): the window only ever governs a licence that still buys
    # updates, and a disabled key buys none. The tier is what it loses; the run is not.
    if stored_status != "active":
        said = f"'{stored_status}'" if stored_status else "(no status)"
        return EntitlementDecision(
            tier="free",
            status="valid",
            may_run=True,
            message=(
                f"The store says this licence key is {said} - running on the free tier with the free "
                "limits. Email hello@tancat.dev and we will sort it out."
            ),
            window_end=state.window_end,
            release_date=build,
            licence_id=activation.masked_key,
            kind="store",
        )

    # Two independent rules from here. The expiry lowers the tier and never blocks a
    # version; the window blocks a version and never lowers the tier.
    expires = activation.expires_on
    expired = expires is not None and clock > expires
    window_blocks = state.window_end is not None and build > state.window_end
    window_end: date | None = state.window_end if window_blocks else None

    if expired:
        assert expires is not None  # narrowed by `expired` above
        expired_sentence = expiry_message(expires)
        if window_blocks:
            assert window_end is not None
            return EntitlementDecision(
                tier="free",
                status="valid",
                may_run=False,
                message=f"{expired_sentence} {refusal_message(build, window_end, installed_version)}",
                window_end=state.window_end,
                release_date=build,
                licence_id=activation.masked_key,
                kind="expiry+window",
            )
        return EntitlementDecision(
            tier="free",
            status="valid",
            may_run=True,
            message=expired_sentence,
            window_end=state.window_end,
            release_date=build,
            licence_id=activation.masked_key,
            kind="expiry",
        )

    if window_blocks:
        assert window_end is not None
        return EntitlementDecision(
            tier=state.tier,
            status="valid",
            may_run=False,
            message=refusal_message(build, window_end, installed_version),
            window_end=state.window_end,
            release_date=build,
            licence_id=activation.masked_key,
            kind="window",
        )

    return EntitlementDecision(
        tier=state.tier,
        status="valid",
        may_run=True,
        message="",
        window_end=state.window_end,
        release_date=build,
        licence_id=activation.masked_key,
        kind="none",
    )


def install_command(version: str) -> str:
    """The command that returns this machine to a version that works."""
    return f"pip install 'tancat=={version.removeprefix('v')}'" if version else ""


#: Where a buyer can find the version that still runs under their licence.
RELEASES_URL = "https://github.com/tancat-ai/tancat/releases"


def held_version_sentence(installed_version: str, window_end: date | None = None) -> str:
    """The half-sentence naming the version that keeps working, and how to return to it.

    "nothing on disk has changed" was wrong: the product is running, and the buyer
    needs an instruction, not reassurance (t-1524). A leading ``v`` is stripped for
    display as well as for the command, so the sentence never reads "Version v0.9.5"
    beside "tancat==0.9.5" (t-1527).

    When nothing was ever recorded on this machine - a fresh install of the newer
    build, or a buyer who has only ever used the UI before this recorded anything -
    the sentence cannot name a version. It then gives the instruction that needs no
    memory (t-1721): the releases page, and the date the working versions stop at.
    """
    version = installed_version.removeprefix("v").strip()
    if version:
        return f"Version {version} keeps working. To return to it: {install_command(version)}"
    if window_end is not None:
        return (
            f"To go back, reinstall the last version released before {window_end.isoformat()} - every "
            f"version released up to that date runs under your licence: {RELEASES_URL}"
        )
    return f"To go back, reinstall a version released before your updates ended: {RELEASES_URL}"


def startup_check(*, build_date: date | None = None, installed_version: str = "") -> WindowDecision:
    """May this build start? Reads the cache only - startup never calls out.

    The answer is :func:`decide`'s: a Free install and a store-ended key are never
    refused, and only a build released after the licence's window ended is.
    """
    decision = decide(build_date=build_date, installed_version=installed_version)
    if decision.may_run:
        message = "No licence: running as Free Community." if decision.kind == "unlicensed" else decision.message
        return WindowDecision(True, message, decision.window_end)
    return WindowDecision(False, decision.message, decision.window_end)


def upgrade_check(*, build_date: date | None = None, installed_version: str = "") -> WindowDecision:
    """The gate an upgrade must pass: the store's answer, then the window.

    This is the **only** moment a disabled, revoked or expired key surfaces, and the
    only moment the relay is called after activation. If the relay cannot be reached
    the upgrade proceeds on the cached licence and says the check could not be made -
    our network never blocks a buyer.
    """
    build = build_date or release_date()
    state = resolve()
    if not installed_version:
        installed_version = last_running_version()

    if state.source == "none":
        return WindowDecision(True, "No licence: running as Free Community.", None)

    checked = store.validate()
    if checked.refused:
        return WindowDecision(
            False,
            f"{checked.message} The upgrade was not installed. {held_version_sentence(installed_version)}",
            state.window_end,
        )

    if not state.allows_build(build):
        refusal = refusal_message(build, state.window_end or build, installed_version)
        if checked.kind == "network":
            return WindowDecision(False, f"{checked.message} {refusal}", state.window_end)
        return WindowDecision(False, refusal, state.window_end)

    if checked.kind == "network":
        return WindowDecision(
            True,
            f"{checked.message} Proceeding on the licence stored on this machine.",
            state.window_end,
        )
    return WindowDecision(True, "", state.window_end)
