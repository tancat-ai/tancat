"""t-2137: launch checklist and licence-key ops state the current live truth."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECKLIST = REPO_ROOT / "docs" / "launch" / "launch-checklist.html"
KEY_OPS = REPO_ROOT / "docs" / "security" / "license-key-ops.md"
LIVE_CHECKOUT = "https://www.creem.io/payment/prod_2JKKKU4U8kXS0cwTkVs06m"


def test_launch_checklist_relay_base_is_the_live_store() -> None:
    text = CHECKLIST.read_text(encoding="utf-8")
    assert "https://test-api.creem.io</code> today" not in text
    assert "<code>API_BASE</code> in <code>services/licence-relay/wrangler.toml</code> is the live store base" in text
    assert "<code>https://api.creem.io</code>" in text


def test_launch_checklist_relay_signs_is_ticked_with_a25_evidence() -> None:
    text = CHECKLIST.read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if "The relay signs (t-1753)." in line)
    assert '<input type="checkbox" checked/>' in line
    assert "docs/private/v1-evidence/A25/README.md" in line
    assert "Checked 2026-12-11" in line


def test_launch_checklist_checkout_url_is_live_and_names_both_pages() -> None:
    text = CHECKLIST.read_text(encoding="utf-8")
    line = next(
        line for line in text.splitlines() if "checkoutUrl" in line and "Set " not in line and "landing/" in line
    )
    assert LIVE_CHECKOUT in line
    assert '<input type="checkbox" checked/>' in line
    assert "landing/index.html" in line and "landing/pricing.html" in line
    assert '<code>""</code> today' not in text
    for page in ("landing/index.html", "landing/pricing.html"):
        assert LIVE_CHECKOUT in (REPO_ROOT / page).read_text(encoding="utf-8")


def test_license_key_ops_no_longer_disclaims_the_signing_certificate() -> None:
    text = KEY_OPS.read_text(encoding="utf-8")
    assert "No signed file, no vendored key, no signer" not in text
    assert "ECDSA P-256" in text
    assert "SIGNING_KEY_JWK" in text
    assert "src/licensing/signature.py" in text
