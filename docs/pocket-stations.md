# Managed station receipts and controlled walks

The private GET-only observatory and terminal read sibling histories under
`pocket-history/receivers/<name>/history.sqlite3`. The separate, owner-installed
Pocket receiver validates two source archives and writes the per-phone index.
The observatory has no upload API. The original primary phone sync and Home
membership remain separate. Rows can occur in both views. Never add their totals.

Use **Field history → History source** to choose one receiver. **Refresh receipts**
reads the station again. The recording end, last fresh measurement, number of missing
earlier slices in the latest series and time of receipt answer different questions.
A recent receipt does not prove the next recorder is active. An out-of-order backlog
can contain older observations. Compare phone indicators if data is stale.

For a controlled comparison, keep both receivers still. In **Compare a walk between
receivers**, choose A and B. Carry one item only. Mark the start of one minute at A,
then a minute at B, then another at A. Marks are Eastern time and can also be entered
afterward. Save a local copy before closing the page. Wait for both uploads to cover
the last minute. Enter the measured B minus A clock correction if available. Check
sensitivity to clock uncertainty and repeat with a stationary reference.

Each stop is a half-open minute. Within each shared 10-second bin the view computes
median RSSI at A minus median RSSI at B for one exact address, also matching frequency
for Wi-Fi. It reports the median of those differences and per-receiver median absolute
deviation (MAD). It compares each end stop with the middle stop. A reference subtracts
its corresponding changes from those values. Two shared bins per stop is a display
minimum, no statistical confidence guarantee. Wi-Fi cache, unsupported records, time
conflicts, large wall clock changes, invalid strengths and unpaired bins cannot supply
contrast. Similar changes in several devices are ambiguous. Wi-Fi evidence describes
the broadcaster. No automatic naming, joining, ownership or membership change occurs.

Terminal examples use synthetic receiver labels and timestamps.

```sh
python -m meshdeck.pocket_history --stations
python -m meshdeck.pocket_history --collector alpha --surveys
python -m meshdeck.pocket_history --walk alpha beta 2026-01-03T10:00 2026-01-03T10:02 2026-01-03T10:04
```

Each station archive includes original private data. Keep the profile, recordings,
identifiers, marks and results on authorized equipment. Pausing delivery on the
handset is independent of the local recorder. Stopping the intake service leaves
phone archives queued. Restoring the previous web build leaves both databases intact.
