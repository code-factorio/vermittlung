#!/usr/bin/env bash
# Idempotent Cloud Agent bootstrap for vermittlung.
#
# The repository is currently spec-only (docs/SPEC/BUS-SPEC.md). This script
# prepares the toolchain the spec mandates in §12 — "Python, single process,
# single host. Match Rohrpost's floor" — namely Python 3.14+ managed by uv.
# It is safe to run repeatedly and while the repo has no packaging yet.
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"

# Install uv (Python version manager + package manager) when it is missing.
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

# Make ~/.local/bin discoverable in future non-login shells (uv + python shims).
if ! grep -qs '.local/bin' "$HOME/.bashrc" 2>/dev/null; then
  echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.bashrc"
fi

# Pin the Python floor from the spec and expose python/python3 shims on PATH.
uv python install --preview-features python-install-default --default 3.14

# Once packaging lands (Phase 0 adds pyproject.toml), sync project deps.
# Guarded so the command stays valid while the repo is still spec-only.
if [ -f pyproject.toml ]; then
  uv sync --frozen 2>/dev/null || uv sync
fi

echo "toolchain ready:"
uv --version
uv run --python 3.14 python --version
