"""The repository's generated-test conftest - the shipped template, imported.

The canonical file is :mod:`src.generated_conftest`, because it has to travel inside the wheel
(t-1769, d-0251, d-0256): a buyer's machine has no repository, so the fixture a generated package
needs cannot be a repo path. This module imports it, which means the file a buyer's package gets
and the file this repository's own generated suites use are the same code and cannot drift.

Nothing else belongs here. A change to the fixture, the report hook or the page bounds goes in
``src/generated_conftest.py``.
"""

from __future__ import annotations

from src.generated_conftest import *  # noqa: F401,F403

# The guard's own names: the repository's drift test loads this module and calls them.
from src.generated_conftest import (  # noqa: F401
    JOURNEY_PROTOCOL,
    _check_journey_protocol,
)
