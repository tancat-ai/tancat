"""Data models for journey-aware scraping.

This module contains pure dataclasses and utility functions used across
the journey scraping pipeline. Keeping models separate from execution
logic allows lightweight imports (e.g., CLI sessions, UI pipelines)
without pulling in Playwright or subprocess machinery.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Journey action contract
# ---------------------------------------------------------------------------
#: Canonical journey actions handled by the executor and offered by the UI/CLI.
JOURNEY_ACTION_NAVIGATE = "navigate"
JOURNEY_ACTION_CLICK = "click"
JOURNEY_ACTION_FILL = "fill"
JOURNEY_ACTION_WAIT = "wait"
JOURNEY_ACTION_CAPTURE = "capture"
JOURNEY_ACTIONS: tuple[str, ...] = (
    JOURNEY_ACTION_NAVIGATE,
    JOURNEY_ACTION_CLICK,
    JOURNEY_ACTION_FILL,
    JOURNEY_ACTION_WAIT,
    JOURNEY_ACTION_CAPTURE,
)

#: Labels users already know from a surface, mapped to their canonical action.
JOURNEY_ACTION_ALIASES: dict[str, str] = {
    "goto": JOURNEY_ACTION_NAVIGATE,
    "scrape": JOURNEY_ACTION_CAPTURE,
}


def canonical_journey_action(action: str) -> str:
    """Return the canonical action name for a label or alias (never raises)."""
    key = "" if action is None else str(action).strip().lower()
    return JOURNEY_ACTION_ALIASES.get(key, key)


def validate_journey_action(action: str) -> str:
    """Return the canonical action name, or raise ``ValueError`` with the contract.

    Every surface (UI, CLI, executor) saves and runs steps through this one
    function so a new label cannot silently sit in a surface with no handler.
    """
    canonical = canonical_journey_action(action)
    if canonical not in JOURNEY_ACTIONS:
        aliases = ", ".join(f"{alias} -> {target}" for alias, target in JOURNEY_ACTION_ALIASES.items())
        raise ValueError(
            f"Unknown journey action {action!r}. Supported actions: {', '.join(JOURNEY_ACTIONS)}. "
            f"Accepted aliases: {aliases}."
        )
    return canonical


def journey_wait_seconds(step: JourneyStep) -> float:
    """Return the wait duration for a wait step: ``text`` first, then ``description``.

    The UI stores the duration in ``text`` (next to fill's value); older saved
    journeys and internal callers put it in ``description``. Both are accepted so
    existing journeys keep working. A missing or invalid value is 1.0 second.
    """
    raw = step.text if step.text not in (None, "") else step.description
    if raw in (None, ""):
        return 1.0
    try:
        seconds = float(str(raw))
    except TypeError, ValueError:
        return 1.0
    if seconds != seconds:  # NaN
        return 1.0
    return max(0.0, seconds)


@dataclass
class JourneyStep:
    """A single action in the scraping journey.

    The shared action contract is :data:`JOURNEY_ACTIONS`; aliases accepted from
    surfaces are in :data:`JOURNEY_ACTION_ALIASES` (``goto`` -> ``navigate``,
    ``scrape`` -> ``capture``). Unknown actions are rejected by
    :func:`validate_journey_action`.

    Attributes:
        action: The action type. Canonical values are "navigate", "click",
            "fill", "wait", "capture"; "goto" and "scrape" are aliases.
        url: URL to navigate to (for "navigate" action).
        selector: Element selector to interact with (for "click"/"fill"/"wait").
        text: Text to fill (for "fill") or duration in seconds (for "wait").
        description: Human-readable description of this step.
        timeout_ms: Custom timeout for this step (default 30000).
        prefer_link: When True the step clicks the HYPERLINK that names the
            destination instead of any element that matches the words
            (t-0847). A navigation whose URL is not in the human's input is
            performed the way a human performs it: by clicking the link.
    """

    action: str
    url: str | None = None
    selector: str | None = None
    text: str | None = None
    description: str = ""
    timeout_ms: int = 30_000
    prefer_link: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize every field, including ``prefer_link`` and ``timeout_ms``."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, canonicalize_action: bool = True) -> JourneyStep:
        """Build a step from a saved/payload mapping and validate its action.

        Args:
            data: Mapping with at least ``action``; other keys default like the dataclass.
            canonicalize_action: When True (the default for UI/CLI saves) map labels
                and aliases to their canonical action name. Internal discovery
                payloads pass False to keep their legacy ``scrape`` label.
        """
        if not isinstance(data, Mapping):
            raise ValueError("Journey step must be a mapping")
        raw_action = str(data.get("action", "") or "")
        canonical = validate_journey_action(raw_action)
        action = canonical if canonicalize_action else raw_action.strip().lower()

        timeout_raw = data.get("timeout_ms", 30_000)
        try:
            timeout_ms = int(timeout_raw) if timeout_raw not in (None, "") else 30_000
        except TypeError, ValueError:
            timeout_ms = 30_000

        def optional_text(key: str) -> str | None:
            value = data.get(key)
            return str(value) if value not in (None, "") else None

        return cls(
            action=action,
            url=optional_text("url"),
            selector=optional_text("selector"),
            text=optional_text("text"),
            description=str(data.get("description", "") or ""),
            timeout_ms=timeout_ms,
            prefer_link=bool(data.get("prefer_link", False)),
        )


@dataclass
class ScrapedStep:
    """Result of scraping at a specific journey step.

    Attributes:
        url: The URL that was scraped.
        elements: The scraped elements at this URL.
        step_index: Which step in the journey this corresponds to.
        step_description: Human-readable description of the journey step.
    """

    url: str
    elements: list[dict[str, Any]]
    step_index: int
    step_description: str = ""


@dataclass
class CredentialProfile:
    """User-defined credentials for authenticated journey scraping.

    Stored in session state only — never persisted to disk.
    """

    label: str
    username: str
    password: str


@dataclass
class ObservedStep:
    """One observed transition in a journey (AI-052).

    A factual record of where the browser actually was at each step —
    captured from ``page.url``, never inferred. The resolver consumes these
    observations instead of re-guessing next-page URLs.

    Attributes:
        index: Zero-based step index within the journey.
        action: The step action ("navigate", "click", "fill", "wait", "scrape", "capture").
        description: Human-readable description of the step.
        selector_used: The selector actually clicked/filled ("" when discovered
            text or none at all).
        from_url: URL before the step ran ("" before the starting page).
        to_url: URL after the step ran ("" when the step raised before a URL
            could be observed).
        navigated: True when the step changed ``page.url`` relative to
            ``from_url``. For the very first step ``from_url`` is "" (the
            browser had no URL yet) so ``navigated`` is always False there;
            consumers should use ``from_url != to_url`` directly for step 0.
        scraped: True when the step caused the destination page to be scraped
            (``output`` gained a key for ``to_url``).
        error: Exception message when the step failed after all retries.
        timestamp: When the step was observed (epoch seconds). 0.0 means the
            producer did not stamp it (older saved trails).
        landing_checked: True when the walk took a second look at the page right
            AFTER this step (t-1229). Only a click whose address did not change
            gets one, because that is the step shape whose result lives on the
            same URL - a modal, a drawer, a panel. False means no look was taken
            (the step was not a click, or the click navigated and the landing page
            was scraped normally) - never "the page was empty".
        landing_dom: The elements that look found, in scrape order. Empty with
            ``landing_checked`` True means the look found nothing the click could
            have produced; the resolver then refuses rather than inventing one.
    """

    index: int
    action: str
    description: str = ""
    selector_used: str = ""
    from_url: str = ""
    to_url: str = ""
    navigated: bool = False
    scraped: bool = False
    error: str | None = None
    timestamp: float = 0.0
    landing_checked: bool = False
    landing_dom: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ObservedTrail:
    """Ordered, per-journey record of observed page transitions (AI-052).

    Observation, not inference: every URL here was read from the live browser
    after the step ran. The resolver (Sessions 3-4) consumes this trail to
    scope resolution to pages that were actually reached.

    Attributes:
        steps: One :class:`ObservedStep` per journey step, in order.
    """

    steps: list[ObservedStep] = field(default_factory=list)
    #: t-1246: whether the walk that produced this trail looks at the page after
    #: a same-address click (j-0267). The discovery walk does; the user-provided
    #: journey executor does not. False means "this walk records no landing", so
    #: an assert after a same-address click has NO evidence and must skip - it is
    #: not the false green, which is a walk that could have looked and did not.
    records_landings: bool = True

    @property
    def pages_visited(self) -> list[str]:
        """Ordered, deduped list of observed URLs."""
        urls: list[str] = []
        for step in self.steps:
            for url in (step.to_url,):
                if url and url not in urls:
                    urls.append(url)
        return urls

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a plain dictionary (JSON-friendly)."""
        return {"steps": [asdict(s) for s in self.steps], "records_landings": self.records_landings}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ObservedTrail:
        """Deserialize from a plain dictionary."""
        steps = [ObservedStep(**s) for s in data.get("steps", []) if isinstance(s, dict)]
        return cls(steps=steps, records_landings=bool(data.get("records_landings", True)))


@dataclass
class JourneyResult:
    """Result of executing a journey through authenticated pages."""

    success: bool
    captured_pages: dict[str, list[dict[str, Any]]]  # url -> elements
    failed_steps: list[str]  # human-readable descriptions
    error_message: str | None = None  # top-level error (SSO, MFA, CAPTCHA)
    redirected_urls: list[str] = field(default_factory=list)
    trail: ObservedTrail | None = None  # observed transition trail (AI-052)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a plain dictionary (JSON-friendly)."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> JourneyResult:
        """Deserialize from a plain dictionary."""
        trail_data = data.get("trail")
        return cls(
            success=bool(data.get("success", False)),
            captured_pages=data.get("captured_pages", {}),
            failed_steps=data.get("failed_steps", []),
            error_message=data.get("error_message"),
            redirected_urls=data.get("redirected_urls", []),
            trail=ObservedTrail.from_dict(trail_data) if isinstance(trail_data, dict) else None,
        )


def substitute_templates(text: str, credential_profile: CredentialProfile | None) -> str:
    """Replace {{username}} and {{password}} placeholders with credential values."""
    if credential_profile is None:
        return text
    result = text.replace("{{username}}", credential_profile.username)
    result = result.replace("{{password}}", credential_profile.password)
    return result
