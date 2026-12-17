"""One-time station owner transition. Live updates use mesh-ops activate."""

import os
from pathlib import Path

import mesh_ops as m

os.umask(0o077)
active = m.package()
backup = Path("initial-live").resolve()
cfg = m.PRIVATE / "operator.json"
version = Path("candidate.digest").read_text().strip()
m.reviewed(version)
m.preflight()
assert m.status()["ready"]
assert not active.is_symlink() and not backup.exists() and not cfg.is_symlink()
assert m.sources(active) == m.sources(Path("original"))
assert cfg.read_bytes() == Path("operator.json").read_bytes()
active.rename(backup)
try:
    active.symlink_to(m.reviewed(version), target_is_directory=True)
    print("Selected reviewed code", version, flush=True)
    h = m.restart()
    print("Fresh Rook hop limit", h["hop_limit"], "responder", h["responder_worker"], flush=True)
except Exception:
    if active.is_symlink():
        active.unlink()
    backup.rename(active)
    m.preflight(recovery=True)
    m.restart()
    raise
