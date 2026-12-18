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
                    updated = path.read_bytes()
                    # Skip the initial MyNodeInfo frame on refresh.
                    writer.write(updated[4 + int.from_bytes(updated[2:4], "big") :])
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
                last = st.st_mtime_ns
                writer.write(path.read_bytes() + reply)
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
