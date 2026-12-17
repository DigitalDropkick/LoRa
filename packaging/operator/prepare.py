"""Station owner preflight for the existing private terminal deployment."""

import ast
import json
import os
import pwd
import re
import subprocess
import tomllib
from pathlib import Path

import mesh_ops as m


def prepare():
    os.umask(0o077)
    owner = pwd.getpwuid(os.getuid()).pw_name
    cfg = tomllib.loads((m.PRIVATE / "station.toml").read_text())
    uid = cfg["radio_chat"]["agent_uid"]
    agent = pwd.getpwuid(uid).pw_name
    assert owner != agent and os.getuid() and uid
    assert all(re.fullmatch("[a-z_][a-z0-9_-]*", x) for x in (owner, agent))
    assert m.BASE == Path("/home") / owner
    expected = (
        f"0::/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/openclaw-gateway.service"
    )
    processes = subprocess.check_output(["ps", "-u", str(uid), "-o", "cgroup:200="], text=True)
    assert any(c == expected or c.startswith(expected + "/") for c in processes.splitlines())
    # Use only the pinned public fingerprints from the owner's existing provisioner.
    pins = {}
    for node in ast.parse((m.BASE / ".local/bin/mesh-solar-admin").read_text()).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Tuple):
            names = [n.id for n in node.targets[0].elts]
            if names in (["R", "M", "S"], ["RK", "MK", "SK"]):
                pins.update(zip(names, ast.literal_eval(node.value), strict=True))
    assert cfg["station"]["local_node_id"] == f"!{pins['R']:08x}"
    assert cfg["radio_chat"]["solar"] == f"!{pins['S']:08x}"
    assert all(re.fullmatch("[a-f0-9]{64}", pins[x]) for x in ("RK", "SK"))
    account = {"uid": uid, "gateway": expected, "local": pins["RK"], "solar": pins["SK"]}
    Path("operator.json").write_text(json.dumps(account))
    Path("account").write_text(agent + "\n")
    for path in Path(".").glob("mesh-ops*"):
        s = path.read_text().replace("@OWNER@", owner).replace("@AGENT@", agent)
        Path("unit-" + path.name).write_text(s.replace("@HOME@", str(m.BASE)))
    h = m.status()
    assert h["ready"]
    print("Healthy daemon with configured hop limit", h["hop_limit"])
    print("Recent observations", len(m.metrics(5)["recent"]))
    print("Named Rook options", len(m.settings()["writable"]))
    assert m.sources(m.package()) == m.sources(Path("original"))
    assert not m.package().is_symlink()
    assert not (m.PRIVATE / "operator.json").exists()
    for d in ("approved", "backups", "inbox"):
        (m.OPS / d).mkdir(mode=0o700, parents=True, exist_ok=True)
    base = m.sources(Path("original"))
    candidate = m.sources(Path("candidate"))
    # The previous release keeps the new contact gate even when rolling back.
    for name in ("radio_chat.py", "operator_radio.py"):
        base[name] = candidate[name]
    before = m.store(base, True)
    after = m.store(candidate, True)
    assert after != before
    m.pointer("previous", before)
    Path("candidate.digest").write_text(after)
    print("Reviewed previous / current", before, after)
    print("USB device is still owned by MeshDeck")


if __name__ == "__main__":
    prepare()
