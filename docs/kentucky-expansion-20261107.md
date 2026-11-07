# Kentucky aerial expansion — 2026-11-07

Status: staging. Current production remains the verified `f56d67b` release.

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
Archive verification, actual edge imagery, browser previews and live acceptance
remain pending.

## Release and rollback

Staging: `/home/ddropkick/meshdeck-map-expansion-20261107`.
The original release at `~/.local/share/meshdeck/map-releases/kentucky-20261107`
remains available. Installation will use a new versioned directory and an atomic
map pointer switch, followed by a coordinated web-only restart after checking
that no sweep or radio request would be interrupted. No database migration is
required. Terminal main, daemon ownership, MQTT settings and the shell bridge
are independent of this update.

Final archive sizes/checksums, deployment commit, GitHub branch, service acceptance
and rollback commands will be recorded after validation.
