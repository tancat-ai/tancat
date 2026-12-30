"""Hatchling sdist build hook for the public source archive.

Hatchling force-includes the repository .gitignore in every sdist so a
rebuild applies the same ignore rules. The public source archive should not
ship that developer file, so remove it from the sdist file list.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    """Keep the developer-only VCS ignore file out of the source archive."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        force_include = build_data.get("force_include", {})
        for source in list(force_include):
            if Path(str(source)).name == ".gitignore":
                del force_include[source]
