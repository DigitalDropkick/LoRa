# Architecture and follow-on work

The terminal UI and CLI call `Session`, which owns an isolated Python process.
That process owns the official Meshtastic interface. SDK callbacks produce
normalized application events. A parent reader records messages and receipts
before putting events into the bounded UI activity queue.

| Module | Responsibility |
| --- | --- |
| `model.py` | Identity, input validation, redaction, coordinates, terminal plot |
| `settings.py` | Protobuf field catalog and validation on copied config groups |
| `radio.py` | Official SDK integration and normalized events |
| `demo.py` | Simulated interface exercising the real command adapter |
| `connection.py` | Worker process, deadlines, cancellation, session scope |
| `storage.py` | Private local SQLite history, deduplication, receipts, profiles |
| `cli.py` | Arguments, JSON/text output, exit status |
| `ui.py` | Textual screens and explicit radio-change confirmation |

Connection and command deadlines terminate a stuck worker. A timed-out command
may already have reached the radio; the UI reports an unknown outcome and does
not retry. Reconnect explicitly. Never let a background reconnect replay writes.
New messages typed while a send is in flight are preserved. SDK logs are
suppressed because they can contain raw credentials and admin packets.

Settings are schema-derived from the pinned SDK. Unknown enum names, numeric
overflow, non-finite values, invalid booleans, repeated/message fields, and secret
fields are rejected before a write. The SDK's implemented config groups define
the writable set. This provides type validation, not every firmware-specific
combination constraint. A successful write submission is not a verified setting.

Receipts can arrive before send returns. They are stored independently, then
applied to the outgoing record. Repeated receive events do not duplicate a
message. Broadcast channels and DMs have separate conversation filters. History
is scoped to local node ID; changing a channel's actual mesh identity while
reusing its index does not create a new history namespace in version 0.1.

Tests cover validation, schema compatibility, secret redaction, duplicate and
out-of-order packets, negative acknowledgments, profile/history persistence,
driver crashes/timeouts, CLI subprocesses, and headless UI workflows. A demo
pass does not establish RF delivery, Bluetooth operation, or firmware behavior.
Physical tests must record the host, transport, firmware, commands performed,
and whether any settings or outbound messages were actually sent.

## Next increments

1. Two-radio physical send/receive and acknowledgment acceptance.
2. Channel create/remove and intentional secret import/export, with previews,
   hidden input, private files, and a clear restore story.
3. Persistent received waypoint and telemetry history, plus richer node detail.
4. Bluetooth/TCP physical acceptance and opt-in reconnect without resend.
5. Authorized remote administration and firmware-specific capability checks.
6. Packaged installs, broader operating-system tests, and release automation.

Do not bundle firmware flashing or factory reset into routine connection
recovery. Do not add cloud dependencies just to run the terminal client.

## Persistent network diagnostics

`diagnostics.py` adds isolated SQLite tables and conservative request/evidence
correlation through `Store`. The owning `Session` enforces a durable cooldown;
`Radio` emits canonical request IDs and packet-level transport evidence. Socket
fanout preserves event UUIDs, so multiple local consumers do not duplicate the
same observation. `diagnostics_ui.py` is a read-only history panel except for
explicit single-node Trace actions. No shell authorization paths change.
See [network diagnostics](network-diagnostics.md) for evidence limits and migration.
