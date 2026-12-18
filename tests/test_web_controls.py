from fastapi import FastAPI
from fastapi.testclient import TestClient

from meshdeck.web import create_app
from meshdeck.web_auth import AccessPolicy, ServeAccess
from meshdeck.web_controls import RadioControls


class FakeClient:
    def __init__(self):
        self.calls = []
        self.nodes = [{"node": "!aaaa1234"}]

    def ready(self):
        return dict(
            local_id="!00000001",
            scope="radio:!00000001",
            connected=True,
            nodes=[],
            channels=[],
            fields=[dict(path="security.private_key", editable=True, value="hidden")],
        )

    def call(self, op, **args):
        self.calls.append((op, args))
        return {
            "solar": {
                "state": "preview" if args["action"] == "preview" else "running",
                "targets": self.nodes,
            }
        }

    def close(self):
        pass


def test_device_review_and_apply():
    fake = FakeClient()
    radio = RadioControls("unused", "!00000001", lambda *_: fake)
    node = {"StableID": "owner"}
    access = ServeAccess(AccessPolicy("test", (), ("owner", "guest")), lambda ip: {"Node": node})
    client = TestClient(
        create_app(None, access, controls=radio, control_devices=("owner",)),
        client=("127.0.0.1", 1234),
    )
    client.headers.update(
        {
            "x-forwarded-host": "test",
            "x-forwarded-proto": "https",
            "x-forwarded-for": "100.100.100.1",
        }
    )
    review = "/api/radio/review"
    apply = "/api/radio/apply"
    body = dict(radio="solar", action="start", hops=7)
    assert client.post(review, json=body).status_code == 403
    client.headers.update({"origin": "https://test", "x-meshdeck-control": "1"})
    assert client.get("/api/radio/status").json()["settings"] == []
    assert client.post(review, json=dict(body, hops=8)).status_code == 409
    assert client.post(review, json=dict(body, action="reboot")).status_code == 409
    assert client.post(review, json=dict(body, action="shell")).status_code == 409
    assert client.post(review, json=dict(body, text="x" * 4100)).status_code == 413
    ticket = client.post(review, json=body).json()["ticket"]
    node["StableID"] = "guest"
    assert client.post(apply, json=dict(ticket=ticket)).status_code == 403
    node["StableID"] = "owner"
    fake.nodes.append({"node": "!aaaa1235"})
    assert client.post(apply, json=dict(ticket=ticket)).status_code == 409
    assert all(args["action"] in {"status", "preview"} for _, args in fake.calls)
    ticket = client.post(review, json=body).json()["ticket"]
    assert client.post(apply, json=dict(ticket=ticket)).status_code == 200
    assert fake.calls[-1] == ("fleet", body)
    assert client.post(apply, json=dict(ticket=ticket)).status_code == 409


def test_nas_limits_and_cache(monkeypatch):
    from meshdeck import nas_maps

    calls = []

    class Peer:
        status = 206

        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, headers):
            calls.append(path)

        def getresponse(self):
            return self

        def getheader(self, name, default):
            return "bytes 0-2/100" if name == "Content-Range" else '"version"'

        def read(self, n):
            return b"abc"

        def close(self):
            pass

    monkeypatch.setattr(nas_maps, "HTTPConnection", Peer)
    app = FastAPI()
    app.include_router(nas_maps.nas_routes("127.0.0.1"))
    client = TestClient(app)
    path = "/maps/nas/kentucky-streets.pmtiles"
    assert client.get(path).status_code == 416
    assert client.get(path, headers={"range": "bytes=0-8388608"}).status_code == 416
    assert client.get("/maps/nas/secret.pmtiles").status_code == 404
    for _ in range(2):
        assert client.get(path, headers={"range": "bytes=0-2"}).content == b"abc"
    assert calls == ["/kentucky-streets"]
