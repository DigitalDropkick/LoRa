"""Pull, verify, import and acknowledge private X750 field evidence."""
import argparse
import fcntl
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from .field_evidence import FieldEvidenceInbox

ENVELOPE = re.compile(r"[0-9a-f]{64}")


def _transfer(remote, staging):
    last = None
    for attempt in range(3):
        try:
            subprocess.run(
                [
                    "scp", "-q", "-r", "-o", "BatchMode=yes",
                    "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=12",
                    remote + "/.", str(staging),
                ],
                check=True,
                timeout=1200,
            )
            return
        except subprocess.CalledProcessError as exc:
            last = exc
            if attempt < 2:
                time.sleep(5)
    raise last


def _acknowledge(ssh, envelope_id):
    if not ENVELOPE.fullmatch(envelope_id):
        raise ValueError("Invalid field evidence acknowledgment")
    subprocess.run(
        [
            "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=12", ssh,
            "/usr/libexec/ddk-input-sealer", "ack", envelope_id,
        ],
        check=True,
        timeout=60,
    )


def pull(config, transfer=None, acknowledge=None):
    transfer = transfer or _transfer
    inbox = FieldEvidenceInbox(config["inbox"])
    staging_root = Path(config["staging"])
    staging_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (staging_root / ".pull.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        staging = Path(tempfile.mkdtemp(prefix=".incoming-", dir=staging_root))
        counts = {"imported": 0, "duplicates": 0, "failed": 0}
        try:
            transfer(config["remote"], staging)
            for receipt in sorted(staging.rglob("receipt.json")):
                try:
                    result = inbox.import_receipt(receipt.parent)
                except (OSError, ValueError, KeyError, TypeError):
                    counts["failed"] += 1
                    continue
                if acknowledge is not None:
                    acknowledge(result["envelope_id"])
                key = "imported" if result["imported"] else "duplicates"
                counts[key] += 1
        finally:
            import shutil
            shutil.rmtree(staging)
        return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    result = pull(
        config,
        acknowledge=lambda envelope_id: _acknowledge(config["ssh"], envelope_id),
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    os.umask(0o077)
    main()
