"""Configuration: single source of truth for camera, tuning, devices, zones.

Loads config.json, merges defaults, validates structure, and migrates zones from
the legacy zones.json CLI file into devices[].zone. The Config object is the only
place device zones live; engine.py and gesture_home.py read zones from here.
"""
import copy
import json
import os


DEFAULT = {
    "camera": {"source": "0", "width": 1280, "height": 720, "mirror": True, "headers": {}},
    "tuning": {"dwell": 1.0, "push_ratio": 1.22, "push_window": 0.4, "cooldown": 2.5},
    "ha": {"url": "http://homeassistant.local:8123", "token_env": "HA_TOKEN"},
    "devices": {},
}


class ConfigError(Exception):
    """Raised when config structure is invalid."""


class Config:
    def __init__(self, path="config.json"):
        self.path = path
        self.data = self._load()

    # ------------------------------------------------------------------ load
    def _load(self):
        cfg = json.load(open(self.path)) if os.path.exists(self.path) else {}
        for k, v in DEFAULT.items():
            cfg.setdefault(k, copy.deepcopy(v))

        # migrate zones from the old CLI zones.json into devices[].zone
        zf = cfg.get("zones_file", "zones.json")
        if os.path.exists(zf):
            try:
                z = json.load(open(zf))
                for n, d in cfg["devices"].items():
                    if n in z and not d.get("zone"):
                        d["zone"] = z[n]
            except Exception:
                pass

        self._normalize(cfg)
        self._warn_placeholders(cfg)
        return cfg

    def _normalize(self, cfg):
        for k, v in DEFAULT.items():
            cfg.setdefault(k, copy.deepcopy(v))
        if not isinstance(cfg.get("camera"), dict):
            raise ConfigError("config needs 'camera'")
        if not isinstance(cfg.get("tuning"), dict):
            raise ConfigError("config needs 'tuning'")
        if not isinstance(cfg.get("devices"), dict):
            raise ConfigError("config needs 'devices'")
        for k, v in DEFAULT["tuning"].items():
            cfg["tuning"].setdefault(k, v)
        for k, v in DEFAULT["camera"].items():
            cfg["camera"].setdefault(k, v)
        for k, v in DEFAULT["ha"].items():
            cfg["ha"].setdefault(k, v)
        for name, d in cfg.get("devices", {}).items():
            if isinstance(d, dict):
                d.setdefault("capabilities", ["power"])

    def _warn_placeholders(self, cfg):
        for name, d in cfg.get("devices", {}).items():
            if not isinstance(d, dict):
                continue
            if d.get("id") == "DEVICE_ID":
                print(f"[config] warning: device '{name}' still uses placeholder id 'DEVICE_ID'")
            if d.get("key") == "LOCAL_KEY":
                print(f"[config] warning: device '{name}' still uses placeholder key 'LOCAL_KEY'")
            if d.get("ip") == "192.168.1.50":
                print(f"[config] warning: device '{name}' still uses example ip '192.168.1.50'")

    # ------------------------------------------------------------------ save
    def save(self, cfg=None):
        cfg = cfg if cfg is not None else self.data
        self._normalize(cfg)
        self.data = cfg
        json.dump(cfg, open(self.path, "w"), indent=2)

    # ------------------------------------------------------------------ accessors
    def camera(self):
        return self.data["camera"]

    def tuning(self):
        return self.data["tuning"]

    def ha(self):
        return self.data["ha"]

    def devices(self):
        return self.data["devices"]
