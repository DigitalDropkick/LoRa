# Meshtastic NeighborInfo Module & Airtime Guide (Part E — E3)

## Overview
Meshtastic's built-in `NeighborInfo` module periodically broadcasts a list of 0-hop neighbors that a node has heard directly over LoRa, along with the SNR measured for each neighbor.

When `NeighborInfo` packets arrive over RF, MeshDeck (`links.py`) automatically extracts those directed 0-hop edges and records them in `mesh_links` with `source_kind = "neighborinfo"`.

## Why MeshDeck Never Enables NeighborInfo Automatically
- Enabling `neighbor_info.enabled = true` changes radio configuration and causes the node to transmit periodic `NEIGHBORINFO_APP` packets over the mesh.
- Under MeshDeck's core rule (**nothing transmits unless the owner asked for it in writing, and no radio setting is written automatically**), MeshDeck only observes `NeighborInfo` reports passively and flags in `Do next` (`mesh advise next`) when a fleet node in `station.toml` has not reported neighbors in the last 24 hours.

## Recommended Settings If You Choose to Enable It
- **Where to enable:** Fixed base/relay nodes (`DD Rook Radio` `!cba00f77` and `DDropkick Solar` `!b4cb0e30`). Leave it off on battery handhelds unless doing a field test.
- **Recommended interval:** `14400` seconds (4 hours) to `28800` seconds (8 hours) so airtime impact stays well below 0.1%.
- **Manual preview & apply commands (only when you decide):**
  - `mesh config set neighbor_info.enabled true`
  - `mesh config set neighbor_info.update_interval 14400`
  - *(Add `--yes` only when you want to apply the previewed setting to the connected radio.)*
