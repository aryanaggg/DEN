"""Mocked tests for capability discovery, continuous scaling/smoothing, and
the new gesture flow.  No camera, network, or real devices required."""
import json
import sys
import tempfile
import time
import types

import actions
import capabilities
import discovery
import server
from capabilities import scale_value, unscale_value
from config import Config
from engine import Engine
from fastapi.testclient import TestClient


class FakeResp:
    def __init__(self, body=b"{}", status=200, raise_on=None):
        self.body = body
        self.status = status
        self.raise_on = raise_on

    def __enter__(self):
        if self.raise_on:
            raise self.raise_on
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


class FakeCloud:
    def __init__(self, *a, **k):
        self.calls = []

    def getfunctions(self, dev_id):
        self.calls.append(("functions", dev_id))
        return {
            "success": True,
            "result": {
                "functions": [
                    {"code": "switch_1", "type": "Bool"},
                    {"code": "bright_value", "type": "Integer", "values": "0,1000,1"},
                    {"code": "colour_data", "type": "Json"},
                    {"code": "temp_value", "type": "Integer", "values": "0,1000,10"},
                    {"code": "unknown_dp", "type": "Bool"},
                ],
                "status": [
                    {"code": "switch_1", "value": True},
                    {"code": "bright_value", "value": 500},
                ],
            },
        }


def test_tuya_cloud_maps_functions_to_capabilities():
    cloud = FakeCloud()
    caps, source, note, cap_map = capabilities.discover_capabilities(
        {"backend": "tuya_cloud", "id": "dev-1"}, {}, cloud)
    assert source == "tuya_cloud"
    assert caps == sorted(["power", "brightness", "color", "color_temp"])
    assert cap_map["brightness"]["code"] == "bright_value"
    assert cap_map["color_temp"]["code"] == "temp_value"
    assert "unknown_dp" not in str(cap_map)


def test_tuya_cloud_error_falls_back_to_power():
    cloud = FakeCloud()
    cloud.getfunctions = lambda dev_id: (_ for _ in ()).throw(RuntimeError("cloud down"))
    caps, source, note, cap_map = capabilities.discover_capabilities(
        {"backend": "tuya_cloud", "id": "dev-1"}, {}, cloud)
    assert caps == ["power"]
    assert cap_map == {}
    assert source == "tuya_cloud"


def test_tuya_lan_power_only():
    caps, source, note, cap_map = capabilities.discover_capabilities(
        {"backend": "tuya", "id": "dev-1", "ip": "192.168.1.50"}, {})
    assert caps == ["power"]
    assert cap_map == {}


def test_chromecast_capabilities(monkeypatch):
    fake_mod = types.ModuleType("pychromecast")

    class FakeStatus:
        volume_level = 0.7
        volume_muted = False
        app_name = "YouTube"

    class FakeMC:
        class Status:
            player_is_playing = True

        def __init__(self):
            self.status = self.Status()

        def update_status(self):
            pass

    class FakeCast:
        def __init__(self, host, timeout=6):
            self.host = host

        def wait(self):
            pass

        @property
        def status(self):
            return FakeStatus()

        @property
        def media_controller(self):
            return FakeMC()

    fake_mod.Chromecast = FakeCast
    monkeypatch.setitem(sys.modules, "pychromecast", fake_mod)
    caps, source, note = capabilities.chromecast_capabilities("192.168.1.51")
    assert "volume" in caps
    assert "mute" in caps
    assert "play_pause" in caps
    assert "source" in caps
    assert source == "chromecast"


def test_chromecast_missing_module_power_only():
    caps, _, _, _ = capabilities.discover_capabilities(
        {"backend": "http", "ip": "192.168.1.51", "type": "Chromecast / Android TV"}, {})
    assert caps == ["power"]


def test_ha_light_capabilities(monkeypatch):
    body = json.dumps({
        "entity_id": "light.test", "state": "on",
        "attributes": {"supported_features": 1 | 4 | 8, "brightness": 128},
    }).encode()

    def fake_urlopen(req, timeout=None):
        assert "/api/states/light.test" in req.full_url
        return FakeResp(body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    caps, source, note, cap_map = capabilities.discover_capabilities(
        {"backend": "ha", "entity": "light.test"},
        {"ha": {"url": "http://homeassistant.local:8123", "token_env": "HA_TOKEN"}})
    assert "brightness" in caps
    assert "color" in caps
    assert "color_temp" in caps
    assert "power" in caps
    assert source == "home_assistant"


def test_ha_media_player_capabilities(monkeypatch):
    body = json.dumps({
        "entity_id": "media_player.tv",
        "attributes": {
            "supported_features": 1 | 2 | 4 | 16 | 32,
            "source_list": ["HDMI 1", "TV"],
            "source": "TV",
        },
    }).encode()

    def fake_urlopen(req, timeout=None):
        return FakeResp(body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    caps, _, _, _ = capabilities.discover_capabilities(
        {"backend": "ha", "entity": "media_player.tv"},
        {"ha": {"url": "http://homeassistant.local:8123"}})
    for c in ["volume", "mute", "play_pause", "next", "prev", "source", "power"]:
        assert c in caps, c


def test_ha_unreadable_power_only(monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=None: FakeResp(raise_on=OSError("down")))
    caps, _, _, _ = capabilities.discover_capabilities(
        {"backend": "ha", "entity": "light.test"}, {"ha": {"url": "http://x"}})
    assert caps == ["power"]


def test_http_device_power_only():
    caps, _, _, _ = capabilities.discover_capabilities(
        {"backend": "http", "ip": "10.0.0.1", "type": "Smart plug"}, {})
    assert caps == ["power"]


def test_scale_value_continuous():
    assert scale_value("brightness", 0.0) == 0
    assert scale_value("brightness", 0.5) == 50
    assert scale_value("brightness", 1.0) == 100
    assert scale_value("color", 0.5) == 180
    assert scale_value("volume", 0.25) == 25
    assert scale_value("brightness", -0.5) == 0
    assert scale_value("brightness", 1.5) == 100
    assert abs(unscale_value("brightness", 50) - 0.5) < 1e-9


def test_engine_slide_smoothing(monkeypatch):
    """Slide sends only when the value changes enough or 300ms elapse."""
    calls = []

    def fake_command(d, g, capability, value=None, action=None):
        calls.append((capability, value))
        return True, "ok"

    monkeypatch.setattr(actions, "capability_command", fake_command)

    eng = Engine("config.json")
    d = {"gesture": "slide", "capability": "brightness", "axis": "vertical",
         "zone": [0.2, 0.2, 0.6, 0.6], "backend": "ha", "entity": "light.test"}

    class Pt:
        def __init__(self, x, y):
            self.x, self.y = x, y

    class LM:
        def __init__(self, x, y):
            self.pt = Pt(x, y)
        def __getitem__(self, i):
            return self.pt

    s = {"slide_val": None, "slide_t": 0}
    now = 1000.0
    eng._slide("lamp", d, LM(0.4, 0.2), 1000, 1000, now, s)
    time.sleep(0.05)
    assert calls == [("brightness", 0)]
    assert s["slide_val"] == 0
    eng._slide("lamp", d, LM(0.4, 0.21), 1000, 1000, now, s)
    time.sleep(0.05)
    assert calls == [("brightness", 0)]
    eng._slide("lamp", d, LM(0.4, 0.5), 1000, 1000, now, s)
    time.sleep(0.05)
    assert calls[-1] == ("brightness", 75)
    eng._slide("lamp", d, LM(0.4, 0.5), 1000, 1000, now + 0.4, s)
    time.sleep(0.05)
    assert calls[-1] == ("brightness", 75)
    eng.stop = True


# -------------------------------------------------------------- server flow

def _write_config(path, devices):
    cfg = {"camera": {}, "tuning": {}, "ha": {
        "url": "http://homeassistant.local:8123", "token_env": "HA_TOKEN"},
        "devices": devices}
    with open(path, "w") as f:
        json.dump(cfg, f)
    return cfg


def _swap_eng(path, monkeypatch):
    orig = server.eng.cfg
    server.eng.cfg = Config(path)

    def restore():
        server.eng.cfg = orig
    return restore


def test_server_capabilities_endpoint(monkeypatch, tmp_path):
    path = str(tmp_path / "cfg.json")
    _write_config(path, {"lamp": {"backend": "ha", "entity": "light.test",
                                  "gesture": "point", "action": "power:toggle",
                                  "zone": [0.2, 0.2, 0.6, 0.6]}})
    restore = _swap_eng(path, monkeypatch)
    try:
        monkeypatch.setattr(server.capabilities, "discover_capabilities",
                            lambda d, g, cloud=None: (["power", "volume"], "chromecast",
                                                      "note", {}))
        client = TestClient(server.app)
        r = client.post("/api/capabilities/lamp")
        assert r.status_code == 200, r.text
        assert r.json()["capabilities"] == ["power", "volume"]
        got = client.get("/api/config").json()
        assert got["devices"]["lamp"]["capabilities"] == ["power", "volume"]
    finally:
        restore()


def _states_seq(states):
    seq = list(states)

    def fake_state(d, g):
        return seq.pop(0) if seq else None
    return fake_state


def test_server_test_slide_confirmed(monkeypatch, tmp_path):
    path = str(tmp_path / "cfg2.json")
    restore = _swap_eng(path, monkeypatch)
    try:
        monkeypatch.setattr(server.capabilities, "discover_capabilities",
                            lambda d, g, cloud=None: (["power", "brightness"], "ha", "note", {}))
        calls = []

        def fake_command(d, g, capability, value=None, action=None):
            calls.append((capability, value, action))
            return True, "ok"

        monkeypatch.setattr(actions, "capability_command", fake_command)
        monkeypatch.setattr(actions, "device_state",
                            _states_seq([None, {"brightness": 50}]))
        _write_config(path, {"lamp": {"backend": "ha", "entity": "light.test",
                                      "gesture": "slide", "action": "brightness:slide",
                                      "capability": "brightness",
                                      "axis": "vertical", "zone": [0.2, 0.2, 0.6, 0.6],
                                      "capabilities": ["power", "brightness"]}})
        server.eng.cfg = Config(path)
        client = TestClient(server.app)
        r = client.post("/api/test/lamp")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["confirmed"] is True
        assert calls == [("brightness", 50, None)]
        assert "50%" in body["detail"]
    finally:
        restore()


def test_server_test_one_shot_confirmed(monkeypatch, tmp_path):
    path = str(tmp_path / "cfg3.json")
    restore = _swap_eng(path, monkeypatch)
    try:
        calls = []

        def fake_command(d, g, capability, value=None, action=None):
            calls.append((capability, value, action))
            return True, "ok"

        monkeypatch.setattr(actions, "capability_command", fake_command)
        monkeypatch.setattr(actions, "device_state",
                            _states_seq([{"power": False}, {"power": True}]))
        _write_config(path, {"lamp": {"backend": "ha", "entity": "light.test",
                                      "gesture": "point", "action": "power:toggle",
                                      "zone": [0.2, 0.2, 0.6, 0.6],
                                      "capabilities": ["power"]}})
        server.eng.cfg = Config(path)
        client = TestClient(server.app)
        r = client.post("/api/test/lamp")
        body = r.json()
        assert body["ok"] is True
        assert body["confirmed"] is True
        assert calls == [("power", None, "toggle")]
    finally:
        restore()


def test_server_test_state_mismatch_not_confirmed(monkeypatch, tmp_path):
    path = str(tmp_path / "cfg4.json")
    restore = _swap_eng(path, monkeypatch)
    try:
        monkeypatch.setattr(actions, "capability_command",
                            lambda d, g, cap, value=None, action=None: (True, "ok"))
        monkeypatch.setattr(actions, "device_state",
                            _states_seq([{"power": False}, {"power": False}]))
        _write_config(path, {"lamp": {"backend": "ha", "entity": "light.test",
                                      "gesture": "point", "action": "power:on",
                                      "zone": [0.2, 0.2, 0.6, 0.6],
                                      "capabilities": ["power"]}})
        server.eng.cfg = Config(path)
        client = TestClient(server.app)
        r = client.post("/api/test/lamp")
        body = r.json()
        assert body["ok"] is False
        assert body["confirmed"] is False
    finally:
        restore()


def test_wiz_cap_power_brightness(monkeypatch):
    calls = []

    class FakeResp:
        def __init__(self, body, status=200):
            self.body = body; self.status = status
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps(self.body).encode()

    def fake_urlopen(req, timeout=None):
        params = json.loads(req.data or b"{}")
        if params.get("method") == "getPilot":
            return FakeResp({"success": True, "params": {"state": True, "dimming": 60, "temp": 4000}})
        calls.append(params)
        return FakeResp({"success": True})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    ok, detail = actions._wiz_cap({"ip": "192.168.1.55", "backend": "wiz"}, {},
                                  "power", action="on")
    assert ok is True
    ok, detail = actions._wiz_cap({"ip": "192.168.1.55", "backend": "wiz"}, {},
                                  "brightness", value=75)
    assert ok is True
    assert calls[-1]["params"]["dimming"] == 75
    st = actions._wiz_state({"ip": "192.168.1.55", "backend": "wiz"}, {})
    assert st == {"power": True, "brightness": 60, "color_temp": 41}


def test_wiz_no_network_power_only():
    # urllib errors -> capability_command returns False, not a crash
    ok, detail = actions._wiz_cap({"ip": "10.0.0.99", "backend": "wiz"}, {},
                                  "power", action="on")
    assert ok is False


def test_chromecast_cap_volume(monkeypatch):
    fake_mod = types.ModuleType("pychromecast")

    class FakeStatus:
        volume_level = 0.5
        volume_muted = False
        is_active_input = True
        player_is_playing = True

    class FakeMC:
        def __init__(self):
            self.status = types.SimpleNamespace(player_is_playing=True)
        def update_status(self): pass
        def play(self): pass
        def pause(self): pass

    class FakeCast:
        def __init__(self, host, timeout=8):
            self.host = host
        def wait(self): pass
        @property
        def status(self): return FakeStatus()
        @property
        def media_controller(self): return FakeMC()
        def set_volume(self, v): self._vol = v
        def set_volume_muted(self, m): self._mute = m

    fake_mod.Chromecast = FakeCast
    monkeypatch.setitem(sys.modules, "pychromecast", fake_mod)
    ok, detail = actions._chromecast_cap({"ip": "192.168.1.51", "backend": "chromecast"},
                                         {}, "volume", value=50)
    assert ok is True
    st = actions._chromecast_state({"ip": "192.168.1.51", "backend": "chromecast"}, {})
    assert st == {"volume": 50, "mute": False, "power": True}


def test_tuya_device_settings_requires_key():
    assert discovery.tuya_device_settings({}) is None
    assert discovery.tuya_device_settings({"ip": "1.2.3.4"}) is None
    assert discovery.tuya_device_settings({"ip": "1.2.3.4", "dev_id": "abc", "key": ""}) is None
    # With a key but network down -> None, not a crash.
    assert discovery.tuya_device_settings({"ip": "10.0.0.99", "dev_id": "abc", "key": "key123"}) is None


def test_server_device_info_endpoint(monkeypatch, tmp_path):
    path = str(tmp_path / "cfg_info.json")
    restore = _swap_eng(path, monkeypatch)
    try:
        _write_config(path, {"lamp": {"backend": "tuya", "id": "dev-1", "ip": "192.168.1.50",
                                      "key": "abc", "version": 3.4, "dp": 1,
                                      "gesture": "point", "action": "power:toggle",
                                      "zone": [0.2, 0.2, 0.6, 0.6],
                                      "details": {"mac": "aa:bb:cc", "productKey": "pk1"},
                                      "capabilities": ["power"]}})
        monkeypatch.setattr(server, "tuya_device_settings",
                            lambda info: {"1": True, "2": 255})
        monkeypatch.setattr(actions, "device_state",
                            lambda d, g: {"power": True})
        server.eng.cfg = Config(path)
        client = TestClient(server.app)
        r = client.get("/api/device/info/lamp")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["dps"] == {"1": True, "2": 255}
        assert body["state"] == {"power": True}
        assert body["details"]["mac"] == "aa:bb:cc"
    finally:
        restore()
