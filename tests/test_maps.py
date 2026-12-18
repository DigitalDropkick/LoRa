import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meshdeck.maps import MAX_RANGE, MapCatalog
from meshdeck.web import create_app


class Data:
    def close(self):
        pass


class Access:
    def __init__(self, allowed=True):
        self.allow = allowed

    def allowed(self, request):
        return self.allow


def install(root):
    (root / "kentucky-streets.pmtiles").write_bytes(b"PMTiles" + bytes(range(256)) * 20)
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "kentucky-streets": {
                    "title": "Kentucky streets",
                    "kind": "streets",
                    "private_path": "/private/history.sqlite3",
                    "bounds": [-90, 36, -81, 40],
                },
                "missing": {"title": "Not installed"},
            }
        )
    )


def test_catalog_excludes_private_fields_missing_and_unrecognized_files(tmp_path):
    install(tmp_path)
    (tmp_path / "credentials.pmtiles").write_bytes(b"not served")
    catalog = MapCatalog(tmp_path)
    assert catalog.archive("credentials") is None
    assert catalog.archive("../history") is None
    public = catalog.public()
    assert len(public["layers"]) == 1
    assert "private_path" not in public["layers"][0]
    assert public["local_only"] is True
    (tmp_path / "manifest.json").write_text("malformed")
    assert catalog.public()["layers"] == []


def test_range_delivery_is_bounded_and_requires_auth(tmp_path):
    install(tmp_path)
    app = create_app(Data(), Access(), tmp_path)
    with TestClient(app) as client:
        response = client.get("/maps/kentucky-streets.pmtiles", headers={"Range": "bytes=0-6"})
        assert response.status_code == 206
        assert response.content == b"PMTiles"
        assert response.headers["content-range"] == "bytes 0-6/5127"
        assert response.headers["cache-control"] == "private, no-store"
        conditional = client.get(
            "/maps/kentucky-streets.pmtiles",
            headers={"Range": "bytes=0-6", "If-Range": '"stale-file"'},
        )
        assert conditional.status_code == 412
        assert b"PMTiles" not in conditional.content
        assert client.head("/maps/kentucky-streets.pmtiles").headers["content-length"] == "5127"
        for value in (
            "",
            "bytes=0-",
            "bytes=-10",
            "bytes=0-2,4-6",
            "bytes=2-1",
            f"bytes=0-{MAX_RANGE}",
            "bytes=6000-6001",
        ):
            assert (
                client.get("/maps/kentucky-streets.pmtiles", headers={"Range": value}).status_code
                == 416
            )
        assert client.post("/api/maps").status_code == 405
        assert client.get("/maps/credentials.pmtiles").status_code == 404
    with TestClient(create_app(Data(), Access(False), tmp_path)) as client:
        assert client.get("/api/maps").status_code == 403
        assert (
            client.get("/maps/kentucky-streets.pmtiles", headers={"Range": "bytes=0-6"}).status_code
            == 403
        )
        assert client.get("/assets/vendor/maps/streets-dark.json").status_code == 403


def test_symlink_archive_and_manifest_not_served(tmp_path):
    secret = tmp_path / "private.txt"
    secret.write_text("not map data")
    (tmp_path / "kentucky-streets.pmtiles").symlink_to(secret)
    (tmp_path / "manifest.json").write_text('{"kentucky-streets": {}}')
    assert MapCatalog(tmp_path).public()["layers"] == []
    (tmp_path / "manifest.json").unlink()
    (tmp_path / "manifest.json").symlink_to(secret)
    assert MapCatalog(tmp_path).manifest() == {}


def test_styles_use_local_assets_and_leave_security_boundary_intact(tmp_path):
    with TestClient(create_app(Data(), Access(), tmp_path)) as client:
        assert client.get("/api/maps").json() == {"layers": [], "local_only": True}
        for theme in ("light", "dark"):
            r = client.get(f"/assets/vendor/maps/streets-{theme}.json")
            assert r.status_code == 200
            style = r.json()
            assert style["glyphs"].startswith("/assets/vendor/maps/")
            assert style["sprite"].startswith("/assets/vendor/maps/")
            assert style["sources"]["streets"]["url"].startswith("pmtiles:///maps/")
            assert "unsafe-eval" not in r.headers["content-security-policy"]
            assert "https:" not in r.headers["content-security-policy"]
        assert client.get("/assets/vendor/maps/%2e%2e/%2e%2e/%2e%2e/web.py").status_code == 404


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional for pure JS checks")
def test_terrain_math_and_missing_coverage_without_browser():
    source = Path(__file__).resolve().parents[1] / "src/meshdeck/web_assets/basemap.js"
    code = r"""
    const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
    const context={window:{},document:{}};
    vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),context);
    const m=context.window.meshMapMath;
    const local={kind:'aerial',id:'georgetown-aerial',maxzoom:20,url:'/maps/local.pmtiles'};
    const corridor={kind:'aerial',maxzoom:18,url:'/maps/nas/region.pmtiles'};
    const lex={kind:'aerial',maxzoom:20,url:'/maps/nas/city.pmtiles'};
    const items=[local,lex,corridor];
    assert.deepEqual(m.aerialLayers(items),[corridor,lex,local]);
    assert.deepEqual(m.regionalLayers(items,'georgetown'),[local]);
    assert.deepEqual(m.regionalLayers(items,'fallback'),[local]);
    assert.deepEqual(m.regionalLayers([corridor],'georgetown'),[corridor]);
    assert.deepEqual(m.regionalLayers(items,'bluegrass'),items);
    assert.equal(m.decode(128,0,0),0);
    assert.equal(m.decode(129,44,128),300.5);
    assert.equal(m.decode(127,255,0),-1);
    assert.equal(m.distance({lat:38,lng:-84},{lat:38,lng:-84}),0);
    assert.ok(Math.abs(m.distance({lat:0,lng:0},{lat:0,lng:1})-111195)<2);
    assert.equal(m.bearing({lat:0,lng:0},{lat:0,lng:1}),90);
    assert.equal(m.inside({lat:38,lng:-84},[-90,36,-81,40]),true);
    assert.equal(m.inside({lat:42,lng:-84},[-90,36,-81,40]),false);
    """
    subprocess.run(["node", "-e", code, str(source)], check=True)
