import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from meshdeck import google_tiles as g


def test_google_tiles(tmp_path, monkeypatch):
    path = tmp_path / "test.key"
    app = FastAPI()
    app.include_router(g.google_routes(path))
    c = TestClient(app)
    assert not c.get("/api/google/available").json()["enabled"]
    path.write_text("x" * 40)
    path.chmod(0o600)
    assert c.get("/api/google/available").json()["enabled"]
    calls = []

    class Provider:
        status = 200

        def __init__(self, host, timeout):
            assert host == "tile.googleapis.com"

        def request(self, method, url, body, headers):
            self.url = url
            calls.append((method, url, body))

        def getresponse(self):
            return self

        def read(self, limit):
            if "createSession" in self.url:
                return b'{"session":"secret_session","expiry":"4000000000"}'
            if "viewport" in self.url:
                return b'{"copyright":"Example credit"}'
            return b"\xff\xd8\xffdata"

        def close(self):
            pass

    monkeypatch.setattr(g, "HTTPSConnection", Provider)
    assert c.get("/google/hybrid/2/1/2").status_code == 403
    c.headers.update({"X-MeshDeck-Map": "1"})
    assert (
        c.get("/google/hybrid/2/1/2", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    )
    assert c.get("/google/hybrid/2/4/2").status_code == 404
    assert c.get("/google/invalid/2/1/2").status_code == 422
    assert not calls
    for mode in ("hybrid", "satellite", "roadmap"):
        res = c.get(f"/google/{mode}/viewport?zoom=12&north=39&south=38&west=-85&east=-84")
        assert res.json() == {"credit": "Example credit"}
        body = json.loads(calls[-2][2])
        assert body["mapType"] == ("roadmap" if mode == "roadmap" else "satellite")
        assert ("layerTypes" in body) == (mode == "hybrid")
        res = c.get(f"/google/{mode}/2/1/2")
        assert res.content == b"\xff\xd8\xffdata"
        assert "no-store" in res.headers["cache-control"]
    assert len(calls) == 9
    Provider.status = 403
    assert c.get("/google/hybrid/2/1/2").status_code == 502
    path.chmod(0o644)
    assert c.get("/google/hybrid/2/1/2").status_code == 503
    path.chmod(0o600)
    import pytest
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as failure:
        g.GoogleTiles(path, limit=0).get("hybrid", "/v1/2dtiles/2/1/2")
    assert failure.value.status_code == 429
