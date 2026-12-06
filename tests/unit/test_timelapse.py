"""The timelapse tab: list, stream with Range, delete."""
import pytest

from .test_mock_mode import _load_main


@pytest.fixture
def main(monkeypatch, tmp_path):
    return _load_main(monkeypatch, tmp_path, mock=False)


@pytest.fixture
def client(main):
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        yield c


class TestList:
    def test_newest_first_with_a_total(self, client, main, monkeypatch):
        async def fake_get(path):
            assert path == "/server/files/list?root=timelapse"
            return {"result": [
                {"path": "a.mp4", "size": 100, "modified": 10},
                {"path": "b.mp4", "size": 250, "modified": 30},
                {"path": "", "size": 5, "modified": 99},
            ]}

        monkeypatch.setattr(main, "_mr_get", fake_get)
        body = client.get("/api/timelapse/files").json()
        assert [f["path"] for f in body["files"]] == ["b.mp4", "a.mp4"]
        assert body["total_bytes"] == 350

    def test_stills_are_hidden_and_become_the_thumbnail(self, client, main, monkeypatch):
        # moonraker-timelapse drops "<name>.jpg" and "<name>_cover.jpg"
        # beside every video; the list is videos only, with the cover.
        async def fake_get(path):
            return {"result": [
                {"path": "kup.mp4", "size": 400, "modified": 20},
                {"path": "kup.jpg", "size": 3, "modified": 19},
                {"path": "kup_cover.jpg", "size": 30, "modified": 18},
                {"path": "tek.mp4", "size": 500, "modified": 10},
            ]}

        monkeypatch.setattr(main, "_mr_get", fake_get)
        body = client.get("/api/timelapse/files").json()
        assert [f["path"] for f in body["files"]] == ["kup.mp4", "tek.mp4"]
        assert body["files"][0]["cover"] == "kup_cover.jpg"
        assert body["files"][1]["cover"] is None
        assert body["total_bytes"] == 900

    def test_moonraker_down_is_reported(self, client, main, monkeypatch):
        async def boom(path):
            raise RuntimeError("down")

        monkeypatch.setattr(main, "_mr_get", boom)
        assert client.get("/api/timelapse/files").status_code == 502


class TestDelete:
    def test_parent_path_is_refused(self, client):
        r = client.delete("/api/timelapse/file", params={"path": "../printer.cfg"})
        assert r.status_code == 400

    def test_one_file_is_deleted_by_url(self, client, main, monkeypatch):
        seen = {}

        class _Client:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def delete(self, url):
                seen["url"] = url
                return type("R", (), {"status_code": 200})()

        monkeypatch.setattr(main.httpx, "AsyncClient", _Client)
        assert client.delete("/api/timelapse/file",
                             params={"path": "kup.mp4"}).json()["ok"] is True
        assert seen["url"].endswith("/server/files/timelapse/kup.mp4")

    def test_a_refused_delete_surfaces(self, client, main, monkeypatch):
        class _Client:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def delete(self, url):
                return type("R", (), {"status_code": 500})()

        monkeypatch.setattr(main.httpx, "AsyncClient", _Client)
        assert client.delete("/api/timelapse/file",
                             params={"path": "kup.mp4"}).status_code == 500


class TestVideo:
    def test_range_is_forwarded_and_the_status_kept(self, client, main, monkeypatch):
        sent = {}

        class _Resp:
            status_code = 206
            headers = {"content-type": "video/mp4", "content-range": "bytes 0-1/9"}

            async def aiter_bytes(self):
                yield b"ab"

            async def aclose(self):
                pass

        class _Client:
            def __init__(self, *a, **kw):
                pass

            def build_request(self, method, url, headers=None):
                sent["url"] = url
                sent["headers"] = headers or {}
                return object()

            async def send(self, req, stream=False):
                return _Resp()

            async def aclose(self):
                pass

        monkeypatch.setattr(main.httpx, "AsyncClient", _Client)
        r = client.get("/api/timelapse/stream", params={"path": "kup.mp4"},
                       headers={"Range": "bytes=0-1"})
        assert r.status_code == 206
        assert r.content == b"ab"
        assert sent["headers"]["Range"] == "bytes=0-1"
        assert sent["url"].endswith("/server/files/timelapse/kup.mp4")
        assert r.headers["accept-ranges"] == "bytes"
