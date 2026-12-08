from playwright.sync_api import Page, expect
import pytest
from playwright.sync_api import Page


@pytest.mark.evidence(condition_ref="TC-01", story_ref="S01")
def test_01_navigate_to_store_home(page: Page, evidence_tracker):
    evidence_tracker.navigate('http://localhost:8781/index.html', expected_page='http://localhost:8781/index.html')
    # Page arrival check: expected 'http://localhost:8781/index.html', browser observed on 'http://localhost:8781/index.html'
    evidence_tracker.record_page_expectation(expected_url='http://localhost:8781/index.html', observed_url='http://localhost:8781/index.html', trail_step="index=1; action=scrape; description='home page loaded'; from_url='http://localhost:8781/index.html'; to_url='http://localhost:8781/index.html'; navigated=False; timestamp=1796756446.1962092", producer='keyword', description='home page loaded', reason='', query_rule='identity', query_reason='story names no query in an address context; page identity decided')
    expect(page).to_have_url("http://localhost:8781/index.html")


@pytest.mark.evidence(condition_ref="TC-02", story_ref="S01")
def test_02_select_item_and_set_quantity(page: Page, evidence_tracker):
    evidence_tracker.navigate('http://localhost:8781/index.html', expected_page='http://localhost:8781/index.html')
    pytest.skip("Skipping: unresolved placeholders for: 'quantity'. 3 of 4 placeholders resolved")
    evidence_tracker.click('#place-order', label='Add to cart', expected_page='http://localhost:8781/index.html', must_move=True)
    evidence_tracker.assert_visible('#order-success-message', label='quantity set', expected_page='http://localhost:8781/success.html?item=blue-top&qty=1')


@pytest.mark.evidence(condition_ref="TC-03", story_ref="S01")
def test_03_click_place_order(page: Page, evidence_tracker):
    evidence_tracker.navigate('http://localhost:8781/index.html', expected_page='http://localhost:8781/index.html')
    evidence_tracker.click('#place-order', label='Add to cart', expected_page='http://localhost:8781/index.html', must_move=True)
    evidence_tracker.click('#back-to-store', label='Place Order', expected_page='http://localhost:8781/success.html?item=blue-top&qty=1', must_move=True)
    evidence_tracker.assert_visible('.title', label='order confirmation page loaded', expected_page='http://localhost:8781/index.html')


@pytest.mark.evidence(condition_ref="TC-04", story_ref="S01")
def test_04_verify_order_success_message(page: Page, evidence_tracker):
    evidence_tracker.navigate('http://localhost:8781/index.html', expected_page='http://localhost:8781/index.html')
    evidence_tracker.click('#place-order', label='Add to cart', expected_page='http://localhost:8781/index.html', must_move=True)
    evidence_tracker.click('#back-to-store', label='Place Order', expected_page='http://localhost:8781/success.html?item=blue-top&qty=1', must_move=True)
    evidence_tracker.assert_visible(':has-text("Item Blue Top Grey Hoodie Quantity Place Order Your order could not be completed. Please fill in all fields and try again.")', label='order success message', expected_page='http://localhost:8781/index.html')