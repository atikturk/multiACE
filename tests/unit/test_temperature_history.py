"""TMC stepper readings and the temperature history behind the graph."""
import asyncio

import pytest

from .test_mock_mode import _load_main


@pytest.fixture
def main(monkeypatch, tmp_path):
    m = _load_main(monkeypatch, tmp_path, mock=False)
    m._STEPPER_TEMP_OBJECTS.clear()
    return m


def _store(n=1200):
    return {"result": {
        "heater_bed": {"temperatures": [20.0 + i % 5 for i in range(n)],
                       "targets": [0.0] * n},
        "extruder": {"temperatures": [21.0] * n, "targets": [0.0] * n},
        "temperature_sensor cavity": {"temperatures": [26.5] * n},
    }}


class TestDiscovery:
    def test_tmc_steppers_are_found_once(self, main, monkeypatch):
        calls = []

        async def fake_get(path):
            calls.append(path)
            return {"result": {"objects": [
                "heater_bed", "tmc2240 stepper_x", "tmc2209 stepper_z",
                "tmc2209 extruder", "fan"]}}

        monkeypatch.setattr(main, "_mr_get", fake_get)
        got = asyncio.run(main._stepper_temp_objects())
        assert got == ["tmc2240 stepper_x", "tmc2209 stepper_z"]
        assert asyncio.run(main._stepper_temp_objects()) == got
        assert len(calls) == 1

    def test_two_concurrent_discoveries_do_not_double_the_tiles(self, main, monkeypatch):
        # The state poll and the print-control call both ask before the
        # first Moonraker answer lands; the list must stay unique or the
        # UI draws each driver twice.
        async def fake_get(path):
            await asyncio.sleep(0)
            return {"result": {"objects": ["tmc2240 stepper_x",
                                           "tmc2240 stepper_y"]}}

        monkeypatch.setattr(main, "_mr_get", fake_get)

        async def both():
            return await asyncio.gather(main._stepper_temp_objects(),
                                        main._stepper_temp_objects())

        asyncio.run(both())
        assert main._STEPPER_TEMP_OBJECTS == ["tmc2240 stepper_x",
                                              "tmc2240 stepper_y"]

    def test_a_failed_query_forgets_the_cached_objects(self, main, monkeypatch):
        main._STEPPER_TEMP_OBJECTS.extend(["tmc2240 stepper_x"])
        seen = []

        async def fake_get(path):
            seen.append(path)
            if "stepper_x" in path:
                raise OSError("Unknown object")
            return {"result": {"status": {"print_stats": {"state": "standby"}}}}

        monkeypatch.setattr(main, "_mr_get", fake_get)
        status = asyncio.run(main._print_status())
        assert status["print_stats"]["state"] == "standby"
        assert main._STEPPER_TEMP_OBJECTS == []
        assert len(seen) == 2


class TestStepperTiles:
    def test_driver_readings_become_stepper_tiles(self, main):
        main._STEPPER_TEMP_OBJECTS.extend(["tmc2240 stepper_x",
                                           "tmc2209 stepper_z"])
        status = {
            "heater_bed": {"temperature": 25.0, "target": 0.0},
            "extruder": {"temperature": 25.0, "target": 0.0},
            "tmc2240 stepper_x": {"temperature": 41.2},
            "tmc2209 stepper_z": {"temperature": 39.8},
        }
        items = main._print_control_state(status)["temperatures"]
        steppers = [i for i in items if i["kind"] == "stepper"]
        assert [(i["axis"], i["temperature"]) for i in steppers] == [
            ("X", 41.2), ("Z", 39.8)]
        assert steppers[0]["target"] is None

    def test_an_idle_driver_keeps_its_tile(self, main):
        # Klipper reports a driver temperature only while the motor is
        # energised; the tile must stay and show a dash instead of vanishing.
        main._STEPPER_TEMP_OBJECTS.extend(["tmc2240 stepper_x"])
        status = {"tmc2240 stepper_x": {"temperature": None}}
        steppers = [i for i in main._print_control_state(status)["temperatures"]
                    if i["kind"] == "stepper"]
        assert len(steppers) == 1
        assert steppers[0]["temperature"] is None

    def test_a_sensorless_driver_is_dropped_even_with_the_key(self, main):
        # Klipper sends "temperature": null for a tmc2209 too; the family,
        # not the key, decides whether there is a sensor behind it.
        main._STEPPER_TEMP_OBJECTS.extend(["tmc2209 stepper_z",
                                           "tmc2240 stepper_x"])
        status = {"tmc2209 stepper_z": {"temperature": None},
                  "tmc2240 stepper_x": {"temperature": None}}
        steppers = [i for i in main._print_control_state(status)["temperatures"]
                    if i["kind"] == "stepper"]
        assert [i["axis"] for i in steppers] == ["X"]

    def test_a_driver_without_the_field_has_no_tile(self, main):
        # tmc2209 has no temperature sensor, so Klipper never sends the key.
        main._STEPPER_TEMP_OBJECTS.extend(["tmc2209 stepper_z"])
        status = {"tmc2209 stepper_z": {"run_current": 0.85}}
        items = main._print_control_state(status)["temperatures"]
        assert [i for i in items if i["kind"] == "stepper"] == []


class TestHistory:
    @pytest.fixture
    def client(self, main, monkeypatch):
        async def fake_get(path):
            if path == "/server/temperature_store":
                return _store()
            raise AssertionError(path)

        monkeypatch.setattr(main, "_mr_get", fake_get)
        from fastapi.testclient import TestClient
        with TestClient(main.app) as c:
            yield c

    def test_long_series_are_thinned_and_keep_the_step(self, client):
        j = client.get("/api/enhanced/temperatures/history?limit=300").json()
        assert j["ok"] is True
        bed = j["series"]["heater_bed"]
        assert len(bed["temperatures"]) <= 300
        # Thinning widens the interval instead of dropping the time axis.
        assert bed["interval_s"] >= 2
        assert bed["t0"] > 0
        assert len(bed["targets"]) == len(bed["temperatures"])
        cavity = j["series"]["temperature_sensor cavity"]["temperatures"]
        assert len(cavity) <= 300 and set(cavity) == {26.5}

    def test_the_limit_has_a_floor(self, client):
        j = client.get("/api/enhanced/temperatures/history?limit=1").json()
        assert 60 <= len(j["series"]["heater_bed"]["temperatures"]) <= 61

    def test_steppers_come_from_our_buffer(self, client, main):
        # Moonraker's store has no driver entries, so the ring buffer is
        # the only source; it is empty here, so the series stays out.
        main._STEPPER_TEMP_OBJECTS.extend(["tmc2240 stepper_x"])
        j = client.get("/api/enhanced/temperatures/history").json()
        assert "tmc2240 stepper_x" not in j["series"]
        main._STEPPER_HISTORY["tmc2240 stepper_x"] = [41.0, 41.5, None, 42.0]
        j = client.get("/api/enhanced/temperatures/history").json()
        rec = j["series"]["tmc2240 stepper_x"]
        assert rec["temperatures"] == [41.0, 41.5, None, 42.0]
        assert rec["interval_s"] == main._STEPPER_SAMPLE_S

    def test_moonraker_down_is_reported(self, main, monkeypatch):
        async def boom(path):
            raise OSError("connection refused")

        monkeypatch.setattr(main, "_mr_get", boom)
        from fastapi.testclient import TestClient
        with TestClient(main.app) as c:
            res = c.get("/api/enhanced/temperatures/history")
        assert res.status_code == 502
        assert "moonraker" in res.json()["detail"]
