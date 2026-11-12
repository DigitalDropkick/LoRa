# MeshDeck Follow-Up Build Plan (Parts A, B & C) — 2026-11-11

Reviewed state: `main` at `14c5b14` and `feat/meshdeck-web-observatory` at `042fb24`.
Start this only after the Georgetown and Lexington map widening (`/tmp/run_dual_map_expansion.py`) is finished and committed. Do not interleave the two jobs.

## Rules
- One branch per item off `main`; merge the same commits into `feat/meshdeck-web-observatory`.
- SQLite changes are additive and idempotent. No rewrites, no deletes.
- The web service stays GET-only and opens the database read-only.
- Nothing transmits unless the item says so. No radio setting is written.
- New packet fields go through `safe_event`. No message text, keys or coordinates in logs, commits or reports.
- Keep the evidence wording. Terrain results say "terrain only". A heard packet is not coverage.
- Do not touch `_handle_ai_dm`.
- Back up the database through the SQLite backup API and confirm no active sweep before each daemon restart. One restart per deploy.
- **Full-suite validation rule:** A step is not validated until the entire test suite passes. Run `scripts/validate.sh` with no arguments and report its real totals (`passed, failed, errors, skipped`).

## Part A: Repairs (Batch 1 — Ship as one release before any new feature)
- **A1. Restore the full test suite:**
  - Read `pinned_node` / `node_id` and `local_id` from `station.toml` through `station_config.py` in `shell_bridge.py`, `host_status.py`, and `shell_transport.py`, with `shell-bridge.json` still able to override.
  - When neither supplies a value, the bridge stays disabled with a clear `"pinned node not configured"` status and must NOT raise `ValueError("Invalid node_id")` at load.
  - Update tests (`test_shell_bridge.py`, `test_daemon_cockpit.py`, `test_host_status.py`) to supply IDs through a fixture config (do not restore hardcoded IDs in source).
  - Verify live on `ser3d` that `!sh .vitals` answers, the cockpit pin badge shows, and the signal line in host status is populated; state plainly in the report if the live bridge was affected since Step 9.
- **A2. Terrain sampling:**
  - Derive sample count from distance in `line_of_sight`, `calibrate_terrain`, and `evaluate_site`: 1 sample per 30 m, minimum 50, maximum 4000.
  - Cache profiles per node pair keyed by rounded endpoints and heights.
- **A3. Terrain verdict:**
  - Track minimum sight-line clearance and minimum 60%-Fresnel margin separately across all samples in `line_of_sight`.
  - `obstructed` when minimum sight-line clearance `<= 0`; `marginal` when minimum sight-line clearance `> 0` and minimum Fresnel margin `< 0`; otherwise `clear`.
  - Return both worst points. Add a test where the two points differ.
- **A4. Rerun calibration:**
  - After A2 and A3, rerun `calibrate_terrain` against the live link table and record before/after agreement tables in the validation note, listing any two-way links whose verdict changed.

## Part B: Usability (Batches 2 & 3)
- **B1. Full-suite CI:** GitHub Actions workflow (`.github/workflows/validate.yml`) running `scripts/validate.sh` on push/PR to `main` and `feat/meshdeck-web-observatory` on Python 3.11 and 3.13.
- **B2. Tester reports made visible:** `mesh testers [--days N]`, Testers table & map layer on web dashboard (generalized by default), and `GET /api/testers` (or in `GET /api/reach`).
- **B3. Do-next card:** `advisor.py` `next_actions()` (`<= 6` lines with exact CLI commands: top 3 frontier nodes not tested in 24h, weakest backbone link, critical node with most dependents + site bypass check, lopsided paths, and enrolled probe target `< 50%` over `>= 5` settled tests), `GET /api/next`, top card on Web and Terminal Network view.
- **B4. Round-trip reply to testers:** When a `Tester follow-up` traceroute settles as `responded`, send one DM (`< 200` bytes, never on public channel, 1 per sender per 6h, airtime-guarded) to the tester with hops out, hops back, and weakest SNR each way, recording outcome on `tester_reports`.
- **B5. Handheld commands:** Extend `/run/host-status.json` in `host_status.py` with bounded `reach` section (short names & rounded distances only, no coordinates, plus best paths for up to 40 backbone nodes); add starter words `.reach`, `.frontier`, `.relays`, `.next`, `.path NODE` in `starter_scripts.py`; handle `!sh survey start LABEL` and `!sh survey finish` in `daemon.py` from pinned node.
- **B6. Digest and alerts:** `digest.py` (`mesh digest [--days 7]`), local command notification adapter in `station.toml` (stdin, disabled until configured), 60m-cooldown alert transitions (critical node silent, backbone link unseen 48h, new farthest round trip, first-time RF node `>15 km`), and disabled-by-default systemd timer.

## Part C: Functionality (Batches 4 & 5)
- **C1. Send when heard:** `mesh send-when-heard NODE 'text' [--expires HOURS] [--rf-only]` (`outbound_queue` table, default 24h / max 72h, max 20 queued / 3 per target, sends within 5s of LoRa trigger, max 3 attempts >=10m apart, stops on `delivered` via `classify_probe_ack`, records in `delivery_tests` with label `send-when-heard`, `mesh queue` / `mesh queue --cancel ID`, DM compose option in TUI, queue counts on Web).
- **C2. Hour-of-day history:** Persist local radio `channelUtilization` and `airUtilTx` as hourly min/median/max; add `GET /api/hours` and 24-column local-time strip on Web Reach section (`< 5` settled tests shown as `insufficient`).
- **C3. Real antenna heights:** Derive height above ground (reported GPS altitude minus `.hgt` terrain elevation) when between `1 m` and `150 m` and `>= 3` reports agree within `10 m`; precedence: `station.toml` -> derived (`"from reported altitude"`) -> `2 m` default.
- **C4. Predicted signal margin:** Standard-library least-squares fit of median link SNR vs `log(distance)` per terrain verdict using two-way links with `>= 3` observations; report expected SNR range (`fitted +/- 1 SD`) when class has `>= 8` links and path `<= max_distance`, else `"not enough measured links to estimate"`.
- **C5. Site search:** `mesh site-search --bbox S W N E --height M [--step 250]` (capped at 2,500 points, background daemon job with progress/cancel, cached by bbox/height/step/link-version, top 10 scored by clear backbone, clear frontier, and critical bypass, `GET /api/site-search`, Web Site search layer).
- **C6. Second listening post:** `mesh export-observations --since TIMESTAMP` (allowlisted JSONL, no message text/shell data, coordinates only for already-positioned nodes) and `mesh import-observations FILE --station LABEL` (idempotent by event ID, multi-scope support in link summaries/backbone/critical nodes).
