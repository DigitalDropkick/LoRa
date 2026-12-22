# LANWatch OpenClaw mesh watch

Run `./install` from the staged LANWatch directory on 705lite as kestrel-admin.
It checks one authorized Telegram direct chat and its matching agent, runs an
actual OpenClaw analysis, then does a Telegram CLI dry run before enabling the
timer. No live message is sent by the check. Delivery requires a working gateway,
model and bot. The timer uses 08:00 and 20:00 Eastern and can catch up after downtime.

The routing check matches the numeric Telegram owner against a private session
for the same OpenClaw account. When there are no cached direct routes, it asks
OpenClaw's SDK to resolve the configured Telegram account and direct peer binding
for that single authorized owner. Ambiguous matches stop delivery.
It reads pairing and session metadata from
OpenClaw SQLite stores when present. Legacy JSON is used only where the
corresponding SQLite store is absent. No Telegram permissions are modified.

The station process reads SQLite in read-only mode. LANWatch can read the latest
prepared measurements from /run/mesh-brief/report via its group. The sender runs
as lanwatch with its own private /var/lib/mesh-brief (0700). JSON files there are
named by Unix timestamp and retain the measurements, analysis and receipt flag.
The archive is persistent until explicitly removed. No new database, Docker, radio
or sudo privileges are needed by LANWatch. The existing gateway retains its own
permissions. The agent is prompted to avoid tools. This is not a tool sandbox.

Each turn includes the measurements nearest 12 hours, one day and seven days
earlier by Eastern wall time, within two hours. Earlier generated commentary
is excluded to avoid recycling speculation as evidence. Exact map pins and node
suffixes are removed from model input. OpenClaw can use a remote provider.
The private Telegram message includes analysis plus the original report.
No raw messages, node names or secrets are needed. The report archive starts
with the first scheduled report. Delivery failure can leave a saved report with
delivered=false. Inspect before resending to avoid duplicates.

Check `systemctl status mesh-brief@send.service` or run the non-delivering check
with `sudo systemctl start mesh-brief@check.service`. Disable future runs with
`sudo systemctl disable --now mesh-brief.timer`.

For a verified origin, place a single latitude, longitude pair in
`~/.local/share/meshdeck/brief-origin.txt` under the station account.
Otherwise the latest DDS1 self-report in the window is a provisional origin.
Never commit the house pin, resulting reports, or Telegram settings.

The report counts distinct sender and packet ID pairs by ingestion time,
excluding both local senders and packets flagged via MQTT. Missing MQTT flags
do not prove an all-radio route. Last relays are estimates from stored resolution.
New and quiet are relative to available records in the preceding seven days.
A brief outage or an ID change can affect those lists.

The terrain screen samples 0.5 to 18 km at 250 m intervals within 20 degrees
of each heading, using local HGT samples approximately every 30 m, effective
Earth radius 4/3 and 60 percent first Fresnel clearance. It tries 8, 15 and
24 m receiving masts, stopping if a path with 2 m extra margin and a possible
onward link is found. It favors a 2 m margin, then outward coverage, then
distance with bonuses for additional onward areas and margin. Onward links
use an assumed 4 m antenna and group pins by rounded 0.01 degree cells.
Pins need reports in two hourly bins and no drift above 1 km from the last fix.
Quantized positions, terrain error, trees, structures, interference, equipment
and access rights require field verification. Repeated direct indications use
equal positive hop fields. They need not coincide with reported positions.

Validate with `python3 -B -m unittest test_brief test_gateway`, `ruff check *.py` and
`systemd-analyze --user verify mesh-brief*`. Refresh checksums after edits
with `sha256sum install *.py mesh-brief* > SHA256SUMS`.
