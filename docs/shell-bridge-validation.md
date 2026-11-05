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
  These are Acer isolation results; they do not establish ser3d sandbox readiness.
- At initial deployment on ser3d, a bounded transient user-systemd job worked,
  but the full probe failed closed because bubblewrap was absent. The subsequent
  authorized installation and target validation are recorded below.
- Staged **ser3d's actual modified daemon**, applied hooks twice (second pass
  unchanged), and exercised routing with mocked execution/transmission:
  `!sh uptime`, malformed `!shx`, uppercase prefix, bare prefix and NUL input
  never reached the AI/ping handlers; ordinary ping and Rook messages each reached
  their existing handler once. This used no provider calls or RF transmission.
- Backed up existing source edits and service definition before modification.
  Installed only additive modules/scripts/docs and narrow hooks in three files.
  Reloaded via targeted TERM of the verified MainPID, allowing the
  existing `Restart=always` unit to restart after its configured delay.
- After restart: meshdeck.service active/running, IPC ping `pong`, bridge health
  error empty/queue empty, physical radio connected as `!cba00f77` with unchanged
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

## Follow-up: bubblewrap installation on ser3d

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
- One combined output-flood/timeout test on ser3d confirmed capture capped at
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
Only after that confirmation, the key was enrolled for `!bd63d91c` and local
destination `!cba00f77`, with fingerprint
`76d2192dbcb55c3adcaa02e45551c5535d8538024cd3496752be302c930f3e00`.

`shell_bridge enable` then passed its real target isolation probe and reported
`configured_enabled=true`, `execution_enabled=true`, and `sandbox_ok=true`.
The configuration file is owned by ddropkick with mode 0600. Bridge health reports
no error and an empty queue; IPC ping returned `pong`; service MainPID 441987 and
NRestarts=2 remained unchanged. The MQTT reply-policy check reports safe.

No incoming command was fabricated and no RF packet was transmitted during local
activation. The operator's next test is a physical DM to Rook Radio `!cba00f77`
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
- On ser3d, staged the exact package changes before touching live modules.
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
  owner 448697, physical node `!cba00f77` connected, IPC ping `pong`, controller
  error empty and queue empty. Enrollment fingerprint is unchanged; execution and
  sandbox verification remain enabled. Radio settings/service definition were
  not changed. PIDs are inspection-time evidence only.

Ready RF examples: `!sh scripts` and `!sh run hello Addam`. Actual RF script
receipt/response still requires the portable-radio test; no synthetic request
was injected into the live bridge. Later script edits need no daemon restart.
