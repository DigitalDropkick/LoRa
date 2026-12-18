"""Two loopback-only TCP mirrors inside PrivateNetwork. No upstream write path."""

import asyncio
import time
from pathlib import Path


def handshake(data):
    # Only accept ToRadio.want_config_id (protobuf wire field 3, varint).
    if not data.startswith(b"\x18") or not 2 <= len(data) <= 6:
        return None
    if data[-1] & 128 or any(b < 128 for b in data[1:-1]):
        return None
    if len(data) == 6 and data[-1] > 15:
        return None
    return b"\x94\xc3" + len(data).to_bytes(2, "big") + b"\x38" + data[1:]


def split_snapshot(snapshot):
    # desktop_feed writes exactly one MyNodeInfo before the NodeInfo frames.
    boundary = 4 + int.from_bytes(snapshot[2:4], "big")
    return snapshot[:boundary], snapshot[boundary:]


def stage(data, snapshot):
    """Desktop 2.8 uses separate config-only and node-info requests."""
    nonce = sum((b & 127) << (7 * i) for i, b in enumerate(data[1:]))
    identity, nodes = split_snapshot(snapshot)
    if nonce == 69420:
        return identity, False
    if nonce == 69421:
        return nodes, True
    return snapshot, True


async def client(reader, writer, name):
    path = Path("/var/lib/meshdeck-feed") / name
    last = None
    try:
        while True:
            if last is not None:
                st = path.stat()
                if time.time() - st.st_mtime > 180:
                    break
                if st.st_mtime_ns != last:
                    last = st.st_mtime_ns
                    writer.write(split_snapshot(path.read_bytes())[1])
                    await asyncio.wait_for(writer.drain(), 5)
            try:
                await asyncio.wait_for(reader.readuntil(b"\x94\xc3"), 5)
            except TimeoutError:
                continue
            n = int.from_bytes(await asyncio.wait_for(reader.readexactly(2), 5), "big")
            if not 0 < n <= 512:
                break
            data = await asyncio.wait_for(reader.readexactly(n), 5)
            if reply := handshake(data):
                st = path.stat()
                if time.time() - st.st_mtime > 180:
                    break
                payload, ready = stage(data, path.read_bytes())
                last = st.st_mtime_ns if ready else None
                writer.write(payload + reply)
                await asyncio.wait_for(writer.drain(), 5)
                print(name, "mirror snapshot delivered", flush=True)
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        print(name, "mirror closed", flush=True)
    finally:
        writer.close()


async def main():
    servers = []
    for ip, name in (("127.0.0.1", "rook"), ("127.0.0.2", "solar")):
        servers.append(await asyncio.start_server(lambda r, w, k=name: client(r, w, k), ip, 4403))
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
