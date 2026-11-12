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
