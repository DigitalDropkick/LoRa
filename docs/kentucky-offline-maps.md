# Kentucky maps on the private observatory

The web map retains Leaflet's existing node, historical-route and field-test layers.
A locally bundled MapLibre renderer draws a basemap underneath them. The daemon,
terminal, telemetry collector and shell bridge do not depend on the renderer or web
service. Visiting or measuring the map never transmits to a radio.

## Using the map

Open **Geographic view** and choose **Streets · dark**, **Streets · light**,
**Terrain & streets**, **Aerial & labels**, or the original coordinate grid.
**Kentucky**, **Georgetown–Lexington**, and **Fit nodes** select useful extents.
**Fullscreen map** uses browser fullscreen where supported, and an expanded layout
otherwise. Restore or Escape returns to the dashboard. Drag/pinch and the existing
zoom buttons work on touch devices. Evidence, session, node selection and coordinate
privacy controls remain independent of the basemap. Coordinates remain generalized
unless the owner opts into precise display.

**Distance & terrain** lets you choose two map points. It reports great-circle
distance, initial true bearing, and a sampled ground profile from downloaded
Terrarium DEM tiles. Clear resets the points; no planning positions are persisted.
Profiles are limited to 250 km and 257 samples, with approximate spacing displayed.
Profile lookups use terrain tiles through zoom 15 to bound browser work; finer
available tiles remain usable in the hillshade map.
Missing elevations leave gaps; they are never replaced with zero. Terrain detail
and vertical datum vary by upstream source. Tile pixels and zoom level are not
statements of survey accuracy. Profiles omit antenna heights, earth curvature,
Fresnel clearance, buildings, foliage and interference. They do **not** predict
connectivity or show a measured radio route.

Map archive bounds, dates, source resolution and installed size appear in
**Downloaded maps**. High-resolution aerial coverage is regional. Beyond it the
street basemap remains visible. Aerial photography is historical, not a live view.
Past RF routes remain evidence only at their recorded timestamps, independently
of how detailed a basemap looks.

The [November 7 expansion record](kentucky-expansion-20261107.md) and its
[archive manifest](maps-kentucky-expanded-20261107.json) document the one-mile
Georgetown border expansion and the additional central Lexington coverage.

## Data sources and privacy

* **Protomaps / OpenStreetMap:** Kentucky’s bounding rectangle and neighboring context, vector zooms
  0–15. Streets, building geometry, water, land cover, place names and other features
  available in the upstream extract. Zooming beyond 15 enlarges existing geometry.
  [Download documentation](https://docs.protomaps.com/basemaps/downloads).
* **Mapterhorn:** statewide terrain, with this release's extracted detail archives
  containing tiles through zoom 16. US sources include USGS elevation, with source resolution and
  acquisition dates varying. Shading is terrain context, not coverage.
  [Source and attribution](https://mapterhorn.com/attribution),
  [download format](https://mapterhorn.com/data-access/).
* **Kentucky Division of Geographic Information / KyFromAbove:** Phase 3 leaf-off
  imagery. Native imagery is 3 inches per pixel. The Georgetown–Lexington corridor
  is processed to approximately 1 foot per pixel; selected Georgetown and Lexington
  areas retain the native input sampling. Lossy compression and reprojection mean
  these are viewing products, not lossless survey originals. Stored dates and
  extents are in the release manifest.
  Archive metadata's `stored_pixel_m` describes the prepared source raster in its
  original projection; final Web Mercator pixel spacing varies with zoom and latitude.
  [Dataset](https://registry.opendata.aws/kyfromabove/).

The application makes no requests to external map servers, geocoders or location
services. Styles, glyphs, workers, sprites and tiles all use the existing authorized
Tailscale Serve path. Source downloads use fixed public regional bounds, never
private node positions. No map-provider account or credentials are needed. The
original CSP is preserved; the MapLibre module build uses a same-origin module worker.
Map archive reads have the same owner/device authorization as all web APIs.
No public listener, Funnel, radio control API, shell execution or new security rule
is introduced.

## Storage and reproducible tooling

Maps are **not** committed to Git. Archives, source GeoTIFFs and databases are ignored.
Pinned renderer dependencies, their bundled licenses, font/sprite hashes, download
provenance and scripts are committed. The web Python environment has no new runtime
dependency. Aerial preparation uses an isolated build environment, not production.

Default data directory: `~/.local/share/meshdeck/maps`. `manifest.json` is a mapping
from the fixed names in `meshdeck.maps.MAP_NAMES` to public metadata. Only named,
completed files published in that manifest are served. No directory browsing or
arbitrary local files are exposed. Archives must be ordinary files, not symlinks.
The containing directory can point to a versioned release directory. Use the
SQLite backup API for diagnostic backups; map installation requires no database
migration.

Each archive entry includes `title`, `description`, `kind` (`streets`, `terrain`,
`aerial`), `bounds` (west/south/east/north), `minzoom`, `maxzoom`, `resolution`,
`data_date`, `downloaded`, `source`, `attribution`, `tile_size` for imagery, and `sha256`. `/api/maps` adds the
installed byte count and a same-origin URL. Other fields are never exposed.
`GET /maps/<name>.pmtiles` requires one explicit byte range, at most 8 MiB. HEAD is
available for sizes. Conditional `If-Range` requests are rejected so a stale
condition cannot bypass the range bound and download an entire archive. Large archives are streamed in bounded chunks rather than
loaded into web-service memory. All responses stay private with `no-store`.

Build renderer assets with `npm ci --ignore-scripts` in `tools/maps`, then
`node vendor.cjs` and `python fetch-assets.py`. Font/sprite assets are pinned to the
revision recorded alongside the scripts. See `vendor/maps/NOTICE.txt` for licenses.

Download tools: `pmtiles` 1.31.2; validate its GitHub release SHA-256 before running.
Use `pmtiles extract --dry-run` to estimate any expanded region, then extract into a
staging directory with conservative download concurrency. Run `pmtiles verify`
and record SHA-256 for every finished archive. Do not expose partial files.

Example statewide street extraction (build URL availability is time-dependent):

```sh
pmtiles extract https://build.protomaps.com/20261107.pmtiles kentucky-streets.pmtiles \
  --bbox=-89.72,36.48,-81.95,39.16 --download-threads=2
pmtiles verify kentucky-streets.pmtiles
```

Terrain uses the same bounding box from `planet.pmtiles` (z0–12), plus the
intersections with `6-16-24`, `6-17-24`, `6-16-25`, and `6-17-25` (z13–17), available
from `https://download.mapterhorn.com/`. Keep the archives separate to avoid a large
extra merge copy. Their manifest bounds must reflect each actual coverage region.

For imagery, install `tools/maps/requirements-build.txt` into an isolated
Python 3.12 environment. These pins record the actual staging environment and are
separate from production's Python dependencies. The script accepts `bluegrass-aerial`, `georgetown-aerial`,
or `lexington-aerial` and a staging root containing `maps/`. It records the STAC
source catalog, retains completed intermediates for restart, processes two source
tiles concurrently by default (up to four with `--workers 4`) and creates a 512-pixel
WebP PMTiles pyramid. Native regions reference the original local COGs and their
existing overviews through a small GDAL virtual mosaic, avoiding another giant
copy and an intermediate lossy recompression. Its alpha band preserves missing
coverage. The lower-resolution corridor uses a bounded-memory physical mosaic.
The final archive is renamed only after finalization. Native COG transfers use bounded
HTTP ranges with ETag/size checks and durable restart checkpoints; an interrupted
transfer cannot be published as complete. Response headers are checked before
streaming bounded chunks; ignored ranges, redirects, oversized bodies and truncated
responses are rejected. Catalog IDs cannot escape the staging directory.
Both Phase 3 STAC asset naming conventions
are supported, with source-role and host validation. Rendering uses two spawned workers
by default (`--render-workers 1`, `2`, or `4`); each owns its raster handles, uses
aligned tile grids, and returns bounded batches to a single ordered archive writer.
Source overviews are explicitly selected before warping, with bounded GDAL cache,
dataset pools and warp memory, so a low-zoom request does not read the entire
region at native resolution. Fine zooms still read the original-resolution pixels.
The virtual mosaic uses GDAL's documented [VRT source and overview support](https://gdal.org/en/stable/drivers/raster/vrt.html).
Run the synthetic georeferencing, transparency and worker-failure checks with
`python tools/maps/check-imagery.py` in the imagery environment. Run `pmtiles verify` separately.
Budget both final and temporary storage before enlarging the fixed public bounds.
No scheduled imagery downloads or background map updates are installed.

For expansions, use a new staging directory and keep the installed release intact.
Existing unchanged originals and map archives can be hard-linked on the same
filesystem. `--prepare-only` downloads and validates source imagery without rendering.
`--reuse-archive /path/to/verified/earlier.pmtiles` copies encoded interior tiles
without another lossy compression; new edges and shared low-zoom tiles are rendered
again. Reuse requires matching source generation, profile, pixel sampling and tile
encoding, and incomplete tile sequences fail before publishing. Keep the source
catalog for each build; do not reuse an old catalog for newly expanded bounds.

The default `--reserve-gib 80` protects space for other projects. Checks run during
source preparation, periodically during rendering, and before finalization. They
budget the temporary tile stream and its final copy, not just the final archive.
Set `TMPDIR` to a directory on the staging filesystem. Concurrent unrelated disk
writes can still consume capacity between checks; a failed build remains unpublished.
The November 7 expansion adds one mile on each Georgetown edge and fills out central
Lexington using its already retained source tiles. Public bounds and measured sizes
are recorded separately for each immutable release.

The southwest and southeast terrain extractions initially retained upstream header maxzoom 17,
while `pmtiles verify` found their actual highest tiles at zoom 16. Only those staged
headers were corrected with `pmtiles edit --header-json`; tile payloads were retained
and verification repeated. This is map-file metadata normalization, not a database
migration or invented finer terrain.

## Validation and safe release

Run `scripts/validate-observatory.sh`. The map tests cover authenticated access,
range limits, missing catalogs, unknown files, symlinks, path traversal, local
styles, and deterministic elevation/distance math. For a radio-free visual check:

```sh
uv run --extra web python scripts/observatory-preview.py --maps-dir /path/to/staged/maps
PLAYWRIGHT_MODULE=/path/to/playwright node tools/maps/browser-check.cjs
```

The browser check uses simulated nodes on downloaded maps, validates desktop,
tablet and mobile layouts, fullscreen, terrain profiles, and zero external requests.
It creates temporary screenshots. A physical iPad/GPU and live RF testing remain
separate acceptance boundaries.

Before production: inspect both repositories and services; preserve owner work;
back up web source and SQLite consistently; verify the daemon PID and sweep state;
review the diff and secret exclusions. Publish validated archives and manifest
atomically, integrate the web branch with a fast-forward, and restart only
`meshdeck-web.service` when coordinated. Recheck Tailscale authorization, bounded
map reads, history counts, daemon ownership, and a browser page. The radio daemon
needs no restart. Stopping the web service must leave terminal/radio operation intact.

Rollback: return the web checkout to the recorded pre-release commit using a
separate checkout or an explicit safe branch switch, restore the previous map
directory pointer if one existed, and restart only the web service. Preserve the
new archives for diagnosis. No database rollback is required. The release-specific
validation record records actual commits, backup location and dataset hashes.

## Future Extension Points

The map catalog is independent of radio ingestion and diagnostic persistence. New
versioned regional archives can be added without altering node/route evidence.
A future proposed-repeater layer can store candidate coordinates, antenna heights,
frequency, gain, feedline losses and equipment presets separately from observations.
Terrain/propagation estimates must carry model assumptions and uncertainty, and
never become measured links or verified RF paths. Ground profiles are a foundation;
reliable propagation work also requires validated models, terrain/obstruction data
and field comparisons. No coverage simulator or hardware catalog is included here.

## Optional Kentucky NAS layer

**Kentucky** checks the NAS catalog each time it is selected. **Georgetown** and
**Lexington** return to station storage at zoom 16. **Georgetown–Lexington**
returns to the wider local area. Browsers without WebGL2 draw vector streets
with Canvas. The fallback uses a simplified style and fewer labels.

On the storage host run the following as an unprivileged account with read-only
access to the public map directory. Use the two private Tailscale IPv4 addresses
in the indicated order. The listener binds to the first and accepts only the
second. Keep port 9786 private.

```sh
python3 tools/maps/nas_server.py "$MAP_DIRECTORY" src/meshdeck/kentucky.json "$NAS_IP" "$STATION_IP"
```

Set the station dashboard's optional `nas_peer` to the NAS address and restart
the web service. The browser uses same-origin authenticated endpoints. The
station caches up to 128 ranges of at most 256 KiB apiece in memory. Treat
published files as immutable. Restart the dashboard to clear its cache after
replacing an archive. Remove `nas_peer` and restart to disable NAS access.

Use the exact archive names, bounds and source URLs in
`src/meshdeck/kentucky.json`. Copy the verified street and overview files.
For each of the four detailed terrain regions, set the source, bounding box
and name from that catalog. Use a hidden temporary file on the same volume.
Check free space on the mounted share before starting each region.

```sh
part="$MAP_DIRECTORY/.$name.partial.pmtiles"
pmtiles extract "$source" "$part" --bbox="$bbox" --minzoom=13 --maxzoom=16 --download-threads=3 &&
  pmtiles verify "$part" && mv -n "$part" "$MAP_DIRECTORY/$name.pmtiles"
```

A failed verification leaves the file unpublished. Refresh **Kentucky** to
discover newly verified regions. The statewide download covers streets and
elevation. Regional aerial archives stay on the station.

## Optional radio controls

The dashboard defaults to read-only. To enable operator access, list individual
Tailscale stable device IDs in both `allowed_devices` and `control_devices`.
An account login alone cannot authorize actions. Configure the station's
`local_node_id` and the existing daemon socket. Keep the web process bound to
loopback behind Tailscale Serve. Remove `control_devices` and restart the web
service to restore read-only operation.

The operator panel requests a preview before confirmation. Reviews expire
after 60 seconds and are scoped to the initiating device. Previewing a sweep
does not start it. Each receiver has its own paced sweep. Solar hop reads
and writes use Rook's authenticated radio link and transmit when confirmed.
The observer interface does not support the full set of Rook actions.

## Optional Google Maps

The default remains locally stored streets. **Aerial · photo only** hides street
labels and vector lines over regional imagery. **Aerial & labels** keeps names.
These choices require a completed regional archive. Reload after publication.
Radio layers are independent. Choose **Layers → Links → Hide links** to hide
the radio paths while retaining node markers.

To enable online basemaps, restrict a server key to the Google Map Tiles API
and run `python3 tools/maps/set-google-key.py` from a private terminal as the
web service user. The helper creates an owner-only file alongside the usual
web configuration in ~/.config/meshdeck. Never put the key in the repository
or a command line. The browser receives neither the key nor the Google session.
Keep Tailscale device authorization enabled.

Google Streets, Satellite and Hybrid are explicit choices. The station sends
map bounds, zoom, tile indices and style to Google. These can reveal areas of
interest. The provider receives no node records or readings. Imagery is
historical. Google responses are served with no-store and never archived.
The logo comes from the [official attribution assets](https://developers.google.com/maps/documentation/tile/policies).
On connection failure or quota exhaustion the UI returns to the previous
local selection. This requires a connection to the station.

A shared in-memory guard allows 500 upstream attempts per UTC day, including
sessions and attribution requests. It resets on service restart. Configure
provider quotas separately for billing control. To disable online access,
move the key outside the web configuration directory and refresh the page.
