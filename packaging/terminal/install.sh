#!/bin/bash
# First install only. Never displace a station, change its settings or replay old jobs.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
die() { printf '%s\n' "$*" >&2; exit 1; }
(( EUID != 0 )) || die "Run as the station user, without sudo."
[[ $(uname -sm) = "Linux x86_64" ]] || die "This build requires Linux x86_64."
./runtime/bin/python3 -I -B -c 'import meshdeck.cli, meshdeck.ui, meshtastic.serial_interface, sqlite3'
if [[ ${1:-} == --check ]]; then
    ./runtime/bin/python3 -I -B -m meshdeck --version
    echo "Terminal imports passed. No installation or radio access."
    exit 0
fi
app="$HOME/.local/opt/meshdeck"
bindir="$HOME/.local/bin"
cfg="$HOME/.config/meshdeck"
unit="$HOME/.config/systemd/user/meshdeck.service"
data="$HOME/.local/share/meshdeck"
state="$HOME/.local/state/meshdeck"
export XDG_DATA_HOME="$HOME/.local/share" XDG_STATE_HOME="$HOME/.local/state"
export PATH="$bindir:$PATH"
systemctl --user show-environment >/dev/null || die "Log in directly as the station user with systemd available."
for file in "$app" "$unit" "$bindir/mesh" "$bindir/meshdeck" "$cfg/radio" "$cfg/station.toml" \
            "$cfg/shell-bridge.json" "$cfg/mqtt-proxy.json" "$state/meshdeck.sock"; do
    [[ ! -e $file && ! -L $file ]] || die "Existing station file at $file. Review before installing."
done
for dir in "$data" "$state" "$cfg"; do
    [[ ! -L $dir ]] || die "Review station directory symlink first."
done
for scope in --system --user; do
    if systemctl "$scope" cat meshdeck.service >/dev/null 2>&1; then
        die "Existing MeshDeck unit. Review before installing."
    fi
done
if (( $# )); then
    radio=$1
else
    shopt -s nullglob nocaseglob
    candidates=(/dev/serial/by-id/*heltec*)
    (( ${#candidates[@]} == 1 )) || die "Expected one Heltec USB radio. Supply its exact /dev/serial/by-id path as argument."
    radio=${candidates[0]}
fi
[[ $radio == /dev/serial/by-id/* && -c $radio ]] || die "A stable USB serial path is required."
if [[ ! -r $radio || ! -w $radio ]]; then
    die "No serial access. USB device group is $(stat -Lc %G "$radio"). Check membership and log in again."
fi
if command -v fuser >/dev/null && fuser -s "$radio"; then
    die "Serial port already in use. Close its current client first."
fi
if [[ -e $data/history.sqlite3 || -L $data/history.sqlite3 ]]; then
    ./runtime/bin/python3 -I -B - "$data/history.sqlite3" <<'PY'
import pathlib, sqlite3, sys, time
src = pathlib.Path(sys.argv[1])
if not src.is_file() or src.is_symlink():
    sys.exit("Review existing history path first.")
with sqlite3.connect(src.as_uri()+"?mode=ro", uri=True) as db:
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        sys.exit("Existing database failed quick_check.")
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"messages","receipts"}.issubset(tables):
        sys.exit("Unrecognized history database.")
    for table, condition in [("diagnostic_sweeps", "state='running'"),
                             ("telemetry_collection", "enabled=1"),
                             ("outbound_queue", "state='queued'")]:
        if table in tables and db.execute(f"SELECT 1 FROM {table} WHERE {condition} LIMIT 1").fetchone():
            sys.exit("Review existing active jobs before installation.")
    dest = src.with_name("pre-terminal-"+str(time.time_ns())+".sqlite3")
    dest.touch(mode=0o600, exist_ok=False)
    with sqlite3.connect(dest) as out:
        db.backup(out)
        if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            sys.exit("Backup failed quick_check.")
    print("Existing history backed up and verified at",dest)
PY
fi
mkdir -p "$bindir" "$cfg" "$state" "$data" "$(dirname "$unit")" "$(dirname "$app")"
mkdir "$app"
cp -a runtime/. "$app/"
ln -s "$radio" "$cfg/radio"
install -m 700 mesh "$bindir/mesh"
ln -s mesh "$bindir/meshdeck"
install -m 600 meshdeck.service "$unit"
systemctl --user daemon-reload
systemctl --user enable --now meshdeck.service
if [[ $(loginctl show-user "$(id -u)" -p Linger --value) != yes ]]; then
    loginctl enable-linger "$(id -un)" || echo "Login persistence still needs approval." >&2
fi
for _ in {1..45}; do
    if [[ -S $state/meshdeck.sock ]] && "$bindir/mesh" --timeout 2 --json health >/dev/null 2>&1; then
        "$bindir/mesh" --json info | "$app/bin/python3" -I -B -c '
import json, pathlib, re, sys
info = json.load(sys.stdin)
node = info["local_id"]
if info["demo"] or not info["connected"] or not re.fullmatch("![0-9a-f]{8}", node):
    sys.exit("Station identity is not verified.")
with pathlib.Path(sys.argv[1]).open("x") as cfg:
    print("[station]", file=cfg)
    print("local_node_id =", json.dumps(node), file=cfg)
    print("[transmitters]", file=cfg)
    for name in ("responder_enabled", "responder_followup_enabled", "responder_roundtrip_dm_enabled"):
        print(name, "= true", file=cfg)
    print("auto_probe_enabled = false\nauto_nodeinfo_enabled = false", file=cfg)
' "$cfg/station.toml"
        "$bindir/mesh" health
        echo "USB handshake complete. Run ~/.local/bin/mesh now or mesh after logging in again."
        echo "Verify an actual ping from a second radio. Receipt of a reply is separate from submission."
        loginctl show-user "$(id -u)" -p Linger
        exit 0
    fi
    sleep 1
done
die "Installed but no confirmed handshake. Check systemctl --user status meshdeck.service and mesh health."
