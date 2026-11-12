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


## D4 Supervised Live Run Record (2026-11-12)
- **Handheld Node:** `!bd63d91c` (`DD Mobile 1`, RAK WisMesh Pocket v2)
- **Base Station:** `!cba00f77` (`DD Rook Radio`, Heltec T114)
- **1. C1 / D2 Send-When-Heard Live Run:**
  - Queue item `593f4163acf3` claimed atomically in **1 single send** (outbound DM packet `#729842222`, probe `swh-593f4163acf3-1`).
  - Settled as `delivered` (destination ACK from `ack_sender: "!bd63d91c"`, `rtt_seconds: 3.313s`, 0 hops `ack_hop_start: 2, ack_hop_limit: 2`, `ack_snr: +6.75 dB`, `ack_rssi: -72.0 dBm`, `relay_evidence: resolved (!bd63d91c)`).
- **2. B4 Tester Follow-Up & Round-Trip Summary DM Live Run:**
  - Inbound pure-LoRa `ping` (`packet_id: 3583192438`, `snr: +7.25 dB`, `rssi: -65.0 dBm`, `tester_reports` ident `9adcc3e5bfeb409daf1eda5b2eafc51b`) answered by `PONG!` (`packet_id: 1838302769`, `acknowledged`).
  - Fixed double `reserve_trace` in `daemon.py:_handle_ping` (where `_handle_ping` called `reserve_trace` prior to `Session.call("traceroute")` which also calls `reserve_trace`).
  - `Tester follow-up` traceroute (`packet_id: 1007620656`, `diagnostic_id: fee0115096d04d0b822897369a2d474a`) settled as `responded` (`packet_id: 2901411572`, 1 hop out at `+6.5 dB` SNR, 1 hop back at `+6.0 dB` SNR / `-67 dBm` RSSI), automatically triggering the `B4` round-trip summary DM (`packet_id: 350112305`, `acknowledged`, `roundtrip_outcome: "roundtrip_replied"`).
- **3. B5 Handheld Commands & Survey Start/Finish Live Run:**
  - All 7 PKI-authenticated LoRa commands from `!bd63d91c` accepted, executed, and replied (`accepted: 7, done: 7, rejected: 0`):
    1. `!sh .reach` (`packet: 2083000404`, `request: e85e8f65`, `state: done`)
    2. `!sh .frontier` (`packet: 2772306585`, `request: 7b1e1938`, `state: done`)
    3. `!sh .relays` (`packet: 473996662`, `request: dec719c1`, `state: done`)
    4. `!sh .next` (`packet: 683748122`, `request: 461e552e`, `state: done`)
    5. `!sh .path !b4cb0e30` (`packet: 1026890685`, `request: 7f9c14ee`, `state: done`)
    6. `!sh survey start D4-Live-Check` (`packet: 1209667272`, `request: a8787780`, `state: done`, opened window `7c748c24626d436197d2d07771d418ce`)
    7. `!sh survey finish` (`packet: 2312112501`, `request: efe64568`, `state: done`, closed window `7c748c24626d436197d2d07771d418ce`)
- **Total Packets Transmitted by Station During D4 Live Run:** `12` packets (`1` send-when-heard DM `#729842222`, `2` PONG replies `#1781273135` & `#1838302769`, `1` Tester follow-up traceroute `#1007620656`, `1` B4 round-trip summary DM `#350112305`, and `7` single-chunk PKI shell replies).
