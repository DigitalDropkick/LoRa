#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
uv sync --frozen --extra dev --extra web
uv run --frozen --extra dev --extra web ruff check \
  src/meshdeck/{observatory,observations,sweeps,diagnostics_ui,trace_sweep,web,web_auth,web_data}.py \
  tests/test_{observatory,web}.py scripts/observatory-preview.py
uv run --frozen --extra dev --extra web pytest -q
uv lock --check --offline
uv build --wheel --offline
if command -v node >/dev/null; then node --check src/meshdeck/web_assets/app.js; fi
