# Infrequent, stale-only telemetry collection

MeshDeck normally listens. Rook's USB device metrics arrive automatically, and
remote broadcasts populate the same history without any request. When a remote
radio does not broadcast device metrics, an owner may opt into a separate,
socket-only collector. It never opens a radio or changes a radio setting.

The collector is **disabled by default**. Installing MeshDeck, starting the UI,
opening the web dashboard, or restarting the daemon cannot enable it. Both a
per-node collection policy and passive monitoring enrollment must be enabled.
The browser has no collection/configuration write endpoints.

## station-host policy

The owner approved regular, infrequent readings for these two remote radios:

| Target | Minimum age before a request |
| --- | --- |
| DDropkick Solar (`!10000002`) | 30 minutes |
| DD Mobile 1 (`!10000003`) | 60 minutes |
| Rook (`!10000001`) | No requests; its local device metrics already arrive |

These are freshness targets, **not guaranteed delivery intervals**. Fresh usable
battery percentage or voltage, including a spontaneous broadcast, postpones a
request. Old source-time replays, future clocks and cached node metrics do not
refresh collection freshness. Receiving fresh data over MQTT can also postpone a
request; data freshness is separate from RF reachability. No RF-only claim follows.

The timer checks local data about every five minutes. It sends **at most one
request per run**, only for an explicitly enrolled remote target. Local checks do
not poll radios. There is at least two minutes of shared spacing, and the timer's
five-minute cadence provides additional separation. There is no catch-up burst.
Configuration changes defer the first eligible request by a full interval.

An unanswered request is unconfirmed. The next attempt is delayed by 2×, 4×, etc.,
up to six hours (never shorter than the configured base interval). A fresh power
sample resets backoff. Requests are never immediately resent after timeout,
disconnection, ambiguous submission or process restart.

## Safeguards and evidence

- Fresh local airtime telemetry (at most five minutes old) is required.
- Channel utilization ≥25% or transmit airtime ≥5% defers collection. These are
  conservative application policies shared with sweeps, not regulatory limits.
- Running or paused sweeps, pending traceroute deadlines, recent outgoing messages
  and diagnostic activity defer collection. Shell queue activity or an active
  shell execution in the local ledger also defers it; shell permissions are unchanged.
- Durable SQLite reservations precede the send; simultaneous collectors cannot
  reserve overlapping requests. A crash leaves a reservation and backoff, not a retry.
- The daemon alone submits `TELEMETRY_APP` device-metric requests. No admin requests,
  traceroutes, channel changes, remote shell execution or automatic node discovery
  are performed by this collector.
- Completion requires a retained device-telemetry response matching request ID,
  source node, destination node and observation window. ACKs never complete it.
  Duplicate receptions remain underlying evidence but do not create new attempts.
  Ambiguous reused packet IDs do not match. Delayed replies reconcile for 24 hours;
  later telemetry is still retained as a measurement without assigning a request.
- Response matching proves a device telemetry reply, not a complete RF-only path.
  A device can answer without supplying valid battery measurements; the dashboard
  continues to label missing battery data unknown.
- A 30-second response window is bounded by a 60-second service timeout. Disabled
  monitoring and a future `maintenance_until` suppress requests.

The daemon persists observations before the collector reads them. The collector
stores attempt metadata and generic failure descriptions only. It never stores
shell contents, credentials, channel keys or arbitrary daemon error payloads.

## Local operation

Use the existing Unix socket and actual observer scope. These examples configure
local collection preferences; they do not write to either remote radio:

```sh
mesh monitor --scope 'radio:!10000001' collection set '!10000002' --minutes 30
mesh monitor --scope 'radio:!10000001' collection set '!10000003' --minutes 60
mesh monitor --scope 'radio:!10000001' collection status
# Preview only: does not connect to the daemon or transmit.
mesh monitor --scope 'radio:!10000001' collection run
# Explicit RF opt-in; still respects all freshness, spacing and airtime guards.
mesh --socket ~/.local/state/meshdeck/meshdeck.sock --json \
  monitor --scope 'radio:!10000001' collection run --allow-transmit
```

Disable a target without deleting history:

```sh
mesh monitor --scope 'radio:!10000001' collection set '!10000002' --minutes 30 --disabled
```

The included `systemd/meshdeck-telemetry.{service,timer}` files are station-host examples.
Review paths, user and scope for a different station. Installation requires owner
authorization and normal system administration privileges:

```sh
sudo install -m 0644 systemd/meshdeck-telemetry.service systemd/meshdeck-telemetry.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now meshdeck-telemetry.timer
systemctl list-timers meshdeck-telemetry.timer
journalctl -u meshdeck-telemetry.service -n 10 --no-pager
```

The service is a short-lived Unix-socket client, restricted from opening devices
or IP sockets. It is independent of the web service and does not restart Rook's
daemon. Its journal contains only collection status, node IDs and attempt IDs.

## Migration, verification and rollback

`Store` creates three additive tables: `telemetry_collection`,
`telemetry_collection_requests`, and `telemetry_collection_status`. Existing
observations, baseline tests, messages and settings are untouched. Back up SQLite
with its backup API before installing. Reopening storage is idempotent; older core
code can read the database with these extra tables. The web reader tolerates their
absence and never migrates storage.

Validation uses simulated daemon calls and synthetic packets. Tests exercise
freshness, late replies, ACKs, ambiguity, concurrency, maintenance, shell activity,
airtime guards, backoff, restart recovery and migration preservation. They do not
transmit. A manual successful live response confirms only that device's exchange.

Rollback first disables scheduling:

```sh
sudo systemctl disable --now meshdeck-telemetry.timer
```

Allow an already-running oneshot to finish (at most 60 seconds). The terminal,
daemon, shell bridge and web dashboard continue independently. Restore the prior
source using the recorded rollback branch if needed; leave history and the three
extra tables intact. Removing tables or restoring an old database would discard
new observations and is unnecessary.
