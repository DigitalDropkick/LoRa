# Part D (Fixes: D1 to D3) Validation Record (2026-11-12)

- **Host:** `ser3d`
- **Date:** 2026-11-12
- **Items Validated:** `D1`, `D2`, `D3`

## Summary of Changes
1. **D1 (Disable Unrequested Automatic Transmitters & `docs/transmitters.md`):**
   - Disabled `_maybe_opportunistic_probe` and the automatic `request_nodeinfo` resolver in `src/meshdeck/daemon.py` by default behind `station.toml` switches (`auto_probe_enabled = false` and `auto_nodeinfo_enabled = false` via `auto_transmitter_config()` in `station_config.py`).
   - When enabled, both enforce hop limit `3`, go through `reserve_trace`, respect the airtime hold and sweep hold, and stop at daily caps (`auto_probe_daily_cap = 24`, `auto_nodeinfo_daily_cap = 12`).
   - Cataloged every transmitter in `docs/transmitters.md`.
   - **Live counts on `ser3d`:** `0` `Opportunistic Awake Probe` traces sent, `0` answered; `0` automatic `request_nodeinfo` packets recorded.
2. **D2 (Send-When-Heard Atomic Claim & Single Worker Queue):**
   - Added `claim_due_queue_item()` in `src/meshdeck/delivery.py` to atomically claim a due row (`attempts = attempts + 1, last_attempt = now`) before sending, proceeding only when `rowcount == 1`, and recording send failures via `record_claimed_queue_failure()` without un-claiming.
   - Replaced thread-per-packet dispatch with a single worker thread (`_swh_worker_loop`), a bounded queue (`_swh_queue`), and an in-memory set of targets (`has_queued_target`), moved `reconcile_delivery_probes` and `expire_outbound_queue` off the per-packet path, and cached `_own_fleet_ids` by `station.toml` `st_mtime_ns`.
3. **D3 (Paused Sweep & Explicit Queue Hold Reasons):**
   - Updated `_maybe_dispatch_when_heard` to hold only when a sweep is `running` (not `paused`), and added `wait_reason` / `waiting_reasons` (`waiting: not heard yet`, `waiting: sweep running`, `waiting: channel busy`) to `outbound_queue`, `mesh queue`, and Web queue counts.
