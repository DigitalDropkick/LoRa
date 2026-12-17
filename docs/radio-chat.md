# Private radio chat

This optional Linux integration uses the existing serial owner. Keep
`MESHDECK_DISABLE_AI=1` to disable legacy mention handling. Leave the separate
shell bridge disabled unless intentionally configured. Ping/test and reserved
shell messages never go to the chat model.

In the private station.toml, set `[station].local_node_id` and a
`[radio_chat]` table with `enabled = true`, `peer` and `solar` in canonical
lowercase node ID format, a numeric unprivileged `agent_uid` distinct from
the station owner and `sha256` (lowercase 64-character hex digest of the
handheld's 32-byte public key verified independently on the handheld).
A NodeDB match alone cannot establish ownership. Restart after enrollment.
Changing the table holds further dispatch and sends until a restart.
The switch is checked again at submission. A model turn already running
may finish editing the development copy.

For optional local gateway administration, see [Station operator](station-operator.md). On an enrolled station, pause, resume and contact replacement also require the operator gateway control group. The UID-only behavior below applies to unextended stations.

## Agent worker

Use a separate user service. Install a reviewed copy of `radio_agent.py`
outside the writable project. Use the OpenClaw executable on that user's
PATH and run the worker with Python 3.11 or newer.

```sh
python3 -I "$worker" --station-uid "$station_uid" --workspace "$development_copy" serve
```

The abstract Linux socket checks kernel peer UIDs in both directions.
All processes of the configured agent UID are trusted for the limited
operations. Run `status` in place of `serve` for sanitized local counters
and cached Solar data. The `check` action also calls the model without RF.
Only on operator request, `trace` submits a single Solar traceroute and
`send` takes one line of up to 180 UTF-8 bytes on stdin for the pinned
handheld. Never retry an uncertain submission automatically. No channel
fallback. The user service needs neither the serial device nor access
to the normal station socket, SQLite history or station configuration.

The worker calls OpenClaw agent exec with the configured provider and
model. A worker-only MESHDECK_CHAT_MODEL environment setting can override
the model. Switching a Telegram session does not change this worker.
The provider sees authenticated text, up to five recent exchanges,
sanitized station data and any source files the model reads. Avoid
sensitive data. The worker keeps context in memory for 30 minutes of
inactivity. Usual MeshDeck inbound history and provider retention still
apply. No Telegram delivery. Only OpenClaw's read, edit and write tools
are allowed, scoped to the development copy. Keep the checkout free of
secrets. Treat patches as untrusted until reviewed, including changes
to tests, scripts, dependencies and Git configuration. Never execute
them automatically or deploy an edited checkout as the running service.

## Handheld

Send a direct PKI-encrypted message to the base. Free-form text goes
to the agent. Use `more` for a further page, `!new` for fresh context,
and `!solar scan` for a single trace. Ask for the result after 45 seconds.
A model failure or timeout can leave partial edits. Inspect before repeating.
The worker takes at most one job at a time. Up to four can wait. Input
expires at 120 seconds, active jobs at 195 seconds. The local ledger records
only packet claims and cooldowns. This suppresses duplicate IDs across
restarts without guaranteeing cryptographic freshness. Check
`mesh --json health` for poll age, holds and submissions. A recent poll
shows the worker can reach the station. Only a reply observed at the
handheld verifies the complete radio path.

## Replacing a handheld contact

The station owner can opt in with `contact_admin = true` under
`[radio_chat]` and restart the daemon. This delegates replacement of
the configured peer's public key to **all processes of the agent UID**.
Keep that account private. Never let the RF model invoke the helper.
No sudo, serial access, service control or arbitrary administrative
commands are granted. Collection and ordinary ping handling continue.

On first enable, chat starts paused. The initial SHA-256 in station.toml
binds the policy to the private state in `radio-contact.json` alongside
history.sqlite3. The file stores the effective fingerprint and pause
state. A missing file starts paused. A corrupt file or changed policy
prevents activation. Never restore old state to recover a new key.

Use these operations in the trusted operator session. The example assumes
the worker wrapper is installed as mesh-radio. Use only a fresh public
contact exported directly by the owner from the paired handheld. No
channel invite, private key or data from radio chat is needed. The
operator's `--verified` assertion is the trust decision. NodeDB and
the node's name alone cannot verify ownership.

```sh
mesh-radio contact
mesh-radio check-contact < owner-contact.txt
mesh-radio pause
mesh-radio add-contact --verified < owner-contact.txt
mesh-radio resume
mesh-radio contact
```

Stop at any error. Preview checks the node and the public-key digest
without changes. Pause waits for the operator to finish any pending turn,
discards queued chat and resets conversation context. A matching contact
requires only a local pin change. Otherwise MeshDeck adds the contact on
the base and briefly reconnects its own USB session for a fresh NodeDB
read. The new pin is committed only after a match. No record is deleted.
An uncertain write leaves chat paused. Inspect contact status before
any further action. Resume requires both the fingerprint loaded at
USB connection and the current SDK record to match the effective pin.

To revoke contact administration, pause first. Disable chat and reconcile
the station.toml fingerprint with the latest owner-verified contact
before restarting with contact administration disabled. A software
rollback does not revert a contact already written to the hardware.
