#!/usr/bin/env bash
# launch_cli.sh — Start the AI Test Generator interactive CLI.
#
# Usage: bash launch_cli.sh   (macOS, Linux, or Git Bash on Windows)
#
# The environment is installed once with `uv sync` (see the install docs).
# Do not run a full sync on every start: `uv run` below keeps the environment
# in step with the lockfile and only syncs when something has changed.

set -e

echo ""
echo "🎭  AI Playwright Test Generator — CLI Launcher"
echo "================================================"
echo ""

# Check Python
if ! command -v python &>/dev/null; then
  echo "❌  Python not found."
  exit 1
fi
echo "✅  Python: $(python --version)"

# Check uv
if ! command -v uv &>/dev/null; then
  echo "❌  uv not found. Install it with: pip install uv"
  exit 1
fi
echo "✅  uv: $(uv --version)"

# Start from the environment the install docs create once with `uv sync`.
# `uv run` checks the lockfile and only syncs when something has changed, so
# the launcher no longer pays for a full sync on every start.
echo "📦  Using the project environment (run 'uv sync' once after a dependency change)..."

# `uv run` uses the project environment directly, so the launcher does not
# rewrite the shell's environment or need the venv to be activated.

echo ""
echo "🚀  Starting Interactive CLI"
echo "    Press Ctrl+C to stop"
echo ""

uv run python -m cli.main