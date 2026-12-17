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
