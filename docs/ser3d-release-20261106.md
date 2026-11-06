# SER3D combined shell and network diagnostics release

This release consolidates the authenticated shell/cockpit branch, the existing
SER3D runtime additions, and the Network Diagnostics upgrade on `main`.
It retains the shell branch's original commits and complete regression suite.
Runtime-specific MQTT proxy, agent response, ping and reconnect handlers are
preserved. Radio settings, shell enrollment, scripts and service definitions
are not changed by the code upgrade.

## Open the live application

On SER3D as `ddropkick`:

```sh
~/.local/bin/mesh --socket "$HOME/.local/state/meshdeck/meshdeck.sock" ui
```

Press **7** for Shell or **8** for Network. Close and reopen existing terminal
clients to load the new interface. Traceroutes remain deliberate user actions,
with a shared cooldown and no automatic sweep. Hardware RF acceptance remains
for the operator; service and UI checks do not prove an RF round trip.

## MQTT credential loading

The previously embedded broker credentials are now loaded from
`/home/ddropkick/.config/meshdeck/mqtt-proxy.json` when the radio worker starts
its MQTT proxy, including reconnection. The file contains exactly `username`
and `password` string fields, must be owned by the service user, and must have
private permissions (0600). Symlinks and oversized files are rejected. Missing
or invalid credentials leave the proxy disconnected; there is no embedded
credential fallback. Values are never logged or forwarded through the socket.

The owner explicitly approved moving the existing values into this private
host-only file. Values and broker settings were kept unchanged. No credential
file or private configuration belongs in Git; `.gitignore` also excludes that
filename. Rebuilding on another host requires separately provisioning its
private credentials and existing shell enrollment. Do not paste secrets into
commands, issue reports or GitHub.

## Backup and rollback

The private pre-upgrade source archive and SQLite backup on SER3D are in:

`/home/ddropkick/mesh-bridge-backups/network-diagnostics-20261106-164832`

The SQLite backup was created through SQLite's backup API and passed quick_check.
The source archive preserves the complete dirty deployment before this upgrade,
including its old embedded credential code; keep that archive private. The
protected-file manifest covers service configuration, shell enrollment and
installed scripts without exposing their contents.

A code rollback requires an explicitly authorized service stop/restart and
restoring the prior source archive. Keep the history database in place: the
new diagnostics tables are additive and can remain inert. Do not restore the
old database merely to roll back code, because doing so would lose new history.
The private credential file can remain; the old adapter ignores it. Preserve
all current shell scripts, enrollment and radio configuration.

## Validation and publication

The combined suite includes shell authentication, execution isolation,
script management, cockpit RPCs/UI, and the diagnostics tests. Integration
found and fixed a compatibility issue: diagnostics UUID/timestamp decoration
now applies only to relevant packet/request events, preserving the original
sanitized shell-event shape.

The [original staging record](network-diagnostics-validation.md) documents the
initial 73-test diagnostics pass and deployment discovery. That record describes
the pre-deployment stage; this release is the subsequent owner-approved
consolidation. Repository-wide lint/format checks still have the previously documented
baseline issues. The lockfile now matches package version 0.3.0 and declares
`paho-mqtt==2.1.0`, which was already installed in the live environment but
missing from project metadata. No existing dependency version was upgraded.
`uv lock --check --offline` passes.
