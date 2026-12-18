"""Owner-side relay. Send verified imagery only, with no private credentials on the station."""

import json
import re
import shlex
import subprocess
import sys

station, nas, directory = sys.argv[1:]
root = ".local/share/meshdeck"
workspace = root + "/workspace"


def ssh(host, command):
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, command]


raw = subprocess.check_output(
    ssh(station, f"if test -f {workspace}/transfer.json; then cat {workspace}/transfer.json; fi")
)
if not raw:
    sys.exit()
job = json.loads(raw)
name, digest = job["name"], job["sha256"]
if not re.fullmatch("aerial-[a-f0-9]{16}", name) or not re.fullmatch("[a-f0-9]{64}", digest):
    raise ValueError("Invalid transfer request")
file = name + ".pmtiles"
target = shlex.quote(directory)
script = f"""set -eu
cd {target}
umask 007
test "$(df -Pk .|tail -1|awk '{{print $4}}')" -gt 157286400
part=.{file}.partial
test ! -L "$part"
test ! -L {file}
cat > "$part"
echo '{digest}  .{file}.partial' | sha256sum -c -
if test -e {file}; then echo '{digest}  {file}'|sha256sum -c -; else mv "$part" {file}; fi
"""
with subprocess.Popen(
    ssh(station, f"test -f {root}/{file} && test ! -L {root}/{file} && cat {root}/{file}"),
    stdout=subprocess.PIPE,
) as src:
    subprocess.run(ssh(nas, script), stdin=src.stdout, check=True)
    if src.wait():
        raise ValueError("Station read failed")
subprocess.run(ssh(station, f"umask 077; echo {digest} > {workspace}/verified.sha256"), check=True)
