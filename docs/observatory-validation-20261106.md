# Observatory release validation — 2026-11-06

## Delivered code and separation

- Terminal implementation: `01dbfba00fbad4b71df7ab27392514f905c77932`, on GitHub
  `main` and `feat/observatory-terminal`; live checkout `/home/ddropkick/LoRa`.
- Owner's latest previously uncommitted sweep/terminal work was preserved first
  as `9ea712d0a3585ad680d87b48087b801fa262a962` before extending it.
- Web implementation: `bd8a9651b753e4b6eb456f1a0364f71269596037`, only on
  `feat/meshdeck-web-observatory`; independent `/home/ddropkick/LoRa-web` checkout,
  environment and `meshdeck-web.service`. Web source/dependencies were not merged
  into terminal main. Subsequent documentation commits do not change runtime code.
- Both checkouts track their corresponding pushed branches and were clean at
  acceptance. GitHub rejected the initial unpublished commits because of private
  author-email metadata. Replacement commits use the repository's existing
  no-reply identity and have identical source trees. Original local commits remain
  archived; no GitHub history was force-pushed or overwritten.

## Deployment discovered and preserved

The original daemon used an editable `ddk-meshdeck` 0.3.0 pipx environment, with
source in `/home/ddropkick/LoRa`, rather than a separately installed old release.
The original main commit was `9ed6e6f`; live `cli.py`, `diagnostics_ui.py` and
untracked `trace_sweep.py` contained additional owner work. All were preserved.
The existing Unix socket, `/dev/ttyACM0` radio ownership, MQTT private-file loader,
shell bridge, scripts, enrollment, permissions and protected configuration remain
unchanged. No firmware, role, channel, power, encryption or MQTT setting changed.

The daemon received one controlled restart at **2026-11-06 19:29 UTC**. Its PID
555012 and sole serial-owning child 555015 were verified. Rook `!cba00f77`
reconnected, followed by the MQTT proxy. Shell status reported `enabled=true`,
`execution_enabled=true`, `sandbox_ok=true`. No RF shell request was sent.

Port 443 was already occupied; the web app uses **127.0.0.1:8765** and a separate
private Tailscale Serve HTTPS mapping on **8443**. No existing security/SSH/ACL
rules were changed. Effective tailnet rules admitted additional customer-tagged
devices, so the app enforces an independent allowlist. The owner-confirmed iPhone
and verified Acer use stable device IDs; tags alone never authorize a device.
Untagged owner devices require matching WhoIs and Serve login identities.

Live URL: **https://argon-box-1.tail384ba4.ts.net:8443/**

## Backups and migration

Private recoverable backup directory on SER3D:
`/home/ddropkick/mesh-bridge-backups/observatory-20261106-190250`.
It contains the original source archive, consistent SQLite backup, pre-restart
`history-at-deploy.sqlite3`, private source/config hash manifest and acceptance
summary. No backup, live database, identity policy, credential or capture was
committed. Existing secret/config hashes were unchanged at final verification.

A copied database was migrated twice in staging. The only additions are the
`network_observations` and `diagnostic_sweeps` tables and their indexes. All
**80 Pre-M6 Baseline requests** had identical row digests before/after rehearsal
and after production deployment. `PRAGMA integrity_check` returned `ok`.

Final acceptance retained **85 diagnostic requests, 192 diagnostic events,
4 sessions and 101 messages**. New passive observations were being collected;
there were **zero sweep jobs**. Request count remained exactly 85: no additional
traceroutes or baseline sweep were transmitted during acceptance.

## Validation actually performed

- **209 terminal/core tests passed** locally, including previous protocol,
  daemon/socket, shell and UI tests plus new observation/sweep/layout tests.
- **217 total tests passed** locally and again in isolated SER3D staging, including
  eight web/security/export tests. One upstream Starlette warning advises a future
  test-client dependency change; no test failed in the final suite.
- Targeted Ruff checks passed for all new/refactored observatory modules/tests.
  Repository-wide Ruff still reports **21 pre-existing findings** in `cli.py`,
  `connection.py`, `daemon.py` and `radio.py`; four legacy files would be reformatted.
  The historical full lint/format gate is therefore not clean. Unrelated code was
  not reformatted. Wheel builds and frozen-lock checks passed locally and on SER3D.
  An initial non-isolated host build lacked Hatchling; the standard isolated
  `uv build --wheel --offline` then succeeded.
- Chromium checks at **1440×1000, 820×1180 and 390×844** passed with no application
  console errors or page overflow. Search/no-results, selection, route expansion,
  raw evidence, map controls, multi-hop rendering, live filter retention, session
  filtering and privacy-default JSON downloads were exercised with simulated data.
  A downloaded selected-session report contained 30 synthetic tests, no real IDs
  and no coordinates.
- WebKit execution was attempted but its matching local executable was absent;
  actual Safari/iPhone/iPad rendering remains manual validation.
- Live Chromium opened the real HTTPS dashboard, rendered 83 cache/history node
  entries and 85 tests, opened actual matched route evidence, and verified POST
  mutation rejection (405). This negative test intentionally produced a 405 console
  entry. No page/runtime script error occurred.
- Live Textual headless rendering connected through the existing daemon while
  web was running: 80 cached-node rows, 85 test rows, preserved Network/Shell/Activity
  tabs, and a maximized table with 31 rows of height at 140×45. The extra three
  browser entries represent historical destinations absent from the current cache;
  the browser's metric is explicitly labeled cache plus recorded destinations.
- Real HTTPS authorization denied the Acer (403) before its stable ID was added,
  then allowed it (200). TLS certificate verification succeeded. Anonymous loopback
  requests were denied (403), and Funnel remained unset. Backend listeners were
  loopback-only; Serve listened only on Tailscale addresses at 8443.
- Stopping the web service left daemon PID 555012, its radio connection and MQTT
  proxy unchanged. The web service was then started and verified active. Final
  measured memory was approximately 64 MiB for the daemon group and 36 MiB for
  the web service; these are observations, not resource guarantees.

The Acer's ordinary system resolver did not resolve the tailnet hostname.
`tailscale dns query` resolved it correctly to SER3D. Real HTTPS/browser checks
used explicit client-side name resolution while retaining the proper hostname,
certificate verification and Tailscale transport. No system DNS setting was
changed. Devices using Tailscale DNS should use the URL above; actual iPhone
DNS/access remains to be checked by the owner with Tailscale connected.

## Limits and rollback

No additional live RF traceroute, physical antenna comparison or RF shell test
was performed. Full RF-only route provenance remains unestablished. Historical
position reconstruction, solar alerts, multi-station aggregation and coverage
prediction remain future work, described in the [extension points](observatory.md#future-extension-points).
The coordinate map has no street tiles and uses current reported coordinates;
the API/export windows are bounded, with older history retained in SQLite.

To disable only the browser deployment (terminal remains operational):

```sh
sudo tailscale serve --https=8443 off
sudo systemctl stop meshdeck-web.service
```

Do not reset all Serve mappings. To undo the terminal observatory change, prepare
`git revert 01dbfba` in an isolated branch, validate against preserved owner-work
commit `9ea712d`, then integrate/deploy that reversal normally and restart the
daemon under the usual production authorization. Stop the browser first because
older daemons lack its cached read protocol. Preserve all additive tables/new
history; do not restore an older database over newer observations. The archived
source and published pre-upgrade owner-work commit provide an additional recovery
path without discarding shell/cockpit functionality.
