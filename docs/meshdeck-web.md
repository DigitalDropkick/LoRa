# MeshDeck Web — private observatory

The web interface lives on **`feat/meshdeck-web-observatory`**, separate from the
terminal's `main` branch. It uses an independent `/home/ddropkick/LoRa-web` checkout
and `meshdeck-web.service`. The existing `meshdeck.service` remains the only radio
owner. Stopping the web service has no effect on terminal operation, the shell
bridge or radio ownership. There is no dependency from the daemon to the web app.

## Interface

- Overview: known/recent/responding nodes; explicitly unestablished RF-only
  verification; observer power/voltage/airtime/MQTT information and sweep progress.
- Explorer: node name/ID search, freshness, response state, cached hops and GPS
  distance filtering/sorting; last test/response and available telemetry.
- Geographic view: actual reported coordinates on an interactive offline
  geographic grid. Drag/pinch, zoom buttons, node selection and fit-to-nodes work
  without external tiles, CDNs or location requests. This release has no street
  basemap. Selected traceroute segments appear only when both adjacent endpoints
  have known coordinates. Unknown intermediate positions leave gaps. The map
  uses retained positions from the hour before each historical test for route
  segments. Current cached node markers remain separate. Dashed links represent
  reported routes, never an assertion of RF-only connectivity. Leaflet 1.9.4 is
  bundled locally under its BSD license. Locations default to 0.01° generalization
  on screen; exact positions require the private-display checkbox. Evidence and
  geographic-bounds filters synchronize with the node table.
- Solar & power: 24h/7d/30d/90d histories, voltage and device percentage graphed
  independently, 101 powered indications, possible uptime resets, freshness and
  configurable policy thresholds. Graph hover/focus exposes timestamps; raw
  measurement evidence is expandable. Missing metrics remain unknown.
- Readiness & alerts: critical-node status, required paths, last exchanges, local
  alert episodes, maintenance/recovery state and recorded outage drills. External
  delivery is disabled. Configuration and field/drill annotation use local CLI.
- Network health: seven-day settled-test response fractions, median RTT, last
  exchange, route changes and power state; expandable tables and station freshness.
- Experiments: session/destination comparisons, explicit response denominators,
  median timings/link counts/SNR and relative signal trends. Missing values are
  not plotted as zero. Route inspector separates forward/return paths and shows
  quarter-dB decoding, unknown hops and response RSSI at the observer separately.
- Raw evidence is fetched on demand and restricted to the existing diagnostic
  allowlist. No message, shell, admin/configuration or credential payload is served.
- JSON reports and CSV tests honor the selected session. Defaults pseudonymize
  nodes/session labels and omit coordinates. Real identities and coarse/precise
  coordinates require explicit export options. Numeric telemetry samples in JSON
  cover the observation window, independently of test session labels. CSV fields
  are protected against spreadsheet formula injection. Pseudonyms/coarse locations
  are privacy aids, not a guarantee against reidentification.

The dashboard reviews the latest **1,000 tests** and **500 observations** for the
observing radio and reports total stored counts. Nothing is deleted. Comparisons
and exports describe that bounded window. Raw evidence can be fetched for the
latest 5,000 tests. Older records remain in SQLite for future paginated analysis.
There is no automatic test, sweep, telemetry request or retry on page load.
Local alerts are evaluated passively by the existing daemon, independently of browsers.
The intelligence endpoint shares a 30-second cache, reads up to 50,000 telemetry
samples, and bounds graph output while retaining extrema. Power JSON/CSV exports
use explicit allowlists and pseudonyms by default; private field-test coordinates
are always omitted, shared field coordinates are at most 0.01° precision.
Power exports contain the displayed sample set, not a full unbounded database dump.

## Architecture and safety

`observations.py` is the write-side allowlist; `observatory.py` contains shared
pure read models; `web_data.py` opens SQLite in `mode=ro` with `query_only=ON`;
`web.py` presents fixed GET endpoints; `web_assets/` is vanilla HTML/CSS/JavaScript.
The web process never calls `Store` migration/creation or constructs a radio
Session. It sends exactly one fixed `observatory_snapshot` Unix-socket operation,
which reads cached daemon state without reconnecting/querying the radio. Existing
IPC and shell controls retain their behavior. The compatibility version is checked;
an old database cannot be silently migrated by the browser service.

Five-second polling is bounded and shared across viewers; background tabs slow
to 30 seconds and conditional requests use ETags. Missing daemon status is marked
stale while history remains available. Snapshot freshness is cache age, not the
age of every underlying telemetry sample. Passive power, alert and reliability
read models are documented in [Network intelligence](network-intelligence.md).
Authenticated remote station ingestion, external notifications, automatic history
compaction and terrain-based prediction are deferred. Measurement gaps are
investigation prompts, not predicted repeater sites. No station enrollment or
new write endpoints are exposed by this release.

## Tailscale access boundary

The server always binds **127.0.0.1**, with Uvicorn proxy-header interpretation
explicitly disabled. Private Tailscale Serve terminates HTTPS. Port **8443** avoids
SER3D's existing 443 listener. No Funnel, public listener, firewall/SSH rule or
router forwarding is needed.

Existing tailnet rules permit more devices than should see this dashboard, so
application authorization independently checks:

1. Actual TCP peer is loopback, unique valid forwarded IP, exact configured
   forwarded hostname/port and HTTPS scheme; no Funnel marker.
2. Local `tailscale whois` resolves that forwarded IP (two-second timeout, bounded
   30-second cache). Lookup failure or ambiguous headers denies access.
3. Either an untagged node's WhoIs login and Serve login header both match an
   allowlisted owner login, or its stable node ID is explicitly allowlisted.
   Tags themselves never authorize access. Tagged customer nodes remain denied.

Tailscale Serve strips/replaces supplied identity headers; tagged devices receive
no user-login header. The verified owner Acer and owner-confirmed iPhone therefore
use stable node IDs. Add other devices only after verifying ownership and stable
identity. Local processes on SER3D remain inside the trusted host boundary; this
is not an isolation boundary against a compromised host user. There are no
browser shell, radio-write, firmware, or general-purpose RPC endpoints.

References: [Serve identity headers](https://tailscale.com/docs/features/tailscale-serve#identity-headers),
[pinned Tailscale v1.104.4 proxy implementation](https://github.com/tailscale/tailscale/blob/v1.104.4/ipn/ipnlocal/serve.go#L1066-L1103),
[Serve CLI](https://tailscale.com/docs/reference/tailscale-cli/serve).

## Installation and validation

Use an isolated checkout. `uv sync --frozen --extra dev --extra web`, `pytest -q`,
targeted Ruff checks and `uv build --wheel --offline` validate the optional release.
For a synthetic local preview, run:

```sh
uv run --frozen --extra web python scripts/observatory-preview.py
# http://127.0.0.1:8876 — disposable simulated data; no radio or production DB
```

Production configuration is a private, host-only JSON file outside Git:

```json
{
  "database": "/home/ddropkick/.local/share/meshdeck/history.sqlite3",
  "socket": "/home/ddropkick/.local/state/meshdeck/meshdeck.sock",
  "port": 8765,
  "serve_host": "YOUR-HOST.YOUR-TAILNET.ts.net:8443",
  "allowed_logins": ["YOUR-OWNER-LOGIN"],
  "allowed_devices": ["VERIFIED-OWNER-DEVICE-STABLE-ID"]
}
```

Install from the pushed web branch in `/home/ddropkick/LoRa-web`, with a frozen
`web` environment. The example systemd unit in `deploy/meshdeck-web.service`
restricts filesystem writes, device access, privileges, memory and process count.
Install/enable it only after checking current listeners, Serve mappings, policy,
source/backups, sweep state and daemon compatibility. The daemon's additive
migration is described in the terminal guide. The web service has **no migration**.

On SER3D, after authorization and backend verification:

```sh
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8765
```

Verify allowed and denied devices through the real HTTPS path; verify direct
unauthenticated localhost access is denied, all listeners are intended, Funnel
is absent, and terminal/daemon remain functional with web stopped. No live RF
transmissions belong in automated acceptance. Keep owner identities and any
live captures out of Git.

## Rollback

Stop only `meshdeck-web.service` and disable only its dedicated Serve mapping:

```sh
sudo tailscale serve --https=8443 off
sudo systemctl stop meshdeck-web.service
```

Do not use a broad Serve reset. To roll back a web revision, select its prior
pushed commit in the separate web checkout and restore its frozen environment.
The radio daemon, terminal, credentials and database need no change. For daemon
rollback, use the separately preserved terminal release and leave additive tables
and all newer history intact. A fresh full source backup and consistent SQLite
backup precede production integration; deploy evidence records the exact paths
and commits. Never restore an old database over newer observations.

## Optional regular telemetry

Solar & power monitoring shows the separate collector's last check, per-node minimum
interval, next eligible time, last attempt result and backoff. These are read-only
status fields; opening a browser never enables or triggers collection. A stale
check warns that the scheduler may not be running. See
[telemetry collection](telemetry-collection.md) for owner-enabled setup and rollback.

## Locally hosted Kentucky maps

The geographic view supports local street, terrain and regional aerial archives, fullscreen viewing, distance/bearing and sampled ground profiles. It preserves existing route evidence and privacy controls. See [Kentucky offline maps](kentucky-offline-maps.md) for sources, limits, installation and rollback.
