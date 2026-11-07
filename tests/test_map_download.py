"""Build-tool transfer checks use simulated public HTTP responses, never the internet."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


class Response(SimpleNamespace):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        yield self.content


@pytest.fixture
def downloader():
    path = Path(__file__).resolve().parents[1] / "tools/maps/range-download.py"
    spec = importlib.util.spec_from_file_location("map_download_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_resume_checks_source_and_writes_correct_offsets(downloader, monkeypatch, tmp_path):
    content = bytes(range(200))
    target = tmp_path / "source.tif"
    partial = target.with_suffix(".ranged.part")
    partial.write_bytes(content[:128] + bytes(72))
    checkpoint = target.with_suffix(".ranges.json")
    checkpoint.write_text(
        json.dumps(
            dict(
                url="https://public.test/data",
                bytes=200,
                etag='"version1"',
                chunk=8,
                complete=list(range(16)),
            )
        )
    )
    monkeypatch.setattr(downloader, "CHUNK", 8)
    monkeypatch.setattr(
        downloader.requests,
        "head",
        lambda *a, **k: SimpleNamespace(
            headers={"Content-Length": "200", "ETag": '"version1"'}, raise_for_status=lambda: None
        ),
    )
    ranges = []

    def get(url, timeout, headers, stream, allow_redirects):
        assert stream and not allow_redirects
        assert headers["If-Match"] == '"version1"'
        start, end = map(int, headers["Range"][6:].split("-"))
        ranges.append(start)
        return Response(
            status_code=206,
            headers={"Content-Range": f"bytes {start}-{end}/200", "ETag": '"version1"'},
            content=content[start : end + 1],
        )

    monkeypatch.setattr(downloader.requests, "get", get)
    downloader.download("https://public.test/data", target)
    assert target.read_bytes() == content
    assert min(ranges) == 128
    assert not partial.exists()
    assert len(json.loads(checkpoint.read_text())["complete"]) == 25


def test_ignoring_range_never_publishes_completed_file(downloader, monkeypatch, tmp_path):
    monkeypatch.setattr(
        downloader.requests,
        "head",
        lambda *a, **k: SimpleNamespace(
            headers={"Content-Length": "10", "ETag": '"version1"'}, raise_for_status=lambda: None
        ),
    )
    monkeypatch.setattr(downloader.requests, "get", lambda *a, **k: Response(status_code=200))
    target = tmp_path / "source.tif"
    with pytest.raises(RuntimeError, match="HTTP 200"):
        downloader.download("https://public.test/data", target)
    assert not target.exists()


@pytest.mark.parametrize("body", [b"short", b"larger than the requested range"])
def test_invalid_stream_length_never_publishes(downloader, monkeypatch, tmp_path, body):
    monkeypatch.setattr(
        downloader.requests,
        "head",
        lambda *a, **k: SimpleNamespace(
            headers={"Content-Length": "10", "ETag": '"v1"'}, raise_for_status=lambda: None
        ),
    )
    monkeypatch.setattr(
        downloader.requests,
        "get",
        lambda *a, **k: Response(
            status_code=206,
            headers={"Content-Range": "bytes 0-9/10", "ETag": '"v1"'},
            content=body,
        ),
    )
    target = tmp_path / "source.tif"
    with pytest.raises(RuntimeError, match="Byte range"):
        downloader.download("https://public.test/data", target)
    assert not target.exists()
    assert not target.with_suffix(".ranges.json").exists()


def test_changed_remote_object_preserves_existing_partial(downloader, monkeypatch, tmp_path):
    monkeypatch.setattr(
        downloader.requests,
        "head",
        lambda *a, **k: SimpleNamespace(
            headers={"Content-Length": "10", "ETag": '"new"'}, raise_for_status=lambda: None
        ),
    )
    target = tmp_path / "source.tif"
    partial = target.with_suffix(".ranged.part")
    partial.write_bytes(b"old bytes")
    target.with_suffix(".ranges.json").write_text(
        json.dumps(
            dict(
                url="https://public.test/data",
                bytes=10,
                etag='"old"',
                chunk=downloader.CHUNK,
                complete=[],
            )
        )
    )
    with pytest.raises(RuntimeError, match="identity changed"):
        downloader.download("https://public.test/data", target)
    assert partial.read_bytes() == b"old bytes"
    assert not target.exists()
