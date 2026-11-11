# Part C (Set 2: C4 to C6) Validation Record (2026-11-11)

- **Host:** `ser3d`
- **Date:** 2026-11-11
- **Items Validated:** `C4`, `C5`, `C6`

## Summary of Changes
1. **C4 (Predicted Signal Margin):**
   - Added `fit_snr_models()` and `predict_snr_margin()` in `src/meshdeck/terrain.py` performing a standard-library least-squares fit of median link SNR vs `log(distance_km)` per terrain verdict (`clear`, `marginal`, `obstructed`) using two-way links with `>= 3` observations, reporting `fitted +/- 1 SD` when a verdict class has `>= 8` links and `distance_km <= max_distance_km`, or `"not enough measured links to estimate"` otherwise.
2. **C5 (Site Search):**
   - Added `build_site_grid()` and `search_sites()` in `src/meshdeck/terrain.py`, background job RPC `site_search` (start/status/cancel) in `daemon.py`, CLI command `mesh site-search --bbox S W N E --height M [--step 250]`, `GET /api/site-search`, and the Web `Site search` map layer (`#map-site-search-layer`), capped at 2,500 points and cached by `(bbox, height, step, link_version)`.
3. **C6 (Second Listening Post):**
   - Added `export_observations_jsonl()` (`mesh export-observations --since TIMESTAMP`, allowlisted JSONL without message text/shell data and with coordinates only for already-positioned nodes) and `import_observations_jsonl()` (`mesh import-observations FILE --station LABEL`, idempotent by event ID under `station:<LABEL>` with multi-scope support in `link_rows` and `links_report`).
