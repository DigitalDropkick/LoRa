# Pocket History in the Observatory

Open **Pocket History → Explore**, or **More → Pocket History** on a narrow screen. Filter by Eastern date or range, source, classification, site, receiving radio or survey. Choose Find a survey for a list ordered by start time. Opening **Whole survey** clears date filters and retains installation and session identity, so earlier radio timestamps do not hide replayed packets carried in a later survey. Raw evidence opens on demand. The route uses measured receiver fixes and fresh USB packet markers. Handset fix totals, mirrored LoRa observations and eligible station positions have separate meanings.

**New to baseline** groups exact measured identities by source and address within the selected site. Registry and expectation editing remain in DD Pocket. A first recorded appearance is an observation with current coverage. Repeated or unknown identities carry no automatic ownership or security judgement.

The read-only web process uses the existing Serve policy. It opens the Pocket history v1 SQLite index under `~/.local/share/meshdeck/pocket-history` or the private `pocket_history_directory` web configuration setting. The Pocket repository owns the index writer and optional timer integration. Opening the tab does not open the serial receiver, contact the phone, or modify station observations.

The private index retains installation-scoped journal IDs and original compressed records. Source coverage includes all handset fixes, the original USB packet, its observation representation and locally stored diagnostic rows. The established station importer continues to select fresh, non-MQTT packets with qualified receiver fixes. Receiver coordinates and last-link RSSI describe reception at the receiving radio.

Validation uses `PYTHONPATH=src pytest -q` and `tests/test_pocket_history.py`. The web release directory retains hash-checked preimages of the files it replaces. Its `publish.py rollback` restores the preceding Observatory files before a web-only restart. The index and original archives may be retained through rollback.

**Explore → Native survey files** opens immutable inventory, coverage, recovery and channel-hold metadata saved by the station. Each original is size-checked and SHA-256 verified before display. The station history uses SQLite rollback journaling so the read-only web worker can serve the index between scheduled transfers.
