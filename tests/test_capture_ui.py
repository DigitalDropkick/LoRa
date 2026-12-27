from pathlib import Path


ASSETS = Path(__file__).parents[1] / "src/meshdeck/web_assets"


def test_capture_is_in_existing_navigation():
    html = (ASSETS / "index.html").read_text()
    assert 'href="#/capture"' in html
    assert 'data-view="capture"' in html
    assert 'id="capture-feed"' in html
    assert 'id="capture-detail"' in html


def test_capture_javascript_is_local_and_registered():
    html = (ASSETS / "index.html").read_text()
    assert '/assets/capture.js' in html
    assert '/assets/capture.css' in html
    assert (ASSETS / "capture.js").is_file()
    assert (ASSETS / "capture.css").is_file()
    app = (ASSETS / "app.js").read_text()
    assert "capture:'Capture'" in app
    assert "window.MeshCapture?.open(sub)" in app


def test_capture_ui_has_bounded_pagination_and_spec_empty_state():
    script = (ASSETS / "capture.js").read_text()
    assert "capture-prev" in script
    assert "capture-next" in script
    assert "params.set('page'" in script
    assert "No retained captures match these filters." in script
    assert "/api/capture/original" in script
    assert "/api/capture/frames" in script
    assert "/api/capture/frame" in script
    assert "frame_sources" in script
    assert "content_base64" in script
    assert "data-original" in script
    assert "/api/capture/decrypt" in script
    assert "/api/capture/decrypted" in script
    assert "data-decrypt" in script
    assert "Download decrypted" in script
    assert "WPA password" in script
    assert "data.password" in script
    assert "/api/capture/download" in script
    assert "data.download" in script
    assert "when(item.collected_at)" in script
    assert "item.segment || card.segment" in script


def test_web_service_allows_private_decrypt_jobs():
    unit = (Path(__file__).parents[1] / "deploy/meshdeck-web.service").read_text()
    assert "ReadWritePaths=/home/ddropkick/.local/share/meshdeck/workspace/capture-decrypt" in unit
    assert "MemoryMax=2G" in unit


def test_capture_assets_are_served():
    from meshdeck.capture import Capture
    from meshdeck.web import create_app
    from meshdeck.web_auth import AccessPolicy, ServeAccess
    from fastapi.testclient import TestClient

    class Data:
        history = None
        def close(self): pass

    with TestClient(create_app(Data(), ServeAccess(AccessPolicy("observer.example.ts.net:8443", ("owner@example.test",)), lambda ip: {"Node": {"StableID": "trusted", "Tags": []}, "UserProfile": {"LoginName": "owner@example.test"}})), client=("127.0.0.1", 1)) as client:
        assert client.get("/assets/capture.js", headers={"x-forwarded-for":"100.100.100.1","x-forwarded-host":"observer.example.ts.net:8443","x-forwarded-proto":"https","tailscale-user-login":"owner@example.test"}).status_code == 200
        assert client.get("/assets/capture.css", headers={"x-forwarded-for":"100.100.100.1","x-forwarded-host":"observer.example.ts.net:8443","x-forwarded-proto":"https","tailscale-user-login":"owner@example.test"}).status_code == 200
