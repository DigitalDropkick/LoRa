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
- On ser3d, a bounded transient user-systemd job works, but the full sandbox probe
  fails closed because `/usr/bin/bwrap` is absent. No arbitrary command execution
  was enabled there.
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
  **not enrolled** and is not independent evidence of portable ownership.

## Pending / limits

- Operator compares/enrolls the portable public key through direct Bluetooth.
- Operator installs bubblewrap on ser3d and passes the actual isolation probe;
  only then explicitly enables execution.
- Physical portable-to-window command receipt and return RF response remain
  **untested**. No synthetic packet was injected into the live radio or service.
- Existing ping/agent **dispatch** is tested; their complete live RF/provider
  paths remain untested. No LLM calls were made by this work.
- Existing physical-radio reconnection was observed after the controlled service
  restart. Deliberate USB unplug/replug under load was not performed.
- No delivery guarantee, exactly-once guarantee or cryptographic replay guarantee.
  Firmware source audit and request ledger limits are in the security document.

Current deployment: routing installed and running; **remote shell execution disabled**.
