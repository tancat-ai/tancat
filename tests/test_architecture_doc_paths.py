"""docs/ARCHITECTURE.md names only paths and relative links that exist.

The public architecture points at source modules, scripts, docs and landing
pages. A renamed or deleted file must fail here instead of leaving a dead link
or a stale module name behind.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARCHITECTURE = ROOT / "docs" / "ARCHITECTURE.md"

LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
CODE_RE = re.compile(r"`([^`\n]+)`")

#: Inline code tokens that start at a repository root are file or directory
#: paths, not a command or a runtime shape. Runtime paths with placeholders
#: (for example runs/<run-id>/package/) are deliberately excluded by the
#: caller before this check.
ROOT_PREFIXES = (
    "src/",
    "docs/",
    "tests/",
    "scripts/",
    "markdown_docs/",
    "action/",
    "ci/",
    "landing/",
    "fixtures/",
    ".github/",
    "generated_tests/",
)

#: Root-level files a developer doc may name in code spans.
ROOT_FILES = frozenset(
    {
        "README.md",
        "CONTRIBUTING.md",
        "CHANGELOG.md",
        "SECURITY.md",
        "LICENSE",
        "NOTICE",
        "AGENTS.md",
        "pyproject.toml",
        "mkdocs.yml",
        "action.yml",
        "Dockerfile",
        "docker-compose.yml",
    }
)


def _text() -> str:
    return ARCHITECTURE.read_text(encoding="utf-8")


def test_every_relative_link_in_architecture_resolves() -> None:
    missing: list[str] = []
    for match in LINK_RE.finditer(_text()):
        target = match.group(1).strip()
        if target.startswith(("#", "http://", "https://", "mailto:")):
            continue
        path_part = target.split("#", 1)[0].split("?", 1)[0]
        if not path_part:
            continue
        resolved = (ARCHITECTURE.parent / path_part).resolve()
        if not resolved.exists():
            missing.append(f"{target} -> {resolved}")
        elif not resolved.is_relative_to(ROOT.resolve()):
            missing.append(f"{target} escapes the repository")
    assert missing == [], "docs/ARCHITECTURE.md has dead or escaping relative links: " + "; ".join(missing)


def test_every_repo_path_named_in_architecture_exists() -> None:
    missing: list[str] = []
    for token in CODE_RE.findall(_text()):
        token = token.strip()
        if not token or "://" in token or " " in token:
            continue
        # Runtime shapes and Windows examples are not repository paths.
        if any(char in token for char in "<>*{}%\\~"):
            continue
        if token.startswith(ROOT_PREFIXES) or token in ROOT_FILES:
            if not (ROOT / token).exists():
                missing.append(token)
    assert missing == [], "docs/ARCHITECTURE.md names missing repository paths: " + ", ".join(sorted(set(missing)))
