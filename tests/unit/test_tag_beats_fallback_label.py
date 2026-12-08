"""A slot label saved back from the printer's own fallback ('Generic'
brand, 'Basic' sub-type) must not hide a readable tag's identity: the
dialog used to show 'Basic' while the chip said 'Siyah'."""
import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "multiace" / "web" / "backend"


@pytest.fixture
def web(monkeypatch, tmp_path):
    cfg = tmp_path / "ace.cfg"
    cfg.write_text("[ace]" + chr(10) + "ace_device_count: 1" + chr(10),
                   encoding="utf-8")
    monkeypatch.setenv("MULTIACE_CFG_PATH", str(cfg))
    monkeypatch.setenv("MULTIACE_WEB_VERSION", "test")
    monkeypatch.delenv("MULTIACE_MOCK_MODE", raising=False)
    monkeypatch.syspath_prepend(str(BACKEND))
    sys.modules.pop("main", None)
    mod = importlib.import_module("main")
    ov = tmp_path / "slot_overrides.json"
    ov.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mod, "OVERRIDE_FILE", str(ov))
    mod._slot_overrides.clear()
    mod._eject_pending_since.clear()
    mod._last_rfid_status.clear()
    mod._kept_slot_emptied.clear()
    mod._overrides_mtime = 0.0
    return mod


def _status(tag_brand="Filenta", tag_sub="Beyaz"):
    ace = {
        "device_count": 1,
        "active_device": 0,
        "gate_status": [1, 1, 1, 1],
        "remember_filament": False,
        "aces": [{"index": 0, "slots": [{
            "index": 1,
            "rfid": 2,
            "status": "ready",
            "type": "PLA",
            "brand": tag_brand,
            "subtype": tag_sub,
            "color": [255, 255, 255],
        }]}],
    }
    return {"ace": ace}


def _slot(web, status):
    return web._parse_state(status)["aces"][0]["slots"][1]


def _set_label(web, **fields):
    key = web._override_key(0, 1)
    Path(web.OVERRIDE_FILE).write_text(json.dumps({key: fields}),
                                       encoding="utf-8")
    web._slot_overrides.clear()
    web._overrides_mtime = 0.0


def test_a_basic_label_does_not_hide_the_tag_subtype(web):
    _set_label(web, material="PLA", brand="Snapmaker", subtype="Basic",
               color="#ffffff")
    slot = _slot(web, _status())
    assert slot["subtype"] == "Beyaz"
    assert slot["brand"] == "Filenta"
    assert slot["source"] == "rfid"


def test_a_generic_label_does_not_hide_the_tag_brand(web):
    _set_label(web, material="PLA", brand="Generic", subtype="", color="#ffffff")
    slot = _slot(web, _status())
    assert slot["brand"] == "Filenta"
    assert slot["source"] == "rfid"


def test_a_real_correction_still_wins(web):
    _set_label(web, material="PLA", brand="Filenta", subtype="Matte",
               color="#ffffff")
    slot = _slot(web, _status(tag_sub="Silk"))
    assert slot["subtype"] == "Matte"
    assert slot["source"] == "override"


def test_a_tag_with_only_fallbacks_keeps_the_label(web):
    _set_label(web, material="PLA", brand="Generic", subtype="Basic",
               color="#ffffff")
    slot = _slot(web, _status(tag_brand="Generic", tag_sub="Basic"))
    assert slot["subtype"] == "Basic"
    assert slot["source"] == "override"
