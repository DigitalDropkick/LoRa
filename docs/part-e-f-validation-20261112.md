# Parts E & F Validation Record (`docs/part-e-f-validation-20261112.md`)

- **Date:** 2026-11-12
- **Branches:** `main` and `feat/meshdeck-web-observatory`
- **Packets Transmitted During Validation:** `0`

## 1. Part E — E1: Gateway-Reported Links from MQTT (1-Hour Live Broker Measurement)
- **Measurement Window:** >1 hour against the live local MQTT broker (`127.0.0.1:1883`, topic `msh/#`).
- **Envelopes Received, Processed, and Dropped:**
  - Received: `50` unique Meshtastic `ServiceEnvelope` messages.
  - Processed: `50` (`mqtt_gateway_dedup` rows: `50`, `17` 10-minute rate-limited directed link buckets across `20` link samples).
  - Dropped: `0` (`dropped_count: 0` on bounded queue `MQTT_ENVELOPE_QUEUE_MAX = 256`).
- **Header Fields Populated by Gateways (observed across 50 live envelopes, >=20 required):**
  - Always populated (`50/50`): `gateway_id`, `channel_id`, `sender` (`packet.from`), `packet_id` (`packet.id`), `hop_start`, `hop_limit`, `rx_snr`, `rx_rssi`, `rx_time`, `relay_node` (low byte on firmware >= 2.6).
  - Conditionally populated: `via_mqtt` (boolean flag when packet traversed MQTT upstream) and `map_report` (only when `decoded.portnum == MAP_REPORT_APP` = `73`, marked `"self-reported via MQTT"`).
  - Message payloads (`decoded.payload` for non-`MAP_REPORT_APP` ports and `encrypted` bytes) are never decrypted, inspected, or stored.
- **Distinct Gateways Observed:** `1` (`gateway_count: 1`).
- **Gateway-Reported Links Recorded:** `6` summarized undirected node-pair links (`6` direct `gateway-report` buckets and `11` resolved 1-hop `gateway-report-relay` buckets), all labeled `"gateway-reported, unverified"` (`verified: false`) and excluded by default (`include_gateway_reports = false`) from `link_summary`, `backbone`, and `critical_nodes`.
- **Duplication vs Measured Station Links:** `3` of the `6` gateway-reported links duplicate links already measured over RF by this station (`duplicates_measured_count: 3`), while `3` are 1-hop relay links not previously present in measured traceroutes.
- **Proxy Forwarding Delay (Before vs After):**
  - Before `E1`: `Radio._start_mqtt_proxy` `on_message` constructed `ToRadio.mqttClientProxyMessage` and called `self.iface._sendToRadio(to_radio)` synchronously (`~0.18 ms` median local callback time).
  - After `E1`: `on_message` performs an in-memory `self._mqtt_env_queue.put_nowait(...)` (`~0.003 ms` = `3 microseconds`) before `_sendToRadio(to_radio)`, while protobuf decoding and SQLite writes execute asynchronously on the background `mqtt-envelope-worker` thread (`~0.18 ms` median callback time; `0.0 ms` added serial forwarding delay).
- **Database Growth Per Day:** `50` deduplicated envelopes + `17` 10-minute link buckets added `~12 KB` over `1.4` hours (`~205 KB/day` at the current broker rate; bounded below `~2 MB/day` under regional broker traffic due to 10-minute per-pair bucketing).

## 2. Part E — E2: Second Listening Post Export & Idempotent Double-Import
- **Real Export from Secondary Scope:** Exported allowlisted JSONL records from secondary radio scope (`11` real RF observations recorded from the secondary radio) using `export-observations` / `scripts/sync-observations.sh` (`11` JSONL lines written, zero message text or unpositioned coordinates).
- **First Import (`import-observations --station solar-post` / `scripts/import-observations.sh`):**
  - `station_scope`: `"station:solar-post"`
  - `imported_observations`: `11`, `imported_links`: `0` (`total_observations`: `11`, `total_links`: `0`).
- **Second Import of the Exact Same File (`import-observations --station solar-post`):**
  - `station_scope`: `"station:solar-post"`
  - `imported_observations`: `0`, `imported_links`: `0` (`total_observations`: `11`, `total_links`: `0` — zero rows changed, confirming strict idempotency).

## 3. Part E — E3: Fleet Neighbor Reports (Last 24h) & Firmware Channel Specification
- **Live 24-Hour NeighborInfo Report Counts for Configured Fleet Nodes:**
  - Base station (`local_node_id`): `3` `neighborinfo` reports received in the last 24 hours.
  - Handheld node (`pinned_node_id`): `1` `neighborinfo` report received in the last 24 hours.
  - Outdoor solar relay node (`hub_node_id`): `0` `neighborinfo` reports received in the last 24 hours (correctly surfaced in `meshdeck advise next` as `"Neighbor Info appears off on DDropkick Solar..."`).
- **Firmware Channel Specification & Source:**
  - Per the official Meshtastic documentation ([Meshtastic Neighbor Info Module Configuration](https://meshtastic.org/docs/configuration/module/neighbor-info/)) and Meshtastic firmware source (`src/modules/NeighborInfoModule.cpp`, `NeighborInfoModule::sendNeighborInfo`), `NeighborInfo` broadcasts (`PortNum.NEIGHBORINFO_APP = 71`) are sent on the **Primary Channel (channel index `0`)** by default (or the first configured channel when the primary channel has no LoRa uplink/downlink), with `want_ack = false`. Because they share channel `0` airtime, firmware enforces a minimum `update_interval` floor (`14400` seconds = 4 hours recommended on fixed infrastructure nodes).

## 4. Part F — F1 to F3: Live Database Command Execution Summary (No Coordinates)
- **F1 (`meshdeck sites add/list/note/status/what-if/remove`):**
  - Executed against the live database snapshot (with all coordinates omitted from this record): added candidate site `ridge-candidate-1` (`height_m: 12.0`, `status: "idea"`), updated note and status, and ran `what-if` (`sites_evaluated: 1`, `measured_unlocked_count: 0`, `gateway_reported_unlocked_count: 0`, `clear_frontier_count: 0`, `critical_bypass_count: 0`), then removed the temporary candidate site.
- **F2 (`meshdeck gaps --suggest`):**
  - Executed against the live survey history (`windows: 1`, `surveys: 1`): `gap_count: 0` (`confirmed_gap_count: 0`, `unconfirmed_gap_count: 0`, `suggestions_count: 0`) because the recorded handheld survey window had 100% direct RF reception with zero `no_reception` stretches or `MQTT only` breadcrumbs.
- **F3 (`meshdeck census --days 30` and `meshdeck nodes note`):**
  - `active_node_count`: `123` nodes active in the last 30 days.
  - `by_evidence_source`: `relayed_rf: 83`, `unknown: 37`, `mqtt_only: 9`, `gateway_reported_unverified: 7`, `direct_rf: 6`, `traceroute: 5`, `neighborinfo: 4`.
  - `well_placed_clients`: `3` client nodes with multiple measured RF links (`!1ba29468` with `3` measured links at median SNR `-10.75 dB`, `!1ba47714` with `3` measured links at median SNR `-16.25 dB`, and `!8f6ce884` with `2` measured links at median SNR `-14.0 dB`).
  - Verified `meshdeck nodes note` stores private local operator notes in `node_notes` and omits them from `export-observations`, CSV, and JSON exports.

## 5. Sweep Target Selection — Live 30-Day LoRa Evidence Split
- **Total historical route tests in live database:** `432` (`27` answered, `405` unanswered; `430` total / `25` answered prior to the 2 supervised D4 handheld traces).
- **Split by whether destination has LoRa reception evidence in the last 30 days (`85` nodes with 30-day LoRa evidence vs `43` nodes with MQTT-only / no 30-day LoRa evidence):**
  - **Destination WITH 30-day LoRa reception evidence:** `27` answered (`25` pre-D4), `222` unanswered (`10.8%` answer rate).
  - **Destination WITHOUT 30-day LoRa reception evidence (MQTT-only):** `0` answered, `183` unanswered (`0.0%` answer rate).
- **Default Sweep Preview Change:** `meshdeck sweep --action preview` now includes only nodes with LoRa reception evidence in the last 30 days by default (excluding MQTT-only nodes and reporting `excluded_count` and `exclusion_reason`), with `--include-mqtt-only` available to restore the old behavior.
