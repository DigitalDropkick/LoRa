#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="${PWD}/src${PYTHONPATH:+:${PYTHONPATH}}"
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
uv run --frozen --all-extras ruff check src tests scripts
uv run --frozen --all-extras ruff format --check src tests scripts
uv run --frozen --all-extras pytest -q -p no:randomly --cov=meshdeck --cov-report=term
uv build --wheel --offline
