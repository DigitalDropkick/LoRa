# Phase 2 validation and deployment — 2026-11-06

Runtime implementation: terminal `eddd2ee933e850da0f201c78881ec4795f49497e`,
web `5513f41a0aea51e5f9b556f5c6bccbe3ef6838c0`. Subsequent documentation commits
retain this runtime tree. Terminal `main` and web `feat/meshdeck-web-observatory`
remain separate. Feature branches are `feat/phase2-network-intelligence` and
`feat/phase2-web-intelligence`; no remote history was force-pushed.

## Confirmed validation

- 239 tests passed in isolated SER3D staging, including existing shell, daemon,
  Textual, traceroute, MQTT, storage and new monitoring/web tests. A final
  whitespace-only daemon notice change passed 36 focused daemon/monitor/API
  tests. The current suite includes 226 core and 13 web tests.
- New/affected diagnostics and web modules passed targeted Ruff checks. The
  full-repository scan still reports 21 pre-existing findings in legacy CLI,
  connection, daemon and radio code; unrelated formatting was left intact.
- Core and combined wheels built; bundled web assets and Leaflet license were
  verified in the wheel. Python dependency versions and lockfiles are unchanged.
- Chromium acceptance at 1440, 820 and 390 pixels: no horizontal overflow,
  JavaScript errors or external asset/location requests. Verified 24h/7d views,
  selection retention, map evidence filters, table maximize/restore and exports.
  Synthetic screenshots are explicitly labeled; they are not hardware readings.
- Additive SQLite migration ran twice on a consistent production copy. Every
  original table retained identical contents. The previous deployed core read
  the migrated database successfully. No retention/deletion job was added.
- Production integration retained all 85 traceroute requests, including all 80
  `Pre-M6 Baseline` requests, plus the pre-integration events and observations.
  Acceptance created **zero additional traceroutes**.
- Live cached IPC verified Rook `!cba00f77`, radio connected, MQTT connected,
  passive monitoring enabled, and shell execution/sandbox health. Exactly one
  process held `/dev/ttyACM0`. No radio settings or credentials changed.
- Critical nodes configured: Rook Radio, DD Mobile 1 `!bd63d91c`, DDropkick Solar
  `!b4cb0e30`. Required paths are Rook→DDMobile1 and Rook→Solar, with three
  responses within 24h and RF-only verification required. This is local policy,
  not an automatic test schedule. Solar uses the documented M6 voltage policy.
- Actual private HTTPS returned 200 from the authorized Acer. Unauthenticated
  localhost requests returned 403. Backend binds only 127.0.0.1:8765; existing
  Tailscale Serve 8443 is retained, with no Funnel or ACL changes.
- The Acer had Tailscale DNS disabled. With explicit owner approval, enabled
  `tailscale set --accept-dns=true` on the Acer and flushed its resolver cache.
  Normal hostname resolution and certificate-verified HTTPS then succeeded
  without a browser host override. No SER3D DNS or security rules changed.
- With the web service deliberately stopped, a live terminal session connected
  through the existing socket, rendered all 85 tests and the critical-node
  summary, and opened the Shell tab. The web service was restored afterwards;
  the daemon stayed running during this independence check.

## Deployment and rollback

Source and consistent SQLite backups are private on SER3D at:
`/home/ddropkick/mesh-bridge-backups/phase2-20261106-200917`.
The original source archives, integration-time database, manifest/config hashes,
release bundles, migration report and staging/acceptance logs are retained there.
Both production repositories have `rollback/phase2-20261106` pointing to their
previous releases. Only the existing daemon and web service were restarted;
service units, Unix socket, radio ownership, shell controls and MQTT credentials
were retained. Host-owned database/configuration/captures were excluded from Git.

Before rollback, coordinate with the owner and verify no sweep, pending request
or shell operation is active. Preserve any new uncommitted work. Then:

```sh
sudo systemctl stop meshdeck-web.service
git -C /home/ddropkick/LoRa switch rollback/phase2-20261106
sudo systemctl restart meshdeck.service
git -C /home/ddropkick/LoRa-web switch rollback/phase2-20261106
sudo systemctl start meshdeck-web.service
```

Keep the current database: old code ignores additive tables. **Do not restore an
old database over newer observations.** Switching back to `main` and
`feat/meshdeck-web-observatory` restores the release branches. DNS rollback on the
Acer, if desired, is `sudo tailscale set --accept-dns=false` (private hostname
resolution would again require another configured resolver).

## Proof limits and deferred features

Solar had **zero retained device power samples** at acceptance. Its cache and the
owner's reported battery incident were not fabricated into historical data. New
passively received telemetry will populate the graphs. Physical solar charging,
voltage calibration, battery chemistry, reboot causes, Safari/iPad behavior,
RF-only reachability and a physical shell request/reply were not live-tested.
No external notifications were sent.

External Telegram delivery/credential configuration, authenticated multi-station
network ingestion, browser GPS capture, terrain prediction, radio-configuration
snapshots and automatic retention/compaction remain deferred. All history is
retained. Station receipt groups and measurement-gap reports are foundations,
not completed multi-station deployment or repeater-location predictions.
See [Network intelligence](network-intelligence.md) for policies, limits and
**Future Extension Points**; the web branch includes the dashboard guide.
