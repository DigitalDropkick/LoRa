# SER3D telemetry collection acceptance — 2026-11-06

The owner approved infrequent regular updates for the on-site radios. The optional
collector was enabled for Solar at a minimum 30-minute interval and DD Mobile 1
at 60 minutes. Fresh passive measurements postpone requests. Rook is not polled.

Runtime code: core `4b61596`, web `828cb95`. Terminal changes remain on `main`;
the browser implementation remains on `feat/meshdeck-web-observatory`. The
validated feature branches are `feat/telemetry-collection` and
`feat/telemetry-web-status`. Later documentation commits do not change runtime.

## Verification

- Core: **261 tests passed**. Combined web/core: **275 passed**. A further **49
  focused tests passed** in isolated SER3D staging. All protocol tests use
  simulated events and generate no live radio traffic.
- Targeted lint, format checks, JavaScript parsing, lock validation and wheel
  builds passed. The full observatory validation script passed. The known
  Starlette/httpx test-client deprecation warning remains; dependencies unchanged.
- The systemd unit verification passed on SER3D. It also reported an unrelated,
  pre-existing `Servive` typo in the getty override; that owner setting was untouched.
- Migration rehearsal on a consistent production backup ran twice. All rows in
  the original **19 tables** remained identical. Only three collection tables
  were added. SQLite integrity passed, and the previous deployed core still read
  all 85 traceroute records from the migrated copy.
- Production preserved all **85 traceroute requests**, including the **80-test
  Pre-M6 Baseline**. No additional traceroutes were transmitted.
- Synthetic browser checks at 1440, 820 and 390 pixels: no horizontal overflow,
  JavaScript errors or third-party requests. Real Tailscale access from Acer
  displayed Solar's voltage and both collection intervals.
- Live headless terminal check used only the existing Unix socket: 85 diagnostic
  rows, two collection enrollments and operational shell sandbox/status controls.
  No shell command, configuration write or radio request was sent by this check.
- Rook's daemon PID **561625** and sole serial owner PID **561634** stayed unchanged.
  Only the web service was restarted. MQTT, shell and web access configuration
  hashes remained identical. Physical shell RF exchange was not retested.
- Backend remained `127.0.0.1:8765`, direct unauthenticated access returned 403,
  Tailscale Serve 8443 remained the private entry point, and Funnel stayed disabled.
  No Tailscale policy, DNS or firewall change was needed.
- The new restricted oneshot service completed with `waiting, transmissions=0`.
  Its timer is enabled. First eligibility was deliberately delayed by a full
  interval to avoid a startup burst. Scheduled RF operation was not accelerated
  for acceptance testing.

## Actual radio observations and limits

One owner-approved device telemetry request to Solar returned at
**2026-11-06 20:58:21 UTC**: **3.726 V**, battery level **101**, uptime 8285 seconds,
RX SNR 7.25 dB and RSSI −39 dBm. The sample was retained in normal history and
visible through the web API. Level 101 is a powered indication, not full charge
or proof of solar charging. Local LoRa reception does not establish a complete
RF-only exchange; MQTT-related ACK evidence was also present.

One request to DD Mobile 1 produced ACK evidence but no matching device telemetry
before its deadline or subsequent acceptance checks. Its outcome remains
**unconfirmed**. No immediate retry was made. Its future scheduled requests use
normal freshness guards and exponential backoff. A device may require an on-device
telemetry setting or physical check if it continues not to answer; no remote admin
enrollment or radio configuration changes were made.

## Recovery

Private on-host source archives and consistent SQLite backup:
`/home/ddropkick/mesh-bridge-backups/telemetry-collection-20261106-211533`.
This directory also retains the release bundle and migration validation record.
Both production repositories have `rollback/telemetry-20261106` pointing to their
previous commits (`a7501bd` core and `4d183b2` web).

Stop future collection without affecting the daemon, terminal or web dashboard:

```sh
sudo systemctl disable --now meshdeck-telemetry.timer
```

An already-running oneshot finishes within its 60-second service limit. If source
rollback is necessary, switch the clean checkouts to the recorded rollback
branches and restart only the web service. Keep the live database and additive
tables; do not restore an old database over new observations. Detailed safeguards,
configuration and per-node disabling are in [telemetry-collection.md](telemetry-collection.md).
