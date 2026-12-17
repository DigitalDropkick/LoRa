"""Owner-delegated management of one handheld on the existing local USB session."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import tempfile
import time

from google.protobuf.message import DecodeError
from meshtastic.protobuf import admin_pb2

from meshdeck.model import MeshError
from meshdeck.radio_status import public_identity
from meshdeck.shell_transport import AUDITED_FIRMWARE

OPS = {"pause", "resume", "contact", "check-contact", "add-contact"}


class ContactError(ValueError):
    """Only fixed, operator-safe messages. No contact data or SDK exceptions."""


def parse_contact(url, peer):
    """Parse locally. Do not follow links, import flags, or forward unknown fields."""
    if not isinstance(url, str) or len(url) > 1024:
        raise ContactError("Expected a public Meshtastic contact link on stdin.")
    match = re.fullmatch(r"https://meshtastic\.org/v/?#([A-Za-z0-9_-]+)={0,2}", url.strip())
    if not match:
        raise ContactError("Expected a meshtastic.org/v/ contact, never a channel link.")
    try:
        token = match[1]
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        contact = admin_pb2.SharedContact.FromString(raw)
    except (ValueError, DecodeError) as exc:
        raise ContactError("Malformed contact.") from exc
    user = contact.user
    if (
        contact.node_num != int(peer[1:], 16)
        or user.id.lower() not in ("", peer)
        or contact.should_ignore
    ):
        raise ContactError("Contact must identify the configured handheld and cannot block it.")
    key = user.public_key
    if len(key) != 32 or int.from_bytes(key, "little") in (0, 1):
        raise ContactError("A valid public key is required.")
    if (
        len(user.macaddr) not in (0, 6)
        or len(user.long_name.encode()) > 39
        or len(user.short_name.encode()) > 4
        or not (user.long_name + user.short_name).isprintable()
    ):
        raise ContactError("Invalid contact metadata.")
    # Never propagate an arbitrary admin payload, ignore flag or unknown extensions.
    clean = admin_pb2.SharedContact(node_num=contact.node_num, manually_verified=True)
    clean.user.id = peer
    clean.user.public_key = key
    clean.user.long_name = user.long_name or peer
    clean.user.short_name = user.short_name or peer[-4:]
    clean.user.macaddr = user.macaddr
    clean.user.hw_model = user.hw_model
    clean.user.role = user.role
    clean.user.is_licensed = user.is_licensed
    canonical = base64.urlsafe_b64encode(clean.SerializeToString()).decode().rstrip("=")
    return hashlib.sha256(key).hexdigest(), "https://meshtastic.org/v/#" + canonical


def usb_contact(radio, args):
    """Read the exact USB owner, or install only a validated contact on that owner."""
    from meshdeck.radio_chat import config

    cfg = config()
    iface = radio.iface
    if (
        not cfg
        or cfg.get("contact_admin") is not True
        or radio.spec.kind != "serial"
        or iface.metadata.firmware_version != AUDITED_FIRMWARE
        or iface.myInfo.my_node_num != int(cfg["local"][1:], 16)
        or iface.localNode.nodeNum != iface.myInfo.my_node_num
    ):
        raise MeshError("Contact management is unavailable for this station.")
    peer = cfg["peer"]
    number = int(peer[1:], 16)
    node = (iface.nodesByNum or {}).get(number) or {}
    seen = public_identity(node.get("user") or {})["public_key_fingerprint"]
    if "url" not in args:
        return {"current": seen, "loaded": radio.loaded_keys.get(number)}
    if args.get("verified") is not True or node.get("isIgnored"):
        raise MeshError("An ignored or unverified contact cannot be replaced.")
    digest, url = parse_contact(args["url"], peer)
    if not hmac.compare_digest(digest, args["expected"]):
        raise MeshError("Contact changed during confirmation.")
    # Local SDK operation only. Do not delete the old record or use remote admin.
    if not iface.localNode.addContactURL(url):
        raise MeshError("Contact write unconfirmed. Check before retrying.")
    return {"submitted": True}


class ContactState:
    """Keep the mutable pin and pause state separate from the read-only station policy."""

    def __init__(self, root, cfg):
        self.enabled = cfg.get("contact_admin") is True
        self.pin = cfg["sha256"]
        self.paused = False
        self.epoch = secrets.token_hex(12)
        if not self.enabled:
            return
        self.path = root / "radio-contact.json"
        self.anchor = {k: cfg[k] for k in ("peer", "local", "sha256", "agent_uid")}
        if not self.path.exists() and not self.path.is_symlink():
            # Missing state must never reactivate an old key after a rotation.
            self.save(self.pin, True)
            return
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ContactError("Contact state must be private.")
        record = json.loads(self.path.read_text())
        if (
            not isinstance(record, dict)
            or record.get("anchor") != self.anchor
            or type(record.get("paused")) is not bool
            or not isinstance(record.get("pin"), str)
            or not re.fullmatch("[0-9a-f]{64}", record["pin"])
        ):
            raise ContactError("Invalid contact state or changed station policy.")
        self.pin = record["pin"]
        self.paused = record["paused"]

    def save(self, pin, paused):
        record = {"anchor": self.anchor, "pin": pin, "paused": paused, "updated": int(time.time())}
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as f:
            json.dump(record, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self.path)
        self.pin = pin
        self.epoch = secrets.token_hex(12)
        self.paused = paused
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @staticmethod
    def matches(keys, pin):
        return keys["current"] == keys["loaded"] == pin

    def command(self, chat, req):
        op = req["op"]
        if not self.enabled or op not in OPS:
            raise ContactError("Contact administration is disabled.")
        if op == "pause":
            chat.check_policy()
            self.pause(chat)
            return {"paused": True}
        s = chat.station()
        keys = s.call("usb_contact")
        if op == "contact":
            return {
                "paused": self.paused,
                "matches": self.matches(keys, self.pin),
                "active_prefix": self.pin[:12],
                "radio_prefix": (keys["loaded"] or "")[:12],
            }
        if op == "resume":
            if not self.matches(keys, self.pin):
                raise ContactError("Radio and active pin differ. Verify the owner contact first.")
            if self.paused:
                self.save(self.pin, False)
            return {"paused": False, "matches": True}
        digest, url = parse_contact(req.get("url"), chat.cfg["peer"])
        if op == "check-contact":
            return {
                "sha256": digest,
                "matches_radio": self.matches(keys, digest),
                "matches_pin": self.pin == digest,
                "paused": self.paused,
            }
        if req.get("verified") is not True:
            raise ContactError("Use only the owner-provided handheld contact with --verified.")
        if not self.paused:
            raise ContactError("Pause radio chat before adding a contact.")
        changed = not self.matches(keys, digest)
        if changed:
            self.install(chat, s, url, digest)
        # Commit only after both the serial handshake and current SDK record agree.
        if not self.matches(chat.station().call("usb_contact"), digest):
            raise ContactError("Readback mismatch. Chat stays paused. Check before retrying.")
        self.save(digest, True)
        return {
            "paused": True,
            "matches": True,
            "radio_updated": changed,
            "active_prefix": digest[:12],
        }

    def pause(self, chat):
        if chat.pending:
            raise ContactError("An agent turn is running. Wait for it to finish before pausing.")
        if not self.paused:
            self.save(self.pin, True)
        chat.discard_waiting()

    def install(self, chat, session, url, digest):
        daemon = chat.daemon
        with daemon.session_lock:
            if chat.station(tx=True) is not session:
                raise ContactError("Radio session changed. Recheck the contact.")
            with daemon.store.lock:
                db = daemon.store.db
                if (
                    db.execute(
                        "SELECT 1 FROM outbound_queue WHERE state='queued' LIMIT 1"
                    ).fetchone()
                    or db.execute(
                        "SELECT 1 FROM diagnostic_requests WHERE deadline>? LIMIT 1", (time.time(),)
                    ).fetchone()
                ):
                    raise ContactError(
                        "A send or diagnostic is pending. Wait before changing contacts."
                    )
            chat.reserve("contact", 30)
            session.call("usb_contact", url=url, expected=digest, verified=True)
            # The SDK's live cache can differ from the on-device NodeDB. Reopen only
            # the supervised serial session and wait for a fresh configuration dump.
            time.sleep(1)
            if chat.stop.is_set():
                raise ContactError("Station stopping. Recheck the contact after startup.")
            session.close()
            daemon._ensure_connected()
