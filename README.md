# LoRa · MeshDeck

Digital Dropkick's DD02 Meshtastic terminal client. An interactive interface and
scriptable commands share the same radio adapter. Python 3.11+; Linux is the
initial validation target. This is an independent companion, not an official
Meshtastic app.

For authenticated, literal shell commands over radio DMs, see the
[direct shell bridge guide](docs/shell-bridge.md),
[firmware security audit](docs/shell-bridge-security.md), and
[validation record](docs/shell-bridge-validation.md). Execution defaults to disabled
until explicit sender enrollment and a working isolation boundary are verified.
The bridge also supports [named local shell/Python scripts](docs/shell-bridge.md#add-your-own-scripts-and-run-words):
manage them with `meshdeck scripts`, then send `!sh run NAME [arguments]` from the
standard Meshtastic app or radio. Script edits take effect without a restart.
The [Shell cockpit and telemetry guide](docs/shell-cockpit.md) covers tab **7**,
local sandbox previews, safe host snapshots, and starter words such as `!sh .vitals`.

## Start

For a standalone Linux USB station, see the [terminal installer and
acceptance checks](docs/terminal-station.md). Run `mesh` to attach and
`mesh health` to check collection and responder status without radio traffic.

On **the station host**, use the existing 24/7 daemon socket:

```sh
meshdeck --socket "$HOME/.local/state/meshdeck/meshdeck.sock" ui
```

Passive solar monitoring, local alerts, critical-node readiness and field-test records
are documented in [Network intelligence](docs/network-intelligence.md).

Press **7** for Shell and **8** for Network diagnostics. See the
[the station host release record](docs/ser3d-release-20261106.md) for deployment and rollback.


The first tested copy is installed on **Frankenstein**, beside its USB radio.
From the development computer, open it with:

```bash
./scripts/frankenstein.sh
# Equivalent, from any directory with the saved frank SSH alias:
ssh -t frank 'meshdeck --profile Frankenstein'
```

See the [hardware validation and installation record](docs/validation.md) for
tested behavior, the temporary USB permission, and rollback instructions.

For a fresh development checkout:

```bash
uv sync --locked --extra dev
uv run --frozen meshdeck --demo
```

Demo mode uses simulated nodes and traffic. Run without `--demo` for the offline
connection screen. The app does not choose a radio or transmit a greeting automatically.

```bash
uv run --frozen meshdeck devices
uv run --frozen meshdeck --serial /dev/ttyACM0
```

Prefer the device's `/dev/serial/by-id/…` path on Linux. Close other clients that
have the radio open. USB-C describes the cable; the operating system still needs
to expose a serial endpoint. Do not run the client as root to bypass permissions.

Connection options go **before** the command:

```bash
meshdeck --serial /dev/ttyACM0 profiles --save Frankenstein
meshdeck --profile Frankenstein
meshdeck --host meshtastic.local --tcp-port 4403
meshdeck --ble 'RADIO_ADDRESS_OR_NAME'
```

Use `uv run --frozen meshdeck` instead of `meshdeck` unless the virtual environment
is activated. TCP/Bluetooth adapters are implemented; their physical transports
need separate testing. Bluetooth pairing is handled by the operating system.

## Current workflows

| Workflow | Terminal interface | Commands |
| --- | --- | --- |
| Channel chat, DMs, replies, local history | Messages | `send`, `listen`, `history` |
| Nodes, battery, signal, position, favorites | Nodes | `nodes`, `favorite`, `ignore` |
| Authenticated RF shell, scripts, telemetry, local previews | Shell (7) | `scripts`; RF `!sh .vitals`, `!sh run NAME` |
| Channel metadata and rename | Channels | `channels`, `channels rename` |
| Offline position plot | Positions | `map`, `map --geojson` |
| Telemetry, traceroute, position requests | Nodes → Activity | `telemetry`, `traceroute`, `position-request` |
| Radio and module settings | Settings, with preview | `config show/fields/set/export` |
| Display names, reboot, shutdown | Device | `owner`, `reboot`, `shutdown` |
| Fixed position and waypoint broadcast | CLI | `position-set`, `waypoint` |
| Connection profiles | Launch with `--profile` | `profiles` |

### Rook and Solar live history

On 705lite, `mesh` or `mesh live` opens the passive viewer. Elsewhere use
`meshdeck live` on a station with both IDs configured in station.toml.
The existing daemon owns USB and BLE and writes both feeds even after you quit.
The viewer opens history.sqlite3 read-only and refreshes every five seconds.
No radio or web connection is required for history. **C** opens the regular
terminal via the daemon socket. **L** in the controls opens history again.

The cards count incoming observations per station, including non-RF observations.
Bars compare twelve equal periods on one common scale. Last shows the most recent
observation age. Online requires a connected heartbeat within two minutes.
Freezing holds the history window while link status and last reception stay live.

Choose **1** packet metadata, **2** RF nodes, **3** traces or **4** sweep jobs.
Filter by receiver or cycle the window through one hour, one day and one week.
RF comparison excludes MQTT and uncertain reception. Shared means the same node
was received on both radios in the window. Each receiver keeps its own history.
Pages contain up to 100 records per radio (four for sweeps). **[** and **]**
page through a fixed window. **Live** returns to the latest data. **Q** quits.

### Terminal shortcuts

Use the numbered bar or press **0** Home, **1** Messages, **2** Nodes,
**3** Channels, **4** Map, **5** Settings, **6** Device, **7** Shell,
**8** Network or **9** Activity. At 50×20 the bar wraps into two rows.
Scroll wide tables horizontally or expand a Network panel with **F10**.
**Esc** restores the panel or leaves a text field. **?** or **F1** opens Help.

- **Tab** and **Shift+Tab** move focus. In Nodes and Settings, **/** opens
  the filter. Press **Esc** to return to the rows with the filter applied.
- In Nodes, arrows show details. **Enter** or **m** opens a DM. **t**, **p**
  and **r** request telemetry, position and a trace. **f** reviews a favorite.
- In Messages, **m** focuses the composer and **r** replies to the latest
  incoming packet. **Enter** sends. Drafts, reply IDs and sent history stay
  in memory per radio and conversation for this run. A missing recipient
  leaves the selector blank. Choose the peer again to retrieve the draft.
- Home opens the Network sweep controls. Preview applies the current filters.
  Starting or resuming a sweep sends radio traffic after confirmation.
  Sweeps and automatic delivery of queued messages need a running daemon.
- **Ctrl+R** refreshes, **Ctrl+D** disconnects and **Ctrl+Q** quits.
  Click the MeshDeck name or press **Ctrl+P** for the command menu.

```bash
meshdeck --profile Frankenstein --json info
meshdeck --profile Frankenstein nodes --search relay
meshdeck --profile Frankenstein send 'Hello mesh' --channel 0
meshdeck --profile Frankenstein send 'Direct message' --to '!12345678'
meshdeck --profile Frankenstein send 'Reply' --to '!12345678' --reply 12345
meshdeck --profile Frankenstein listen
meshdeck history --scope 'radio:!12345678' --peer '!87654321'
meshdeck --profile Frankenstein telemetry '!87654321'
meshdeck --profile Frankenstein traceroute '!87654321' --wait 60
meshdeck --profile Frankenstein config fields --search lora
meshdeck --profile Frankenstein config set lora.hop_limit 3
meshdeck --profile Frankenstein config set lora.hop_limit 3 --yes
```

`config set` previews by default. `--yes` explicitly applies a change. Other
radio changes also require `--yes`, or a confirmation dialog in the UI. Changing
settings can disconnect or reboot a radio. Writes are reported as submitted;
reconnect and read the radio to verify them. Cached edits are not readback proof.

`send` waits up to 15 seconds for an acknowledgment; `--wait 0` returns as soon as
the SDK queues the packet. An acknowledgment is not a read receipt. A timeout
means unconfirmed, not definitely failed. Commands never resend automatically.
Text is limited to 233 **UTF-8 bytes**, including emoji and accented characters.
Use `send --stdin` to keep message text out of shell history. The send result
does not echo the message body.

Exit codes: `0` command completed (inspect its status), `2` error, `3` send
unconfirmed, `4` negative acknowledgment, `130` interrupted. `--json listen`
streams one JSON object per line; other JSON commands output one value.

## Network diagnostics

Press **8** for the Network view: evidence-aware node visibility, correlated
traceroutes, forward/return diagrams, per-hop SNR, and labeled comparison sessions.
Activity stays available separately. See [diagnostics usage and interpretation](docs/network-diagnostics.md)
and the [the station host staging and validation record](docs/network-diagnostics-validation.md).
The upgrade requires an approved daemon restart to enable new tracing through
the daemon; offline review is available with `meshdeck diagnostics --scope RADIO_SCOPE`.

## Local data and privacy

Messages and connection profiles are stored in `~/.local/share/meshdeck/` on
Linux, or the platform's user data directory. Use `--data-dir PATH` to override.
History belongs to the radio node ID, keeping demo and real radios separate.
Only messages observed while MeshDeck is connected are available; it cannot
recover a phone app's existing message database.

History is a private-permission SQLite file, **not encrypted at rest**. Protect
the user account and disk. Conversation bodies and positions are private data.
Do not commit the data directory or paste live transcripts into issue reports.
Admin payloads, keys, passwords, and raw radio debug output are never forwarded
to the UI or stored. `config export` creates a redacted reference file with
private permissions; it is **not** a backup that can restore keys or channels.
Existing export files are never overwritten.

## Development and scope

```bash
./scripts/validate.sh
```

This runs lint, formatting checks, tests, and the wheel build. `uv.lock` pins
development dependencies; `requirements.lock.txt` is the hashed runtime export
for machines using pip. No runtime cloud API or AI provider is required.

See [architecture and next steps](docs/architecture.md) for module boundaries,
known gaps, and the distinction between simulated and physical-radio evidence.
An owner-approved release process should decide when to update the pinned SDK.

MeshDeck does not implement channel creation/deletion or secret sharing, full
configuration restore, firmware flashing, store-and-forward history retrieval,
or file transfers. Daemon mode includes watchdog reconnect, read-only offline
traceroute/link/reach/terrain/site/gap/census analysis (`links`, `path`, `reach`,
`frontier`, `testers`, `advise`, `los`, `site`, `site-search`, `sites`, `gaps`,
`census`, `digest`, `hours`, `gateways`, `stations`, `export-observations`,
`import-observations`), enrolled DM delivery probes (`probe`), atomic
`send-when-heard` queuing (`send-when-heard`, `queue`), and closest-out sweeps
(`sweep`). Those are follow-on features; this is not complete
mobile-app parity. The official [Meshtastic Python API](https://python.meshtastic.org/)
and [CLI guide](https://meshtastic.org/docs/software/python/cli/) describe the
underlying protocol operations.

Rollback: quit MeshDeck to release the radio. The client installs into its own
environment, creates no service, and does not change the host's agent setup.
Keep the history directory if you want to retain conversations. Changes you
deliberately applied to the radio require restoring their previous values on
that radio; removing the client does not undo them.

Network panels, durable sweeps, telemetry history and extension points: [Observatory guide](docs/observatory.md).

### Unified station

Open **Station** or press Ctrl/Cmd-K to find a node. Select its profile for
retained observations, advertised neighbors, trace outcomes, tester reports,
delivery and message metadata, telemetry and operator actions. In the terminal
live view press **n** on a node. Use **Receivers**, **Packets** and **Briefing**
for reception comparisons, playback and local watchlist alerts. The browser
must stay open for alerts. Map planning estimates cannot establish an RF link.

The observatory defaults to read-only. The explicitly configured operator panel
uses the existing device allowlist, same-origin review and confirmation. The
separate station workspace holds annotations, map bookmarks and optional GPS
tracks. Only save survey tracks you want shared with station operators.
Kestrel sends the typed question and selected numeric evidence to the configured
agent provider on demand. Avoid private information in prompts. The worker
cannot operate radios. Owner questions require a separate worker user.

Use `meshdeck-history PATH --node '!12345678' --hours 0 --page 0` against
history.sqlite3 for JSON. Zero hours includes all retained history. Pages
contain 100 records per category. Comparison and playback sample the latest
25,000 observations. Matched receptions use sender, packet number, kind,
channel and time proximity. Matches are indicative, not proof of propagation.
See [station deployment](docs/station.md) for optional workers and rollback.

### Field coverage and Pocket relay

Open **Station → Field** or press **F** in the live terminal. The report opens
on all retained history. Tap a candidate to see the individual receptions and
select **Locate reception** for the mobile GPS fix. Select **Coverage map**
to filter by radio link, sender or path. The precise location switch controls
rounding. Survey positions describe the mobile receiver, never a remote sender.
The map refreshes every minute while visible. The Field report has a refresh
button. Older cells fade with a 30-day half-life and larger markers indicate
more observations. A timeout records a test outcome, not a permanent dead zone.

The optional relay in tools/field uses a separately pinned DD Pocket reader
(history_pull, history_store, home_signals, pocket_sync and pocket_records)
in its private writer directory. Configure settings.json outside the repository
with an existing strictly host-checked phone SSH argument list under ssh, the
expected device and user, and station SSH destination. Seed history/ from a
verified same-installation journal with a contiguous cursor. Install receive.py
and the two pocket_* reader dependencies beside the station's private launcher
under ~/.local/share/meshdeck-field, with an incoming subdirectory. The launcher
must set PYTHONPATH to the reader and MeshDeck packages and pass the requested
state, publish or held action. The user timer on the relay runs after five
minutes of inactivity. Disable meshdeck-pocket-relay.timer to pause checks.
Only one publisher should manage the Pocket index. New snapshots must preserve
previous record signatures. The station keeps the previous index and verifies
idempotent RF receipts. Only completed surveys with a uniquely matched packet
sequence and a qualified receiver fix enter the main RF history.

Run tools/field/check-sync.py with MeshDeck src and the reader directory on
PYTHONPATH for an isolated journal growth, corruption and retry exercise.
No phone or radio is contacted by that test.

### Antenna Lab and Time machine

Open either report from the overview. Choose two local end times and equal
windows (1–720 hours), then Compare. Windows exclude their end instant.
Latest resets to adjacent windows. Hardware journal entries use the A end
time and live in the operator workspace. Select an entry to center a comparison
on a change after the second window has elapsed. The terminal A shortcut
compares the last 24 hours with the preceding 24. Tab to ask Kestrel.

Signal gaps use the first reception per fixed receiver per candidate packet.
Positive favors Solar. Compare direct pairs for hardware evaluation. The
change metric subtracts each sender's earlier median gap from its later
median gap, then takes the median across shared senders. Relay paths, traffic
and uptime can all confound raw signal differences. Geographic bands use
reported positions within the window, not surveyed antenna heights.
An active hour means at least one RF observation in that UTC clock hour.

Time machine compares observed senders, path types, Solar telemetry and
Pocket survey points. Only window positions are plotted. Missing measurements
cannot establish an outage. Each window uses at most 25,000 records per
receiver. The display samples up to 1,500 GPS fixes and shows up to 1,500
recent located Pocket receptions per window. Kestrel receives the typed
question plus aggregate statistics, including up to 150 B signal bands.
The automatic comparison summary excludes journal notes, coordinates,
node identifiers and packet contents. Radio transmissions are never needed.

### Planning on retained evidence

Open **Planning** on the dashboard. Select **Resilience** to simulate losing
one or more nodes or MQTT. The terminal shortcut **P** offers a seven-day
summary with 1 for Rook, 2 for Solar, 3 for MQTT and 0 to reset. No scenario
changes a radio. Only direct receptions and verified trace returns count as
complete RF paths. The round-trip table checks both directions separately
from inbound reach. Results describe observed dependencies, not guaranteed
future routing. Windows include up to 25,000 observations and 500 traces
per base, plus the Field report's bounded survey history.

**Repeater sites** evaluates a pin or a 5 × 5 grid over a rectangle up to
one degree across. Enable precise locations first for finer planning. The
model uses the latest in-window node positions, assumed heights and a
one-way free-space budget with combined gain and cable losses. A passing
target needs 60% first Fresnel clearance and 10 dB spare link budget.
The height column estimates terrain clearance only. Local elevation tiles
are required. The shortlist favors a base link, then weights bases 10,
peers with fewer than two observed RF receivers 4, survey targets 3 and
other nodes 1. It considers at most 24 peers including bases, and the first
12 assignment cells. A modeled link requires on-site validation.

**Assignments** prioritizes GPS cells with timeouts, one-way evidence
and incomplete sampling. Record a visit from a recommendation or a
candidate site. Planned, In progress and Done are manual operator states
in the private workspace. Open Field survey to record a track separately.
No background location collection or radio requests start from planning.

### Terminal navigation and the optional native desktop

Press G or Ctrl+G for a scrollable menu in either terminal screen.
Use arrows and Enter to choose a page, Tab or Shift+Tab to focus a field,
and arrows or Page Up / Page Down to scroll it. Escape leaves an input.
Select Scroll selected row details for long Live records. The original
number keys and Ctrl+P command palette are still available.

The optional Meshtastic Desktop button appears on Overview for control
devices when the isolated display is running. Only one browser can control
this shared desktop at a time. Use Back to MeshDeck to release the display.

**Shared view** keeps both collectors running. Inside the native app
choose Network, port 4403, with 127.0.0.1 for Rook
or 127.0.0.2 for Solar. These addresses exist inside the private display
namespace. Each mirror reads its own receiver's latest archived node list
and available device metrics. Coordinates are rounded to 0.01 degrees.
Reconnect to refresh the native cache if necessary. No channel keys,
chat contents, or radio configuration are exported. The native app may
display simulated defaults and accept local edits. Its writes cannot reach
a physical radio. Use Radio controls for supported real operations.
Use **New message · Rook** to open MeshDeck's reviewed composer.

**Control Rook** and **Control Solar** open temporary private sessions.
Native sends and configuration changes affect the selected radio. For
either radio, add 127.0.0.1 on port 4403 under Network within three minutes.
A running sweep on that radio blocks the handoff. Once connected, the other
collector keeps running. MeshDeck records radio-decoded text for this
station and its channels, submitted messages and incoming telemetry in the
selected radio's local history. Desktop's own profile remains temporary.
Ordinary passive Solar collection still omits chat bodies. To start a DM, select a recipient
under Nodes and look for Direct Message in Actions. Some nodes lack an
eligible messaging path.

Back to MeshDeck, closing Desktop, disconnecting or reaching the 30-minute
limit releases control. Check collector status afterward. Changing the
radio's identity, power or transport can prevent automatic recovery.
See [native transmission behavior](docs/transmitters.md#meshtastic-desktop-direct-control).

The isolated app cannot fetch internet tiles. Use **Station map** to see
MeshDeck's maps and overlays, then **Return to Desktop** to resume the view.

Deployment templates are under deploy/desktop. They require the verified
Linux Desktop 2.8.5 package unpacked under /opt/meshdeck-gui-2.8.5, TigerVNC,
Matchbox, xdpyinfo, noVNC modules and wsproto in the web environment.
Substitute the station user, group, Python executable and source root before
installing the units. Keep the desktop isolated and the VNC socket local.
Only set MESHDECK_DESKTOP_ASSETS to the dedicated noVNC directory.
For optional direct control, install direct.py and direct-session.sh as
/opt/meshdeck-direct/direct.py and /opt/meshdeck-direct/session.sh. Install
the meshdeck-native-display@.service template and meshdeck-native-display.socket
with @USER@ set to the station account. The web and daemon services must
share that account. The broker checks the meshdeck-web.service system cgroup.
Add the following to a meshdeck.service drop-in.

```ini
[Service]
Environment=MESHDECK_NATIVE=1
RuntimeDirectory=meshdeck-native
RuntimeDirectoryMode=0700
```

Reload systemd and enable and start meshdeck-native-display.socket. Back up
the station database and finish or pause active sweeps before restarting
the daemon and dashboard. To retire the integration, end direct sessions,
disable and stop the direct socket, shared desktop service and feed timer,
and remove both overrides before reloading and restarting the services.
