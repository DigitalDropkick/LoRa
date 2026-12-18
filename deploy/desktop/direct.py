"""One isolated GUI per authorized connection. Only loopback TCP inside PrivateNetwork."""

import os
import select
import socket
import subprocess
import threading
import time


def pump(a, b):
    while True:
        for src in select.select([a, b], [], [])[0]:
            data = src.recv(65536)
            if not data:
                return
            (b if src is a else a).sendall(data)


def run_radio(server, link):
    try:
        server.settimeout(175)
        with server, server.accept()[0] as app:
            server.close()
            link.settimeout(8)
            link.sendall(b"G")
            if link.recv(1) != b"Y":
                return
            app.settimeout(5)
            pump(app, link)
    finally:
        os._exit(0)


def run():
    control = socket.socket(fileno=0)
    control.settimeout(5)
    marker, fds, *_ = socket.recv_fds(control, 1, 1)
    if marker != b"D" or len(fds) != 1:
        return
    link = socket.socket(fileno=fds[0])
    listener = socket.socket()
    listener.bind(("127.0.0.1", 4403))
    listener.listen(1)
    threading.Thread(target=run_radio, args=(listener, link), daemon=True).start()
    gui = subprocess.Popen(
        ["/bin/bash", "/opt/meshdeck-direct/session.sh"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def wait_gui():
        gui.wait()
        os._exit(0)

    threading.Thread(target=wait_gui, daemon=True).start()
    with socket.socket(socket.AF_UNIX) as display:
        for _ in range(100):
            try:
                display.connect("/tmp/display")
                break
            except (ConnectionRefusedError, FileNotFoundError):
                time.sleep(0.1)
        else:
            return
        display.settimeout(5)
        pump(control, display)


if __name__ == "__main__":
    run()
