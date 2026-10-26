"""Web UI + API.   python server.py [--host 127.0.0.1] [--port 8000]"""
import argparse
import time
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from engine import Engine

eng = Engine()
app = FastAPI(title="Gesture Home")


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
    if not eng.fire(name):
        raise HTTPException(404, "no such device")
    return {"ok": True}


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
