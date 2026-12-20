import json
from pathlib import Path

from meshdeck import radio_id as radio
from meshdeck.pocket_interpretation import projection


def test_public_catalog_uses_originals_only():
    cases = json.loads(Path(__file__).with_name("radio-id.json").read_text())
    assert {rule for c in cases for rule in c["rules"]} == set(radio.RULES)
    for c in cases:
        raw = (
            c["row"]
            if "row" in c
            else {
                "src": radio.BLE,
                "class": "advertisement",
                "metadata": c["meta"],
                "name": "Misleading",
            }
        )
        f = radio.decode(raw)
        assert f["state"] == c["state"], c["test"]
        assert [v[0] for v in f["facts"]] == c["rules"], c["test"]
        assert projection(json.dumps(f)) == f
        if "title" in c:
            assert radio.present(f)["title"] == c["title"]
        assert projection(json.dumps(dict(f, title="Misleading"))) is None
        assert projection(json.dumps(dict(f, v="expired"))) is None
        assert "Misleading" not in json.dumps(radio.present(f))
        assert radio.classify({"measurement": raw, "interpretation": f})["state"] == "withheld"
