# MeshDeck Radio Transmitters Catalog (`docs/transmitters.md`)

**Policy:** Nothing transmits over the radio unless explicitly requested by the owner in writing or triggered by a direct operator command. Every code path in MeshDeck that can transmit a packet over LoRa is cataloged below with its trigger, rate limit, hop limit, and off switch.

## 1. Direct Operator CLI & Terminal UI Actions

| Transmitter | Code Location | Trigger | Rate Limit / Cooldown | Hop Limit | Off Switch |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Manual message send (`send`) | `cli.py:execute`, `ui.py:send_message`, `radio.py:Radio.call` | Explicit operator CLI (`mesh send`) or TUI `Send` button | Interactive / operator-initiated | Radio channel default | Do not run command |
| Manual delivery probe (`probe`) | `cli.py:execute` (`mesh probe`) | Explicit operator CLI (`mesh probe !node`) | `reserve_trace` (`60s` station trace cooldown) | `--hops` (default `3`, `1..7`) | Do not run command |
| Manual traceroute (`traceroute`) | `cli.py:execute`, `ui.py:run_command`, `radio.py:Radio.call` | Explicit operator CLI (`mesh traceroute`) or TUI `Trace` button | `reserve_trace` (`60s` station trace cooldown); blocked while sweep is running | `--hops` (default `3`, `1..7`) | Do not run command |
| Manual telemetry / position request (`telemetry`, `position_request`) | `cli.py:execute`, `ui.py:run_command`, `radio.py:Radio.call` | Explicit operator CLI or TUI `Telemetry` / `Pos` buttons | Operator-initiated | `--hops` (default `3`, `1..7`) | Do not run command |
| Radio settings / admin changes (`config_set`, `channel_rename`, `owner`, `favorite`, `ignore`, `position_set`, `waypoint`, `reboot`, `shutdown`) | `cli.py:execute`, `ui.py:ask_change`, `radio.py:Radio.call` | Explicit operator CLI with `--yes` (and `--experimental-remote-admin` for remote nodes) or TUI confirm modal | Operator-initiated | Local USB serial (or PKI Admin when explicitly requested) | Preview-only unless `--yes` is passed |

## 2. Operator-Started Scheduled / Queued Jobs

| Transmitter | Code Location | Trigger | Rate Limit / Cooldown | Hop Limit | Off Switch |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Active Traceroute Sweep (`SweepController`, `trace_sweep.py`) | `sweeps.py:SweepController._step`, `trace_sweep.py:run_sweep` | Explicit operator `mesh sweep start` (or TUI Sweep `Start`) | `--interval` (default `90s`, min `60s`), `reserve_trace`, airtime hold (`channelUtilization >= 25%` or `airUtilTx >= 8%`) | `--hops` (default `3`, `1..7`) | `mesh sweep pause` or `mesh sweep cancel` |
| Send-When-Heard Outbound Queue (`C1` / `D2` / `D3`) | `daemon.py:RadioDaemon._swh_worker_loop`, `delivery.py:DeliveryStore.claim_due_queue_item` | Operator queues message via `mesh send-when-heard` or TUI `Queue until heard`, then target node is heard over LoRa | Atomic claim before send; max `3` attempts per item at least `10m` (`600s`) apart; stops on `delivered`; held when sweep is `running` or channel is busy | Radio DM default (`3`) | `mesh queue --cancel ID` |
| Enrolled Passive Telemetry Collector | `telemetry_collection.py:collect_once`, `daemon.py:RadioDaemon._refresh_loop` | Only when a node is explicitly enrolled with `collect_enabled = True` by the operator | Per-node `collect_interval_minutes` (`>= 30m`) with exponential backoff, `60s` trace cooldown, sweep hold, shell hold, and airtime hold | `3` | Disabled by default (`collect_enabled = false` in monitoring policy) |

## 3. Authenticated Inbound Responder & Bridge Paths

| Transmitter | Code Location | Trigger | Rate Limit / Cooldown | Hop Limit | Off Switch |
| :--- | :--- | :--- | :--- | :--- | :--- |
| PKI RF Shell Bridge Reply (`shell_send`) | `shell_bridge.py:ShellBridge._reply`, `daemon.py:RadioDaemon._send_shell_reply` | Inbound PKI-encrypted `!sh` DM from the pinned node matching pinned Curve25519 public key over direct/LoRa RF | `rate_seconds` (default `5s`), `packet_interval` (`>= 8s` between chunks), strict packet ID dedup ledger | Direct / radio DM default | Set `"enabled": false` in `~/.config/meshdeck/shell-bridge.json` |
| Ping / Radio-Check Auto-Responder | `daemon.py:RadioDaemon._handle_ping` | Inbound message matching `ping` or radio-check test phrases (`test`, `radio check`, `copy?`, etc.), with loop guard ignoring `PONG`/`Copy ` and own packet replies | `60s` per-sender cooldown (`RESPONDER_SENDER_COOLDOWN`), `10s` public channel floor (`RESPONDER_PUBLIC_FLOOR`), airtime hold (`channelUtilization >= 25%` or `airUtilTx >= 8%`) | Radio channel/DM default | Set `responder_enabled = false` in `station.toml` |
| Tester Follow-Up Traceroute (`Step 1`) | `daemon.py:RadioDaemon._handle_ping` | Triggered after an RF-received ping/test reply when no traceroute to that sender occurred in the last 6 hours | `6h` (`21600s`) per-sender cooldown (`FOLLOWUP_COOLDOWN`), `reserve_trace` (`60s` station cooldown), airtime hold | `3` | Set `responder_followup_enabled = false` in `station.toml` |
| Tester Round-Trip Summary DM (`B4`) | `daemon.py:RadioDaemon._handle_traceroute_roundtrip_reply` | When a `Tester follow-up` traceroute settles as `responded` over non-MQTT LoRa RF | `6h` (`21600s`) per-sender cooldown in memory & `tester_reports`, airtime hold, DM-only (`to=sender`, never `^all`), `< 200` bytes | Radio DM default | Set `responder_roundtrip_dm_enabled = false` in `station.toml` |
| Direct AI DM / Mention Reply (`_handle_ai_dm`) | `daemon.py:RadioDaemon._handle_ai_dm` | Inbound DM to local/hub node or explicit `@rook` / `@solar` mention | Per-message handler (untouched per owner instruction) | Radio channel/DM default | Operator daemon control |

## 4. Disabled-by-Default Optional Background Probes (`D1`)

| Transmitter | Code Location | Trigger | Rate Limit / Cooldown | Hop Limit | Off Switch |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Opportunistic Awake Probe (`_maybe_opportunistic_probe`) | `daemon.py:RadioDaemon._maybe_opportunistic_probe` | Inbound LoRa packet from non-fleet node with no traceroute in 6h (**DISABLED BY DEFAULT**) | `reserve_trace` (`60s`), `180s` global interval, `6h` per-node cooldown, daily cap `auto_probe_daily_cap` (default `24/day`), sweep hold, airtime hold | `3` | **Off by default** (`auto_probe_enabled = false` in `station.toml`) |
| Automatic NodeInfo Request (`_maybe_auto_nodeinfo`) | `daemon.py:RadioDaemon._maybe_auto_nodeinfo` | Inbound LoRa packet from unnamed node (**DISABLED BY DEFAULT**) | `reserve_trace` (`60s`), `300s` global interval, `12h` per-node cooldown, daily cap `auto_nodeinfo_daily_cap` (default `12/day`), sweep hold, airtime hold | `3` | **Off by default** (`auto_nodeinfo_enabled = false` in `station.toml`) |
