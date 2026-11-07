"""Resumable bounded HTTP range downloader for public COG build inputs."""

import concurrent.futures
import json
import os
import time
from pathlib import Path

import requests

CHUNK = 4 * 1024 * 1024


def download(url: str, target: Path):
    head = requests.head(url, timeout=60)
    head.raise_for_status()
    size, tag = int(head.headers["Content-Length"]), head.headers["ETag"]
    partial = target.with_suffix(".ranged.part")
    checkpoint = target.with_suffix(".ranges.json")
    identity = {"url": url, "bytes": size, "etag": tag, "chunk": CHUNK}
    done = set()
    if checkpoint.exists() and partial.exists():
        saved = json.loads(checkpoint.read_text())
        if any(saved.get(k) != v for k, v in identity.items()):
            raise RuntimeError("Source identity changed; preserve partial and start a fresh build")
        done = set(saved["complete"])
    fd = os.open(partial, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.ftruncate(fd, size)

        def part(index):
            start, end = index * CHUNK, min(size, (index + 1) * CHUNK) - 1
            for attempt in range(4):
                try:
                    response = requests.get(
                        url,
                        timeout=90,
                        headers={
                            "Range": f"bytes={start}-{end}",
                            "If-Match": tag,
                            "Accept-Encoding": "identity",
                        },
                    )
                    if response.status_code != 206:
                        raise RuntimeError(f"Range download returned HTTP {response.status_code}")
                    if response.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                        raise RuntimeError("Unexpected byte range")
                    if (
                        response.headers.get("ETag") != tag
                        or len(response.content) != end - start + 1
                    ):
                        raise RuntimeError("Source changed or byte range truncated")
                    offset = 0
                    while offset < len(response.content):
                        count = os.pwrite(fd, response.content[offset:], start + offset)
                        if count <= 0:
                            raise OSError("Short file write")
                        offset += count
                    return index
                except requests.RequestException:
                    if attempt == 3:
                        raise
                    time.sleep(2**attempt)

        total = (size + CHUNK - 1) // CHUNK
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            pending = {pool.submit(part, i) for i in range(total) if i not in done}
            for future in concurrent.futures.as_completed(pending):
                done.add(future.result())
                if len(done) % 16 == 0 or len(done) == total:
                    os.fsync(fd)
                    temporary = checkpoint.with_suffix(".partial.json")
                    temporary.write_text(json.dumps(dict(identity, complete=sorted(done))))
                    temporary.replace(checkpoint)
        os.fsync(fd)
    finally:
        os.close(fd)
    partial.rename(target)
