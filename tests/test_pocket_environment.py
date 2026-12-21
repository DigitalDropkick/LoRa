"""Station evidence is optional. Existing v1 readers remain usable."""

import json
import sqlite3

from meshdeck.pocket_environment import LOAD, checked, environment, period_hint, receiver_context


def test_public_load_summary_and_cache():
    db = sqlite3.connect(":memory:")
    raw = {"element_ids": [11]}
    row = {
        "source": "Android Wi-Fi",
        "category": "platform_cache",
        "original": {"measurement": {"retained_original": raw}},
    }
    assert "summary only" in environment(db, row)["lines"][0]
    raw["bss_load"] = {
        "version": LOAD,
        "state": "reported",
        "stations": 0,
        "admission_32us_per_s": 0,
        "utilization_255": 0,
    }
    output = environment(db, row)["lines"][0]
    assert "cache" in output and "0 associated" in output and "0.00%" in output
    for invalid in [True, None, -3, 31251, "12"]:
        assert checked(dict(raw["bss_load"], admission_32us_per_s=invalid)) == {
            "state": "malformed"
        }
    assert environment(db, dict(row, source="Bluetooth LE")) is None


def test_private_replay_requires_matching_signature_and_original_link():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE reading(id,signature);
        INSERT INTO reading VALUES(1,'v');
        CREATE TABLE environment_fact(ident,revision,artifact,signature,body);
        CREATE TABLE environment_file(artifact,installation,session,name,digest,bytes);
    """)
    raw = {
        "mhz": 2412,
        "survey": "capture",
        "session": "survey",
        "at": 50,
        "raw_ref": "capture/2412.beacons.pcap@24",
    }
    row = {
        "id": 1,
        "installation": "i",
        "session": "survey",
        "source": "Native Wi-Fi",
        "category": "beacon",
        "original": {"measurement": {"retained_original": raw}},
    }
    fact = {
        "measurement_ms": 50,
        "frequency_mhz": 2412,
        "member": "fixture",
        "pcap_sha256": "b" * 64,
        "offset": 24,
        "load": {
            "version": LOAD,
            "state": "reported",
            "stations": 3,
            "admission_32us_per_s": 31250,
            "utilization_255": 127,
        },
    }
    db.execute("INSERT INTO environment_fact VALUES(1,?,'archive','v',?)", (LOAD, json.dumps(fact)))
    assert environment(db, row)["load"]["state"] == "ambiguous"
    db.execute(
        "INSERT INTO environment_file VALUES('archive','i','survey','fixture',?,240)",
        (fact["pcap_sha256"],),
    )
    result = environment(db, row)
    assert result["load"]["stations"] == 3
    assert "49.80%" in result["lines"][0] and "31250 × 32 µs/s" in result["lines"][0]
    assert "dwell unavailable" in result["lines"][-1]
    raw["at"] = 51
    assert environment(db, row)["load"]["state"] == "ambiguous"
    db.execute("UPDATE reading SET signature='y'")
    assert environment(db, row)["load"]["state"] == "summary"


def test_motion_quality_and_incomplete_coverage():
    row = dict(
        version=1,
        from_elapsed_ms=30000,
        through_elapsed_ms=60000,
        samples=55,
        discarded=0,
        max_gap_ms=900,
        sensor="registered",
        motion="variation",
        tilt="changed",
        position="not_requested",
        clock_change=False,
    )
    sample = dict(receiver_context=row, elapsed_ms=60000)
    result = receiver_context([sample])
    assert result["tilt"] == {"changed": 1} and result["motion"] == {"variation": 1}
    assert receiver_context([{"receiver_context": row}])["unverified"] == 1
    assert receiver_context([sample, sample])["unverified"] == 1
    for label in ["tilt", "position", "motion"]:
        bad = dict(sample, receiver_context=dict(row, **{label: "private contents"}))
        assert receiver_context([bad]) == {"unverified": 1}
    for bad in [dict(clock_change=True), dict(discarded=3), dict(max_gap_ms=6001)]:
        changed = dict(sample, receiver_context=dict(row, **bad))
        assert receiver_context([changed])["motion"] == {"unknown": 1}
    db = sqlite3.connect(":memory:")
    assert period_hint(db, "i", "s") is None
    db.executescript("""
      CREATE TABLE period_scope(installation,session,header,clipped,authoritative);
      INSERT INTO period_scope VALUES('i','s','field_run',1,0);
    """)
    assert "Clipped" in period_hint(db, "i", "s")
    db.execute("UPDATE period_scope SET header='missing'")
    assert "ownership unknown" in period_hint(db, "i", "s")
    db.execute("UPDATE period_scope SET authoritative=1")
    assert period_hint(db, "i", "s") is None


def test_overflow_of_alternate_archives_is_ambiguous():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE reading(id,signature);
        INSERT INTO reading VALUES(1,'v');
        CREATE TABLE environment_fact(ident,revision,artifact,signature,body);
        CREATE TABLE environment_file(artifact,installation,session,name,digest,bytes);
    """)
    raw = dict(
        mhz=2412, survey="capture", session="survey", at=50, raw_ref="capture/2412.beacons.pcap@24"
    )
    row = {
        "id": 1,
        "source": "Native Wi-Fi",
        "installation": "i",
        "session": "survey",
        "category": "beacon",
        "original": {"measurement": {"retained_original": raw}},
    }
    fact = dict(
        measurement_ms=50,
        frequency_mhz=2412,
        member="fixture",
        pcap_sha256="b" * 64,
        offset=24,
        load={"version": LOAD, "state": "absent"},
    )
    for i in range(17):
        db.execute("INSERT INTO environment_fact VALUES(1,?,?,'v',?)", (LOAD, i, json.dumps(fact)))
        db.execute(
            "INSERT INTO environment_file VALUES(?,'i','survey','fixture',?,240)",
            (i, fact["pcap_sha256"]),
        )
    assert environment(db, row)["load"]["state"] == "ambiguous"


def test_fresh_receiver_time_is_separate_from_journal_and_sync(tmp_path):
    from meshdeck.pocket_history import PocketHistory

    db = sqlite3.connect(tmp_path / "history.sqlite3")
    db.executescript("""
      PRAGMA user_version=1;
      CREATE TABLE reading(source,category,event,journal);
      CREATE TABLE refresh(last_success,outcome,session);
      INSERT INTO refresh VALUES(2000,'verified','s');
      INSERT INTO reading VALUES
      ('USB receiving radio','fresh',21,51),
      ('USB receiving radio','mqtt',102,202),
      ('USB receiving radio','historical',180,221),
      ('LoRa','fresh',21,52),
      ('Bluetooth LE','advertisement',33,33),
      ('Android Wi-Fi','platform_cache',120,120);
      ALTER TABLE reading ADD COLUMN recorded;
      CREATE TABLE survey(receiver);
    """)
    db.close()
    result = PocketHistory(tmp_path).options()
    assert result["latest_measurements"] == {"USB receiving radio": 21, "Bluetooth LE": 33}
    assert result["refresh"][0]["last_success"] == 2000


def test_whole_survey_delivery_excludes_cached_and_clipped_rows(monkeypatch):
    from meshdeck import pocket_coverage as pc

    db = sqlite3.connect(":memory:")
    db.executescript(
        """CREATE TABLE reading(id,installation,session,source,category,journal);
        INSERT INTO reading VALUES
        (1,'phone','scan','Receiver journal','receipt',241000),
        (2,'phone','scan','Android Wi-Fi','platform_update',1000),
        (3,'phone','scan','Android Wi-Fi','platform_cache',61000),
        (4,'phone','scan','Android Wi-Fi','platform_update',121000),
        (5,'phone','scan','Android Wi-Fi','platform_update',181000),
        (6,'second','scan','Android Wi-Fi','platform_update',61000);"""
    )
    capture = dict.fromkeys(pc.COUNTS + pc.TIMES, 0)
    capture.update(
        source="Android Wi-Fi",
        session="scan",
        version=1,
        state="complete",
        listener_registered=False,
        interrupted=False,
        inserted=3,
        callbacks=4,
        accepted=3,
        cached=1,
        active_ms=240000,
        intervals=[[1000, 241000, 240000]],
        max_commit_lag_ms=-1,
    )
    raw = dict(
        at=241000, state="capture_summary", receipt_id="capture_summary-scan", capture=capture
    )
    monkeypatch.setattr(pc, "originals", lambda *a, **k: lambda *args: raw)
    view = pc.capture(db, "phone", "scan", {})
    assert [x["fresh"] for x in view["delivery_quarters"]] == [1, 0, 1, 1]
    assert "1 / 0 / 1 / 1" in " ".join(pc.coverage_lines(view))
    assert "delivery_quarters" not in pc.capture(db, "phone", "scan", {"start": 1})
    assert "delivery_quarters" not in pc.capture(db, "phone", "scan", {"category": "receipt"})
    db.execute("DELETE FROM reading WHERE id=4")
    assert "delivery_quarters" not in pc.capture(db, "phone", "scan", {})
    db.close()


def test_original_claim_limited_to_what_advertiser_reported():
    from meshdeck.pocket_ap import POLICY, PRODUCT, policy, product

    wps = {
        "state": "reported",
        "category": 4,
        "subtype": 3,
        "label": "Web camera",
        "revision": PRODUCT,
    }
    ad = {"information_elements_complete": True, "wps_type": wps}
    assert product(ad, None)["label"] == "Web camera"
    assert "ownership" not in product(ad, None)
    assert product(dict(ad, information_elements_complete=False), None)["state"] == "incomplete"
    assert (
        product(dict(ad, wps_product={"device_type": "Printer (3/5)"}), None)["state"] == "conflict"
    )
    assert product(dict(ad, wps_type=dict(wps, category=True)), None)["state"] == "malformed"
    assert product(dict(ad, wps_type=dict(wps, label="Video camera")), None)["state"] == "malformed"
    assert product({"manufacturer": "Fixture"}, None)["state"] == "missing"
    assert (
        product(
            {
                "information_elements_complete": True,
                "wps_product": {"device_type": "Printer (3/5)"},
            },
            None,
        )["label"]
        == "All-in-one printer"
    )
    assert "unknown" in policy({}, None)[1]
    assert (
        "station limit"
        in policy(
            {"association_policy": {"state": "disallowed", "revision": POLICY, "reason": 2}}, None
        )[1]
    )
    assert (
        "unknown"
        in policy(
            {"association_policy": {"state": "disallowed", "revision": POLICY, "reason": 7}}, None
        )[1]
    )
