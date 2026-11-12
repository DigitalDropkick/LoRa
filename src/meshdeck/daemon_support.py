"""Bounded daemon IPC writers and sanitized cockpit snapshots."""

import contextlib
import json
import queue
import threading


class SocketFanout:
    """One writer per client; stalled cockpit connections never block radio receive."""

    def __init__(self):
        self.clients = {}
        self.lock = threading.RLock()

    def add(self, sock, initial):
        sock.settimeout(2)
        pending = queue.Queue(maxsize=32)
        with self.lock:
            if len(self.clients) >= 8:
                sock.close()
                return False
            self.clients[sock] = pending
        self.send(sock, initial)
        threading.Thread(target=self._write, args=(sock, pending), daemon=True).start()
        return True

    def send(self, sock, message):
        data = (json.dumps(message, ensure_ascii=False, default=str) + "\n").encode()
        if len(data) > 1024 * 1024:
            self.remove(sock)
            return
        with self.lock:
            pending = self.clients.get(sock)
            if pending is None:
                return
            try:
                pending.put_nowait(data)
            except queue.Full:
                self.remove(sock)

    def broadcast(self, event):
        with self.lock:
            clients = list(self.clients)
        for sock in clients:
            self.send(sock, {"event": event})

    def _write(self, sock, pending):
        try:
            while True:
                try:
                    data = pending.get(timeout=1)
                except queue.Empty:
                    with self.lock:
                        if sock not in self.clients:
                            return
                    continue
                if data is None:
                    return
                sock.sendall(data)
        except OSError:
            pass
        finally:
            self.remove(sock)

    def remove(self, sock):
        with self.lock:
            pending = self.clients.pop(sock, None)
        if pending is not None:
            with contextlib.suppress(queue.Full):
                pending.put_nowait(None)
        with contextlib.suppress(OSError):
            sock.close()

    def close(self):
        with self.lock:
            clients = list(self.clients)
        for sock in clients:
            self.remove(sock)


def enrich_snapshot(snapshot, bridge, connected):
    from meshdeck.shell_bridge import config_path, fingerprint, load_config

    result = dict(snapshot or {})
    result["connected"] = bool(connected)
    result["shell_status"] = bridge.status()
    node_id, key_hash = None, None
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        cfg = load_config(getattr(bridge, "path", config_path()))
        if cfg["public_key"]:
            node_id, key_hash = cfg["node_id"], fingerprint(cfg["public_key"])
    result["nodes"] = [
        dict(
            node,
            shell_pinned=bool(
                key_hash
                and node.get("id") == node_id
                and node.get("public_key_fingerprint") == key_hash
            ),
        )
        for node in result.get("nodes", [])
        if isinstance(node, dict)
    ]
    return result
