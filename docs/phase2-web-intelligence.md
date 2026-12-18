# Phase 2 web intelligence release

The existing private URL and systemd layout are retained. Solar & Power is the
first new dashboard panel. Designated nodes are independently configurable through
the terminal; the web remains GET-only. Select a node and 24h, 7d, 30d or 90d to
review measured voltage, reported battery percentage, powered indications,
possible restarts and raw observation evidence. Current freshness does not change
with graph-window selection. Source-clock and transport uncertainty remain visible.

Critical Nodes & Required Links separates visibility, power evidence, completed
exchanges, repetition and RF-only verification. Local alerts have persistent
opened/recovered episodes, per-node thresholds, maintenance suppression and
cooldown metadata. External delivery is disabled; no Telegram credentials or
sender were added. The Network terminal tab includes the same passive summary.

Network Health shows seven-day response fractions with explicit settled-test
counts, median response time, route-change counts, last observations/exchanges
and station heartbeat freshness. Its table can maximize/restore. Original node
filters, experiment comparisons, route diagrams, raw evidence and exports remain.

The geographic view now uses locally bundled Leaflet 1.9.4 with an offline
coordinate grid. It makes no CDN, tile, geocoding or browser-location requests.
Historical route segments require actual recorded positions within an hour before
the test; unknown intermediates leave gaps. MQTT, unknown transport and verified
RF filters are distinct. Geographic bounds can filter the node table. Default
screen locations are generalized; exact display requires an explicit checkbox.
There is still no street/terrain basemap.

Field annotations and outage drills are local CLI metadata operations, documented
in [Network intelligence](network-intelligence.md). They never transmit or change
radio configuration. Repeated unconfirmed field tests identify measurement gaps
for investigation, not guaranteed dead zones or recommended repeater sites.

## Privacy and deployment

No new listening ports, service units, security rules or Tailscale permissions are
needed. Keep the existing loopback 8765 backend and private Serve 8443 mapping.
Core migration adds eight tables and indexes, with no deletions or changes to
existing rows; web refuses unmigrated databases. Terminal `main` and web
`feat/meshdeck-web-observatory` remain separate deployment branches.

Power JSON/CSV exports default to pseudonymous identities and omit coordinates.
Private field coordinates are always excluded, even when generalized export is
selected. Operator labels/configuration descriptions are pseudonymized by default.
CSV formula prefixes are escaped. Graph exports contain the bounded display sample
set, which preserves bucket extrema, not every unlimited historical row. The
SQLite history remains the full source and is retained indefinitely.

## Validation and remaining work

Run `scripts/validate-observatory.sh` in staging. It runs the existing suite plus
power interpretation, replay/clock handling, missing evidence, alert persistence,
maintenance/cooldowns, field consent, history-window consistency, concurrency,
readonly API, export privacy and graph-downsampling checks. The preview script
uses disposable explicitly simulated data, with no radio or production database.
Browser acceptance covers desktop, iPad-sized and phone-sized Chromium viewports,
24h/7d switching, selection retention, map evidence filters, maximize/restore,
private exports and absence of outbound third-party requests. This is not physical
Safari/iPhone, solar-panel or RF acceptance.

Deferred: external notification adapter/delivery, authenticated remote-station
enrollment/ingestion, terrain/elevation prediction, automatic archive/retention
policies, browser GPS capture, and radio-configuration snapshots. Station IDs and
per-station reception groups are foundations only; no central radio worker exists.
No live traceroutes are part of automated acceptance. An empty live M6 graph
means no retained telemetry, not a fabricated interpretation of its previous
battery incident. Hardware voltage calibration and reboot causes remain unverified.

## Future Extension Points

The backend separates allowlisted ingestion, SQLite persistence, power/routing
analysis and presentation. A future authenticated station receiver can append
station-scoped observations without owning a radio. Notification delivery can
consume deduplicated alert transitions after approval. New explicit power fields,
archive rollups and terrain inputs can extend their own read models. Both UIs
continue to operate independently, and local terminal control needs no web service.
