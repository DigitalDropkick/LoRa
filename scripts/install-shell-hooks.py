#!/usr/bin/env python3
"""Apply narrowly anchored hooks to stock MeshDeck or the station's existing local bridge.

Run only after backing up the checkout. Refuses unknown layouts; repeatable.
This script neither starts services nor enables execution.
"""

from pathlib import Path


def updated(path, edits):
    source = path.read_text()
    markers = (
        "from meshdeck.shell_transport import receive",
        'if operation in {"shell_send", "shell_identity"}:',
        "from meshdeck.shell_transport import reserved",
        "self.shell_bridge = create_bridge(self._send_shell_reply)",
        "if self.shell_bridge.consume(event,",
        "self.shell_bridge.close()",
        'if op == "shell_status":',
    )
    for old, new in edits:
        if new in source or any(marker in new and marker in source for marker in markers):
            continue
        if source.count(old) != 1:
            raise SystemExit(f"Unsupported layout in {path}: {old[:70]!r}")
        source = source.replace(old, new, 1)
    return source


def install(root):
    package = root / "src/meshdeck"
    replacements = {}
    replacements[package / "radio.py"] = updated(
        package / "radio.py",
        [
            (
                "            event = packet_event(packet)",
                "            from meshdeck.shell_transport import receive\n\n"
                "            event = receive(packet, self.spec, self.iface)\n"
                "            if event is None:\n                event = packet_event(packet)",
            ),
            (
                '        if operation == "snapshot":',
                '        if operation in {"shell_send", "shell_identity"}:\n'
                "            from meshdeck.shell_transport import call\n\n"
                "            return call(self, operation, args)\n"
                '        if operation == "snapshot":',
            ),
        ],
    )
    replacements[package / "connection.py"] = updated(
        package / "connection.py",
        [
            (
                "    def _event(self, event):\n        with self.event_lock:",
                "    def _event(self, event):\n"
                "        from meshdeck.shell_transport import reserved\n\n"
                "        if reserved(event):\n"
                "            # Reserved input never enters persistent chat history "
                "or other consumers.\n"
                "            if self.on_event_cb:\n"
                "                with contextlib.suppress(Exception):\n"
                "                    self.on_event_cb(event)\n"
                "            return\n"
                "        with self.event_lock:",
            ),
        ],
    )
    daemon = package / "daemon.py"
    callback = (
        "_on_session_event" if "def _on_session_event" in daemon.read_text() else "_broadcast"
    )
    replacements[daemon] = updated(
        daemon,
        [
            (
                "        self.server_sock: socket.socket | None = None",
                "        self.server_sock: socket.socket | None = None\n"
                "        from meshdeck.shell_bridge import create_bridge\n\n"
                "        self.shell_bridge = create_bridge(self._send_shell_reply)",
            ),
            (
                f"    def {callback}(self, event: dict):",
                "    def _send_shell_reply(self, text, to, key, reply_id):\n"
                "        return self.session.call(\n"
                '            "shell_send", text=text, to=to, key=key, reply_id=reply_id\n'
                "        )\n\n"
                f"    def {callback}(self, event: dict):\n"
                "        if self.shell_bridge.consume(event, "
                "(self.session.snapshot or {}).get('local_id')):\n"
                "            return",
            ),
            (
                "    def stop(self):\n        self.running.clear()",
                "    def stop(self):\n        self.running.clear()\n"
                "        self.shell_bridge.close()",
            ),
            (
                '                    if op == "ping":',
                '                    if op == "shell_status":\n'
                '                        resp = {"id": req_id, '
                '"result": self.shell_bridge.status()}\n'
                '                    elif op == "ping":',
            ),
        ],
    )
    # Validate all anchors before making any edit.
    for path, content in replacements.items():
        compile(content, str(path), "exec")
    for path, content in replacements.items():
        if path.read_text() != content:
            path.write_text(content)
            print(path.relative_to(root))


if __name__ == "__main__":
    import sys

    install(
        Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    )
