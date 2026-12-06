"""Diagnostics panel: host health, MCU link stats and the support bundle.

Moonraker is stubbed; the host numbers come from the real /proc of whatever
machine runs the tests, so only their shape and sanity are asserted.
"""
import io
import json
import zipfile

import pytest

from .test_mock_mode import _load_main


@pytest.fixture
def main(monkeypatch, tmp_path):
    return _load_main(monkeypatch, tmp_path, mock=False)


@pytest.fixture
def printer(main, monkeypatch):
    class P:
        info = {"klippy_state": "ready", "warnings": []}
        objects = {}
        ace = {"aces": [{"idx": 0, "connected": True, "model": "ACE Pro"}]}
        down = False

    async def fake_get(path):
        if P.down:
            raise OSError("moonraker down")
        if path == "/server/info":
            return {"result": dict(P.info)}
        if path.startswith("/printer/objects/query"):
            return {"result": {"status": P.objects}}
        raise AssertionError(path)

    async def fake_state():
        return {"ace": P.ace}

    async def fake_spoolman():
        return {"ok": True}

    monkeypatch.setattr(main, "_mr_get", fake_get)
    monkeypatch.setattr(main, "_query_state_gated", fake_state)
    monkeypatch.setattr(main, "spoolman_ping", fake_spoolman)
    return P


@pytest.fixture
def client(main):
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        yield c


class TestHost:
    def test_host_health_comes_from_the_operating_system(self, client, printer):
        j = client.get("/api/enhanced/diagnostics").json()
        host = j["host"]
        assert len(host["load"]) == 3
        assert all(n >= 0 for n in host["load"])
        assert host["memory"]["total"] > 0
        assert 0 <= host["memory"]["used"] <= host["memory"]["total"]
        assert host["uptime_s"] > 0
        assert any(d["mount"] == "/" and d["total"] > 0 for d in host["disks"])

    def test_host_health_does_not_need_moonraker(self, client, printer):
        printer.down = True
        j = client.get("/api/enhanced/diagnostics").json()
        assert j["host"]["uptime_s"] > 0
        states = {s["id"]: s["state"] for s in j["services"]}
        assert states["moonraker"] == "offline"


class TestMcu:
    def test_mcu_link_stats_are_reported(self, client, printer):
        printer.objects = {
            "mcu": {"mcu_version": "v0.12.0-1", "last_stats": {
                "bytes_invalid": 3, "bytes_retransmit": 9,
                "mcu_awake": 0.007, "srtt": 0.0}},
            "toolhead": {"stalls": 8, "homed_axes": "xyz"},
        }
        mcu = client.get("/api/enhanced/diagnostics").json()["mcu"]
        assert mcu["version"] == "v0.12.0-1"
        assert mcu["bytes_invalid"] == 3
        assert mcu["bytes_retransmit"] == 9
        assert mcu["stalls"] == 8
        assert mcu["homed_axes"] == "xyz"

    def test_mcu_section_is_empty_without_klipper_data(self, client, printer):
        printer.objects = {}
        mcu = client.get("/api/enhanced/diagnostics").json()["mcu"]
        assert mcu["version"] == ""
        assert mcu["bytes_invalid"] == 0 and mcu["stalls"] == 0

    def test_klipper_warnings_are_surfaced(self, client, printer):
        printer.info["warnings"] = ["Klipper reports a shutdown"]
        j = client.get("/api/enhanced/diagnostics").json()
        assert j["warnings"] == ["Klipper reports a shutdown"]

    def test_aces_still_reported(self, client, printer):
        j = client.get("/api/enhanced/diagnostics").json()
        assert j["aces_available"] is True
        assert j["aces"][0]["state"] == "online"


class TestBundle:
    def test_bundle_is_a_zip_with_a_snapshot(self, client, printer):
        printer.objects = {"mcu": {"mcu_version": "v1", "last_stats": {}}}
        res = client.get("/api/enhanced/diagnostics/bundle")
        assert res.status_code == 200
        assert res.headers["content-type"] == "application/zip"
        assert "attachment" in res.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(res.content)) as bundle:
            assert bundle.testzip() is None
            snapshot = json.loads(bundle.read("snapshot.json"))
        assert snapshot["mcu"]["version"] == "v1"
        assert snapshot["host"]["uptime_s"] > 0
        assert {s["id"] for s in snapshot["services"]} >= {"web", "moonraker"}
