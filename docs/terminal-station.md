# Terminal-only Linux station

A single user service owns USB. Both `mesh` and `meshdeck` attach to its Unix socket.
The service keeps receiving when the terminal exits. No browser server, maps,
privileged daemon, MQTT account, AI messaging or shell enrollment is needed.

## Build on Linux x86_64

From a reviewed checkout with uv and access to the locked dependencies, run

```sh
uv sync --frozen --all-extras
uv build --wheel
./scripts/validate.sh
./scripts/build-terminal.sh
```

The builder stages a relocatable Python 3.12.13 interpreter, runtime dependencies
from uv.lock with hash checks, and a wheel built from this checkout. It exercises
a synthetic serial handshake, a channel 1 ping and reply, a round-trip report,
a receipt, the terminal, and reattachment after a simulated disconnect.
The final file is `dist/MeshDeck-Linux.run`. Keep it private along with the source.
Verify the SHA-256 against the build output before running a transferred file.
Use `bash MeshDeck-Linux.run --check` for import checks without installation.
The builder leaves its private staging directory under `.local/` for inspection.

## First installation

Log in as the unprivileged station operator on a glibc Linux x86_64 machine with
Bash, GNU tar and a systemd user manager. Check the radio's stable USB path and
the user's read/write access. Confirm no other service or process owns that port.
Run the following only where ping/test responses and the existing follow-up trace
and summary behavior are authorized.

```sh
bash MeshDeck-Linux.run
export PATH="$HOME/.local/bin:$PATH"
mesh health
mesh
```

The installer expects one Heltec device under `/dev/serial/by-id`. For other
hardware, pass the reviewed by-id path as the only argument. It stops on a
conflicting installation, existing radio/bridge configuration, a busy serial
port detected by fuser or pending jobs in an existing station database.
Before using an existing history at `~/.local/share/meshdeck/history.sqlite3`,
it makes and checks a private SQLite backup next to the database. It never
searches other hosts, overwrites a station or imports old transmission jobs.
For a later recovery, preserve both histories and compare scopes and timestamps
before merging any data. Do not replace newer history with an old archive.

The installer enables the user unit and requests lingering for that account
so the service can stay up after logout and start at boot. Check for
`Linger=yes` before relying on it. Approval may be required by the host.
Startup retries after failures with a 15-second delay. A stable symlink at
`~/.config/meshdeck/radio` points to the chosen by-id entry. After a verified
serial handshake the installer writes `~/.config/meshdeck/station.toml` with
the connected identity and explicit switches. If startup times out, check the
unit and USB permissions before assuming a successful install. The archive
does not configure the radio or change channels.

## Acceptance and rollback

```sh
systemctl --user is-enabled meshdeck.service
systemctl --user is-active meshdeck.service
loginctl show-user "$(id -u)" -p Linger
mesh --json health
mesh testers
```

Health requests use only the socket. Exit 0 indicates a connected session,
a live responder worker and a snapshot under 90 seconds old. Check the actual
transport and switch values separately. A count includes archived observations
for that radio. Confirm new observations by checking it again after new traffic.
A fresh snapshot alone does not prove RF reception. A tester outcome of
`replied` means the SDK returned a packet ID. Check the receipt separately or
confirm the reply on a second radio. No delivery retry occurs after an unknown
send outcome. A test within a minute of the last reply to that sender may be held.

To pause automatic replies while retaining collection, set `responder_enabled = false`
under `[transmitters]` in the private station file. For a complete stop, verify
there is no active sweep and back up history using the SQLite backup API, then run
`systemctl --user disable --now meshdeck.service`. Leave the data, settings and
pre-install backup in place. Re-enable with `systemctl --user enable --now meshdeck.service`.
Revert lingering only if this installer enabled it and no other service needs it.
