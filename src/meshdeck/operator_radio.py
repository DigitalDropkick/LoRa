"""Local operator checks and a single, pinned PKI remote LoRa operation."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import socket
import struct
import time
from pathlib import Path

from meshtastic.protobuf import admin_pb2, mesh_pb2, portnums_pb2

from meshdeck.model import MeshError
from meshdeck.shell_transport import reply_policy_safe
from meshdeck.station_config import load_station_config, station_config_path


def policy():
    path = station_config_path().with_name("operator.json")
    st = path.lstat()
    if not path.is_file() or path.is_symlink() or st.st_mode & 0o077 or st.st_uid != os.getuid():
        raise PermissionError("Unsafe operator policy")
    return json.loads(path.read_text())


def check_operator(conn, uid):
    # Older stations without operator delegation retain their original contact policy.
    if not station_config_path().with_name("operator.json").exists():
        return
    config = policy()
    pid, user, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    expected = config["gateway"]
    path = Path(f"/proc/{pid}/cgroup").read_text().strip()
    if user != uid or not path.startswith(expected + "/") and path != expected:
        raise PermissionError("Use the authenticated operator gateway")


def require(ok):
    if not ok:
        raise MeshError("Remote identity, session, response or policy could not be verified.")


def sync_local_clock(radio, *, confirm=False):
    """Explicit owner repair. The caller cannot choose a time or destination."""
    require(confirm is True and radio.spec.kind == "serial")
    local = int(load_station_config()["station"]["local_node_id"].removeprefix("!"), 16)
    iface = radio.iface
    require(iface.myInfo.my_node_num == local and iface.localNode.nodeNum == local)
    require(iface.isConnected.is_set())
    own = iface.localNode.localConfig.security.public_key
    require(len(own) == 32 and hashlib.sha256(own).hexdigest() == policy()["local"])
    iface.localNode.setTime(int(time.time()))
    return {"status": "submitted", "verify": "check the next raw RX timestamp"}


def solar_hops(radio, value=None):
    """The target, local radio and both pins come from private station files only."""
    require(radio.spec.kind == "serial")
    require(value is None or type(value) is int and 1 <= value <= 7)
    cfg = load_station_config()
    pins = policy()
    local = int(cfg["station"]["local_node_id"].removeprefix("!"), 16)
    remote = int(cfg["radio_chat"]["solar"].removeprefix("!"), 16)
    require(local != remote and remote not in (0, 0xFFFFFFFF))
    iface = radio.iface

    def identity():
        require(iface.myInfo.my_node_num == local and iface.localNode.nodeNum == local)
        require(iface.isConnected.is_set() and reply_policy_safe(iface))
        own = iface.localNode.localConfig.security.public_key
        require(len(own) == 32 and hashlib.sha256(own).hexdigest() == pins["local"])
        node = iface.nodesByNum[remote]
        require(not node.get("isIgnored") and node["user"]["id"] == f"!{remote:08x}")
        key = node["user"]["publicKey"]
        if isinstance(key, str):
            key = base64.b64decode(key, validate=True)
        require(len(key) == 32 and hashlib.sha256(key).hexdigest() == pins["solar"])
        return key

    def exchange(message, read):
        public = identity()
        response = queue.Queue(maxsize=1)

        def receive(packet):
            if "raw" in packet and response.empty():
                response.put_nowait(packet["raw"])

        sent = iface.sendData(
            message,
            destinationId=remote,
            portNum=portnums_pb2.ADMIN_APP,
            wantAck=True,
            wantResponse=read,
            onResponse=receive,
            onResponseAckPermitted=not read,
            channelIndex=0,
            hopLimit=3,
            pkiEncrypted=True,
            publicKey=public,
        )
        try:
            raw = response.get(timeout=8)
        except queue.Empty:
            raise MeshError("No verified Solar response. Read back before retrying.") from None
        require(sent.id and raw.decoded.request_id == sent.id)
        require(getattr(raw, "from") == remote and raw.to == local)
        require(not raw.via_mqtt and raw.transport_mechanism == 1)
        if not raw.rx_time or abs(raw.rx_time - time.time()) > 90:
            raise MeshError("Stale RX timestamp. Check the local radio clock.")
        if read:
            require(raw.pki_encrypted and raw.public_key == public)
            require(raw.decoded.portnum == portnums_pb2.ADMIN_APP)
            return admin_pb2.AdminMessage.FromString(raw.decoded.payload)
        require(raw.decoded.portnum == portnums_pb2.ROUTING_APP)
        route = mesh_pb2.Routing.FromString(raw.decoded.payload)
        require(route.WhichOneof("variant") == "error_reason" and route.error_reason == 0)

    admin = admin_pb2.AdminMessage
    data = exchange(admin(get_config_request=admin.ConfigType.LORA_CONFIG), True)
    require(data.HasField("get_config_response") and data.get_config_response.HasField("lora"))
    section = data.get_config_response.lora
    require(0 <= section.hop_limit <= 7)
    result = {"hop_limit": section.hop_limit, "source": "pinned PKI LoRa response"}
    if value is None or value == section.hop_limit:
        return result
    require(len(data.session_passkey) == 8 and section.region != 0 and section.tx_enabled)
    require(section.region == iface.localNode.localConfig.lora.region)
    change = admin(session_passkey=data.session_passkey)
    change.set_config.lora.CopyFrom(section)
    change.set_config.lora.hop_limit = value
    require(change.ByteSize() <= 200)
    try:
        exchange(change, False)
    finally:
        change.Clear()
        data.Clear()
    return {**result, "submitted": value}
