"""Detection engine: runs in a background thread, serves JPEG frames + status to the web UI."""
from gesture import DEFAULT_TUNING, aim_hits, compute_push, draw_landmarks, draw_zones, is_pointing
from config import Config
from sources import Source  # first: sets FFmpeg env before cv2 loads

import copy
import json
import os
import threading
import time
import urllib.request
from collections import deque

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

import actions
import capabilities

MODEL = "hand_landmarker.task"
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"


class Engine:
    def __init__(self, path="config.json"):
        self.cfg = Config(path)
        self.jpeg, self.fps, self.size = None, 0.0, [0, 0]
        self.aimed, self.last_frame = [], 0
        self.log = deque(maxlen=40)
        self.reload, self.stop = True, False
        self.st = {}

    # ------------------------------------------------------------ config
    def save(self, cfg):
        if cfg.get("camera") != self.cfg.data.get("camera"):
            self.reload = True
        self.cfg.save(cfg)

    # ------------------------------------------------------------ actions
    def _say(self, name, msg):
        self.log.appendleft(f"{time.strftime('%H:%M:%S')}  {name}: {msg}")

    def fire(self, name):
        d = self.cfg.devices().get(name)
        if not d:
            return False
        self._say(name, "fired")
        actions.run(d, self.cfg.data, log=lambda m: self._say(name, m))
        return True

    # ------------------------------------------------------------ slide

    def _slide(self, name, d, lm, w, h, now, s):
        """Continuous slide: hand position within the zone sets a capability
        value.  Smoothed: only send when the value moves enough or enough time
        passed, so the device is not flooded."""
        cap = d.get("capability")
        zone = d.get("zone")
        if not cap or not zone:
            return
        axis = d.get("axis", "vertical")
        x = lm[8].x * w
        y = lm[8].y * h
        x1, y1, x2, y2 = zone[0] * w, zone[1] * h, zone[2] * w, zone[3] * h
        span_x = x2 - x1 or 1
        span_y = y2 - y1 or 1
        if axis == "horizontal":
            fraction = (x - x1) / span_x
        else:
            fraction = (y - y1) / span_y
        fraction = max(0.0, min(1.0, fraction))
        value = capabilities.scale_value(cap, fraction)
        last = s["slide_val"]
        if last is None or abs(value - last) >= 3 or now - s["slide_t"] >= 0.3:
            threading.Thread(target=self._slide_send,
                             args=(name, d, cap, value), daemon=True).start()
            s["slide_val"], s["slide_t"] = value, now

    def _slide_send(self, name, d, cap, value):
        ok, detail = actions.capability_command(d, self.cfg.data, cap,
                                                value=value)
        self._say(name, f"slide {cap} {value}% -> "
                        f"{'ok' if ok else 'error: ' + detail}")

    # ------------------------------------------------------------ loop
    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        if not os.path.exists(MODEL):
            urllib.request.urlretrieve(MODEL_URL, MODEL)
        det = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=MODEL),
            running_mode=vision.RunningMode.VIDEO, num_hands=1,
            min_hand_detection_confidence=0.7, min_tracking_confidence=0.6))
        src, last_id, prev, last_ts = None, -1, time.time(), 0
        hist = deque(maxlen=20)
        while not self.stop:
            try:
                if self.reload:
                    if src:
                        src.release()
                    c = self.cfg.camera()
                    src = Source(c.get("source", "0"), c.get("width"), c.get("height"), c.get("headers"))
                    self.reload, last_id = False, -1
                frame, fid = src.read()
                if frame is None or fid == last_id:
                    time.sleep(0.01)
                    continue
                last_id, now = fid, time.time()
                self.last_frame = now
                self.fps = 0.9 * self.fps + 0.1 / max(now - prev, 1e-3)
                prev = now
                ts = max(int(now * 1000), last_ts + 1)
                last_ts = ts
                if self.cfg.camera().get("mirror", True):
                    frame = cv2.flip(frame, 1)
                h, w = frame.shape[:2]
                self.size = [w, h]
                self._process(det, frame, w, h, now, hist, ts)
                self.jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])[1].tobytes()
            except Exception as e:
                self.log.appendleft(f"{time.strftime('%H:%M:%S')}  engine error: {e}")
                time.sleep(0.5)

    def _process(self, det, frame, w, h, now, hist, ts):
        t, devs = self.cfg.tuning(), self.cfg.devices()
        res = det.detect_for_video(
            mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), ts)
        aimed, tap = {}, False
        lm = None
        if res.hand_landmarks:
            lm = res.hand_landmarks[0]
            draw_landmarks(frame, lm, w, h)
            hist.append((now, np.hypot((lm[0].x - lm[9].x) * w, (lm[0].y - lm[9].y) * h)))
            tap = compute_push(hist, now, t)
            if is_pointing(lm):
                aimed = {n: True for n, d in devs.items() if d.get("zone") and aim_hits(lm, w, h, d["zone"])}
        else:
            hist.clear()
        self.aimed = list(aimed)

        for n, d in devs.items():
            s = self.st.setdefault(n, {"dwell": None, "armed": True, "last": 0,
                                       "slide_val": None, "slide_t": 0})
            if n not in aimed:
                s["dwell"], s["armed"] = None, True
                s["slide_val"], s["slide_t"] = None, 0
                continue
            # Continuous slide: position within the zone sets the value.
            # Not gated by the per-device cooldown (it streams while held).
            if d.get("gesture") == "slide":
                self._slide(n, d, lm, w, h, now, s)
                continue
            if not s["armed"] or now - s["last"] < t["cooldown"]:
                continue
            if d.get("gesture", "point") == "point":
                s["dwell"] = s["dwell"] or now
                fire = now - s["dwell"] >= t["dwell"]
            else:
                fire = tap
            if fire:
                self.fire(n)
                s.update(last=now, armed=False, dwell=None)
                hist.clear()

        draw_zones(frame, aimed, devs, w, h)
