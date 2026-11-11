# Steps 7 to 9 Validation Record (2026-11-11)

- **Host:** `ser3d`
- **Date:** 2026-11-11
- **Steps Validated:**
  7. **Step 7 — Drive-test breadcrumbs** (`feat/step7-drive-test-breadcrumbs`)
  8. **Step 8 — Terrain line of sight** (`feat/step8-terrain-los`)
  9. **Step 9 — Advisor and cleanup** (`feat/step9-advisor-and-cleanup`)

## Summary of Changes
1. **Step 7 (Drive-Test Breadcrumbs — `src/meshdeck/survey.py`):**
   - Added `survey_nodes` and `survey_windows` tables, `mesh survey --enroll NODE`, `--start LABEL`, and `--finish` (0 radio transmissions).
   - Implemented `breadcrumbs(node, window)` flagging MQTT-delivered points (`mqtt_delivered=True`) and emitting `no_reception` segments whenever consecutive points exceed `3 × typical_interval`.
   - Added `GET /api/survey` and the Web Survey layer; coordinates are generalized on screen unless precise mode is checked and omitted from exports by default.
2. **Step 8 (Terrain Line of Sight — `src/meshdeck/terrain.py` & `tools/terrain/fetch_ky_hgt.py`):**
   - Fetched 1-arc-second (`3601×3601`, ~30 m) Central Kentucky `.hgt` tiles (`N38W085.hgt`, `N38W084.hgt`, `N37W085.hgt`, `N37W084.hgt`) into the local data directory (`~/.local/share/meshdeck/terrain/`, uncommitted to git) with SHA-256 `manifest.json` verification.
   - Implemented pure standard-library `elevation()`, `profile()`, `line_of_sight()` (60% first Fresnel zone + 4/3 earth radius, outputting `"terrain only"`), `evaluate_site()`, and mandatory link-table calibration (`calibrate_terrain()`).
   - Added `mesh los A B`, `mesh site LAT LON --height M`, `GET /api/site`, and interactive Web Site Check mode.
3. **Step 9 (Advisor and Cleanup — `src/meshdeck/station_config.py`):**
   - Added `advise_hops()` and `mesh advise hops` (display-only 95% destination hop-limit advisor).
   - Changed sweep default hop limit from `7` to `3` and added `--escalate` (previewing non-responders at hop limit `5`).
   - Moved station identity, node IDs, antenna heights, and base coordinates out of `src/` into `~/.config/meshdeck/station.toml` (`0600`).
   - Gated remote administration behind `--experimental-remote-admin` (off by default, requiring explicit target and key arguments).

## Validation Performed
- **Automated Test Suite (0 Live Packets Sent):**
  - `pytest tests/test_steps_7_to_9.py tests/test_steps_4_to_6.py tests/test_steps_1_to_3.py tests/test_diagnostics.py tests/test_observatory.py` — all passed.
- **Database Backup & 2x Idempotent Migration Check:**
  - Backed up `history.sqlite3` via SQLite `backup()` API and verified 0 changes on second open.
