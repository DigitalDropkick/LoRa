"""Shared pure display formatting and fixed vocabulary for Web and Terminal interfaces."""

from __future__ import annotations

import datetime
import math
from zoneinfo import ZoneInfo

from meshdeck.station_config import load_station_config

DEFAULT_TZ = "America/New_York"
KM_TO_MILES = 0.621371
MILES_TO_FEET = 5280.0


def _finite(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def configured_tz_name() -> str:
    try:
        cfg = load_station_config()
        st = cfg.get("station") if isinstance(cfg.get("station"), dict) else {}
        tz = st.get("timezone") or cfg.get("timezone")
        if isinstance(tz, str) and tz.strip():
            ZoneInfo(tz.strip())
            return tz.strip()
    except Exception:
        pass
    return DEFAULT_TZ


def fmt_distance(km: float | None) -> str:
    """Miles, one decimal at or over a mile, whole feet under. E.g. '22.6 mi', '640 ft'."""
    if not _finite(km) or float(km) < 0:
        return "—"
    miles = float(km) * KM_TO_MILES
    if miles >= 1.0:
        return f"{miles:.1f} mi"
    feet = max(0, round(miles * MILES_TO_FEET))
    return f"{feet} ft"


def fmt_time(
    epoch: float | None,
    *,
    detail: bool = False,
    now: float | None = None,
    tz_name: str | None = None,
) -> str:
    """Main views: local HH:MM today, Tue HH:MM this week, Nov 3 older. Detail: Nov 12 07:23:04 (12:23:04 UTC)."""  # noqa: E501
    if not _finite(epoch) or float(epoch) <= 0:
        return "never"
    zone_str = tz_name or configured_tz_name()
    try:
        tz = ZoneInfo(zone_str)
    except Exception:
        tz = datetime.UTC
    dt_utc = datetime.datetime.fromtimestamp(float(epoch), tz=datetime.UTC)
    dt_loc = dt_utc.astimezone(tz)
    if detail:
        loc_part = f"{dt_loc.strftime('%b')} {dt_loc.day} {dt_loc.strftime('%H:%M:%S')}"
        utc_part = dt_utc.strftime("%H:%M:%S UTC")
        return f"{loc_part} ({utc_part})"
    ref_ts = float(now) if _finite(now) else datetime.datetime.now(tz=datetime.UTC).timestamp()
    ref_loc = datetime.datetime.fromtimestamp(ref_ts, tz=datetime.UTC).astimezone(tz)
    if dt_loc.date() == ref_loc.date():
        return dt_loc.strftime("%H:%M")
    days_diff = (ref_loc.date() - dt_loc.date()).days
    if 0 < days_diff < 7:
        return dt_loc.strftime("%a %H:%M")
    return f"{dt_loc.strftime('%b')} {dt_loc.day}"


def fmt_age(seconds: float | None) -> str:
    """One unit: '40s', '12m', '3h', '5d'."""
    if not _finite(seconds) or float(seconds) < 0:
        return "—"
    s = int(float(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def fmt_percent(pct: float | None) -> str:
    """One decimal under 10, none at or above 10: '3.4%', '31%'."""
    if not _finite(pct):
        return "—"
    val = float(pct)
    if abs(val) < 10.0 and val != 0.0:
        return f"{val:.1f}%"
    return f"{round(val)}%"


def fmt_snr(snr_db: float | None) -> str:
    """SNR one decimal with unit: '-4.0 dB'."""
    if not _finite(snr_db):
        return "—"
    return f"{float(snr_db):.1f} dB"


def fmt_rssi(rssi_dbm: float | None) -> str:
    """RSSI whole number with unit: '-102 dBm'."""
    if not _finite(rssi_dbm):
        return "—"
    return f"{round(float(rssi_dbm))} dBm"


def fmt_voltage(volts: float | None) -> str:
    """Voltage two decimals: '4.32 V'."""
    if not _finite(volts):
        return "—"
    return f"{float(volts):.2f} V"


def fmt_count_of(part: int | None, total: int | None, suffix: str = "") -> str:
    """Words, not a slash: '28 of 433'."""
    p = int(part or 0)
    t = int(total or 0)
    base = f"{p} of {t}"
    return f"{base} {suffix.strip()}" if suffix.strip() else base


def arrival_word(raw: str | None, *, local: bool = False) -> dict:
    if local:
        return {"word": "this station · online", "symbol": "●", "tone": "good"}
    s = str(raw or "").strip()
    if s in {"Direct indication", "RF direct", "direct_rf", "heard direct"}:
        return {"word": "heard direct", "symbol": "●", "tone": "good"}
    if s in {"Relayed indication", "RF relayed", "relayed_rf", "heard relayed"}:
        return {"word": "heard relayed", "symbol": "▲", "tone": "warn"}
    if s == "RF unknown hops":
        return {"word": "heard over radio", "symbol": "●", "tone": "good"}
    if s in {"MQTT-reported", "MQTT-assisted", "MQTT only", "mqtt_only", "heard over internet"}:
        return {"word": "heard over internet", "symbol": "◆", "tone": "internet"}
    return {"word": "not heard", "symbol": "?", "tone": "dim"}


def test_word(raw_state: str | None, *, local: bool = False) -> dict:
    if local:
        return {"word": "this station · online", "symbol": "●", "tone": "good"}
    s = str(raw_state or "").strip()
    if s in {"responded", "late-response", "answered", "healthy", "OBSERVED-NORMAL", "normal"}:
        w = "normal" if s in {"OBSERVED-NORMAL", "normal", "healthy"} else "answered"
        return {"word": w, "symbol": "✓", "tone": "good"}
    if s in {"timed-out", "Timed out · unconfirmed", "unconfirmed", "no answer"}:
        return {"word": "no answer", "symbol": "?", "tone": "dim"}
    if s in {"Known", "Known · untested", "not tested", ""}:
        return {"word": "not tested", "symbol": "?", "tone": "dim"}
    if s in {"submitted", "acknowledged", "degraded", "stale"}:
        return {"word": s, "symbol": "▲", "tone": "warn"}
    if s in {"failed", "Reported failure", "critical"}:
        return {"word": "critical" if s == "critical" else "failed", "symbol": "✕", "tone": "bad"}
    return {"word": s.lower(), "symbol": "?", "tone": "dim"}


test_word.__test__ = False  # type: ignore[attr-defined]


def message_word(status: str | None) -> dict:
    s = str(status or "").strip().lower()
    if s in {"delivered", "acknowledged", "simulated"}:
        return {"word": s, "symbol": "✓", "tone": "good"}
    if s in {"queued", "waiting"}:
        return {"word": "waiting", "symbol": "▲", "tone": "warn"}
    if s.startswith("failed"):
        return {"word": "failed", "symbol": "✕", "tone": "bad"}
    return {"word": "no answer", "symbol": "?", "tone": "dim"}


def signal_word(snr_db: float | None) -> dict:
    if not _finite(snr_db):
        return {"word": "—", "symbol": "?", "tone": "dim"}
    v = float(snr_db)
    if v >= 0.0:
        return {"word": fmt_snr(v), "symbol": "●", "tone": "good"}
    if v >= -10.0:
        return {"word": fmt_snr(v), "symbol": "▲", "tone": "warn"}
    return {"word": fmt_snr(v), "symbol": "✕", "tone": "bad"}


def node_display_name(node: dict | None) -> str:
    """Show short name and long name; show hex ID only when a node has no name."""
    if not isinstance(node, dict):
        return "Unknown"
    nid = str(node.get("id") or node.get("node") or "").strip()
    long_name = str(node.get("name") or "").strip()
    short_name = str(node.get("short_name") or "").strip()
    has_long = bool(long_name and long_name != nid and not long_name.startswith("!"))
    has_short = bool(short_name and short_name != nid and short_name != long_name)
    if has_long and has_short:
        return f"{short_name} · {long_name}"
    if has_long:
        return long_name
    if has_short:
        return short_name
    return nid or "Unknown"


def route_summary_word(transport_str: str | None, forward: dict | None, back: dict | None) -> str:
    """Defect #5: Clear route summary without contradictory LoRa reception; full path Unknown."""
    tr = str(transport_str or "")
    if tr == "MQTT-assisted":
        return "Arrived over the internet (MQTT)."
    if tr == "Simulated":
        return "Simulated route test."
    fwd_rep = bool(isinstance(forward, dict) and forward.get("reported"))
    bck_rep = bool(isinstance(back, dict) and back.get("reported"))
    if tr.startswith("LoRa"):
        if fwd_rep and bck_rep:
            return "Heard over radio. Route reported in both directions."
        return "Heard over radio. Route not fully reported."
    if fwd_rep or bck_rep:
        return "Route reported. Transport unknown."
    return "Route not reported."
