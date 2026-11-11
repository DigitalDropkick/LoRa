# Steps 4 to 6 Validation Record (2026-11-11)

- **Host:** `ser3d`
- **Date:** 2026-11-11
- **Steps Validated:**
  4. **Step 4 — Honest map** (`feat/step4-honest-map`)
  5. **Step 5 — Frontier and reach** (`feat/step5-frontier-and-reach`)
  6. **Step 6 — Delivery tests** (`feat/step6-delivery-tests`)

## Summary of Changes
1. **Step 4 (Honest Map):**
   - Removed `passive_links` from `coverage_report` (`src/meshdeck/coverage.py`) and `web_assets/coverage.js`.
   - Replaced hub spiderweb lines with observed `link_summary` edges (`link_edges`) from `mesh_links` (solid when `two-way`, dashed when `one-way`, colored by median SNR, opacity fading with age, and thinner when `position_not_contemporaneous` is true).
   - Nodes with reception evidence but no link evidence render a marker only with tooltip `"heard, path not known"`.
   - Added layer toggles (`All observed links`, `Backbone only (≥3)`, `Hide links`, `Highlight critical nodes`, and `Inbound relay share as marker size`).
   - Built `rf_hull` strictly from LoRa reception evidence and labeled it `"outline of nodes heard over radio"`.
   - Renamed `actual_vs_predicted_coverage` to `reach_by_distance` and removed unmodeled expectation strings.
2. **Step 5 (Frontier & Reach — `src/meshdeck/reach.py`):**
   - Implemented `frontier_list` (nodes with LoRa reception evidence in 30d, known position, and 0 responded non-MQTT tests, sorted farthest first), `confirmed_reach` (farthest responded non-MQTT round trip per 8 compass sectors, overall, and by hop count, classified as `once` vs `repeatable`), and `lopsided_paths` (`>= 6.0 dB` policy threshold across `>= 3` responded tests).
   - Added `--frontier N` to `mesh sweep --dry-run`, `mesh reach`, `mesh frontier`, `DiagnosticsPane` summary, `GET /api/reach`, and the Reach & Frontier web dashboard section.
3. **Step 6 (Delivery Tests — `src/meshdeck/delivery.py`):**
   - Added `probe_targets` and `delivery_tests` tables, `mesh probe --enroll NODE`, and `mesh probe NODE --label LABEL` sending `"MeshDeck delivery test HH:MM"` through the 30s radio-wide cooldown.
   - Confirmed SDK (`meshtastic==2.7.11`) routing ACK sender behavior: `packet_event` sets `sender` from `packet["fromId"]`/`packet["from"]`. When the destination radio acknowledges a DM, `sender == destination` (`delivered`). Local or intermediate routing ACKs have `sender != destination` and are classified as `relay-ack` (never counted as delivered).

## Validation Performed
- **Automated Test Suite (Fixture Data Only, 0 Live Packets Sent):**
  - `pytest tests/test_steps_4_to_6.py tests/test_steps_1_to_3.py tests/test_diagnostics.py tests/test_observatory.py` — all passed.
- **Database Backup & 2x Idempotent Migration Check:**
  - Backed up `history.sqlite3` via SQLite `backup()` API before migration and daemon restart.
  - Verified running schema migration twice on a copy of the production database produced `0` changes on the second run.
