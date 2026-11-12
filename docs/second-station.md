# Second Listening Post (Part E — E2)

MeshDeck can combine passive RF observations and measured links from a second listening post (for example a Raspberry Pi or laptop connected to a spare Meshtastic radio over USB) without transmitting a single extra packet.

## How It Works
1. **Secondary station exports JSONL spool files (`scripts/sync-observations.sh`):**
   - Runs `meshdeck export-observations --since <last_export_ts> --output ~/.local/state/meshdeck/sync/outbox/obs-<station>-<timestamp>.jsonl`.
   - Exports only allowlisted observation and link metadata (never message text, keys, or unpositioned node coordinates).
   - If `MESHDECK_SYNC_DEST` is set (e.g. `<user>@<primary-host>:~/.local/state/meshdeck/sync/inbox/`), copies the spool file over Tailscale SSH and moves it to `outbox/sent/`.
2. **Primary station imports inbox files (`scripts/import-observations.sh`):**
   - Scans `~/.local/state/meshdeck/sync/inbox/*.jsonl`, runs `meshdeck import-observations <file> --station <LABEL>`, and moves imported files to `~/.local/state/meshdeck/sync/archive/`.
   - All imported rows are stored under scope `station:<LABEL>` so they are clearly labeled as `second_station` evidence.
3. **Inspecting stations (`meshdeck stations`):**
   - Run `meshdeck stations` (or `GET /api/stations`) to see the primary station and every imported secondary station with observation counts, link counts, and last import timestamps.

## Systemd Timers (Disabled by Default)
Unit files are provided in `packaging/systemd/`:
- `meshdeck-sync-export.service` & `meshdeck-sync-export.timer` (for the secondary listening post)
- `meshdeck-sync-import.service` & `meshdeck-sync-import.timer` (for the primary station)

Both timers are **disabled by default** and never run until explicitly enabled by the operator.
