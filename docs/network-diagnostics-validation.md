# SER3D diagnostics staging record — 2026-11-06

Historical staging record: initially validated in isolation. The subsequent
owner-approved deployment is recorded in [the combined release record](ser3d-release-20261106.md).

## Locations and safe preview

- SER3D stage: `/home/ddropkick/LoRa-diagnostics-20261106`
- Branch: `feat/network-diagnostics`, based on SER3D `main` at `213843d` plus
  the complete inspected, uncommitted shell/cockpit implementation.
- Development mirror: `/home/astro/Projects/meshdeck-ser3d-diagnostics`
- Stage `.local/diagnostics-upgrade.patch`: only this task's changes relative to
  the dirty deployment snapshot. Do not mistake the full Git diff against
  `213843d` for this task's diff: it also contains pre-existing owner work.
- Stage `.local/diagnostics-files.json`: expected original and resulting hashes.
- Stage `.local/network-diagnostics.svg`: synthetic UI preview, not live RF data.
- Stage `.local/validation-requirements.txt`: frozen dependency export used by
  the isolated staging environment. No production environment was updated.

On SER3D, preview without connecting to any real radio:

```sh
cd ~/LoRa-diagnostics-20261106
PYTHONPATH=src .venv/bin/python -m meshdeck --data-dir .local/demo --demo
```

Press **8** for Network. Select a simulated node and Trace to populate a result.
Use explicit `--demo` and the isolated data directory shown above. Production
uses the existing `~/.local/bin/mesh` launcher; that launcher was not replaced.

## Deployment differences discovered

The live `~/LoRa` checkout is `main` at `213843d`, tracking `origin/main`.
There were six modified tracked modules: `cli.py`, `connection.py`, `daemon.py`,
`radio.py`, `storage.py`, and `ui.py`, plus shell/cockpit docs, scripts and ten
helper modules. All were preserved. Initial and final SHA-256 comparisons found
no changes to the original inspected source/docs/scripts during this work.

The installed package reports `0.3.0` but imports directly from
`/home/ddropkick/LoRa/src/meshdeck`. Editing that source would affect subsequently
started clients/workers; staging was therefore placed in a separate checkout.

System service `meshdeck.service` runs as `ddropkick`, working directory
`/home/ddropkick/LoRa`, with `/home/ddropkick/.local/bin/mesh daemon`,
`Restart=always`, and a ten-second restart delay. The private Unix socket is
`/home/ddropkick/.local/state/meshdeck/meshdeck.sock`, mode 0600.
The daemon owns one Session/worker radio connection. Newline-delimited JSON RPCs
and normalized events use that socket. The deployed shell work already provides
bounded per-client fanout, snapshot updates, and the Shell tab; these improvements
were retained, not replaced. Shell authentication and execution helpers are
byte-identical to the inspected source.

The live socket handshake and local `ping` RPC passed. It reported `connected=true`,
83 cached nodes, `mqtt_proxy=connected`, and available shell status. Service PID
remained **451386** before and after. No additional RF request, serial opening,
config change, service restart, enrollment change, or production database
migration was performed. No raw live payloads or private data were copied into
this report. The handshake does not prove the hardware exchange path is healthy.

The existing daemon has no `diagnostics_version`; the enhanced client blocks
traceroutes through that legacy protocol. After an approved upgrade, the daemon
advertises version 1 and owns persistent cooldown/request tracking. Existing
non-traceroute controls and shell permissions retain their current behavior.

## Validation actually performed

- Baseline suite before edits: **35 passed**.
- Final local staging suite: **73 passed in 18.46 seconds**.
- Final SER3D staging suite: **73 passed in 19.80 seconds**.
- New modules/tests Ruff checks passed; their formatting checks passed.
- Wheel build: `uv build --wheel --offline` passed, producing
  `dist/ddk_meshdeck-0.3.0-py3-none-any.whl` locally.
- `git diff --check` passed. Incremental patch and changed-file set reviewed.
- `./scripts/validate.sh` was run and stopped at inherited Ruff findings.
  Repository-wide Ruff still reports the **same 21 pre-existing errors**.
  Full format validation also fails on inherited formatting in existing modules.
  These unrelated formatting issues were not rewritten.
- `uv lock --check --offline` fails on the pre-existing stale lockfile (package
  metadata still differs from `pyproject.toml`). Runtime/development dependencies
  were not upgraded and the lockfile was not rewritten.

New deterministic coverage includes direct and asymmetric multi-hop paths,
quarter-dB values/zero/sentinels, absent and invalid arrays, unknown intermediates,
ACK-only/duplicate ACKs, failure then late response, out-of-order and duplicate
responses, endpoint and scope correlation, packet ID reuse, concurrent waiters,
MQTT/LoRa/unknown attribution, freshness versus cached visibility, private
persistence and old ten-column message writers, cross-connection cooldowns,
invalid timeout rejection, offline CLI review, a real Unix-socket simulated
radio daemon exchange, background persistence without a UI, and Textual rendering
at 80×24/120×42 plus status/age/hop/distance/session interactions. Tests never use
the live daemon or real radio. No shell execution was invoked in the daemon test;
its bridge was a stub.

## Files changed by this task

| Files | Purpose |
| --- | --- |
| `src/meshdeck/diagnostics.py` (new) | Evidence allowlist, decoder, correlation, five additive SQLite tables, cooldown |
| `src/meshdeck/diagnostics_ui.py` (new) | Network panel, route diagrams, filters, history and comparisons |
| `src/meshdeck/storage.py` | Additive schema and event ingestion hook |
| `src/meshdeck/connection.py` | Canonical events, owner-side reservation and non-consuming trace waiters |
| `src/meshdeck/radio.py` | Request metadata/IDs and transport/hop evidence |
| `src/meshdeck/daemon.py` | Advertise diagnostics protocol version; no shell-handler changes |
| `src/meshdeck/ui.py` | Network tab/shortcut, trace navigation and active session label |
| `src/meshdeck/demo.py` | Simulated return route/SNR and recipient identity |
| `src/meshdeck/cli.py` | Offline diagnostics review and trace session label/timeout validation |
| `tests/test_diagnostics.py` (new) | 38 additional deterministic tests, including parameterized cases |
| `README.md`, `docs/architecture.md` | Entry points and integration notes |
| `docs/network-diagnostics.md`, this record (new) | Semantics, operational workflow, migration and proof limits |

## Approved deployment and rollback boundary

No deployment has occurred. Before applying the incremental patch, review it,
verify its expected original hashes, make a source backup preserving all dirty
and untracked work, and take a consistent SQLite backup. Close old UI clients.
Apply to the existing checkout only after approval; do not replace it with a
clean Git checkout or install the staged wheel over the current environment.
The additive tables are created when the new Store first opens the selected
history database. No existing table needs alteration or deletion.

A coordinated service restart is required to load the new worker and daemon
protocol. It remains subject to explicit owner approval. Keep the same service,
launcher, socket, data directory and radio configuration. Run the read-only
socket check again after deployment before any separately approved RF test.
No branch was pushed and no release was created.

Rollback restores only the seven modified source modules from the deployment
backup and restarts under owner approval. New diagnostics modules/tables can
remain inert; do not delete the database or historical rows. Prior shell/cockpit
work must remain in the restored files. Before any deployment, no rollback action
is required: production is unchanged.

Unverified: actual traceroute delivery/SNR against physical nodes with this code,
physical endpoint timing and firmware-specific behavior, RF-only end-to-end
routing, and a causal effect of antennas/repeaters. The previously reported
DD Mobile 1 result and repeated ACKs were user-provided observations, not
reproduced here. Older ephemeral Activity evidence cannot be retroactively
recovered by the new tables. Full-path MQTT exclusion is unavailable, so the
interface deliberately does not claim any verified RF-only route.
