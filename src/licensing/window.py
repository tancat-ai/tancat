"""The update window: what it is, and whether a build is inside it (j-0309).

Nothing here talks to a store or to the network. The window comes from the licence
key's **creation date**, recorded at activation (``activation.py``): the store creates
the key seconds after the order, on the same UTC date, so the key's date is the
purchase date. This module holds the policy constants, and the arithmetic that turns
that date into the last build the licence covers.

A build released after the window refuses to start, and names the window end, the
date it compared and the version that keeps working. Nothing on disk is modified: the
buyer's existing install is untouched.

t-1708: the window decides **which versions may run**, not what a version may do. A
licence whose window has closed keeps its full tier for the version it holds - what
it may not do is run a release published after the window ended.

The date this build was released comes from the build, not from a typed string:
:func:`release_date` reads what the build records, and ``RELEASE_DATE`` is only the
last resort when nothing does (see its docstring).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from os import PathLike

__all__ = [
    "BUILD_DATE_ENV",
    "RELEASE_DATE",
    "RENEWAL_COPY",
    "WINDOW_MONTHS",
    "WindowDecision",
    "add_months",
    "release_date",
    "window_end",
]

#: The date this build was released, **recorded** rather than derived - the last
#: resort of :func:`release_date` in an installed wheel, where no git history travels
#: with the code. t-1708: the decision reads :func:`release_date`, never this constant
#: directly, so a build that records its own date is compared against the date it
#: really carries.
#:
#: t-1721: it is written from the release tag by
#: ``scripts/maintenance/write_release_date.py --tag vX.Y.Z``, which the release
#: workflow runs before ``uv build``; ``tests/test_release_date_record.py`` fails when
#: it does not match the tag for the installed version. Do not edit it by hand.
RELEASE_DATE: date = date(2026, 11, 29)

#: A release job may stamp the real build date here (``YYYY-MM-DD``). None does yet:
#: CI stamps ``AITEST_COMMIT`` and no date, which is why the git tag is the next
#: source. See :func:`release_date`.
BUILD_DATE_ENV = "AITEST_BUILD_DATE"

#: How long a purchase includes updates for.
WINDOW_MONTHS: int = 12

#: Where a buyer goes when the window has closed and they want a newer build.
RENEWAL_COPY = "Renew at https://tancat.dev/#pricing when a renewal is available, or email hello@tancat.dev."


@dataclass(frozen=True)
class WindowDecision:
    """Whether this build may run, and what to say when it may not."""

    allowed: bool
    message: str
    window_end: date | None = None


def add_months(start: date, months: int) -> date:
    """*start* plus *months*, clamped to the end of the target month."""
    month = start.month - 1 + months
    year = start.year + month // 12
    month = month % 12 + 1
    day = start.day
    while True:
        try:
            return date(year, month, day)
        except ValueError:
            day -= 1


def window_end(purchase_date: date) -> date:
    """The last day a build released inside the update window may be."""
    return add_months(purchase_date, WINDOW_MONTHS)


# ---------------------------------------------------------------------------
# The date this build was released (t-1708)
# ---------------------------------------------------------------------------

#: Cached per process: the answer cannot change while the process lives.
_RELEASE_DATE_CACHE: dict[str, date] = {}


def _date_from_env(environ: dict[str, str] | None = None) -> date | None:
    """``$AITEST_BUILD_DATE`` as a date, or ``None`` when it is unset or unusable."""
    import os

    raw = (environ or dict(os.environ)).get(BUILD_DATE_ENV, "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def _version() -> str:
    """The running version, from the one place that knows it."""
    from src.version_info import installed_version

    return installed_version()


def _date_from_git(version: str, root: PathLike | None = None) -> date | None:
    """The release tag's date for *version*, else the checkout's HEAD commit date.

    A source checkout carries the history a wheel does not. The tag (``v0.1.2``) is
    the release's own date; HEAD is the closest fact when this checkout is ahead of
    the tag, which is what a development build really is.
    """
    import subprocess

    try:
        if version and version != "unknown":
            tagged = subprocess.run(
                ["git", "log", "-1", "--format=%cs", f"v{version.removeprefix('v')}"],
                cwd=str(root) if root else None,
                capture_output=True,
                text=True,
                timeout=5,
            )
            if tagged.returncode == 0 and tagged.stdout.strip():
                return datetime.strptime(tagged.stdout.strip(), "%Y-%m-%d").date()
        head = subprocess.run(
            ["git", "log", "-1", "--format=%cs"],
            cwd=str(root) if root else None,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except OSError, subprocess.SubprocessError, ValueError:
        return None
    if head.returncode == 0 and head.stdout.strip():
        try:
            return datetime.strptime(head.stdout.strip(), "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def release_date(root: PathLike | None = None) -> date:
    """The date this build was released, taken from the build itself (t-1708).

    Order:

    1. ``$AITEST_BUILD_DATE`` - a release job may stamp the real date; none does yet;
    2. the git tag for the installed version (``v0.1.2``) - the release's own date,
       in a source checkout;
    3. the HEAD commit date - a checkout with no tag for this version;
    4. :data:`RELEASE_DATE` - the recorded date of the released version, the only
       fact an installed wheel carries.

    The comparison the update window makes uses this, so a buyer is judged against
    the date the build actually carries rather than one typed into the source.
    """
    cache_key = str(root or "")
    if cache_key in _RELEASE_DATE_CACHE:
        return _RELEASE_DATE_CACHE[cache_key]
    found = _date_from_env() or _date_from_git(_version(), root) or RELEASE_DATE
    _RELEASE_DATE_CACHE[cache_key] = found
    return found
