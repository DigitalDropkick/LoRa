"""NAS export cards: the capture screen reads the NAS tree through the router."""
import re

from . import x750_nas

STAMP = re.compile(r"-(\d{4})-(\d{2})-(\d{2})-(\d{2})(\d{2})$")


def _collected_at(scan_name):
    """Scan folders end in -YYYY-MM-DD-HHMM (UTC); return epoch milliseconds."""
    match = STAMP.search(scan_name)
    if not match:
        return 0
    from datetime import UTC, datetime

    year, month, day, hour, minute = (int(value) for value in match.groups())
    try:
        return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp() * 1000)
    except ValueError:
        return 0


def cards_from_listing(entries):
    """Group NAS export paths into capture cards, one per scan folder."""
    folders = {}
    for entry in entries:
        if not isinstance(entry, str):
            continue
        parts = entry.split("/")
        if len(parts) < 3:
            continue
        folders.setdefault(parts[0] + "/" + parts[1], []).append(entry)
    cards = []
    for folder, files in sorted(folders.items()):
        key, scan = folder.split("/", 1)
        artifacts = [name for name in files if "/artifacts/" in name]
        manifest = any(name.endswith("/manifest.json") for name in files)
        pcap = any(name.endswith((".pcap", ".pcapng")) for name in artifacts)
        cards.append({
            "source": "x750",
            "installation": "nas",
            "capture": folder,
            "segment": None,
            "kind": "pcap" if pcap else "other",
            "title": scan,
            "description": (
                "NAS export · " + key + " · " + str(len(artifacts)) + " artifacts"
                + ("" if manifest else " · incomplete (manifest missing)")
            ),
            "state": "complete" if manifest else "partial",
            "collected_at": _collected_at(scan),
            "decryption": None,
            "decrypted": False,
            "decrypt_job": None,
            "summary": str(len(files)) + " files on the NAS",
            "nas": folder,
        })
    return cards


def listing(host, prefix="", runner=x750_nas._ssh):
    """NAS cards, or (cards, error) when the router cannot reach the NAS."""
    try:
        entries = x750_nas.list_entries(host, prefix, runner=runner)
    except x750_nas.NasUnreachable as error:
        return [], str(error)
    entries = [e for e in entries if not e.startswith(("@", "."))]
    return cards_from_listing(entries), ""
