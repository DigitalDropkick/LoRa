#!/bin/bash
# The one-time authenticated station installation. Run prepare.py and review first.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
agent=$(cat account)
test "$agent" != root && test "$agent" != "$(id -un)"
test -s candidate.digest
test -e "$HOME/.local/share/meshdeck-operator/approved/$(cat candidate.digest)/radio.py"
sha256sum --quiet --check reviewed.sha256
if ! [ -e authenticated ];then
  for f in unit-mesh-ops*;do test ! -e "/etc/systemd/system/${f#unit-}";done
  test ! -e /usr/local/bin/mesh-ops
fi
echo 'One-time MeshDeck operator installation. No host sudo or USB membership for the agent.'
sudo -v
trap 'sudo -k' EXIT
touch authenticated
sha256sum --quiet --check reviewed.sha256
# The socket gate must be able to authenticate before the negative test.
policy="$HOME/.config/meshdeck/operator.json"
if [[ -e "$policy" ]]; then
  cmp operator.json "$policy"
else
  install -m 0600 operator.json "$policy"
fi
sudo -n /usr/bin/install -m 0755 mesh_ops.py /usr/local/bin/mesh-ops
for f in unit-mesh-ops*;do
  sudo -n /usr/bin/install -m 0644 "$f" "/etc/systemd/system/${f#unit-}"
done
sudo -n /usr/bin/systemctl daemon-reload
sudo -n /usr/bin/systemctl enable --now mesh-ops.socket
sudo -n /usr/bin/systemctl start mesh-ops.service
sudo -n /usr/bin/systemctl is-active mesh-ops.socket mesh-ops.service mesh-ops-restart.path
sudo -n -u "$agent" -H /usr/bin/python3 -I -B -c '
from pathlib import Path
import sys
home=Path.home()
guide=home/".openclaw/workspace/MESHDECK.md"
add=sys.stdin.read()
if guide.parent.is_dir() and not guide.is_symlink() and add not in (guide.read_text() if guide.exists() else ""):
    with guide.open("a") as f:
        f.write(add)
wrapper=home/".local/bin/mesh-radio"
previous=wrapper.with_name("mesh-radio.pre-operator")
if wrapper.is_file() and not previous.exists() and not previous.is_symlink():
    tmp=wrapper.with_name("mesh-radio.stage-operator")
    with tmp.open("x") as f:
        f.write("""#!/bin/sh
if [ "${1-}" = admin ]; then
    shift
    exec /usr/local/bin/mesh-ops "$@"
fi
exec "$HOME/.local/bin/mesh-radio.pre-operator" "$@"
""")
    tmp.chmod(0o700)
    wrapper.rename(previous)
    try:
        tmp.rename(wrapper)
    except OSError:
        previous.rename(wrapper)
        raise
print("Operator guide present:",guide.exists(),"radio admin entry:",previous.exists())
' < OPERATOR.md
if sudo -n -u "$agent" -H /usr/local/bin/mesh-ops status > outside-gateway.log 2>&1;then
  echo 'Unexpected access. Check policy.'
  exit 1
fi
grep -q "Use the authenticated gateway session" outside-gateway.log
echo 'Ordinary agent shell denied as intended.'
touch enabled
echo 'Operator service enabled. Codex will activate the reviewed build and verify both radios.'
