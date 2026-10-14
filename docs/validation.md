# Initial validation · 2026-10-13

## Automated checks

`./scripts/validate.sh` passed on Linux with Python 3.12.3:

- Ruff lint and formatting checks, including the smoke scripts.
- 35 tests passed: validation, redaction, persistence, receipt ordering,
  bounded worker failure, CLI behavior, and simulated terminal interaction.
- Built `dist/ddk_meshdeck-0.1.0-py3-none-any.whl`.

The synthetic terminal preview was generated with `scripts/capture-demo.py` and
visually inspected. Test traffic is explicitly marked as simulated. An 80×24
startup/navigation test passed; 120×40 or larger is recommended for everyday use.

## Physical USB checks

Host: **Frankenstein**, accessed as `ddropkick` through the saved SSH alias
`frank`. The radio identifies as **Heltec Mesh Node T114**, firmware
`2.7.26.54e0d8d`. The installed client uses Meshtastic Python SDK 2.7.11.

`scripts/read-radio.py` connected to the physical serial device and reported:

| Check | Observed result |
| --- | --- |
| Real device connection | Connected; simulation false |
| Node cache | 71 nodes |
| Active channels | 1 |
| SDK-derived setting catalog | 210 fields; editability varies by field and radio |
| Initial connect and read | 0.76 seconds in this run |
| Outbound text messages | None requested |
| Radio setting writes | None requested |

`scripts/ui-radio-smoke.py` exercised the installed package against that radio
using Textual's headless terminal driver. Nodes, Channels, Positions, Settings,
and Device screens loaded, initially showing 71 node rows and 210 setting rows.
The final installed-wheel check passed again with 69 cached nodes and 210 setting
rows. The radio worker exited when the UI closed. This verifies live data through the interface;
it does not replace Addam's interactive terminal acceptance.

No live conversation bodies, keys, node identities, or coordinates are included
in this record. These checks only print device metadata and counts.

## Installed copy

The isolated environment is retained at:

```text
/home/ddropkick/.local/share/meshdeck-test-__4pjo6v/.venv
```

`/home/ddropkick/.local/bin/meshdeck` points to its executable. The saved
`Frankenstein` profile selects the radio's stable `/dev/serial/by-id/` path.
Neither a system service nor an AI provider is needed. Frank's agent setup was
not modified.

From the development computer:

```bash
ssh -t frank '/home/ddropkick/.local/bin/meshdeck --profile Frankenstein'
```

From a shell already on Frankenstein:

```bash
~/.local/bin/meshdeck --profile Frankenstein
```

The radio initially denied `ddropkick` access. With Addam's approval, this
temporary device ACL was applied on Frankenstein:

```bash
sudo setfacl -m u:ddropkick:rw /dev/ttyACM0
```

It does not change group membership or install a udev rule. Unplugging/replugging
the device or rebooting may remove that permission. If access fails after
reconnection, identify the current serial device before reapplying an ACL.
The ACL disappeared once during validation; the cause was not established.
Reapplying the same approved ACL restored access and the final hardware UI
check passed. Persistent USB permissions remain a separate host setup step.

To roll back, quit MeshDeck with Ctrl+Q. If desired, remove the temporary ACL
on Frankenstein (after confirming the same radio is still `/dev/ttyACM0`):

```bash
sudo setfacl -x u:ddropkick /dev/ttyACM0
```

Removing only the launcher with `unlink ~/.local/bin/meshdeck` disables the
shortcut while preserving the isolated installation and private history in
`~/.local/share/meshdeck/`. The initial tests require no radio-setting rollback.

## Still unverified

- Physical radio-to-radio sending, reception, acknowledgments, and requests.
- Applying radio settings, channel rename, owner changes, reboot, or shutdown
  on hardware; automated tests use the simulated adapter for these operations.
- Physical Bluetooth/TCP connectivity and platforms other than Linux.
- Full mobile-app parity; see the [feature gaps and next steps](architecture.md).

The next physical acceptance should use a known second radio and an agreed
channel or direct-message destination, then verify both ends and receipt status.
