"""Run one automatic aggregate decrypt job for newly imported X750 captures."""

import argparse
import json
from pathlib import Path

from .capture_decrypt import CaptureDecrypt
from .field_evidence import FieldEvidenceInbox


def run(config):
    inbox = FieldEvidenceInbox(Path(config["inbox"]), read_only=True)
    folder = Path(config["inbox"]).parent
    jobs_root = Path.home() / ".local/share/meshdeck/workspace/capture-decrypt"
    service = CaptureDecrypt(folder, folder / "wordlists", jobs_root=jobs_root)
    for result_path in service.jobs.glob("*/result.json"):
        try:
            saved = json.loads(result_path.read_text())
        except (OSError, ValueError):
            continue
        if (
            saved.get("state") == "running"
            and service.status(saved.get("job", "")).get("state") == "running"
        ):
            return {"submitted": 0, "running": saved.get("job")}
    for record in inbox.list():
        if record["source"]["type"] != "x750":
            continue
        if not any(
            item["availability"] == "attached" and item["name"].lower().endswith(".pcap")
            for item in record["artifacts"]
        ):
            continue
        params = {
            "source": "x750",
            "installation": record["source"]["id"],
            "capture": record["job"]["id"],
        }
        job = service._job_id(params)
        if (service.jobs / job / "result.json").is_file():
            continue
        return service.submit(params)
    return {"submitted": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    print(json.dumps(run(config), sort_keys=True))


if __name__ == "__main__":
    main()
