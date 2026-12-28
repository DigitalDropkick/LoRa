import hashlib
import json
import sqlite3
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from test_capture_decrypt import handshake_capture
from test_capture_frames import archive, beacon, identity, pcap
from test_capture_x750 import attached as x750_attached
from test_capture_x750 import beacon as x750_beacon
from test_capture_x750 import pcap as x750_pcap
from test_field_evidence import publish, receipt

from meshdeck.capture import Capture
from meshdeck.field_evidence import FieldEvidenceInbox
from meshdeck.web import create_app
from meshdeck.web_auth import AccessPolicy, ServeAccess

HOST = "observer.example.ts.net:8443"
HEADERS = {
    "x-forwarded-for": "100.100.100.1",
    "x-forwarded-host": HOST,
    "x-forwarded-proto": "https",
    "tailscale-user-login": "owner@example.test",
}
IDENTITY = {
    "Node": {"StableID": "trusted", "Tags": []},
    "UserProfile": {"LoginName": "owner@example.test"},
}


class Data:
    history = None

    def close(self):
        pass


def live_receipt(payload=b"pcap segment", name="phy0-f2412-ch1-r1.pcap"):
    record = receipt()
    record["source"]["action_id"] = "wireless.continuous"
    record["job"] = {"id": record["job"]["id"], "state": "running", "partial": True}
    record["segment"] = {
        "name": name, "index": 1, "phy": "phy0", "frequency": 2412,
        "channel": 1, "round": 1, "order": 1789330001000000000,
    }
    record["summary"] = {"kind": "live_segment_receipt"}
    record["artifacts"] = [{
        "name": name,
        "kind": "pcap",
        "content_type": "application/vnd.tcpdump.pcap",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "availability": "attached",
    }]
    record["envelope_id"] = hashlib.sha256(
        ("field-evidence/v1\0x750\0" + record["job"]["id"] + "\0" + name + "\0"
         + record["artifacts"][0]["sha256"]).encode()
    ).hexdigest()
    return record


def native(folder, name, body):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    digest = hashlib.sha256(data).hexdigest()
    (folder / "native").mkdir(exist_ok=True)
    (folder / "native" / digest).write_bytes(data)
    return digest, len(data)


def pocket_db(folder):
    db = sqlite3.connect(folder / "history.sqlite3")
    db.executescript(
        """PRAGMA user_version=1;
        CREATE TABLE native_file(installation,capture,name,digest,bytes);
        CREATE TABLE reading(id INTEGER PRIMARY KEY,installation,cursor,source,category,
          session,address,recorded,event,journal,rssi,receiver,block,offset);
        CREATE TABLE capture_reading(ident,capture);
        CREATE TABLE artifact(digest PRIMARY KEY,path,kind,rows,t);
        CREATE TABLE environment_file(artifact,installation,session,name,digest,bytes);
        """
    )
    return db


def test_pocket_native_capture_card_has_typed_counts_and_state(tmp_path):
    db = pocket_db(tmp_path)
    dwell = {
        "frequency_mhz": 2412,
        "requested_seconds": 5,
        "listening_ms": 5000,
        "started_ms": 1000,
        "state": "complete",
    }
    db.execute(
        "INSERT INTO native_file VALUES('fixture','bench','2412.dwell.json',?,?)",
        native(tmp_path, "2412.dwell.json", dwell),
    )
    db.execute(
        "INSERT INTO native_file VALUES('fixture','bench','inventory.json',?,?)",
        native(tmp_path, "inventory.json", {"coverage": [{"frequency_mhz": 2412}]}),
    )
    db.execute(
        "INSERT INTO reading VALUES(1,'fixture',1,'Native Wi-Fi','beacon','survey-1',"
        "'AA:BB:CC:DD:EE:FF',2000,2000,2000,-40,'',1,0)"
    )
    db.execute("INSERT INTO capture_reading VALUES(1,'bench')")
    db.commit()
    db.close()

    result = Capture(tmp_path).index({})

    assert result["more"] is False
    assert len(result["cards"]) == 1
    card = result["cards"][0]
    assert card["source"] == "pocket"
    assert card["installation"] == "fixture"
    assert card["capture"] == "bench"
    assert card["kind"] == "wifi"
    assert card["state"] == "complete"
    assert card["collected_at"] == 2000
    assert card["frames"] == 1
    assert card["devices"] == 1
    assert card["channels"] == 1
    assert card["summary"] == "1 frame · 1 device · 1 channel · complete"


def test_pocket_summary_preserves_dwell_and_exact_artifacts(tmp_path):
    db = pocket_db(tmp_path)
    dwell = {
        "frequency_mhz": 2412,
        "requested_seconds": 5,
        "listening_ms": 5000,
        "started_ms": 1000,
        "state": "complete",
    }
    dwell_file = native(tmp_path, "2412.dwell.json", dwell)
    inventory_file = native(tmp_path, "inventory.json", {"coverage": []})
    db.execute(
        "INSERT INTO native_file VALUES('fixture','bench','2412.dwell.json',?,?)", dwell_file
    )
    db.execute(
        "INSERT INTO native_file VALUES('fixture','bench','inventory.json',?,?)", inventory_file
    )
    db.commit()
    db.close()

    result = Capture(tmp_path).summary({
        "source": "pocket", "installation": "fixture", "capture": "bench"
    })

    assert result["source"] == "pocket"
    assert result["installation"] == "fixture"
    assert result["capture"] == "bench"
    assert result["frames"] == 0
    assert result["devices"] == 0
    assert result["channels"] == 1
    assert result["dwell"][0]["mhz"] == 2412
    assert result["dwell"][0]["verified"] is True
    assert result["dwell"][0]["requested_seconds"] == 5
    assert result["dwell"][0]["listening_ms"] == 5000
    assert [(a["name"], a["digest"], a["bytes"], a["availability"])
            for a in result["artifacts"]] == [
        ("2412.dwell.json", dwell_file[0], dwell_file[1], "attached"),
        ("inventory.json", inventory_file[0], inventory_file[1], "attached"),
    ]


def test_capture_index_searches_capture_identity(tmp_path):
    db = pocket_db(tmp_path)
    for capture in ("alpha", "beta"):
        db.execute(
            "INSERT INTO native_file VALUES('fixture',?,'inventory.json',?,?)",
            (capture, *native(tmp_path, capture + ".json", {"capture": capture})),
        )
    db.commit()
    db.close()

    result = Capture(tmp_path).index({"q": "alpha"})

    assert [card["capture"] for card in result["cards"]] == ["alpha"]


def test_capture_index_paginates_at_forty_cards(tmp_path):
    db = pocket_db(tmp_path)
    for number in range(41):
        capture = f"capture-{number:02d}"
        db.execute(
            "INSERT INTO native_file VALUES('fixture',?,'inventory.json',?,?)",
            (capture, *native(tmp_path, capture + ".json", {"capture": capture})),
        )
    db.commit()
    db.close()

    first = Capture(tmp_path).index({"page": "0"})
    second = Capture(tmp_path).index({"page": "1"})

    assert len(first["cards"]) == 40
    assert first["more"] is True
    assert first["page"] == 0
    assert len(second["cards"]) == 1
    assert second["more"] is False
    assert second["page"] == 1


def test_capture_index_applies_source_and_type_filters(tmp_path):
    db = pocket_db(tmp_path)
    db.execute(
        "INSERT INTO native_file VALUES('fixture','bench','inventory.json',?,?)",
        native(tmp_path, "inventory.json", {"coverage": []}),
    )
    db.commit()
    db.close()

    reader = Capture(tmp_path)
    assert len(reader.index({"source": "pocket", "kind": "wifi"})["cards"]) == 1
    assert reader.index({"source": "x750"})["cards"] == []
    assert reader.index({"kind": "pcap"})["cards"] == []


def test_capture_index_applies_start_date_to_collection_time(tmp_path):
    db = pocket_db(tmp_path)
    for capture, started in (("old", 86400000), ("new", 172800000)):
        db.execute(
            "INSERT INTO native_file VALUES('fixture',?,'2412.dwell.json',?,?)",
            (capture, *native(tmp_path, capture + ".json", {
                "frequency_mhz": 2412,
                "requested_seconds": 5,
                "listening_ms": 5000,
                "started_ms": started,
                "state": "complete",
            })),
        )
    db.commit()
    db.close()

    result = Capture(tmp_path).index({"start": "1970-01-03"})

    assert [card["capture"] for card in result["cards"]] == ["new"]


def test_capture_index_sorts_latest_collection_first(tmp_path):
    db = pocket_db(tmp_path)
    for capture, started in (("a-old", 86400000), ("z-new", 172800000)):
        db.execute(
            "INSERT INTO native_file VALUES('fixture',?,'2412.dwell.json',?,?)",
            (capture, *native(tmp_path, capture + ".json", {
                "frequency_mhz": 2412,
                "requested_seconds": 5,
                "listening_ms": 5000,
                "started_ms": started,
                "state": "complete",
            })),
        )
    db.commit()
    db.close()

    result = Capture(tmp_path).index({})

    assert [card["capture"] for card in result["cards"]] == ["z-new", "a-old"]


def test_pocket_summary_lists_retained_frame_sources(tmp_path):
    db = pocket_db(tmp_path)
    db.execute(
        "INSERT INTO native_file VALUES('fixture','bench','inventory.json',?,?)",
        native(tmp_path, "inventory.json", {"coverage": []}),
    )
    db.execute(
        "INSERT INTO reading VALUES(1,'fixture',1,'Native Wi-Fi','beacon','survey-1',"
        "'AA:BB:CC:DD:EE:FF',2000,2000,2000,-40,'',1,0)"
    )
    db.execute("INSERT INTO capture_reading VALUES(1,'bench')")
    parent = "a" * 64
    member = "beacons/" + "0" * 32 + "/2412.beacons.pcap"
    db.execute(
        "INSERT INTO artifact VALUES(?,'/tmp/parent.zip','analysis export',0,0)",
        (parent,),
    )
    db.execute(
        "INSERT INTO environment_file VALUES(?,'fixture','survey-1',?,?,?)",
        (parent, member, "b" * 64, 100),
    )
    db.commit()
    db.close()

    result = Capture(tmp_path).summary({
        "source": "pocket", "installation": "fixture", "capture": "bench"
    })

    assert result["frame_sources"] == [{
        "artifact": parent,
        "installation": "fixture",
        "session": "survey-1",
        "survey": "bench",
        "member": member,
        "mhz": 2412,
    }]


def test_x750_receipt_is_a_separate_capture_provenance_lane(tmp_path):
    pocket_db(tmp_path).close()
    record = receipt()
    record["source"]["action_id"] = "wireless.continuous"
    directory = publish(tmp_path, record)
    FieldEvidenceInbox(tmp_path / "field-evidence").import_receipt(directory)

    reader = Capture(tmp_path)
    cards = reader.index({"source": "x750", "kind": "pcap"})["cards"]
    assert len(cards) == 1
    assert cards[0]["source"] == "x750"
    assert cards[0]["installation"] == "x750"
    assert cards[0]["capture"] == record["job"]["id"]
    assert cards[0]["kind"] == "pcap"
    summary = reader.summary({
        "source": "x750", "installation": "x750", "capture": record["job"]["id"]
    })
    assert summary["action"] == "wireless.continuous"
    assert summary["state"] == "complete"
    assert summary["time"]["ended_at"] == 1789330001


def test_x750_live_segment_keeps_running_job_and_segment_identity(tmp_path):
    pocket_db(tmp_path).close()
    record = live_receipt()
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / record["segment"]["name"]).write_bytes(b"pcap segment")
    FieldEvidenceInbox(tmp_path / "field-evidence").import_receipt(directory)

    reader = Capture(tmp_path)
    card = reader.index({"source": "x750", "kind": "pcap"})["cards"][0]
    assert card["capture"] == record["job"]["id"]
    assert card["segment"] == record["segment"]["name"]
    assert card["state"] == "partial"
    summary = reader.summary({
        "source": "x750", "installation": "x750", "capture": record["job"]["id"],
        "segment": record["segment"]["name"],
    })
    assert summary["state"] == "partial"
    assert summary["segment"]["frequency"] == 2412
    original = reader.original({
        "source": "x750", "installation": "x750", "capture": record["job"]["id"],
        "segment": record["segment"]["name"],
        "digest": record["artifacts"][0]["sha256"],
    })
    assert original["download"] is True
    download = reader.download({
        "source": "x750", "installation": "x750", "capture": record["job"]["id"],
        "segment": record["segment"]["name"],
        "digest": record["artifacts"][0]["sha256"],
    })
    assert download.read_bytes() == b"pcap segment"


def test_x750_summary_links_every_segment_with_its_timestamp(tmp_path):
    pocket_db(tmp_path).close()
    inbox = FieldEvidenceInbox(tmp_path / "field-evidence")
    records = []
    for index, name in enumerate(("wireless-f000001.pcap", "wireless-f000002.pcap")):
        record = live_receipt(("segment " + name).encode(), name)
        record["time"]["ended_at"] += index * 60
        directory = publish(tmp_path, record)
        (directory / "artifacts").mkdir()
        (directory / "artifacts" / name).write_bytes(b"segment " + name.encode())
        inbox.import_receipt(directory)
        records.append(record)

    summary = Capture(tmp_path).summary({
        "source": "x750", "installation": "x750", "capture": records[0]["job"]["id"],
        "segment": records[0]["segment"]["name"],
    })

    assert [item["name"] for item in summary["artifacts"]] == [
        "wireless-f000001.pcap", "wireless-f000002.pcap",
    ]
    assert [item["segment"] for item in summary["artifacts"]] == [
        "wireless-f000001.pcap", "wireless-f000002.pcap",
    ]
    assert [item["collected_at"] for item in summary["artifacts"]] == [
        records[0]["time"]["ended_at"] * 1000,
        records[1]["time"]["ended_at"] * 1000,
    ]
    assert len(summary["frame_sources"]) == 2


def test_x750_summary_lists_attached_pcap_frame_source(tmp_path):
    capture = x750_pcap(x750_beacon())
    _, params = x750_attached(tmp_path, capture)

    result = Capture(tmp_path).summary({
        "source": "x750", "installation": "x750", "capture": params["capture"]
    })

    assert result["frame_sources"] == [{**params, "mhz": 0}]


def test_x750_original_reads_attached_verified_artifact(tmp_path):
    pocket_db(tmp_path).close()
    record = receipt()
    payload = b'{"continuous":true}'
    record["artifacts"] = [{
        "name": "capture.json",
        "kind": "json",
        "content_type": "application/json",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "availability": "attached",
    }]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "capture.json").write_bytes(payload)
    FieldEvidenceInbox(tmp_path / "field-evidence").import_receipt(directory)

    result = Capture(tmp_path).original({
        "source": "x750", "installation": "x750", "capture": record["job"]["id"],
        "digest": record["artifacts"][0]["sha256"],
    })

    assert result["name"] == "capture.json"
    assert result["original"] == payload.decode()


def test_x750_original_accepts_artifact_name_as_segment_on_single_segment_receipt(tmp_path):
    pocket_db(tmp_path).close()
    record = receipt()
    payload = b'{"continuous":true}'
    record["artifacts"] = [{
        "name": "capture.json",
        "kind": "json",
        "content_type": "application/json",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "availability": "attached",
    }]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "capture.json").write_bytes(payload)
    FieldEvidenceInbox(tmp_path / "field-evidence").import_receipt(directory)

    result = Capture(tmp_path).original({
        "source": "x750", "installation": "x750", "capture": record["job"]["id"],
        "digest": record["artifacts"][0]["sha256"], "segment": "capture.json",
    })

    assert result["name"] == "capture.json"
    assert result["original"] == payload.decode()
    with pytest.raises(KeyError):
        Capture(tmp_path).original({
            "source": "x750", "installation": "x750", "capture": record["job"]["id"],
            "digest": record["artifacts"][0]["sha256"], "segment": "other.pcap",
        })


def test_capture_original_requires_exact_capture_identity(tmp_path):
    db = pocket_db(tmp_path)
    digest, size = native(tmp_path, "inventory.json", {"coverage": [1, 2, 3]})
    db.execute(
        "INSERT INTO native_file VALUES('fixture','bench','inventory.json',?,?)",
        (digest, size),
    )
    db.commit()
    db.close()

    reader = Capture(tmp_path)
    result = reader.original({
        "source": "pocket", "installation": "fixture", "capture": "bench",
        "digest": digest,
    })
    assert result["name"] == "inventory.json"
    assert result["digest"] == digest
    assert result["original"] == '{"coverage": [1, 2, 3]}'
    try:
        reader.original({
            "source": "pocket", "installation": "other", "capture": "bench",
            "digest": digest,
        })
    except KeyError:
        pass
    else:
        raise AssertionError("Cross-installation original access was allowed")


def test_capture_api_is_private_and_read_only(tmp_path):
    db = pocket_db(tmp_path)
    digest, size = native(tmp_path, "inventory.json", {"coverage": []})
    db.execute(
        "INSERT INTO native_file VALUES('fixture','bench','inventory.json',?,?)",
        (digest, size),
    )
    db.commit()
    db.close()
    guard = ServeAccess(AccessPolicy(HOST, ("owner@example.test",)), lambda ip: IDENTITY)
    with TestClient(
        create_app(Data(), guard, pocket_dir=tmp_path), client=("127.0.0.1", 1234)
    ) as client:
        assert client.get("/api/capture/index").status_code == 403
        response = client.get("/api/capture/index", headers=HEADERS)
        assert response.status_code == 200
        assert response.json()["cards"][0]["capture"] == "bench"
        assert client.post("/api/capture/index", headers=HEADERS).status_code == 405
        response = client.get(
            "/api/capture/summary?source=pocket&installation=fixture&capture=bench",
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert response.json()["artifacts"][0]["name"] == "inventory.json"
        response = client.get(
            "/api/capture/original?source=pocket&installation=fixture&capture=bench&digest="
            + digest,
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert response.json()["original"] == '{"coverage": []}'


def test_capture_frame_api_reads_verified_retained_archive(tmp_path):
    capture = pcap(beacon())
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)
    guard = ServeAccess(AccessPolicy(HOST, ("owner@example.test",)), lambda ip: IDENTITY)
    with TestClient(
        create_app(Data(), guard, pocket_dir=tmp_path), client=("127.0.0.1", 1234)
    ) as client:
        response = client.get("/api/capture/frames?" + urlencode(params), headers=HEADERS)
        assert response.status_code == 200
        frame = response.json()["frames"][0]
        response = client.get(
            "/api/capture/frame?" + urlencode({
                **params, "offset": frame["offset"], "sha256": frame["sha256"]
            }),
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert response.json()["fields"][0]["label"] == "Network name (SSID)"


def test_x750_frame_api_reads_attached_radiotap(tmp_path):
    capture = x750_pcap(x750_beacon())
    _, params = x750_attached(tmp_path, capture)
    guard = ServeAccess(AccessPolicy(HOST, ("owner@example.test",)), lambda ip: IDENTITY)
    with TestClient(
        create_app(Data(), guard, pocket_dir=tmp_path), client=("127.0.0.1", 1234)
    ) as client:
        response = client.get("/api/capture/frames?" + urlencode(params), headers=HEADERS)
        assert response.status_code == 200
        frame = response.json()["frames"][0]
        response = client.get(
            "/api/capture/frame?" + urlencode({
                **params, "offset": frame["offset"], "sha256": frame["sha256"]
            }),
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert response.json()["fields"][0]["label"] == "Network name (SSID)"


def test_x750_decrypt_api_submits_polls_and_downloads(tmp_path, monkeypatch):
    _, identity = x750_attached(tmp_path, handshake_capture())
    words = tmp_path / "wordlists"
    words.mkdir()
    (words / "words.txt").write_text("secret\n")

    def start(self, argv, folder):
        (folder / "out.txt").write_text("secret\n")

    def decrypt(self, folder, password):
        output = folder / "decrypted.pcap"
        output.write_bytes(b"decrypted capture")
        return output

    monkeypatch.setattr("meshdeck.capture_decrypt.HashcatRunner.start", start)
    monkeypatch.setattr("meshdeck.capture_decrypt.AirdecapDecryptor.decrypt", decrypt)
    guard = ServeAccess(AccessPolicy(HOST, ("owner@example.test",)), lambda ip: IDENTITY)
    with TestClient(
        create_app(Data(), guard, pocket_dir=tmp_path, capture_work=tmp_path / "work"), client=("127.0.0.1", 1234)
    ) as client:
        response = client.get("/api/capture/decrypt?" + urlencode(identity), headers=HEADERS)
        assert response.status_code == 200
        job = response.json()["job"]
        assert response.json()["state"] == "running"

        response = client.get("/api/capture/decrypt?job=" + job, headers=HEADERS)
        assert response.status_code == 200
        assert response.json()["state"] == "done"
        assert response.json()["password"] == "secret"

        response = client.get("/api/capture/decrypted?job=" + job, headers=HEADERS)
        assert response.status_code == 200
        assert response.content == b"decrypted capture"
        assert response.headers["content-type"] == "application/vnd.tcpdump.pcap"

