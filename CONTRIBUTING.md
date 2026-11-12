# Contributing & Standing Agent Rules (`CONTRIBUTING.md`)

These rules apply to all contributors and coding agents working on MeshDeck:

1. **Nothing transmits without the owner's written request.**
   - Never add any behavior that sends a packet on its own, on any trigger, however useful it seems.
   - Every code path that can transmit must be registered in `docs/transmitters.md` with its trigger, rate limit/cooldown, hop limit, and off switch (`tests/test_stabilization.py::test_3_5_all_transmitter_call_sites_registered_in_docs` enforces this in CI).
2. **Run `./scripts/validate-clean.sh` before every push.**
   - `scripts/validate-clean.sh` clones the current commit into a temporary directory and runs `scripts/validate.sh` with an empty `HOME` and a minimal `PATH` (with no `mesh` wrapper on it).
   - Never push over a failing local clean-clone validation or a red CI run.
3. **Read CI on both branches (`main` and `feat/meshdeck-web-observatory`) before reporting work complete.**
   - Passing on the local box is not a substitute for CI concluding `success` on both branches.
   - State what was not done, done differently, or still pending **first** in any report.
4. **No box-specific paths, hostnames, or node IDs.**
   - Never hardcode `/home/<user>`, hostnames, personal coordinates, or personal node IDs in `src/`, `tests/`, `scripts/`, or `packaging/`.
   - All station-specific configuration belongs in `~/.config/meshdeck/station.toml` (`chmod 600`), redirected in tests via `tests/conftest.py`.
5. **Additive, idempotent SQLite migrations only.**
   - Schema changes must use `CREATE TABLE IF NOT EXISTS` or guarded `ALTER TABLE ... ADD COLUMN` checks, verified by running `Store` initialization twice on a backup copy of the database.
   - Back up the live database via the SQLite Backup API and confirm no sweep is `running` before any daemon restart.
6. **Web service stays GET/HEAD-only and read-only.**
   - The web observatory must never mutate state or trigger radio transmissions.
7. **Do not touch `_handle_ai_dm` in `src/meshdeck/daemon.py` unless explicitly instructed by the owner.**
8. **No silent exception swallowing or unbounded per-event threads.**
   - Outside `_handle_ai_dm`, never use bare `except Exception: pass` or `contextlib.suppress(Exception)`; catch narrow expected exceptions or log a warning with `type(exc).__name__` (without message text, coordinates, or keys).
   - Event handlers in `daemon.py` must use bounded worker queues rather than spawning a thread per inbound packet.
