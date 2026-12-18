"""Serve completed Kentucky archives over a private Tailscale address to one station."""

import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(sys.argv[1])
LAYERS = {
    k: v for k, v in json.loads(Path(sys.argv[2]).read_text()).items() if k.startswith("kentucky-")
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.client_address[0] != sys.argv[4]:
            return self.send_error(403)
        if self.path == "/catalog":
            data = {}
            for name in LAYERS:
                path = ROOT / (name + ".pmtiles")
                if not path.is_symlink() and path.is_file():
                    data[name] = path.stat().st_size
            payload = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        name = self.path[1:]
        match = re.fullmatch(r"bytes=([0-9]{1,20})-([0-9]{1,20})", self.headers.get("Range", ""))
        if (name not in LAYERS and not re.fullmatch("aerial-[a-f0-9]{16}", name)) or not match:
            return self.send_error(404)
        start, end = map(int, match.groups())
        try:
            fd = os.open(ROOT / (name + ".pmtiles"), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return self.send_error(404)
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(fd)
            if not start <= end < start + 8388608 or start >= st.st_size:
                return self.send_error(416)
            end = min(end, st.st_size - 1)
            stream.seek(start)
            payload = stream.read(end - start + 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{st.st_size}")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("ETag", f'"{st.st_size}-{st.st_mtime_ns}"')
            self.end_headers()
            self.wfile.write(payload)

    def log_message(self, *args):
        pass


ThreadingHTTPServer((sys.argv[3], 9786), Handler).serve_forever()
