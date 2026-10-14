"""Protobuf-aware setting validation. Validate on a copy before any radio write."""

from __future__ import annotations

import json
import math

from google.protobuf.descriptor import FieldDescriptor as Field
from google.protobuf.json_format import MessageToDict

from meshdeck.model import MeshError, redact, secret_field

# These are the groups implemented by Node.writeConfig in the pinned SDK.
WRITABLE = {
    "device",
    "position",
    "power",
    "network",
    "display",
    "lora",
    "bluetooth",
    "security",
    "mqtt",
    "serial",
    "external_notification",
    "store_forward",
    "range_test",
    "telemetry",
    "canned_message",
    "audio",
    "remote_hardware",
    "neighbor_info",
    "detection_sensor",
    "ambient_lighting",
    "paxcounter",
    "traffic_management",
}


def as_dict(message, *, defaults: bool = True) -> dict:
    return MessageToDict(
        message, preserving_proto_field_name=True, always_print_fields_with_no_presence=defaults
    )


def config_view(node) -> dict:
    return redact({"radio": as_dict(node.localConfig), "modules": as_dict(node.moduleConfig)})


def settings_catalog(node) -> list[dict]:
    rows = []

    def walk(message, prefix, available):
        for field in message.DESCRIPTOR.fields:
            path = f"{prefix}.{field.name}"
            if field.message_type and not field.is_repeated:
                walk(getattr(message, field.name), path, available)
                continue
            secret = secret_field(path) or field.type == Field.TYPE_BYTES
            value = as_dict(message).get(field.name)
            rows.append(
                {
                    "path": path,
                    "value": "<redacted>" if secret else value,
                    "type": "enum"
                    if field.enum_type
                    else Field.Type.Name(field.type)
                    if hasattr(Field, "Type")
                    else str(field.type),
                    "choices": list(field.enum_type.values_by_name) if field.enum_type else [],
                    "editable": (
                        available
                        and not secret
                        and not field.is_repeated
                        and prefix.split(".")[0] in WRITABLE
                    ),
                }
            )

    for config in (node.localConfig, node.moduleConfig):
        for field in config.DESCRIPTOR.fields:
            if field.message_type:
                walk(getattr(config, field.name), field.name, config.HasField(field.name))
    return rows


def prepare_setting(node, path: str, value: str):
    parts = path.split(".")
    if len(parts) < 2 or parts[0] not in WRITABLE:
        raise MeshError("Use a supported setting path from 'config fields'.")
    if secret_field(path):
        raise MeshError("Secret fields are not editable in MeshDeck 0.1.")
    config = next(
        (
            c
            for c in (node.localConfig, node.moduleConfig)
            if parts[0] in c.DESCRIPTOR.fields_by_name
        ),
        None,
    )
    if config is None:
        raise MeshError("Unknown configuration group.")
    if not config.HasField(parts[0]):
        raise MeshError(
            "The radio did not provide this configuration group; writing it is disabled."
        )
    original = getattr(config, parts[0])
    candidate = type(original)()
    candidate.CopyFrom(original)
    message = candidate
    for name in parts[1:-1]:
        field = message.DESCRIPTOR.fields_by_name.get(name)
        if field is None or not field.message_type or field.is_repeated:
            raise MeshError("Unknown setting path. See 'config fields'.")
        message = getattr(message, name)
    field = message.DESCRIPTOR.fields_by_name.get(parts[-1])
    if not field or field.message_type or field.is_repeated or field.type == Field.TYPE_BYTES:
        raise MeshError("Choose an editable scalar setting from 'config fields'.")
    before = as_dict(message).get(field.name)
    try:
        if field.enum_type:
            if value.upper() not in field.enum_type.values_by_name:
                raise MeshError("Valid choices: " + ", ".join(field.enum_type.values_by_name))
            parsed = field.enum_type.values_by_name[value.upper()].number
        elif field.type == Field.TYPE_BOOL:
            if value.lower() not in {"true", "false"}:
                raise MeshError("Boolean values must be true or false.")
            parsed = value.lower() == "true"
        elif field.type == Field.TYPE_STRING:
            parsed = value
        elif field.type in {Field.TYPE_FLOAT, Field.TYPE_DOUBLE}:
            parsed = float(value)
            if not math.isfinite(parsed):
                raise ValueError
        else:
            parsed = int(value, 0)
        if path == "lora.hop_limit" and not 0 <= parsed <= 7:
            raise MeshError("Hop limit must be between 0 and 7.")
        setattr(message, field.name, parsed)
    except (ValueError, TypeError, OverflowError) as exc:
        raise MeshError("Value is not valid for this field's type or numeric range.") from exc
    after = as_dict(message).get(field.name)
    return original, candidate, {"path": path, "before": before, "after": after}


def preview_json(value: dict) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)
