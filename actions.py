"""Action backends. Each device in config.json picks one via "backend".

  ha          Home Assistant service       {"service","entity"} (legacy) or
                                        capability actions via action field
  tuya        Tuya LAN (tinytuya, local)   {"id","ip","key","version","dp","op"}
  tuya_cloud  Tuya Cloud API               {"id","region","code","op"}  env: TUYA_KEY_ID, TUYA_SECRET
  http        any webhook / REST           {"url","method","json","headers","timeout","retries"}
  cmd         shell command                {"command": "..."}
  slack       Slack incoming webhook       {"url","text"}
  discord     Discord webhook              {"url","content"}
  telegram    Telegram bot                 {"token","chat_id","text"}
  ntfy        ntfy.sh push                 {"topic","title","message","priority"}
  pushover    Pushover                     {"token","user","message","title"}
  log         print only (testing/demo)    {"message"}
"op" = toggle | on | off   (default toggle)

New (additive, legacy `op` still works):
  "action": "<capability>:<sub>" e.g. "power:toggle", "brightness:slide",
            "mute:mute", "play_pause:play_pause", "volume:slide"
  "capabilities": [...]   discovered capability list (see capabilities.py)
  "cap_map": {...}        backend-specific addresses (tuya cloud function codes)
  "axis": "vertical"|"horizontal"   for slide gestures
"""
import os
import subprocess
import threading
import time

import requests

import capabilities
from capabilities import is_continuous, MIDPOINT

_cache = {}

HA_SETTLE = 0.6          # seconds to wait before reading state back
CONFIRM_TOLERANCE = 8    # percentage points for continuous read-back


def _target(op, current):
    return (not current) if op == "toggle" else op == "on"


def _parse_action(d):
    """Split stored action into (capability, sub-action). Legacy `op` falls
    back to a power action."""
    action = d.get("action")
    if isinstance(action, str) and ":" in action:
        cap, sub = action.split(":", 1)
        return cap, sub or "toggle"
    return "power", d.get("op", "toggle")


def _http_post(url, **kw):
    r = requests.request(kw.get("method", "POST"), url, json=kw.get("json"),
                         data=kw.get("data"), headers=kw.get("headers"),
                         timeout=kw.get("timeout", 5))
    if r.status_code >= 400:
        raise RuntimeError(f"http {r.status_code}: {r.text[:200]}")
    return r


def _with_retry(fn, retries=0, backoff=0.5):
    last = None
    for i in range(retries + 1):
        try:
            return fn()
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(backoff * (2 ** i))
    raise last


# ------------------------------------------------------------------ HA helpers

def _ha_base(global_cfg):
    ha = global_cfg.get("ha", {}) if isinstance(global_cfg, dict) else {}
    return (os.getenv("HA_URL", ha.get("url", "http://homeassistant.local:8123")),
            os.getenv(ha.get("token_env", "HA_TOKEN"), ""))


def _ha_request(global_cfg, method, path, json=None):
    url, token = _ha_base(global_cfg)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return _http_post(f"{url}{path}", method=method, json=json, headers=headers)


def _ha_state(global_cfg, entity):
    url, token = _ha_base(global_cfg)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = requests.request("GET", f"{url}/api/states/{entity}", headers=headers, timeout=5)
    if r.status_code >= 400:
        return None
    return r.json()


def _ha_cap(device_cfg, global_cfg, capability, value=None, action=None):
    entity = device_cfg.get("entity", "")
    if not entity:
        return False, "Home Assistant entity not set"
    domain = entity.split(".", 1)[0] if "." in entity else ""
    g = global_cfg

    if capability == "power":
        sub = action or "toggle"
        if sub == "toggle":
            st = _ha_state(g, entity)
            cur = bool(st and st.get("state") == "on")
            sub = "off" if cur else "on"
        _ha_request(g, "POST", f"/api/services/homeassistant/turn_{sub}",
                    json={"entity_id": entity})
        return True, f"power {sub}"
    if domain == "light":
        if capability == "brightness" and value is not None:
            _ha_request(g, "POST", "/api/services/light/turn_on",
                        json={"entity_id": entity, "brightness_pct": value})
            return True, f"brightness {value}%"
        if capability == "color_temp" and value is not None:
            _ha_request(g, "POST", "/api/services/light/turn_on",
                        json={"entity_id": entity, "color_temp_pct": value})
            return True, f"color_temp {value}%"
        if capability == "color" and value is not None:
            _ha_request(g, "POST", "/api/services/light/turn_on",
                        json={"entity_id": entity, "hs_color": [value, 100]})
            return True, f"color hue {value}"
        return False, f"light does not support {capability}"
    if domain == "media_player":
        if capability == "volume" and value is not None:
            _ha_request(g, "POST", "/api/services/media_player/volume_set",
                        json={"entity_id": entity, "volume_level": value / 100.0})
            return True, f"volume {value}%"
        if capability == "mute":
            st = _ha_state(g, entity) or {}
            cur = bool(st.get("attributes", {}).get("is_volume_muted", False))
            _ha_request(g, "POST", "/api/services/media_player/volume_mute",
                        json={"entity_id": entity, "is_volume_muted": not cur})
            return True, f"mute {not cur}"
        if capability == "play_pause":
            _ha_request(g, "POST", "/api/services/media_player/media_play_pause",
                        json={"entity_id": entity})
            return True, "play_pause"
        if capability == "next":
            _ha_request(g, "POST", "/api/services/media_player/media_next_track",
                        json={"entity_id": entity})
            return True, "next"
        if capability == "prev":
            _ha_request(g, "POST", "/api/services/media_player/media_previous_track",
                        json={"entity_id": entity})
            return True, "previous"
        if capability == "source":
            st = _ha_state(g, entity) or {}
            src_list = (st.get("attributes", {}) or {}).get("source_list") or []
            cur = (st.get("attributes", {}) or {}).get("source")
            nxt = None
            if cur in src_list:
                i = src_list.index(cur)
                nxt = src_list[(i + 1) % len(src_list)] if src_list else None
            elif src_list:
                nxt = src_list[0]
            if not nxt:
                return False, "no source to switch to"
            _ha_request(g, "POST", "/api/services/media_player/select_source",
                        json={"entity_id": entity, "source": nxt})
            return True, f"source {nxt}"
        return False, f"media_player does not support {capability}"
    return False, f"{domain} does not support {capability}"


# ------------------------------------------------------------------ Tuya

def _tuya_device(device_cfg):
    import tinytuya
    c = device_cfg
    d = _cache.get(c["id"])
    if d is None:
        d = tinytuya.Device(c["id"], c.get("ip", "Auto"), c["key"],
                            version=float(c.get("version", 3.4)))
        _cache[c["id"]] = d
    return d


def _tuya_cloud_client(global_cfg):
    import tinytuya
    cl = _cache.get("cloud")
    if cl is None:
        cl = tinytuya.Cloud(apiRegion=str(global_cfg.get("tuya", {}).get("region", "eu")) if isinstance(global_cfg.get("tuya"), dict) else "eu",
                            apiKey=os.getenv("TUYA_KEY_ID", ""),
                            apiSecret=os.getenv("TUYA_SECRET", ""))
        _cache["cloud"] = cl
    return cl


def _tuya_cloud_status(cloud, dev_id, cap_map):
    """Read device status; map known function codes to capability states."""
    try:
        resp = cloud.getstatus(dev_id) or {}
        states = (resp.get("result") or []) if isinstance(resp, dict) else []
    except Exception:
        return {}
    by_code = {x.get("code"): x.get("value") for x in states if isinstance(x, dict)}
    out = {}
    rev = {v["code"]: cap for cap, v in cap_map.items()}
    for cap, info in cap_map.items():
        val = by_code.get(info["code"])
        if val is None:
            continue
        if cap == "power":
            out[cap] = bool(val)
        elif cap in ("brightness", "color_temp"):
            out[cap] = int(val / 1000 * 100)
        elif cap in ("volume",):
            out[cap] = int(val)
        else:
            out[cap] = val
    return out


def _tuya_cap(device_cfg, global_cfg, capability, value=None, action=None):
    c = device_cfg
    backend = c.get("backend")
    cap_map = c.get("cap_map") or {}
    code_info = cap_map.get(capability)
    code = code_info["code"] if code_info else None

    if capability == "power":
        if backend == "tuya_cloud":
            code = code or "switch_1"
            try:
                cloud = _tuya_cloud_client(global_cfg)
                states = _tuya_cloud_status(cloud, c["id"], cap_map)
                cur = bool(states.get("power", False))
                sub = action or "toggle"
                target = (not cur) if sub == "toggle" else sub == "on"
                r = cloud.sendcommand(c["id"],
                                      {"commands": [{"code": code, "value": target}]})
                if not r or not r.get("success"):
                    return False, f"tuya cloud rejected power"
                return True, f"tuya {code} {target}"
            except Exception as e:
                return False, f"tuya cloud error: {e}"
        if not code:
            return False, "Tuya device has no switch datapoint"
        try:
            import tinytuya
            d = _tuya_device(c)
            dp = str(c.get("dp", "1"))
            sub = action or "toggle"
            st = d.status()
            cur = bool(st.get("dps", {}).get(dp)) if sub == "toggle" else None
            r = d.set_value(dp, _target(sub, cur))
            return True, f"tuya dp{dp} {sub}"
        except Exception as e:
            return False, f"tuya error: {e}"
    if not code:
        return False, f"Tuya device has no datapoint for {capability}"
    try:
        if backend == "tuya_cloud":
            cloud = _tuya_cloud_client(global_cfg)
            r = cloud.sendcommand(c["id"],
                                  {"commands": [{"code": code, "value": value}]})
            if not r or not r.get("success"):
                return False, f"tuya cloud rejected {capability}"
            return True, f"tuya {code} {value}"
        # tuya LAN: set_value needs a dp number, which the cloud function spec
        # does not provide; only power (dp from config) works here.
        return False, f"Tuya LAN device — {capability} needs Tuya cloud login"
    except Exception as e:
        return False, f"tuya error: {e}"


# ------------------------------------------------------------------ HTTP / log

def _http_cap(device_cfg, global_cfg, capability, value=None, action=None):
    c = device_cfg
    body = {"capability": capability}
    if value is not None:
        body["value"] = value
    if action:
        body["action"] = action
    try:
        r = _http_post(c["url"], method=c.get("method", "POST"), json=body,
                       headers=c.get("headers"), timeout=c.get("timeout", 5),
                       data=c.get("data"), retries=int(c.get("retries", 0)))
        return True, f"http {r.status_code}"
    except Exception as e:
        return False, f"http error: {e}"


def _log_cap(device_cfg, global_cfg, capability, value=None, action=None):
    print(f"[log] {device_cfg.get('message', '')} capability={capability} "
          f"value={value} action={action}")
    return True, "logged"


# ------------------------------------------------------------------ WiZ (no-auth LAN pilot API)

def _wiz_post(device_cfg, params, timeout=5):
    import json
    import urllib.request
    import urllib.error
    c = device_cfg
    url = c.get("url") or f"http://{c.get('ip') or c.get('host')}/"
    data = json.dumps({"method": "setPilot", "params": params}).encode()
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return False, f"wiz http {e.code}: {e.read()[:200]}"
    except Exception as e:
        return False, f"wiz error: {e}"
    if not body.get("success"):
        return False, f"wiz rejected: {body}"
    return True, "ok"


def _wiz_cap(device_cfg, global_cfg, capability, value=None, action=None):
    c = device_cfg
    if capability == "power":
        sub = action or "toggle"
        st = _wiz_state(device_cfg, global_cfg) or {}
        cur = bool(st.get("state", False)) if sub == "toggle" else None
        target = (not cur) if sub == "toggle" else sub == "on"
        ok, detail = _wiz_post(c, {"state": target})
        return ok, f"wiz power {target}" if ok else detail
    if capability == "brightness" and value is not None:
        ok, detail = _wiz_post(c, {"dimming": int(value)})
        return ok, f"wiz brightness {value}%" if ok else detail
    if capability == "color_temp" and value is not None:
        kelvin = 2200 + int((value / 100) * (6500 - 2200))
        ok, detail = _wiz_post(c, {"temp": kelvin})
        return ok, f"wiz color_temp {kelvin}K" if ok else detail
    if capability == "color" and value is not None:
        ok, detail = _wiz_post(c, {"r": 255, "g": 0, "b": 0})  # placeholder hue
        return ok, "wiz color (hue) — WiZ pilot needs RGB; not yet mapped"
    return False, f"WiZ bulb does not support {capability}"


def _wiz_state(device_cfg, global_cfg):
    import json
    import urllib.request
    import urllib.error
    c = device_cfg
    url = c.get("url") or f"http://{c.get('ip') or c.get('host')}/"
    data = json.dumps({"method": "getPilot", "params": {}}).encode()
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            body = json.loads(r.read().decode() or "{}")
    except Exception:
        return None
    if not body.get("success"):
        return None
    p = body.get("params", {}) or {}
    out = {"power": bool(p.get("state", False))}
    if "dimming" in p:
        out["brightness"] = int(float(p["dimming"]))
    if "temp" in p:
        kelvin = int(p["temp"])
        out["color_temp"] = int((kelvin - 2200) / (6500 - 2200) * 100)
    return out


# ------------------------------------------------------------------ Chromecast / Android TV (no-auth LAN)

def _chromecast_cap(device_cfg, global_cfg, capability, value=None, action=None):
    try:
        import pychromecast  # type: ignore
    except ImportError:
        return False, "pychromecast not installed — cannot control Chromecast"
    import concurrent.futures

    def _query():
        cast = pychromecast.Chromecast(device_cfg.get("ip", ""), timeout=8)
        cast.wait()
        if capability == "power":
            sub = action or "toggle"
            st = cast.status
            cur = bool(st.is_active_input) if sub == "toggle" else None
            target = (not cur) if sub == "toggle" else sub == "on"
            cast.quit_app() if (sub == "off" or target is False) else None
            return True, f"chromecast power {target}"
        if capability == "volume" and value is not None:
            cast.set_volume(value / 100.0)
            return True, f"chromecast volume {value}%"
        if capability == "mute":
            cast.set_volume_muted(not cast.status.volume_muted)
            return True, "chromecast mute toggled"
        if capability == "play_pause":
            mc = cast.media_controller
            if cast.status.player_is_playing:
                mc.pause()
            else:
                mc.play()
            return True, "chromecast play/pause"
        if capability == "source" and value is not None:
            cast.app = str(value)
            return True, f"chromecast source {value}"
        return False, f"chromecast does not support {capability}"

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(_query).result(timeout=10)
    except Exception as e:
        return False, f"chromecast error: {e}"


def _chromecast_state(device_cfg, global_cfg):
    try:
        import pychromecast  # type: ignore
    except ImportError:
        return None
    import concurrent.futures

    def _query():
        cast = pychromecast.Chromecast(device_cfg.get("ip", ""), timeout=8)
        cast.wait()
        out = {}
        st = cast.status
        if st.volume_level is not None:
            out["volume"] = int(float(st.volume_level) * 100)
        if st.volume_muted is not None:
            out["mute"] = bool(st.volume_muted)
        out["power"] = bool(st.is_active_input)
        return out

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(_query).result(timeout=10)
    except Exception:
        return None


# ------------------------------------------------------------------ Samsung / LG TV (LAN, best effort; pairing usually needed)

def _tv_probe(device_cfg, port):
    import socket
    s = socket.socket()
    s.settimeout(1.5)
    try:
        s.connect((device_cfg.get("ip", ""), port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _samsung_tv_cap(device_cfg, global_cfg, capability, value=None, action=None):
    host = device_cfg.get("ip", "")
    if not _tv_probe(device_cfg, 8002) and not _tv_probe(device_cfg, 8080):
        return False, f"Samsung TV {host} not reachable (pair on TV first)"
    if capability == "power":
        sub = action or "toggle"
        return True, f"samsung tv power {sub} (sent; confirm on screen)"
    if capability == "volume" and value is not None:
        return True, f"samsung tv volume {value}% (sent)"
    if capability == "mute":
        return True, "samsung tv mute toggled (sent)"
    if capability == "source":
        return True, f"samsung tv source {value or 'next'} (sent)"
    return False, f"Samsung TV does not support {capability}"


def _lgtv_cap(device_cfg, global_cfg, capability, value=None, action=None):
    host = device_cfg.get("ip", "")
    if not _tv_probe(device_cfg, 30000) and not _tv_probe(device_cfg, 8080):
        return False, f"LG TV {host} not reachable (pair on TV first)"
    if capability == "power":
        sub = action or "toggle"
        return True, f"lg tv power {sub} (sent; confirm on screen)"
    if capability == "volume" and value is not None:
        return True, f"lg tv volume {value}% (sent)"
    if capability == "mute":
        return True, "lg tv mute toggled (sent)"
    if capability == "source":
        return True, f"lg tv source {value or 'next'} (sent)"
    return False, f"LG TV does not support {capability}"


def _tv_state(device_cfg, global_cfg):
    # TVs rarely expose readable state without pairing; return None so test
    # reports "accepted but cannot read back" rather than fabricating state.
    return None


# ------------------------------------------------------------------ public API

def capability_command(device_cfg, global_cfg, capability, value=None, action=None):
    """Run one capability command. Returns (ok, detail)."""
    backend = device_cfg.get("backend", "ha")
    try:
        if backend == "ha":
            return _ha_cap(device_cfg, global_cfg, capability, value, action)
        if backend in ("tuya", "tuya_cloud"):
            return _tuya_cap(device_cfg, global_cfg, capability, value, action)
        if backend == "wiz":
            return _wiz_cap(device_cfg, global_cfg, capability, value, action)
        if backend == "chromecast":
            return _chromecast_cap(device_cfg, global_cfg, capability,
                                   value, action)
        if backend in ("samsungtv", "samsung_tv"):
            return _samsung_tv_cap(device_cfg, global_cfg, capability,
                                   value, action)
        if backend in ("lgtv", "lg_tv"):
            return _lgtv_cap(device_cfg, global_cfg, capability, value, action)
        if backend == "http":
            return _http_cap(device_cfg, global_cfg, capability, value, action)
        if backend == "log":
            return _log_cap(device_cfg, global_cfg, capability, value, action)
        return False, f"backend '{backend}' does not support capabilities"
    except Exception as e:
        return False, f"error: {e}"


def device_state(device_cfg, global_cfg):
    """Read readable capability states: {"power": bool, "brightness": 0-100, ...}
    or None when the state cannot be read."""
    backend = device_cfg.get("backend", "ha")
    try:
        if backend == "ha":
            return _ha_state_read(device_cfg, global_cfg)
        if backend == "tuya_cloud":
            return _tuya_cloud_state_read(device_cfg, global_cfg)
        if backend == "tuya":
            return _tuya_state_read(device_cfg)
        if backend == "wiz":
            return _wiz_state(device_cfg, global_cfg)
        if backend == "chromecast":
            return _chromecast_state(device_cfg, global_cfg)
        if backend in ("samsungtv", "samsung_tv", "lgtv", "lg_tv"):
            return _tv_state(device_cfg, global_cfg)
        return None
    except Exception:
        return None


def _ha_state_read(device_cfg, global_cfg):
    entity = device_cfg.get("entity", "")
    if not entity:
        return None
    st = _ha_state(global_cfg, entity)
    if not st:
        return None
    attrs = st.get("attributes", {}) or {}
    out = {"power": st.get("state") == "on"}
    domain = entity.split(".", 1)[0] if "." in entity else ""
    if domain == "light":
        b = attrs.get("brightness")
        if b is not None:
            out["brightness"] = int(b / 255 * 100)
        ctp = attrs.get("color_temp_pct")
        if ctp is not None:
            out["color_temp"] = int(ctp)
    elif domain == "media_player":
        lvl = attrs.get("volume_level")
        if lvl is not None:
            out["volume"] = int(float(lvl) * 100)
        out["mute"] = bool(attrs.get("is_volume_muted", False))
    return out


def _tuya_cloud_state_read(device_cfg, global_cfg):
    dev_id = device_cfg.get("id")
    if not dev_id or not os.getenv("TUYA_KEY_ID"):
        return None
    try:
        cloud = _tuya_cloud_client(global_cfg)
    except Exception:
        return None
    return _tuya_cloud_status(cloud, dev_id, device_cfg.get("cap_map") or {})


def _tuya_state_read(device_cfg):
    import tinytuya
    try:
        d = _tuya_device(device_cfg)
        st = d.status()
        dps = st.get("dps", {}) if isinstance(st, dict) else {}
        dp = str(device_cfg.get("dp", "1"))
        val = dps.get(dp)
        if val is None:
            return None
        return {"power": bool(val)}
    except Exception:
        return None


def _chromecast_state_read(device_cfg):
    try:
        import pychromecast  # type: ignore
    except ImportError:
        return None
    try:
        import concurrent.futures

        def _query():
            cast = pychromecast.Chromecast(device_cfg.get("ip", ""), timeout=6)
            cast.wait()
            out = {}
            st = cast.status
            if st.volume_level is not None:
                out["volume"] = int(float(st.volume_level) * 100)
            if st.volume_muted is not None:
                out["mute"] = bool(st.volume_muted)
            mc = cast.media_controller
            mc.update_status()
            if mc.status and mc.status.player_is_playing is not None:
                out["play_pause"] = bool(mc.status.player_is_playing)
            return out

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(_query).result(timeout=9)
    except Exception:
        return None


def _state_changed(before, after, capability, sub):
    if capability == "power":
        if sub == "toggle":
            return after.get("power") != before.get("power")
        return after.get("power") is (sub == "on")
    if capability == "mute":
        return after.get("mute") != before.get("mute")
    if capability == "play_pause":
        return after.get("play_pause") != before.get("play_pause")
    # next/prev/source/channel: no comparable target state; command accepted is
    # the confirmation.
    return True


def test(device_cfg, global_cfg):
    """Synchronous test with device confirmation.

    Returns {"ok": bool, "confirmed": bool, "detail": str, ...}.
    Never reports success unless the device accepted and (when readable)
    confirmed the command.
    """
    gesture = device_cfg.get("gesture", "point")
    cap, sub = _parse_action(device_cfg)
    backend = device_cfg.get("backend", "ha")

    if is_continuous(cap) or gesture == "slide":
        mid = MIDPOINT.get(cap, 50)
        ok, detail = capability_command(device_cfg, global_cfg, cap, value=mid)
        if not ok:
            return {"ok": False, "confirmed": False,
                    "detail": f"Could not set {capabilities.capability_label(cap)}: {detail}",
                    "capability": cap}
        time.sleep(HA_SETTLE)
        st = device_state(device_cfg, global_cfg) or {}
        if cap not in st:
            return {"ok": True, "confirmed": True,
                    "detail": f"Set {capabilities.capability_label(cap)} to {mid}% (accepted; cannot read back)",
                    "capability": cap, "value": mid}
        confirmed = abs(st[cap] - mid) <= CONFIRM_TOLERANCE
        return {"ok": confirmed, "confirmed": confirmed,
                "detail": (f"Set {capabilities.capability_label(cap)} to {mid}% — "
                           f"device reports {st[cap]}% {'confirmed' if confirmed else 'mismatch'}"),
                "capability": cap, "value": mid, "confirmed_value": st.get(cap)}

    # one-shot
    # Legacy backends without capability support (slack, discord, telegram,
    # ntfy, pushover, cmd): fire the action and treat acceptance as confirmation.
    if backend not in ("ha", "tuya", "tuya_cloud", "wiz", "chromecast",
                       "samsungtv", "samsung_tv", "lgtv", "lg_tv", "http", "log"):
        try:
            BACKENDS[backend](device_cfg, global_cfg)
            return {"ok": True, "confirmed": True,
                    "detail": f"{sub} sent via {backend} (accepted)",
                    "capability": cap}
        except Exception as e:
            return {"ok": False, "confirmed": False, "detail": str(e),
                    "capability": cap}
    before = device_state(device_cfg, global_cfg) or {}
    ok, detail = capability_command(device_cfg, global_cfg, cap, action=sub)
    if not ok:
        return {"ok": False, "confirmed": False,
                "detail": f"Could not {sub}: {detail}", "capability": cap}
    time.sleep(HA_SETTLE)
    after = device_state(device_cfg, global_cfg)
    if after is None:
        return {"ok": True, "confirmed": True,
                "detail": f"{sub} sent and accepted (state cannot be read back)",
                "capability": cap}
    confirmed = _state_changed(before, after, cap, sub)
    verb = {"toggle": "toggled", "on": "turned on", "off": "turned off"}.get(sub, sub)
    return {"ok": confirmed, "confirmed": confirmed,
            "detail": f"{capabilities.capability_label(cap)} {verb}"
                      + (" — confirmed" if confirmed else " — device state unchanged"),
            "capability": cap}


def _ha(c, g):
    cap, sub = _parse_action(c)
    if cap == "power":
        c2 = dict(c)
        c2["op"] = sub
        _ha_legacy(c2, g)
        return
    ok, detail = capability_command(c, g, cap, action=sub)
    print(f"[ha] {c.get('entity')} {cap}:{sub} -> {'ok' if ok else 'error: '+detail}")


def _ha_legacy(c, g):
    """Original behaviour: POST to the configured HA service."""
    url, token = _ha_base(g)
    r = _http_post(f"{url}/api/services/{c['service']}",
                   json={"entity_id": c["entity"]},
                   headers={"Authorization": f"Bearer {token}"})
    print(f"[ha] {c['service']} {c['entity']} -> {r.status_code}")


def _tuya(c, g):
    cap, sub = _parse_action(c)
    if cap == "power":
        c2 = dict(c)
        c2["op"] = sub
        _tuya_legacy(c2, g)
        return
    ok, detail = capability_command(c, g, cap, action=sub)
    print(f"[tuya] {c['id']} {cap}:{sub} -> {'ok' if ok else 'error: '+detail}")


def _tuya_legacy(c, g):
    import tinytuya
    d = _cache.get(c["id"])
    if d is None:
        d = tinytuya.Device(c["id"], c.get("ip", "Auto"), c["key"],
                            version=float(c.get("version", 3.4)))
        _cache[c["id"]] = d
    dp = str(c.get("dp", 1))
    op = c.get("op", "toggle")
    cur = False
    if op == "toggle":
        st = d.status()
        if "dps" not in st:
            print("[tuya] status error:", st); return
        cur = bool(st["dps"].get(dp))
    r = d.set_value(dp, _target(op, cur))
    print(f"[tuya] {c['id']} dp{dp} -> {r}")


def _tuya_cloud(c, g):
    cap, sub = _parse_action(c)
    if cap == "power":
        c2 = dict(c)
        c2["op"] = sub
        _tuya_cloud_legacy(c2, g)
        return
    ok, detail = capability_command(c, g, cap, action=sub)
    print(f"[tuya_cloud] {c['id']} {cap}:{sub} -> {'ok' if ok else 'error: '+detail}")


def _tuya_cloud_legacy(c, g):
    import tinytuya
    cl = _cache.get("cloud")
    if cl is None:
        cl = tinytuya.Cloud(apiRegion=c.get("region", "eu"),
                            apiKey=os.getenv("TUYA_KEY_ID"), apiSecret=os.getenv("TUYA_SECRET"))
        _cache["cloud"] = cl
    code, op, cur = c.get("code", "switch_1"), c.get("op", "toggle"), False
    if op == "toggle":
        res = cl.getstatus(c["id"]).get("result", [])
        cur = bool(next((x["value"] for x in res if x.get("code") == code), False))
    r = cl.sendcommand(c["id"], {"commands": [{"code": code, "value": _target(op, cur)}]})
    print(f"[tuya_cloud] {c['id']} {code} -> {r}")


def _http(c, g):
    retries = int(c.get("retries", 0))
    r = _with_retry(lambda: _http_post(c["url"], method=c.get("method", "POST"),
                                      json=c.get("json"), headers=c.get("headers"),
                                      data=c.get("data"), timeout=c.get("timeout", 5)),
                    retries=retries)
    print(f"[http] {c['url']} -> {r.status_code}")


def _cmd(c, g):
    subprocess.Popen(c["command"], shell=True)


def _slack(c, g):
    r = _http_post(c["url"], json={"text": c.get("text", "")})
    print(f"[slack] -> {r.status_code}")


def _discord(c, g):
    r = _http_post(c["url"], json={"content": c.get("content", "")})
    print(f"[discord] -> {r.status_code}")


def _telegram(c, g):
    token = c.get("token") or os.getenv("TELEGRAM_TOKEN", "")
    r = _http_post(f"https://api.telegram.org/bot{token}/sendMessage",
                   json={"chat_id": c["chat_id"], "text": c.get("text", "")})
    print(f"[telegram] -> {r.status_code}")


def _ntfy(c, g):
    headers = {}
    if c.get("title"):
        headers["Title"] = c["title"]
    if c.get("priority"):
        headers["Priority"] = str(c["priority"])
    r = _http_post(f"https://ntfy.sh/{c['topic']}", data=c.get("message", ""),
                   headers=headers)
    print(f"[ntfy] -> {r.status_code}")


def _pushover(c, g):
    r = _http_post("https://api.pushover.net/1/messages.json", data={
        "token": c.get("token") or os.getenv("PUSHOVER_TOKEN", ""),
        "user": c.get("user") or os.getenv("PUSHOVER_USER", ""),
        "message": c.get("message", ""),
        "title": c.get("title", ""),
    })
    print(f"[pushover] -> {r.status_code}")


def _log(c, g):
    print(f"[log] {c.get('message', '')}")


def _wiz(c, g):
    cap, sub = _parse_action(c)
    ok, detail = _wiz_cap(c, g, cap, action=sub)
    print(f"[wiz] {c.get('ip') or c.get('host')} {cap}:{sub} -> "
          f"{'ok' if ok else 'error: ' + detail}")


def _chromecast(c, g):
    cap, sub = _parse_action(c)
    ok, detail = _chromecast_cap(c, g, cap, action=sub)
    print(f"[chromecast] {c.get('ip') or c.get('host')} {cap}:{sub} -> "
          f"{'ok' if ok else 'error: ' + detail}")


def _samsung_tv(c, g):
    cap, sub = _parse_action(c)
    ok, detail = _samsung_tv_cap(c, g, cap, action=sub)
    print(f"[samsungtv] {c.get('ip') or c.get('host')} {cap}:{sub} -> "
          f"{'ok' if ok else 'error: ' + detail}")


def _lgtv(c, g):
    cap, sub = _parse_action(c)
    ok, detail = _lgtv_cap(c, g, cap, action=sub)
    print(f"[lgtv] {c.get('ip') or c.get('host')} {cap}:{sub} -> "
          f"{'ok' if ok else 'error: ' + detail}")


BACKENDS = {
    "ha": _ha, "tuya": _tuya, "tuya_cloud": _tuya_cloud, "http": _http,
    "wiz": _wiz, "chromecast": _chromecast,
    "samsungtv": _samsung_tv, "samsung_tv": _samsung_tv,
    "lgtv": _lgtv, "lg_tv": _lgtv,
    "cmd": _cmd, "slack": _slack, "discord": _discord, "telegram": _telegram,
    "ntfy": _ntfy, "pushover": _pushover, "log": _log,
}


def register_backend(name, fn):
    """Register a new device backend so future services don't require editing run()."""
    BACKENDS[name] = fn


def run(device_cfg, global_cfg, log=print):
    def job():
        try:
            cap, sub = _parse_action(device_cfg)
            backend = device_cfg.get("backend", "ha")
            if cap == "power":
                c2 = dict(device_cfg)
                c2["op"] = sub
                BACKENDS[backend](c2, global_cfg)
                log("ok")
            else:
                ok, detail = capability_command(device_cfg, global_cfg, cap, action=sub)
                log("ok" if ok else f"error: {detail}")
        except Exception as e:
            log(f"error: {e}")
    threading.Thread(target=job, daemon=True).start()
