#!/usr/bin/env bash
# E2: Export observations since last sync to a dated spool file (and optionally push via scp).
set -euo pipefail

STATE_DIR="${MESHDECK_SYNC_DIR:-$HOME/.local/state/meshdeck/sync}"
OUTBOX_DIR="$STATE_DIR/outbox"
SENT_DIR="$OUTBOX_DIR/sent"
LAST_TS_FILE="$STATE_DIR/last_export_ts"
STATION_LABEL="${MESHDECK_STATION_LABEL:-$(hostname -s 2>/dev/null || echo station2)}"
MESH_BIN="${MESHDECK_BIN:-meshdeck}"

if ! command -v "$MESH_BIN" >/dev/null 2>&1 && [[ ! -x "$MESH_BIN" ]]; then
  printf 'meshdeck: command not found: MESHDECK_BIN=%s (install meshdeck or set MESHDECK_BIN)\n' "$MESH_BIN" >&2
  exit 127
fi

mkdir -p "$OUTBOX_DIR" "$SENT_DIR"
chmod 700 "$STATE_DIR" "$OUTBOX_DIR" "$SENT_DIR"

SINCE="0"
if [[ -f "$LAST_TS_FILE" ]]; then
  SINCE="$(tr -d "[:space:]" < "$LAST_TS_FILE")"
  [[ -z "$SINCE" ]] && SINCE="0"
fi

NOW_TS="$(date -u +%s)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
SPOOL_FILE="$OUTBOX_DIR/obs-${STATION_LABEL}-${STAMP}.jsonl"

SCOPE_ARGS=()
if [[ -n "${MESHDECK_SCOPE:-}" ]]; then
  SCOPE_ARGS+=(--scope "$MESHDECK_SCOPE")
fi
GLOBAL_ARGS=()
if [[ -n "${MESHDECK_DATA_DIR:-}" ]]; then
  GLOBAL_ARGS+=(--data-dir "$MESHDECK_DATA_DIR")
fi

"$MESH_BIN" "${GLOBAL_ARGS[@]}" export-observations "${SCOPE_ARGS[@]}" --since "$SINCE" --output "$SPOOL_FILE" >/dev/null
printf "%s\n" "$NOW_TS" > "$LAST_TS_FILE"

if [[ ! -s "$SPOOL_FILE" ]]; then
  rm -f "$SPOOL_FILE"
  printf '{"status":"empty","since":%s,"station":"%s"}\n' "$SINCE" "$STATION_LABEL"
  exit 0
fi

if [[ -n "${MESHDECK_SYNC_DEST:-}" ]]; then
  scp -q "$SPOOL_FILE" "$MESHDECK_SYNC_DEST"
  mv "$SPOOL_FILE" "$SENT_DIR/"
  printf '{"status":"sent","file":"%s","station":"%s"}\n' "$SENT_DIR/$(basename "$SPOOL_FILE")" "$STATION_LABEL"
else
  printf '{"status":"spooled","file":"%s","station":"%s"}\n' "$SPOOL_FILE" "$STATION_LABEL"
fi
