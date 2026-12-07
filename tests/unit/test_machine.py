"""The machine tab: config files, endstops and MCU link health."""
from pathlib import Path

import pytest

from .test_mock_mode import _load_main


@pytest.fixture
def main(monkeypatch, tmp_path):
    module = _load_main(monkeypatch, tmp_path, mock=False)
    cfg = tmp_path / "config"
    cfg.mkdir()
    monkeypatch.setattr(module, "_CFG_DIR", str(cfg))
    return module


@pytest.fixture
def client(main):
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        yield c


class TestListing:
    def test_directories_first_then_files(self, client, main):
        cfg = Path(main._CFG_DIR)
        (cfg / "extended").mkdir()
        (cfg / "printer.cfg").write_text("[printer]\n", encoding="utf-8")
        (cfg / "moonraker.conf").write_text("#\n", encoding="utf-8")
        (cfg / ".hidden").write_text("x", encoding="utf-8")

        body = client.get("/api/machine/files").json()
        assert [e["name"] for e in body["entries"]] == [
            "extended", "moonraker.conf", "printer.cfg"]
        assert body["entries"][0]["dir"] is True
        assert body["entries"][1]["editable"] is True
        assert body["path"] == ""

    def test_subdirectory_paths_are_relative_to_the_root(self, client, main):
        cfg = Path(main._CFG_DIR)
        (cfg / "extended").mkdir()
        (cfg / "extended" / "ace.cfg").write_text("[ace]\n", encoding="utf-8")

        body = client.get("/api/machine/files", params={"path": "extended"}).json()
        assert body["path"] == "extended"
        assert [e["path"] for e in body["entries"]] == ["extended/ace.cfg"]

    def test_binary_files_are_not_offered_for_editing(self, client, main):
        (Path(main._CFG_DIR) / "firmware.bin").write_bytes(b"\x00\x01")
        body = client.get("/api/machine/files").json()
        assert body["entries"][0]["editable"] is False

    def test_traversal_is_rejected(self, client):
        assert client.get("/api/machine/files",
                          params={"path": ".."}).status_code == 400
        assert client.get("/api/machine/file",
                          params={"path": "../../etc/passwd"}).status_code == 400

    def test_symlink_out_of_the_root_is_refused(self, client, main, tmp_path):
        outside = tmp_path / "outside.cfg"
        outside.write_text("secret\n", encoding="utf-8")
        (Path(main._CFG_DIR) / "link.cfg").symlink_to(outside)

        assert client.get("/api/machine/file",
                          params={"path": "link.cfg"}).status_code == 403


class TestRead:
    def test_content_and_metadata(self, client, main):
        (Path(main._CFG_DIR) / "printer.cfg").write_text(
            "[printer]\nkinematics: none\n", encoding="utf-8")
        body = client.get("/api/machine/file",
                          params={"path": "printer.cfg"}).json()
        assert body["content"].startswith("[printer]")
        assert body["size"] > 0

    def test_missing_file_is_404(self, client):
        assert client.get("/api/machine/file",
                          params={"path": "nope.cfg"}).status_code == 404

    def test_large_file_is_refused_for_editing(self, client, main):
        big = Path(main._CFG_DIR) / "big.log"
        big.write_bytes(b"x" * (main._MACHINE_READ_LIMIT + 1))
        assert client.get("/api/machine/file",
                          params={"path": "big.log"}).status_code == 413

    def test_download_returns_the_bytes(self, client, main):
        (Path(main._CFG_DIR) / "printer.cfg").write_text("abc\n", encoding="utf-8")
        res = client.get("/api/machine/download", params={"path": "printer.cfg"})
        assert res.status_code == 200
        assert res.content == b"abc\n"


class TestWrite:
    def test_save_keeps_a_backup(self, client, main):
        cfg = Path(main._CFG_DIR)
        (cfg / "printer.cfg").write_text("old\n", encoding="utf-8")

        body = client.put("/api/machine/file",
                          json={"path": "printer.cfg", "content": "new\n"}).json()
        assert body["ok"] is True
        assert body["backup"].startswith("printer.cfg.bak-")
        assert (cfg / "printer.cfg").read_text(encoding="utf-8") == "new\n"
        assert (cfg / body["backup"]).read_text(encoding="utf-8") == "old\n"

    def test_save_creates_a_new_file_without_a_backup(self, client, main):
        body = client.put("/api/machine/file",
                          json={"path": "extra.cfg", "content": "x\n"}).json()
        assert body["backup"] == ""
        assert (Path(main._CFG_DIR) / "extra.cfg").read_text(encoding="utf-8") == "x\n"

    def test_upload_replaces_and_backs_up(self, client, main):
        cfg = Path(main._CFG_DIR)
        (cfg / "printer.cfg").write_text("old\n", encoding="utf-8")
        body = client.post(
            "/api/machine/file", params={"path": "printer.cfg"},
            files={"file": ("printer.cfg", b"uploaded\n", "text/plain")}).json()
        assert body["backup"]
        assert (cfg / "printer.cfg").read_bytes() == b"uploaded\n"

    def test_upload_over_the_limit_is_refused(self, client, main):
        res = client.post(
            "/api/machine/file", params={"path": "big.bin"},
            files={"file": ("big.bin",
                            b"x" * (main._MACHINE_UPLOAD_LIMIT + 1),
                            "application/octet-stream")})
        assert res.status_code == 413

    def test_delete_backs_up_then_removes(self, client, main):
        cfg = Path(main._CFG_DIR)
        (cfg / "old.cfg").write_text("bye\n", encoding="utf-8")
        body = client.delete("/api/machine/file",
                             params={"path": "old.cfg"}).json()
        assert not (cfg / "old.cfg").exists()
        assert (cfg / body["backup"]).read_text(encoding="utf-8") == "bye\n"

    def test_directory_delete_is_refused(self, client, main):
        (Path(main._CFG_DIR) / "extended").mkdir()
        assert client.delete("/api/machine/file",
                             params={"path": "extended"}).status_code == 400


class TestState:
    def test_endstops_and_mcus_are_parsed(self, client, main, monkeypatch):
        async def fake_get(path):
            if path.startswith("/printer/objects/list"):
                return {"result": {"objects": ["mcu", "mcu e0", "toolhead"]}}
            if path.startswith("/printer/objects/query?query_endstops"):
                return {"result": {"status": {
                    "query_endstops": {"x": "TRIGGERED", "y": "open", "z": "open"},
                    "toolhead": {"homed_axes": "x"},
                }}}
            return {"result": {"status": {
                "mcu": {"mcu_version": "v0.12", "last_stats": {
                    "mcu_awake": 0.02, "bytes_invalid": 0,
                    "bytes_retransmit": 3, "srtt": 1.5},
                    "mcu_constants": {"CLOCK_FREQ": 180000000}},
                "mcu e0": {"mcu_version": "v0.12", "last_stats": {
                    "mcu_awake": 0.04, "bytes_invalid": 1,
                    "bytes_retransmit": 0, "srtt": 0.0}},
            }}}

        monkeypatch.setattr(main, "_mr_get", fake_get)
        body = client.get("/api/machine/state").json()
        assert body["endstops"] == {"x": True, "y": False, "z": False}
        assert body["homed_axes"] == "x"
        assert [m["name"] for m in body["mcus"]] == ["mcu", "mcu e0"]
        assert body["mcus"][0]["freq"] == 180000000
        assert body["mcus"][1]["bytes_invalid"] == 1

    def test_moonraker_down_is_reported_not_raised(self, client, main, monkeypatch):
        async def boom(path):
            raise RuntimeError("down")

        monkeypatch.setattr(main, "_mr_get", boom)
        body = client.get("/api/machine/state").json()
        assert body["ok"] is True
        assert body["endstops"] == {}
        assert len(body["errors"]) == 2


class TestMockMode:
    def test_mock_serves_a_file_tree(self, monkeypatch, tmp_path):
        from fastapi.testclient import TestClient
        module = _load_main(monkeypatch, tmp_path, mock=True)
        with TestClient(module.app) as client:
            listing = client.get("/api/machine/files").json()
            assert listing["mock"] is True
            assert listing["entries"]
            assert client.get("/api/machine/file",
                              params={"path": "printer.cfg"}).json()["mock"] is True
            assert client.get("/api/machine/state").json()["mcus"]
