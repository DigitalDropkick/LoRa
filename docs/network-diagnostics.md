# Network diagnostics

Press **8** or open **Network**. Activity remains the separate live event log;
Messages, Shell, radio settings, and daemon ownership keep their existing roles.
No dashboard refresh transmits a traceroute. Select a node, save a descriptive
session label, and deliberately press **Trace selected** (or use Nodes → Trace).
All UI trace entry points use the active saved label.

The node table filters by name/ID, last-heard age (minutes), maximum cached hops,
maximum reported distance (km), and response state. Clear numeric filters to
include unknown values and older observations. Sort by name, age, hops, distance,
or state. Tables scroll horizontally; the panel scrolls vertically at 80×24.
The blank age filter includes all nodes; the summary uses a 60-minute recent
window unless an age filter supplies another window. This is a display policy,
not an offline/reachability threshold. Unknown coordinates never produce distances.
See the [observatory guide](observatory.md) for adaptive panels and F10/Expand mode.

Select a node row with Enter to compare its tests across sessions; **Clear node**
restores all destinations. Select a test row to inspect both directions and
expand its allowlisted raw evidence. The default history view uses the latest
500 requests for the current radio. Summary test counts refer to that window.
Node last-success values also refer to that window. Saved data remains on disk.

## Evidence and interpretation

- **Known** means present in the radio's node cache. This includes historical
  records. Cached last-heard timestamps contribute to the freshness display but
  their presence does not establish a new packet reception or RF connectivity.
- **Recently heard** means a reported last-heard time or locally observed packet
  falls in the selected time window. Transport can still be **Unknown**.
- **Direct indication** requires a recent observed packet marked as received
  over LoRa, no affirmative MQTT flag, and equal, valid hop-start/hop-limit
  metadata. A decreasing hop count gives **Relayed indication**. These are
  packet-level indications, not an RF-only end-to-end verification. Missing
  metadata stays Unknown; cached `hopsAway=0` is insufficient. Recent MQTT
  evidence is labeled MQTT-reported rather than direct reception.
- A **responded** test confirms an exchange with the destination at the recorded
  time. It does not establish current availability indefinitely. An ACK alone
  never enters this category. Route measurement completeness is separate.
- **Verified RF-only** remains zero/not established: the currently available
  Meshtastic packet fields do not exclude MQTT on every part of both directions.
  LoRa transport proves only reception at the observing radio. The daemon's USB
  connection, signal readings, position, or hop count cannot upgrade that claim.
- Transport labels are **Unknown**, **MQTT-assisted**, **LoRa reception; full path
  Unknown**, and **Simulated**. An affirmative `viaMqtt` or `TRANSPORT_MQTT`
  wins over a conflicting LoRa field. Missing/false MQTT metadata does not prove
  RF exclusivity. Enum values come from pinned SDK 2.7.11 (`TRANSPORT_MQTT=5`);
  numeric 2–4 are alternate LoRa transports, not MQTT.

Lifecycle: a submission without a packet ID is **unconfirmed**; SDK acceptance
with an ID is **submitted**; one or more positive routing ACKs yield
**acknowledged**. These two latter states are pending. A matched route response
produces **responded**, even when route or SNR data is incomplete. A routing error
produces **failed**, meaning that protocol error was reported, not permanent
unreachability. The deadline yields **timed-out (unconfirmed)**. A later matched
response becomes **late-response**. Responses take precedence over subsequent
ACKs/errors and duplicate responses; the first response and every received copy
remain inspectable. No automatic resend is added.

Requests match request packet ID, destination/sender, local source/response
recipient, radio scope, and observation time. Response-before-request processing
works because independent evidence is persisted. Simultaneous waiters read the
ledger rather than consuming one another's Activity events. Reuse of the same
packet ID for the same destination cannot disambiguate a delayed old reply; the
new test withholds confirmation and shows a correlation warning. All copies
remain in the evidence ledger. This is deliberately conservative.

Each worker-received event gets a stable UUID before daemon fanout. Recording the
same fanout event in multiple local clients is idempotent. Separate callback
observations, including repeated packet IDs, retain individual UUIDs and count
as separate evidence while producing one logical ACK state. No private message,
shell command/output, admin payload, key, or packet byte string is included in
this evidence. “Raw” means original allowlisted diagnostic metadata, not raw
radio bytes. Unknown SNR types become null rather than preserving arbitrary text.

## Paths and signal

Forward order is source → `route[]` → destination. Return order is destination
→ `routeBack[]` → source; the return array is already in traversal order.
Each measurement belongs to the receiving end of that link. The stored encoded
SNR divides by four to produce dB; **-128 is unknown**, and **0 is a real 0 dB**.
Other values outside the signed-byte range and nonintegers are invalid. A valid
SNR array has one more entry than its intermediate-node array. When lengths do
not match, none of that array is assigned to links; the mismatch and original
array remain visible. Missing paths cannot be called direct. A reported empty
intermediate list with a valid single SNR indicates a direct reported path.
`0xffffffff`/invalid intermediate IDs become Unknown hop. An uncached valid ID
is retained with “Unknown name”.

The diagram reports both radio links (direct = 1) and intermediate counts
(direct = 0), avoiding ambiguous hop conventions. Unknown hops or missing SNR
prevent a “complete measurements” label, but do not erase a valid response.
No coordinates are inferred for intermediate nodes. Geographic route export is
not added; the existing Positions view and `map --geojson` remain available.

Signal profiles and the chronological per-destination minimum-forward-SNR sparkline
scale to their own measured minimum/maximum. The limits are printed; `?` marks
missing measurements. There are no good/bad RF thresholds or reliability ratings.
Paths may change between tests. Node and local-radio battery, voltage, channel
utilization, TX airtime, SNR and RSSI are cache observations with units, not new
telemetry requests.

## Comparing the planned configurations

Save distinct labels, for example `Indoor/window 2026-11-06`, `Outdoor solar M6`,
and `Alfa external antenna`. Reusing a label groups tests; use a new label for a
new installation or date. Saving a session itself sends nothing. Its creation
time and request label persist. After reopening the UI, enter/save the desired
label again; no previous label silently becomes active.

Use the same destination and several deliberately spaced observations per
configuration. The table retains request time, response time/latency, state,
forward/return links, signal measurements and transport evidence. Expanding each
row exposes its exact paths. Session comparison is observational: changed
traffic, route selection, weather and other environmental conditions can explain
changes alongside an antenna or repeater. Do not infer causation from one SNR.

Offline CLI review (does not connect or transmit):

```sh
meshdeck --json diagnostics --scope 'radio:!10000001'
meshdeck --json diagnostics --scope 'radio:!10000001' --to '!10000003'
meshdeck --json diagnostics --scope 'radio:!10000001' --label 'Outdoor solar M6'
meshdeck --json diagnostics --scope 'radio:!10000001' --evidence
```

The evidence option also returns the most recent 200 ACK/route observations,
including unmatched responses; unmatched traffic is never invented into a test.
Existing old Activity logs were in memory, so pre-upgrade tests cannot be
reconstructed from the old chat database. History is local to the Store/data
folder; clients on station-host should use the daemon's same data directory to review
history collected while they were closed. A deliberately separate `--data-dir`
contains only evidence observed by that client.

Explicit CLI tracing after approved deployment:

```sh
meshdeck --socket "$HOME/.local/state/meshdeck/meshdeck.sock" traceroute \
  '!10000003' --label 'Indoor/window 2026-11-06' --wait 60
```

The daemon's owning Session reserves an atomic, persistent **30-second global
cooldown per radio**, shared across UI/CLI clients and preserved across restart.
This is a conservative application policy, not a claim about installed firmware's
limiter. Timeout is 1–300 seconds, UI default 60 seconds; CLI `--wait` retains its
30-second default. Cooldown remains consumed after an ambiguous send failure.
SDK/firmware reliability retransmissions remain possible with the existing
`wantAck=True`; MeshDeck adds no resends. Explicit daemon-owned sweeps are available through
the [observatory controls](observatory.md#controlled-sweeps); they never start automatically. Old daemons lack this contract,
so the enhanced client refuses new traces through them until upgraded. Existing
other operations retain their permissions and controls.

## Sources and duplicate ACK investigation

The official [RouteDiscovery schema](https://github.com/meshtastic/protobufs/blob/master/meshtastic/mesh.proto)
defines the four route/SNR arrays. The pinned
[Python 2.7.11 decoder](https://github.com/meshtastic/python/blob/19d066970e652a5a72a18718149b638e3473a6eb/meshtastic/mesh_interface.py)
validates array lengths, divides SNR by four, recognizes -128, and walks the
return route in stored order. The official
[traceroute guide](https://meshtastic.org/docs/configuration/module/traceroute/)
describes unknown nodes and bandwidth cost.

In the audited firmware revision,
[ReliableRouter](https://github.com/meshtastic/firmware/blob/54e0d8d0ab2ff56b3a9ce967e53f79e49af560fb/src/mesh/ReliableRouter.cpp)
can generate an implicit local ACK after overhearing a rebroadcast, alongside a
real destination ACK, and ACK repeated requests. Thus repeated request IDs in
ACK events can be normal reliability behavior. The SDK publishes each received
packet; the inspected MeshDeck adapter has one receive subscription and no
application resend in this request path. This does not establish the cause of
the specific previously observed station-host ACKs: those event captures were not
available. Comparing sender, ACK packet ID, request ID, observation UUID/time,
and transport in the new evidence view will distinguish more cases without
classifying any ACK as route success.

## Migration, validation and rollback

`Store` creates five independent `diagnostic_*` tables and indexes using
`CREATE TABLE/INDEX IF NOT EXISTS`. Existing message, metadata, receipts and
profiles schemas are unchanged. Requests store source/destination, packet IDs,
labels, deadlines and submission metadata; independently stored events contain
paths and encoded SNR, decoded into dB and derived states on review. Timeout
state is derived from persisted deadlines, including after restart. Session
creation and cooldown state are also durable. Repeated open/migration is safe.
The same private 0600 SQLite database is used and is still not encrypted at rest.
Protect diagnostic identities and observations like existing chat history.

Before an approved installation, take a consistent SQLite backup using the
SQLite backup API, preserve the complete dirty source checkout, and close UI
clients. Do not copy an open SQLite database with a plain file copy. Replacing
source and restarting the service requires explicit owner approval. Rollback
restores only the replaced source files and restarts under that same approval;
leave additive tables and all history intact. The old writer can ignore them.
No radio settings, existing daemon service definition, shell policy, enrollment,
MQTT settings, or credentials are part of this migration. The observatory upgrade
adds two more independent tables for passive observation history and explicit
sweep progress; see [current validation](observatory-validation-20261106.md).

See [the station-host staging record](network-diagnostics-validation.md) for exact
paths, test results, deployment differences and remaining proof limits.
