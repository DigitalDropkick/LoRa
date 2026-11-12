#!/usr/bin/env bash
# 2.1: Clone current commit into a temporary directory and run scripts/validate.sh
# with HOME pointed at an empty temporary directory and a minimal PATH with no 'mesh' on it.
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
TMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/meshdeck-validate-clean.XXXXXX")"
trap 'rm -rf "$TMP_ROOT"' EXIT

TMP_CLONE="$TMP_ROOT/repo"
TMP_HOME="$TMP_ROOT/home"
TMP_BIN="$TMP_ROOT/bin"
mkdir -p "$TMP_HOME" "$TMP_BIN"
chmod 700 "$TMP_HOME"

UV_PATH="$(command -v uv || echo "$HOME/.local/bin/uv")"
if [[ ! -x "$UV_PATH" ]]; then
  echo "validate-clean: uv executable not found" >&2
  exit 127
fi
ln -s "$UV_PATH" "$TMP_BIN/uv"

export UV_CACHE_DIR="${UV_CACHE_DIR:-$HOME/.cache/uv}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$HOME/.local/share/uv/python}"
export HOME="$TMP_HOME"
export PATH="$TMP_BIN:/usr/bin:/bin"

if command -v mesh >/dev/null 2>&1; then
  echo "validate-clean: unexpected mesh binary on minimal PATH" >&2
  exit 1
fi

git clone --quiet --local --no-hardlinks "$REPO_ROOT" "$TMP_CLONE"
cd "$TMP_CLONE"
exec ./scripts/validate.sh
