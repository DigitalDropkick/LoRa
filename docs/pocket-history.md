# Pocket History in the Observatory

## Environment evidence

**Pocket History → Explore → Whole survey** distinguishes a final recorder receipt from the range retained in a period export. Check the latest measurement for each source separately from the last successful sync. Check **Phone health** for coverage and optional motion hints. Missing samples, delayed boundaries, tilt and clock changes limit conclusions. **BLE readings during native Wi-Fi** requires actual overlapping holds. Sparse or interrupted holds are inconclusive.

A selected Wi-Fi original can carry BSS Load. If the optional private replay tables are present, the reader checks the original signature, session, member digest, offset, measurement time and frequency before presenting the archived report. Each reported station count concerns only that BSS. Repeated advertisements can represent one report. Platform caches retain their cache label. An element list cannot supply utilization. Missing coverage, absent elements and zero values remain distinct.

Use the same private index for the terminal. Run the following on an authorized host.

~~~sh
python -m meshdeck.pocket_history --folder "$PRIVATE_HISTORY" --record "$RECORD_ID"
python -m meshdeck.pocket_history --folder "$PRIVATE_HISTORY" --installation "$INSTALL" --session "$SESSION"
~~~

Older v1 databases continue to work. Optional period, environment and change tables are produced by the private Pocket writer and offline replay tools. A clipped slice does not replace an authoritative header. Preserve the preceding snapshot and complete any paused reindex on a staging copy before publication. No radio operations or automatic changes to trust, Home expectations or site membership are part of this reader.

**Home signals → Compare three stops** needs independently confirmed movement times. Keep the same reference fixed and review all three windows before drawing conclusions. **Map → Pocket routes** uses phone fixes and fresh USB events. A dotted origin guide and a relay byte cannot establish the intermediate route. Signal strength belongs to the last received link. Normalized packet copies do not add another reception.

Open **Pocket History → Explore**, or **More → Pocket History** on a narrow screen. Filter by Eastern date or range, source, classification, site, receiving radio or survey. Choose Find a survey for a list ordered by start time. Opening **Whole survey** clears date filters and retains installation and session identity, so earlier radio timestamps do not hide replayed packets carried in a later survey. Raw evidence opens on demand. The route uses measured receiver fixes and fresh USB packet markers. Handset fix totals, mirrored LoRa observations and eligible station positions have separate meanings.

**New to baseline** groups exact measured identities by source and address within the selected site. Registry and expectation editing remain in DD Pocket. A first recorded appearance is an observation with current coverage. Repeated or unknown identities carry no automatic ownership or security judgement.

The read-only web process uses the existing Serve policy. It opens the Pocket history v1 SQLite index under `~/.local/share/meshdeck/pocket-history` or the private `pocket_history_directory` web configuration setting. The Pocket repository owns the index writer and optional timer integration. Opening the tab does not open the serial receiver, contact the phone, or modify station observations.

The private index retains installation-scoped journal IDs and original compressed records. Source coverage includes all handset fixes, the original USB packet, its observation representation and locally stored diagnostic rows. The established station importer continues to select fresh, non-MQTT packets with qualified receiver fixes. Receiver coordinates and last-link RSSI describe reception at the receiving radio.

Validation uses `PYTHONPATH=src pytest -q` and `tests/test_pocket_history.py`. The web release directory retains hash-checked preimages of the files it replaces. Its `publish.py rollback` restores the preceding Observatory files before a web-only restart. The index and original archives may be retained through rollback.

**Explore → Native survey files** opens immutable inventory, coverage, recovery and channel-hold metadata saved by the station. Each original is size-checked and SHA-256 verified before display. The station history uses SQLite rollback journaling so the read-only web worker can serve the index between scheduled transfers.

## Home signals

Open **Home signals** in the sidebar or **More → Home signals** on a phone. The chart separates a first recorded address at Home from one seen on an earlier Home date. Each date counts the exact Wi-Fi AP, BLE or Bluetooth Classic address once within its radio role. Wi-Fi combines measured native and managed observations. Each lane uses its own scale. A dash marks a day with no qualifying readings. Adjust the date and choose 7, 14 or 30 days; earlier records still determine first appearance. The view checks the station every five minutes while visible. An open comparison stays in place until you finish or refresh.

Select a day to review the corresponding interfaces. **Equipment and Home expectations** includes quiet enrolled assets and every recorded interface role, including LAN clients and LoRa nodes. Exact equipment verification, explicit personal ownership and operator-approved site membership appear independently. The current registry describes the historical address match; an enrollment conflict takes precedence.

**Compare three stops** lets an operator select one saved Home survey for one exact interface, receiver and source. The scatter plot shows the mean of actual readings in each occupied second, without drawing through gaps. Select three non-overlapping ten-second stops you performed. The comparison uses the median of measured seconds, needs at least three distinct seconds spanning three seconds per stop, and requires both legs to exceed or equal the larger of 6 dB or twice the largest within-stop median absolute deviation. This is a repeatability aid. It has no calibrated likelihood, distance or bearing and performs no enrollment. A bookmark reopens the same evidence ID and original stop times. Wi-Fi cache, aggregate-only RSSI, other stations and other sessions are excluded from the comparison. LoRa packets and receiver GPS remain in Pocket History.

The optional Pocket station writer owns the read-only view's derived daily tables. It refreshes names, confidence and membership on the next successful sync, processes late journal arrivals, and rebuilds the affected installation when site assignments change. The web process never writes registry or survey records. Use the operator-confirmed Pocket workflow to update the registry or Home baseline.

When a collection cycle rotates its BLE recorder, choose **Compare across this collection cycle** in the signal trace. This follows Pocket's explicit cycle membership for the same installation, receiver, source, Home site and exact interface. Expand **Collection cycle** to see the original session IDs and their measurement intervals. Gaps have no dots. A saved cycle comparison retains this scope on reopening. Independent recordings, ambiguous links and receipts for a different source remain separate. Earlier bookmarks continue to open their single recording.

The roster filter **Verified interfaces outside Home baseline** shows individual interfaces that still need a site decision, including quiet devices. **Confirmed mine** requires a verified, undisputed equipment association plus an explicit ownership mark from Pocket's registry or its local Home classification. Home expectations are displayed separately. To exercise the synthetic walk, launch `PYTHONPATH=src python scripts/preview-home-signals.py` in the development environment, then run `HOME_SIGNALS_FIXTURE=1 node scripts/test-home-signals.cjs` with Playwright and Chromium available. The private station browser check uses `MESHDECK_URL` and omits the fixture flag.

### Station acceptance and rollback

MeshDeck web product `4237f38` and Pocket station writer `4219fe2` were exercised on ser3d. Independent queries of original Home measurements reconciled all three radio lanes. Both the desktop and 393-pixel mobile Chromium layouts opened a real chart, the separate equipment roster, original survey selection and a measured signal trace. A synthetic controlled walk verified the three-stop arithmetic, explicit evidence threshold, and bookmark readback after reload. The MeshDeck suite passed 351 tests and the Pocket Python integration suite passed 23. The unchanged FastAPI test client emits one dependency deprecation warning.

The owner subsequently performed a near–away–return trial with the stationary OnePlus and one previously enrolled powered BLE radio. The first two stops and the return crossed a Pocket recorder boundary, reproducing the single-recording comparison limit. The original OnePlus receipts independently confirmed a shared cycle. With web product `c00eb21` and station writer `8e03641`, the three occupied-second medians and sample counts reconciled from the phone journal to the station. A new mobile-width Chromium session reopened the real bookmarked comparison. The owner operated the physical radio locally. MeshDeck rendering was tested from the Acer. These tests establish this BLE workflow only. All 352 MeshDeck tests and 24 Pocket integration tests passed. The synthetic browser test also covered the split recording, saved bookmark and gap at desktop and phone widths. Owner-specific readings and the bookmark are kept privately on the Acer.

The release preimage is `59dbaa2`. On ser3d, the following reverts the three Home signals web updates in reverse order. The helpers verify deployed hashes. For the cycle-only rollback, run just the first helper and restart the web service.

```bash
(
  set -eu
  cd "$HOME/.local/share/meshdeck-web-releases"
  python3 20261210-c00eb21/publish.py rollback
  python3 20261210-4237f38/publish.py rollback
  python3 20261210-f2f82db/publish.py rollback
  sudo /usr/bin/systemctl restart meshdeck-web.service
)
```

To roll back only cycle receipt synchronization, atomically repoint `~/.local/share/dd-pocket-history-releases/current` to `0db6670b0d22a9ca9c7da9da9c42eadc2bf2abd52c1bd0fa111dfcd5dda856df`. The writer before both Home signals releases is `fbb9379b50670866d67b12940327cd81af045f54f7ebcdab94b19cf9b972849e`. Keep the index in place so newer observations survive. The pre-update private station index backup was checked with SQLite before rollout.

## Field evidence

Pocket History → Explore shows the first and last timestamps per source and class on the selected clock. It adds the original journal range when different. Gaps use measurement time. Find a survey distinguishes GPS off from a request with zero fixes in history. Open a whole BLE survey for isolation markers and per-phase counts when its private receipts are available. The older index can still be read without markers. The USB count uses original receiver events only. LoRa observation rows remain available for inspection. Packet details separate origin, receiver, relay byte, hop budget, RSSI, SNR, MQTT and arrival phase. A path change compares eligible receptions of the same origin at the same receiver within a survey, including a predecessor on another page. A relay byte can collide. Last-link signal strength cannot locate the origin.

For a terminal view use `python -m meshdeck.pocket_history --source 'USB receiving radio' --start YYYY-MM-DD --end YYYY-MM-DD` in the MeshDeck environment. The optional `--folder` selects a private staging index. List survey start times and GPS counts using `--surveys`. Use `--session` and `--installation` for one run. Choose `--clock event` or `--clock journal` to filter by radio event or original journal time. The default is `--clock recording`. Pages begin at zero and contain up to 40 journal records. These are private historical readings. The command has no collector dependency.

Use the matching Pocket history writer for isolation receipts. A web-only reload is required for a deployed Python change. Keep the previous web bundle and writer for rollback. No collector restart or history schema migration is needed.

Select one session to see the number of Eastern clock minutes containing measurements and the longest observed interval between samples of each kind. Intervals use journal measurement time within one installation, session, source and category. A single sample has no known interval. The first and last minute may be partial. These figures exclude platform caches and say nothing about silence before the first or after the last measurement. Low counts can reflect channel changes, quiet channels or scheduled pauses. Compare the collector receipts before interpreting a gap as loss.

For a complete Bluetooth LE survey, open **BLE readings during native Wi-Fi** in Explore or select the same installation and session in the terminal. When available, the comparison uses verified timers from native captures independently anchored by a beacon on that installation. The recordings keep their separate identities. Only whole ten-second bins inside completed channel holds and one uninterrupted BLE interval count. The clock is always journal measurement time. The median counts advertisements in occupied bins. Check both the number of occupied bins and seconds before comparing rates.

The summary requires a closed recorder receipt with paired-callback accounting and matching commit and history counts. A single band can show how much BLE data was saved when every linked timer covers a complete hold on that band inside the listener interval. Only the two-band view supports comparison across bands. A completed channel hold does not confirm Wi-Fi recovery.

Partial filters and older records that lack this evidence omit the summary. An entire capture without a linked beacon cannot establish a timing match. A registered listener can miss broadcasts. Band order, screen state, traffic and workload can all affect the result.

In **Find a survey** and `--surveys`, the requested field source distinguishes Bluetooth LE, Classic, Android Wi-Fi and the earlier combined option. The label comes from a known choice in the matching survey header. Select the survey to check actual measurements and coverage. An older header without these fields stays generic.

## Pocket routes on the station map

Open **Map → Pocket routes** beside **Nodes in view**. Choose an Eastern calendar day and
**All runs**, **LoRa + GPS**, or one start time. **Fit route** centers the receiver tracks.
**Fit guides** includes known origins. Tap a colored start time to isolate a run. On a phone,
fitting the map folds the panel away. Tap **Pocket routes** to reopen it. **Hide** clears
the overlay and returns to the previous view. A private link ending in
`#/map?pocket=YYYY-MM-DD` opens that day. **Reload day** picks up newly synchronized runs.

- Solid colored tracks have a receiver. Dashed tracks are GPS only. A line ends at a
  session boundary, an invalid point, a non-increasing timestamp or a gap over 15 seconds.
  The last fix is where recording ended. It need not be the end of a journey.
- Gold dots mark receiver fixes paired with fresh, local USB packet events. A number
  groups nearby receptions at this zoom. Tap it or use **Browse packets** to step
  through them. Select an origin to filter the dots and guides. Counts at the top
  still describe all packets in the selected runs.
- Dotted gold guides connect receiver fixes to the latest known origin positions.
  The station's observed link lines stay on their own layer. A guide cannot establish
  a relay path, direct contact, two-way communication or the origin location at that time.
  Missing origin positions stay in the list. RSSI and SNR describe reception at the
  local radio. A relay byte can match multiple radios.
- The overlay uses the existing private history and local basemaps. **Precise map**
  shares the station map's precision control. With precision off, coordinates round
  to 0.01 degrees. Turn it on privately for street-level detail. Hide the overlay
  before choosing an online map.
- The day includes runs starting that day and overlapping runs starting the previous
  day. Receiver time determines the day for a packet. Fix time determines the day for
  a GPS sample. Truncated results and unavailable packet details are flagged. MQTT,
  historical packets and normalized mirrors add no markers.

### Delivery within a survey

**Explore → Whole survey** shows four chronological portions of one verified BLE or Android Wi-Fi listener interval lasting at least four minutes. Each portion reports fresh readings, seconds containing a measurement, and the longest gap including its edges. Cache rows are excluded. A missing comparison can indicate limited history, a filter, multiple listener intervals or unreliable timing. A decline cannot establish a cause. Check fixed references, charging and operating receipts. The same measurement rule is shared with the private Pocket Sweep audit.

## Operator equipment review and signal history

The Pocket history page includes **Camera and range review**. Its private, read-only equipment endpoint accepts a single `view` filter. In the terminal, use the same history directory as the station reader.

```sh
python -m meshdeck.pocket_history --folder "$history" --equipment cameras
python -m meshdeck.pocket_history --folder "$history" --equipment setup
python -m meshdeck.pocket_history --folder "$history" --equipment claims
python -m meshdeck.pocket_history --folder "$history" --equipment range
python -m meshdeck.pocket_history --folder "$history" --equipment corrected
python -m meshdeck.pocket_history --folder "$history" --record "$id" --signal-window 60
```

A compatible Pocket sender includes only explicitly shared camera and trial facts in
`inventory-share/v1/` receipts. It omits private review notes, scope names and local-only forms.
The existing registry retains its own sharing rules. A gap in the receipt sequence withholds the
profile. Withdrawal in Pocket appends a correction. Already shared evidence remains historical.
A current verified association requires an exact, undisputed interface in that installation.
Setup AP and BLE marks remain temporary. Client association is as of the dated AP report. RSSI
from that report was measured at the AP. DHCP and an AP broadcast do not confirm an association.

The claims filter examines up to 128 saved readings per source on each approved Wi-Fi
interface. A camera type describes the transmitter's report. It cannot establish a security
role, current recording or ownership. A BSS Load count covers one advertised BSS and channel
utilization includes other activity. An explicit temporary association restriction has its own
explanation. An absent restriction leaves admission unknown. Replayed projections require
the matching original reference. An unsupported projection never rewrites a source row.

Open an individual signal reading to inspect its six-minute trace. Adjust the rolling median
window or step through measured samples. A gap breaks the line. The display keeps events and
measurement time separate. The reader compares empirical bands and log fits on held-out stops,
with a separate changed-orientation challenge. Missing profile context, a failed fit or a
historical stop cannot supply a current distance. RSSI alone cannot supply bearing.

The views use the existing read-only schema. No radio, import or service action is triggered
by viewing them. A prior reader can still open the same history. The station tests use synthetic
profiles, incomplete sequences, explicit corrections, an access guard and both phone and desktop
browser widths. Physical calibration and camera trials remain separate acceptance steps.

## Inspect retained broadcast fields

Open one authorized Pocket record, then expand **Other broadcast fields**. In a private terminal use

```sh
python -m meshdeck.pocket_history --folder "$PRIVATE_HISTORY" --record "$RECORD_ID" --fields
```

The record inspector preserves order, repeats, unknown field numbers, empty buffers and
partial tails. A named field can still contain an opaque value. Android Wi-Fi supplies a
platform-selected list. A listed channel is an advertisement. It does not establish reception
on that channel. A BLE controller can truncate an advertisement before delivery. Bluetooth
Classic supplies a discovery result. USB radio fields describe reception and exclude private
message bodies. The GPS fix, optional GNSS measurements and NMEA remain separate events.

A native Wi-Fi element list requires a matching private PCAP projection. The reader checks
the journal signature, installation, session, original file digest, frame offset, measurement
time and channel. Missing evidence falls back to the available summary. Conflicts withhold
values. Use the archived original for later decoding. Fields stay off list pages and ordinary
terminal summaries.

A saved run can contain a single source. Until the corresponding full survey header has
arrived, the reader flags that scope. Importing a private subset on the Acer retains the
exact ZIP under `original-runs/<sha256>.zip` and leaves live sync cursors alone. Back up
those private files with the history folder. Separate receiver installations have independent
journal identities. Never combine their current signal or calibration history by address.
