# Steps 1 to 3 Validation Record (2026-11-10)

- **Host:** `ser3d`
- **Date:** 2026-11-10
- **Steps Validated:**
  1. **Step 1 — Responder upgrade** (`feat/step1-responder-upgrade`)
  2. **Step 2 — Relay capture** (`feat/step2-relay-capture`)
  3. **Step 3 — Link table** (`feat/step3-link-table`)

## Summary of Changes
1. **Step 1 (Responder Upgrade):**
   - Updated `_handle_ping` in `src/meshdeck/daemon.py` to report `"RF direct"`, `"RF, N hop(s)"` (naming the relay only when `resolve_relay` resolves to a single 7-day 0-hop direct neighbor), `"hops unknown"`, or `"MQTT only, not heard over radio"`, keeping replies under 200 UTF-8 bytes.
   - Added in-memory pacing (60s per-sender cooldown, 10s public-channel floor, and airtime hold at `>=25%` channel utilization or `>=5%` TX airtime shared with `sweeps.py`) and loop guards (ignoring own node, `reply_id` matching own sent packets, and text starting with `"PONG"` or `"Copy "`).
   - Added `tester_reports` table (recording sender, timestamps, transport, hops, SNR/RSSI, relay evidence, and outcome without storing message text) and 1-per-6h `Tester follow-up` 3-hop traceroute queueing via `reserve_trace`.
2. **Step 2 (Relay Capture):**
   - Extracted `relay_node` (`relayNode`) and `next_hop` (`nextHop`) low-byte integers (`1..255`, `0` treated as unknown) in `packet_event` (`radio.py`) and allowlisted both in `safe_event` (`diagnostics.py`).
   - Added `resolve_relay(byte, nodes, direct_neighbors)` resolving strictly against 7-day 0-hop direct LoRa neighbors with `rule_version = 1`.
3. **Step 3 (Link Table):**
   - Created `src/meshdeck/links.py` with additive `mesh_links` table, idempotent `backfill_links()`, and pure read models (`link_summary`, `backbone`, `best_paths`, `critical_nodes`, `inbound_relays`).
   - Removed synthetic `hop_start=1, hop_limit=0` neighbor rows from `observations.py`.
   - Surfaced via `mesh links`, `mesh path NODE`, `DiagnosticsPane`, and `GET /api/links`.

## Validation Performed
- **Automated Test Suite (Simulated / Fixture Data Only, 0 Live Packets Sent):**
  - `pytest tests/test_steps_1_to_3.py tests/test_diagnostics.py tests/test_observatory.py` — all passed.
- **Database Backup & Idempotent Migration Check:**
  - Backed up `history.sqlite3` via SQLite `backup()` API before migration and daemon restart.
  - Verified running schema migration and `backfill_links()` twice on a copy of the production database produced `0` changes on the second run.
  - Verified read-only web service continues to enforce `GET`/`HEAD` only and `PRAGMA query_only=ON`.
- **Live Radio Transmissions During Validation:**
  - `0` radio config writes performed; active sweep verified paused prior to single daemon restart.
