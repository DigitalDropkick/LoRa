# MeshDeck Follow-Up Build Plan (Parts D, E & F) — 2026-11-12

Reviewed state: `main` at `ad43975` and `feat/meshdeck-web-observatory` at `79d0ee3`.

## Core Rule
- **Nothing transmits unless the owner asked for it in writing.** Do not add any behaviour that sends a packet on its own, on any trigger, however useful it seems. Every transmitter must be listed in `docs/transmitters.md` with its trigger, rate limit, hop limit, and off switch.

## Part D: Fixes (Batch 1)
- **D1. Two unrequested automatic transmitters (`fix/d1-disable-unrequested-transmitters`):**
  - Disable `_maybe_opportunistic_probe` and the automatic `request_nodeinfo` name resolver in `daemon.py` by default behind `station.toml` switches: `auto_probe_enabled = false` and `auto_nodeinfo_enabled = false`.
  - When enabled, each must use hop limit `3`, go through the same cooldown path as manual traces (`reserve_trace`), respect the airtime hold, and stop at a daily cap from config: default `24` probes and `12` name requests per day.
  - Document every transmitter in the codebase in `docs/transmitters.md`.
- **D2. Send-when-heard atomic claim & single worker queue (`fix/d2-send-when-heard-atomic-claim`):**
  - Claim before sending in one atomic SQLite transaction that sets `last_attempt` and increments `attempts` only if the row is still due, proceeding only when a row was changed. Send after the claim; if send raises, record failure against that attempt and do not un-claim.
  - Replace thread-per-packet with one worker thread and a queue of events/senders, checking an in-memory set of targets with queued messages first.
  - Move `reconcile_delivery_probes` and `expire_outbound_queue` out of the per-packet path to the periodic maintenance path.
  - Cache `_own_fleet_ids` and reload only when `station.toml` changes.
- **D3. Paused sweep & explicit queue hold reasons (`fix/d3-queue-hold-reasons`):**
  - Hold `send-when-heard` only while a sweep is `running` (not `paused`).
  - Record hold reason on the queue row and show in `mesh queue` and web queue counts: `waiting: sweep running`, `waiting: channel busy`, `waiting: not heard yet`.
- **D4. Supervised live runs:**
  - With the owner present, run and record packet counts for: (1) a tester round-trip reply (`B4`), (2) each handheld command including `!sh survey start` and `!sh survey finish` (`B5`), and (3) one `send-when-heard` message to the owner's handheld (`C1`).

## Part E: Evidence Sources (Batch 2 — Zero Transmissions)
- **E1. Gateway-reported links from MQTT (`feat/e1-gateway-reported-links`):**
  - Non-blocking bounded queue in `radio.py` `on_message` read by one worker thread (drop and count on overflow).
  - Decode Meshtastic `ServiceEnvelope` header fields only (gateway ID, sender, hop start, hop limit, rx SNR/RSSI, rx time, relay byte, via-MQTT flag, packet ID, plus opt-in `MAP_REPORT_APP` role/firmware/position marked `self-reported via MQTT`). Never decrypt or store message payloads.
  - Record direct gateway links (`hop_start == hop_limit` and not `via_mqtt`) as `gateway-report` and resolved 1-hop relay links as `gateway-report-relay`, deduplicated by `(gateway, packet_id)` and rate-limited to 1 row per directed pair per 10 minutes with rollup count/median SNR/last seen.
  - Label `"gateway-reported, unverified"` everywhere; `include_gateway_reports=False` by default in `link_summary`, `backbone`, and `critical_nodes`; add toggle on Web map and `mesh links`; add `mesh gateways`.
- **E2. Second listening post in operation (`feat/e2-second-station-sync`):**
  - `scripts/sync-observations.sh` (export since last sync to dated spool file) and `scripts/import-observations.sh` (import from inbox and move to archive) + disabled-by-default hourly systemd timers + `mesh stations` + `docs/second-station.md`.
- **E3. Neighbor reports from owner's radios (`feat/e3-neighbor-reports`):**
  - `docs/neighbor-info.md`, `Do next` line when a fleet node from `station.toml` has sent no neighbor report in 24 hours (`"Neighbor Info appears off on NAME"`), and link counts by source in `mesh links`.

## Part F: Planning Tools (Batch 3 — Zero Transmissions)
- **F1. Site log and what-if (`feat/f1-site-log-what-if`):**
  - `sites` table (`name, position, height_m, status, notes, created, updated`, statuses: `idea, to visit, tested, permission asked, installed, rejected`), `mesh sites add/list/note/status/remove`, `mesh site-search --save N`, `mesh sites what-if NAME [NAME ...]`, and read-only Web `Sites` layer.
- **F2. Gap finder (`feat/f2-gap-finder`):**
  - `coverage_gaps()` clustering `no_reception` stretches and MQTT-only breadcrumbs across surveys (`>=2` surveys or crossed twice = confirmed gap; 1 crossing = `"seen once, unconfirmed"`), `mesh gaps [--suggest] [--save]`, and Web gap shading on Survey layer.
- **F3. Mesh census (`feat/f3-mesh-census`):**
  - `census()` over 30-day nodes (by role, firmware, hardware, and evidence source), well-placed client list, outdated fleet firmware flag, `mesh census`, `GET /api/census`, Web Census card, and private local node notes (`mesh nodes note NODE 'text'`).
