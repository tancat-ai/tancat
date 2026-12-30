"""Website health: the landing/docs gaps closed for the t-0577 audit.

Offline and fast - it reads the committed HTML, sitemap, Markdown and MkDocs
config. It pins each fix so a later edit cannot silently drop a 404 page, an
Open Graph tag on a sub-page, the docs favicon, a per-page description,
the docs entry in the root sitemap, or the mobile nav.

The live build is covered separately: CI job ``docs-build`` runs
``mkdocs build --strict`` and ``pages-deploy`` stages the site.
"""

from __future__ import annotations

import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LANDING = PROJECT_ROOT / "landing"
DOCS = PROJECT_ROOT / "docs" / "user"
MKDOCS = PROJECT_ROOT / "mkdocs.yml"

#: Sub-pages the audit found without Open Graph tags (index.html always had them).
OG_SUBPAGES = ("install.html", "privacy.html", "terms.html", "dpa.html")
OG_PROPERTIES = (
    "og:type",
    "og:site_name",
    "og:locale",
    "og:url",
    "og:title",
    "og:description",
    "og:image",
    "og:image:width",
    "og:image:height",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _docs_pages() -> list[Path]:
    return sorted(DOCS.rglob("*.md"))


def _front_matter(text: str) -> str | None:
    """Return the YAML front-matter block, or None when the page has none."""
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    return text[3:end]


# --- 404 pages ---------------------------------------------------------------


def test_landing_404_exists_and_is_noindex() -> None:
    html = _read(LANDING / "404.html")
    assert 'name="robots" content="noindex"' in html
    assert "This page does not exist." in html


def test_landing_404_uses_root_absolute_internal_links() -> None:
    """GitHub Pages serves this one file for a missing URL at any depth.

    A request for /docs/typo returns the root 404.html with the URL unchanged,
    so relative links would resolve under /docs/ and break. Every internal link
    must be root-absolute.
    """
    html = _read(LANDING / "404.html")
    refs = re.findall(r'(?:href|src)="([^"]+)"', html)
    assert refs
    for ref in refs:
        if ref.startswith(("https://", "mailto:", "#")):
            continue
        assert ref.startswith("/"), f"404 page uses a depth-relative link: {ref}"
    assert 'href="/"' in html
    assert 'href="/docs/"' in html


def test_docs_404_override_exists_and_is_configured() -> None:
    override = PROJECT_ROOT / "overrides" / "404.html"
    assert override.is_file()
    html = _read(override)
    assert 'extends "main.html"' in html
    assert "Page not found" in html
    config = yaml.safe_load(_read(MKDOCS))
    assert config["theme"]["custom_dir"] == "overrides"


# --- Open Graph on the sub-pages ---------------------------------------------


def test_subpages_have_open_graph_and_twitter_tags() -> None:
    for name in OG_SUBPAGES:
        html = _read(LANDING / name)
        for prop in OG_PROPERTIES:
            assert f'property="{prop}"' in html, f"{name} missing {prop}"
        assert 'name="twitter:card" content="summary_large_image"' in html, name
        assert 'name="twitter:image"' in html, name


def test_open_graph_card_is_a_real_asset() -> None:
    card = LANDING / "og-card.png"
    assert card.is_file() and card.stat().st_size > 0


# --- docs favicon ------------------------------------------------------------


def test_mkdocs_favicon_configured_and_file_present() -> None:
    config = yaml.safe_load(_read(MKDOCS))
    favicon = config["theme"]["favicon"]
    assert favicon
    assert (DOCS / favicon).is_file()


def test_docs_favicon_matches_the_landing_favicon() -> None:
    """One icon, two homes: build_icons() writes both, so they must not drift."""
    assert (DOCS / "assets" / "favicon.ico").read_bytes() == (LANDING / "favicon.ico").read_bytes()


# --- per-page meta descriptions ----------------------------------------------


def test_every_docs_page_has_a_front_matter_description() -> None:
    pages = _docs_pages()
    assert pages, "no docs pages found"
    missing: list[str] = []
    for page in pages:
        front = _front_matter(_read(page))
        if front is None or "description:" not in front:
            missing.append(page.relative_to(PROJECT_ROOT).as_posix())
    assert missing == [], f"docs pages without a front-matter description: {missing}"


# --- root sitemap ------------------------------------------------------------


def test_root_sitemap_is_valid_xml_and_lists_docs() -> None:
    xml = _read(LANDING / "sitemap.xml")
    root = ET.fromstring(xml)
    locs = {node.text for node in root.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")}
    assert "https://tancat.dev/docs/" in locs


# --- mobile nav --------------------------------------------------------------


def test_landing_has_a_reachable_mobile_menu() -> None:
    html = _read(LANDING / "index.html")
    assert 'id="mobile-nav"' in html
    assert "md:hidden" in html, "the desktop nav is hidden below md; a hamburger must show"
    # t-1557: the demo section is the nav target now ("See it work"). t-1579 removed
    # the DOM-resolution panel entirely, so #pipeline no longer exists.
    # t-1601: Pricing is its own page now, so the nav item points at a file, not an anchor.
    for anchor in ("#how-it-works", "#see-it-work", "#regulated", "pricing.html"):
        assert f'href="{anchor}"' in html


# --- nothing on this site loads a resource from another host (t-1419, t-1421) --

FONTS_CSS = LANDING / "fonts.css"
FONTS_DIR = LANDING / "fonts"
OVERRIDES = PROJECT_ROOT / "overrides"

#: The two families the pages actually use. Newsreader was declared in the original
#: @import but no page sets serif text, so it was never fetched (t-1421 removed it).
FONT_FAMILIES = ("Inter", "JetBrains Mono")

#: The copyright line each family carries, as the font's own metadata gives it.
FONT_COPYRIGHTS = {
    "Inter": "Copyright 2016 The Inter Project Authors (https://github.com/rsms/inter)",
    "JetBrains Mono": "Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)",
}

#: This site. A resource may point here, or at a path with no host at all.
OWN_HOSTS = ("tancat.dev", "www.tancat.dev")

#: Elements whose attribute makes the browser fetch something. An <a href> is a
#: navigation the reader chooses, so it is deliberately not in this list.
RESOURCE_TAGS = ("link", "script", "img", "iframe", "source", "video", "audio")

TAG = re.compile(r"<(link|script|img|iframe|source|video|audio)\b([^>]*)>", re.IGNORECASE)
ATTR = re.compile(r"""\b(src|href|poster|data-src)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
REL = re.compile(r"""\brel\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
CSS_URL = re.compile(r"""url\(\s*["']?([^"')]+)["']?\s*\)""", re.IGNORECASE)
MD_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)", re.IGNORECASE)

#: A link rel that is metadata or navigation, not a fetch.
NON_FETCH_REL = ("canonical", "alternate", "author", "license", "next", "prev", "me")


def resource_sources() -> list[Path]:
    """Every file that can make a browser fetch something."""
    files: list[Path] = [
        *sorted(LANDING.glob("*.html")),
        *sorted(DOCS.rglob("*.md")),
        *sorted(OVERRIDES.rglob("*.html")),
        *sorted(LANDING.glob("*.css")),
        *sorted((DOCS / "assets").glob("*.css")),
        MKDOCS,
    ]
    return [path for path in files if path.is_file()]


def urls_loaded_by(path: Path) -> list[str]:
    """The URLs *path* makes a browser fetch, in order."""
    text = path.read_text(encoding="utf-8", errors="replace")
    found: list[str] = []

    if path.suffix == ".md":
        found.extend(match.group(1) for match in MD_IMAGE.finditer(text))

    if path.suffix in {".html", ".md"}:
        for tag, attrs in TAG.findall(text):
            rel = REL.search(attrs)
            if tag.lower() == "link" and rel and any(word in rel.group(1).lower() for word in NON_FETCH_REL):
                continue
            for attr, value in ATTR.findall(attrs):
                if tag.lower() == "script" and attr.lower() != "src":
                    continue
                found.append(value)

    if path.suffix == ".css":
        found.extend(match.group(1) for match in CSS_URL.finditer(text))

    if path.name == "mkdocs.yml":
        config = yaml.safe_load(text)
        theme = config.get("theme") or {}
        for key in ("favicon", "logo"):
            value = theme.get(key)
            if isinstance(value, str):
                found.append(value)
        for key in ("extra_css", "extra_javascript"):
            for entry in config.get(key) or []:
                found.append(entry if isinstance(entry, str) else str(entry.get("path", "")))

    return [url.strip() for url in found if url and url.strip()]


def external_host(url: str) -> str | None:
    """The host a URL points at, or None when it stays on this site."""
    low = url.lower()
    if low.startswith(("data:", "#", "mailto:", "tel:", "javascript:", "about:")):
        return None
    if low.startswith("//"):
        return url[2:].split("/", 1)[0]
    match = re.match(r"^[a-z][a-z0-9+.-]*://([^/]+)", url, re.IGNORECASE)
    if not match:
        return None  # relative or site-absolute path
    host = match.group(1).split(":", 1)[0].lower()
    return None if host in OWN_HOSTS else host


def test_nothing_on_this_site_loads_a_resource_from_another_host() -> None:
    """Not 'no Google font' - no third-party resource at all, whatever the host."""
    sources = resource_sources()
    assert len(sources) >= 20, f"the scan found only {len(sources)} files - it is not seeing the site"

    problems: list[str] = []
    for path in sources:
        for url in urls_loaded_by(path):
            host = external_host(url)
            if host is not None:
                problems.append(f"{path.relative_to(PROJECT_ROOT)} loads {url} from {host}")

    assert problems == [], "a page loads a resource from another host:\n  " + "\n  ".join(problems)


def test_the_resource_scan_covers_every_kind_of_page() -> None:
    names = {path.name for path in resource_sources()}
    for required in ("index.html", "install.html", "404.html", "fonts.css", "mkdocs.yml"):
        assert required in names, f"the resource scan does not cover {required}"


def test_the_landing_pages_link_the_self_hosted_stylesheet() -> None:
    for name in ("index.html", "install.html"):
        html = (LANDING / name).read_text(encoding="utf-8")
        assert 'href="fonts.css"' in html, f"{name} does not link the self-hosted fonts"


def test_every_font_the_stylesheet_sets_is_a_local_file() -> None:
    css = FONTS_CSS.read_text(encoding="utf-8")
    for family in FONT_FAMILIES:
        assert f"'{family}'" in css, f"fonts.css does not define {family}"

    referenced = re.findall(r"url\('fonts/([^']+)'\)", css)
    assert len(referenced) == len(FONT_FAMILIES), (
        f"fonts.css references {len(referenced)} files for {len(FONT_FAMILIES)} families"
    )
    missing = [name for name in referenced if not (FONTS_DIR / name).is_file()]
    assert missing == [], f"fonts.css points at files that do not exist: {missing}"

    on_disk = sorted(path.name for path in FONTS_DIR.glob("*.woff2"))
    assert on_disk == sorted(referenced), (
        f"landing/fonts holds files no stylesheet fetches: {sorted(set(on_disk) - set(referenced))}"
    )

    for name in referenced:
        assert (FONTS_DIR / name).stat().st_size > 1000, f"{name} is empty or truncated"


def test_the_font_notice_describes_the_files_it_ships() -> None:
    """The OFL requires the licence to travel with the files, and it must be true."""
    licence = (FONTS_DIR / "OFL-1.1.md").read_text(encoding="utf-8")
    # The provenance note is internal: landing/ is deployed, so it lives in docs/implementation.
    readme = (PROJECT_ROOT / "docs" / "implementation" / "fonts" / "README.md").read_text(encoding="utf-8")
    assert not (FONTS_DIR / "README.md").exists(), "the provenance note is back in the deployed directory"

    assert "SIL OPEN FONT LICENSE" in licence, "the OFL text is missing from landing/fonts"
    for family, copyright_line in FONT_COPYRIGHTS.items():
        assert family in licence, f"the licence notice does not name {family}"
        assert copyright_line in licence, f"the licence notice does not carry {family}'s own copyright line"
        assert copyright_line in readme, f"the README does not carry {family}'s own copyright line"
    assert "Newsreader" not in licence, "the notice still names a family that is not shipped"

    for sentence in ("Both families are licensed", "Google Fonts serves"):
        assert sentence in licence, f"the notice does not say {sentence!r}"
    assert "repositories" not in licence, "the notice still claims the files come from the font repositories"


def test_the_privacy_notice_no_longer_names_a_font_processor() -> None:
    html = (LANDING / "privacy.html").read_text(encoding="utf-8")
    assert "Google Fonts" not in html, "the privacy notice still names Google Fonts as a processor"
    assert "fonts are served from this site" in html, "the privacy notice does not say where the fonts come from"


def test_the_docs_theme_loads_no_third_party_fonts() -> None:
    """Material loads Roboto from Google by default; the theme's fonts are off."""
    config = yaml.safe_load(MKDOCS.read_text(encoding="utf-8"))
    theme = config["theme"]
    assert theme.get("font") is False, "the docs theme still loads its fonts from Google"

    extra_css = config.get("extra_css") or []
    assert "assets/fonts.css" in extra_css, "the docs site does not load the self-hosted fonts"

    css = (DOCS / "assets" / "fonts.css").read_text(encoding="utf-8")
    for family in FONT_FAMILIES:
        assert family in css, f"the docs stylesheet does not set {family}"
    # Material builds its stacks as var(--md-text-font,...), so the hook must be set;
    # --md-text-font-family alone loses to the theme's own body rule.
    assert "--md-text-font:" in css, "the docs stylesheet does not set the theme's text-font hook"
    assert "--md-code-font:" in css, "the docs stylesheet does not set the theme's code-font hook"
    for name in re.findall(r"/fonts/([a-z0-9-]+\.woff2)", css):
        assert (FONTS_DIR / name).is_file(), f"{name} is referenced but missing from landing/fonts"


# --- only site files live in landing/ (t-1422) -------------------------------

#: The deploy copies landing/ wholesale, so every file in it is published:
#: ``cp -r landing/. _site/`` in .github/workflows/pages-deploy.yml.
DEPLOY_WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "pages-deploy.yml"

#: Extensions the site actually serves.
# t-1559: .gif is a served image now - the hero demo loops are GIFs.
SITE_EXTENSIONS = {".html", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".pdf", ".woff2", ".txt", ".xml"}

#: Files with no extension that the site needs.
SITE_NAMELESS = {"CNAME"}

#: Deliberate exceptions, each with its reason. Keep this list short: a file that is
#: not served is internal and belongs in docs/implementation/.
SITE_EXCEPTIONS = {
    "fonts/OFL-1.1.md": "the OFL requires the licence to sit beside the fonts, and a reader may want to see it",
    # t-1821: the publish list itself. It is the control file the deploy reads, and the deploy
    # never copies it; tests/test_site_publish_manifest.py holds it to the tracked files.
    "site.manifest.json": "the manifest the deploy copies from - it is the list, not content",
}


def landing_files() -> list[Path]:
    """The files the deploy ships: what git tracks under landing/.

    Untracked artefacts can appear in a working tree (a local run writes an empty
    evidence/ directory); they are not in a CI checkout and cannot ship, so the
    check is against the tracked set rather than the filesystem.
    """
    result = subprocess.run(["git", "ls-files", "landing"], cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert result.returncode == 0, "git ls-files failed, so the scan cannot know what ships"
    return sorted(PROJECT_ROOT / name for name in result.stdout.split() if name.strip())


def test_the_deploy_publishes_landing_from_its_manifest() -> None:
    """The check below is only meaningful while the deploy copies exactly what the manifest names.

    t-1821 replaced the folder copy (`cp -r landing/. _site/`) with
    `scripts/maintenance/publish_site.py`, which refuses - by name - any file the manifest does not
    list. This is the same guard as before, pointed at the new mechanism: if the deploy stops using
    the manifest, re-read this test's premise.
    """
    workflow = DEPLOY_WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/maintenance/publish_site.py" in workflow, (
        "pages-deploy no longer stages landing/ from its manifest - re-read this test's premise"
    )
    assert "cp -r landing/." not in workflow, "the blind folder copy is back"


def test_only_site_files_live_in_landing() -> None:
    """A developer note or a build file left in landing/ is published to the world."""
    problems: list[str] = []
    for path in landing_files():
        relative = path.relative_to(LANDING).as_posix()
        if relative in SITE_EXCEPTIONS:
            continue
        if path.suffix.lower() in SITE_EXTENSIONS:
            continue
        if path.suffix == "" and path.name in SITE_NAMELESS:
            continue
        problems.append(f"landing/{relative} ({path.suffix or 'no extension'}) is published by the deploy")

    assert problems == [], (
        "landing/ holds files that are not for the site - move them to docs/implementation/:"
        + "\n  "
        + "\n  ".join(problems)
    )


def test_landing_holds_no_unexpected_directories() -> None:
    """A tracked directory other than fonts/ would be copied too."""
    allowed = {"fonts"}
    directories = {path.parent.relative_to(LANDING).as_posix() for path in landing_files() if path.parent != LANDING}
    unexpected = sorted(directory for directory in directories if directory.split("/")[0] not in allowed)
    assert unexpected == [], f"landing/ tracks directories that are not site assets: {unexpected}"


# --- the walkthrough's alt text (t-1588) --------------------------------------

#: One alt per frame, pinned. The viewer swaps src and alt together, so an alt that
#: describes a different frame is a lie a screen-reader user pays for - the CLI
#: frames carried the old run-log captions for several rounds because nothing
#: pinned them (reviewer finding, t-1588).
WALKTHROUGH_ALTS = {
    "ui": (
        "TanCat walkthrough, step 1 of 4: paste the story and its acceptance criteria, then build and sign off the requirements to test.",
        "TanCat walkthrough, step 2 of 4: the Requirements to Test table appears so each requirement can be reviewed and signed off.",
        "TanCat walkthrough, step 3 of 4: the Run and Fix page shows the generated pytest file.",
        "TanCat walkthrough, step 4 of 4: Evidence and Reports shows the pack overview, trend and coverage.",
    ),
    "cli": (
        "The interactive CLI menu: Configure LLM, Check LLM and Enter User Story, with the provider and model named above them.",
        "User Story Input: Paste Text chosen, the story and its five numbered acceptance criteria typed under the marker line.",
        "Target URLs: the Starting URL prompt with http://127.0.0.1:8781/ entered, and the Additional URLs prompt below it.",
    ),
}


def test_every_walkthrough_frame_carries_its_own_alt_text() -> None:
    """One alt per frame, and each describes the frame it sits on."""
    html = _read(LANDING / "index.html")
    frames = [tuple(re.findall(r'"([^"]+\.png)"', block)) for block in re.findall(r"frames:\s*\[(.*?)\]", html, re.S)]
    alts = [tuple(re.findall(r'"([^"]*)"', block)) for block in re.findall(r"alts:\s*\[(.*?)\]", html, re.S)]
    assert len(frames) == 2 and len(alts) == 2, "the viewer no longer has two frame sets"
    for key, names, texts in zip(("ui", "cli"), frames, alts, strict=True):
        assert len(names) == len(WALKTHROUGH_ALTS[key]), f"{key}: frame count changed - update the pins"
        assert texts == WALKTHROUGH_ALTS[key], f"{key}: an alt no longer matches its frame"
        for name, text in zip(names, texts, strict=True):
            assert len(text) >= 40, f"{name}: alt is too short to describe the frame - {text!r}"

    # the first frame's alt is in the markup too, not only in the script
    first = re.search(r'<img alt="([^"]*)"[^>]*id="flow-image"', html)
    assert first is not None, "the viewer image has no alt in the markup"
    assert first.group(1) == WALKTHROUGH_ALTS["ui"][0], "the markup alt differs from the first frame's alt"


# --- 2026-12-26 launch fixes ------------------------------------------------


def test_landing_internal_links_and_fragments_resolve() -> None:
    """Every internal link and #fragment on the landing pages reaches content."""
    problems: list[str] = []
    for page in sorted(LANDING.glob("*.html")):
        html = _read(page)
        for href in re.findall(r'\bhref="([^"]+)"', html):
            if href.startswith(("https://", "http://", "mailto:", "tel:", "javascript:")):
                continue
            path_part, _, fragment = href.partition("#")
            if path_part.startswith("/docs"):
                continue  # the documentation site is built and checked separately
            if not path_part:
                target = page
            elif path_part.startswith("/"):
                target = LANDING / ("index.html" if path_part == "/" else path_part.lstrip("/"))
            else:
                target = (page.parent / path_part).resolve()
            if path_part.endswith("/") and target.name != "index.html":
                target = target / "index.html"
            if not target.is_file():
                problems.append(f"{page.name}: {href} -> missing {target}")
                continue
            if fragment:
                target_text = _read(target)
                if f'id="{fragment}"' not in target_text and f'name="{fragment}"' not in target_text:
                    problems.append(f"{page.name}: {href} -> missing #{fragment} in {target.name}")
    assert problems == [], "broken landing links:\n  " + "\n  ".join(problems)


def test_contact_links_point_at_the_pricing_contact_section() -> None:
    terms = _read(LANDING / "terms.html")
    page_404 = _read(LANDING / "404.html")
    assert 'href="pricing.html#contact"' in terms
    assert "index.html#contact" not in terms
    assert 'href="/pricing.html#contact"' in page_404
    assert 'href="/#contact"' not in page_404
    assert 'id="contact"' in _read(LANDING / "pricing.html")


def test_the_privacy_notice_names_the_salted_machine_fingerprint_digest() -> None:
    html = _read(LANDING / "privacy.html")
    flat = " ".join(html.split())
    assert "sends the licence key, an instance name and a salted digest of a few machine hardware identifiers" in flat
    assert "never the identifiers themselves" in flat
    assert "sends only the key and an instance name" not in flat


def test_the_sitemap_dates_every_page_and_robots_names_the_docs_sitemap() -> None:
    xml = _read(LANDING / "sitemap.xml")
    root = ET.fromstring(xml)
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    urls = list(root.findall(f"{ns}url"))
    assert len(urls) == 8
    for url in urls:
        loc = url.findtext(f"{ns}loc")
        lastmod = url.findtext(f"{ns}lastmod")
        assert loc and lastmod, f"sitemap URL has no lastmod: {loc}"
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", lastmod), f"invalid lastmod for {loc}: {lastmod}"
    robots = _read(LANDING / "robots.txt")
    assert "Sitemap: https://tancat.dev/sitemap.xml" in robots
    assert "Sitemap: https://tancat.dev/docs/sitemap.xml" in robots


def test_the_docs_footer_links_to_the_landing_legal_pages() -> None:
    footer = PROJECT_ROOT / "overrides" / "partials" / "footer.html"
    assert footer.is_file()
    html = _read(footer)
    for target in (
        "https://tancat.dev/privacy.html",
        "https://tancat.dev/terms.html",
        "https://tancat.dev/dpa.html",
        "https://tancat.dev/trust.html",
    ):
        assert f'href="{target}"' in html, f"docs footer does not link {target}"
