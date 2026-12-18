"""Import a bounded, already recorded rtl_power CSV. Never opens a radio."""
import csv
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path


def summarize(rows):
    peak = -math.inf
    count = 0
    total = 0.0
    for row in rows:
        start, step = float(row[2]), float(row[4])
        for i, sample in enumerate(row[6:]):
            power = float(sample)
            hz = start + i * step
            if not (0 < hz <= 1e11 and -300 <= power <= 200):
                continue
            if power > peak:
                peak, frequency = power, hz
            total += power
            count += 1
    if not count:
        raise ValueError("No valid spectrum samples")
    return dict(imported=time.time(), samples=count, peak_hz=frequency,
                peak_db=peak, mean_db=round(total/count, 2))


if __name__ == "__main__":
    source = Path(sys.argv[1])
    if not source.is_file() or source.stat().st_size > 64 * 1024**2:
        raise SystemExit("Expected a CSV file up to 64 MiB")
    with source.open() as f:
        data = summarize(csv.reader(f))
    folder = Path.home() / ".local/share/meshdeck/workspace"
    with tempfile.NamedTemporaryFile("w", dir=folder, delete=False) as out:
        json.dump(data, out, allow_nan=False)
    os.replace(out.name, folder / "sdr.json")
