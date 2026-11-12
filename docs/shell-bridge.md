# Direct Meshtastic shell bridge

A literal `!sh COMMAND` direct message uses the existing MeshDeck USB owner. No AI,
MQTT broker, internet or custom sending application is required for command execution.
Every reserved prefix is consumed before OpenClaw and before chat history, even
when malformed or unauthorized. Shell output also bypasses chat history.

## Installation state and discovered environment (2026-11-05)

Workstation: ddrop-acer-linux, astro, Ubuntu 24.04.5. Actual radio host: station-host,
ddropkick, Ubuntu 24.04.5, reachable as `ddropkick@100.107.203.116` (Tailscale
name argon-box-1). Runtime checkout `~/LoRa` is editable-installed
in `~/.local/share/pipx/venvs/ddk-meshdeck`.

Window node: Rook Radio / ROOK `!10000001`, HELTEC_MESH_NODE_T114,
firmware **2.7.26.54e0d8d**; USB CDC `/dev/ttyACM0`; stable path
`/dev/serial/by-id/usb-Heltec_HT-n5262_74D4947B336A6249-if00`.
Portable NodeDB entry: DD Mobile 1 / DDM1 `!10000003`, RAK4631.
Portable firmware was not independently read through its local connection.

Existing `meshdeck.service` runs `~/.local/bin/mesh daemon` as
`ddropkick`; its spawned Python radio worker is the sole serial owner. The existing
OpenClaw/ping routing, MQTT proxy, reconnect watchdog, radio settings and service
unit are preserved. The pre-existing watchdog retries at a fixed 10-second
interval; the shell bridge never opens serial or retries a failed send.

Versions observed: ddk-meshdeck 0.3.0, meshtastic 2.7.11, protobuf 7.36.2,
pypubsub 4.0.7, pyserial 3.5, paho-mqtt 2.1.0, Python 3.12.

**Execution is now enabled on station-host for the explicitly verified DDM1 identity.**
Bubblewrap was absent at discovery. On the operator's subsequent installation
request, bubblewrap 0.9.0-1ubuntu0.3 was installed and target sandbox checks passed.
The operator then confirmed the candidate key matched DDM1 through its direct
Bluetooth connection; it was explicitly enrolled and the bridge enabled.
Physical RF command/reply validation is still pending. Fresh installations still
default to disabled; the runtime never installs packages or enrolls keys automatically.

## Ownership verification and enrollment

In the standard phone/iPad application, connect **directly to DDM1 over Bluetooth**.
Open its radio configuration Security screen and copy the **public** key. Do not
copy a private key, export all configuration, or use the home node's contact entry
as independent ownership proof. Application labels vary by version; compare the
base64 public key itself or SHA256 of its decoded 32 bytes, not a channel key.

On station-host as ddropkick, obtain the untrusted enrollment candidate without another
serial connection:

```sh
cd ~/LoRa
python3 scripts/shell-bridge-control.py candidate
```

Pin the independently obtained expected public key (the input is public data):

```sh
read -r -p 'DDM1 public key from its direct Bluetooth connection: ' DDM1_PUBLIC_KEY
~/.local/share/pipx/venvs/ddk-meshdeck/bin/python -m meshdeck.shell_bridge enroll --expected-key "$DDM1_PUBLIC_KEY"
```

Alternatively compare an independently derived SHA256 fingerprint:

```sh
~/.local/share/pipx/venvs/ddk-meshdeck/bin/python -m meshdeck.shell_bridge enroll --expected-fingerprint EXPECTED_SHA256_HEX --candidate-key CANDIDATE_BASE64
```

Enrollment writes `~/.config/meshdeck/shell-bridge.json`, mode 0600, and leaves
execution disabled. NodeDB discovery never enrolls automatically. Key changes
require explicit re-enrollment. The original packet-associated key must match
on **every** request; no later NodeDB lookup substitutes for authentication.

Install the actual isolation boundary locally, then enable only if its probe passes:

```sh
cd ~/LoRa
bash scripts/setup-shell-worker.sh --install
~/.local/share/pipx/venvs/ddk-meshdeck/bin/python -m meshdeck.shell_bridge enable
```

The setup helper asks for local sudo to install Ubuntu's bubblewrap package and
runs the sandbox probe. It changes no radio/service configuration. Ubuntu may
restrict unprivileged namespaces with AppArmor: if the packaged binary still
fails the probe, leave execution disabled and investigate the distribution's
bubblewrap AppArmor profile. Do not disable AppArmor or global userns restrictions
as a workaround. No daemon restart is needed for enrollment/enable changes.

On this station-host installation, the initial probe failed with
`bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted`. The fix was to
extract **only** `usr/share/apparmor/extra-profiles/bwrap-userns-restrict` from
Ubuntu's `apparmor-profiles` package version
`4.0.1really4.0.1-0ubuntu0.24.04.9`, validate it with
`apparmor_parser --skip-kernel-load --skip-cache`, then install it root-owned,
mode 0644, at `/etc/apparmor.d/bwrap-userns-restrict` and load that profile with
`sudo apparmor_parser --add /etc/apparmor.d/bwrap-userns-restrict`.
The rest of the profile package was not installed. This profile permits bwrap
namespace setup and denies capabilities to child commands; see the
[upstream profile](https://gitlab.com/apparmor/apparmor/-/blob/master/profiles/apparmor/profiles/extras/bwrap-userns-restrict).
Use the matching Ubuntu package, not upstream's newer policy ABI.
`kernel.apparmor_restrict_unprivileged_userns` remains **1**.

`sudo loginctl enable-linger ddropkick` keeps the user-systemd worker manager
available after logout. No MeshDeck restart was needed. The downloaded package,
extracted profile, and recorded previous state are under
`~/mesh-bridge-setup-20261105/`. Neither the profile nor lingering existed before
this setup. To undo these additions, first disable remote execution, then unload
the profile with `sudo apparmor_parser --remove /etc/apparmor.d/bwrap-userns-restrict`,
move that file out of `/etc/apparmor.d/` into the setup archive, and use
`sudo loginctl disable-linger ddropkick`. Review later uses before removing these
facilities. Bubblewrap itself can remain installed; the bridge fails closed if
its required boundary is unavailable.

The preserved MQTT proxy currently has encrypted publication enabled and JSON
publication disabled. It can mirror PKI ciphertext; RF submission does not depend
on it. Both receive authorization and reply submission fail closed if enabled
uplinks could publish plaintext (encryption disabled or JSON enabled). No radio
settings are changed. This is broker-independent RF access, not a claim that no
encrypted copy can traverse the existing MQTT service.

## Messages and actual diagnostic scope

Send these as **five separate direct messages** to Rook Radio `!10000001`:

```text
!sh uptime
!sh hostname
!sh df -h
!sh printf 'hello from Linux\n'
!sh id
```

Also available: `!sh help`, `!sh status`, `!sh scripts`, `!sh run NAME [arguments]`,
`!sh more`, and `!sh more REQUEST_ID`.
Use lowercase `!sh`. Each shell starts fresh in `/work`: cwd, variables and files
do not survive. stdin is closed; interactive programs, password prompts, editors
and sudo are unsupported. stdout and stderr are merged in actual arrival order;
results report completion/timeout, exit code, partial output and truncation.

`uptime` reports a kernel view. `hostname` returns `meshdeck-worker`, and `df -h`
shows sandbox mounts. `systemctl is-active tailscaled` and
`journalctl -u tailscaled -n 10 --no-pager` execute literally but cannot access
host systemd/journals; their failures/absence of data are returned honestly.
Host diagnostics needing those resources require a separately designed helper.

The separate worker runs in a transient **user** systemd unit with 128 MiB aggregate
memory, no swap, 32 tasks, a runtime limit and control-group cleanup. Bubblewrap
creates separate user/PID/network/IPC/UTS/cgroup namespaces. Only `/usr/bin`,
`/usr/lib`, and where present `/usr/lib64` are bound read-only; homes, `/etc`
secrets, host `/proc`, `/run`, `/sys`, serial devices and privileged sockets are
absent. Fresh proc/dev and bounded tmpfs mounts provide minimal working resources.
The environment is cleared, descriptors closed, capabilities dropped and
no_new_privs enforced. There is **no unsandboxed fallback**.

Default timeout 15 seconds, one active command, queue of four, sender interval
five seconds, captured output at most 1024 bytes while draining the stream.
Replies have at most 180 UTF-8 bytes including labels, with encoded protobuf +
16-byte RF header + 12-byte PKI overhead additionally checked. One initial chunk,
at least eight seconds between packets, zero application retries, no ACK-requested
retransmission. Firmware may still make one bounded next-hop retry. Output is cached in memory for five minutes, at most 16 KiB total;
`more` selects only that key's latest eligible result or its specified ID.
Pagination delivery duplicates never advance twice and never execute the command.
Radio submission does not prove delivery; a lost page is not automatically retried.

The durable SQLite ledger is `~/.local/state/meshdeck/shell-bridge/requests.sqlite3`.
It contains bounded metadata, not commands/output; default 8192 request records.
Entries are never automatically evicted: a full ledger disables new requests.
Keep this ledger during rollback/reinstall. Clearing it loses duplicate history.
Crashes with accepted/running jobs yield uncertain state and never trigger a rerun.
Output cache is lost on restart. This is duplicate suppression, **not cryptographic
replay protection or exactly-once execution**: an old valid ciphertext never
previously seen can still be accepted. Local rx_time is an arrival timestamp.
See [the source audit](shell-bridge-security.md) for the precise trust boundary.

## Add your own scripts and run words

This is a built-in MeshDeck feature in the existing LoRa package. On station-host the
installed launcher is `~/.local/bin/mesh`; standard installations use `meshdeck`.
No second bridge, radio connection or custom sending application is introduced.

A harmless `hello` script is installed. Send separate DMs to Rook:

```text
!sh scripts
!sh run hello Addam
```

To create a new run word **locally on station-host**:

```sh
~/.local/bin/mesh scripts new health
nano ~/.local/share/meshdeck/scripts/health.sh
~/.local/bin/mesh scripts check health
```

Replace the template contents with the actions you want. For example:

```sh
#!/bin/sh
set -eu
printf '%s\n' 'Kernel uptime:'
uptime
```

Then send `!sh run health`. Add or edit scripts whenever you like: the next request
reads the new contents, with no restart or re-enrollment. An in-flight request uses
its already selected source snapshot. Create a Python template with:

```sh
~/.local/bin/mesh scripts new report --language python
~/.local/bin/mesh scripts check report
~/.local/bin/mesh scripts list
```

You can also drop a standalone `NAME.sh` or `NAME.py` into
`~/.local/share/meshdeck/scripts/`. The filename without its extension
is the run word; it starts with a lowercase letter and contains at most 32
lowercase letters, digits, underscores or hyphens. The folder and files must belong
to ddropkick and must not be writable by group/others; use directory mode 0700 and
file mode 0600. Scripts do not need executable permission. Symlinks, hardlinks,
nonregular files, ambiguous `.sh`/`.py` names and invalid UTF-8 are refused. Keep
only the script library here: at most 64 directory entries, 32 KiB per script.
`new` never overwrites an existing script; `check` checks safety and syntax without
executing its contents. `meshdeck --json scripts list` supports local tooling.
The optional `scripts --directory DIR ...` flag manages an alternate local folder;
RF requests always use the default folder above.

Arguments are parsed using shell-style quoting and forwarded as literal values:

```text
!sh run hello "hello there" "a; $(false)"
```

A shell script receives `$1`, `$2`, etc.; Python receives `sys.argv[1:]`.
Arguments do not undergo shell expansion. At most 16 arguments and 1024 argument
bytes are allowed, still subject to the much smaller RF message limit. Ordinary
`!sh COMMAND` retains its original literal shell syntax. `scripts` and `run` are
reserved bridge words; use `!sh run NAME`, not just `!sh NAME`, for the library.

Only the selected script's bounded source is copied through the private worker
pipe, sealed, and mounted read-only at `/commands/NAME.sh` or `.py`. The host script
folder, other scripts and host home directories are **not** mounted. Scripts run
under `/bin/sh` or isolated `python3 -I` in fresh `/work`; Python standard-library
modules are available, sibling imports/data and host-installed virtualenv packages
are not. Commands cannot edit the source library, enrollment or ledger remotely.
The existing authentication, duplicate suppression, timeout, output capture,
packet pacing and `!sh more` pagination also apply to scripts.

This gives you reusable local code and short run words within the existing sandbox.
A future action needing host files, network access, service control or privileges
requires a separately reviewed capability/helper for that action; placing a script
in this folder does not grant those privileges. Do not embed credentials or customer
data in scripts: script source and printed output are intentionally available to
the authorized radio user. Your personal library is not automatically committed
or published to GitHub; only the feature and templates are part of this repository.

The script-feature deployment backup is
`~/mesh-bridge-backups/scripts-20261105-170751`. To roll back just this feature,
first disable remote execution, restore `cli.py`, `shell_bridge.py` and
`shell_runner.py` from that backup's `src/meshdeck/` into `~/LoRa/src/meshdeck/`,
then restart `meshdeck.service` and re-enable after checking status. Keep the
current enrollment and request ledger. The new library module and personal script
files may remain inert. Review any later edits before restoring a backup.

## Status, stop, rollback, repeat installation

On station-host:

```sh
cd ~/LoRa
~/.local/share/pipx/venvs/ddk-meshdeck/bin/python -m meshdeck.shell_bridge status
python3 scripts/shell-bridge-control.py status
python3 scripts/shell-bridge-control.py ping
systemctl status meshdeck.service --no-pager
journalctl -u meshdeck.service -n 30 --no-pager
```

The existing unit sends application logs to `~/mesh_data/meshdeck_daemon.log`.
Avoid sharing raw existing logs: older agent traffic can be sensitive. Bridge
status exposes only bounded aggregate counters/errors; commands/output are not
logged by this bridge. CLI status checks configuration/sandbox; socket status
checks the actual daemon controller. Both are necessary for health assessment.

Disable new commands immediately without stopping mesh/agent service:

```sh
~/.local/share/pipx/venvs/ddk-meshdeck/bin/python -m meshdeck.shell_bridge disable
```

An already running command finishes or hits its deadline. To stop the entire
radio service deliberately: `sudo systemctl stop meshdeck.service` (operator
password required). This also stops existing mesh/agent radio functions.

Before modification, changed source files and the unchanged service definition
were backed up under `~/mesh-bridge-backups/20261105-135350`. To restore the exact
prior code on this installation, first disable the bridge, then:

```sh
cd ~/LoRa
cp ~/mesh-bridge-backups/20261105-135350/src/meshdeck/daemon.py src/meshdeck/daemon.py
cp ~/mesh-bridge-backups/20261105-135350/src/meshdeck/radio.py src/meshdeck/radio.py
cp ~/mesh-bridge-backups/20261105-135350/src/meshdeck/connection.py src/meshdeck/connection.py
sudo systemctl restart meshdeck.service
```

Do not restore over later operator edits without reviewing them. The original
service definition and UI were never modified; do not overwrite them. New bridge
modules can remain inert after rollback. Preserve enrollment/ledger files for
safe reinstallation. After making a new backup, `python3 scripts/install-shell-hooks.py`
is repeatable and applies only narrow anchors, preserving station-host's local bridge.
It refuses unknown layouts and does not start services. Runtime source and stock
GitHub source differ because existing local agent/MQTT changes are not published.

## Optional separate execution account / privileged helpers

The shipped boundary is the tested bubblewrap/user-systemd worker, not an
unsandboxed same-UID shell. A dedicated account is an optional separately reviewed
alternative: create a no-login `meshcmd` user with no supplementary groups, deploy
a root-owned worker outside ddropkick's writable checkout, give it its own private
work/state paths and resource-limited service, and expose only a 0600 local job
socket. Do not give it the radio or agent groups or credentials.

If using sudoers for that worker, authorize only a root-owned fixed launcher as
`(meshcmd)`, validate bounded requests on stdin, prohibit arbitrary launcher
arguments and writable code/import paths, and validate the rule with `visudo -cf`.
Never grant NOPASSWD `/bin/sh`, Python, systemctl wildcards, or arbitrary journalctl.
A later privileged action needs an independently designed helper accepting a
fixed operation, e.g. read only `tailscaled` status with no caller-supplied unit,
flags, environment or paths. Sudo inside the no_new_privs sandbox is not a route
for host privileges. No such privileged helpers or sudoers rules are installed.

## Physical RF acceptance test (operator required)

After enrollment/enable, pair the standard app with DDM1, disable its internet
(Wi-Fi/cellular) while keeping Bluetooth, and send **DM to Rook Radio !10000001**:

```text
!sh printf 'RF bridge check\n'; uptime
```

Expect `[REQUEST_ID 1/N] completed; exit=0` followed by actual output. Send
`!sh more REQUEST_ID` if needed. Capture both app response and daemon metadata
counters/ledger state without logging commands. The bridge rejects MQTT transport
and requires firmware LoRa metadata, regardless of existing MQTT proxy availability.
For a stronger isolated path demonstration, arrange an operator-controlled test
with MQTT forwarding unavailable; the implementation does not disable unrelated
MQTT services. Then send `ping` and an ordinary Rook message to verify their live
RF routes. No RF success or live OpenClaw invocation is claimed by synthetic tests.
