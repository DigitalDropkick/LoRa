# MeshDeck Radio Transmitters Catalog (`docs/transmitters.md`)

**Policy:** Nothing transmits over the radio unless explicitly requested by the owner in writing or triggered by a direct operator command. Every code path in MeshDeck that can transmit a packet over LoRa is cataloged below with its trigger, rate limit, hop limit, and off switch.

## Hold & Cooldown Constants (`sweeps.py`, `diagnostics.py`, `delivery.py`, `daemon.py`)
- `COOLDOWN = 30` (`diagnostics.py`): Station-wide traceroute/probe reservation cooldown (`reserve_trace`, `30s`).
- `MIN_INTERVAL = 60` (`sweeps.py`): Minimum interval between sweep steps (`60s`).
- `CHANNEL_HOLD = 25` (`sweeps.py`): Airtime hold threshold for `channelUtilization >= 25%`.
- `TX_HOLD = 5` (`sweeps.py`): Airtime hold threshold for `airUtilTx >= 5%`.
- `MIN_ATTEMPT_INTERVAL = 600.0` (`delivery.py`): Minimum interval between `send-when-heard` attempts (`600s` = `10m`).
- `RESPONDER_SENDER_COOLDOWN = 60.0` (`daemon.py`): Per-sender ping reply cooldown (`60s`).
- `RESPONDER_PUBLIC_FLOOR = 10.0` (`daemon.py`): Public channel reply floor (`10s`).
- `FOLLOWUP_COOLDOWN = 21600.0` (`daemon.py`): Per-sender tester follow-up trace and round-trip DM cooldown (`21600s` = `6h`).

## 1. Direct Operator CLI & Terminal UI Actions

| Transmitter | Code Location | Trigger | Rate Limit / Cooldown | Hop Limit | Off Switch |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Manual message send (`send`) | `cli.py:execute`, `ui.py:send_message`, `radio.py:Radio.call` | Explicit operator CLI (`meshdeck send`) or TUI `Send` button | Interactive / operator-initiated | Radio channel default | Do not run command |
| Manual delivery probe (`probe`) | `cli.py:execute` (`meshdeck probe`) | Explicit operator CLI (`meshdeck probe !node`) | `reserve_trace` (`30s` station trace cooldown) | `--hops` (default `3`, `1..7`) | Do not run command |
| Manual traceroute (`traceroute`) | `cli.py:execute`, `ui.py:run_command`, `radio.py:Radio.call` | Explicit operator CLI (`meshdeck traceroute`) or TUI `Trace` button | `reserve_trace` (`30s` station trace cooldown); blocked while sweep is running | `--hops` (default `3`, `1..7`) | Do not run command |
| Manual telemetry / position request (`telemetry`, `position_request`) | `cli.py:execute`, `ui.py:run_command`, `radio.py:Radio.call` | Explicit operator CLI or TUI `Telemetry` / `Pos` buttons | Operator-initiated | `--hops` (default `3`, `1..7`) | Do not run command |
| Radio settings / admin changes (`config_set`, `channel_rename`, `owner`, `favorite`, `ignore`, `position_set`, `waypoint`, `reboot`, `shutdown`) | `cli.py:execute`, `ui.py:ask_change`, `radio.py:Radio.call` | Explicit operator CLI with `--yes` (and `--experimental-remote-admin` for remote nodes) or TUI confirm modal | Operator-initiated | Local USB serial (or PKI Admin when explicitly requested) | Preview-only unless `--yes` is passed |

## 2. Operator-Started Scheduled / Queued Jobs

| Transmitter | Code Location | Trigger | Rate Limit / Cooldown | Hop Limit | Off Switch |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Active Traceroute Sweep (`SweepController`, `trace_sweep.py`) | `sweeps.py:SweepController._step`, `trace_sweep.py:run_sweep` | Explicit operator `meshdeck sweep start` (or TUI Sweep `Start`) | `--interval` (min `60s` via `MIN_INTERVAL`), `reserve_trace` (`30s` `COOLDOWN`), airtime hold (`channelUtilization >= 25%` or `airUtilTx >= 5%`) | `--hops` (default `3`, `1..7`) | `meshdeck sweep pause` or `meshdeck sweep cancel` |
| Send-When-Heard Outbound Queue (`C1` / `D2` / `D3`) | `daemon.py:RadioDaemon._swh_worker_loop`, `delivery.py:DeliveryStore.claim_due_queue_item` | Operator queues message via `meshdeck send-when-heard` or TUI `Queue until heard`, then target node is heard over LoRa | Atomic claim before send; max `3` attempts per item at least `10m` (`600s`) apart; stops on `delivered`; held when sweep is `running` or channel is busy (`channelUtilization >= 25%` or `airUtilTx >= 5%`) | Radio DM default (`3`) | `meshdeck queue --cancel ID` |
| Enrolled Passive Telemetry Collector | `telemetry_collection.py:collect_once`, `daemon.py:RadioDaemon._refresh_loop` | Only when a node is explicitly enrolled with `collect_enabled = True` by the operator | Per-node `collect_interval_minutes` (`>= 30m` = `1800s`) with exponential backoff, `reserve_trace` (`30s` cooldown), `60s` sweep cooldown check, sweep hold, shell hold, and airtime hold (`channelUtilization >= 25%` or `airUtilTx >= 5%`) | `3` | Disabled by default (`collect_enabled = false` in monitoring policy) |

## 3. Authenticated Inbound Responder & Bridge Paths

The [terminal-only service](terminal-station.md) sets `MESHDECK_DISABLE_AI=1`
to skip legacy AI dispatch. The separately opted-in [radio chat](radio-chat.md)
uses its own peer and key checks. The responder master switch also suppresses pending
round-trip DMs. The follow-up summary uses the channel of the recorded trace.
The tester report records `replied` only after SDK submission returns a packet ID.
This does not establish delivery.

| Transmitter | Code Location | Trigger | Rate Limit / Cooldown | Hop Limit | Off Switch |
| :--- | :--- | :--- | :--- | :--- | :--- |
| PKI RF Shell Bridge Reply (`shell_send`) | `shell_bridge.py:ShellBridge._reply`, `daemon.py:RadioDaemon._send_shell_reply` | Inbound PKI-encrypted `!sh` DM from the pinned node matching pinned Curve25519 public key over direct/LoRa RF | `rate_seconds` (default `5s`), `packet_interval` (`>= 8s` between chunks), strict packet ID dedup ledger | Direct / radio DM default | Set `"enabled": false` in `~/.config/meshdeck/shell-bridge.json` |
| Private chat DM (`shell_send`) | `radio_chat.py:RadioChat.send` | Verified enrolled peer DM or explicit operator send from the configured agent UID, destination fixed to that peer | 5 seconds between attempts, one reply per request, 180 bytes, sweep and airtime holds | PKI DM default | Set `[radio_chat] enabled = false` in station.toml |
| Local handheld contact (`usb_contact`) | `radio_contact.py:usb_contact`, `radio_contact.py:ContactState.install` | Authorized agent explicitly submits owner-supplied contact with `add-contact --verified` while private chat is paused | At most once per 30 seconds, blocked during sweep, queued sends, pending diagnostics or airtime hold | USB admin on the connected base only, no remote target or RF message | `contact_admin` defaults off. To revoke, disable radio chat and reconcile its active fingerprint before changing policy. |
| Pinned remote LoRa hop limit (`solar_hops`) | `operator_radio.py:solar_hops` via the private daemon socket | Explicit local operator read, or a confirmed single-field edit using a fresh admin session | One read, at most one write per request, no automatic write retry | ADMIN_APP PKI direct to the separately pinned node, hop limit 3 | Disabled without the private operator policy. No RF command parser. |
| Local time repair (`sync_local_clock`) | `operator_radio.py:sync_local_clock` via the private station-owner socket | Explicit confirmed repair using the station system clock | A single local SDK call | Verified USB radio only | No automatic sync or selectable target or timestamp. Requires operator policy. |
| Solar trace | `radio_chat.py:RadioChat.trace` | Exact verified `!solar scan` or agent operator `trace`, fixed Solar target only | 60 seconds, shared trace reservation, sweep and airtime holds | 3 | Set `[radio_chat] enabled = false` in station.toml |
| Ping / Radio-Check Auto-Responder | `daemon.py:RadioDaemon._handle_ping` | Inbound message matching `ping` or radio-check test phrases (`test`, `radio check`, `copy?`, etc.), with loop guard ignoring `PONG`/`Copy ` and own packet replies | `60s` per-sender cooldown (`RESPONDER_SENDER_COOLDOWN`), `10s` public channel floor (`RESPONDER_PUBLIC_FLOOR`), airtime hold (`channelUtilization >= 25%` or `airUtilTx >= 5%`) | Radio channel/DM default | Set `responder_enabled = false` in `station.toml` |
| Tester Follow-Up Traceroute (`Step 1`) | `daemon.py:RadioDaemon._handle_ping` | Triggered after an RF-received ping/test reply when no traceroute to that sender occurred in the last 6 hours | `6h` (`21600s`) per-sender cooldown (`FOLLOWUP_COOLDOWN`), `reserve_trace` (`30s` station cooldown), airtime hold (`channelUtilization >= 25%` or `airUtilTx >= 5%`) | `3` | Set `responder_followup_enabled = false` in `station.toml` |
| Tester Round-Trip Summary DM (`B4`) | `daemon.py:RadioDaemon._handle_traceroute_roundtrip_reply` | When a `Tester follow-up` traceroute settles as `responded` over non-MQTT LoRa RF | `6h` (`21600s`) per-sender cooldown (`FOLLOWUP_COOLDOWN`) in memory & `tester_reports`, airtime hold (`channelUtilization >= 25%` or `airUtilTx >= 5%`), DM-only (`to=sender`, never `^all`), `< 200` bytes | Radio DM default | Set `responder_roundtrip_dm_enabled = false` in `station.toml` |
| Direct AI DM / Mention Reply (`_handle_ai_dm`) | `daemon.py:RadioDaemon._handle_ai_dm` | Inbound DM to local/hub node or explicit `@rook` / `@solar` mention | Per-message handler (untouched per owner instruction) | Radio channel/DM default | Operator daemon control |

## 4. Disabled-by-Default Optional Background Probes (`D1`)

| Transmitter | Code Location | Trigger | Rate Limit / Cooldown | Hop Limit | Off Switch |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Opportunistic Awake Probe (`_maybe_opportunistic_probe`) | `daemon.py:RadioDaemon._maybe_opportunistic_probe` | Inbound LoRa packet from non-fleet node with no traceroute in 6h (**DISABLED BY DEFAULT**) | `reserve_trace` (`30s` station cooldown), `180s` global interval, `6h` per-node cooldown, daily cap `auto_probe_daily_cap` (default `24/day`), sweep hold, airtime hold (`channelUtilization >= 25%` or `airUtilTx >= 5%`) | `3` | **Off by default** (`auto_probe_enabled = false` in `station.toml`) |
| Automatic NodeInfo Request (`_maybe_opportunistic_probe`) | `daemon.py:RadioDaemon._maybe_opportunistic_probe` | Inbound LoRa packet from unnamed node (**DISABLED BY DEFAULT**) | `reserve_trace` (`30s` station cooldown), `300s` global interval, `12h` per-node cooldown, daily cap `auto_nodeinfo_daily_cap` (default `12/day`), sweep hold, airtime hold (`channelUtilization >= 25%` or `airUtilTx >= 5%`) | `3` | **Off by default** (`auto_nodeinfo_enabled = false` in `station.toml`) |

## Station profile controls

The optional device-restricted web controls in web_controls.py require explicit operator
review and confirmation. Tickets expire after 60 seconds, are single use and have a
two-second apply floor. Rook node information, position and telemetry requests use
the manual radio path above. Rook traces use the manual trace cooldown. A Solar
profile trace previews exactly one eligible target, then uses the paced sweep path
with the selected 1–7 hop budget. The operator can cancel a sweep from Controls.
Other radio actions use the existing daemon paths and limits listed above.
Omit control devices to disable the panel. Opening a profile, asking Kestrel,
recording GPS and reviewing a request never start a transmission.

## Meshtastic Desktop direct control

An authorized operator explicitly selects Control Rook or Control Solar, confirms
the handoff and connects the isolated app to Network → 127.0.0.1 port 4403.
The optional broker in `native.py` passes only that verified radio to the app.
The selected SDK worker suspends normal packet processing. The other worker stays
on duty. A running sweep on the selected radio blocks handoff.

Desktop can send messages, issue admin requests and change radio configuration.
Its own protocol behavior, rate settings and hop limits apply. MeshDeck's review
dialogs and sweep pacing do not govern native actions. Desktop uses a temporary
profile. While connected, a bounded local writer saves supported text,
routing acknowledgments and received telemetry under the selected scope.
The writer never invokes responders, shell commands or the transmit queue.
It skips reserved shell traffic, unrelated DMs, opaque packets and configuration.
Submission does not guarantee delivery. A full buffer, interrupted transport
or failed storage can leave gaps. Avoid
changing transport, identity or power settings if automatic reconnection matters.

Disconnect, close Desktop or choose Back to MeshDeck to release the worker.
The daemon starts a fresh connection. Lost display connections and the 30-minute
session limit also release control. Stop meshdeck-native-display.socket and its
active instances to disable direct access. The separate shared view has no
upstream radio connection.
