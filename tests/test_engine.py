"""Smoke tests for the Engine against the real webcam/camera source."""
import time

from engine import Engine


def test_engine_starts_and_produces_frames():
    eng = Engine("config.json")
    eng.start()
    time.sleep(6)
    assert eng.jpeg is not None
    assert len(eng.jpeg) > 100
    st = {"fps": round(eng.fps, 1), "size": eng.size, "aimed": eng.aimed,
          "connected": time.time() - eng.last_frame < 3}
    assert st["connected"] is True
    assert st["size"][0] > 0 and st["size"][1] > 0
    eng.stop = True


def test_engine_reload_on_camera_change():
    eng = Engine("config.json")
    eng.start()
    time.sleep(3)
    cfg = eng.cfg.data
    cfg["camera"]["mirror"] = not cfg["camera"].get("mirror", True)
    eng.save(cfg)
    time.sleep(3)
    assert eng.jpeg is not None
    eng.stop = True
