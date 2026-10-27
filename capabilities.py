"""Device capability discovery.

Maps each backend's native controls to a shared capability vocabulary so
gestures can control more than on/off.  All functions here are pure or
network-isolated so they can be unit tested with mocked backends.

Discovered capabilities are cached in config.json (devices[].capabilities plus
an optional devices[].cap_map with backend-specific addresses) so the engine
and UI never need to re-query a device.

Capability kinds:
  * one-shot   -> toggle/on/off/mute/play_pause/next/prev/source/channel actions
  * continuous -> slide a value (brightness, volume, color hue, color temp)

A device whose capabilities cannot be read keeps just ["power"]; the caller
(UI) says so plainly.
"""

CAPABILITIES = {
    "power":        {"label": "Power",        "kind": "one-shot",
                     "sub": ["on", "off", "toggle"]},
    "brightness":   {"label": "Brightness",   "kind": "continuous",
                     "min": 0, "max": 100, "unit": "%"},
    "color":        {"label": "Color",        "kind": "continuous",
                     "min": 0, "max": 360, "unit": "hue"},
    "color_temp":   {"label": "Color temperature", "kind": "continuous",
                     "min": 0, "max": 100, "unit": "%"},
    "volume":       {"label": "Volume",       "kind": "continuous",
                     "min": 0, "max": 100, "unit": "%"},
    "mute":         {"label": "Mute",         "kind": "one-shot"},
    "play_pause":   {"label": "Play / Pause", "kind": "one-shot"},
    "next":         {"label": "Next",         "kind": "one-shot"},
    "prev":         {"label": "Previous",     "kind": "one-shot"},
    "source":       {"label": "Source / App", "kind": "one-shot"},
    "channel":      {"label": "Channel",      "kind": "one-shot"},
}

DEFAULT_CAPABILITIES = ["power"]

# Tuya cloud standard function codes -> capabilities.
TUYA_FUNCTION_MAP = {
    "switch_1": "power",
    "switch": "power",
    "bright_value": "brightness",
    "brightness": "brightness",
    "colour_data": "color",
    "color_data": "color",
    "colour_data_v2": "color",
    "temp_value": "color_temp",
    "color_temp": "color_temp",
    "volume": "volume",
    "mute": "mute",
    "play_control": "play_pause",
    "playback": "play_pause",
    "source": "source",
    "tv_source": "source",
    "channel": "channel",
}

# Home Assistant supported_features bits we rely on (light + media_player).
HA_LIGHT_BRIGHTNESS = 1
HA_LIGHT_COLOR = 4
HA_LIGHT_COLOR_TEMP = 8
HA_MEDIA_VOLUME_SET = 1
HA_MEDIA_VOLUME_MUTE = 2
HA_MEDIA_PLAY = 4
HA_MEDIA_PAUSE = 2
HA_MEDIA_NEXT = 32
HA_MEDIA_PREVIOUS = 16

# Continuous capability midpoints used by the test button.
MIDPOINT = {"brightness": 50, "color": 180, "color_temp": 50, "volume": 50}


def capability_info(cap):
    return CAPABILITIES.get(cap, {"label": cap, "kind": "one-shot"})


def capability_label(cap):
    return capability_info(cap).get("label", cap)


def capability_kind(cap):
    return capability_info(cap).get("kind", "one-shot")


def is_continuous(cap):
    return capability_kind(cap) == "continuous"


def scale_value(cap, fraction):
    """0.0-1.0 fraction -> capability value (int), clamped to its min/max."""
    info = capability_info(cap)
    lo, hi = info.get("min", 0), info.get("max", 100)
    return max(lo, min(hi, round(lo + fraction * (hi - lo))))


def unscale_value(cap, value):
    """Capability value -> 0.0-1.0 fraction."""
    info = capability_info(cap)
    lo, hi = info.get("min", 0), info.get("max", 100)
    span = hi - lo or 1
    return max(0.0, min(1.0, (float(value) - lo) / span))


# ------------------------------------------------------------------ discovery

def _tuya_cloud_functions(cloud, dev_id):
    """Return (functions_list, ok) from tinytuya Cloud, tolerant of response shape."""
    try:
        resp = cloud.getfunctions(dev_id) or {}
    except Exception:
        return [], False
    if not isinstance(resp, dict) or not resp.get("success"):
        return [], False
    result = resp.get("result") or {}
    if isinstance(result, dict):
        funcs = result.get("functions") or result.get("status") or []
    else:
        funcs = result or []
    return funcs, True


def _map_tuya_functions(funcs):
    caps, cap_map = set(), {}
    for f in funcs or []:
        if not isinstance(f, dict):
            continue
        code = f.get("code")
        if not code:
            continue
        cap = TUYA_FUNCTION_MAP.get(code)
        if not cap:
            continue
        caps.add(cap)
        cap_map[cap] = {"code": code, "values": f.get("values", "")}
    return caps, cap_map


def tuya_cloud_capabilities(cloud, dev_id):
    """Read functions from Tuya Cloud and map data points to capabilities."""
    if cloud is None:
        return (DEFAULT_CAPABILITIES[:], "tuya_cloud",
                "Tuya cloud not connected — power only")
    funcs, ok = _tuya_cloud_functions(cloud, dev_id)
    if not ok:
        return (DEFAULT_CAPABILITIES[:], "tuya_cloud",
                "Tuya cloud error — power only")
    caps, cap_map = _map_tuya_functions(funcs)
    if not caps:
        return (DEFAULT_CAPABILITIES[:], "tuya_cloud",
                "No readable function spec — power only")
    return sorted(caps | {"power"}), "tuya_cloud", cap_map


def tuya_lan_capabilities():
    """Tuya LAN device: no function spec available without the cloud."""
    return (DEFAULT_CAPABILITIES[:], "tuya_lan",
            "Tuya LAN device — capabilities need Tuya cloud login")


def chromecast_capabilities(host):
    """Chromecast / Android TV via pychromecast (volume, mute, play/pause, app)."""
    try:
        import pychromecast  # type: ignore
    except ImportError:
        return (DEFAULT_CAPABILITIES[:], "chromecast",
                "pychromecast not installed — power only")
    caps = {"power", "volume", "mute", "play_pause", "source"}
    note = "chromecast (pychromecast)"
    try:
        import concurrent.futures

        def _query():
            cast = pychromecast.Chromecast(host, timeout=6)
            cast.wait()
            st = cast.status
            if st.volume_level is not None:
                caps.add("volume")
            if st.volume_muted is not None:
                caps.add("mute")
            mc = cast.media_controller
            mc.update_status()
            if mc.status and mc.status.player_is_playing is not None:
                caps.add("play_pause")
            if st.app_name:
                caps.add("source")
            return sorted(caps)

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(_query).result(timeout=9), "chromecast", note
    except Exception:
        return sorted(caps), "chromecast", f"{note} — unreachable, power only"


def tv_capabilities(host, kind):
    """Samsung / LG TV via LAN API where reachable (best effort)."""
    caps = {"power", "volume", "mute", "source"}
    ports = [8002, 8080, 8001] if kind == "Samsung TV" else [30000, 8080, 8001]
    reachable = False
    import socket
    for port in ports:
        s = socket.socket()
        s.settimeout(1.2)
        try:
            s.connect((host, port))
            reachable = True
            break
        except OSError:
            pass
        finally:
            s.close()
    if not reachable:
        return (DEFAULT_CAPABILITIES[:], kind.lower().replace(" ", "_"),
                f"{kind} not reachable on LAN — power only")
    return sorted(caps), kind.lower().replace(" ", "_"), f"{kind} LAN API"


def hue_wiz_capabilities(host, kind):
    """Hue bridge / WiZ bulb via LAN API (best effort)."""
    caps = {"power", "brightness", "color", "color_temp"}
    import json
    import urllib.request
    import urllib.error

    try:
        if "hue" in kind.lower():
            # Bridge API requires a registered username; a bare /api probe is 401.
            req = urllib.request.Request(f"http://{host}/api/", method="GET")
            with urllib.request.urlopen(req, timeout=3) as r:
                if r.status == 401:
                    return (DEFAULT_CAPABILITIES[:], "hue_wiz",
                            "Hue bridge not registered — power only")
                return sorted(caps), "hue_wiz", "Hue bridge API"
        else:  # WiZ
            data = json.dumps({"method": "getPilot", "params": {}}).encode()
            req = urllib.request.Request(f"http://{host}/", data=data,
                                         headers={"Content-Type": "application/json"},
                                         method="POST")
            with urllib.request.urlopen(req, timeout=3) as r:
                body = json.loads(r.read().decode() or "{}")
                if body.get("method") == "getPilot":
                    return sorted(caps), "wiz", "WiZ pilot API"
    except Exception:
        pass
    return (DEFAULT_CAPABILITIES[:], "hue_wiz",
            f"{kind} not readable — power only")


def ha_capabilities(global_cfg, entity):
    """Home Assistant: read entity supported_features from /api/states."""
    if not entity:
        return (DEFAULT_CAPABILITIES[:], "home_assistant",
                "No entity selected — power only")
    import urllib.request
    import urllib.error

    ha = global_cfg.get("ha", {}) if isinstance(global_cfg, dict) else {}
    url = ha.get("url", "http://homeassistant.local:8123")
    token_env = ha.get("token_env", "HA_TOKEN")
    import os
    token = os.getenv(token_env, "")
    try:
        req = urllib.request.Request(f"{url}/api/states/{entity}", method="GET")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(req, timeout=4) as r:
            if r.status != 200:
                return (DEFAULT_CAPABILITIES[:], "home_assistant",
                        "Home Assistant error — power only")
            data = __import__("json").loads(r.read().decode() or "{}")
    except Exception:
        return (DEFAULT_CAPABILITIES[:], "home_assistant",
                "Home Assistant unreadable — power only")

    domain = entity.split(".", 1)[0] if "." in entity else ""
    attrs = data.get("attributes", {}) if isinstance(data, dict) else {}
    features = attrs.get("supported_features", 0)
    caps = {"power"}
    if domain == "light":
        if features & HA_LIGHT_BRIGHTNESS:
            caps.add("brightness")
        if features & HA_LIGHT_COLOR:
            caps.add("color")
        if features & HA_LIGHT_COLOR_TEMP:
            caps.add("color_temp")
    elif domain == "media_player":
        if features & HA_MEDIA_VOLUME_SET:
            caps.add("volume")
        if features & HA_MEDIA_VOLUME_MUTE:
            caps.add("mute")
        if features & HA_MEDIA_PLAY:
            caps.add("play_pause")
        if features & HA_MEDIA_PREVIOUS:
            caps.add("prev")
        if features & HA_MEDIA_NEXT:
            caps.add("next")
        src_list = attrs.get("source_list") or attrs.get("sources")
        if src_list:
            caps.add("source")
    elif domain in ("fan", "switch", "cover", "vacuum"):
        caps = {"power"}
    if len(caps) == 1:
        return (DEFAULT_CAPABILITIES[:], "home_assistant",
                "Entity reports no controllable features — power only")
    return sorted(caps), "home_assistant", f"HA entity {entity}"


def discover_capabilities(device_cfg, global_cfg, cloud=None):
    """Discover capabilities for one device.

    Returns (capabilities, source, note, cap_map): capabilities is a list that
    always defaults to ["power"] when nothing readable is found.
    """
    if not isinstance(device_cfg, dict):
        return DEFAULT_CAPABILITIES[:], "", "Invalid device config — power only", {}
    backend = device_cfg.get("backend", "ha")
    host = device_cfg.get("ip") or device_cfg.get("host") or device_cfg.get("id", "")

    if backend == "tuya_cloud":
        caps, source, note_or_map = tuya_cloud_capabilities(cloud, device_cfg.get("id", ""))
        cap_map = note_or_map if isinstance(note_or_map, dict) else {}
        note = "" if isinstance(note_or_map, dict) else note_or_map
        return caps, source, note, cap_map

    if backend == "tuya":
        caps, source, note = tuya_lan_capabilities()
        return caps, source, note, {}

    kind = (device_cfg.get("type") or "").strip()
    if backend == "http" and host:
        if "chromecast" in kind.lower() or "google" in kind.lower():
            caps, source, note = chromecast_capabilities(host)
        elif kind in ("Samsung TV", "LG TV"):
            caps, source, note = tv_capabilities(host, kind)
        elif "hue" in kind.lower() or "philips" in kind.lower() or "wiz" in kind.lower():
            caps, source, note = hue_wiz_capabilities(host, kind)
        else:
            caps, source, note = DEFAULT_CAPABILITIES[:], "http", "HTTP device — power only"
        return caps, source, note, {}

    if backend == "ha":
        caps, source, note = ha_capabilities(global_cfg, device_cfg.get("entity", ""))
        return caps, source, note, {}

    return DEFAULT_CAPABILITIES[:], backend, f"{backend} device — power only", {}


def apply_capabilities(cfg, cloud=None):
    """Discover + cache capabilities for every device missing them. Mutates cfg."""
    devices = cfg.get("devices", {}) or {}
    for name, d in devices.items():
        if not isinstance(d, dict):
            continue
        if d.get("capabilities"):
            continue
        caps, source, note, cap_map = discover_capabilities(d, cfg, cloud)
        d["capabilities"] = caps
        if cap_map:
            d["cap_map"] = cap_map
        d.setdefault("cap_note", note or f"Capabilities read via {source}.")
    return cfg
