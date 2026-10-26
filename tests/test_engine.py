"""Smoke tests for the Engine against the real webcam/camera source."""
import time

import cv2
import pytest

from engine import Engine


pytestmark = pytest.mark.hardware


def _camera_opens():
    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    try:
        return cap.isOpened()
    finally:
        cap.release()


@pytest.mark.skipif(not _camera_opens(), reason="no camera available")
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


@pytest.mark.skipif(not _camera_opens(), reason="no camera available")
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
