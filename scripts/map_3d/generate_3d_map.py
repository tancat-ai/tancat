"""Generate local 3D map data (nodes.csv, links.csv, 3d_map_data.json) for Cosmograph.

Improvements (2026-05-20):
- Dynamic import scanning via AST instead of hardcoded lists
- Dead link filtering — only creates links where both source and target exist
- Dynamic test → source link detection
- Scripts README gets proximity links to files it documents

**Generated map outputs are not committed (owner, 2026-12-18, d-0234).** They are a
developer aid, rebuilt on demand. By default this writes the three map files to their
gitignored local paths (``docs/nodes.csv``, ``docs/links.csv``,
``scripts/3d_map_data.json``) and the line-count sidecar ``scripts/3d_map_sizes.json``;
``--output-dir DIR`` writes ``nodes.csv``, ``links.csv``, ``3d_map_data.json`` and
``3d_map_sizes.json`` into DIR instead. The outputs are the file list and links only -
line counts live in the separate sidecar for the viewer, never inside nodes/links/JSON.
"""

import argparse
import ast
import csv
import json
import os
import sys
from collections import Counter
from pathlib import Path

#: Default gitignored locations when --output-dir is not given.
SIZES_FILE = "scripts/3d_map_sizes.json"
DEFAULT_NODES_FILE = "docs/nodes.csv"
DEFAULT_LINKS_FILE = "docs/links.csv"
DEFAULT_MAP_FILE = "scripts/3d_map_data.json"


def _output_paths(argv: list[str] | None = None) -> tuple[Path, Path, Path, Path, str]:
    """Resolve the four generated outputs; default paths are gitignored local files."""
    parser = argparse.ArgumentParser(description="Generate the local 3D architecture map.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Write nodes.csv, links.csv, 3d_map_data.json and 3d_map_sizes.json into DIR.",
    )
    args = parser.parse_args(argv)
    if args.output_dir is None:
        return (
            Path(DEFAULT_NODES_FILE),
            Path(DEFAULT_LINKS_FILE),
            Path(DEFAULT_MAP_FILE),
            Path(SIZES_FILE),
            "default gitignored paths",
        )
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    return (
        out / "nodes.csv",
        out / "links.csv",
        out / "3d_map_data.json",
        out / "3d_map_sizes.json",
        f"output directory {out}",
    )


NODES_OUT, LINKS_OUT, MAP_OUT, SIZES_OUT, OUTPUT_MODE = _output_paths()
for _out_path in (NODES_OUT, LINKS_OUT, MAP_OUT, SIZES_OUT):
    _out_path.parent.mkdir(parents=True, exist_ok=True)

###############################################################################
# 1. LAYER MAP — all .py files → group
###############################################################################
LAYER_MAP = {
    # Interface
    "streamlit_app.py": "interface",
    "cli/main.py": "interface",
    "cli/config.py": "interface",
    "cli/input_parser.py": "interface",
    "cli/test_orchestrator.py": "interface",
    "cli/evidence_generator.py": "interface",
    "cli/report_generator.py": "interface",
    "cli/__init__.py": "interface",
    "src/ui_pipeline.py": "interface",
    # Orchestration
    "src/orchestrator.py": "orchestration",
    "src/pipeline_run_service.py": "orchestration",
    "src/pipeline_writer.py": "orchestration",
    "src/pipeline_report_service.py": "orchestration",
    "src/pipeline_models.py": "orchestration",
    "src/pipeline_artifact_manager.py": "orchestration",
    "src/journey_models.py": "orchestration",
    "src/prerequisite_injector.py": "orchestration",
    "src/test_structure_assembler.py": "orchestration",
    "src/skip_manager.py": "orchestration",
    # Intelligence
    "src/spec_analyzer.py": "intelligence",
    "src/test_generator.py": "intelligence",
    "src/llm_client.py": "intelligence",
    "src/skeleton_parser.py": "intelligence",
    "src/prompt_utils.py": "intelligence",
    "src/llm_errors.py": "intelligence",
    "src/llm_providers/__init__.py": "intelligence",
    "src/test_plan.py": "intelligence",
    "src/user_story_parser.py": "intelligence",
    "src/analyzer.py": "intelligence",
    "src/config.py": "intelligence",
    "src/prompt_builder.py": "intelligence",
    "src/test_table.py": "intelligence",
    "src/skeleton_validator.py": "intelligence",
    "src/section_scoper.py": "intelligence",
    "src/rag_store.py": "intelligence",
    "src/rag_bundled.py": "intelligence",
    "src/rag_retriever.py": "intelligence",
    "src/rag_learn.py": "intelligence",
    "src/flow_memory.py": "intelligence",
    "src/pdf_ingest.py": "intelligence",
    "src/ocr_backends.py": "intelligence",
    "src/element_enricher.py": "intelligence",
    "src/vision_enricher.py": "intelligence",
    # Context
    "src/scraper.py": "context",
    "src/stateful_scraper.py": "context",
    "src/journey_scraper.py": "context",
    "src/journey_subprocess.py": "context",
    "src/journey_executor.py": "context",
    "src/journey_enrichment.py": "context",
    "src/journey_auth_detector.py": "context",
    "src/cart_seeding_scraper.py": "context",
    "src/accessibility_enricher.py": "context",
    "src/aria_parser.py": "context",
    "src/form_detector.py": "context",
    "src/browser_utils.py": "context",
    "src/form_login_utils.py": "context",
    "src/hover_click_utils.py": "context",
    "src/role_mapper.py": "context",
    # Refinement
    "src/placeholder_orchestrator.py": "refinement",
    "src/placeholder_resolver.py": "refinement",
    "src/page_object_builder.py": "refinement",
    "src/code_validator.py": "refinement",
    "src/code_postprocessor.py": "refinement",
    "src/locator_scorer.py": "refinement",
    "src/locator_fallback.py": "refinement",
    "src/locator_repair.py": "refinement",
    "src/locator_builder.py": "refinement",
    "src/intent_matcher.py": "refinement",
    "src/element_matcher.py": "refinement",
    "src/placeholder_scorers.py": "refinement",
    "src/semantic_matcher.py": "refinement",
    "src/semantic_candidate_ranker.py": "refinement",
    "src/url_inference.py": "refinement",
    "src/url_resolver.py": "refinement",
    "src/code_normalizer.py": "refinement",
    "src/llm_reasoning_filter.py": "refinement",
    "src/self_healing.py": "refinement",
    "src/failure_classifier.py": "refinement",
    "src/pom_helpers.py": "refinement",
    # Output
    "src/report_utils.py": "output",
    "src/report_builder.py": "output",
    "src/report_formatters.py": "output",
    "src/evidence_report.py": "output",
    "src/evidence_tracker.py": "output",
    "src/failure_reporter.py": "output",
    "src/evidence_serializer.py": "output",
    "src/screenshot_capture.py": "output",
    "src/evidence_loader.py": "output",
    "src/evidence_index.py": "output",
    "src/evidence_export.py": "output",
    "src/export_service.py": "output",
    "src/run_history_chart.py": "output",
    "src/run_history_cli.py": "output",
    "src/artifact_validation.py": "output",
    "src/heatmap_alignment.py": "output",
    # Utility
    "src/file_utils.py": "utility",
    "src/run_utils.py": "utility",
    "src/pytest_output_parser.py": "utility",
    "src/coverage_utils.py": "utility",
    "src/gantt_utils.py": "utility",
    "src/heatmap_utils.py": "utility",
    "src/url_utils.py": "utility",
    "src/settings_store.py": "utility",
    "src/storage.py": "utility",
    "src/secure_config.py": "utility",
    "src/provider_config.py": "utility",
    "src/sqlite_persistence.py": "utility",
    "src/run_result_persistence.py": "utility",
    "src/__init__.py": "utility",
}

###############################################################################
# 2. ALL PROJECT FILES — only what git tracks
################################################################################ The selection rule lives in index_selection.py so the test that checks these files
# asks the same question the generator answered (t-1446). See that module for why the
# walk was replaced by git ls-files.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from index_selection import select_indexed_files  # noqa: E402

ALL_FILES = set(select_indexed_files(Path.cwd()))

###############################################################################
# 3. SMART DOC LINKS
###############################################################################
DOC_REFS = {
    "AGENTS.md": [
        "streamlit_app.py",
        "cli/main.py",
        "src/test_generator.py",
        "src/llm_client.py",
        "src/orchestrator.py",
        "src/placeholder_resolver.py",
        "src/skeleton_parser.py",
        "src/scraper.py",
        "src/page_object_builder.py",
        "src/semantic_candidate_ranker.py",
        "src/pipeline_report_service.py",
        "src/pipeline_run_service.py",
        "src/pipeline_writer.py",
        "src/file_utils.py",
        "src/stateful_scraper.py",
        "src/code_validator.py",
        "src/run_utils.py",
        "src/gantt_utils.py",
        "src/heatmap_utils.py",
        "main.py",
        "README.md",
        "BACKLOG.md",
        "src/prompt_utils.py",
        "src/spec_analyzer.py",
        "src/pipeline_models.py",
        "tests/test_spec_analyzer.py",
        "tests/test_test_plan.py",
        "tests/test_evidence_tracker.py",
        "tests/test_gantt_utils.py",
        "tests/test_heatmap_utils.py",
        "generated_tests/conftest.py",
    ],
    "docs/ARCHITECTURE.md": [
        "src/orchestrator.py",
        "src/test_generator.py",
        "src/llm_client.py",
        "src/scraper.py",
        "src/placeholder_resolver.py",
        "src/skeleton_parser.py",
        "src/page_object_builder.py",
        "src/pipeline_writer.py",
        "src/pipeline_report_service.py",
        "streamlit_app.py",
        "cli/main.py",
        "src/prompt_utils.py",
    ],
    "BACKLOG.md": [
        "src/prompt_utils.py",
        "src/evidence_tracker.py",
        "src/orchestrator.py",
        "tests/conftest.py",
    ],
    "CHANGELOG.md": [
        "streamlit_app.py",
        "src/orchestrator.py",
        "src/test_generator.py",
        "src/scraper.py",
        "src/placeholder_resolver.py",
        "src/skeleton_parser.py",
        "src/page_object_builder.py",
        "src/pipeline_writer.py",
    ],
    "CONTRIBUTING.md": [
        "streamlit_app.py",
        "cli/main.py",
        "src/test_generator.py",
        "src/llm_client.py",
        "src/orchestrator.py",
        "pytest.ini",
        "pyproject.toml",
    ],
    "docs/DEMO_GUIDE.md": [
        "streamlit_app.py",
        "launch_ui.sh",
        "launch_dev.sh",
        "src/scraper.py",
        "src/test_generator.py",
    ],
    "docs/FEATURE_SPEC_AI009_phase_b.md": [
        "streamlit_app.py",
        "src/llm_client.py",
        "src/test_generator.py",
        "main.py",
        "fix.sh",
    ],
    "docs/specs/FEATURE_SPEC_intelligent_scraping_pipeline.md": [
        "streamlit_app.py",
        "src/prompt_utils.py",
        "src/skeleton_parser.py",
        "src/page_object_builder.py",
        "src/placeholder_resolver.py",
    ],
    "docs/specs/FEATURE_SPEC_multi_page_scraping.md": [
        "src/scraper.py",
        "src/stateful_scraper.py",
        "src/page_context_scraper.py",
        "src/orchestrator.py",
        "src/test_generator.py",
        "src/placeholder_resolver.py",
        "src/page_object_builder.py",
        "streamlit_app.py",
    ],
    "docs/specs/FEATURE_SPEC_multi_provider_llm.md": [
        "src/llm_client.py",
        "src/test_generator.py",
        "main.py",
        "src/llm_providers/__init__.py",
        "streamlit_app.py",
    ],
    "docs/specs/FEATURE_SPEC_page_context_scraper.md": [
        "src/scraper.py",
        "src/stateful_scraper.py",
        "src/orchestrator.py",
        "src/test_generator.py",
        "src/placeholder_resolver.py",
        "src/page_object_builder.py",
        "streamlit_app.py",
    ],
    "docs/specs/FEATURE_SPEC_run_results.md": [
        "src/pipeline_report_service.py",
        "src/report_utils.py",
        "src/pytest_output_parser.py",
        "src/coverage_utils.py",
        "streamlit_app.py",
        "src/pipeline_writer.py",
    ],
    "docs/session_02_placeholder_resolver.md": [
        "src/scraper.py",
        "src/placeholder_resolver.py",
        "src/orchestrator.py",
        "src/skeleton_parser.py",
    ],
    "docs/session_03_orchestrator.md": [
        "src/orchestrator.py",
        "src/scraper.py",
        "src/placeholder_resolver.py",
    ],
    "docs/session_04_final_polish.md": ["src/orchestrator.py"],
    "docs/session_05_pipeline_rebuild_plan.md": [
        "docs/specs/FEATURE_SPEC_intelligent_scraping_pipeline.md",
        "src/pipeline_models.py",
        "src/skeleton_parser.py",
        "src/page_object_builder.py",
        "src/placeholder_resolver.py",
        "src/test_generator.py",
        "src/scraper.py",
        "streamlit_app.py",
    ],
    "docs/test_suite_audit_2026-04-08.md": [
        "tests/test_orchestrator.py",
        "tests/test_skeleton_parser.py",
        "tests/test_placeholder_resolver.py",
        "tests/test_scraper.py",
        "tests/test_page_object_builder.py",
        "tests/test_pipeline_models.py",
        "tests/test_pipeline_writer.py",
        "tests/test_pipeline_run_service.py",
        "tests/test_pipeline_report_service.py",
        "tests/test_pytest_output_parser.py",
        "tests/test_run_utils.py",
        "tests/test_coverage_utils.py",
        "tests/test_user_story_parser.py",
        "tests/test_code_validator.py",
        "tests/test_test_generator.py",
        "tests/test_llm_client.py",
        "tests/test_llm_errors.py",
        "tests/test_cli_smoke.py",
        "tests/test_cli_test_orchestrator.py",
        "src/orchestrator.py",
        "src/skeleton_parser.py",
        "src/placeholder_resolver.py",
        "src/scraper.py",
        "src/page_object_builder.py",
        "src/pipeline_models.py",
        "src/pipeline_writer.py",
        "src/pipeline_run_service.py",
        "src/pipeline_report_service.py",
        "src/pytest_output_parser.py",
        "src/run_utils.py",
        "src/coverage_utils.py",
        "src/user_story_parser.py",
        "src/code_validator.py",
        "src/test_generator.py",
        "src/llm_client.py",
        "src/llm_errors.py",
    ],
    "docs/plans/AI-016_plan.md": [
        "src/spec_analyzer.py",
        "tests/test_spec_analyzer.py",
        "streamlit_app.py",
        "src/prompt_utils.py",
    ],
    "docs/plans/AI-017_plan.md": [
        "src/test_plan.py",
        "tests/test_test_plan.py",
        "streamlit_app.py",
    ],
    "docs/plans/AI-018_plan.md": [
        "src/evidence_tracker.py",
        "tests/test_evidence_tracker.py",
        "generated_tests/conftest.py",
        "./.gitignore",
    ],
    "docs/plans/AI-019_plan.md": [
        "src/prompt_utils.py",
        "src/llm_client.py",
        "src/test_generator.py",
    ],
    "docs/plans/AI-020_plan.md": ["src/report_utils.py", "streamlit_app.py"],
    "docs/plans/AI-021_plan.md": [
        "src/gantt_utils.py",
        "tests/test_gantt_utils.py",
        "streamlit_app.py",
    ],
    "docs/plans/AI-022_plan.md": [
        "src/heatmap_utils.py",
        "tests/test_heatmap_utils.py",
        "streamlit_app.py",
    ],
    "docs/plans/AI0IS9_section1_audit.md": [
        "tests/conftest.py",
        "src/prompt_utils.py",
        "src/orchestrator.py",
    ],
    "docs/plans/AI019_section1_audit.md": [
        "tests/conftest.py",
        "src/prompt_utils.py",
        "src/orchestrator.py",
    ],
    "docs/plans/AI019_section2_prompts.md": ["src/prompt_utils.py"],
    "docs/plans/AI019_section3_validation.md": [
        "src/test_generator.py",
        "src/orchestrator.py",
    ],
    "docs/plans/FEATURE_COMPLETION_CHECKLIST.md": [
        "docs/plans/AI-016_plan.md",
        "docs/plans/AI-017_plan.md",
        "docs/plans/AI-018_plan.md",
        "docs/plans/AI-019_plan.md",
        "docs/plans/AI019_section1_audit.md",
        "docs/plans/AI019_section2_prompts.md",
        "docs/plans/AI019_section3_validation.md",
        "docs/plans/AI-020_plan.md",
        "docs/plans/AI-021_plan.md",
        "docs/plans/AI-022_plan.md",
        "docs/archived/session_05_pipeline_rebuild_plan.md",
        "src/test_plan.py",
        "streamlit_app.py",
        "src/page_object_builder.py",
        "src/placeholder_resolver.py",
    ],
    "docs/plans/PK_CLEANUP_section1_audit.md": [
        "docs/PROJECT_KNOWLEDGE.md",
        "AGENTS.md",
        "./.clinerules",
    ],
    "SECURITY.md": ["README.md", "CONTRIBUTING.md"],
    "docs/plans/FEATURE_PLAN_keyword_based_url_resolution.md": [
        "src/orchestrator.py",
        "src/url_utils.py",
        "src/placeholder_orchestrator.py",
    ],
    "docs/plans/FEATURE_PLAN_pom_with_evidence_tracker.md": [
        "src/page_object_builder.py",
        "src/evidence_tracker.py",
        "src/pipeline_writer.py",
    ],
    "docs/plans/FEATURE_PLAN_test_prerequisite_injection.md": [
        "src/orchestrator.py",
        "src/prerequisite_injector.py",
        "src/pipeline_writer.py",
    ],
    "docs/specs/FEATURE_SPEC_AI023_locator_repair.md": [
        "src/code_postprocessor.py",
        "src/placeholder_resolver.py",
        "src/locator_scorer.py",
    ],
    "docs/specs/FEATURE_SPEC_AI024_accessibility_tree_enrichment.md": [
        "src/scraper.py",
        "src/accessibility_enricher.py",
        "src/placeholder_resolver.py",
    ],
    "docs/specs/FEATURE_SPEC_AI026_persist_generated_tests.md": [
        "src/pipeline_writer.py",
        "src/file_utils.py",
        "src/pipeline_run_service.py",
    ],
    # Scripts README — proximity to scripts it documents
    "scripts/README.md": [
        "scripts/3d map/generate_3d_map.py",
        "scripts/3d map/audit_3d_map.py",
        "scripts/debug/debug_all.py",
        "scripts/debug/debug_pipeline.py",
        "scripts/uat/uat_automationexercise.py",
    ],
}

###############################################################################
# 4. GROUP COLORS
###############################################################################
GROUP_COLORS = {
    "interface": "#FF6B6B",
    "orchestration": "#4ECDC4",
    "intelligence": "#45B7D1",
    "context": "#96CEB4",
    "refinement": "#FFEAA7",
    "output": "#DDA0DD",
    "utility": "#98D8C8",
    "Documentation": "#F7DC6F",
    "Configuration": "#BB8FCE",
    "Other": "#AEB6BF",
}

###############################################################################
# 5. BUILD NODE LIST
###############################################################################
NODES = []
for fpath in sorted(ALL_FILES):
    fpath_clean = fpath
    if fpath_clean.startswith("./"):
        fpath_clean = fpath_clean[2:]

    if fpath.endswith(".md"):
        group = "Documentation"
    elif fpath.endswith(".py"):
        # Only explicitly-mapped modules are architecture layers; unmapped .py
        # files (tests/, scripts/, notebooks, generated) are "Other" so the
        # utility layer stays the src/ utility modules, not everything else
        # (2026-08-13 — was defaulting every unmapped .py to "utility").
        group = LAYER_MAP.get(fpath_clean, "Other")
    elif fpath_clean in (
        ".clinerules",
        ".dockerignore",
        ".gitignore",
        "docker-compose.yml",
        "Dockerfile",
        ".env",
        ".env.example",
        ".python-version",
        ".clineignore",
        "pyproject.toml",
        "pytest.ini",
        "requirements.txt",
        "SECURITY.md",
        "LICENSE",
        "fix.sh",
        "launch_ui.sh",
        "launch_dev.sh",
    ):
        group = "Configuration"
    elif fpath.endswith((".sh", ".yml")):
        group = "Configuration"
    else:
        group = "Other"

    if fpath.endswith(".md"):
        ftype = "doc"
    elif fpath.endswith(".py") and fpath_clean.startswith("tests/"):
        ftype = "test"
    elif fpath.endswith(".py"):
        ftype = "src"
    else:
        ftype = "other"

    try:
        with open(fpath, encoding="utf-8", errors="ignore") as fh:
            size = sum(1 for _ in fh)
    except Exception:
        size = 0

    NODES.append((fpath, group, size, ftype))

###############################################################################
# 6. BUILD LINKS
###############################################################################
LINKS = set()
valid_labels = {n[0] for n in NODES}


def normalize_label(label):
    """Normalize a label to match a node format."""
    if label in valid_labels:
        return label
    if "./" + label in valid_labels:
        return "./" + label
    if label.startswith("./") and label[2:] in valid_labels:
        return label[2:]
    return label


def add_link(source, target, link_type):
    """Add a link only if both source and target exist as nodes."""
    src = normalize_label(source)
    tgt = normalize_label(target)
    if src in valid_labels and tgt in valid_labels:
        LINKS.add((src, tgt, link_type))


def module_to_path(module_name: str) -> str:
    """Convert a Python module name to a file path.
    e.g. 'src.orchestrator' -> 'src/orchestrator.py'
         'cli.config' -> 'cli/config.py'
    """
    return module_name.replace(".", "/") + ".py"


def extract_imports(filepath):
    """Extract import module paths from a Python file using AST parsing."""
    imports = []
    try:
        with open(filepath, encoding="utf-8", errors="ignore") as fh:
            source = fh.read()
        tree = ast.parse(source, filename=filepath)
    except SyntaxError, ValueError:
        return imports

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            # from src.module import ...
            imports.append(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                # import src.module
                imports.append(alias.name)
    return imports


# 6a. Dynamic import scanning — scan all .py files for actual imports
for fpath in sorted(ALL_FILES):
    if not fpath.endswith(".py"):
        continue
    raw_path = fpath.lstrip("./")
    imports = extract_imports(fpath)
    for mod in imports:
        target_path = module_to_path(mod)
        add_link(raw_path, target_path, "import")

# 6b. Dynamic test detection — test files importing src/ or cli/ modules
# (already covered by 6a, but also detect by file pattern for edge cases)
# No extra step needed since AST scanning catches all imports.

# 6c. Smart doc links — .md → referenced files
for md_file, refs in DOC_REFS.items():
    for ref in refs:
        ref_clean = ref.lstrip("./")
        if os.path.exists(md_file) or md_file in ALL_FILES:
            add_link(md_file, ref_clean, "references")

# 6d. Proximity links — .md in docs/ → related src/ files
for md_file in sorted(ALL_FILES):
    if not md_file.endswith(".md"):
        continue
    md_clean = md_file.lstrip("./")
    if md_clean.startswith("docs/"):
        for core in ["src/orchestrator.py", "src/test_generator.py", "src/scraper.py", "src/llm_client.py"]:
            add_link(md_file, core, "proximity")
        if md_clean.startswith("docs/plans/"):
            for pipe in [
                "src/pipeline_writer.py",
                "src/pipeline_report_service.py",
                "src/pipeline_run_service.py",
                "src/pipeline_models.py",
            ]:
                add_link(md_file, pipe, "proximity")

###############################################################################
# 7. WRITE nodes.csv
###############################################################################
with open(NODES_OUT, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    # No "size" column: a line count moves on every edit and would make every merge
    # conflict (d-0234). Sizes live in the gitignored sidecar written in step 7b.
    w.writerow(["label", "group", "color"])
    for fpath, group, _size, _ftype in NODES:
        w.writerow([fpath, group, GROUP_COLORS.get(group, "#AEB6BF")])

###############################################################################
# 7b. WRITE the sizes sidecar (gitignored - local, rebuilt every run)
###############################################################################
# The viewer draws node size from this file at render time. It is not committed, so
# a fresh clone has no sizes and the viewer falls back to a uniform node size until
# someone runs this generator. Nothing else reads it. (d-0234)
with open(SIZES_OUT, "w", encoding="utf-8") as f:
    json.dump(
        {
            "note": "Line counts at build time. Not committed: numbers here would conflict on every merge.",
            "count": len(NODES),
            "sizes": {fpath: size for fpath, _group, size, _ftype in NODES},
        },
        f,
        indent=2,
    )

print(f"{SIZES_OUT}: {len(NODES)} line counts (local sidecar, for the viewer)")

###############################################################################
# 8. WRITE links.csv
###############################################################################
with open(LINKS_OUT, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["source", "target", "type"])
    for s, t, v in sorted(LINKS):
        w.writerow([s, t, v])

print(f"{NODES_OUT}: {len(NODES)} nodes")
print(f"{LINKS_OUT}: {len(LINKS)} links")

gc = Counter(n[1] for n in NODES)
print("Group breakdown:", dict(gc))
vt = Counter(link[2] for link in LINKS)
print("Link types:", dict(vt))

###############################################################################
# 9. WRITE 3d_map_data.json
###############################################################################
nodes_json = []
for i, (fpath, group, _size, ftype) in enumerate(NODES):
    nodes_json.append(
        {
            "id": i,
            "label": fpath,
            "group": group,
            "type": ftype,
            "color": GROUP_COLORS.get(group, "#AEB6BF"),
        }
    )

label_to_id = {n["label"]: n["id"] for n in nodes_json}

links_json = []
for i, (s, t, v) in enumerate(sorted(LINKS)):
    src_id = label_to_id.get(s)
    tgt_id = label_to_id.get(t)
    if src_id is not None and tgt_id is not None:
        links_json.append(
            {
                "id": i,
                "source": src_id,
                "target": tgt_id,
                "type": v,
            }
        )

map_data = {
    "metadata": {
        "generated_at": "auto",
        "total_nodes": len(nodes_json),
        "total_links": len(links_json),
        "groups": list(GROUP_COLORS.keys()),
    },
    "nodes": nodes_json,
    "links": links_json,
}

with open(MAP_OUT, "w", encoding="utf-8") as f:
    json.dump(map_data, f, indent=2)

print(f"{MAP_OUT}: {len(nodes_json)} nodes, {len(links_json)} links written")
print(f"Output mode: {OUTPUT_MODE}")
