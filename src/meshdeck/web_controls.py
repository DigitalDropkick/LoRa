"""Device-bound radio controls. Browser requests never select a socket or RPC method."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from contextlib import closing

from meshdeck.connection import SocketClient
from meshdeck.model import ConnectionSpec, MeshError, node_id, secret_field, validate_text

LOG = logging.getLogger("uvicorn.error")
RADIOS = ("rook", "solar")
SWEEPS = {"start", "pause", "resume", "cancel"}
LABELS = {
    "traceroute": "Trace route",
    "request_nodeinfo": "Request advertised identity",
    "telemetry": "Request telemetry",
    "position_request": "Request position",
    "favorite": "Change favorite",
    "send": "Send message",
    "queue_send": "Queue until heard",
    "config_set": "Apply setting",
    "channel_rename": "Rename channel",
    "owner": "Rename Rook",
    "reboot": "Reboot Rook",
    "shutdown": "Shut down Rook",
    "solar_read": "Request Solar hop limit over LoRa",
    "solar_set": "Set Solar hop limit over LoRa",
    "shell_test_script": "Test installed script locally",
}
# Never offer credentials, security policy, or programmable text over HTTP.
GROUPS = {
    "device",
    "position",
    "power",
    "display",
    "lora",
    "bluetooth",
    "serial",
    "telemetry",
    "external_notification",
    "store_forward",
    "range_test",
    "audio",
    "neighbor_info",
    "detection_sensor",
    "ambient_lighting",
    "paxcounter",
    "traffic_management",
}


class Rejected(Exception):
    pass


def require(ok, reason="Invalid request. Refresh the radio panel and try again."):
    if not ok:
        raise Rejected(reason)


def string(body, key, size):
    value = body.get(key)
    require(isinstance(value, str) and value.strip() and len(value.encode()) <= size)
    return value


def integer(body, key, low, high):
    value = body.get(key)
    require(type(value) is int and low <= value <= high)
    return value


def editable(snapshot):
    return {
        item["path"]: item
        for item in snapshot.get("fields", [])
        if item.get("editable")
        and item["path"].split(".")[0] in GROUPS
        and not secret_field(item["path"])
        and item.get("value") != "<redacted>"
        and (not isinstance(item.get("value"), str) or item.get("choices"))
    }


def state(client, snap):
    status = client.call("fleet", action="status", radio="both")
    radios = {}
    for name in RADIOS:
        job = status.get(name) or {}
        radios[name] = {
            k: job.get(k) for k in ("connected", "state", "completed", "remaining", "hops")
        }
    scripts = snap.get("shell_status") or {}
    return {
        "radios": radios,
        "nodes": [
            {"id": n["id"], "name": n.get("name") or n["id"], "favorite": bool(n.get("favorite"))}
            for n in snap["nodes"]
            if not n.get("local") and not n.get("ignored")
        ],
        "channels": [
            {"index": c["index"], "name": c["name"]}
            for c in snap["channels"]
            if c["role"] != "DISABLED"
        ],
        "settings": [
            {k: v.get(k) for k in ("path", "value", "choices")} for v in editable(snap).values()
        ],
        "scripts": [s["name"] for s in scripts.get("scripts", []) if scripts.get("sandbox_ok")],
    }


def prepare(client, snap, body):
    radio = body.get("radio")
    action = body.get("action")
    require(radio in RADIOS and isinstance(action, str))
    args = {}
    if radio == "solar" and action == "traceroute":
        target = node_id(body.get("to"), broadcast=False)
        hops = integer(body, "hops", 1, 7)
        job = client.call("fleet", action="preview", radio=radio, node=target, hops=hops).get(
            radio, {}
        )
        require(
            job.get("state") == "preview" and [t["node"] for t in job["targets"]] == [target],
            "Solar does not have this eligible node. A targeted sweep requires the unified daemon.",
        )
        return (
            "fleet",
            dict(action="start", radio=radio, node=target, hops=hops),
            f"{target} · {hops} hops · one-target sweep",
            [target],
        )
    if action in SWEEPS:
        args = {"radio": radio, "action": action}
        if action == "start":
            args["hops"] = integer(body, "hops", 1, 7)
            job = client.call("fleet", action="preview", radio=radio, hops=args["hops"]).get(
                radio, {}
            )
            targets = [item["node"] for item in job.get("targets", [])]
            require(
                job.get("state") == "preview" and 0 < len(targets) <= 250,
                "No eligible targets or receiver unavailable.",
            )
            detail = f"{len(targets)} targets · {args['hops']} hops · at least 60 seconds apart"
            return "fleet", args, detail, targets
        job = client.call("fleet", action="status", radio=radio).get(radio, {})
        valid = {"pause": ["running"], "resume": ["paused"], "cancel": ["running", "paused"]}
        require(job.get("state") in valid[action] and job.get("ident"), "No matching active sweep.")
        return "fleet", args, f"Current sweep · {job.get('remaining', 0)} remaining", job["ident"]
    require(action in LABELS)
    if radio == "solar":
        require(action in {"solar_read", "solar_set"})
        if action == "solar_set":
            args["value"] = integer(body, "hops", 1, 7)
        return (
            "solar_hops",
            args,
            f"Authenticated via Rook · {args.get('value', 'read')} hops",
            None,
        )
    require(action not in {"solar_read", "solar_set"})
    detail = ""
    channels = {x["index"]: x["name"] for x in snap["channels"] if x["role"] != "DISABLED"}
    if action in {
        "request_nodeinfo",
        "telemetry",
        "position_request",
        "traceroute",
        "favorite",
        "send",
        "queue_send",
    }:
        target = body.get("to")
        if action == "send" and target == "^all":
            index = integer(body, "channel", 0, 7)
            require(index in channels)
            detail = f"Broadcast to everyone on channel {index} · {channels[index]}"
            args["channel"] = index
        else:
            target = node_id(target, broadcast=False)
            n = next((n for n in snap["nodes"] if n["id"] == target), None)
            require(n and not n.get("local") and not n.get("ignored"))
            detail = f"{n['name']} · {target}"
        args["to"] = target
        if action == "telemetry":
            metric = body.get("metric", "device_metrics")
            require(
                metric
                in (
                    "device_metrics",
                    "environment_metrics",
                    "power_metrics",
                    "air_quality_metrics",
                    "local_stats",
                )
            )
            args["metric"] = metric
            detail += " · " + metric.replace("_", " ")
        if action in ("traceroute", "request_nodeinfo"):
            args["hops"] = integer(body, "hops", 1, 7)
            detail += f" · {args['hops']} hops"
        elif action == "favorite":
            args["enabled"] = not n.get("favorite", False)
            detail += " · add favorite" if args["enabled"] else " · remove favorite"
        elif action in {"send", "queue_send"}:
            text = validate_text(string(body, "text", 200 if action == "queue_send" else 233))
            require(
                not text.lstrip().lower().startswith("!sh"), "Use the terminal for shell commands."
            )
            args["text"] = text
            if action == "queue_send":
                args["rf_only"] = True
            elif body.get("reply") is not None:
                args["reply_id"] = integer(body, "reply", 1, 0xFFFFFFFF)
                detail += f" · reply #{args['reply_id']}"
            detail += "\n" + text
    elif action == "config_set":
        path = string(body, "path", 100)
        require(path in editable(snap))
        args = {"path": path, "value": string(body, "value", 120)}
        change = client.call("config_preview", **args)
        detail = f"{path} · {change['before']} → {change['after']}\nThis may disconnect the radio."
    elif action == "owner":
        args = {"name": string(body, "name", 39), "short": string(body, "short", 4)}
        detail = f"{args['name']} / {args['short']}"
    elif action == "channel_rename":
        index = integer(body, "channel", 0, 7)
        require(index in channels)
        args = {"index": index, "name": string(body, "name", 11)}
        detail = f"Channel {index} · {channels[index]} → {args['name']}\nPeers may lose contact."
    elif action == "shell_test_script":
        script = string(body, "script", 80)
        require(script in state(client, snap)["scripts"])
        args = {"name": script}
        detail = f"Local sandbox · {script} · no transmission"
    else:
        require(action in {"reboot", "shutdown"})
        detail = "This interrupts collection. Restoring power may require physical access."
    return action, args, detail, None


class RadioControls:
    def __init__(self, socket, local, client_factory=SocketClient):
        self.spec = ConnectionSpec("socket", str(socket), timeout=30)
        self.local = node_id(local, broadcast=False)
        self.factory = client_factory
        self.lock = threading.Lock()
        self.pending = {}
        self.last = 0.0

    def handle(self, device, phase, body):
        require(
            self.lock.acquire(blocking=False),
            "Controls busy. Check station status before retrying.",
        )
        try:
            return self.run(device, phase, body)
        except Rejected:
            raise
        except (MeshError, ValueError, TypeError, KeyError, OSError, RuntimeError, AttributeError):
            raise Rejected(
                "Radio did not confirm this request. Check status before retrying."
            ) from None
        finally:
            self.lock.release()

    def run(self, device, phase, body):
        now = time.monotonic()
        require(isinstance(body, dict))
        self.pending = {key: p for key, p in self.pending.items() if p[1] > now}
        if phase == "apply":
            pending = self.pending.pop(device, None)
            require(
                pending and secrets.compare_digest(pending[0], string(body, "ticket", 100)),
                "Review expired or already used. Review again.",
            )
            _, _, body, original = pending
            require(now - self.last >= 2, "Please wait two seconds and review again.")
        with closing(self.factory(self.spec, lambda event: None)) as client:
            snap = client.ready()
            require(
                snap.get("local_id") == self.local
                and snap.get("scope") == "radio:" + self.local
                and not snap.get("demo"),
                "Station identity mismatch.",
            )
            if phase == "status":
                return state(client, snap)
            require(
                snap.get("connected")
                or (body.get("radio") == "solar" and body.get("action") in SWEEPS | {"traceroute"}),
                "Rook is offline.",
            )
            command = prepare(client, snap, body)
            op, args, detail, context = command
            if phase == "review":
                ticket = secrets.token_urlsafe(24)
                self.pending[device] = (ticket, time.monotonic() + 60, body, command)
                action = body["action"]
                return {
                    "ticket": ticket,
                    "title": body["radio"].title()
                    + " · "
                    + LABELS.get(action, action.title() + " sweep"),
                    "detail": detail,
                    "targets": context if isinstance(context, list) else [],
                }
            require(phase == "apply" and original == command, "Radio state changed. Review again.")
            self.last = time.monotonic()
            LOG.info("Owner requested %s on %s", body["action"], body["radio"])
            result = client.call(op, **args)
            if op == "fleet":
                job = result.get(args["radio"], {})
                require(
                    job.get("state"), "Sweep held or station unavailable. Check current status."
                )
                return {"message": "Sweep " + job["state"]}
            if op == "solar_hops":
                return {
                    "message": f"Solar reported {result['hop_limit']} hops."
                    + (
                        " Change submitted. Read again to verify."
                        if result.get("submitted")
                        else ""
                    )
                }
            if op == "shell_test_script":
                return {
                    "message": f"Sandbox finished · exit {result.get('exit_code', 'unknown')}."
                    " Output is not returned to the browser."
                }
            return {"message": "Request submitted. Check the radio or history for confirmation."}
