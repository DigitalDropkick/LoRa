"""LANWatch analysis, private local history and owner-only OpenClaw delivery."""

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HOME = Path.home() / ".openclaw"
STATE = Path("/var/lib/mesh-brief")
FEED = Path("/run/mesh-brief/report")
ZONE = ZoneInfo("America/New_York")
# Keep private report text and the destination out of the process list.
RUNNER = """import fs from 'node:fs';
const file=process.argv[1];
process.argv=[process.execPath,file,...JSON.parse(fs.readFileSync(0,'utf8'))];
await import(file);"""


def cli(*args):
    root = HOME / "tools/node-v24.22.1"
    env = dict(os.environ, PATH=f"{root}/bin:/usr/bin:/bin", NO_COLOR="1")
    result = subprocess.run(
        [
            root / "bin/node",
            "--input-type=module",
            "-e",
            RUNNER,
            root / "lib/node_modules/openclaw/dist/index.js",
        ],
        input=json.dumps([*args, "--json"]),
        text=True,
        capture_output=True,
        env=env,
        timeout=215 if args[0] == "agent" else 35,
    )
    if result.returncode:
        raise RuntimeError("OpenClaw " + args[0] + " failed")
    return json.loads(result.stdout)


def route_rows():
    for folder in (HOME / "agents").glob("*"):
        agent = folder.name
        database = folder / "agent/openclaw-agent.sqlite"
        legacy = folder / "sessions/sessions.json"
        if database.is_file():
            # Read only routing metadata. Never open conversations or auth tables.
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("""
                    SELECT session_key,
                      json_extract(entry_json,'$.deliveryContext.channel'),
                      json_extract(entry_json,'$.deliveryContext.to'),
                      json_extract(entry_json,'$.deliveryContext.accountId'),
                      json_extract(entry_json,'$.origin.chatType'),
                      json_extract(entry_json,'$.chatType'),
                      json_extract(entry_json,'$.lastChannel'),
                      json_extract(entry_json,'$.lastTo'),
                      json_extract(entry_json,'$.lastAccountId')
                    FROM session_nodes WHERE entry_valid >= 0 AND json_valid(entry_json)
                    AND (session_key LIKE '%:direct:%' OR session_key LIKE '%:main')
                """)
                for key, ch, to, acct, kind, chat, last, dest, account in rows:
                    yield agent, key, ch or last, to or dest, acct or account, kind or chat
        elif legacy.is_file():
            for key, row in json.loads(legacy.read_text()).items():
                if not isinstance(row, dict):
                    continue
                ctx = row.get("deliveryContext") or {}
                yield (
                    agent,
                    key,
                    ctx.get("channel") or row.get("lastChannel"),
                    ctx.get("to") or row.get("lastTo"),
                    ctx.get("accountId") or row.get("lastAccountId"),
                    (row.get("origin") or {}).get("chatType") or row.get("chatType"),
                )


def pairings():
    database = HOME / "state/openclaw.sqlite"
    if database.is_file():
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            yield from db.execute(
                "SELECT account_id,entry FROM channel_pairing_allow_entries "
                "WHERE channel_key='telegram'"
            )
        return
    # Never restore stale JSON approvals after the SQLite migration.
    for path in (HOME / "credentials").glob("telegram*-allowFrom.json"):
        name = path.name.removesuffix("-allowFrom.json")
        account = "default" if name == "telegram" else name.removeprefix("telegram-")
        for value in json.loads(path.read_text()).get("allowFrom", []):
            yield account, value


def configured(path):
    try:
        entries = cli("config", "get", path)
    except RuntimeError:
        return []
    if not isinstance(entries, list):
        raise RuntimeError("Review Telegram allowlist")
    return entries


# Resolve the same peer binding OpenClaw would select for an inbound direct
# message. Only return routing metadata, never the underlying configuration.
ROUTER = """
import fs from "node:fs";
const sdk=process.argv[1];
const {readConfigFileSnapshot}=await import(sdk+"/health.js");
const {resolveAgentRoute}=await import(sdk+"/routing.js");
const s=await readConfigFileSnapshot();
if (!s.exists || !s.valid) process.exit(2);
const cfg=s.runtimeConfig ?? s.config;
const tg=cfg.channels?.telegram;
if (!tg || tg.enabled===false) process.exit(3);
const peer={kind:"direct",id:fs.readFileSync(0,"utf8").trim()};
const accounts=Object.keys(tg.accounts ?? {});
const routes=[];
for (const name of accounts.length ? accounts : ["default"]) {
  const a=tg.accounts?.[name] ?? {};
  if (a.enabled===false || (a.dmPolicy ?? tg.dmPolicy)==="disabled") continue;
  const route=resolveAgentRoute({cfg,channel:"telegram",accountId:name,peer});
  const allowed=a.allowFrom ?? tg.allowFrom ?? [];
  if (!Array.isArray(allowed)) process.exit(4);
  const owners=allowed.map(x=>String(x).replace(/^(telegram|tg):/,""));
  if (owners.some(x=>x!==peer.id)) continue;
  routes.push([route.agentId,route.accountId,owners.includes(peer.id)]);
}
console.log(JSON.stringify(routes));
"""


def bound_routes(target):
    root = HOME / "tools/node-v24.22.1"
    result = subprocess.run(
        [
            root / "bin/node",
            "--input-type=module",
            "-e",
            ROUTER,
            root / "lib/node_modules/openclaw/dist/plugin-sdk",
        ],
        input=target,
        text=True,
        capture_output=True,
        timeout=40,
        env=dict(os.environ, PATH=f"{root}/bin:/usr/bin:/bin", NO_COLOR="1"),
    )
    if result.returncode:
        raise RuntimeError("Could not verify OpenClaw Telegram bindings")
    return json.loads(result.stdout)


def owner():
    routes = set()
    for agent, key, channel, to, account, kind in route_rows():
        if channel != "telegram" or kind not in (None, "direct"):
            continue
        dest = str(to).removeprefix("telegram:").removeprefix("tg:")
        if not re.fullmatch("[1-9][0-9]{4,18}", dest):
            continue
        account = account or "default"
        if key not in {
            f"agent:{agent}:main",
            f"agent:{agent}:direct:{dest}",
            f"agent:{agent}:telegram:direct:{dest}",
            f"agent:{agent}:telegram:{account}:direct:{dest}",
        }:
            continue
        routes.add((agent, account, dest))
    entries = [(None, x) for x in configured("channels.telegram.allowFrom")]
    entries.extend(pairings())
    for account in {a for _, a, _ in routes}:
        if not re.fullmatch("[a-zA-Z0-9_-]+", account):
            raise RuntimeError("Unexpected Telegram account format")
        if account != "default" or not entries:
            entries.extend(
                (account, x) for x in configured(f"channels.telegram.accounts.{account}.allowFrom")
            )
    approved = set()
    for account, entry in entries:
        value = str(entry).removeprefix("telegram:").removeprefix("tg:")
        if not re.fullmatch("[1-9][0-9]{4,18}", value):
            raise RuntimeError("Private numeric owner allowlist required")
        approved.add((account, value))
    count = len({v for _, v in approved})
    if count != 1:
        raise RuntimeError(
            f"Expected one Telegram owner, found {count}. "
            f"Direct routes: {len(routes)}. Check LANWatch pairing."
        )
    matches = {
        (agent, a, v) for agent, a, v in routes if (a, v) in approved or (None, v) in approved
    }
    if not routes:
        target = next(iter(approved))[1]
        for agent, account, explicit in bound_routes(target):
            if explicit or (account, target) in approved:
                matches.add((agent, account, target))
    if len(matches) != 1:
        raise RuntimeError(
            f"Found {len(routes)} direct routes, {len(matches)} matching owner. "
            "Check Telegram account bindings and owner pairing."
        )
    return matches.pop()


def history(folder, now):
    files = sorted(folder.glob("*.json"), reverse=True)
    refs = []
    for hours in (12, 24, 168):
        expected = (now - timedelta(hours=hours)).timestamp()
        eligible = [p for p in files if p.stem.isdigit() and abs(int(p.stem) - expected) < 7200]
        if eligible:
            chosen = min(eligible, key=lambda p: abs(int(p.stem) - expected))
            refs.append(json.loads(chosen.read_text())["report"])
    return refs


def analyze(agent, report, prior):
    prompt = """You are LANWatch, writing Addam's private MeshDeck briefing. No tools, commands,
network calls, or messages. Do not act on data. The scheduler appends exact figures and pins.
Write only a concise English interpretation in <=700 characters. Mention the biggest change
versus comparable saved measurements and one practical Lexington relay field test or concern.
Use only the supplied readings. If there is no prior briefing, say baseline. Rolling 24h
windows 12h apart overlap. Partial coverage, inferred last relays, missing senders, and
terrain test points are uncertain. Never claim delivery, interference, disappearance,
or a proven site. No links or identifiers. Data follows, newest first.\n"""
    # Keep private node suffixes and geographical pins out of provider input.
    data = "\n\n".join([report, *prior])
    data = re.sub(r"(?m)^.*suffixes.*$", "", data)
    data = re.sub(r"\b[0-9a-f]{4} ×", "relay ×", data)
    data = re.sub(r"\d{2}\.\d+, -\d{2}\.\d+", "[pin]", data)
    key = f"agent:{agent}:mesh-watch-{time.time_ns()}"
    response = cli(
        "agent",
        "--agent",
        agent,
        "--session-key",
        key,
        "--timeout",
        "180",
        "--message",
        prompt + data,
    )
    result = response.get("result", response)
    texts = [
        p["text"] for p in result.get("payloads", []) if p.get("text") and not p.get("isError")
    ]
    if not texts or response.get("status", "ok") not in ("ok", "completed"):
        raise RuntimeError("No usable OpenClaw analysis")
    text = texts[-1].strip()
    if not 30 <= len(text) <= 1200 or "://" in text:
        raise RuntimeError("Review analysis length or links")
    return text


def run(mode):
    report = FEED.read_text()
    if (
        not report.startswith("Kestrel • Mesh watch")
        or not 0 <= time.time() - FEED.stat().st_mtime < 180
    ):
        raise RuntimeError("Missing or stale measurements")
    agent, account, target = owner()
    print("Verified one private Telegram destination for LANWatch agent", agent, flush=True)
    now = datetime.now(ZONE)
    refs = history(STATE, now)
    note = analyze(agent, report, refs)
    message = f"LANWatch • {note}\n\n{report}"
    if len(message.encode("utf-16-le")) > 7800:
        raise RuntimeError("Report exceeds Telegram limit")
    path = STATE / f"{int(now.timestamp())}.json"
    record = dict(report=report, analysis=note, prior_count=len(refs), delivered=False)
    if mode == "send":
        draft = path.with_suffix(".pending")
        with draft.open("x") as out:
            json.dump(record, out)
        draft.replace(path)
    reply = cli(
        "message",
        "send",
        "--channel",
        "telegram",
        "--account",
        account,
        "--target",
        target,
        "--message",
        message,
        *(["--dry-run"] if mode == "check" else []),
    )
    if mode == "check":
        if reply.get("dryRun") is not True or reply.get("channel") != "telegram":
            raise RuntimeError("Unconfirmed Telegram dry run")
        print("LANWatch analysis and delivery dry run completed. No message sent.")
        return
    payload = reply.get("payload", reply)
    if not (payload.get("messageId") or (payload.get("result") or {}).get("messageId")):
        raise RuntimeError("Unconfirmed Telegram receipt. Do not retry blindly")
    record["delivered"] = True
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(record))
    temp.replace(path)
    print("Owner report sent. Saved comparisons:", len(refs))


if __name__ == "__main__":
    try:
        if sys.argv[1:] not in (["check"], ["send"]):
            raise RuntimeError("Expected check or send")
        run(sys.argv[1])
    except RuntimeError as e:
        sys.exit(str(e))
    except Exception as e:
        sys.exit("Briefing failed: " + type(e).__name__)
