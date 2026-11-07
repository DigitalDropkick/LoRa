# Kentucky aerial expansion — 2026-11-07

Status: deployed and live acceptance passed on 2026-11-07.
The previous `f56d67b` release remains available for rollback.

## Scope and storage budget

Georgetown expands one statute mile outward from each edge of its original
rectangle: approximately 34.69 additional square miles, from 58.50 to 93.19.
The fixed public bounds are `[-84.6384246348, 38.1555268416,
-84.4715753652, 38.3044731584]` (west, south, east, north).

Central Lexington fills out approximately 6.11 additional square miles from source
imagery already retained on SER3D. Its new bounds are
`[-84.5382, 38.01391, -84.47, 38.08172]`. The connecting corridor, statewide streets
and statewide terrain remain unchanged. Both native-detail archives retain 3-inch
input sampling, historical 2024 imagery, and the existing 512-pixel WebP pyramid
through zoom 20. Reprojected display pixels and positional accuracy differ from
source sampling. No new RF measurement or coverage prediction is implied.

Pre-build free space was 191.80 GB (178.62 GiB). Georgetown requires 40 additional
source files totaling 40,668,717,433 bytes; their sizes were checked through HTTP
HEAD. Eighty Georgetown originals and all twenty Lexington originals are reused
through hard links, as are the seven unchanged map archives. No old release,
source input, private history or owner file is removed.

The build uses an 80 GiB free-space reserve, including space for finalizing the
temporary tile stream. Expected final free space is approximately 115–120 GiB;
the release acceptance below will record the measured value. Four low-priority
Georgetown workers and two Lexington workers use the existing bounded raster caches
on the six-core host. No runtime
dependency, radio configuration or security policy changes are needed.

## Incremental rendering and validation

Verified previous archives supply unchanged interior tiles as their original
encoded bytes. The builder renders expanded edges and shared overview tiles again.
A four-pixel boundary margin excludes tiles near the previous crop. Reuse requires
the same profile, source generation, sampling and encoding; mismatched or missing
tile sequences fail before publication. The source catalog is retained separately
for each build. A new staging directory prevents stale work from being reused as
if it covered a larger area.

Deterministic checks cover alignment, missing imagery transparency, real black
pixels, source generation validation, ordered workers, byte-preserving interior
reuse, new-edge rendering, missing tiles and finalization space reserves.
The full repository validation passed: 285 tests, affected-code Ruff checks,
JavaScript syntax, lockfile validation and wheel build. One existing Starlette/httpx
deprecation warning remains. The isolated imagery checks passed, including the new
incremental-rendering and disk-reserve checks.

Both completed archives passed `pmtiles verify`. Real archive acceptance decoded
eight new Georgetown edge/corner locations and five Lexington locations with opaque
imagery, and confirmed five unchanged interior tile payloads per archive byte for
byte. Georgetown reused 223,369 encoded interior tiles and rendered 136,270 new or
boundary tiles; Lexington reused 42,333 and rendered 25,092.

| Native-detail archive | Previous size | Expanded size | Total tiles |
| --- | ---: | ---: | ---: |
| Georgetown | 13,606,008,935 bytes | 22,018,458,171 bytes | 359,639 |
| Central Lexington | 2,389,616,220 bytes | 3,654,346,850 bytes | 67,425 |

The expanded nine-archive map set totals 126,236,994,801 bytes (126.24 GB).
Post-build available space was 125.43 GB (116.82 GiB), with original releases and
build inputs retained. The disk reserve checks include the final archive copy.
All nine archives passed verification and full-file SHA-256 hashing. The seven
unchanged archives exactly match the previous release hashes. The
[expanded public manifest](maps-kentucky-expanded-20261107.json) records actual
bounds, sizes, source dates and hashes. Desktop, tablet and mobile Chromium
previews passed layers, fullscreen, layout, terrain profiles and maximum stored
imagery zoom with no external requests or page/map errors. Additional browser
checks loaded the new northwest corners of both regions at native display zoom;
screenshots were inspected. Preview node data is simulated; imagery is real.
The same desktop/tablet/mobile browser suite also passed against the actual private
Tailscale service after installation, with all three regional aerial layers loaded.

## Release and rollback

Staging: `/home/ddropkick/meshdeck-map-expansion-20261107`.
Private source/database backups:
`/home/ddropkick/mesh-bridge-backups/kentucky-expansion-20261107-2117`.
The consistent SQLite backup and the fresh
`history-preinstall-20261107-222141.sqlite3` both passed integrity checks and
retained all 138 baseline diagnostic IDs. No active/paused sweep or unexpired
request deadline was present at the fresh pre-install check.
The installed pointer `~/.local/share/meshdeck/maps` now selects
`~/.local/share/meshdeck/map-releases/kentucky-expanded-20261107`.
The original `kentucky-20261107` release remains intact. Installation used hard
links and an atomic pointer switch, followed by a web-only restart after another
idle-sweep/deadline check. No database migration or dependency update was needed.

Deployment validation commit: `81ea8a22a9f232d7b11bf467b7b10d4b5b31640a`.
The final documentation-only commit is mirrored into the production checkout
without another restart. GitHub delivery branches are `feat/kentucky-aerial-expansion`
and the existing `feat/meshdeck-web-observatory`; terminal/default `main` stays
separate at `5d6a1b2`. No force-push or remote history replacement is used.

Live acceptance through `https://argon-box-1.tail384ba4.ts.net:8443/` confirmed:

- All nine catalog hashes, byte counts and bounds match the expanded manifest.
  Seven archive hashes remain identical to the previous release.
- Bounded map reads return 206; unbounded reads return 416; `If-Range` returns 412.
  Responses remain private/no-store. Unauthenticated loopback access returns 403
  and POST returns 405. The listener remains `127.0.0.1:8765`, behind existing
  Tailscale Serve 8443; Funnel is disabled. Security configuration is unchanged.
- Daemon PID `655276` is unchanged; Rook and MQTT remain connected. The restarted
  web service is active with PID `705436`. All 138 baseline diagnostic IDs remain.
  The source checkouts are clean and protected configuration hashes match backups.
- Read-only shell status reports enabled execution, a working sandbox and an empty
  command queue, with its ledger retained. The installed terminal CLI loads.
  No live traceroutes, shell commands or radio-setting writes were issued.

Rollback requires a clean web checkout. Preserve any new owner changes before
switching branches. On SER3D:

```sh
cd /home/ddropkick/LoRa-web
git status --short  # Stop if this lists any local changes.
git switch rollback/kentucky-expansion-20261107
python3 - <<'PY'
from pathlib import Path
base = Path.home() / '.local/share/meshdeck'
live = base / 'maps'
old = base / 'map-releases/kentucky-20261107'
assert live.is_symlink() and live.resolve() == base / 'map-releases/kentucky-expanded-20261107'
assert old.is_dir()
temporary = base / 'maps.rollback-20261107'
temporary.symlink_to(old, target_is_directory=True)
temporary.replace(live)
PY
sudo systemctl restart meshdeck-web.service
```

Keep the current SQLite history and both map releases. Do not restore the old
database over newly collected observations. Neither the terminal nor radio daemon
requires a restart. Physical iPad/Safari behavior and new RF exchanges were not
tested during this release; imagery remains historical geographic context.

## Future Extension Points

Further regional releases can reuse retained originals and verified encoded tiles.
The imagery catalog remains separate from measured radio routes. New map data
does not introduce RF predictions, alerts, radio automation or configuration writes.
