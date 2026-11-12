#!/usr/bin/env python3
"""Apply cockpit daemon methods while preserving the station's agent/ping/reconnect code.

Use after backing up source and validating a staging copy. This does not change
radio settings, enrollment, service definitions, or restart the daemon.
"""

import ast
from pathlib import Path


def install(source_root, target_root):
    source_path = source_root / "src/meshdeck/daemon.py"
    target_path = target_root / "src/meshdeck/daemon.py"
    template, original = source_path.read_text(), target_path.read_text()
    if source_path.resolve() == target_path.resolve():
        return
    source_class = next(n for n in ast.parse(template).body if isinstance(n, ast.ClassDef))
    wanted = {
        "_send_shell_reply",
        "_shell_snapshot",
        "_ui_snapshot",
        "_refresh_loop",
        "_broadcast",
        "_accept_loop",
        "_client_handler",
        "stop",
    }
    methods = {
        n.name: "".join(template.splitlines(keepends=True)[n.lineno - 1 : n.end_lineno])
        for n in source_class.body
        if isinstance(n, ast.FunctionDef) and n.name in wanted
    }
    if set(methods) != wanted:
        raise ValueError("Unexpected source daemon layout")
    text = original
    if "from meshdeck.daemon_support import SocketFanout, enrich_snapshot" not in text:
        anchor = "from meshdeck.connection import Session\n"
        if text.count(anchor) != 1:
            raise ValueError("Unexpected target imports")
        text = text.replace(
            anchor,
            anchor + "from meshdeck.daemon_support import SocketFanout, enrich_snapshot\n",
            1,
        )
    if "self.fanout = SocketFanout()" not in text:
        anchor = "        self.shell_bridge = create_bridge(self._send_shell_reply)"
        if text.count(anchor) != 1:
            raise ValueError("Expected existing authenticated bridge integration")
        text = text.replace(
            anchor,
            """        self.fanout = SocketFanout()
        self.shell_stop = threading.Event()
        self.shell_bridge = create_bridge(
            self._send_shell_reply, on_event=self.fanout.broadcast,
            snapshot_provider=self._shell_snapshot,
        )""",
            1,
        )
    if 'name="meshdeck-snapshot"' not in text:
        anchor = "        accept_thread.start()"
        if text.count(anchor) != 1:
            raise ValueError("Unexpected daemon start layout")
        text = text.replace(
            anchor,
            anchor + "\n        threading.Thread("
            'target=self._refresh_loop, daemon=True, name="meshdeck-snapshot").start()',
            1,
        )
    target_class = next(n for n in ast.parse(text).body if isinstance(n, ast.ClassDef))
    lines = text.splitlines(keepends=True)
    edits, seen = [], set()
    for node in target_class.body:
        if isinstance(node, ast.FunctionDef) and node.name in methods:
            edits.append((node.lineno - 1, node.end_lineno, methods[node.name]))
            seen.add(node.name)
    if wanted - seen:
        additions = "\n" + "\n".join(methods[name] for name in sorted(wanted - seen))
        edits.append((target_class.end_lineno, target_class.end_lineno, additions))
    for start, end, replacement in sorted(edits, reverse=True):
        lines[start:end] = [replacement]
    result = "".join(lines)
    compile(result, str(target_path), "exec")
    # Local agent handlers and reconnect methods must remain untouched.
    old_ast, new_ast = ast.parse(original), ast.parse(result)

    def preserved(tree):
        return {
            n.name: ast.dump(n)
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef)
            and n.name
            in {
                "_handle_ai_dm",
                "_handle_ping",
                "_query_flux_local_ollama",
                "_ensure_connected",
                "_watchdog_loop",
                "_on_session_event",
            }
        }

    if preserved(old_ast) != preserved(new_ast):
        raise ValueError("Existing agent/ping/reconnect handlers changed")
    if original != result:
        target_path.write_text(result)
        print("Updated daemon cockpit hooks; existing agent/ping/reconnect handlers preserved")


if __name__ == "__main__":
    import sys

    install(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
