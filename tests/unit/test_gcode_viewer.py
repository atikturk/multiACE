"""The G-code viewer's two endpoints: the file list and the byte proxy."""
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


class TestFileList:
    def test_only_gcode_files_newest_first(self, client, main, monkeypatch):
        async def fake_get(path):
            assert path == "/server/files/list?root=gcodes"
            return {"result": [
                {"path": "old.gcode", "size": 10, "modified": 100},
                {"path": "notes.txt", "size": 5, "modified": 300},
                {"path": "new.gco", "size": 20, "modified": 200},
            ]}

        monkeypatch.setattr(main, "_mr_get", fake_get)
        body = client.get("/api/gcode/files").json()
        assert [f["path"] for f in body["files"]] == ["new.gco", "old.gcode"]

    def test_moonraker_down_is_reported(self, client, main, monkeypatch):
        async def boom(path):
            raise RuntimeError("down")

        monkeypatch.setattr(main, "_mr_get", boom)
        assert client.get("/api/gcode/files").status_code == 502


class TestDownload:
    def test_a_parent_path_is_refused(self, client):
        r = client.get("/api/gcode/download", params={"path": "../printer.cfg"})
        assert r.status_code == 400

    def test_bytes_are_streamed_through(self, client, main, monkeypatch):
        sent = {}

        class _Resp:
            status_code = 200

            async def aiter_bytes(self):
                yield b"G28\n"
                yield b"G1 X1\n"

            async def aclose(self):
                sent["closed"] = True

        class _Client:
            def __init__(self, *a, **kw):
                pass

            def build_request(self, method, url):
                sent["url"] = url
                return object()

            async def send(self, req, stream=False):
                sent["stream"] = stream
                return _Resp()

            async def aclose(self):
                pass

        monkeypatch.setattr(main.httpx, "AsyncClient", _Client)
        r = client.get("/api/gcode/download", params={"path": "dir/part.gcode"})
        assert r.status_code == 200
        assert r.content == b"G28\nG1 X1\n"
        assert sent["url"].endswith("/server/files/gcodes/dir/part.gcode")
        assert sent["stream"] is True
