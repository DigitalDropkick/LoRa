# Part B (Set 1: B1 to B3) Validation Record (2026-11-11)

- **Host:** `ser3d`
- **Date:** 2026-11-11
- **Items Validated:** `B1`, `B2`, `B3`

## Summary of Changes
1. **B1 (Full-Suite CI):**
   - Added `.github/workflows/validate.yml` running `scripts/validate.sh` on every `push` and `pull_request` to `main` and `feat/meshdeck-web-observatory` across Python `3.11` and `3.13`.
2. **B2 (Tester Reports Made Visible):**
   - Added `tester_summary()` in `src/meshdeck/links.py` summarizing per-sender test counts, last seen, best arrival class (`RF direct`, `RF relayed`, `RF unknown hops`, `MQTT only`), best LoRa SNR, generalized/precise distance & position, and whether a `Tester follow-up` traceroute responded.
   - Surfaced via `mesh testers [--days N]`, `GET /api/testers`, `GET /api/reach`, the Testers table on the web dashboard, and the Tester positions map layer.
3. **B3 (Do-Next Card):**
   - Created `src/meshdeck/advisor.py` with `next_actions()` emitting at most 6 prioritized action lines with exact CLI commands (top 3 untested frontier nodes, weakest backbone link, top critical bridge node, lopsided paths, and enrolled probe targets `<50%` over `>=5` settled tests), or a 1-line healthy message when empty.
   - Surfaced via `mesh advise next`, `GET /api/next`, the top card on the web dashboard, and the top panel in the terminal Network view (`DiagnosticsPane`).
