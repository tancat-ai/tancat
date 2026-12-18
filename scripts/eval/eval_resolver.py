"""eval_resolver.py — Resolution-only evaluation (bypasses LLM skeleton generation).

Tests the resolver engine directly: feeds golden-key placeholder descriptions + pre-scraped
page data to the resolution pipeline and compares resolved locators to expected locators.

Modes:
    ``--mode static``    Uses frozen scraped data in ``scraped_pages/`` (fast, deterministic).
    ``--mode live``      Scrapes live sites first, then resolves (requires running servers).

Supports RAG on/off via ``RAG_ENABLED`` for direct comparison. RAG follows the
product gate: a missing ``RAG_ENABLED`` means ENABLED; ``RAG_ENABLED=0`` opts out::

    python scripts/eval/eval_resolver.py   # RAG on (the product default)
    RAG_ENABLED=0 python scripts/eval/eval_resolver.py  # RAG off

``--heldout`` scores only stories the RAG seed never saw; ``--heldout-split``
chooses which (see ``scripts/eval/heldout_split.py``)::

    python scripts/eval/eval_resolver.py --mode static --heldout              # eval-007/008/010
    python scripts/eval/eval_resolver.py --mode static --heldout-split date    # rotates daily
    python scripts/eval/eval_resolver.py --mode static --heldout-split seed:42 # a fixed rotated split

Usage:
    # Fast — requires saved_scraped_data/ populated
    python scripts/eval/eval_resolver.py --mode static

    # Live — scrapes real sites
    python scripts/eval/eval_resolver.py --mode live

    # Compare RAG on/off
    python scripts/eval/eval_resolver.py --mode static
    RAG_ENABLED=0 python scripts/eval/eval_resolver.py --mode static
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# B-095: run against THIS checkout's `src/`, not an editable install of another
# checkout. sys.path[0] is scripts/eval when run as a script, so without this the
# deferred `from src...` imports resolve through the site-packages editable install.
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

_DATASET_DIR = _PROJECT_ROOT / "scripts" / "eval" / "dataset"
_SCRAPED_DIR = _PROJECT_ROOT / "scripts" / "eval" / "scraped_pages"
#: The captures committed to the repository: the banking mock this repo serves
#: itself. Read FIRST, so the held-out leg runs in a clean checkout (t-1343);
#: the working directory above is then layered on top for third-party pages,
#: which are not ours to publish and are never required.
_COMMITTED_CAPTURES_DIR = _PROJECT_ROOT / "fixtures" / "scraped_pages"

#: Root the eval's own store lives under. ``scratch/`` is gitignored, so an
#: eval run never leaves tracked artefacts behind.
EVAL_STORE_ROOT = _PROJECT_ROOT / "scratch" / "eval_store"

#: The held-out split's store (j-0244). A held-out measurement needs a store
#: that never held the full pack: an exclusion cannot remove patterns a
#: previous full seed already wrote, and the marker would then make the next
#: run skip seeding entirely. Kept separate, and wiped before the seed.
HELDOUT_STORE_ROOT = EVAL_STORE_ROOT / "heldout"

logger = logging.getLogger(__name__)


def isolate_eval_store(root: Path | None = None) -> Path:
    """Point the eval at its own RAG store and return the store path (t-0515).

    The resolver eval read the production store (``<root>/evidence/rag_store.db``)
    and generated-test learning wrote to it too. Setting
    ``AITEST_STORAGE_ROOT``/``TANCAT_WORKSPACE`` before any store is built keeps
    every eval read and write inside its own workspace; a child pytest process
    (the generated-test conftest) inherits the env and lands there as well. An
    operator who already set those variables keeps their choice.

    The storage singleton is rebuilt so an in-process caller that already
    resolved production storage cannot keep pointing at it.
    """
    import os

    from src import storage as storage_mod

    if not os.environ.get("AITEST_STORAGE_ROOT", "").strip():
        # d-0348: honour the canonical TANCAT_STORAGE_ROOT too, so a run and a
        # later compare resolve the same storage root when only it is set.
        canonical = os.environ.get("TANCAT_STORAGE_ROOT", "").strip()
        os.environ["AITEST_STORAGE_ROOT"] = canonical or str(root or EVAL_STORE_ROOT)
    if not os.environ.get("TANCAT_WORKSPACE", "").strip():
        os.environ["TANCAT_WORKSPACE"] = "default"
    storage_mod.reset_storage()
    return storage_mod.get_storage().rag_path()


# ---------------------------------------------------------------------------
# Held-out split (j-0244, d-0060)
# ---------------------------------------------------------------------------


def heldout_story_ids(files: Sequence[str] | None = None) -> tuple[str, ...]:
    """Story ids of a held-out split (default: ``heldout_split.DEFAULT_SPLIT``).

    One list feeds both halves: the seed excludes *files*, and a held-out run
    scores only the story ids derived from the same files. The list lives in
    ``scripts/eval/heldout_split.py`` and nowhere else (t-1120).
    """
    from heldout_split import DEFAULT_SPLIT

    names = tuple(files) if files else DEFAULT_SPLIT
    return tuple(Path(name).stem.split("_", 1)[0] for name in names)


def select_story_placeholders(
    placeholders: list[dict[str, Any]],
    stories: Sequence[str] | None,
) -> list[dict[str, Any]]:
    """Keep only the placeholders that belong to *stories*.

    ``None`` or an empty sequence keeps everything (the whole-dataset run).
    This is what makes a held-out figure computable from the held-out stories
    only: no count from another story can reach the total.
    """
    wanted = {str(s).strip() for s in (stories or ()) if str(s).strip()}
    if not wanted:
        return list(placeholders)
    return [ph for ph in placeholders if ph.get("story_id") in wanted]


# ---------------------------------------------------------------------------
# Golden key loading
# ---------------------------------------------------------------------------


def _load_golden_placeholders(stories: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """Load all golden placeholders from dataset files.

    Returns flat list with keys: action, description, expected_locator,
    tolerance_selectors, target_page, outcome_page, site, site_hash.

    ``site_hash`` is the identity the RAG store scoped this dataset's golden
    patterns under, so the scorer's golden-pattern bonus can match them. Without
    it (the pre-t-0490 state) every pattern carried a non-empty site_hash and
    the bonus was skipped, which is why the RAG A/B measured no difference.

    ``stories`` limits the list to those story ids (``eval-007``); ``None``
    keeps the whole dataset.
    """
    from src.rag_bundled import golden_site_hash

    placeholders: list[dict[str, Any]] = []
    for fpath in sorted(_DATASET_DIR.glob("*.json")):
        data = json.loads(fpath.read_text(encoding="utf-8"))
        site_name = str(data.get("site", ""))
        dataset_site_hash = golden_site_hash(site_name, str(data.get("base_url", "")))
        for crit in data.get("golden_resolutions", []):
            for ph in crit.get("placeholders", []):
                placeholders.append(
                    {
                        "action": ph["action"],
                        "description": ph["description"],
                        "expected_locator": ph["expected_locator"],
                        "tolerance_selectors": ph.get("tolerance_selectors", []),
                        # t-1303: one field held two facts; the resolver pool is
                        # the page holding the element (target), and the arrival
                        # check is the page to reach (outcome).
                        "target_page": ph.get("target_page", ""),
                        "outcome_page": ph.get("outcome_page", ""),
                        # B-093: keep the URL classification. Without it every
                        # golden url_assertion reaches _resolve_placeholder as
                        # None, so the no-fall-through guard never runs.
                        "expected_type": ph.get("expected_type", ""),
                        "site": site_name,
                        "site_hash": dataset_site_hash,
                        "story_id": data.get("id", ""),
                    }
                )
    return select_story_placeholders(placeholders, stories)


# ---------------------------------------------------------------------------
# Scraped data loading / saving
# ---------------------------------------------------------------------------


def load_scraped_pages(
    *,
    committed_dir: Path | None = None,
    local_dir: Path | None = None,
    allow_local_override: bool | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Load the captured pages: the committed set is authoritative (t-1346).

    The committed captures (``fixtures/scraped_pages/``, the banking mock this
    repository serves) are what a clean checkout and CI both have, so they are
    what a number is measured against. A gitignored local capture
    (``scripts/eval/scraped_pages/``) is added only for a URL the repository does
    not hold - a developer's third-party pages still work - and it can never
    silently replace a committed page:

    * if a local capture for a committed URL **differs**, the committed one wins
      and a warning names both files and the element counts, so a stale local
      copy cannot make a developer's run disagree with CI in silence;
    * an override is possible only on request: pass ``allow_local_override=True``
      or set ``AITEST_ALLOW_LOCAL_CAPTURES=1``, and the same warning says the
      override is what was used.

    Each file contains ``{"url": "...", "elements": [...]}``.
    """
    if allow_local_override is None:
        allow_local_override = os.getenv("AITEST_ALLOW_LOCAL_CAPTURES", "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
    committed = committed_dir or _COMMITTED_CAPTURES_DIR
    local = local_dir or _SCRAPED_DIR

    pages: dict[str, list[dict[str, str]]] = {}
    committed_urls: dict[str, str] = {}
    for fpath in sorted(committed.glob("*.json")) if committed.exists() else []:
        data = json.loads(fpath.read_text(encoding="utf-8"))
        url = data.get("url", "") if isinstance(data, dict) else ""
        elements = data.get("elements", []) if isinstance(data, dict) else []
        if url and elements:
            pages[url] = elements
            committed_urls[url] = fpath.name

    for fpath in sorted(local.glob("*.json")) if local.exists() else []:
        data = json.loads(fpath.read_text(encoding="utf-8"))
        url = data.get("url", "") if isinstance(data, dict) else ""
        elements = data.get("elements", []) if isinstance(data, dict) else []
        if not (url and elements):
            continue
        if url not in pages:
            pages[url] = elements
            continue
        if elements == pages[url]:
            continue
        if url not in committed_urls:
            # Two local files claim the same page (the scraper's two naming
            # schemes do this). Nothing committed is at stake; keep the first and
            # name both, so the duplicate is visible rather than silently won.
            logger.warning(
                "two local captures claim %s - keeping the first, ignoring %s (no committed capture "
                "for this page, so nothing in the repository is affected)",
                url,
                fpath.name,
            )
            continue
        if allow_local_override:
            logger.warning(
                "local capture %s DIFFERS from the committed capture for %s and is being USED because "
                "local overrides are enabled (AITEST_ALLOW_LOCAL_CAPTURES): %d elements locally vs %d committed",
                fpath.name,
                url,
                len(elements),
                len(pages[url]),
            )
            pages[url] = elements
        else:
            logger.warning(
                "local capture %s differs from the committed capture for %s - the COMMITTED one wins "
                "(%d elements locally vs %d committed). This run must agree with CI; set "
                "AITEST_ALLOW_LOCAL_CAPTURES=1 only to inspect the local copy.",
                fpath.name,
                url,
                len(elements),
                len(pages[url]),
            )

    if not pages:
        logger.warning(
            "No scraped pages found: neither %s (committed) nor %s (working) has any",
            committed,
            local,
        )
    else:
        logger.info("Loaded %d scraped page(s): committed %s, local %s", len(pages), committed, local)
    return pages


async def scrape_and_save_pages() -> dict[str, list[dict[str, str]]]:
    """Scrape all unique pages from golden keys and save to disk.

    Returns the scraped pages dict (same format as ``load_scraped_pages``).
    """
    from src.scraper import PageScraper

    placeholders = _load_golden_placeholders()
    # t-1303: an element row is scraped at its target; a URL-class row has no
    # target and is named by its outcome, which is what used to be scraped.
    unique_urls: set[str] = {
        ph["target_page"] or ph["outcome_page"] for ph in placeholders if ph["target_page"] or ph["outcome_page"]
    }
    logger.info("Scraping %d unique page(s)...", len(unique_urls))

    scraper = PageScraper()
    pages: dict[str, list[dict[str, str]]] = {}
    _SCRAPED_DIR.mkdir(parents=True, exist_ok=True)

    for url in sorted(unique_urls):
        logger.info("  Scraping %s ...", url)
        elements, error, _final_url = await scraper.scrape_url(url)
        if error:
            logger.warning("    Error: %s", error)
        if elements:
            pages[url] = elements
            # Save to disk
            safe_name = url.replace("://", "_").replace("/", "_").replace(":", "_")[:120]
            out_path = _SCRAPED_DIR / f"{safe_name}.json"
            out_path.write_text(
                json.dumps({"url": url, "elements": elements}, indent=2),
                encoding="utf-8",
            )
            logger.info("    Saved %d elements to %s", len(elements), out_path.name)
        else:
            logger.warning("    No elements scraped")

    return pages


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


def _resolve_placeholder(
    action: str,
    description: str,
    pages_data: dict[str, list[dict[str, str]]],
    target_page: str,
    element_matcher: Any,
    rag_retriever: Any | None = None,
    flow_store: Any | None = None,
    expected_type: str | None = None,
    site_hash: str | None = None,
    outcome_page: str = "",
    from_page: str = "",
) -> str | None:
    """Resolve a single placeholder using ElementMatcher's multi-pass pipeline.

    Args:
        target_page: the page whose DOM holds the element (the resolver pool).
            Empty for a GOTO or a URL assertion, which select nothing.
        outcome_page: the page the step must reach. It is the URL a URL-class
            placeholder is about, so the flow-memory path uses it as the page
            of interest (t-1303).
        from_page: the page the step runs from, carried from the trail. A GOTO
            has no target, so this is what keeps its flow lookup keyed on the
            page the browser was on rather than the page it is going to.
        expected_type: Golden-key classification ("url_assertion", "url", …).
            When set for URL-class placeholders, flow memory (AI-042) resolves
            navigation intent before element matching — a GOTO has no DOM
            element to match.
        flow_store: AI-042 cross-site flow memory store. ``None`` disables the
            flow path (baseline behavior).
        site_hash: The site identity the golden patterns are scoped under. It
            must reach the scorer or ``_golden_pattern_bonus`` skips every
            pattern with a non-empty site_hash (t-0490).

    Returns:
        Resolved locator string, or None if not found.
    """
    from src.placeholder_scorers import PlaceholderScorer

    # AI-042-F1: URL-class placeholders (GOTO / URL-assertion) — navigation
    # intent has no DOM element to match, so resolve via cross-site flow
    # memory first, using the page the placeholder is about (t-1303: the target
    # when it has one, else the page it must reach).
    page_of_interest = from_page or target_page or outcome_page
    if flow_store is not None and page_of_interest and (action in ("GOTO", "URL") or expected_type == "url_assertion"):
        from src.flow_memory import flow_resolved_url

        flow_url = flow_resolved_url(
            flow_store,
            description=description,
            from_url=page_of_interest,
            scraped_urls=pages_data.keys() if isinstance(pages_data, dict) else [],
        )
        if flow_url:
            return flow_url

    # B-093: a URL assertion must not fall through to element matching. The URL
    # branch is the only branch that can answer it; when that branch yields no
    # URL, element ranking silently answers with a lookalike element (``.title``
    # for "cart page title") — the wrong kind of check, which can pass on the
    # wrong page. Refuse to resolve instead.
    if expected_type == "url_assertion":
        return None

    # Filter to the target page if specified (the page holding the element)
    if target_page and target_page in pages_data:
        page_specific = {target_page: pages_data[target_page]}
    else:
        page_specific = pages_data

    # Retrieve golden patterns from RAG if available
    golden_patterns: list[Any] | None = None
    if rag_retriever is not None:
        try:
            golden_patterns = rag_retriever.retrieve(description, action_type=action)
        except Exception:
            pass

    # Pass 0: Exact text match (ASSERT only)
    if action == "ASSERT":
        result = element_matcher.pass0_exact_text_match(action, description, page_specific)
        if result:
            return _element_to_locator(result)

    # Pass 1: Fast text match
    result = element_matcher.pass1_text_match(action, description, page_specific)
    if result:
        return _element_to_locator(result)

    # Pass 3: Scoring-based (match against all elements)
    all_elements: list[dict[str, str]] = []
    for elements in page_specific.values():
        all_elements.extend(elements)

    if not all_elements:
        return None

    # Score each element against the description
    best_score: int | float = -9999
    best_locator: str | None = None
    for element in all_elements:
        selector = _element_to_locator(element)
        score = PlaceholderScorer.compute_element_score(
            action=action,
            description=description,
            element=element,
            selector=selector,
            match_threshold=0.0,
            golden_patterns=golden_patterns,
            site_hash=site_hash,
        )
        if score is not None and score > best_score:
            best_score = score
            best_locator = selector

    return best_locator


def _element_to_locator(element: dict[str, str]) -> str:
    """Extract best locator from an element dict.

    Priority: id > data-test > radio name+value > name > css selector.
    Radio/checkbox pairs are disambiguated by their value attribute — a bare
    ``[name="usageType"]`` matches every option in the group.
    """
    if element.get("id"):
        return f"#{element['id']}"
    if element.get("data-test"):
        return f'[data-test="{element["data-test"]}"]'
    role = str(element.get("role", "")).lower()
    if role in ("radio", "checkbox"):
        name = element.get("name", "")
        value = element.get("value", "")
        if name and value:
            return f"input[name='{name}'][value='{value}']"
        if name:
            return f"[name='{name}']"
    if element.get("name"):
        return f'[name="{element["name"]}"]'
    return element.get("selector", element.get("tag", "*"))


# ---------------------------------------------------------------------------
# Main runner
# ---------------------------------------------------------------------------


async def run_resolver_eval(
    pages: dict[str, list[dict[str, str]]],
    rag_retriever: Any | None = None,
    *,
    stories: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Run resolver-only evaluation against the golden placeholders.

    ``stories`` scores only those story ids - the held-out split - so the
    figure cannot be lifted by a story the RAG seed was given.

    Returns dict with summary stats suitable for HarnessReport.
    """
    from src.element_matcher import ElementMatcher
    from src.placeholder_resolver import PlaceholderResolver

    # AI-042: the resolver harness exercises flow memory too — construct the
    # workspace store (empty/missing → flows disabled, baseline behavior).
    flow_store: Any | None = None
    try:
        from src.flow_memory import FlowMemoryStore

        flow_store = FlowMemoryStore()
    except Exception:
        pass

    placeholders = _load_golden_placeholders(stories=stories)
    resolver = PlaceholderResolver()
    element_matcher = ElementMatcher(resolver, generator=None)

    correct = 0
    total = 0
    per_site: dict[str, dict[str, int]] = {}
    per_story: dict[str, dict[str, int]] = {}
    # t-1303: a URL-class row has no target_page (nothing is selected), but the
    # flow lookup still needs the page the step runs FROM. Nothing in the schema
    # records it for a GOTO, so it comes from the trail: the last page this story
    # named. That is the product's own previous-landing idea, not a third field.
    last_page: dict[str, str] = {}

    for ph in placeholders:
        total += 1
        site = ph["site"] or "unknown"
        if site not in per_site:
            per_site[site] = {"total": 0, "correct": 0}
        per_site[site]["total"] += 1
        story = ph.get("story_id") or "unknown"
        if story not in per_story:
            per_story[story] = {"total": 0, "correct": 0}
        per_story[story]["total"] += 1

        resolved = _resolve_placeholder(
            action=ph["action"],
            description=ph["description"],
            pages_data=pages,
            target_page=ph["target_page"],
            outcome_page=ph["outcome_page"],
            from_page=last_page.get(str(ph.get("story_id") or ""), ""),
            element_matcher=element_matcher,
            rag_retriever=rag_retriever,
            flow_store=flow_store,
            expected_type=ph.get("expected_type"),
            site_hash=ph.get("site_hash"),
        )
        landing = ph["target_page"] or ph["outcome_page"]
        if landing:
            last_page[str(ph.get("story_id") or "")] = landing

        expected = ph["expected_locator"]
        tolerances = ph.get("tolerance_selectors", [])

        matched = resolved is not None and (resolved == expected or resolved in tolerances)
        if matched:
            correct += 1
            per_site[site]["correct"] += 1
            per_story[story]["correct"] += 1

        logger.debug(
            "  %s '%s' → %s (expected: %s) %s",
            ph["action"],
            ph["description"],
            resolved or "None",
            expected,
            "✓" if matched else "✗",
        )

    accuracy = (correct / total * 100) if total > 0 else 0.0

    summary: dict[str, Any] = {
        "total_placeholders": total,
        "correct": correct,
        "accuracy_pct": round(accuracy, 1),
        "per_site": {
            site: {
                "correct": stats["correct"],
                "total": stats["total"],
                "accuracy_pct": round(stats["correct"] / stats["total"] * 100, 1) if stats["total"] > 0 else 0.0,
            }
            for site, stats in sorted(per_site.items())
        },
        "per_story": {
            story: {
                "correct": stats["correct"],
                "total": stats["total"],
                "accuracy_pct": round(stats["correct"] / stats["total"] * 100, 1) if stats["total"] > 0 else 0.0,
            }
            for story, stats in sorted(per_story.items())
        },
    }

    return summary


def _format_summary(summary: dict[str, Any]) -> str:
    """Format summary dict as a readable string."""
    lines = [
        "=" * 70,
        "RESOLVER-ONLY EVALUATION",
        "=" * 70,
        "",
        f"  Placeholders evaluated:  {summary['total_placeholders']}",
        f"  Correct resolutions:     {summary['correct']}",
        f"  Resolution accuracy:     {summary['accuracy_pct']}%",
        "",
        "-" * 70,
        "PER-SITE BREAKDOWN",
        "-" * 70,
    ]

    for site, stats in summary["per_site"].items():
        lines.append(f"  {site}: {stats['correct']}/{stats['total']} ({stats['accuracy_pct']}%)")

    per_story = summary.get("per_story") or {}
    if per_story:
        lines.append("")
        lines.append("-" * 70)
        lines.append("PER-STORY BREAKDOWN")
        lines.append("-" * 70)
        for story, stats in per_story.items():
            lines.append(f"  {story}: {stats['correct']}/{stats['total']} ({stats['accuracy_pct']}%)")

    lines.append("")
    lines.append("=" * 70)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def rag_enabled_for_eval() -> bool:
    """Whether this eval run has RAG on — the product's own gate.

    Delegates to ``src.orchestrator.rag_enabled_by_config`` (B-036 semantics: a
    missing ``RAG_ENABLED`` means ENABLED; only ``RAG_ENABLED=0`` opts out), so
    the eval's label and the run agree with what the product actually does. The
    old local ``== "1"`` check mislabelled and ran a default run RAG off.
    """
    from src.orchestrator import rag_enabled_by_config

    return rag_enabled_by_config()


async def _cmd_static(heldout: bool = False, split_selector: str | None = None) -> int:
    """Run resolver eval against pre-saved scraped data.

    ``heldout`` (j-0244) scores only the held-out stories and seeds the pack
    with those story files excluded, in a store of its own. Both halves follow
    from the same file list, so a held-out figure cannot be produced with the
    full pack by accident.

    ``split_selector`` chooses which files are held back (``--heldout-split``):
    ``default`` keeps eval-007/008/010, ``date``/``date:YYYY-MM-DD``/``seed:X``
    rotate deterministically, and a comma-separated list is taken verbatim. It
    implies ``heldout``.
    """
    # j-0247 (t-1136): a mistyped RAG part switch must STOP the run, not be
    # degraded by the retriever's handler below into "RAG enabled but failed to
    # init - disabling" - that would print a no-RAG number that looks real, on
    # the one path the switches exist for. Validated before any page is loaded
    # or the eval store is touched, so nothing is measured.
    # Imported here, not at module scope: this file must run from a checkout
    # whose `src/` is on sys.path (see the B-095 note at the top).
    from src.rag_switches import RAGSwitchError, validate_rag_switches

    if rag_enabled_for_eval():
        validate_rag_switches()

    pages = load_scraped_pages()
    if not pages:
        print("ERROR: No scraped pages found.", file=sys.stderr)
        print("  Run first: python scripts/eval/eval_resolver.py --mode live", file=sys.stderr)
        return 1

    heldout = heldout or split_selector is not None
    split: dict[str, Any] | None = None
    if heldout:
        from heldout_split import describe_split, split_files

        split = describe_split(_DATASET_DIR, split_files(_DATASET_DIR, split_selector))

    # t-0515: every eval read/write stays in the eval's own store, never the
    # production one. Set before any store (RAG or flow memory) is built.
    # j-0244: a held-out run gets a store of its own, wiped first - the
    # exclusion cannot remove patterns a previous full seed wrote.
    if heldout:
        shutil.rmtree(HELDOUT_STORE_ROOT, ignore_errors=True)
        isolate_eval_store(root=HELDOUT_STORE_ROOT)
    else:
        isolate_eval_store()

    stories = heldout_story_ids([str(f) for f in split["files"]]) if split else None
    rag_enabled = rag_enabled_for_eval()
    rag_retriever = None
    if rag_enabled:
        try:
            from src.rag_bundled import ensure_bundled_seeded
            from src.rag_retriever import RAGRetriever
            from src.rag_store import MilvusLiteBackend, RAGStore, SentenceTransformerEmbedder
            from src.storage import get_storage

            embedder = SentenceTransformerEmbedder()
            backend = MilvusLiteBackend(
                str(get_storage().rag_path()),
                embedder.dimension,
                embedder_identity=embedder.identity,
            )
            store = RAGStore(backend, embedder)
            # Seed the deterministic bundled golden pack into the eval store so
            # RAG-on still measures the goldens (production's learned patterns
            # no longer leak in). A held-out run leaves the held-out files out.
            ensure_bundled_seeded(
                store=store,
                exclude=tuple(str(f) for f in split["files"]) if split else None,
            )
            rag_retriever = RAGRetriever(store)
            logger.info("RAG retriever initialised (isolated store: %s)", get_storage().rag_path())
        except RAGSwitchError:
            # A bad switch value is a configuration error, never a RAG failure:
            # re-raise so it cannot be read as "RAG off" (j-0247/t-1136).
            raise
        except Exception:
            logger.warning("RAG enabled but failed to init — disabling", exc_info=True)

    summary = await run_resolver_eval(pages, rag_retriever, stories=stories)
    print(_format_summary(summary))

    if heldout:
        label = str((split or {}).get("label") or ", ".join(stories or ()))
        print(f"\n[SPLIT: {label}]  (these story files are excluded from the seed)")
    else:
        print("\n[SPLIT: FULL dataset]  (every story, including any the seed holds)")

    if rag_enabled:
        print("[RAG: ENABLED]  (product default; set RAG_ENABLED=0 to compare)")
    else:
        print("[RAG: DISABLED]  (RAG_ENABLED=0)")

    return 0


async def _cmd_live() -> int:
    """Scrape live sites using static scraper (no auth). Fast but limited.

    For stateful pages (saucedemo cart/checkout, automationexercise cart),
    use ``--mode pipeline`` instead.
    """
    print("Scraping live pages (static — no auth, no cart seeding) ...")
    pages = await scrape_and_save_pages()
    if not pages:
        print("ERROR: No pages scraped.", file=sys.stderr)
        return 1

    print(f"\nScraped {len(pages)} page(s). Saved to {_SCRAPED_DIR}/")
    print("Now run: python scripts/eval/eval_resolver.py --mode static")
    return 0


async def _cmd_pipeline() -> int:
    """Scrape pages using StatefulPageScraper — matches the real pipeline.

    Uses credentials and cart seeding so pages like saucedemo.com/cart.html
    and automationexercise.com/view_cart are scraped in their populated state
    (not empty / not 404).  Credentials are loaded from environment:

        SAUCEDEMO_USERNAME=standard_user
        SAUCEDEMO_PASSWORD=secret_sauce
    """
    from src.journey_models import CredentialProfile
    from src.stateful_scraper import StatefulPageScraper

    placeholders = _load_golden_placeholders()

    # Group pages by site to determine scraping strategy
    sites: dict[str, dict[str, Any]] = {}
    for ph in placeholders:
        site = ph["site"]
        url = ph["target_page"] or ph["outcome_page"]
        if site not in sites:
            sites[site] = {"urls": set(), "base_url": ""}
        sites[site]["urls"].add(url)
        # Use the first non-internal URL as the base
        if not sites[site]["base_url"] and not any(
            url.endswith(p) for p in ["/cart.html", "/checkout", "/view_cart", "/products"]
        ):
            sites[site]["base_url"] = url

    _SCRAPED_DIR.mkdir(parents=True, exist_ok=True)
    total_pages = 0

    for site, info in sorted(sites.items()):
        urls = sorted(info["urls"])
        base_url = info["base_url"] or urls[0]

        # Choose scraping strategy per site
        if site == "saucedemo":
            username = os.getenv("SAUCEDEMO_USERNAME", "standard_user")
            password = os.getenv("SAUCEDEMO_PASSWORD", "secret_sauce")
            creds = CredentialProfile(
                label="saucedemo",
                username=username,
                password=password,
            )
            scraper = StatefulPageScraper(base_url, credential_profile=creds)
            logger.info("%s: StatefulPageScraper with credentials (%d page(s))", site, len(urls))

        elif site == "automationexercise":
            # No login needed, but cart seeding helps for /view_cart state
            scraper = StatefulPageScraper(base_url)
            logger.info("%s: StatefulPageScraper (cart seeding, %d page(s))", site, len(urls))

        else:
            # Static sites — use simple PageScraper
            from src.scraper import PageScraper

            static = PageScraper()
            for url in urls:
                logger.info("  %s: scraping %s (static) ...", site, url)
                elements, error, _final_url = await static.scrape_url(url)
                if error:
                    logger.warning("    Error: %s", error)
                if elements:
                    safe_name = url.replace("://", "_").replace("/", "_").replace(":", "_")[:120]
                    out_path = _SCRAPED_DIR / f"{safe_name}.json"
                    out_path.write_text(
                        json.dumps({"url": url, "elements": elements}, indent=2),
                        encoding="utf-8",
                    )
                    logger.info("    Saved %d elements to %s", len(elements), out_path.name)
                    total_pages += 1
            continue

        # Stateful scrape: all URLs in one session
        scraped = await scraper.scrape_urls(urls)
        for url, elements in scraped.items():
            if elements:
                safe_name = url.replace("://", "_").replace("/", "_").replace(":", "_")[:120]
                out_path = _SCRAPED_DIR / f"{safe_name}.json"
                out_path.write_text(
                    json.dumps({"url": url, "elements": elements}, indent=2),
                    encoding="utf-8",
                )
                logger.info("    Saved %d elements to %s", len(elements), out_path.name)
                total_pages += 1
            else:
                logger.warning("    No elements for %s", url)

    print(f"\nScraped {total_pages} page(s) across {len(sites)} site(s). Saved to {_SCRAPED_DIR}/")
    print("Now run: python scripts/eval/eval_resolver.py --mode static")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Resolver-only evaluation — tests resolution accuracy in isolation",
    )
    parser.add_argument(
        "--mode",
        choices=["static", "live", "pipeline"],
        default="static",
        help="static: frozen scraped data | live: static scrape | pipeline: stateful scrape (matches real pipeline)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    parser.add_argument(
        "--heldout",
        action="store_true",
        help=(
            "score only the held-out stories (default: eval-007/008/010) and seed the RAG pack with "
            "those files excluded, in a store of its own - the figure comes from stories the seed never saw"
        ),
    )
    parser.add_argument(
        "--heldout-split",
        metavar="SELECTOR",
        default=None,
        help=(
            "which story files to hold back (implies --heldout): 'default' (eval-007/008/010), 'date' "
            "(stable all day, moves tomorrow), 'date:YYYY-MM-DD', 'seed:<value>' (same split every time), "
            "or file names separated by commas. Files are grouped by site and a group is held out whole, "
            "so a rotated split is three groups (three or four files)"
        ),
    )

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.mode == "pipeline":
        return asyncio.run(_cmd_pipeline())
    if args.mode == "live":
        return asyncio.run(_cmd_live())
    return asyncio.run(_cmd_static(heldout=args.heldout, split_selector=args.heldout_split))


if __name__ == "__main__":
    sys.exit(main())
