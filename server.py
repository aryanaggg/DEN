"""Web UI + API.   python server.py [--host 127.0.0.1] [--port 9000]"""
import argparse
import time
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from discovery import discover_all, tuya_device_settings
from engine import Engine

import capabilities
import actions

eng = Engine()
app = FastAPI(title="Gesture Home")

# Tuya cloud session (one-time login).  Holds the Cloud client and the cached
# device list so discovered LAN devices can be matched to real names/keys.
tuya_cloud = None
tuya_cloud_devices = []


@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "index.html")


def mjpeg():
    last = None
    while True:
        j = eng.jpeg
        if j is not None and j is not last:
            last = j
            yield b"--f\r\nContent-Type: image/jpeg\r\n\r\n" + j + b"\r\n"
        time.sleep(0.03)


@app.get("/stream")
def stream():
    return StreamingResponse(mjpeg(), media_type="multipart/x-mixed-replace; boundary=f")


@app.get("/api/config")
def get_config():
    return eng.cfg.data


@app.put("/api/config")
def put_config(cfg: dict = Body(...)):
    try:
        eng.cfg._normalize(cfg)
    except Exception:
        raise HTTPException(400, "config needs 'camera', 'tuning', and 'devices'")
    if not isinstance(cfg.get("devices"), dict) or not isinstance(cfg.get("camera"), dict):
        raise HTTPException(400, "config needs 'camera' and 'devices'")
    eng.save(cfg)
    return {"ok": True}


@app.post("/api/test/{name}")
def test(name: str):
    d = eng.cfg.devices().get(name)
    if not d:
        raise HTTPException(404, "no such device")
    result = actions.test(d, eng.cfg.data)
    eng._say(name, "ok" if result["ok"] else f"error: {result['detail']}")
    return result


@app.get("/api/capabilities/{name}")
@app.post("/api/capabilities/{name}")
def capabilities_for(name: str):
    """Read (or re-read) a device's capabilities and cache them in config.json."""
    d = eng.cfg.devices().get(name)
    if not d:
        raise HTTPException(404, "no such device")
    caps, source, note, cap_map = capabilities.discover_capabilities(d, eng.cfg.data, tuya_cloud)
    d["capabilities"] = caps
    if cap_map:
        d["cap_map"] = cap_map
    d.setdefault("cap_note", note or f"Capabilities read via {source}.")
    eng.cfg.save()
    return {"capabilities": caps, "source": source, "note": note, "cap_map": cap_map}


@app.get("/api/device/info/{name}")
@app.post("/api/device/info/{name}")
def device_info(name: str):
    """Return a device's "dev settings": config fields, discovered details
    (mac, model, firmware, productKey, gwId, encrypt), exposed Tuya datapoints
    (dps) when the local key is available, and the current readable state."""
    d = eng.cfg.devices().get(name)
    if not d:
        raise HTTPException(404, "no such device")
    info = {}
    info.update({k: v for k, v in d.items() if k not in ("details",)})
    info["details"] = dict(d.get("details") or {})
    # Tuya exposed datapoints (the bulb's real settings), key required.
    if d.get("backend") == "tuya":
        dps = tuya_device_settings(d)
        info["dps"] = dps
        info["dps_note"] = ("Exposed datapoints read via Tuya LAN." if dps is not None
                            else "Cannot read datapoints — local key missing (device is encrypted). "
                               "Enter the key in device settings or log in to Tuya Cloud once.")
    # Current readable capability state.
    try:
        st = actions.device_state(d, eng.cfg.data)
    except Exception:
        st = None
    info["state"] = st
    return info


@app.get("/api/discover")
def discover():
    devices = discover_all(timeout=2, retries=1)
    # Match LAN-discovered Tuya devices to cloud records for real names/keys.
    by_id = {d.get("id"): d for d in tuya_cloud_devices}
    for d in devices:
        if d.get("backend") == "tuya":
            dev_id = d.get("dev_id") or d.get("ip")
            cloud = by_id.get(dev_id)
            d["key"] = cloud.get("key", "") if cloud else ""
            if cloud:
                d["name"] = cloud.get("name") or d["name"]
                d["ip"] = cloud.get("ip") or d.get("ip")
                d["version"] = cloud.get("version") or d.get("version")
                d["matched"] = True
            else:
                d["matched"] = False
    return {"devices": devices}


@app.get("/api/tuya/devices")
def tuya_devices():
    return {"devices": tuya_cloud_devices}


@app.post("/api/tuya/login")
def tuya_login(body: dict = Body(...)):
    global tuya_cloud, tuya_cloud_devices
    region = body.get("region")
    key_id = body.get("key_id")
    secret = body.get("secret")
    if not (region and key_id and secret):
        raise HTTPException(400, "region, key_id and secret are required")
    try:
        import tinytuya
        cloud = tinytuya.Cloud(apiRegion=region, apiKey=key_id, apiSecret=secret)
        cloud_devices = cloud.getdevices() or []
        if isinstance(cloud_devices, dict) and "error" in cloud_devices:
            raise RuntimeError(cloud_devices.get("error",{}).get("msg","Tuya cloud error"))
        if not isinstance(cloud_devices, list):
            raise RuntimeError("Unexpected response from Tuya cloud")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, "Tuya login failed: " + str(e))
    tuya_cloud = cloud
    tuya_cloud_devices = cloud_devices
    return {"ok": True, "devices": cloud_devices}


@app.get("/api/status")
def status():
    return {"fps": round(eng.fps, 1), "size": eng.size, "aimed": eng.aimed,
            "connected": time.time() - eng.last_frame < 3, "log": list(eng.log)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9000)
    a = ap.parse_args()
    eng.start()
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")
