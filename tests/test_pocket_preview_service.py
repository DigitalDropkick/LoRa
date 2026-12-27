from pathlib import Path


def test_live_pocket_preview_restarts_until_stopped():
    root = Path(__file__).parents[1]
    service = (root / "tools/field/meshdeck-pocket-preview.service").read_text()
    assert "sync.py --preview-watch" in service
    assert "Restart=always" in service
    assert "RestartSec=15s" in service
    assert "WantedBy=default.target" in service
