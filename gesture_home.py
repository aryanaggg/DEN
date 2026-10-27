"""
Gesture Home: aim your index finger at a device zone in the camera view.
  point : hold aim for DWELL_SEC -> action        tap : aim + push finger at camera -> action
Config in config.json (camera source, devices, backends). See README.md.

  pip install opencv-python mediapipe requests numpy tinytuya   (+ mss for screen capture)
  python gesture_home.py [--source rtsp://...] [--config config.json]
Keys: 1/2/.. = calibrate Nth device zone (drag a box), q = quit
"""
from gesture import DEFAULT_TUNING, aim_hits, compute_push, draw_landmarks, draw_zones, is_pointing
from config import Config, DEFAULT
from sources import Source  # first: sets FFmpeg env before cv2 loads

import argparse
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
from capabilities import scale_value

MODEL = "hand_landmarker.task"
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--source", help="override camera source")
    args = ap.parse_args()

    cfg = Config(args.config)
    cam = cfg.camera()
    devices = cfg.devices()
    names = list(devices)
    mirror = cam.get("mirror", True)

    src = Source(args.source or cam.get("source", "0"), cam.get("width"), cam.get("height"), cam.get("headers"))

    dims = {"w": 1, "h": 1}
    calib = {"target": None, "start": None}

    def on_mouse(event, x, y, *_):
        if calib["target"] is None:
            return
        if event == cv2.EVENT_LBUTTONDOWN:
            calib["start"] = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and calib["start"]:
            sx, sy = calib["start"]
            W, H = dims["w"], dims["h"]
            zone = [min(sx, x) / W, min(sy, y) / H, max(sx, x) / W, max(sy, y) / H]
            devices[calib["target"]]["zone"] = zone
            cfg.save(cfg.data)
            calib["target"], calib["start"] = None, None

    cv2.namedWindow("gesture_home")
    cv2.setMouseCallback("gesture_home", on_mouse)

    if not os.path.exists(MODEL):
        print("Downloading hand model...")
        urllib.request.urlretrieve(MODEL_URL, MODEL)
    detector = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=MODEL),
        running_mode=vision.RunningMode.VIDEO, num_hands=1,
        min_hand_detection_confidence=0.7, min_tracking_confidence=0.6))

    scale_hist = deque(maxlen=20)
    dwell_start = {n: None for n in names}
    armed = {n: True for n in names}
    last_fire = {n: 0 for n in names}
    slide_state = {n: {"val": None, "t": 0} for n in names}
    last_ts = 0

    tuning = DEFAULT_TUNING.copy()
    tuning.update(cfg.tuning())

    while True:
        frame, fid = src.read()
        if frame is None:
            if cv2.waitKey(5) & 0xFF == ord("q"):
                break
            continue
        if mirror:
            frame = cv2.flip(frame, 1)
        h, w = frame.shape[:2]
        dims.update(w=w, h=h)
        now = time.time()

        ts = max(int(now * 1000), last_ts + 1)
        last_ts = ts
        res = detector.detect_for_video(
            mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), ts)

        aimed = {n: False for n in names}
        tap = False
        if res.hand_landmarks:
            lm = res.hand_landmarks[0]
            draw_landmarks(frame, lm, w, h)
            scale = np.hypot((lm[0].x - lm[9].x) * w, (lm[0].y - lm[9].y) * h)
            scale_hist.append((now, scale))
            tap = compute_push(scale_hist, now, tuning)
            if is_pointing(lm):
                for n in names:
                    if n in devices and devices[n].get("zone") and aim_hits(lm, w, h, devices[n]["zone"]):
                        aimed[n] = True
        else:
            scale_hist.clear()

        for n, d in devices.items():
            if not aimed[n]:
                dwell_start[n], armed[n] = None, True
                slide_state[n] = {"val": None, "t": 0}
                continue
            # Continuous slide: position within the zone sets the value,
            # streamed while held (no cooldown gate).
            if d.get("gesture") == "slide":
                cap = d.get("capability"); zone = d.get("zone")
                if cap and zone:
                    s = slide_state[n]
                    x = lm[8].x * w; y = lm[8].y * h
                    x1, y1, x2, y2 = (zone[0]*w, zone[1]*h, zone[2]*w, zone[3]*h)
                    axis = d.get("axis", "vertical")
                    span_x = x2 - x1 or 1; span_y = y2 - y1 or 1
                    fraction = (x - x1) / span_x if axis == "horizontal" else (y - y1) / span_y
                    fraction = max(0.0, min(1.0, fraction))
                    value = scale_value(cap, fraction)
                    st = slide_state[n]
                    if st["val"] is None or abs(value - st["val"]) >= 3 or now - st["t"] >= 0.3:
                        threading.Thread(target=actions.capability_command,
                                         args=(d, cfg.data, cap), kwargs={"value": value},
                                         daemon=True).start()
                        st["val"], st["t"] = value, now
                continue
            if not armed[n] or now - last_fire[n] < tuning["cooldown"]:
                continue
            fire = False
            if d.get("gesture", "point") == "point":
                dwell_start[n] = dwell_start[n] or now
                fire = now - dwell_start[n] >= tuning["dwell"]
            else:
                fire = tap
            if fire:
                actions.run(d, cfg.data)
                last_fire[n], armed[n], dwell_start[n] = now, False, None
                scale_hist.clear()

        draw_zones(frame, aimed, devices, w, h)

        if calib["target"]:
            cv2.putText(frame, f"Drag box for: {calib['target']}", (10, 25),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2)

        cv2.imshow("gesture_home", frame)
        k = cv2.waitKey(1) & 0xFF
        if k == ord("q"):
            break
        for i, n in enumerate(names):
            if k == ord(str(i + 1)):
                calib["target"] = n

    src.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
