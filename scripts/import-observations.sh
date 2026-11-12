#!/usr/bin/env bash
# E2: Import spooled observation JSONL files from inbox and move to archive.
set -euo pipefail

STATE_DIR="${MESHDECK_SYNC_DIR:-$HOME/.local/state/meshdeck/sync}"
INBOX_DIR="${MESHDECK_INBOX_DIR:-$STATE_DIR/inbox}"
ARCHIVE_DIR="${MESHDECK_ARCHIVE_DIR:-$STATE_DIR/archive}"
MESH_BIN="${MESHDECK_BIN:-meshdeck}"

if ! command -v "$MESH_BIN" >/dev/null 2>&1 && [[ ! -x "$MESH_BIN" ]]; then
  printf 'meshdeck: command not found: MESHDECK_BIN=%s (install meshdeck or set MESHDECK_BIN)\n' "$MESH_BIN" >&2
  exit 127
fi

mkdir -p "$INBOX_DIR" "$ARCHIVE_DIR"
chmod 700 "$STATE_DIR" "$INBOX_DIR" "$ARCHIVE_DIR"

GLOBAL_ARGS=()
if [[ -n "${MESHDECK_DATA_DIR:-}" ]]; then
  GLOBAL_ARGS+=(--data-dir "$MESHDECK_DATA_DIR")
fi

shopt -s nullglob
FILES=("$INBOX_DIR"/*.jsonl)
IMPORTED=0

for f in "${FILES[@]}"; do
  base="$(basename "$f")"
  station="${MESHDECK_IMPORT_STATION:-}"
  if [[ -z "$station" ]]; then
    if [[ "$base" =~ ^obs-([A-Za-z0-9_.-]+)-[0-9]{8}T[0-9]{6}Z\.jsonl$ ]]; then
      station="${BASH_REMATCH[1]}"
    else
      station="remote"
    fi
  fi
  "$MESH_BIN" "${GLOBAL_ARGS[@]}" import-observations "$f" --station "$station" >/dev/null
  mv "$f" "$ARCHIVE_DIR/$base"
  IMPORTED=$((IMPORTED + 1))
done

printf '{"status":"ok","imported_files":%d}\n' "$IMPORTED"
