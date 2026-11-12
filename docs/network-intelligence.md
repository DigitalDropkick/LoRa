# Passive power monitoring and network intelligence

This release adds daemon-local monitoring, a terminal summary, and shared read
models for the separately installed web dashboard. Monitoring itself is passive.
An optional, separately enabled [stale telemetry collector](telemetry-collection.md)
can request overdue device metrics. There are no background sweeps, radio-setting
writes or external notification delivery.

## Solar / power interpretation

`power.py` separates the device's 0–100 percentage estimate, measured voltage,
and the 101 powered indication. Neither 100 nor 101 establishes a full battery.
Only 101 establishes the protocol's powered indication; other values leave
external-power status unknown. Standard DeviceMetrics has no explicit solar
charging/current state, so **charging remains unknown**. Voltage is never
converted into an invented charge percentage. M6 firmware may conflate external
or solar power with charging; this application does not change firmware.

Source references:
- [Official telemetry schema](https://github.com/meshtastic/protobufs/blob/master/meshtastic/telemetry.proto)
- [Firmware DeviceTelemetry](https://github.com/meshtastic/firmware/blob/develop/src/modules/Telemetry/DeviceTelemetry.cpp)
- [M6 hardware variant](https://github.com/meshtastic/firmware/blob/develop/variants/nrf52840/ELECROW-ThinkNode-M6/variant.h)

Every sample retains node, observer scope, observation/ingestion/source times,
measurements and available provenance. Exact measurement/source-time duplicates
are drawn once but independent receptions remain stored. Old source timestamps
do not refresh power freshness or replace newer measurements. Source clocks more
than five minutes ahead of observation are flagged uncertain and cannot trigger
current low-power conclusions. Without a source timestamp, observation time is
the best available clock; replay cannot always be identified.

An uptime decrease larger than 30 seconds between ordered observations is a
**possible restart**, not proof of power loss. The cause is unknown. Two such
events in 24h trigger the repeated-restart rule. Voltage slope is the median of
pairwise slopes over the last 30 samples within three hours, requiring at least
three samples spanning 30 minutes; pairs must be at least ten minutes apart.
It describes observed decline, not its cause or remaining runtime.

Defaults are visible in reports and configurable per node:

| Policy | Default | Meaning |
| --- | --- | --- |
| Monitoring | disabled until enrolled | Passive evaluation only |
| Low reported percentage | 20% | Device estimate, not independently measured charge |
| M6 / single-cell voltage warning | 3.60 V | Conservative application policy |
| M6 / single-cell critical voltage | 3.50 V | Conservative application policy |
| Unknown hardware profile | no voltage thresholds | Do not assume battery chemistry |
| Voltage decline | 0.20 V/hour | Sustained observed slope, not one sample |
| Expected telemetry silence | 6 hours | Missing evidence, not proven outage |
| Recent node observation | 3 hours | Visibility, not current RF reachability |
| Alert cooldown | 60 minutes | Eligibility between episodes; delivery disabled |
| Readiness path | 24 hours, 3 responses | Repeated evidence, never a guarantee |

The voltage defaults are **not manufacturer safety limits**, calibration or a
universal shutdown threshold. Recovery requires fresh evidence: voltage at least
0.10 V above the rule threshold, percentage at least five points above its limit,
or decline less than half the configured rate. Missing/partial/stale telemetry
never resolves an existing low-power alert. An existing episode is deduplicated;
opened/recovered transitions and maintenance suppression are persisted. There is
no Telegram sender in this release; delivery remains explicitly disabled pending
separate credential configuration and an approved controlled test.

## Local commands: no transmissions

Use your actual observer scope, shown by diagnostics; on station-host it is
`radio:!10000001`. Quote node IDs. `mesh` is the existing station-host launcher; development
installs use `meshdeck`.

```sh
mesh monitor --scope 'radio:!10000001' configure '!10000002' \
  --set enabled=true --set critical=true --set solar=true --set 'profile="thinknode-m6"'
mesh monitor --scope 'radio:!10000001' show --days 7
mesh monitor --scope 'radio:!10000001' alerts
mesh monitor --scope 'radio:!10000001' stations
mesh monitor --scope 'radio:!10000001' path '!10000001' '!10000002' \
  --label 'Rook to Solar' --rf-required
```

For maintenance, set `maintenance_until` to a future Unix timestamp; zero ends
maintenance. `enabled=false` stops new evaluation for that node without erasing
old alerts. No web configuration writes are exposed. In the terminal, open
**8 / Network → Power · critical nodes · local alerts**. The summary refreshes at
most every 30 seconds and retains the existing expandable diagnostic panels.

A field annotation requires explicit coordinate consent. Substitute your actual
position and trace ID; it records operator-provided position, not GPS verification:

```sh
mesh monitor --scope 'radio:!10000001' field '!10000002' \
  --latitude LATITUDE --longitude LONGITUDE --consent-location \
  --trace DIAGNOSTIC_ID --label 'Porch test' --configuration 'Pocket V2 walk'
```

Unlinked outcomes are `unconfirmed` or `operator-reported-response`; they never
become protocol-verified exchanges. Default privacy is `private`. A linked trace
must match this scope and destination. No private radio configuration or keys
are copied: `configuration` is an operator-supplied descriptive label only.

```sh
mesh monitor --scope 'radio:!10000001' drill --label 'Outage drill November'
# Deliberately initiate any desired tests yourself using that same session label.
mesh monitor --scope 'radio:!10000001' drill --finish DRILL_ID
```

The drill records a time window and label; it does not disconnect internet,
change radios or send tests. Internet-independent transport still requires
actual evidence. ACKs and timeouts do not prove successful routes or outages.

## Reliability, geography and privacy

Health uses seven days of tests. A healthy indication requires at least three
responses, at least 80% of settled tests responding, and a response inside the
configured recent window. Three or more settled tests below 50% responses mark
degraded evidence; pending tests are excluded. Fresh visibility alone remains
unknown. Power problems and stale observations are separate indicators. Route
change counts compare complete known forward paths; no universal SNR rating is
invented. Three consecutive nonresponses after at least three previous responses
produce a local route-degradation alert; three responses can resolve it.

Readiness shows designated nodes and paths, evidence age, repetition and RF-only
verification separately. The current protocol cannot establish RF-only provenance
for an entire route, so that requirement remains unverified even after successful
LoRa reception. MQTT and unknown transport stay distinguishable.

Historical map segments require actual recorded endpoint positions within the
hour before a successful test. Missing intermediate positions leave gaps; current
cached positions never substitute for historical test positions. Lines are
reported route segments, not proof of coverage between points. Three unconfirmed
field tests for a destination identify a measurement gap for investigation, not
a recommended repeater site. Terrain predictions remain deferred.

Coordinates and identities are private. The web branch supplies redacted exports;
local CLI JSON is a private owner report. No coordinates go to public tile or
geocoding services. Keep coordinate-containing local reports private.

## Storage, limits and rollback

Migration is additive and idempotent: `monitor_policies`, `monitor_alerts`,
`monitor_alert_events`, `monitor_stations`, `station_receipts`, `readiness_paths`,
`field_tests`, `outage_drills`, plus indexes. Existing observations receive a
station receipt association; existing data is not rewritten or deleted.

All history is retained indefinitely. Views offer 24h, 7d, 30d and 90d windows;
automatic retention/compaction is deferred to avoid discarding baseline evidence.
Monitoring reads at most 50,000 telemetry samples and 5,000 route tests per view;
coverage uses at most 10,000 observation rows. Limits are included in reports.
The last-low event is drawn from the retained source sample set, even outside
the selected graph window; alert episodes persist independently. Changing a graph
window does not change current telemetry freshness. Very large histories may require indexed rollups later.

Take consistent SQLite and source backups, test on a copied database, verify no
active sweep/request/shell work, then restart the existing daemon once. No radio
settings change. Older versions ignore the additive tables; rollback code while
retaining the current database. Never overwrite newer history with the backup.

## Future Extension Points

`observations.py` owns ingestion; `monitoring_storage.py` owns policies, alerts,
annotations and station metadata; `power.py`, `intelligence.py` and `coverage.py`
produce read models; terminal and web render those models. Station IDs default
to radio scope and do not hardcode Rook. Candidate same-packet groups retain each
station's reception and SNR/RSSI; packet IDs are not cryptographic identities.
Secure authenticated remote ingestion, enrollment and delivery acknowledgments
are deliberately deferred rather than opening a new production write boundary.

A future disabled-by-default notification worker can consume alert transitions
and enforce delivery cooldowns after approved credential setup/testing. Battery
profiles, archive/rollup policies, explicit power telemetry, terrain datasets and
field-location capture can extend their respective layers without replacing the
radio owner or UI. Repeater prediction needs calibrated measurements and trusted
terrain/antenna data, beyond the evidence-gap report in this release.
