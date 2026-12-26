"""Tests for the intelligent pipeline orchestrator."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.journey_models import ObservedStep, ObservedTrail
from src.journey_scraper import CredentialProfile
from src.orchestrator import TestOrchestrator
from src.spec_analyzer import TestCondition
from src.test_generator import TestGenerator


def _disable_journey_discovery(orchestrator: TestOrchestrator) -> None:
    orchestrator._scrape_journeys_statefully = AsyncMock(return_value=({}, [], {}))  # type: ignore[method-assign]
    # Prevent CartSeedingScraper from making real HTTP calls and overwriting mock data
    orchestrator._placeholder_orchestrator._upgrade_stateful_pages = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda data: data
    )


def test_run_pipeline_replaces_placeholders_with_scraped_locators() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page, expect

def test_checkout(page: Page):
    page.locator({{CLICK:add_to_cart_button}}).click()
    page.goto({{GOTO:cart_url}})
    {{ASSERT:cart_summary}}

# PAGES_NEEDED:
# - products (products)
# - cart (cart)
"""
    )

    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/": (
                [
                    {"selector": "#add-to-cart", "text": "Add To Cart Button", "role": "button"},
                    {
                        "selector": "#cart-summary",
                        "text": "Items in cart",
                        "role": "region",
                        "href": "https://example.com/view_cart",
                    },
                ],
                None,
                "https://example.com/",
            ),
            "https://example.com/products": (
                [{"selector": "#add-to-cart", "text": "Add To Cart Button", "role": "button"}],
                None,
                "https://example.com/products",
            ),
            "https://example.com/view_cart": (
                [
                    {
                        "selector": "#cart-summary",
                        "text": "Items in cart",
                        "role": "region",
                        "href": "https://example.com/view_cart",
                    }
                ],
                None,
                "https://example.com/view_cart",
            ),
        }
    )
    orchestrator.scraper.scrape_url = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            [
                {"selector": "#add-to-cart", "text": "Add To Cart Button", "role": "button"},
                {
                    "selector": "#cart-summary",
                    "text": "Items in cart",
                    "role": "region",
                    "href": "https://example.com/view_cart",
                },
            ],
            None,
            "https://example.com/",
        )
    )

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a customer I want to add a product to the cart",
            conditions="1. User can add an item to cart",
            target_urls=["https://example.com/"],
        )
    )

    # NOTE: :visible suffix removed — Playwright auto-waits for elements before clicking
    # Selector format: prefers ID/data-attr over text-based; label= as separate argument
    # Our improved locator builder prefers #add-to-cart (ID) over button:has-text(...)
    assert (
        "evidence_tracker.click('#add-to-cart', label=" in final_code
        or "evidence_tracker.click('button:has-text(\"Add To Cart Button\")', label=" in final_code
    )
    assert "evidence_tracker.navigate(" in final_code
    assert "https://example.com/view_cart" in final_code
    # B-020: ASSERT can resolve to assert_visible or assert_text depending on LLM assertion_type
    assert (
        "evidence_tracker.assert_visible('#cart-summary', label=" in final_code
        or "evidence_tracker.assert_text('#cart-summary', label=" in final_code
    )
    assert orchestrator.last_result is not None
    assert [journey.test_name for journey in orchestrator.last_result.journeys] == ["test_checkout"]
    scraped_urls = [page.url for page in orchestrator.last_result.scraped_page_records]
    generated_class_names = [page_object.class_name for page_object in orchestrator.last_result.generated_page_objects]
    # URL guessing removed — only seed URLs are scraped statically.
    # Products and cart pages are discovered via journey navigation.
    assert "https://example.com/" in scraped_urls
    # The scraper mock returns data for products/view_cart but only the seed URL
    # is in pages_to_scrape. Journey discovery would populate the rest.
    assert "HomePage" in generated_class_names


def test_run_pipeline_rejects_malformed_skeleton_before_resolution() -> None:
    """Skeleton with hallucinated CSS selectors must be rejected before resolution."""
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page

def test_checkout(page: Page):
    evidence_tracker.click('.btn.primary')

# PAGES_NEEDED:
# - product_page (product page)
"""
    )

    orchestrator = TestOrchestrator(generator)

    try:
        asyncio.run(orchestrator.run_pipeline(user_story="story", conditions="1. criterion"))
        raise AssertionError("Expected malformed skeleton to raise ValueError")
    except ValueError as exc:
        assert (
            "hallucinated CSS selectors" in str(exc).lower()
            or "NEVER GUESS LOCATORS" in str(exc)
            or "CSS class selector" in str(exc).lower()
        )


def test_run_pipeline_normalises_page_object_output_and_pytest_imports() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page, expect

class CartPage:
    def __init__(self, page: Page):
        self.page = page

    def go_to_cart(self):
        page.locator({{CLICK:cart icon or link}})

def test_checkout(page: Page):
    cart_page = CartPage(page)
    {{GOTO:ecommerce_store_home}}
    cart_page.go_to_cart()
    {{CLICK:missing checkout button}}
"""
    )

    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/": (
                [
                    {
                        "selector": 'a[href="/view_cart"]',
                        "text": "Cart",
                        "role": "a",
                        "href": "https://example.com/view_cart",
                    },
                ],
                None,
                "https://example.com/",
            )
        }
    )
    orchestrator.scraper.scrape_url = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            [
                {
                    "selector": 'a[href="/view_cart"]',
                    "text": "Cart",
                    "role": "a",
                    "href": "https://example.com/view_cart",
                },
            ],
            None,
            "https://example.com/",
        )
    )

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a shopper I want to go to cart",
            conditions="1. Go to cart",
            target_urls=["https://example.com/"],
        )
    )

    assert "import pytest" in final_code
    assert "evidence_tracker.navigate(" in final_code
    assert "https://example.com/" in final_code
    # NOTE: :visible suffix removed — Playwright auto-waits for elements before clicking
    assert "evidence_tracker.click('a[href=\"/view_cart\"]'" in final_code
    assert "pytest.skip" in final_code


def test_build_candidate_urls_stays_scoped_to_expected_journey_pages() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    journeys = orchestrator.parser.parse_test_journeys(
        """
from playwright.sync_api import Page

def test_01_add_to_cart(page: Page):
    {{GOTO:home page}}
    {{CLICK:add to cart}}

def test_02_go_to_cart(page: Page):
    {{GOTO:cart page}}
    {{ASSERT:items in cart}}
"""
    )

    discovered = orchestrator._build_candidate_urls(
        seed_urls=["https://example.com/"],
        page_requirements=[],
        journeys=journeys,
        user_story="As a shopper I want to add items to cart",
        conditions="1. Go to cart\n2. Check out",
    )

    # t-0877 (owner's rule, 2026-10-23): the scrape list is the human's URLs and
    # nothing else. This used to assert that a "cart" concept produced a
    # /cart candidate from the shared route vocabulary - a page nobody named and
    # the browser never reached. Inverted: the story's concepts must NOT create
    # an address. Real pages are found by following real links (t-0847).
    assert discovered == ["https://example.com/"], f"a page was invented: {discovered}"


def test_run_pipeline_preserves_page_requirements_metadata() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page

def test_checkout(page: Page):
    {{GOTO:home page}}
    {{CLICK:add to cart}}

# PAGES_NEEDED:
# - home (home)
# - products (products)
"""
    )

    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/": (
                [
                    {"selector": "#hero", "text": "Hero", "role": "region"},
                    {"selector": "#buy", "text": "Add to Cart", "role": "button"},
                ],
                None,
                "https://example.com/",
            ),
            "https://example.com/products": (
                [{"selector": "#buy", "text": "Add to Cart", "role": "button"}],
                None,
                "https://example.com/products",
            ),
        }
    )
    orchestrator.scraper.scrape_url = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            [
                {"selector": "#hero", "text": "Hero", "role": "region"},
                {"selector": "#buy", "text": "Add to Cart", "role": "button"},
            ],
            None,
            "https://example.com/",
        )
    )

    asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a customer I want to buy products",
            conditions="1. Add product to cart",
            target_urls=["https://example.com/"],
        )
    )

    assert orchestrator.last_result is not None
    # PageRequirement now stores keywords (not URLs) — check keywords match
    req_keywords = [page.keyword for page in orchestrator.last_result.page_requirements]
    assert "home" in req_keywords
    assert "products" in req_keywords


def test_run_pipeline_retries_when_skeleton_does_not_generate_one_test_per_criterion() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        side_effect=[
            """
from playwright.sync_api import Page

def test_combined(page: Page):
    {{CLICK:add to cart}}
    {{CLICK:go to cart}}
""",
            """
from playwright.sync_api import Page

def test_01_add_to_cart(page: Page):
    {{CLICK:add to cart}}

def test_02_go_to_cart(page: Page):
    {{CLICK:go to cart}}
""",
        ]
    )

    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/": (
                [{"selector": "#cart", "text": "Cart", "role": "button"}],
                None,
                "https://example.com/",
            )
        }
    )

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a shopper I want to add to cart and go to cart",
            conditions="1. Add to cart\n2. Go to cart",
            target_urls=["https://example.com/"],
        )
    )

    assert generator.generate_skeleton.await_count == 2  # type: ignore[attr-defined]
    assert "def test_01_add_to_cart" in final_code
    assert "def test_02_go_to_cart" in final_code


def test_run_pipeline_generates_one_fragment_per_reviewed_condition_and_combines_results() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.client.generate = AsyncMock(  # type: ignore[method-assign]
        side_effect=[
            """
from playwright.sync_api import Page, expect
import pytest

@pytest.mark.evidence(condition_ref="TC01.01", story_ref="S01")
def test_01_add_to_cart(page: Page, evidence_tracker) -> None:
    evidence_tracker.navigate("{{GOTO:home page}}")
    evidence_tracker.click({{CLICK:add to cart button}}, label="add to cart")

# PAGES_NEEDED:
# - home (home)
""",
            """
from playwright.sync_api import Page, expect
import pytest

@pytest.mark.evidence(condition_ref="TC01.02", story_ref="S01")
def test_02_go_to_cart(page: Page, evidence_tracker) -> None:
    evidence_tracker.navigate("{{GOTO:home page}}")
    evidence_tracker.click({{CLICK:cart link}}, label="cart")

# PAGES_NEEDED:
# - cart (cart)
""",
        ]
    )

    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/": (
                [
                    {"selector": "#buy", "text": "Add to cart", "role": "button"},
                    {
                        "selector": 'a[href="/view_cart"]',
                        "text": "Cart",
                        "role": "a",
                        "href": "https://example.com/view_cart",
                    },
                ],
                None,
                "https://example.com/",
            ),
            "https://example.com/view_cart": (
                [
                    {
                        "selector": 'a[href="/view_cart"]',
                        "text": "Cart",
                        "role": "a",
                        "href": "https://example.com/view_cart",
                    }
                ],
                None,
                "https://example.com/view_cart",
            ),
        }
    )
    orchestrator.scraper.scrape_url = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            [
                {"selector": "#buy", "text": "Add to cart", "role": "button"},
                {
                    "selector": 'a[href="/view_cart"]',
                    "text": "Cart",
                    "role": "a",
                    "href": "https://example.com/view_cart",
                },
            ],
            None,
            "https://example.com/",
        )
    )
    reviewed_conditions = [
        TestCondition(
            id="TC01.01",
            type="happy_path",
            text="add items to cart",
            expected="Meets acceptance criteria.",
            source="Acceptance Criteria 1",
            flagged=False,
            src="manual",
            intent="element_behavior",
        ),
        TestCondition(
            id="TC01.02",
            type="happy_path",
            text="go to cart",
            expected="Meets acceptance criteria.",
            source="Acceptance Criteria 2",
            flagged=False,
            src="manual",
            intent="journey_step",
        ),
    ]

    # B-055: the trailless per-step scope is the whole scrape, so the 'cart link'
    # now has >1 candidate and the resolver consults its semantic ranker (an LLM
    # call on the same mocked client). This test measures FRAGMENT generation -
    # one skeleton per reviewed condition - so stub the ranker to keep generate()
    # at exactly two fragment calls and let the deterministic text-match path
    # resolve the cart link.
    ranker = orchestrator._placeholder_orchestrator._element_matcher._semantic_ranker  # type: ignore[attr-defined]
    ranker.choose_best_candidate = AsyncMock(return_value=None)  # type: ignore[method-assign]
    ranker.choose_best_candidates_batch = AsyncMock(return_value=[])  # type: ignore[method-assign]

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a shopper I want to add to cart and go to cart",
            conditions=(
                "1. [TC01.01] add items to cart -> Expected: Meets acceptance criteria.\n"
                "2. [TC01.02] go to cart -> Expected: Meets acceptance criteria."
            ),
            target_urls=["https://example.com/"],
            reviewed_conditions=reviewed_conditions,
        )
    )

    assert generator.client.generate.await_count == 2  # type: ignore[attr-defined]
    assert "def test_01_add_to_cart" in orchestrator.last_result.skeleton_code  # type: ignore[union-attr]
    assert "def test_02_go_to_cart" in orchestrator.last_result.skeleton_code  # type: ignore[union-attr]
    assert orchestrator.last_result is not None
    assert [journey.test_name for journey in orchestrator.last_result.journeys] == [
        "test_01_add_to_cart",
        "test_02_go_to_cart",
    ]
    assert 'a[href="/view_cart"]' in final_code


def test_run_pipeline_normalises_unsupported_placeholder_actions_before_validation() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page

def test_01_add(page: Page):
    {{ADD:add a product to cart}}
"""
    )
    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(return_value={})  # type: ignore[method-assign]

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="story",
            conditions="1. add to cart",
            target_urls=[],
        )
    )
    # ADD should be normalised to CLICK so placeholder replacement runs.
    assert "{{ADD:" not in final_code


def test_run_pipeline_normalises_placeholder_whitespace_that_breaks_token_matching() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page

def test_01_example(page: Page):
    {{CLICK:product named }}.click()
"""
    )
    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/": (
                [{"selector": "#buy", "text": "Product named", "role": "button"}],
                None,
                "https://example.com/",
            )
        }
    )
    orchestrator.scraper.scrape_url = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            [{"selector": "#buy", "text": "Product named", "role": "button"}],
            None,
            "https://example.com/",
        )
    )

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="story",
            conditions="1. click product",
            target_urls=["https://example.com/"],
            consent_mode="leave-as-is",
        )
    )
    # NOTE: :visible suffix removed — Playwright auto-waits for elements before clicking
    assert "evidence_tracker.click('#buy'" in final_code
    # leave-as-is is written into the generated module for the conftest tracker.
    assert 'CONSENT_MODE = "leave-as-is"' in final_code
    assert "dismiss_consent_overlays(page)" not in final_code


def test_run_pipeline_uses_first_for_duplicate_click_selectors() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page

def test_checkout(page: Page):
    page.locator({{CLICK:add_to_cart_button}}).click()
"""
    )

    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/products": (
                [
                    {"selector": '[data-product-id="1"]', "text": "Add To Cart Button", "role": "button"},
                    {"selector": '[data-product-id="1"]', "text": "Add To Cart Button", "role": "button"},
                ],
                None,
                "https://example.com/products",
            )
        }
    )
    orchestrator.scraper.scrape_url = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            [
                {"selector": '[data-product-id="1"]', "text": "Add To Cart Button", "role": "button"},
                {"selector": '[data-product-id="1"]', "text": "Add To Cart Button", "role": "button"},
            ],
            None,
            "https://example.com/products",
        )
    )

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a customer I want to add a product to the cart",
            conditions="1. Add to cart",
            target_urls=["https://example.com/products"],
        )
    )

    # NOTE: :visible suffix removed — Playwright auto-waits for elements before clicking
    assert "evidence_tracker.click('[data-product-id=\"1\"]'" in final_code


def test_run_pipeline_resolves_steps_against_the_current_journey_page() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page, expect

def test_01_go_to_cart(page: Page):
    {{GOTO:home page}}
    {{CLICK:cart link}}

def test_02_verify_cart(page: Page):
    {{GOTO:cart page}}
    {{ASSERT:cart summary}}
"""
    )

    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/": (
                [
                    {
                        "selector": 'a[href="/view_cart"]',
                        "text": "Cart",
                        "role": "a",
                        "href": "https://example.com/view_cart",
                    },
                    {
                        "selector": "#hero-summary",
                        "text": "Summary",
                        "role": "region",
                    },
                ],
                None,
                "https://example.com/",
            ),
            "https://example.com/view_cart": (
                [
                    {
                        "selector": "#cart-summary",
                        "text": "Cart Summary",
                        "role": "region",
                    }
                ],
                None,
                "https://example.com/view_cart",
            ),
        }
    )
    orchestrator.scraper.scrape_url = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            [
                {
                    "selector": 'a[href="/view_cart"]',
                    "text": "Cart",
                    "role": "a",
                    "href": "https://example.com/view_cart",
                },
                {
                    "selector": "#hero-summary",
                    "text": "Summary",
                    "role": "region",
                },
            ],
            None,
            "https://example.com/",
        )
    )

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a shopper I want to go to cart",
            conditions="1. Go to cart\n2. Verify cart",
            target_urls=["https://example.com/"],
        )
    )

    # t-1049: the emitted goto names the page it expects.
    assert "evidence_tracker.navigate('https://example.com/', expected_page='https://example.com/')" in final_code
    # NOTE: :visible suffix removed — Playwright auto-waits for elements before clicking
    assert "evidence_tracker.click('a[href=\"/view_cart\"]'" in final_code
    assert (
        "evidence_tracker.navigate('https://example.com/view_cart', "
        "expected_page='https://example.com/view_cart')" in final_code
    )
    # B-020: ASSERT can resolve to assert_visible or assert_text depending on LLM assertion_type
    assert (
        "evidence_tracker.assert_visible('#cart-summary'" in final_code
        or "evidence_tracker.assert_text('#cart-summary'" in final_code
    )
    assert "#hero-summary" not in final_code


def test_run_pipeline_uses_semantic_ranker_for_ambiguous_assert_candidates() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page, expect

def test_01_verify_cart(page: Page):
    {{GOTO:cart page}}
    {{ASSERT:items added correctly}}
"""
    )

    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/view_cart": (
                [
                    {
                        "selector": 'a[href="/view_cart"]',
                        "text": "Cart",
                        "role": "a",
                        "href": "https://example.com/view_cart",
                    },
                    {"selector": ".cart_description", "text": "Items added correctly", "role": "div", "href": ""},
                ],
                None,
                "https://example.com/view_cart",
            )
        }
    )
    orchestrator.scraper.scrape_url = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            [
                {
                    "selector": 'a[href="/view_cart"]',
                    "text": "Cart",
                    "role": "a",
                    "href": "https://example.com/view_cart",
                },
                {"selector": ".cart_description", "text": "Items added correctly", "role": "div", "href": ""},
            ],
            None,
            "https://example.com/view_cart",
        )
    )
    orchestrator.semantic_ranker.choose_best_candidate = AsyncMock(  # type: ignore[method-assign]
        return_value={"selector": ".cart_description", "text": "Items added correctly", "role": "div", "href": ""}
    )

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a shopper I want to verify cart contents",
            conditions="1. Verify items in cart",
            target_urls=["https://example.com/view_cart"],
        )
    )

    # B-020: ASSERT can resolve to assert_visible or assert_text
    assert (
        "evidence_tracker.assert_visible('.cart_description'" in final_code
        or "evidence_tracker.assert_text('.cart_description'" in final_code
    )


def test_run_pipeline_injects_consent_helper_in_auto_dismiss_mode() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page, expect

def test_checkout(page: Page):
    page.goto("https://example.com/")
    {{CLICK:go to cart}}
"""
    )

    orchestrator = TestOrchestrator(generator)
    _disable_journey_discovery(orchestrator)
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://example.com/": (
                [
                    {
                        "selector": 'a[href="/view_cart"]',
                        "text": "Cart",
                        "role": "a",
                        "href": "https://example.com/view_cart",
                    }
                ],
                None,
                "https://example.com/",
            )
        }
    )

    async def fake_scrape_url(url: str) -> tuple[list[dict[str, str]], str | None, str]:
        return (
            [
                {
                    "selector": 'a[href="/view_cart"]',
                    "text": "Cart",
                    "role": "a",
                    "href": "https://example.com/view_cart",
                }
            ],
            None,
            url,
        )

    orchestrator.scraper.scrape_url = fake_scrape_url  # type: ignore[assignment]

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a shopper I want to go to cart",
            conditions="1. Go to cart",
            target_urls=["https://example.com/"],
            consent_mode="auto-dismiss",
        )
    )

    # page.goto is normalised to evidence_tracker.navigate
    # evidence_tracker.navigate() calls dismiss_consent_overlays internally,
    # so no explicit injection is needed in auto-dismiss mode
    # t-1049: the emitted goto names the page it expects.
    assert 'evidence_tracker.navigate("https://example.com/", expected_page="https://example.com/")' in final_code
    assert "page.goto(" not in final_code


def test_run_pipeline_advances_after_login_to_resolve_saucedemo_inventory_steps() -> None:
    generator = TestGenerator(output_dir="generated_tests")
    generator.generate_skeleton = AsyncMock(  # type: ignore[method-assign]
        return_value="""
from playwright.sync_api import Page, expect
import pytest

@pytest.mark.evidence(condition_ref="TC-01", story_ref="S01")
def test_01_login(page):
    {{GOTO:home}}
    {{FILL:username input:standard_user}}
    {{FILL:password input:secret_sauce}}
    {{CLICK:login button}}
    {{ASSERT:products page loaded}}

@pytest.mark.evidence(condition_ref="TC-02", story_ref="S01")
def test_02_add_item(page):
    {{GOTO:home}}
    {{FILL:username input:standard_user}}
    {{FILL:password input:secret_sauce}}
    {{CLICK:login button}}
    {{CLICK:add to cart button for Sauce Labs Backpack}}
    {{CLICK:shopping cart link}}

# PAGES_NEEDED:
# - home (homepage)
# - products (products page)
# - cart (shopping cart page)
"""
    )

    orchestrator = TestOrchestrator(generator)
    # scrape_url is ALSO called by _ensure_scraped() for the normalized
    # (trailing-slash) base URL during resolution — must be mocked or the
    # test hits the live site and flakes on CI (bot/consent walls return
    # empty data → resolution fails). Regression: CI-only failure 2026-08-02.
    orchestrator.scraper.scrape_url = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            [
                {"selector": "#user-name", "text": "", "role": "text", "id": "user-name"},
                {"selector": "#password", "text": "", "role": "password", "id": "password"},
                {"selector": "#login-button", "text": "Login", "role": "submit", "id": "login-button"},
            ],
            None,
            "https://www.saucedemo.com/",
        )
    )
    orchestrator.scraper.scrape_all = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "https://www.saucedemo.com": (
                [
                    {"selector": "#user-name", "text": "", "role": "text", "id": "user-name"},
                    {"selector": "#password", "text": "", "role": "password", "id": "password"},
                    {"selector": "#login-button", "text": "Login", "role": "submit", "id": "login-button"},
                ],
                None,
                "https://www.saucedemo.com",
            ),
            "https://www.saucedemo.com/products": ([], None, "https://www.saucedemo.com/products"),
        }
    )
    orchestrator._scrape_journeys_statefully = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            {
                "https://www.saucedemo.com/inventory.html": [
                    {
                        "selector": "#add-to-cart-sauce-labs-backpack",
                        "text": "Add to cart",
                        "role": "button",
                        "id": "add-to-cart-sauce-labs-backpack",
                        "data_test": "add-to-cart-sauce-labs-backpack",
                    },
                    {
                        "selector": '.shopping_cart_link[data-test="shopping-cart-link"]',
                        "text": "",
                        "role": "a",
                        "href": "https://www.saucedemo.com/cart.html",
                        "classes": "shopping_cart_link",
                        "data_test": "shopping-cart-link",
                    },
                ],
                "https://www.saucedemo.com/cart.html": [
                    {
                        "selector": "#checkout",
                        "text": "Checkout",
                        "role": "button",
                        "id": "checkout",
                    }
                ],
            },
            [
                "https://www.saucedemo.com",
                "https://www.saucedemo.com/inventory.html",
                "https://www.saucedemo.com/cart.html",
            ],
            {
                # t-0978: the login redirect is the landing for "products
                # page loaded". The scraper records the click; the ASSERT has
                # no separate scrape step, so the trail completion fills it.
                "test_01_login": ObservedTrail(
                    steps=[
                        ObservedStep(
                            0,
                            "click",
                            description="login button",
                            from_url="https://www.saucedemo.com",
                            to_url="https://www.saucedemo.com/inventory.html",
                            navigated=True,
                            scraped=True,
                            selector_used="#login-button",
                        )
                    ]
                )
            },
        )
    )
    # Prevent CartSeedingScraper from making real HTTP calls and overwriting mock data
    orchestrator._placeholder_orchestrator._upgrade_stateful_pages = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda data: data
    )

    final_code = asyncio.run(
        orchestrator.run_pipeline(
            user_story="As a user I want to log in and add items to my cart",
            conditions="1. Log in\n2. Add at least one item to the cart",
            target_urls=["https://www.saucedemo.com"],
        )
    )

    assert "def test_01_login(page: Page, evidence_tracker):" in final_code
    assert "def test_02_add_item(page: Page, evidence_tracker):" in final_code
    # B-021: "products page loaded" is a page-state assertion — now resolved
    # as a URL assertion (expect(page).to_have_url(...)) instead of pytest.skip.
    assert "to_have_url" in final_code
    # Concrete placeholders SHOULD resolve correctly using stateful scraping data.
    # AI-067: the emitted call also carries ``expected_page`` — the page the
    # locator was resolved against — so the evidence sidecar can flag a step
    # that runs somewhere else. The label/selector check is unchanged.
    assert (
        "evidence_tracker.click('#add-to-cart-sauce-labs-backpack', label='add to cart button for Sauce Labs Backpack'"
    ) in final_code
    assert "expected_page='https://www.saucedemo.com" in final_code
    # B-055: without an observed trail the per-step scope is the whole scrape, so
    # the "shopping cart link" now resolves to the real link on inventory.html
    # (a click) instead of the old fabricated GOTO navigate to the cart URL.
    assert (
        "evidence_tracker.click('a[href=\"https://www.saucedemo.com/cart.html\"]', label='shopping cart link'"
    ) in final_code


def test_orchestrator_passes_credential_to_scraper() -> None:
    """CredentialProfile passed to TestOrchestrator is stored and available for scraping."""
    generator = TestGenerator(output_dir="generated_tests")
    profile = CredentialProfile(label="saucedemo", username="standard_user", password="secret_sauce")
    orchestrator = TestOrchestrator(generator, credential_profile=profile)

    assert orchestrator._credential_profile is profile
    # Access through profile variable to avoid mypy narrowing issues
    assert profile.username == "standard_user"
    assert profile.password == "secret_sauce"


def test_orchestrator_without_credential_profile() -> None:
    """TestOrchestrator works without a credential profile (backward compatibility)."""
    generator = TestGenerator(output_dir="generated_tests")
    orchestrator = TestOrchestrator(generator)

    assert orchestrator._credential_profile is None


# ---------------------------------------------------------------------------
# B-036 Phase 1: RAG always-on by default, RAG_ENABLED=0 opts out
# ---------------------------------------------------------------------------


def test_build_rag_retriever_default_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """B-036: with RAG_ENABLED unset, the retriever is built (always-on)."""
    monkeypatch.delenv("RAG_ENABLED", raising=False)
    retriever = TestOrchestrator._build_rag_retriever()
    assert retriever is not None


def test_build_rag_retriever_opt_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """B-036: RAG_ENABLED=0 remains honoured as an opt-out."""
    monkeypatch.setenv("RAG_ENABLED", "0")
    assert TestOrchestrator._build_rag_retriever() is None


# ---------------------------------------------------------------------------
# B-036 Phase 2: bundled auto-seed hook
# ---------------------------------------------------------------------------


def test_orchestrator_auto_seeds_bundled_when_rag_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B-036 Phase 2: first-run bundled auto-seed runs when RAG is on."""
    monkeypatch.delenv("RAG_ENABLED", raising=False)
    seeded = MagicMock()
    monkeypatch.setattr("src.rag_bundled.ensure_bundled_seeded", seeded)
    generator = TestGenerator(output_dir="generated_tests")
    TestOrchestrator(generator)
    seeded.assert_called_once()


def test_orchestrator_seed_failure_does_not_break_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing auto-seed degrades: orchestrator construction still succeeds."""
    monkeypatch.delenv("RAG_ENABLED", raising=False)

    def _boom() -> None:
        raise RuntimeError("offline")

    monkeypatch.setattr("src.rag_bundled.ensure_bundled_seeded", _boom)
    generator = TestGenerator(output_dir="generated_tests")
    orchestrator = TestOrchestrator(generator)
    assert orchestrator is not None


def test_orchestrator_skips_auto_seed_when_rag_opted_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RAG_ENABLED=0 → no retriever → the seed hook is never reached."""
    monkeypatch.setenv("RAG_ENABLED", "0")
    seeded = MagicMock()
    monkeypatch.setattr("src.rag_bundled.ensure_bundled_seeded", seeded)
    generator = TestGenerator(output_dir="generated_tests")
    TestOrchestrator(generator)
    seeded.assert_not_called()
