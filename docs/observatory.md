# MeshDeck observatory foundations

The terminal remains the primary local interface. The optional browser dashboard
is maintained on a separate branch and installed in a separate checkout; it never
owns the radio. Shell permissions, MQTT configuration and radio settings are unchanged.

## Terminal Network view

Open **8 / Network**. Node, test and route panels share the available height.
**Expand** or **F10** maximizes the focused table; **Escape / Restore** returns to
all panels. Smaller terminals show the two tables; selecting a test opens its
route panel. Tables retain the focused row by identity and their scroll offsets
when incoming observations change their contents. Open **Filters · session ·
sweep controls** for search, freshness/hop/distance/state filters, sorting, session
labels and a height allocation selector. Raw Activity remains a separate tab.

An outgoing test updates **last tested**, never **last heard**. The summary uses
a 60-minute recent window unless a freshness filter specifies another window.
Cached positions/hops and observed packet metadata remain distinct from a
completed exchange. Full RF-only provenance cannot currently be established;
LoRa reception at this station does not exclude MQTT elsewhere in a path.

Session comparisons group the same destination and label. They report responses,
settled tests, pending tests, median response seconds, median minimum forward SNR,
and median forward/return link counts. A timeout is a settled **unconfirmed** test,
not an unreachable node. The response fraction excludes pending submissions and
ACKs. Medians exclude missing values; different paths can produce incomparable
minimum-hop measurements. These observational comparisons do not establish causation.

Suggested independent labels: **Indoor/window baseline**, **Solar M6 on porch
post**, **Solar M6 with upgraded antenna**, **Future roofline placement**. Existing
labels, including **Pre-M6 Baseline**, are retained. Saving a label sends nothing.

## Controlled sweeps

The daemon owns the scheduler and progress, so closing a terminal does not cancel
an explicitly started job. There is **no automatic baseline rerun**. In Network,
filter the nodes, choose **Preview sweep**, then deliberately choose **Start
preview**. The preview captures the filtered target IDs. Ignored/local nodes are
excluded. A job contains at most 250 targets and only one job can be running or
paused for a radio. **Pause**, **Resume** and **Cancel** are explicit operations.
An in-flight submission may finish after pause/cancel; it is never recalled or
resent. Cancel marks unsent targets skipped and preserves all results.

CLI (preview is read-only; start/resume can transmit):

```sh
mesh --socket ~/.local/state/meshdeck/meshdeck.sock sweep --dry-run --max-age-minutes 180
mesh --socket ~/.local/state/meshdeck/meshdeck.sock sweep --action status
mesh --socket ~/.local/state/meshdeck/meshdeck.sock sweep --action start --label 'Solar M6 on porch post' --target '!12345678'
mesh --socket ~/.local/state/meshdeck/meshdeck.sock sweep --action pause
mesh --socket ~/.local/state/meshdeck/meshdeck.sock sweep --action resume
mesh --socket ~/.local/state/meshdeck/meshdeck.sock sweep --action cancel
```

The previous CLI entrypoint/options remain available. Requested intervals below
60 seconds now clamp to **60 seconds**. Each test waits for a route response,
reported error or bounded deadline before another submission. ACK alone does
not advance it. Manual traceroutes require pausing a running sweep. The existing
persistent 30-second radio-wide manual cooldown remains in force; sweeps also
respect a 60-second gap from the last recorded request.

Cached channel utilization **≥25%** or TX airtime **≥5%** holds the sweep. These
are conservative application policies, not regulatory limits or signal-quality
ratings. Missing telemetry cannot establish available airtime; sequential pacing
still applies. A radio disconnection or ambiguous submission pauses the job.
Daemon restart leaves a running job **paused**. Resuming waits out any interrupted
submission and moves on without retrying that target. Finished/cancelled jobs
cannot be replayed; start a newly labeled job deliberately if another experiment
is wanted. SDK/firmware reliability behavior is unchanged.

## Storage and privacy

Two additive tables, `network_observations` and `diagnostic_sweeps`, are created
with `IF NOT EXISTS`. Existing message/diagnostics schemas and rows are unchanged.
A unique partial index prevents overlapping active jobs per radio scope. Each
observation stores observer scope, source node, event UUID/kind, collector
observation time, ingestion time, source measurement time when supplied, numeric
measurements and allowlisted provenance. Duplicate daemon fanout copies do not
create extra observations. Independent receptions remain distinct evidence.

Device metrics retain battery level, voltage, channel utilization, TX airtime and
uptime. Supported numeric environment/power readings and actual position
coordinates are retained when received. Admin/config payloads, messages, shell
requests/output, channel keys and credentials are excluded. No old cached
telemetry is invented into historical samples. New history begins at this
upgrade, while all prior traceroute history remains usable. Storage has no
automatic deletion policy; monitor disk usage and retain private backups.

**101 means external power, not 101% or a full battery.** The UI exposes charge
percentage only for 0–100, voltage independently, and external-power indication
separately. Other levels do not prove that external power is absent. Device
measurement timestamps may reflect an inaccurate remote clock; observation and
ingestion times remain separate. Protocol reference:
[Meshtastic telemetry schema](https://github.com/meshtastic/protobufs/blob/master/meshtastic/telemetry.proto).

`observatory.py` contains pure read models/analytics; `observations.py` owns the
measurement allowlist/persistence; `sweeps.py` owns explicit job execution;
`diagnostics.py` retains protocol correlation/route decoding. The daemon's new
`observatory_snapshot` IPC operation returns an allowlisted **cached** snapshot;
it never reconnects or queries the radio. Other IPC behavior is retained.

## Future Extension Points

Phase 2 now implements [passive power monitoring and local alerts](network-intelligence.md).
The following original extension notes describe the Phase 1 boundary.

Solar health can read the append-only observation timeline for voltage, battery,
uptime and freshness without changing ingestion or either UI. Reboot detection
and alerting remain future work; external power does not establish active charging.
Historical maps can join actual timestamped positions and route observations,
keeping unknown intermediates and transport uncertainty explicit. Observer scope
is stored on every event/test/job, with no fixed node ID in the data layer. A
future station identifier and aggregation service can extend this provenance
without giving browser clients radio ownership. Coverage/repeater analysis can
consume these read models; prediction, alerts and multi-station automation are
intentionally absent from this release.

## Safe deployment and rollback

Back up the dirty source tree and use SQLite's backup API for a consistent
history snapshot. Verify there is no active sweep, test in isolated data folders,
then integrate the reviewed terminal commit by fast-forward without discarding
owner work. Restart only the existing daemon. Verify its connected identity,
MQTT proxy, shell status and history through the socket without transmitting.

For rollback, stop only the affected dashboard if installed, check/pause any
active sweep, and point an isolated previous-release checkout/installation at the
same private data/config directories. Keep additive tables and all new history;
older versions ignore them. Do not restore an old database over newer records.
Restore source/service configuration from the private deployment backup only
when required; never print or publish its private contents. The terminal/daemon
must remain functional independently of the optional web service.

## Relay planner

In **Map → Tools → Plan a bridge · Compare sites**, enable precise locations on a
private screen. Select the starting radio and verify its pin. Enter antenna
heights above ground in meters and a maximum single-hop distance in kilometers.

* **Auto · Bridge to a destination** uses one map tap. Numbered dots mark proposed
  relays, A is the origin and B is the endpoint. The search expands from both ends, allowing sideways
  hops and backtracking without a fixed relay count. It tests an adaptive
  grid up to 8 km wide, short approaches from all directions around each
  endpoint and up to
  24 distinct in-corridor positions reported by radios heard over LoRa in
  seven days. Each reported site is modeled at the proposed repeater height.
  A position can be coarse or mobile and provides no evidence of site access,
  an installed repeater, or permission to use an existing radio. The model
  minimizes clear hops, then maximizes the smallest 60% Fresnel clearance
  margin. Only fully checked legs are accepted. If no chain is
  found, A and B remain marked. Terrain coverage, the 80 km endpoint limit,
  the user hop distance, the sampled grid and a 70 second search budget limit
  what can be found. A timeout is reported separately.
* **Manual · Build site by site** checks A → 1 → 2 in tap order. Choose
  **Pick on map**, tap each proposed repeater, then choose **Done**. Up to
  ten pins are supported. Teal lines indicate a clear chain. Orange dashes
  indicate failed or unknown legs. Gray dashes mark clear legs isolated by
  an earlier break. **Undo** removes the latest pin. By default every pin
  uses the repeater height. Select **Last pin is the receiver** to recalculate
  the final leg at the receiver height. **Add sites** continues the chain.
* **Compare up to 10 sites** keeps each tap. Choose **Show → Calculate** to
  compare independent proposals. Undo removes the most recent point.
* **North · East · South · West** checks 63 sites per sector. Each candidate
  needs a clear first hop. Ranking favors newly clear paths to up to 20 nearby
  positioned radios per sector heard by a station via LoRa during the last
  seven days, then gains among 50 synthetic test points, then first-hop
  margin. The grid covers five bearings and ten distances from 10% to 175% of
  the hop limit. Missing terrain cannot count as a gain. Counts are samples,
  not additional square miles. Some packets were relayed and positions can
  be stale, imprecise or mobile.

The calculation reuses the station elevation files and 915 MHz terrain model.
Terrain paths omit structures, foliage, antenna patterns, link budget and
permission to install. Validate each leg on site. The planner sends no radio
requests and writes no observation records. Close it or turn off precise
locations to remove results.

For colocated receivers, the optional station.toml section below uses the
existing station base coordinates or the local radio's reported position.
Only use it with verified station and Solar IDs. Heights here are examples.

```toml
[planning]
use_station_position = true
solar_at_home = true
station_height_m = 2.0
solar_height_m = 4.0
```

If measured, supply both `solar_distance_m` and `solar_bearing` (degrees
clockwise from true north) within that section. Without the bearing, both
radios share a labeled approximate pin. The web projection changes map and
site inputs, leaving radio broadcasts and historical observations intact.
Removing the section restores reported positions on the next snapshot.
