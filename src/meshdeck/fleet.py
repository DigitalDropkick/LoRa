"""Two local SDK workers, one station store and a restricted owner interface."""

import hashlib
import os
import threading
import time
from dataclasses import dataclass

from meshdeck.connection import Session
from meshdeck.model import ConnectionSpec, MeshError, node_id
from meshdeck.operator_radio import policy
from meshdeck.station_config import load_station_config
from meshdeck.sweeps import SweepController, load_sweep


@dataclass(frozen=True)
class SolarSpec(ConnectionSpec):
    observer = True
    expected: str = ""
    fingerprint: str = ""

    def verify(self, iface):
        # Called inside the isolated SDK process before ready and before each command.
        key = iface.localNode.localConfig.security.public_key
        if not (
            iface.isConnected.is_set()
            and iface.myInfo.my_node_num == iface.localNode.nodeNum
            and node_id(iface.myInfo.my_node_num, broadcast=False) == self.expected
            and len(key) == 32
            and any(key)
            and hashlib.sha256(key).hexdigest() == self.fingerprint
        ):
            raise MeshError("Solar identity unavailable or changed.")


class SolarSession(Session):
    def _event(self, event):
        # No second chat history, responder, shell, or MQTT bridge.
        if event.get("kind") == "message":
            event = {
                k: event[k]
                for k in (
                    "sender",
                    "target",
                    "direction",
                    "time",
                    "packet_id",
                    "transport",
                    "via_mqtt",
                    "hop_start",
                    "hop_limit",
                    "channel",
                    "snr",
                    "rssi",
                    "relay_node",
                )
                if k in event
            }
            event["kind"] = "packet"
        if event.get("kind") != "mqtt_envelope":
            super()._event(event)


def matches(session, expected):
    return bool(
        session
        and expected
        and session.connected
        and session.scope == "radio:" + expected
        and session.snapshot.get("local_id") == expected
        and not session.snapshot.get("demo", False)
    )


class Fleet:
    def __init__(self, daemon):
        self.daemon = daemon
        self.store = daemon.store
        self.ids = {}
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.thread = self.solar = self.starting = None
        self.state = "unconfigured"

    def start(self):
        try:
            cfg = load_station_config()
            if not cfg.get("radio_chat", {}).get("solar"):
                return
            rook = node_id(cfg["station"]["local_node_id"], broadcast=False)
            solar = node_id(cfg["radio_chat"]["solar"], broadcast=False)
            if rook == solar or not matches(self.daemon.session, rook):
                self.state = "station mismatch"
                return
            self.ids = {"rook": rook, "solar": solar}
            link = cfg.get("solar_collector", {})
            if link.get("enabled") is not True:
                return
            kind, target = link["kind"], link["target"]
            primary = self.daemon.spec
            if kind not in {"serial", "ble", "tcp"} or (
                kind == primary.kind
                and os.path.realpath(target) == os.path.realpath(primary.target)
            ):
                raise MeshError("Invalid Solar endpoint.")
            self.spec = SolarSpec(
                kind, target, link.get("port", 4403), expected=solar, fingerprint=policy()["solar"]
            )
            self.state = "connecting"
            self.thread = threading.Thread(target=self._run, daemon=True, name="solar-collector")
            self.thread.start()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, MeshError):
            self.state = "configuration unavailable"

    def _run(self):
        while not self.stop.is_set():
            session = SolarSession(self.spec, self.store)
            controller = None
            try:
                with self.lock:
                    if self.stop.is_set():
                        return
                    self.starting = session
                session.start()
                if self.stop.is_set():
                    return
                if not matches(session, self.ids["solar"]):
                    raise MeshError("Unexpected secondary station.")
                controller = SweepController(self.store, lambda s=session: s, recover=False)
                primary = self.daemon.sweeps
                controller.step_lock = primary.step_lock
                controller.peer_scope = "radio:" + self.ids["rook"]
                primary.peer_scope = session.scope
                self.store.sync_node_archive(session.snapshot)
                self.store.station_heartbeat(session.snapshot, True, time.time())
                with self.lock:
                    self.starting = None
                    self.solar = controller
                    self.state = "connected"
                controller.start_thread()
                while not self.stop.wait(30) and session.connected:
                    if getattr(session.client, "native", False):
                        self.store.station_heartbeat(session.snapshot, True, time.time())
                        continue
                    session.call("snapshot")
                    if not matches(session, self.ids["solar"]):
                        break
                    self.store.sync_node_archive(session.snapshot)
                    self.store.station_heartbeat(session.snapshot, True, time.time())
            except Exception:
                # SDK errors may contain credentials. Never forward their text.
                pass
            finally:
                with self.lock:
                    self.starting = None
                    self.solar = None
                    self.state = "unavailable or identity check failed"
                try:
                    if controller:
                        controller.close()
                        self.store.station_heartbeat(session.snapshot, False, time.time())
                finally:
                    session.close()
            self.stop.wait(1 if getattr(session.client, "native", False) else 30)

    def close(self):
        self.stop.set()
        with self.lock:
            starting = self.starting
            if self.solar:
                self.solar.stop_event.set()
        if starting:
            starting.close()
        if self.thread:
            self.thread.join(timeout=45)

    def command(self, action, radio="both", hops=3, hours=24, node=None, page=0, end=None):
        if not self.ids:
            return {"unavailable": self.state}
        if radio not in ("rook", "solar", "both"):
            raise MeshError("Unknown station.")
        selected = self.ids if radio == "both" else {radio: self.ids[radio]}
        if action in ("coverage", "observations", "traces", "jobs"):
            from meshdeck.fleet_history import report

            return report(self.store, selected, action, hours, node, page, end)
        if action not in ("preview", "start", "status", "pause", "resume", "cancel") or (
            type(hops) is not int or not 1 <= hops <= 7
        ):
            raise MeshError("Invalid survey command.")
        result = {}
        with self.lock:
            for name, expected in selected.items():
                controller = self.solar if name == "solar" else self.daemon.sweeps
                session = controller.session_provider() if controller else None
                if not matches(session, expected):
                    result[name] = {
                        "unavailable": self.state if not controller else "offline or wrong radio",
                        "last_job": load_sweep(self.store, "radio:" + expected)["state"],
                    }
                    continue
                try:
                    options = (
                        {"hops": hops, "label": "Owner sweep " + name}
                        if action in ("preview", "start")
                        else {}
                    )
                    if node is not None and action in ("preview", "start"):
                        options["targets"] = [node_id(node, broadcast=False)]
                    job = controller.command(action, **options)
                    result[name] = dict(
                        job_view(job),
                        connected=True,
                        snapshot_at=session.snapshot.get("snapshot_at"),
                    )
                except MeshError:
                    result[name] = {"held": "Check current job, connection and eligible targets."}
        return result


def job_view(job):
    result = {
        k: job[k]
        for k in (
            "ident",
            "state",
            "created",
            "updated",
            "completed",
            "remaining",
            "total",
            "excluded_count",
            "current",
            "next_at",
        )
        if k in job
    }
    result["hops"] = job.get("options", {}).get("hops")
    result["targets"] = [
        {k: t[k] for k in ("node", "state", "result", "request_ident", "submitted") if k in t}
        for t in job["targets"]
    ]
    return result
