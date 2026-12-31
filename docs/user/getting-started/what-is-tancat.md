---
description: What TanCat is - a self-hosted tool that turns a plain-language user story into executable Playwright pytest tests using your own LLM.
---

# What TanCat is

TanCat turns a plain-language user story into executable Playwright pytest
tests. The selectors in those tests are read from the real page, so they do not
hallucinate. It runs against your own LLM - a local llama.cpp server, Ollama, LM
Studio, or a cloud provider you choose.

```
User story (natural language)
    |
    v
Skeleton generation   - the LLM writes the test structure with placeholders
    |
    v
DOM scraping          - the real page structure is captured
    |
    v
Placeholder resolution - placeholders become real selectors
    |
    v
Executable pytest file (sync format, ready to run)
```

## Two phases, not one

A single "write me a Playwright test" prompt asks the model to invent selectors
it cannot see. TanCat splits the job:

1. **Skeleton.** The LLM writes one test function per acceptance criterion, with
   a typed placeholder where a locator belongs, for example
   `{{CLICK:Add to cart for Blue Top}}`.
2. **Resolution.** TanCat scrapes the page, scores the real elements against the
   placeholder, and replaces the placeholder with the best selector. Selectors
   are matched locally from the scraped DOM. Scraped candidate records and
   element lists go to the configured model only during placeholder resolution,
   self-healing and optional vision enrichment.

The split is what makes the selectors real. See
[How the pipeline works](../guides/pipeline.md) and
[Placeholders, resolution and skips](../guides/skips.md).

## Your LLM, your machines

TanCat talks to the LLM endpoint you configure, the application under test, our
licence service when you activate a key or install an update, and pypi.org for
the optional daily version check. Point it at a local or self-hosted model and
your stories, page content and generated tests stay on your network; cloud
OpenAI and OpenRouter are supported too. The
[egress audit](/trust.html#egress)
is the published record of these calls.

## Where it runs

- **Streamlit UI** - the primary interface, for non-technical testers.
  `bash launch_ui.sh`, then <http://localhost:8501>.
- **CLI** - an interactive terminal menu. Run `tancat` (or `python -m cli.main`)
  on Windows, macOS or Linux.
- **Docker** - the image runs the Streamlit UI on port 8080 inside the
  container.

![The TanCat Test Generator screen in the Streamlit UI: navigation and a Model sidebar with Model connection, Model address and Model, and the main area with Pages to test, the Requirements box, Requirements to Test, Test Cases and the Generate tests button.](../assets/streamlit-test-generator.png)

*The Test Generator screen. Set the model in the sidebar, paste a story, review the requirements and test cases, and press Generate tests.*

Ready to install it? Start at [Install](install.md).
