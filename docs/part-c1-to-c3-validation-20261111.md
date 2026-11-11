# Part C (Set 1: C1 to C3) Validation Record (2026-11-11)

- **Host:** `ser3d`
- **Date:** 2026-11-11
- **Items Validated:** `C1`, `C2`, `C3`

## Summary of Changes
1. **C1 (Send When Heard):**
   - Added `outbound_queue` table and `DeliveryStore` methods (`enqueue_when_heard`, `cancel_queue_item`, `queue_items`, `queue_summary`, `due_queue_items_for_sender`, `record_queue_attempt`) enforcing 24h default / 72h max expiry, max 20 queued messages total / 3 per target, LoRa RF trigger dispatch within 5s in `daemon.py`, max 3 attempts `>= 10m` apart, stopping on `delivered` via `classify_probe_ack` and recording each attempt in `delivery_tests` with label `send-when-heard`.
   - Surfaced via `mesh send-when-heard NODE 'text' [--expires HOURS] [--rf-only]`, `mesh queue [--cancel ID]`, the `Queue until heard` button in the TUI DM composer (`ui.py`), and queue counts on the web dashboard (`GET /api/reach`).
2. **C2 (Hour-of-Day History):**
   - Added `local_utilization_samples` table and `hourly_history()` / `hours_report()` computing 24 local-time hourly buckets of `channelUtilization` and `airUtilTx` (min/median/max) alongside delivery probe rates (`< 5` settled tests shown as `insufficient`).
   - Surfaced via `mesh hours [--days 7]`, `GET /api/hours`, and the 24-column local-time strip on the Web Reach section.
3. **C3 (Real Antenna Heights):**
   - Added `resolve_antenna_heights()` in `src/meshdeck/terrain.py` deriving height above ground (reported GPS altitude minus `.hgt` terrain elevation) when between `1 m` and `150 m` and `>= 3` reports agree within `10 m`, following strict precedence: `station.toml` -> `"from reported altitude"` -> `2.0 m` default.
