# Reading Pocket radio evidence

Pocket History reads the private station index in a read-only transaction. Its timestamps describe saved observations. A successful refresh can include older data. Check both the refresh time and the latest measurement before interpreting silence. The historical view cannot establish that a receiver is listening now.

## USB reception and normalized LoRa observations

A USB receiver event and its normalized LoRa observation can describe one reception. Both journal entries remain available. The packet count uses USB events only. If the USB event has not arrived yet, a normalized row alone adds no USB reception.

The version 1 writer adds an optional `packet_ref` table and an index for looking up preceding packets. The reader also opens older version 1 databases. The strongest link uses the event sequence within the same installation and survey. The normalized key must contain the same survey and event sequence. The original packet, receiver, arrival, radio time, transport and recorded link evidence must agree. The phone may use zero for a missing packet ID in the normalized observation.

For older archives the reader checks for exactly one event and one normalized observation with matching scope, original packet ID, receiver, origin, time and link evidence. It checks at most 32 simultaneous candidates. Ambiguous or conflicting results remain unlinked. Arrival is the phone's original receive time, even if the normalized observation was stored later. A replay of the same original can add a previously missing event sequence without replacing the retained block or changing its signature.

The path comparison follows radio measurement time within one installation, survey, receiving radio and packet origin. Equal timestamps use the journal cursor. Paging, display order and filters do not constrain this lookup. It skips ineligible rows and reports when 32 prior candidates were insufficient. A change in a known relay byte or consumed hop count is evidence that the observed forwarding path changed. A zero relay byte is unspecified. Neither a byte nor an RSSI measurement identifies a relay. RSSI and SNR describe the receiving radio's last link.

## Receiver coverage and clocks

Open the whole Pocket recording to see **Phone health** in Explore or the
terminal. Pocket RC4.41 records one operating sample about every 30 seconds
against one active listener, usually BLE. The summary belongs to that
recording only. Time, site or address filters hide it. Older recordings can
have no samples. Large gaps limit what a peak temperature or CPU figure can
establish. CPU usage describes the Pocket process over matched elapsed
intervals. The battery reading comes from Android and can depend on device
calibration. These diagnostic receipts never increase radio observation counts.

Power and noninteractive counts use only samples with a known value. Missing
values are labeled separately. They describe individual checks during a run.
Use the callback evidence for the delivery state of a particular advertisement.
The current field retains Android's reported sign and units. When every sample
contains both readings, a charge change of at least two percentage points
opposite the median current sign triggers a calibration warning. This is a
consistency check only. Changes in load and rounding can affect it too.

A valid final receipt can report insufficient measurements. Check the listener
interval and cache counts before interpreting an empty measurement window.

Saved surveys now show whether the receiver survey requested GPS and how many
handset fixes have reached history. Opening one complete survey in Explore or
the terminal adds elapsed time and the first and last measurement offsets.
A request can yield zero fixes. Check the last successful sync and the phone’s
last saved fix before interpreting a gap. A missing or conflicting request
stays unknown. An open survey has no final count. The reader never counts a
packet's attached position or its normalized copy as another handset fix.
These counts include stored fixes before map quality checks. No coordinates
or operator notes are copied into the summary.

A source's first and last times follow the clock selected for filtering.
When those bounds differ, the original journal range appears separately.
Elapsed gaps and the number of clock minutes containing measured data always
use the original measurement timestamps. A gap may include deliberate pauses.
Select one installation for timing if session identifiers collide. Date or
address filters narrow the selected rows and suppress whole-survey GPS details.

## Receiver route

Fresh USB map markers require matching session receiver metadata, an enabled GPS session, a nonlocal origin, supported transport, explicitly non-MQTT reception, valid signal measurements and a paired handset fix. The fix must be within 15 seconds of the radio measurement and between zero and 15 seconds old at phone arrival. Invalid coordinates, mock fixes and invalid accuracy are excluded. The route API returns exclusion counts for candidates considered by the route query. A private backfill without matching receiver session metadata may show handset fixes and no reception markers. The graph depicts the receiver. Each source is capped at 10,000 displayed points.

## Isolation evidence

Choose one installation and survey. A survey ID shared across installations requires an installation selection. The phase report uses the complete available survey, independent of page and address filters. The all-address count covers saved BLE advertisements with RSSI. Per-interface traces use only selected target and reference addresses with valid signal readings. A partial archive can leave some or all of a phase missing.

* Intervals include their starting measurement time and exclude their ending time. A receiver-moved marker flags the whole trial and does not split a phase. The open final interval waits for its next marker.
* Raw sample counts, median dBm, minimum, maximum and signed changes relative to the initial baseline use all selected readings. Plot points are arithmetic means for occupied seconds relative to phase start, with their sample counts. The plot retains the first 180 seconds and flags omitted later points. Summary statistics cover the full closed interval. Missing seconds stay empty.
* Support requires a 30 second interval, three occupied epoch-aligned ten-second bins and no gap over 30 seconds, including both edges. Last-reading lag over 30 seconds is stale. The reference warning is descriptive and uses fresh baseline and phase medians even when support is limited. A shift of at least 6 dB in two or more distinct references triggers a simultaneous change warning.
* A planned cue cannot verify movement. A correction provides an operator timestamp. Missed steps stay excluded from confirmation. Corrections and undo records append to the original markers. Sealed trials accept further edits only. The reader preserves raw times alongside effective times.

Open a phase and tap its plot, or use the elapsed-second slider and the keyboard.
The readout shows the selected traces, mean RSSI and sample count. An empty second
has no point or connecting line. Hide and restore traces using their checkboxes.
Use `python -m meshdeck.pocket_history --session SESSION --phase-traces` to print
the same per-second comparison. Add `--installation INSTALLATION` when needed.
The terminal key `[1]` refers to the first listed series for that phase. Missing
cells remain explicit. Run `node scripts/test-pocket-phases.cjs` with Playwright
available to exercise the web controls using only synthetic data.

## Continuity and recovery

The paired Pocket writer verifies cursor order and gaps before committing each batch. A missing earlier sequence must have a corresponding later removal in the captured journal. A failed transfer retries after the last committed batch. Manual archive imports leave the live checkpoint alone. The next routine refresh rebuilds the derived Home daily counts using Eastern measurement days. Exact evidence links follow the latest measured reading, even for delayed arrivals. Association and baseline records remain unchanged.

For a staging check, use a private copy of the index and original archives. Compare row counts, original signatures, installation cursors, Home assignments and the SQLite integrity check. Repeat the import and require zero new journal rows. Retain the previous reader, writer and consistent index backup before a rollout. The additive version 1 layout permits a reader rollback without resetting any cursor. Protect newer correction receipts if reverting the writer. A writer predating the append-only merge may replace newer context when replaying old snapshots.

The focused synthetic checks run from their respective repository roots.

```sh
# MeshDeck
PYTHONPATH=src python -m pytest -q tests/test_pocket_history.py tests/test_home_signals.py tests/test_radio_history_integrity.py
# Pocket
python3 -m unittest discover -s tests/e2e -p 'test_*history*.py'
```

These checks exercise local fixtures. They do not verify a real radio path, a physical movement, field data completeness or a production rollout.

## Optional recent handset sample

A station operator can request an aggregate from the installed Pocket history release. MeshDeck never runs the helper, reads a key, opens a connection to the phone or changes the survey. No request means no preview. The sampler runs under the station user's existing private sync configuration.

```sh
python3 -B -Es "$HOME/.local/share/dd-pocket-history-releases/current/preview.py"
```

Append `--watch` for at most eight samples spaced 15 seconds apart over two minutes. Ctrl+C stops early. Each sample covers the previous minute. It reports query round-trip latency, counts, most recent measurement times and permitted signal extrema. The Android field and receiver session counts describe open journal records. Native Wi-Fi beacons can arrive independently. Cached Wi-Fi rows, receiver fixes, packet journal rows and status records are context only. The presence of a packet journal entry alone does not establish fresh RF reception.

In Pocket History, open **Check for a private handset preview** and select **Read latest preview**. The terminal equivalent is `python -m meshdeck.pocket_history --preview`. Either reads the station file once. Recheck explicitly to see a newer sample.

The reader accepts only a bounded, owner-private aggregate. It suppresses data on disconnect, clock uncertainty and expiry. Group freshness uses Pocket's source windows of 20 seconds for native Wi-Fi, 30 for BLE, 45 for Bluetooth Classic and 90 for managed Wi-Fi. A sample itself expires after at most 30 seconds, even when a source has a longer freshness window. The stale status disappears two minutes after the last check. The most recent expired file can remain on disk until the next explicit request. It is never imported or counted as history. Existing station sync remains authoritative.

Run `PYTHONPATH=src python -m pytest -q tests/test_pocket_preview.py` to check expiry, empty and disconnected states, malformed inputs and privacy boundaries with synthetic data.

## Acer relay and versioned interpretations

If the authorized phone connection belongs to the Acer relay, use its existing private
configuration. From the installed relay directory run `python3 -B -Es sync.py --preview`
or `python3 -B -Es sync.py --preview-watch`. This is a separate lock and an explicit
request. The relay forwards the bounded aggregate over the existing pinned station
connection. The receiving helper validates the fields and freshness before replacement.
A failed relay may leave an older aggregate until expiry. No new port or phone key on the
station is needed.

A complete rollout needs compatible copies of the Pocket history writer, radio rules,
index and preview modules, this project's `pocket_evidence.py` beside the relay, the
updated private receiving helper and reader package. Check them together on copies first.
The reader continues to support version 1 history. When a rule revision finishes indexing,
the relay includes the completed revision in the publication version even if the cursor
holds. An interrupted pass keeps the previous completion marker. Repeating an unchanged
publication must add zero observations. Preserve the ordinary sync checkpoint when reverting.

## Reading a session

Web session details and `python -m meshdeck.pocket_history --session SESSION` report
fresh measurement counts separately from the latest example per source, address and
receiver. Classification totals use up to 512 such examples. Current verified registry
matches require an exact interface. These counts cannot estimate the number of physical
devices. A median shown with an individual record uses up to 256 measurements in the
five minutes through the selected observation with the same source, session, receiver
and radio identity. Older formats are evidence for their own readings only.

A linked, closed, version 1 capture summary can establish registered time, callback
and insert counts, queue pressure and callback-to-commit delays. Wall-clock endpoints
can shift while elapsed time remains valid. Cache entries and local adapter rows stay
separate. Missing or inconsistent receipts cannot establish coverage. Registration time
does not measure RF airtime. A closed receipt contributes no additional observation.

For supported BLE receipts the reader also displays the requested mode for each
registration and any known scan outages. These describe application requests and
detected failures. Missing telemetry leaves upstream losses unknown.

A private replay can introduce a packet reference without moving the journal cursor.
The publication version includes the ordered packet-link digest, causing a one-time
republish on migration. A historical USB and normalized pair may be linked using
unambiguous session evidence even if the original omits the receiver. The relay requires
an explicit matching receiver on the USB original before publishing a new map position
or packet. A later contradiction does not erase a pre-existing station receipt.

## Native Wi-Fi channel timing

Open **Saved native Wi-Fi reports**, a native observation, or its whole survey.
The terminal equivalent is `python -m meshdeck.pocket_history --native --page 0`.
A sealed channel report has the requested seconds, reported listening milliseconds
and final state. This timer starts when the local capture tool announces readiness.
It cannot measure over-air losses. Beacon timestamps can fall outside that interval.
The record shows the signed offset from the nearest edge and preserves the sample.

Only verified files from the same installation, capture and frequency can supply
timing on a row. A session can include channels with no observations. The session
view lists timers for whole linked captures, even with other filters applied.
The file view can also show captures with no linked rows at all. Captures without
timing receipts retain unknown listening time. A cancelled report stays cancelled
even if its elapsed time exceeds the request. No sidecar adds a beacon, advances a
phone cursor, identifies a client or assigns a site.

## BLE delivery counts

Two Android scan registrations can report the same reception with different
measurement ticks. A closed version 1 capture with `ble_overlap_version` 1
separately counts exact repeats and probable overlaps. The latter must have
opposite registrations, matching complete data, address and receiver metadata,
at most 5 ms measurement skew and at most 250 ms callback separation. Pocket
pairs a delivery at most once. This is a bounded estimate. It cannot prove the
number of distinct over-air transmissions. The terminal and web report reject
inconsistent counters. Both preserve historical rows and warn on older mixed
delivery receipts without overlap accounting. Older sessions without a receipt
have unknown registration coverage. Use the retained count for sample support.
