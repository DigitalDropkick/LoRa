# Shell bridge validation — 2026-11-05

## Completed

- Current upstream baseline: `213843d`; isolated branch
  `feat/authenticated-shell-bridge`. Existing checkout on Acer left unchanged.
- Full repository suite: **86 passed in 22.68 seconds**. Includes 39 controller
  cases, 7 sandbox cases, 5 transport cases and 35 existing tests.
- After adding all-zero-key rejection, the 5 transport tests passed again.
- Final MQTT plaintext guard adds three cases; the affected controller/transport
  suite passed **47 tests in 8.85 seconds**, without repeating unrelated tests.
- New Python modules, tests and scripts pass Ruff lint and format checks.
  Setup shell script passes `bash -n`; `git diff --check` passes.
- Wheel build succeeded via `uv build --wheel --offline`.
- `scripts/validate.sh` was run; its full-repository lint step fails on pre-existing
  issues. Comparison with `git show HEAD:<file>` confirmed baseline problems in
  cli.py, connection.py, daemon.py and ui.py. These unrelated issues remain;
  do not report the validation script as passing.
- Controller cases cover pinned identity/key, missing PKI, forged node identity,
  wrong key, broadcast/wrong destination, absent/non-LoRa/MQTT evidence, invalid
  timestamps/packet IDs/UTF-8, malformed prefixes, duplicate execution and
  pagination, cache expiry/key isolation, rate and queue bounds, ledger exhaustion,
  restart uncertainty, completed-request restart suppression, failed reply,
  disabled/missing sandbox, and safe controller initialization failure.
- Actual sandbox execution on Acer: literal output/exit code, clean environment,
  hidden host paths/processes/devices/sockets, output flood bounded during execution,
  independent shell state, and timeout of a live setsid/double-fork descendant.
  The escaped descendant emitted its readiness marker and was absent afterward.
  These are Acer isolation results; they do not establish station-host sandbox readiness.
- At initial deployment on station-host, a bounded transient user-systemd job worked,
  but the full probe failed closed because bubblewrap was absent. The subsequent
  authorized installation and target validation are recorded below.
- Staged **station-host's actual modified daemon**, applied hooks twice (second pass
  unchanged), and exercised routing with mocked execution/transmission:
  `!sh uptime`, malformed `!shx`, uppercase prefix, bare prefix and NUL input
  never reached the AI/ping handlers; ordinary ping and Rook messages each reached
  their existing handler once. This used no provider calls or RF transmission.
- Backed up existing source edits and service definition before modification.
  Installed only additive modules/scripts/docs and narrow hooks in three files.
  Reloaded via targeted TERM of the verified MainPID, allowing the
  existing `Restart=always` unit to restart after its configured delay.
- After restart: meshdeck.service active/running, IPC ping `pong`, bridge health
  error empty/queue empty, physical radio connected as `!10000001` with unchanged
  firmware, and exactly one visible serial owner: Python worker PID 441374 under
  daemon PID 441371 at the first reload. A second reload loads the final MQTT
  plaintext guard. PIDs are evidence at inspection time, not durable identifiers.
- Service definition and pre-existing UI edits compared byte-for-byte to backup.
  Existing OpenClaw/MQTT/ping/reconnect implementation preserved. No firmware,
  radio settings, keys, firewall, SSH, permanent service definitions or sudoers changed.
- NodeDB public-key candidate extracted through the existing owner's IPC. It is
  not independently verified by NodeDB discovery; enrollment was completed only
  after the later operator confirmation recorded below.

## Pending / limits

- Physical portable-to-window command receipt and return RF response remain
  **untested**. No synthetic packet was injected into the live radio or service.
- Existing ping/agent **dispatch** is tested; their complete live RF/provider
  paths remain untested. No LLM calls were made by this work.
- Existing physical-radio reconnection was observed after the controlled service
  restart. Deliberate USB unplug/replug under load was not performed.
- No delivery guarantee, exactly-once guarantee or cryptographic replay guarantee.
  Firmware source audit and request ledger limits are in the security document.

Current deployment: routing installed and running; **remote shell execution enabled**
for the verified DDM1 identity. Physical RF acceptance remains pending.

## Follow-up: bubblewrap installation on station-host

At the operator's explicit request to install bubblewrap and enable the bridge:

- Installed distribution `bubblewrap 0.9.0-1ubuntu0.3` using existing sudo access.
  No sudoers changes or blanket privilege grants were made.
- First target probe failed at private-network setup with `Failed RTM_NEWADDR`.
  Installed only Ubuntu's matching `bwrap-userns-restrict` AppArmor profile after
  syntax validation. No global AppArmor restart or restriction disable occurred.
- Enabled lingering for ddropkick's user manager (previously disabled), so worker
  availability does not depend on a continuing login session.
- Actual target sandbox probe then passed. A harmless command returned expected
  stdout/stderr, sandbox hostname and exit code 7.
- One combined output-flood/timeout test on station-host confirmed capture capped at
  exactly 1024 bytes, truncation reported, and no surviving setsid/double-fork
  descendant after its readiness marker had appeared.
- `kernel.apparmor_restrict_unprivileged_userns=1`, `Linger=yes`, service active,
  IPC ping `pong`, original daemon PID 441987 and NRestarts=2 unchanged during
  this installation. No radio connection was opened and no RF messages sent.
- Before operator key confirmation: `sandbox_ok=true`, `configured_enabled=false`,
  `execution_enabled=false`, no enrolled fingerprint. The only remaining
  activation prerequisite is independent DDM1 ownership verification/enrollment.

No code changes or full-suite repetition were needed for this installation.

## Activation after direct portable verification

The operator explicitly confirmed over chat that the public key obtained through
DDM1's direct Bluetooth connection exactly matched the NodeDB candidate.
Only after that confirmation, the key was enrolled for `!10000003` and local
destination `!10000001`, with fingerprint
`76d2192dbcb55c3adcaa02e45551c5535d8538024cd3496752be302c930f3e00`.

`shell_bridge enable` then passed its real target isolation probe and reported
`configured_enabled=true`, `execution_enabled=true`, and `sandbox_ok=true`.
The configuration file is owned by ddropkick with mode 0600. Bridge health reports
no error and an empty queue; IPC ping returned `pong`; service MainPID 441987 and
NRestarts=2 remained unchanged. The MQTT reply-policy check reports safe.

No incoming command was fabricated and no RF packet was transmitted during local
activation. The operator's next test is a physical DM to Rook Radio `!10000001`
containing `!sh uptime`, using DDM1/the standard paired app with internet disabled.

## Named local scripts feature

Added script-library management to the existing MeshDeck CLI (`scripts list`,
`scripts new NAME --language sh|python`, `scripts check [NAME]`) and authenticated
RF commands `!sh scripts` / `!sh run NAME [arguments]`. The worker receives only
the selected source snapshot and mounts it read-only; the host library is not
mounted. Existing literal shell commands and security gates are retained.

- Full repository suite: **118 passed in 24.28 seconds**. Coverage includes
  library ownership/permissions, symlink/hardlink/FIFO refusal, size/entry limits,
  nonclobbering creation, syntax checking, literal arguments, selected-script-only
  visibility, read-only script source, descriptor closure, a near-limit script,
  blocked-input timeout, auth gating, duplicate suppression, pagination, bounded
  listing, and CLI management without radio discovery.
- Changed bridge/runner/library/test code passes Ruff lint and formatting checks;
  wheel build and `git diff --check` pass. The three existing cli.py line-length
  issues remain unchanged; full-repository lint is still not claimed to pass.
- On station-host, staged the exact package changes before touching live modules.
  Created, checked and executed both shell and Python scripts under the actual
  AppArmor policy. `a; $(false)` was returned as a literal argument by both.
  No serial connections or RF transmissions were involved in these smoke tests.
- Backed up replaced source and documentation plus the unchanged service unit
  under `~/mesh-bridge-backups/scripts-20261105-170751`. Verified source hashes
  still matched before replacement; observed no accepted/running or queued jobs.
- Replaced only cli.py, shell_bridge.py and shell_runner.py; added shell_scripts.py.
  Created the private `hello.sh` template through the installed CLI at
  `~/.local/share/meshdeck/scripts/hello.sh`; its syntax check passed.
- One controlled daemon reload: final observed MainPID 448694, sole visible serial
  owner 448697, physical node `!10000001` connected, IPC ping `pong`, controller
  error empty and queue empty. Enrollment fingerprint is unchanged; execution and
  sandbox verification remain enabled. Radio settings/service definition were
  not changed. PIDs are inspection-time evidence only.

Ready RF examples: `!sh scripts` and `!sh run hello Addam`. Actual RF script
receipt/response still requires the portable-radio test; no synthetic request
was injected into the live bridge. Later script edits need no daemon restart.

## Shell cockpit, safe telemetry, and starter pack (2026-11-05)

Implemented the Shell tab and local RPCs in the existing daemon/cockpit, with
sanitized audit events, named-script shorthand, read-only host telemetry, node
radar/filter/quick-DM, and message metadata/history/unread improvements. See the
[operator guide](shell-cockpit.md) for use, telemetry semantics and rollback.

- Full repository suite: **155 passed in 36.75 seconds**. This includes
  authenticated shorthand/normal script dispatch, sanitized audit/RPC behavior,
  local queue bounds, telemetry whitelist/cache/probe limits, real local sandbox
  read-only injection and descriptor closure, byte/chunk bounds, preserved
  history, stalled IPC clients and UI actions. Existing auth/replay/dedup,
  timeout/escaped-descendant cleanup and output-flood tests remained passing.
- An additional live cockpit check exposed a Textual focus race: switching from
  a focused Nodes table could immediately switch back to that hidden pane.
  Fixed by releasing old pane focus before tab activation. Strengthened the
  regression test; all **4 cockpit tests passed in 8.39 seconds** afterward.
  No further full-suite rerun was needed for this focused UI correction.
- Ruff passed for the new modules, updated bridge/runner/daemon/radio/UI/storage,
  tests and installer. `git diff --check` and `uv build --wheel --offline` passed.
  Full-repository lint/format remains blocked by six pre-existing lint issues
  (three in cli.py, three in connection.py), verified against the previous
  commit. No dependencies were upgraded. A direct no-isolation build attempt
  lacked Hatchling; the repository's offline isolated build succeeded.
- On station-host, backed up source/docs/service and SQLite history under
  `~/mesh-bridge-backups/cockpit-20261105-174002`. Checked source hashes before
  installing, and verified no accepted/running jobs. Applied the daemon changes
  to a staging copy while comparing ASTs of the existing agent, ping and
  reconnect handlers. The merge helper is idempotent. Local MQTT/agent code and
  credentials were not copied into the GitHub checkout.
- Installed 13 source modules and the five mode-0600 starters. Existing
  `hello.sh`, enrollment configuration and service definition hashes remained
  identical. `mesh scripts check` passed for hello, mesh, net, pwr, svcs, vitals.
- One controlled service restart succeeded. Inspection-time MainPID **451386**,
  sole visible serial owner **451389**, node **!10000001** connected, MQTT proxy
  connected, IPC ping `pong`, no bridge error, queue empty. Socket status reports
  `execution_enabled=true`, `sandbox_ok=true`, six scripts and unchanged pin
  fingerprint prefix `76d2192dbcb5`; the full pin comparison marks one node PINNED.
- Ran the **installed Textual cockpit against the actual daemon socket** with a
  temporary local UI history store. Key 7 opened Shell; selecting each starter
  and pressing Enter executed it through `shell_test_script` in the real sandbox.
  Every result had exit 0 and exactly one labeled LoRa preview chunk. Output
  lengths: vitals **71 B**, pwr **33 B**, net **63 B**, mesh **65 B**, svcs **55 B**.
  Local output stayed out of the audit/Activity stream. No RF send was requested.
- On the actual target, a harmless boundary script verified mode **0400**, write
  denial, snapshot size below 8 KiB, no host home/systemd sockets/radio device/sysfs,
  only loopback in its network namespace, `NoNewPrivs: 1`, and no inherited file
  descriptors above stderr. The staging telemetry snapshot was **1207 B**.

Target dependency observations remain Python 3.12, MeshDeck 0.3.0,
Meshtastic 2.7.11, Textual 8.2.8, protobuf 7.36.2, pypubsub 4.0.7,
pyserial 3.5, paho-mqtt 2.1.0, and bubblewrap 0.9.0-1ubuntu0.3.

Limits: power currently reports UNKNOWN because usable UPS measurements are not
exposed. Tailscale UP is interface/IP presence; WAN checks one TCP destination;
MQTT checks a listener. DDM1 RSSI can remain unknown until a packet exposing it
is observed. These are operational observations, not end-to-end service proofs.
Live OpenClaw/ping RF exchanges and a portable DDM1 shell request/response are
still **pending physical RF validation**. Source preservation and synthetic
routing tests do not establish live agent or RF delivery. Send a separate DM
`!sh .vitals` to Rook Radio `!10000001` from the paired portable app with its
internet disabled to start that test.
