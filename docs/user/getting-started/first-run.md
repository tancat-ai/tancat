---
description: Your first TanCat run - one user story end to end, from paste to generated Playwright pytest test, with the expected output at each stage.
---

# Your first run

!!! tip "If you have not chosen a model yet"

    On a fresh install TanCat looks for a local model server before it shows the
    settings: llama.cpp on `http://127.0.0.1:9931` (current llama.cpp defaults to
    port 9931) or `http://127.0.0.1:8080` (older setups and TanCat's launcher),
    Ollama on `http://127.0.0.1:11434`, and LM Studio on `http://127.0.0.1:1234`,
    one second each. If one answers, the sidebar offers it - "Use it" saves the
    provider, base URL and model, and the settings form is already correct. The CLI
    does the same at startup: if a local model answers it prints
    "Found ... - using it." and uses it; if none answers it says so once and points
    at [Configure your LLM](configure-llm.md). The probe only touches those four
    loopback addresses, and never runs on a machine that already has a provider
    saved or set in the environment.

This page takes one real story through the whole pipeline. It is the same story
the project uses as a CLI baseline, so the output below is what the tool
actually produces.

!!! note "Walkthrough video (to be recorded)"
    A short screen recording is planned for this page. It should show, in one
    take and with no cuts:

    1. Launch the UI with `bash launch_ui.sh`.
    2. Press **Check My LLM** and show the green report.
    3. Paste the story below into **Requirements**.
    4. Build the requirements, review each one, and sign off. TanCat then builds the test cases.
    5. Confirm the test cases, then press **Generate tests**.
    6. Open **Run & Fix**, run the suite, and show the result line.
    7. Open **Evidence & Reports** and show one per-step screenshot.

    The recording will be embedded here. Until then this note is the
    specification for it, not a broken link.

## The story

Paste this into the **Requirements** box (or into the CLI's "Enter User Story"):

```text
As a customer, I want to browse products on the website and add them to my cart so that I can purchase them later.

1. Navigate to the automationexercise.com home page
2. Click the Products link in the header navigation to go to the products page
3. On the products page, click the Add to cart button for Blue Top
4. Verify a confirmation message appears indicating the product was added to cart
5. Click the Cart link in the header navigation to go to the cart page
6. Verify the cart page displays the product that was added with its name and price
```

Set the target URL to `https://automationexercise.com` when the UI asks for it.

## What happens

1. **Requirements and test cases.** TanCat analyses the story and builds the
   requirements to test - one row per acceptance criterion. Review each row and
   sign off. TanCat then builds the test cases - one row per scenario - for you
   to confirm before generation.
2. **Generate.** The LLM writes one pytest function per confirmed test case,
   with a placeholder where each locator belongs.
3. **Scrape.** TanCat opens the page and captures the real DOM.
4. **Resolve.** Each placeholder is scored against the scraped elements and
   replaced with the best selector.
5. **Write.** The finished test package is saved under
   `Documents\TanCat\runs\<run-id>\package\` on Windows (`~/TanCat/runs/<run-id>/package/`
   elsewhere). No flat `generated_tests/` copy is written; older flat packages already on disk
   are left where they are, not moved. See
   [Where TanCat saves files](install.md#where-tancat-saves-files).

## The generated test

Resolution produces a plain pytest file. This is criterion 4, exactly as written
for the story above:

```python
@pytest.mark.evidence(condition_ref="TC-04", story_ref="S01")
def test_04_verify_confirmation_message(page: Page, evidence_tracker):
    evidence_tracker.navigate("https://automationexercise.com/")
    evidence_tracker.click('a[href="/products"]', label="Products", expected_page="https://automationexercise.com/")
    evidence_tracker.click(
        '.add-to-cart.btn[data-product-id="1"]',
        label="Add to cart",
        expected_page="https://automationexercise.com/products",
    )
    evidence_tracker.assert_visible(
        "#cartModal", label="product added to cart", expected_page="https://automationexercise.com/products"
    )
```

The selectors - `a[href="/products"]`, `.add-to-cart.btn[data-product-id="1"]`,
`#cartModal` - came from the live page, not from the model.

## Run it

In the UI, open **Run & Fix** and run the current suite. In the CLI, choose
**Run Generated Tests**. The summary line has this shape:

```text
Run Results: ✅ 6 passed, 0 failed, 0 errors, 0 skipped in 24.5s
```

The counts and time depend on the story and the site; the format is the point.
Each passing test also writes an evidence record (a JSON file beside the test) - see
[Evidence and reports](../guides/evidence.md).

!!! tip "Learned locators follow the project"
    Learned locators follow the project: the UI and the interactive CLI share one
    set of learned locators per project, so a second run of the same project
    resolves faster. The interactive CLI reads the project you named in the UI
    automatically. For a headless command, see
    [Share a project between the UI and the CLI](install.md#share-a-project-between-the-ui-and-the-cli).

## The CLI

`tancat` opens the same pipeline as a menu on Windows, macOS and Linux; `tancat run`
runs it headlessly for local scripts and scheduled jobs. (`python -m cli.main` starts the same menu
from the active environment; `.venv\Scripts\python -m cli.main` is the Windows
form.) A terminal frame rendered from the real output of `tancat run` against a short story:

![The TanCat CLI: a terminal frame rendered from real tancat run output that generates five
pytest tests from a short story and prints each pipeline stage and the final summary.](../assets/cli-run.png)

See [CLI and headless](../guides/cli-and-ci.md) for the full headless command list and
local licence setup.

## Next

- [How the pipeline works](../guides/pipeline.md)
- [Placeholders, resolution and skips](../guides/skips.md)
- [Evidence and reports](../guides/evidence.md)
- [CLI and headless](../guides/cli-and-ci.md)
