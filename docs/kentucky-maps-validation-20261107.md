# Kentucky offline maps — validation and release record

Status: **deployed and live acceptance passed on 2026-11-07**.

## Scope and preservation

The web branch retains the terminal owner's `5d6a1b2` changes to relayed
observations, responder behavior, the 120-second traceroute timeout and remote
PKI helpers. The terminal `main` branch and `/home/ddropkick/LoRa` remain separate
from `/home/ddropkick/LoRa-web` and `feat/meshdeck-web-observatory`.
Implementation work is on `feat/kentucky-offline-maps`.

The map catalog, bounded authenticated archive reads, locally bundled renderer,
fullscreen controls, aerial labels, terrain shading and distance/profile tool
introduce no radio requests or database migration. Source downloads use fixed
public regional extents. Positions and observed routes retain their existing
privacy and provenance controls. No coverage simulation or equipment catalog is
included in this release.

## Confirmed staging validation

- 285 tests passed; affected-code Ruff checks, JavaScript syntax, frozen lockfile
  validation and the Python wheel build passed. One existing Starlette/httpx
  test-client deprecation warning remains.
- SER3D staging: 61 focused tests passed, with one optional Node.js math check
  skipped because Node.js is absent there; the same check passed on the Acer.
- Synthetic imagery checks cover aligned warps, tile offsets, alpha boundaries,
  preservation of real black pixels, source date precedence, virtual mosaic
  gaps/overviews, explicit source-overview selection, ordered multiprocessing,
  worker-error propagation and both Phase 3 STAC asset conventions. Transfer tests
  reject ignored ranges, oversized/truncated streams and changed remote objects;
  unsafe catalog filenames are rejected before opening local files.
- A wide-area native imagery render exposed excessive staging memory use. Only
  the affected staging builders were stopped. Explicit source-overview selection
  fixed it; a test spanning zooms 7/13/17/20 peaked at 154,740 KiB RSS. Subsequent
  native workers were approximately 125–210 MB. Production service PIDs remained
  unchanged, and live cached IPC continued reporting Rook connected.
- Desktop, tablet and mobile Chromium previews passed layer switching,
  fullscreen/restore, terrain profiles and no horizontal overflow. Observations
  in those previews are simulated; the map data is real. No external asset or
  location requests were observed. WebGL-unavailable fallback was checked.
- All three completed regional aerial archives loaded at maximum stored zoom.
  Georgetown and central Lexington were checked visually. A mobile basemap selector
  width issue found during screenshot review was corrected and all three layouts
  passed again, including a minimum readable selector width assertion.
- MapLibre 6.16.0 and pinned dependencies: npm audit reported zero vulnerabilities.
  The wheel contains bundled map code/assets, not databases or imagery archives.
  Changed-file secret-pattern checks found no credentials; private runtime
  files and downloaded datasets remain excluded from Git.
- Production and staging FastAPI, Starlette, Uvicorn and AnyIO versions match.
  The validated bounded-range behavior needs no production dependency upgrade.

## Data release

All nine archives passed `pmtiles verify` and full-file SHA-256 hashing.
Sizes, hashes, source URLs, acquisition windows and extents are recorded in
[the public release manifest](maps-kentucky-20261107.json). Total installed data:
**116,559,814,935 bytes (116.56 GB / 108.55 GiB)**, excluding raw build inputs.

| Coverage | Final size | Stored zooms |
| --- | ---: | --- |
| Kentucky streets | 0.43 GB | 0–15 |
| Kentucky terrain, five archives | 96.04 GB | 0–16 |
| Georgetown–Lexington aerial corridor | 4.09 GB | 7–18 |
| Georgetown native-detail aerial | 13.61 GB | 7–20 |
| Central Lexington native-detail aerial | 2.39 GB | 7–20 |

Georgetown and central Lexington retain 3-inch input sampling; the connecting
corridor uses approximately 1-foot preparation sampling. Final Web Mercator pixel
spacing varies with zoom and latitude. Reprojection and final lossy WebP compression make these viewing
products, not lossless survey originals or claims of 3-inch positional accuracy.

The two southern-border terrain crops contained data only through zoom 16 despite
an upstream header claiming 17. The staged headers were normalized and verified;
no finer measurements were manufactured. Sparse terrain tiles use available
parent tiles when rendering.

## Deployment and rollback

Pre-release source archives and a consistent SQLite backup are retained privately
on SER3D at `/home/ddropkick/mesh-bridge-backups/kentucky-maps-20261107-182820`.
The SQLite backup passed its integrity check. Its baseline records 138 diagnostic
request IDs, terminal/web commits, sweep states, daemon PID and protected
configuration hashes. No credentials are copied into source archives.

Pre-release web commit: `091f968cdfd3285c5878369ab0ec2c2bdd2a4fef`.
Pre-release terminal commit: `5d6a1b2`.
The fresh pre-install backup `history-preinstall-20261107-203115.sqlite3` also
passed integrity checks and retained all 138 baseline tests. No active or paused
sweep or unexpired diagnostic deadline was present at that check.
Runtime deployment commit: `727500a5b9ba6b61a5d546a8a4e6eec4b6cce114`.
The subsequent release-record commit changes documentation only; the production
web checkout is fast-forwarded to that same published commit without another restart.

Installed map pointer: `/home/ddropkick/.local/share/meshdeck/maps`, pointing to
`/home/ddropkick/.local/share/meshdeck/map-releases/kentucky-20261107`.
The nine immutable archives were hard-linked from validated staging on the same
filesystem, avoiding another 116.56 GB copy. Raw inputs and staged archives remain
available. Approximately 179 GiB was free after installation.

Only `meshdeck-web.service` was restarted, after another idle-sweep/deadline check.
Live acceptance through `https://argon-box-1.tail384ba4.ts.net:8443/` confirmed:

- All nine map layers and their exact installed sizes are exposed to the authorized
  Acer. Root, catalog and state requests returned 200; a bounded PMTiles read
  returned 206 with the correct header. Unbounded reads returned 416 and `If-Range`
  returned 412. Responses remained private/no-store.
- Unauthenticated loopback requests returned 403 and web POST returned 405.
  The backend listens only on `127.0.0.1:8765`; existing Tailscale Serve 8443 routes
  there, and Funnel remains disabled. No security policy was changed.
- The browser suite passed again against the actual Tailscale service at desktop,
  tablet and mobile sizes, including all three full aerial archives at maximum
  stored zoom, terrain profiles, fullscreen, readable controls, no page/map errors,
  no horizontal overflow and no external requests.
- Rook remained connected, MQTT remained connected, and daemon PID `655276`
  remained unchanged. Web PID after restart was `693150`; measured web memory was
  approximately 98 MB during browser acceptance, within its existing 256 MiB limit.
- All 138 baseline test IDs remain present. Both source checkouts are clean;
  terminal `main` remains `5d6a1b2`. Protected daemon/web configurations and MQTT
  credential hashes are unchanged. The installed terminal CLI loads successfully.
- Read-only shell status reports enabled execution, a working sandbox, zero queued
  commands and the retained ledger. No shell command or live RF test was sent.

GitHub delivery uses `feat/kentucky-offline-maps` and the existing separate
`feat/meshdeck-web-observatory` branch, with a normal fast-forward and no force-push.
The terminal/default `main` branch remains separate. The public data manifest is
committed; the 116.56 GB archive set and private runtime state are not.

Rollback switches only the clean web checkout to its recorded rollback branch
and restarts `meshdeck-web.service`:

```sh
cd /home/ddropkick/LoRa-web
git status --short  # Stop and preserve any new local work before proceeding.
git switch rollback/kentucky-maps-20261107
sudo systemctl restart meshdeck-web.service
```

That branch retains `091f968cdfd3285c5878369ab0ec2c2bdd2a4fef`.
Keep the current database and newly collected
observations. The map directory can remain installed because the older web code
ignores it. Neither the daemon nor terminal requires a restart.

## Proof limits and Future Extension Points

Physical iPad/Safari/GPU behavior and new live RF exchanges are outside automated
acceptance. No radio configuration, telemetry cadence, Tailscale rule or MQTT
credential change is part of this work. Aerial dates and terrain source precision
vary; detailed imagery does not establish RF reachability.

The map catalog remains separate from ingestion, historical diagnostics and
transport evidence. A future proposed-repeater layer can retain equipment,
antenna heights, gain/loss and terrain-model assumptions separately from measured
links. Such estimates will require model validation and field comparisons.
