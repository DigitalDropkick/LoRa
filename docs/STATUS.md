# MeshDeck Feature & Validation Status (`docs/STATUS.md`)

| Feature Area | Implemented | Covered by Tests | Validated Live on Box (Date) |
| :--- | :--- | :--- | :--- |
| [Scoped station operator](station-operator.md) | Yes | Peer, policy, PKI, readback, release and rollback tests | Gateway, release switch and both limits verified 2026-12-17 |
| Core CLI & Textual TUI (`send`, `listen`, `history`, `nodes`, `channels`, `config`, `profiles`, `map`) | Yes | Yes | 2026-11-06 |
| Daemon + Socket IPC Fanout & Watchdog Reconnect (`daemon.py`, `connection.py`) | Yes | Yes | 2026-11-06 |
| PKI-Authenticated RF Shell Bridge (`!sh`, `bwrap` sandbox, `.vitals`/`.mesh`/`.reach`/`.frontier`/`.relays`/`.next`/`.path`) | Yes | Yes | 2026-11-12 |
| Responder Pacing, Tester Reports (`meshdeck testers`), Follow-Up Trace & Round-Trip Summary DM (`B2`, `B4`, `D4`) | Yes | Yes | 2026-11-12 |
| Relay-Byte Resolution (`resolve_relay`), Directed Link Graph (`meshdeck links`), Backbone & Critical Nodes (`Steps 2–3`, `E3`) | Yes | Yes | 2026-11-11 |
| Confirmed Reach by Sector/Hops (`meshdeck reach`), Frontier (`meshdeck frontier`), Lopsided Paths & Hop Advisor (`Steps 5, 9`) | Yes | Yes | 2026-11-11 |
| Actionable Do-Next Advisor (`meshdeck advise next`, `NeighborInfo` 24h fleet check `B3`, `E3`) | Yes | Yes | 2026-11-12 |
| Enrolled DM Delivery Probes (`meshdeck probe`) & Atomic Send-When-Heard Queue (`meshdeck send-when-heard`, `meshdeck queue`, `C1`, `D2`, `D3`, `D4`) | Yes | Yes | 2026-11-12 |
| 24-Hour Utilization & Probe Strip (`meshdeck hours`, `C2`) and 7-Day Digest & Alert Transitions (`meshdeck digest`, `B6`) | Yes | Yes | 2026-11-11 |
| GPS Drive-Test Surveys (`meshdeck survey`, `!sh survey start/finish`, `Step 7`, `B5`, `D4`) | Yes | Yes | 2026-11-12 |
| Offline 1-Arc-Second SRTM Terrain LOS (`meshdeck los`), Site Evaluation (`meshdeck site`), Calibration, Derived Heights & SNR Fit (`Step 8`, `A2–A4`, `C3–C4`) | Yes | Yes | 2026-11-11 |
|Bounded Grid Repeater Site Search (`meshdeck site-search`, `C5`) | Yes | Yes | 2026-11-11 |
| Multi-Station JSONL Export/Import (`export-observations`, `import-observations`, `scripts/sync-observations.sh`, `meshdeck stations`, `C6`, `E2`) | Yes | Yes | 2026-11-12 (local scope export/import; remote second-host SSH sync not yet deployed) |
| Passive MQTT `ServiceEnvelope` Gateway-Reported Links (`meshdeck gateways`, `--include-gateway-reports`, `E1`) | Yes | Yes | 2026-11-12 |
| Candidate Repeater Site Log & What-If Simulator (`meshdeck sites`, `F1`) | Yes | Yes | 2026-11-12 |
| Survey Coverage Gap Finder & Repeater Suggestions (`meshdeck gaps`, `F2`) | Yes | Yes | 2026-11-12 |
| 30-Day Mesh Census & Private Local Node Notes (`meshdeck census`, `meshdeck nodes note`, `F3`) | Yes | Yes | 2026-11-12 |
| Durable Closest-Out Traceroute Sweeps with 30-Day LoRa Evidence Filter (`meshdeck sweep`) | Yes | Yes | 2026-11-12 |
| Passive Solar/Node Telemetry Monitoring & Enrolled Telemetry Collection (`meshdeck monitor`) | Yes | Yes | 2026-11-06 |
| Tailscale-Served Read-Only Web Observatory & Offline PMTiles Basemaps (`feat/meshdeck-web-observatory`) | Yes | Yes | 2026-11-12 |
| TCP Radio Transport (`--host`) | Yes | | |
| Bluetooth LE Radio Transport (`--ble`) | Yes | | |
