"""Fail-closed Serve authorization, independent of broad existing tailnet ACLs."""

from __future__ import annotations

import ipaddress
import json
import subprocess
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class AccessPolicy:
    host: str
    logins: tuple[str, ...] = ()
    devices: tuple[str, ...] = ()  # Stable node IDs; never tags or display names.


def whois(address):
    result = subprocess.run(
        ["/usr/bin/tailscale", "whois", "--json", address],
        capture_output=True,
        timeout=2,
        check=True,
    )
    if len(result.stdout) > 256 * 1024:
        raise ValueError("Identity response too large")
    return json.loads(result.stdout)


class ServeAccess:
    def __init__(self, policy, lookup=whois):
        if not policy.host or not (policy.logins or policy.devices):
            raise ValueError("Configure an exact Serve host and at least one authorized identity.")
        self.policy, self.lookup = policy, lookup
        self.cache = {}
        self.lock = threading.Lock()

    def allowed(self, request):
        try:
            if not request.client or not ipaddress.ip_address(request.client.host).is_loopback:
                return False
            required = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto")
            if any(len(request.headers.getlist(k)) != 1 for k in required):
                return False
            if len(request.headers.getlist("tailscale-user-login")) > 1:
                return False
            if "tailscale-funnel-request" in request.headers:
                return False
            if request.headers["x-forwarded-host"].lower() != self.policy.host.lower():
                return False
            if request.headers["x-forwarded-proto"] != "https":
                return False
            address = str(ipaddress.ip_address(request.headers["x-forwarded-for"]))
            ip = ipaddress.ip_address(address)
            if not (
                ip in ipaddress.ip_network("100.64.0.0/10")
                or ip in ipaddress.ip_network("fd7a:115c:a1e0::/48")
            ):
                return False
            with self.lock:
                cached = self.cache.get(address)
                if not cached or time.monotonic() - cached[0] > 30:
                    identity = self.lookup(address)
                    if len(self.cache) > 128:
                        self.cache.clear()
                    self.cache[address] = time.monotonic(), identity
                else:
                    identity = cached[1]
            node = identity.get("Node") or {}
            if node.get("Expired"):
                return False
            if node.get("StableID") in self.policy.devices:
                request.state.authorized_device = node["StableID"]
                return True
            login = (identity.get("UserProfile") or {}).get("LoginName")
            return bool(
                not node.get("Tags")
                and login in self.policy.logins
                and login == request.headers.get("tailscale-user-login")
                and login != "tagged-devices"
            )
        except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError):
            return False
