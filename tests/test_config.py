"""Unit tests for the Config class."""
import json
import os

from config import Config, ConfigError, DEFAULT


def write_tmp(path, content):
    with open(path, "w") as f:
        json.dump(content, f)


def test_loads_defaults_when_file_missing(tmp_path):
    cfg = Config(str(tmp_path / "missing.json"))
    assert cfg.camera() == DEFAULT["camera"]
    assert cfg.tuning() == DEFAULT["tuning"]
    assert cfg.devices() == {}


def test_normalize_fills_missing_tuning_keys(tmp_path):
    p = tmp_path / "c.json"
    write_tmp(p, {"camera": {"source": "0"}, "tuning": {}, "devices": {}})
    cfg = Config(str(p))
    assert cfg.tuning()["dwell"] == DEFAULT["tuning"]["dwell"]
    assert cfg.tuning()["push_ratio"] == DEFAULT["tuning"]["push_ratio"]


def test_validation_raises_on_non_dict_sections(tmp_path):
    for bad in [
        {"tuning": "nope", "devices": {}},
        {"camera": "nope", "devices": {}},
        {"camera": {}, "tuning": "nope"},
    ]:
        p = tmp_path / "c.json"
        write_tmp(p, bad)
        try:
            Config(str(p))
            raise AssertionError("expected ConfigError")
        except ConfigError:
            pass


def test_missing_sections_get_defaults(tmp_path):
    p = tmp_path / "c.json"
    write_tmp(p, {"camera": {}})
    cfg = Config(str(p))
    assert cfg.tuning() == DEFAULT["tuning"]
    assert cfg.devices() == {}


def test_save_persists_and_reloads(tmp_path):
    p = tmp_path / "c.json"
    write_tmp(p, {"camera": {"source": "1"}, "tuning": {}, "devices": {"tv": {"zone": [0, 0, 1, 1]}}})
    cfg = Config(str(p))
    cfg.data["devices"]["tv"]["zone"] = [0.1, 0.2, 0.3, 0.4]
    cfg.save(cfg.data)
    cfg2 = Config(str(p))
    assert cfg2.devices()["tv"]["zone"] == [0.1, 0.2, 0.3, 0.4]


def test_migrates_legacy_zones_json(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = tmp_path / "config.json"
    write_tmp(p, {"camera": {}, "tuning": {}, "devices": {"bulb": {}}})
    with open(tmp_path / "zones.json", "w") as f:
        json.dump({"bulb": [0.5, 0.5, 0.6, 0.6]}, f)
    cfg = Config(str(p))
    assert cfg.devices()["bulb"]["zone"] == [0.5, 0.5, 0.6, 0.6]


def test_placeholder_warning_emitted(tmp_path, capsys):
    p = tmp_path / "c.json"
    write_tmp(p, {
        "camera": {},
        "tuning": {},
        "devices": {
            "bulb": {"id": "DEVICE_ID", "key": "LOCAL_KEY", "ip": "192.168.1.50"},
            "clean": {"id": "real-id"},
        },
    })
    cfg = Config(str(p))
    out = capsys.readouterr().out
    assert "DEVICE_ID" in out
    assert "LOCAL_KEY" in out
    assert "192.168.1.50" in out
    # still loads despite placeholders
    assert cfg.devices()["bulb"]["id"] == "DEVICE_ID"
    assert cfg.devices()["clean"]["id"] == "real-id"


def test_no_placeholder_warning(tmp_path, capsys):
    p = tmp_path / "c.json"
    write_tmp(p, {
        "camera": {},
        "tuning": {},
        "devices": {"tv": {"id": "real-id", "key": "real-key", "ip": "10.0.0.1"}},
    })
    cfg = Config(str(p))
    out = capsys.readouterr().out
    assert "warning" not in out.lower()
    assert cfg.devices()["tv"]["id"] == "real-id"
