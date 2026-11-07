#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
uv sync --frozen --extra dev --extra web
uv run --frozen --extra dev --extra web ruff check \
  src/meshdeck/{observatory,observations,sweeps,diagnostics_ui,trace_sweep,power,monitoring_storage,intelligence,coverage,monitor_cli,telemetry_collection,web,web_auth,web_data,maps}.py \
  tests/test_{observatory,monitoring,telemetry_collection,web,maps,map_download}.py \
  scripts/observatory-preview.py tools/maps/*.py
uv run --frozen --extra dev --extra web pytest -q
uv lock --check --offline
uv build --wheel --offline
if command -v node >/dev/null; then
  for source in app intelligence coverage basemap; do node --check "src/meshdeck/web_assets/$source.js"; done
fi
