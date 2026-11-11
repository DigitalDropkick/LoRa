# Part A Repairs Validation Record (2026-11-11)

- **Host:** `ser3d`
- **Date:** 2026-11-11
- **Items Validated:** `A1`, `A2`, `A3`, `A4`

## 1. Summary of Repairs (A1–A4)
- **A1 (Restore Full Test Suite & Shell Bridge Station Config Fallback):**
  - Updated `shell_bridge.py`, `host_status.py`, and `shell_transport.py` to read `pinned_node_id` / `mobile_node_id` and `local_node_id` from `station.toml` via `station_config.py`, with `shell-bridge.json` overriding when present.
  - When neither config supplies node IDs, `load_config()` does not raise; the bridge remains disabled with `"pinned node not configured"`.
  - Protected `host_status._resolved_pinned_node()` when executed inside `shell_runner.py --worker` under `/usr/bin/python3 -I` (isolated mode without package imports).
  - Updated test fixtures (`test_shell_bridge.py`, `test_daemon_cockpit.py`, `test_host_status.py`) to supply node IDs via fixture configs without restoring hardcoded IDs in `src/`.
- **A2 (Distance-Proportional Terrain Sampling & Caching):**
  - Added `sample_count_for_distance()`: 1 sample per 30 m, minimum 50, maximum 4000.
  - Applied across `profile()`, `line_of_sight()`, `calibrate_terrain()`, and `evaluate_site()` with bounded `OrderedDict` profile caching.
- **A3 (Separate Sight-Line Clearance vs. Fresnel Margin Tracking):**
  - Tracked `min_los_clearance` (`worst_clearance_point`) and `min_fresnel_margin` (`worst_fresnel_point`) independently across all interior samples in `line_of_sight()`.
  - Added unit test verifying an endpoint ridge with `clearance <= 0` returns `obstructed` even when a midpoint hill has a lower Fresnel margin.
- **A4 (Live Link Table Calibration Rerun — Before vs. After A2/A3):**

| Link Class | Clear (Before ➔ After) | Marginal (Before ➔ After) | Obstructed (Before ➔ After) | Unknown (Before ➔ After) | Unobserved Clear Pairs <15 km (Before ➔ After) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Two-way links** | `1 ➔ 1` | `0 ➔ 0` | `1 ➔ 1` | `0 ➔ 0` | `44 ➔ 44` |
| **One-way links** | `3 ➔ 3` | `0 ➔ 0` | `3 ➔ 3` | `0 ➔ 0` | `44 ➔ 44` |

- **Two-way link verdict changes:** `0` two-way link verdicts changed between the fixed 60/80-sample run and the 30 m distance-sampled run (sample count on the 2.26 km link increased from `80` to `76` at 1 sample/30 m).
