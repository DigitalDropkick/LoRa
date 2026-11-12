# Shell cockpit and telemetry run words

The Shell tab brings the authenticated RF shell bridge into the existing MeshDeck
cockpit. The daemon remains the sole radio owner. Its local socket supplies status,
sanitized audit events, and sandbox previews; opening the cockpit does not require
another connection to `/dev/ttyACM0`.

The [shell bridge guide](shell-bridge.md) remains the reference for enrollment,
execution limits, pagination, and disabling execution. The
[firmware security audit](shell-bridge-security.md) describes the authentication
evidence and replay limitations. This guide does not establish that an RF request
and reply have been received by the portable radio.

RF execution still requires a DM addressed to the window node with
`pkiEncrypted == True`, the authorized sender ID, and its packet-associated
Curve25519 public key matching the locally verified pin. Prefixes, names, channel
keys, and NodeDB entries alone do not authorize commands. The durable deduplication
ledger, rate limits, bounded queue/output, and conservative RF pacing still apply;
duplicate suppression is not cryptographic replay protection.

## Open the cockpit

On station-host, connect explicitly to the existing daemon:

```sh
~/.local/bin/mesh --socket "$HOME/.local/state/meshdeck/meshdeck.sock" ui
```

Other installations use the `meshdeck` launcher. The **Daemon (24/7)** connection
is also available in the UI. Connect through that socket rather than selecting a
serial device already owned by its service. Numeric tab shortcuts apply outside
text inputs; typing `7` in the composer remains ordinary text.

- Press **7** for **Shell**. The banner shows Armed/Disabled state, pinned node,
  fingerprint prefix, sandbox readiness, ledger size, and rejection/queue counters.
  **Refresh** rereads the bridge status and installed script list.
- Select a script and press **Enter**, or click **Test Script in Sandbox**. This
  executes that script locally in the same sandbox and displays its actual output,
  exit code, UTF-8 length, and exact labeled packet preview. It sends **no RF packet**.
  A preview executes the selected script; it is not just a syntax check.
- The audit log shows request metadata: sender, request ID, category, outcome,
  exit code, and chunk count when available. It excludes command text, raw output,
  public/private keys, and credentials. It is a live feed, not a historical transcript.

The top bar shows connection mode/local node, total/recent node counts, shell
state, and MQTT proxy state. **Armed** describes bridge eligibility; the receiving
packet must still pass authentication, replay/deduplication, and resource checks.

On **Nodes (2)**, press **/** to focus the name/ID filter. The radar columns include
distance/direction from the base when both positions are available, hops, PKI
identity status, SNR, and last-heard age. `PINNED` requires the node identity and
key fingerprint to match the bridge pin. A generic `PKI` marker only means a
public key is present; it does not enroll or authorize that node. Press **Enter**
on a node, or **Message Node**, to select its DM conversation and focus the composer.

On **Messages (1)**, incoming messages show available PKI/channel and signal
metadata; delivery indicators distinguish pending, acknowledgment, and failure.
An acknowledgment is not a read receipt. **Up/Down** in the composer recalls the
last 25 sent messages held in memory and restores the current draft. The byte
counter includes a packet estimate and shell hints, including a warning when a
`!sh` message is composed for Broadcast. This hint does not bypass the actual
single-message send limit. Incoming messages seen while another tab is open add
an unread count to the Messages label; opening Messages clears it.

## Install and use the starter words

On station-host as `ddropkick`, using the existing isolated Python environment:

```sh
cd ~/LoRa
~/.local/share/pipx/venvs/ddk-meshdeck/bin/python -m meshdeck.starter_scripts --install
~/.local/bin/mesh scripts check
```

For a standard checkout, the equivalents are `python -m meshdeck.starter_scripts
--install` and `meshdeck scripts check` within its environment. The installer adds
missing `vitals.py`, `pwr.py`, `net.py`, `mesh.py`, and `svcs.py` under
`~/.local/share/meshdeck/scripts/`, with mode `0600`. It preserves `hello.sh`,
existing run words, and operator edits. Running it again does not replace an
existing starter. The library directory remains private; scripts do not need an
executable bit. `scripts check` validates source/safety and syntax without running it.

From DDM1, send each example as a **separate authenticated direct message** to
**Rook Radio `!10000001`**:

| Message | Summary |
| --- | --- |
| `!sh .vitals` | Uptime, load, CPU temperature, RAM, swap, root disk |
| `!sh .pwr` | Power state, battery, runtime estimate, load/wattage, UPS presence |
| `!sh .net` | WAN probe, gateway, Tailscale, MQTT listener, default interface |
| `!sh .mesh` | Base ID, nodes heard recently, DDM1 signal/age/distance/hops |
| `!sh .svcs` | MeshDeck, Mosquitto, Tailscale and SSH states; failed-unit count |

`!sh run vitals` remains equivalent to `!sh .vitals`. Custom run words also accept
the shorthand, with literal arguments: `!sh .hello "hello there"`. `!sh scripts`
lists the library; `!sh help` explains the syntax. Each command starts a fresh
process with no persistent shell state or working directory. The same existing
authorization and sandbox checks apply to ordinary commands and run words.

The stock summaries emit at most **144 UTF-8 bytes including the newline**. Their
successful completion header and request/chunk label fit one bridge RF chunk.
Missing metrics appear as `?`, `UNKNOWN`, or `NA`; these are honest missing-data
indicators. User edits can make a script longer, in which case normal output
limits and `!sh more [REQUEST_ID]` pagination apply.

## Read-only host telemetry for custom scripts

Before a real command or script runs, the host collects an explicit operational
whitelist and passes it through the existing bounded worker request. The worker
validates that whitelist again and uses a separate sealed anonymous file descriptor
with `bwrap --ro-bind-data` to expose `/run/host-status.json`, mode `0400`.
The encoded file is strictly smaller than 8 KiB. Bubblewrap consumes/closes the
descriptor; the executed process does not inherit it. No telemetry file is written
to the host's home or state directory.

The JSON sections are:

| Section | Fields |
| --- | --- |
| `timestamp` | `utc`, `local`, `epoch`, `probe_age_seconds` |
| `vitals` | `uptime_seconds`, `load_1m`, `load_5m`, `load_15m`, `cpu_temp_c`, `ram_total_bytes`, `ram_available_bytes`, `ram_used_bytes`, `swap_total_bytes`, `swap_used_bytes`, `root_total_bytes`, `root_used_bytes`, `root_free_bytes` |
| `power` | `status`, `battery_percent`, `load_percent`, `watts`, `runtime_seconds`, `ups_usb_present` |
| `network` | `interface`, `gateway_ipv4`, `tailscale_state`, `tailscale_ipv4`, `mqtt_1883`, `wan` |
| `services` | `meshdeck`, `meshdeck_user`, `mosquitto`, `tailscaled`, `ssh`, `openclaw`, `failed_count` |
| `mesh` | `local_id`, `connected`, `mqtt_proxy`, `node_count`, `heard_15m`, `heard_1h`, `pinned` |
| `mesh.pinned` | `node_id`, `age_seconds`, `snr`, `rssi`, `hops`, `distance_km`, `bearing` |

Fields can be `null` when unavailable. Numeric fields are finite/range checked;
status strings and addresses have fixed validation rules. The snapshot does not
include coordinates, node names, environment variables, configuration, keys,
tokens, full command output, or USB serial numbers. The mesh section comes from
the daemon's latest cached radio snapshot; it does not query the USB radio again.

Timestamps, vitals and mesh aggregation refresh per command. Expensive power,
service and network probes are cached for ten seconds, with age reported in
`probe_age_seconds`. Subprocess probes have bounded output, short individual
timeouts below 1.5 seconds, and a shared 2.5-second external-probe deadline.
Sandbox readiness checks bypass telemetry collection entirely.

Power information comes from available sysfs/UPower/NUT observations. A detected
USB UPS does not establish its charge, runtime, or mains state; `UNKNOWN` remains
valid even when `UPS:USB` is shown. Tailscale `UP` reflects an interface/IP
observation, not proof that a particular peer is reachable. WAN `UP` means a
host-side TCP connection to `1.1.1.1:443` succeeded, with a maximum 0.6-second
connect timeout, no DNS lookup, and no application data. Failure can mean that
destination is filtered; it is not conclusive proof that every internet route is
down. MQTT status is a local port-1883 listener observation, not a broker login or
end-to-end delivery check. Failed-unit count covers the system manager.

A standalone Python script can read the safe snapshot directly:

```python
import json

with open('/run/host-status.json', encoding='utf-8') as stream:
    status = json.load(stream)
print('CPU:', status['vitals']['cpu_temp_c'])
```

The starter vitals script falls back to available `/proc` readings if numeric
fields are missing. Host systemd, journal, `/sys`, homes, agent credentials, SSH
keys, daemon configuration, enrollment files, ledger, sockets and radio handles
remain inaccessible. `--unshare-net`, `--cap-drop ALL`, `PR_SET_NO_NEW_PRIVS`,
transient user cgroup limits, timeout cleanup, and existing filesystem isolation
remain in effect. This snapshot does not grant scripts live host service control
or networking. Privileged actions still require a separately designed narrow
helper; there is no unsandboxed fallback.

## Status, deployment and rollback

The local RPCs `shell_status` and `shell_test_script` use the existing private
daemon socket. Shell tests send no radio packets. All `!sh`-prefixed RF messages
remain consumed before the agent, including rejected or malformed requests.
Execution/output processing runs outside the receive callback.

Useful host checks:

```sh
systemctl status meshdeck.service --no-pager
journalctl -u meshdeck.service -n 40 --no-pager
~/.local/bin/mesh scripts check
cd ~/LoRa && python3 scripts/shell-bridge-control.py status
~/.local/share/pipx/venvs/ddk-meshdeck/bin/python -m meshdeck.shell_bridge status
```

To disarm remote execution while keeping MeshDeck's other functions available:

```sh
~/.local/share/pipx/venvs/ddk-meshdeck/bin/python -m meshdeck.shell_bridge disable
```

The 2026-11-05 deployment has a backup at
`~/mesh-bridge-backups/cockpit-20261105-174002`. The deployment helper patches
cockpit hooks into the installed daemon while checking that existing local agent,
ping and reconnect handlers remain unchanged. It does not alter radio settings,
enrollment, or service definitions. The service was restarted and its live socket
reports an armed bridge, working sandbox, the same enrolled fingerprint, and all
six scripts. See the [validation record](shell-bridge-validation.md) for proof
boundaries and inspection-time evidence.

To restore this backup's original source on station-host, first disable execution and
then run as `ddropkick`:

```sh
cd ~/LoRa
backup="$HOME/mesh-bridge-backups/cockpit-20261105-174002"
for module in daemon connection radio shell_bridge shell_runner shell_transport storage ui; do
    cp -a "$backup/src/meshdeck/$module.py" "src/meshdeck/$module.py"
done
sudo systemctl restart meshdeck.service
systemctl status meshdeck.service --no-pager
```

Keep enrollment configuration, the deduplication ledger, script library, and chat
history. Restart loses the in-memory output cache. The new message metadata lives
in a separate table, preserving compatibility with the original ten-column
message writer. New helper modules may remain inert after source rollback.
Keep `hello.sh` and any customized starters; removing the cockpit does not require
removing personal scripts. Re-enable execution only after the restored sandbox
and service are healthy and you intend to accept remote commands again.

Validation covers whitelist generation, read-only sandbox injection without
host resources or leaked descriptors, shorthand, installed-script safety, exact
single-packet previews, sanitized events/RPCs, and cockpit actions. All five
starter scripts have also run in the target sandbox within the requested
145-byte output limit and one formatted chunk. A physical DDM1-to-Rook request
and returning RF response remain a separate validation step; use `!sh .vitals`
as the harmless first test.
