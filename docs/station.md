# Station deployment

Install the web extra alongside the daemon release. Keep separate station and
agent users. Preserve existing station configuration, credentials and device
rules. Create ~/.local/share/meshdeck/workspace with mode 0700 and grant the
web service write access only there. The telemetry database remains read-only
for web requests. Keep a verified SQLite backup and check sweep status before
switching the daemon. Upgrade the daemon before enabling single-target Solar
traces. Launch station_questions.py as the configured non-root agent with
--station-uid set to the web user UID and OpenClaw on PATH. Peer checks use
Linux abstract Unix sockets. Never expose a network listener for this worker.

Run tools/maps/area-worker.py periodically as the station user in the imagery
build environment. Serialize it with existing native builds. It consumes one
confirmed public imagery request at a time with a 40 GiB staging reserve.
For NAS publication run tools/maps/area-relay.py STATION NAS DIRECTORY on a
trusted SSH relay. Keep SSH credentials off the web station. The NAS validates
SHA-256 before the next worker pass updates the station catalog. Save only
public Kentucky imagery. Google maps stay online. Optional spectrum summaries
can be imported from existing rtl_power CSV with tools/spectrum.py FILE.

Rollback by stopping the optional timers and questions worker, reverting the
web service source override and terminal symlink, then restarting the web
service. Use mesh-ops rollback --apply only with idle sweeps after backup.
Retain the workspace and database. No downgrade migration is required.
