"""LAN auto-discovery for smart devices.

Functions are pure/network-separated so they can be unit tested with mocked
sockets. Supported discovery methods:

* Tuya LAN scan      -> tinytuya.deviceScan (via `scan_tuya`)
* SSDP / UPnP        -> M-SEARCH multicast, matches Hue/WiZ/Chromecast/Android TV/Samsung/LG
* Home Assistant     -> probe http://homeassistant.local:8123

Each discovered device is returned as a dict:
    {"name": str, "type": str, "backend": "ha"|"tuya"|"http",
     "host": str|None, "details": {...}}
"""
import json
import socket
import threading
import time


SSDP_MX = 2
SSDP_ST = "ssdp:all"
SSDP_ADDR = "239.255.255.250"
SSDP_PORT = 1900
SSDP_MSG = (
    "M-SEARCH * HTTP/1.1\r\n"
    "HOST: {addr}:{port}\r\n"
    "MAN: \"ssdp:discover\"\r\n"
    "MX: {mx}\r\n"
    "ST: {st}\r\n"
    "\r\n"
)


def _ssdp_discover(timeout=SSDP_MX, retries=1):
    """Send an SSDP M-SEARCH and collect responses. Returns raw response strings."""
    found = []
    msg = SSDP_MSG.format(addr=SSDP_ADDR, port=SSDP_PORT, mx=timeout, st=SSDP_ST)

    for _ in range(retries):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.settimeout(timeout + 1)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            sock.sendto(msg.encode(), (SSDP_ADDR, SSDP_PORT))
            deadline = time.time() + timeout + 1
            while time.time() < deadline:
                try:
                    data, _ = sock.recvfrom(4096)
                    found.append(data.decode("utf-8", errors="replace"))
                except socket.timeout:
                    break
        except OSError:
            pass
        finally:
            if sock:
                try:
                    sock.close()
                except OSError:
                    pass
    return found


def _parse_ssdp_location(resp):
    for line in resp.split("\r\n"):
        if line.lower().startswith("location:"):
            return line.split(":", 1)[1].strip()
    return None


def _ssdp_device_type(resp):
    for line in resp.split("\r\n"):
        low = line.lower()
        if low.startswith("st:") or low.startswith("usn:"):
            val = line.split(":", 1)[1].strip()
            return val
    return ""


def _guess_type_from_ssdp(resp):
    blob = resp.lower()
    if "hue" in blob or "philips" in blob:
        return "Philips Hue"
    if "wiz" in blob:
        return "WiZ"
    if "chromecast" in blob or "google" in blob:
        return "Chromecast / Android TV"
    if "samsung" in blob:
        return "Samsung TV"
    if "lg" in blob or "webos" in blob:
        return "LG TV"
    if "homeassistant" in blob or "hass.io" in blob:
        return "Home Assistant"
    return "Smart device"


# Capability guesses by discovered device type.  Pure guesses from the type
# string; real capabilities are read from the device after adding via
# /api/capabilities and cached in config.json.
CAP_GUESSES = {
    "Philips Hue": (["power", "brightness", "color", "color_temp"],
                    "Hue bulb — capabilities guessed from type"),
    "WiZ": (["power", "brightness", "color", "color_temp"],
            "WiZ bulb — capabilities guessed from type"),
    "Chromecast / Android TV": (["power", "volume", "mute", "play_pause", "source"],
                                "Chromecast / Android TV — capabilities guessed from type"),
    "Samsung TV": (["power", "volume", "mute", "source"],
                   "Samsung TV — capabilities guessed from type"),
    "LG TV": (["power", "volume", "mute", "source"],
              "LG TV — capabilities guessed from type"),
    "Home Assistant": (["power"],
                       "Home Assistant — select an entity in device settings to read features"),
    "Tuya device": (["power"],
                    "Tuya LAN device — capabilities need Tuya cloud login"),
}


def _cap_guess(friendly):
    return CAP_GUESSES.get(friendly, (["power"], "Capabilities unknown — power only"))


def _ssdp_headers(resp):
    """Parse an SSDP response into a dict of lowercased header -> value."""
    headers = {}
    for line in resp.split("\r\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return headers


def _ssdp_device_info(resp):
    """Best-effort model/manufacturer/mac hints from an SSDP response."""
    h = _ssdp_headers(resp)
    info = {}
    for k in ("manufacturer", "manufacturerurl", "modelname", "modelnumber",
              "modelurl", "serialnumber", "udn", "deviceid"):
        if h.get(k):
            info[k] = h[k]
    # Location may carry an IP; host already extracted by caller.
    return info


def scan_ssdp(timeout=SSDP_MX, retries=1):
    """SSDP discovery. Returns a list of device dicts."""
    devices = []
    seen = set()
    for resp in _ssdp_discover(timeout=timeout, retries=retries):
        location = _parse_ssdp_location(resp)
        if not location:
            continue
        host = location.split("//", 1)[-1].split(":")[0].split("/")[0]
        if host in seen:
            continue
        seen.add(host)
        friendly = _guess_type_from_ssdp(resp)
        caps, note = _cap_guess(friendly)
        info = _ssdp_device_info(resp)
        backend = "http"
        kind_key = friendly
        if friendly == "WiZ":
            backend = "wiz"
        elif friendly == "Chromecast / Android TV":
            backend = "chromecast"
        elif friendly == "Samsung TV":
            backend = "samsungtv"
        elif friendly == "LG TV":
            backend = "lgtv"
        devices.append(
            {
                "name": friendly or host,
                "type": friendly or "Smart device",
                "backend": backend,
                "host": host,
                "location": location,
                "capabilities": caps,
                "cap_note": note,
                "details": {"source": "ssdp", "location": location, **info},
            }
        )
    return devices


def scan_tuya():
    """Tuya LAN scan. Requires tinytuya. Returns list of device dicts."""
    try:
        import tinytuya
    except ImportError:
        return []
    try:
        results = tinytuya.deviceScan(verbose=False)
    except Exception:
        return []
    devices = []
    for dev_id, info in (results or {}).items():
        ip = info.get("ip") if isinstance(info, dict) else None
        version = info.get("version") if isinstance(info, dict) else None
        name = f"Tuya Device ({ip.split('.')[-1]})" if ip else dev_id
        caps, note = _cap_guess("Tuya device")
        details = {
            "source": "tuya", "ip": ip, "version": version,
            "gwId": info.get("gwId") if isinstance(info, dict) else None,
            "productKey": info.get("productKey") if isinstance(info, dict) else None,
            "mac": info.get("mac") if isinstance(info, dict) else None,
            "encrypt": info.get("encrypt") if isinstance(info, dict) else None,
            "token": info.get("token") if isinstance(info, dict) else None,
            "ability": info.get("ability") if isinstance(info, dict) else None,
        }
        d = {
            "name": name,
            "type": "Tuya device",
            "backend": "tuya",
            "host": ip,
            "dev_id": dev_id,
            "ip": ip,
            "version": version,
            "capabilities": caps,
            "cap_note": note,
            "details": details,
        }
        # Carry the scanned fields through so the UI / add-flow can pre-fill them.
        if isinstance(info, dict):
            d["key"] = info.get("key", "") or ""
        devices.append(d)
    return devices


def tuya_device_settings(info):
    """Read a Tuya device's exposed datapoints ("dev settings") via LAN.

    Requires the local key; returns the dps dict or None when the key is
    missing / the device is encrypted and cannot be polled.  This is how you
    see what a bulb/TV actually exposes without cloud login.
    """
    if not isinstance(info, dict):
        return None
    key = info.get("key") or ""
    ip = info.get("ip") or info.get("host")
    dev_id = info.get("dev_id") or info.get("gwId") or info.get("id")
    version = float(info.get("version", 3.4))
    if not (ip and dev_id and key):
        return None
    try:
        import tinytuya
        d = tinytuya.Device(dev_id, ip, key, version=version)
        d.socketTimeout = 4
        st = d.status()
        if isinstance(st, dict) and "dps" in st:
            return st["dps"]
    except Exception:
        pass
    return None


def probe_home_assistant(url="http://homeassistant.local:8123", timeout=2):
    """Probe a Home Assistant instance. Returns a device dict or None."""
    import urllib.request
    import urllib.error

    try:
        req = urllib.request.Request(url + "/api/", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status == 200:
                return {
                    "name": "Home Assistant",
                    "type": "Home Assistant",
                    "backend": "ha",
                    "host": url.replace("http://", "").replace("https://", "").split(":")[0],
                    "url": url,
                    "capabilities": ["power"],
                    "cap_note": "Home Assistant — select an entity in device settings to read features",
                    "details": {"source": "ha-probe", "url": url},
                }
    except (urllib.error.URLError, OSError, ValueError):
        pass
    except Exception:
        pass
    return None


def discover_all(timeout=SSDP_MX, retries=1, scan_hass=True):
    """Run every discovery source and merge results."""
    devices = []
    devices.extend(scan_ssdp(timeout=timeout, retries=retries))
    devices.extend(scan_tuya())
    if scan_hass:
        ha = probe_home_assistant()
        if ha:
            devices.append(ha)
    return devices
