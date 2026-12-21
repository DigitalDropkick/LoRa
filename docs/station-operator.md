# Station operator

This opt-in Linux deployment delegates routine administration of a USB station to a local agent gateway. MeshDeck keeps its existing system service, private station socket and exclusive USB session. The helper never opens the serial device. Its system service runs as the station owner with no new privileges. A separate systemd path handles one fixed request to restart the collector. There are no new sudoers entries, serial groups, web ports or shell commands over RF.

## Operator workflow

Use the full command `/usr/local/bin/mesh-ops` or `~/.local/bin/mesh-radio admin` from the authorized gateway. See [the agent handoff](../packaging/operator/OPERATOR.md) for examples. The gateway must authenticate the owner. The helper checks Linux peer credentials and the gateway's systemd control group. It cannot distinguish people or individual conversations inside that gateway. Treat every process in that gateway as trusted and keep guest conversations and the file-only RF model outside it. The station owner has an independent local path. The admin socket has no command for arbitrary RPCs, code execution, changing credentials, flashing, clearing NodeDB, resetting devices or initiating a shell.

The separate chat worker retains its existing pull and reply protocol. On an enrolled operator station, contact mutation also checks the gateway group. Changing a handheld pin still requires the owner's verified contact, a paused conversation and the existing confirmation flow. Keep the chat worker file-only, do not load hooks from its checkout, and treat any edits as untrusted. The new helper does not implement guest messaging or change existing responder text.

The status command checks the daemon, USB identity, worker, poll age, receipt counts, responder settings and radio settings. Metrics show recent observations from this radio's scope. Packet hop limit is the remaining budget and can differ from the configured transmit limit. RSSI and SNR are measurements of the receiving link. A null reading is unavailable.

A settings write uses an explicit field allowlist, type and range checks, then the existing SDK preview. An unchanged value avoids a write. The daemon deliberately restores its cached config immediately after submission. Do not use that cache as verification. After a write the helper requests a managed restart and checks the new radio handshake. A failed check requires inspection before retrying. Recovery can restart an unavailable service. Before restarting, the helper checks pending operations and makes a verified private SQLite backup. Monitor backup disk usage and the review inbox. This version does not prune private backups automatically.

Solar operation requires separate PKI authority. It pins both public key fingerprints, verifies node and request IDs, authenticated direct responses, LoRa transport and timestamp freshness. It reads only the LoRa section. A write requires a fresh administrative session and changes just the hop limit of the returned section. A routing ACK alone cannot establish the result. The helper checks a fresh pinned read. The transport uses a three-hop limit for these operator requests, independent of either configured default. If the USB radio clock is stale, compare against a synchronized host. The station owner can explicitly submit a local-only clock repair via the private daemon operation `sync_local_clock` with boolean `confirm`. Validate a subsequent RX timestamp. Do not bypass freshness tests or alter stored observations.

## Radio-check measurements

For incoming radio checks, the responder uses the local receiver on direct arrivals.
On a relayed check it can use a connected Solar observer's copy from the preceding
ten seconds on the station clock. It requires a unique matching sender and packet ID,
the same destination, channel and starting hop budget, LoRa reception and fewer
consumed hops. A relay byte alone cannot identify a radio. Solar's own last hop may
itself be relayed. Encrypted direct messages may yield no secondary observation.
In that case the reply labels the local hop and the missing Solar reading. No query
goes out over the air, and the original tester record keeps the primary measurements.

## Build and release

Only pure Python application modules in `src/meshdeck/*.py` are switched. Credentials, environment, host launcher, libraries, operator service, station policy, agent worker and data are separate. Changes to these components require owner maintenance. Review any RF-originated edits before running tools or tests. Do not test a candidate against live USB.

1. Review and run `./scripts/validate.sh` in a trusted isolated checkout, then submit the exact source with `mesh-ops submit /path/to/checkout`. Submission does not run the code. The helper hashes a sorted JSON map of module filenames and contents and stores a separate snapshot.
2. As the station owner, inspect the pending digest under `~/.local/share/meshdeck-operator/inbox`. Compare every file and the file list against the reviewed and tested tree. Inspect the diff against the current approved directory. Check for edits to tests, dependencies, boot code, transmitters, worker policy and guards. Never approve a digest based only on its label or on the submitting agent's claims.
3. Use `mesh-ops approve SHA256` only from the owner account after review. The helper recalculates the digest before copying to the approved store. New approval is separate from agent authority to deploy. Keep prior reviewed builds and archive completed inbox copies privately.
4. Use `mesh-ops activate SHA256 --apply` from the operator session. The live package points at a reviewed, agent-inaccessible copy. The helper switches a symlink, triggers a restart, and checks for a new collector process and a healthy listener. It attempts to restore the prior build when activation health fails. For an intentional reversal use `mesh-ops rollback --apply` or explicitly activate the previous digest. Check `mesh-ops releases`, `mesh-ops audit` and `mesh-ops status` afterward. Rollback does not undo a radio write or restore a database.
5. Inspect `~/.local/share/meshdeck-operator/audit.jsonl` and the system journal for start, outcome and denied calls. The gateway can read the last 25 entries. A lost response can mean an operation completed. Do not resend an uncertain write.

## Initial deployment and revocation

This packaging targets the existing system-level terminal deployment with a private Python 3.12 runtime, systemd, Linux peer credentials and a separate OpenClaw user service. It needs the station's existing owner-reviewed Solar provisioner with public pins and a configured radio-chat peer. It is separate from the generic user-unit installer.

Stage `packaging/operator` privately as the station owner. Include `original/` containing the reviewed live Python modules and `candidate/` containing the newly validated modules. Run `python3 -B prepare.py`, review both digests and generated unit files, and verify the candidate against the source. Generate and check a SHA-256 manifest called `reviewed.sha256` over the reviewed inputs, generated policy and units. Run `bash install.sh` interactively as the station owner for one-time system setup, then `python3 -B activate.py` for the first transition. This installer wraps the existing account-local mesh-radio command and appends the operator handoff in the agent workspace. Retain the previous command and live tree for owner recovery. The named release switch handles subsequent Python-only deployments.

To revoke, stop and disable the operator socket, stop the operator service and restart path, and confirm the socket is gone. Disable contact administration separately before removing its gateway policy. Keep the running approved source directory while it is referenced. Do not remove or replace recordings. To reverse a release while keeping the helper available, use the rollback command above.

## Acceptance

The station owner verified a real transition from a private reviewed snapshot to a second reviewed digest. The original deployment initially failed to find the live package during its first move and recovered the prior tree. The corrected installer uses the previously checked path. A gateway request successfully read the configured hop limit and recent packet metrics. An initial negative check refused the ordinary agent process before the policy was installed. Separate peer-filter tests checked actual gateway and radio-worker control groups. The collector remained the sole observed USB holder. After a clock correction, fresh local configuration and pinned remote response verified the requested hop limits. The collector count advanced. Restart, activation and automatic recovery were exercised, with failed candidate health and intentional rollback tested synthetically. No key rotation, firmware operation, new guest responder or end-to-end radio chat was tested during this change.

## Two local collectors

The primary daemon can maintain a second isolated SDK session using the existing owner provisioner's Solar public fingerprint and the configured radio_chat.solar ID. Both use the same private SQLite store and separate radio scopes. No database migration is needed. The web application remains an independent reader. The operator helper and its agent guide require a separate installation update alongside the approved Python release.

For a verified direct endpoint, add this table to the existing private station.toml on the owner host. Substitute the actual paired device address. Leave the section absent until connectivity and pairing are established.

```toml
[solar_collector]
enabled = true
kind = "ble"
target = "PAIRED_DEVICE_ADDRESS"
```

Linux BLE requires BlueZ and permission for the service account to use the system bus. Serial requires a separate device path. A private TCP endpoint accepts an optional port (4403 by default) and requires a network-enabled service policy. The USB station's normal AF_UNIX restriction excludes TCP. No agent command can set the endpoint.

The observer disables its MQTT proxy and accepts only snapshot and traceroute operations. It retains reception metadata without adding a second text history. The two sweeps serialize submissions and share a 60 second minimum interval. Existing channel holds, 250-target caps and recovery pauses apply. A disconnected Solar job requires explicit resume after reconnection. Selecting both permits partial success. Read each result.

Validate each origin with a fresh passive event, an explicit preview and a separately approved small RF test. Compare the job request identifiers and directions against the same station's history. Revert by removing only the new configuration table, restoring the prior helper and instructions and selecting the previous approved daemon release. Keep the shared history database.

## Solar BLE watcher

The optional per-user timer monitors the existing paired Solar observer on
BlueZ hci0. It requires the station Python environment, managed meshdeck.service,
the existing mesh-ops gateway, a pinned BLE target whose address suffix matches
the Solar ID, and the normal one-minute local device telemetry. Run as the
station owner with a persistent user manager. From the repository root:

```sh
install -d -m 700 ~/.local/opt/meshdeck-solar-watch ~/.config/systemd/user
install -m 600 src/meshdeck/solar_watch.py ~/.local/opt/meshdeck-solar-watch/
install -m 600 systemd/meshdeck-solar-watch.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now meshdeck-solar-watch.timer
systemctl --user list-timers meshdeck-solar-watch.timer
cat ~/.local/state/meshdeck-solar-watch/status.json
journalctl --user -u meshdeck-solar-watch.service -n 15
```

Every minute it checks the paired connection and the latest local Solar uptime
sample saved by Solar's own receiver. Neither a heartbeat nor reception through
another node resets the stall timer. A disconnected link or a five-minute gap
must persist across two checks. A connected but frozen observer is released
through BlueZ for Fleet to reopen with identity verification. An already
disconnected observer gets the same four-minute recovery window without a
disconnect. If still unhealthy, the watcher requests the existing guarded
collector restart, briefly interrupting both receivers. The gateway takes and
checks a SQLite backup before restarting. After another grace period a
remaining connection can be released once more. Attempts are recorded before
execution. A failed command consumes an attempt. The watcher allows one shared
restart per incident and at most one per six hours.

The watcher honors the Solar maintenance lock, skips a stopped or starting
collector, and defers recovery on active sweeps, pending sends, diagnostic
deadlines or a Desktop lease. It never pairs, resets radios or transmits.
A missing device, failed check or exhausted recovery needs operator inspection.
Review the journal and the status timestamp together. The timer keeps polling.
A fresh local sample on a connected link clears the incident automatically.

Pause for manual work with `systemctl --user stop meshdeck-solar-watch.timer`
and wait for any running check to finish. Resume with
`systemctl --user start meshdeck-solar-watch.timer`. For rollback use
`systemctl --user disable --now meshdeck-solar-watch.timer`. No collector or
web restart is needed to disable the watcher.
