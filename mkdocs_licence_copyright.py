"""The docs footer's licence name, read from the repository's own licence file (d-0169).

The published docs site's footer came from ``copyright:`` in ``mkdocs.yml``. When the
product's licence changed, that typed line kept naming the previous licence - and
tancat.dev/docs served a claim that no longer matched the LICENSE. A typed name goes
stale, so this hook derives it instead: it reads LICENSE at build time and sets the
footer's copyright line from what the file itself says.

Where the name comes from, in order:

1. an explicit short-name field - an ``SPDX-License-Identifier:`` line in the licence
   file (none today, so this build does not use it);
2. **the licence text's own title line** - this repository's LICENSE carries
   ``Business Source License 1.1`` as its text heading, and that is the name this
   build puts in the footer;
3. the ``license`` key in ``pyproject.toml`` (the SPDX id, ``BUSL-1.1``), when the
   licence file has no title this module can read;
4. ``See LICENSE`` - said out loud rather than guessed.

The holder comes from the licence file too: the ``Licensor:`` parameter of a BSL text
carries the company and its registration number, so the footer reads
``Cat Tan Operations Ltd, company number 17576111 - Business Source License 1.1``
with every part read from LICENSE.

When the licence file cannot be read the footer is still set, not left bare: the
holder falls back to ``site_author`` and the licence part to the SPDX id in
``pyproject.toml``, else ``See LICENSE``. A footer that names the owner and points at
the licence beats one that renders nothing.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path
from typing import Any

__all__ = ["copyright_line", "licence_name", "licensor", "on_config"]

REPO_ROOT = Path(__file__).resolve().parent
LICENCE_FILE = REPO_ROOT / "LICENSE"
PYPROJECT_FILE = REPO_ROOT / "pyproject.toml"

#: ``<Name> License <version>`` / ``<Name> Licence v<version>``, on a line of its own -
#: this repository's LICENSE carries ``Business Source License 1.1`` that way.
_VERSIONED_TITLE = re.compile(
    r"^(?P<name>[A-Z][A-Za-z0-9 .'&,+/-]*?(?:License|Licence))\s+v?(?P<version>\d+(?:\.\d+)*)\s*$",
    re.MULTILINE,
)

#: A title with no version on its line - ``MIT License``, say - but
#: only when every word starts with a capital, so a body sentence cannot match.
_TITLE_LINE = re.compile(
    r"^(?P<name>(?:[A-Z][A-Za-z0-9.+-]*\s+){0,4}(?:License|Licence))\s*$",
)

#: The line under a title that carries the version - ``Version 2.0, January 2004``.
_VERSION_LINE = re.compile(r"^\s*(?:Version|v)\s*(?P<version>\d+(?:\.\d+)*)", re.IGNORECASE)

#: The explicit short-name field, if a licence file ever carries one.
_SPDX = re.compile(r"SPDX-License-Identifier:\s*(?P<id>[A-Za-z0-9.+-]+)")

#: Where the bare-name search stops, so the body of a long licence cannot match.
_BARE_TITLE_LINES = 40


def licence_name(text: str, *, spdx_fallback: str = "") -> str:
    """Return the licence's name as the licence text itself states it.

    Args:
        text: The contents of the licence file.
        spdx_fallback: The SPDX id from ``pyproject.toml``, used only when the file
            names itself nowhere this module can read.

    Returns:
        A short name such as ``Business Source License 1.1``, or ``See LICENSE`` when
        nothing can be read - never an invented name.
    """
    explicit = _SPDX.search(text or "")
    if explicit:
        return explicit.group("id")

    versioned = _VERSIONED_TITLE.search(text or "")
    if versioned:
        return f"{' '.join(versioned.group('name').split())} {versioned.group('version')}"

    # A title on one line and its version on the next.
    lines = (text or "").splitlines()[:_BARE_TITLE_LINES]
    for index, line in enumerate(lines):
        title = _TITLE_LINE.match(line)
        if not title:
            continue
        name = " ".join(title.group("name").split())
        following = lines[index + 1] if index + 1 < len(lines) else ""
        version = _VERSION_LINE.match(following)
        return f"{name} {version.group('version')}" if version else name

    if spdx_fallback:
        return spdx_fallback
    return "See LICENSE"


#: The ``Licensor:`` parameter of the licence's parameter block, and its continuation
#: lines, up to the next ``Label:`` line.
_LICENSOR_LABEL = re.compile(r"^Licensor:\s*(?P<value>.*)$", re.MULTILINE)
_LABEL_LINE = re.compile(r"^[A-Z][A-Za-z ]+: ", re.MULTILINE)
_COMPANY_NUMBER = re.compile(r"company number\s+(?P<number>[0-9A-Za-z]+)", re.IGNORECASE)


def licensor(text: str) -> str:
    """Return the licence holder as LICENSE states it: name, and company number if given.

    The BSL parameter block reads ``Licensor: Cat Tan Operations Ltd, a company
    registered in England and Wales (company number 17576111), whose registered
    office is at ...``. This returns ``Cat Tan Operations Ltd, company number
    17576111`` - the name up to the first comma, and the number when the block
    carries one. Empty when the file has no such parameter.
    """
    match = _LICENSOR_LABEL.search(text or "")
    if not match:
        return ""
    rest = text[match.end() :]
    following = _LABEL_LINE.search(rest)
    block = " ".join((match.group("value") + " " + (rest[: following.start()] if following else rest)).split())
    name = block.split(",", 1)[0].strip()
    if not name:
        return ""
    number = _COMPANY_NUMBER.search(block)
    return f"{name}, company number {number.group('number')}" if number else name


def copyright_line(author: str, name: str) -> str:
    """The one line the theme prints in the footer."""
    author = (author or "").strip()
    return f"{author} - {name}" if author else name


def _spdx_from_pyproject(path: Path | None = None) -> str:
    """The project's SPDX id, or "" when it has none.

    The path is read at call time, so a build (and a test) can point it elsewhere.
    """
    target = path or PYPROJECT_FILE
    try:
        with target.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError, ValueError:
        return ""
    value = data.get("project", {}).get("license")
    return value if isinstance(value, str) else ""


def on_config(config: Any) -> Any:
    """MkDocs hook: set the footer's copyright from the licence file, every build.

    The line is always set. If LICENSE cannot be read, the holder is ``site_author``
    and the licence part is the SPDX id from ``pyproject.toml`` or ``See LICENSE`` -
    naming the owner and pointing at the licence, rather than rendering no footer at
    all (a bare footer is the one failure this hook exists to prevent).
    """
    site_author = str(config.get("site_author") or "").strip()
    spdx = _spdx_from_pyproject()
    try:
        text = LICENCE_FILE.read_text(encoding="utf-8", errors="replace")
    except OSError:
        print(
            f"[licence-copyright] no licence file at {LICENCE_FILE}; the footer names the author and points at the licence",
            file=sys.stderr,
        )
        config["copyright"] = copyright_line(site_author, licence_name("", spdx_fallback=spdx))
        return config

    config["copyright"] = copyright_line(licensor(text) or site_author, licence_name(text, spdx_fallback=spdx))
    return config
