"""The dependency holds table and its Dependabot controls are one record.

`CONTRIBUTING.md` (Dependency Management) is the maintainer home for the holds;
`SECURITY.md` stays the user-facing security policy and points at it. These tests
hold the table, the `.github/dependabot.yml` ignore list and the release checklist
together, and keep the audience split from regressing.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONTRIBUTING = ROOT / "CONTRIBUTING.md"
SECURITY = ROOT / "SECURITY.md"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"

REQUIRED_COLUMNS = (
    "dependency",
    "held range",
    "reason",
    "since",
    "revisit trigger",
    "review-by date",
)
REQUIRED_ROWS = {"torch", "grpcio", "pymilvus", "python"}


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _clean(cell: str) -> str:
    return " ".join(cell.replace("`", "").split())


def _dependency_holds() -> tuple[list[str], dict[str, dict[str, str]]]:
    text = _text(CONTRIBUTING)
    marker = "### Dependency holds"
    assert marker in text, "CONTRIBUTING.md has no Dependency holds section"
    section = text.split(marker, 1)[1]
    section = section.split("\n---", 1)[0]
    table_lines = [line.strip() for line in section.splitlines() if line.strip().startswith("|")]
    assert len(table_lines) >= 4, "the dependency holds table is missing"

    headers = [_clean(cell) for cell in table_lines[0].strip("|").split("|")]
    keys = [header.lower() for header in headers]
    rows: dict[str, dict[str, str]] = {}
    for line in table_lines[2:]:
        cells = [_clean(cell) for cell in line.strip("|").split("|")]
        if len(cells) != len(headers):
            continue
        row = dict(zip(keys, cells, strict=True))
        rows[row["dependency"]] = row
    return headers, rows


def _ignored_dependencies() -> set[str]:
    config: dict[str, Any] = yaml.safe_load(_text(DEPENDABOT))
    return {entry["dependency-name"].lower() for update in config["updates"] for entry in update.get("ignore", [])}


def test_the_holds_table_has_the_required_columns_and_rows() -> None:
    headers, rows = _dependency_holds()
    assert [header.lower() for header in headers] == list(REQUIRED_COLUMNS)
    assert REQUIRED_ROWS <= set(rows), f"missing required hold rows: {sorted(REQUIRED_ROWS - set(rows))}"


def test_every_hold_row_has_a_reason_trigger_and_review_date() -> None:
    _, rows = _dependency_holds()
    for dependency, row in rows.items():
        assert row["reason"].strip(), f"{dependency}: no reason"
        assert row["revisit trigger"].strip(), f"{dependency}: no revisit trigger"
        since = date.fromisoformat(row["since"])
        review_by = date.fromisoformat(row["review-by date"])
        assert review_by >= since, f"{dependency}: review-by date is before since"
        assert row["held range"].strip(), f"{dependency}: no held range"


def test_every_dependabot_ignore_entry_has_a_matching_hold_row() -> None:
    _, rows = _dependency_holds()
    ignored = _ignored_dependencies()
    assert ignored, "the uv ecosystem has no ignore list"
    for dependency in sorted(ignored):
        assert dependency in rows, f"{dependency} is ignored in dependabot.yml but has no holds-table row"
        row = rows[dependency]
        assert row["reason"].strip()
        assert row["revisit trigger"].strip()
        assert row["review-by date"].strip()


def test_every_hold_row_is_ignored_or_a_documented_exact_pin() -> None:
    _, rows = _dependency_holds()
    ignored = _ignored_dependencies()
    for dependency, row in rows.items():
        if dependency in ignored:
            continue
        documented_pin = row["held range"].startswith("==") or "exact pin" in row["reason"].lower()
        documented_python_cap = (
            dependency == "python" and "requires-python" in row["held range"] and ">=3.14,<3.15" in row["held range"]
        )
        assert documented_pin or documented_python_cap, (
            f"{dependency} is in the holds table but neither in dependabot.yml ignore nor a documented exact pin"
        )


def test_owner_required_holds_name_their_reasons_and_dates() -> None:
    _, rows = _dependency_holds()
    torch = rows["torch"]
    assert "<2.16" in torch["held range"]
    assert "rapidocr 3.10.1" in torch["reason"].lower()
    assert "q-0576" in torch["revisit trigger"]
    assert torch["review-by date"] == "2027-03-31"

    grpcio = rows["grpcio"]
    assert "1.83.0" in grpcio["held range"]
    assert "Python 3.15" in grpcio["reason"]

    pymilvus = rows["pymilvus"]
    assert "3.0.0" in pymilvus["held range"]
    assert "RAG" in pymilvus["reason"]

    python_hold = rows["python"]
    assert "requires-python >=3.14,<3.15" in python_hold["held range"]
    assert "faiss-cpu" in python_hold["held range"].lower()
    assert "faiss-cpu 1.16.1" in python_hold["reason"]
    assert "cp314" in python_hold["reason"] and "cp315" in python_hold["reason"]
    assert "pyclipper" in python_hold["reason"] and "1.4.0" in python_hold["reason"]
    assert "[ocr]" in python_hold["reason"]
    assert "16 locked packages" in python_hold["reason"]
    assert "uv lock --upgrade" in python_hold["reason"]
    assert "q-0491" in python_hold["revisit trigger"]
    assert "faiss-cpu AND pyclipper" in python_hold["revisit trigger"]
    assert python_hold["since"] == "2026-12-27"
    assert python_hold["review-by date"] == "2027-03-31"


def test_rapidocr_exact_pin_is_documented_as_checked_by_the_review_date() -> None:
    _, rows = _dependency_holds()
    rapidocr = rows["rapidocr"]
    assert rapidocr["held range"] == "==3.10.1"
    assert "review-by date is the check" in rapidocr["reason"].lower()
    assert "review-by date is the check" in rapidocr["revisit trigger"].lower()


def test_security_md_stays_user_facing_and_points_maintainers_to_contributing() -> None:
    security = _text(SECURITY)
    assert security.isascii(), "SECURITY.md must stay ASCII"
    for heading in ("## Supported Versions", "## Reporting a Vulnerability", "## What to Expect"):
        assert heading in security
    pointer = "Maintainers: see [Dependency Management in CONTRIBUTING.md](CONTRIBUTING.md#dependency-management)."
    assert pointer in security
    body = security.replace(pointer, "")
    for forbidden in ("Dependency Management", "Dependabot", "pip-audit", "uvx", "src/code_validator.py"):
        assert forbidden not in body, f"SECURITY.md still carries maintainer content: {forbidden!r}"


def test_dependabot_and_landing_links_point_at_the_right_documents() -> None:
    dependabot_text = _text(DEPENDABOT)
    assert "CONTRIBUTING.md" in dependabot_text
    assert "SECURITY.md" not in dependabot_text
    for page in ("index.html", "pricing.html", "trust.html"):
        assert "SECURITY.md" in _text(ROOT / "landing" / page), f"{page} lost its SECURITY.md link"


def test_release_checklist_names_the_hold_review() -> None:
    docs = (
        ROOT / "docs" / "implementation" / "pypi-first-release.md",
        ROOT / "docs" / "launch" / "launch-checklist.html",
    )
    for path in docs:
        assert "review dependency holds table" in _text(path).lower(), f"{path.name} has no holds review item"


def test_touched_markdown_docs_have_working_relative_links() -> None:
    """A link in a moved/maintainer doc must resolve from that doc's own folder."""
    docs = (
        SECURITY,
        CONTRIBUTING,
        ROOT / "docs" / "implementation" / "pypi-first-release.md",
    )
    link = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
    for doc in docs:
        for match in link.finditer(_text(doc)):
            target = match.group(1).strip()
            if target.startswith("#") or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                continue
            path_part = target.split("#", 1)[0].split("?", 1)[0]
            resolved = (doc.parent / path_part).resolve()
            assert resolved.exists(), (
                f"{doc.relative_to(ROOT)}: relative link {target!r} resolves to missing {resolved}"
            )
            assert resolved.is_relative_to(ROOT.resolve()), (
                f"{doc.relative_to(ROOT)}: relative link {target!r} escapes the repository"
            )
