"""The website's claims, registered once and held to their sources (j-0426, audit t-1863).

`docs/implementation/landing-claims.json` is one row per claim: the claim, the page(s) it appears on, its kind, the
product source that backs it, and the date it was last checked. The audit behind it
(the t-1863 landing-claims audit) found 80 claims, 24 repeated,
5 wrong or out of date.

What these tests guard:

1. the register is well formed - every row has the fields, the kind and status are from the
   allowed sets, ids are unique;
2. no claim is still marked wrong (the two false ones were fixed);
3. every page and every source file the register names exists;
4. every `match` still holds - the file still contains the string the claim rests on;
5. every price, version and named feature a page shows is registered - a new `$n`, a new
   `version x.y.z`, a new `Python x.y`, or a new bullet on the pricing page fails until it is;
6. the repeats across pages are the ones the audit allowed.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

import pytest

from src.licensing.pricing import CURRENCY_SYMBOL, PRICE_PER_DEPLOYMENT, RENEWAL_PER_YEAR

REPO_ROOT = Path(__file__).resolve().parent.parent
LANDING = REPO_ROOT / "landing"
#: The register lives outside landing/ on purpose: landing/ is the published site root, and
#: tests/test_site_publish_manifest.py and tests/test_website_site_health.py both forbid a
#: non-site file (a .json) there. docs/implementation/ is where the other landing records live.
REGISTER = REPO_ROOT / "docs" / "implementation" / "landing-claims.json"
PYPROJECT = REPO_ROOT / "pyproject.toml"

KINDS = {"feature", "number", "legal", "support", "comparison"}
STATUSES = {"verified", "external", "out_of_date", "wrong"}
REQUIRED = {"id", "claim", "pages", "kind", "source", "status", "verified"}

#: Rows that legitimately appear on more than one page - the audit's list, with the one noise
#: pair it called out (c20/c49: "5 runs / 3 exports" restated on the pricing card; c11/c12: the
#: egress claim's two phrasings on trust.html). A new repeat must be judged and added here.
ALLOWED_REPEATS = {
    "c10",
    "c11",
    "c12",
    "c15",
    "c16",
    "c17",
    "c18",
    "c19",
    "c20",
    "c22",
    "c23",
    "c25",
    "c26",
    "c27",
    "c28",
    "c30",
    "c31",
    "c32",
    "c33",
    "c49",
    "c51",
    "c53",
    "c54",
    "c55",
    "c60",
    "c63",
    "c64",
    "c65",
    "c66",
    "c68",
    "c69",
    "c70",
    "c71",
    "c72",
    "c73",
    "c75",
    "c76",
}


def _load() -> dict:
    return json.loads(REGISTER.read_text(encoding="utf-8"))


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_register_is_well_formed() -> None:
    doc = _load()
    claims = doc["claims"]
    assert len(claims) >= 80, f"only {len(claims)} rows - the audit found 80 claims"
    ids = [c["id"] for c in claims]
    assert len(ids) == len(set(ids)), "two rows share an id"
    for row in claims:
        missing = REQUIRED - row.keys()
        assert not missing, f"{row.get('id')} is missing {sorted(missing)}"
        assert re.fullmatch(r"c\d+", row["id"]), row["id"]
        assert row["claim"].strip(), f"{row['id']} has no claim text"
        assert row["pages"] and all(p.endswith(".html") for p in row["pages"]), row["id"]
        assert row["kind"] in KINDS, f"{row['id']} kind {row['kind']!r}"
        assert row["status"] in STATUSES, f"{row['id']} status {row['status']!r}"
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["verified"]), row["id"]


def test_no_claim_is_marked_wrong_any_more() -> None:
    """j-0426: the two false claims were fixed - nothing may sit in the register as wrong."""
    wrong = [c["id"] for c in _load()["claims"] if c["status"] == "wrong"]
    assert wrong == [], f"claims still marked wrong: {wrong}"


def test_every_page_the_register_names_exists() -> None:
    for row in _load()["claims"]:
        for page in row["pages"]:
            assert (LANDING / page).exists(), f"{row['id']} names a missing page {page}"


def test_every_source_file_the_register_names_exists() -> None:
    pattern = re.compile(r"[A-Za-z0-9_./-]+\.(?:py|iss|toml|md|yml|html|json|png|txt|sh|ps1|pdf|csv)")
    for row in _load()["claims"]:
        for token in pattern.findall(row["source"]):
            path = token.rstrip(".,;")
            assert (REPO_ROOT / path).exists(), f"{row['id']} names a source that is gone: {path}"


def test_every_registered_source_still_matches() -> None:
    """A claim rests on a string in a file; if the string moved, the claim is unproven."""
    checked = 0
    for row in _load()["claims"]:
        for m in row.get("match", []):
            path = REPO_ROOT / m["file"]
            assert path.exists(), f"{row['id']}: source file {m['file']} is gone"
            assert m["contains"] in _text(path), f"{row['id']}: {m['file']} no longer contains {m['contains']!r}"
            checked += 1
    assert checked >= 10, f"only {checked} claims carry a source match - the register went soft"


def _unregister_prices_and_versions() -> list[str]:
    doc = _load()
    claims_text = " ".join(c["claim"] for c in doc["claims"])
    problems: list[str] = []
    version = re.search(r'^version = "([^"]+)"', _text(PYPROJECT), re.M)
    assert version, "pyproject has no version"
    allowed_amounts = {0, PRICE_PER_DEPLOYMENT, RENEWAL_PER_YEAR}
    for page in sorted(LANDING.glob("*.html")):
        text = html.unescape(_text(page))
        for amount in re.findall(r"\$\s?(\d[\d,]*)", text):
            n = int(amount.replace(",", ""))
            if n not in allowed_amounts:
                problems.append(f"{page.name}: ${amount} is not a published price")
            if f"{CURRENCY_SYMBOL}{n}" not in claims_text:
                problems.append(f"{page.name}: ${amount} is not in the register")
        for shown in re.findall(r"\bversion\s+(\d+\.\d+\.\d+)", text):
            if shown != version.group(1):
                problems.append(f"{page.name}: version {shown} is not pyproject's {version.group(1)}")
            if shown not in claims_text:
                problems.append(f"{page.name}: version {shown} is not in the register")
        for py in re.findall(r"\bPython\s+(\d+\.\d+)", text):
            if f"Python {py}" not in claims_text:
                problems.append(f"{page.name}: Python {py} is not in the register")
    return problems


def test_every_price_and_version_a_page_shows_is_registered() -> None:
    problems = _unregister_prices_and_versions()
    assert problems == [], "\n".join(problems)


def _pricing_bullets() -> list[str]:
    text = _text(LANDING / "pricing.html")
    out = []
    for m in re.finditer(r"<li[^>]*>(.*?)</li>", text, re.S):
        spans = re.findall(r"<span[^>]*>(.*?)</span>", m.group(1), re.S)
        raw = spans[-1] if spans else m.group(1)
        label = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", raw))).strip()
        if label:
            out.append(label)
    return out


def test_every_named_feature_on_the_pricing_page_is_registered() -> None:
    """A new bullet on the pricing card is a new claim - it fails until it has a row."""
    doc = _load()
    bullets = doc.get("pricing_bullets", {})
    ids = {c["id"] for c in doc["claims"]}
    for label in _pricing_bullets():
        key = label.replace("\u2019", "'").replace("\u00b7", "-")
        match = next((v for k, v in bullets.items() if k.replace("\u2019", "'") == key), None)
        assert match is not None, f"pricing bullet not registered: {label!r}"
        assert match in ids, f"pricing bullet points at a missing claim: {label!r} -> {match}"
        row = next(c for c in doc["claims"] if c["id"] == match)
        assert "pricing.html" in row["pages"], f"{match} does not list pricing.html"


def test_repeats_across_pages_are_the_ones_the_audit_allowed() -> None:
    repeated = {c["id"] for c in _load()["claims"] if len(c["pages"]) > 1}
    unexpected = sorted(repeated - ALLOWED_REPEATS)
    assert unexpected == [], f"claims repeated on several pages without a decision: {unexpected}"


def test_the_egress_scan_is_wired_into_ci() -> None:
    """Trust page: a scan in CI fails the build on a new outbound call site - and it does now."""
    ci = _text(REPO_ROOT / ".github" / "workflows" / "ci.yml")
    assert "scripts/audit_egress.py" in ci, "the egress audit is not run by any workflow"
    assert "uv run python scripts/audit_egress.py" in ci


@pytest.mark.parametrize("page", ["install.html", "trust.html", "pricing.html"])
def test_the_two_false_claims_are_fixed_on_the_page(page: str) -> None:
    text = _text(LANDING / page).lower()
    if page == "install.html":
        assert "your licence are never touched" not in text, (
            "the old sentence says an uninstall never touches the licence - it asks first"
        )
        assert "an uninstall asks first" in text
    if page == "trust.html":
        assert "a scan in ci fails the build" in text


def test_jira_markdown_is_not_sold_as_a_jira_export() -> None:
    """Jira Cloud does not import JUnit or this Markdown: it is Jira-ready Markdown only."""
    from src.report_formatters import generate_jira_report

    index = _text(LANDING / "index.html")
    pricing = _text(LANDING / "pricing.html")
    terms = _text(LANDING / "terms.html")
    assert "Jira-ready Markdown to paste or attach into a Jira issue" in index
    assert "convert anything by hand" not in index
    assert "Jira-ready Markdown report" in pricing
    assert "Jira-ready Markdown report" in terms
    for page in sorted(LANDING.glob("*.html")):
        text = _text(page)
        assert "Jira export" not in text, f"{page.name} calls it a Jira export"
        assert "Jira evidence export" not in text, f"{page.name} calls it a Jira evidence export"

    for doc in (
        REPO_ROOT / "docs" / "user" / "guides" / "evidence.md",
        REPO_ROOT / "docs" / "user" / "reference" / "licensing.md",
    ):
        text = _text(doc)
        assert "Jira-ready Markdown" in text, f"{doc.name} does not name Jira-ready Markdown"
        assert "Jira export" not in text, f"{doc.name} calls it a Jira export"

    ui_help = _text(REPO_ROOT / "src" / "ui" / "streamlit_app.py")
    assert "Jira-ready Markdown report header" in ui_help
    assert "Jira test-case IDs" not in ui_help
    headless = _text(REPO_ROOT / "src" / "cli" / "headless.py")
    assert "Jira-ready Markdown report_jira.md header" in headless

    usage_meter = _text(REPO_ROOT / "src" / "usage_meter.py")
    assert "Jira-ready Markdown report" in usage_meter
    assert "add the Jira-ready Markdown report" in usage_meter
    assert "Page Object Model mode and CI runs" in usage_meter
    assert "The Jira-ready Markdown report is a Pro feature. Buy a licence at tancat.dev to use it." in usage_meter
    assert "Jira export" not in usage_meter
    assert "Jira import" not in usage_meter

    for source in sorted((REPO_ROOT / "src").rglob("*.py")):
        text = _text(source)
        rel = source.relative_to(REPO_ROOT)
        assert "Jira export" not in text, f"{rel} still says Jira export"
        for line in text.splitlines():
            if "Jira import" in line and "not a Jira import file" not in line:
                raise AssertionError(f"{rel} still sells a Jira import: {line.strip()}")

    for current_doc in (
        REPO_ROOT / "README.md",
        REPO_ROOT / "docs" / "ARCHITECTURE.md",
        REPO_ROOT / "docs" / "ci.md",
        REPO_ROOT / "docs" / "parity.md",
        REPO_ROOT / "docs" / "PROJECT_KNOWLEDGE.md",
    ):
        assert "Jira export" not in _text(current_doc), f"{current_doc.name} still says Jira export"

    report = generate_jira_report([], test_execution_date="2026-12-24", project_key="PAY")
    header_lines = report.splitlines()[:8]
    assert any(line.startswith("Jira-ready Markdown - paste or attach") for line in header_lines)
    assert any("Jira Cloud does not import this file automatically" in line for line in header_lines)
    assert "Project: PAY" in header_lines
