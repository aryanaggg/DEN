"""Camera sources. Spec string -> background reader that always holds the newest frame.

  0 / 1 / 2            local webcam index
  rtsp://user:pw@ip/.. IP / CCTV / Tapo / Reolink / Hikvision / Dahua (RTSP)
  http://ip:port/video MJPEG stream (ESP32-CAM, DroidCam, IP Webcam app, OctoPrint, MotionEye)
  snapshot:http://..   poll a JPEG URL (cameras with only snapshot endpoint, HA camera_proxy)
  udp://@:5000         UDP / MPEG-TS / RTMP / HLS (.m3u8) via FFmpeg
  path/to/video.mp4    video file (loops)
  screen / screen:2    screen capture (monitor index)        [pip install mss]
  picam                Raspberry Pi camera                    [picamera2]
  gst:<pipeline>       any GStreamer pipeline ending in appsink (Jetson, libcamera, NDI, etc.)
"""
import os
# must be set before cv2 opens a stream: low-latency RTSP over TCP
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS",
                      "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay")
import threading
import time

import cv2
import numpy as np


class Source:
    def __init__(self, spec, width=None, height=None, headers=None):
        self.spec = str(spec)
        self.width, self.height, self.headers = width, height, headers or {}
        self.frame, self.count = None, 0
        self.lock = threading.Lock()
        self.stopped = False
        self.cap = self.sct = self.picam = None
        self.is_file = os.path.isfile(self.spec)
        self.kind = self._kind()
        self._open()
        threading.Thread(target=self._loop, daemon=True).start()

    # ---------------------------------------------------------------- open
    def _kind(self):
        s = self.spec
        if s.isdigit(): return "webcam"
        if s.startswith("screen"): return "screen"
        if s == "picam": return "picam"
        if s.startswith("snapshot:"): return "snapshot"
        if s.startswith("gst:"): return "gst"
        return "cv"  # rtsp/http/udp/file via FFmpeg

    def _open(self):
        k, s = self.kind, self.spec
        try:
            if k == "webcam":
                idx = int(s)
                self.cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW) if os.name == "nt" else cv2.VideoCapture(idx)
                if not self.cap.isOpened():
                    self.cap = cv2.VideoCapture(idx)
                if self.width:  self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
                if self.height: self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            elif k == "cv":
                self.cap = cv2.VideoCapture(s, cv2.CAP_FFMPEG)
            elif k == "gst":
                self.cap = cv2.VideoCapture(s[4:], cv2.CAP_GSTREAMER)
            elif k == "screen":
                import mss
                self.sct = mss.mss()
                self.mon = self.sct.monitors[int(s.split(":")[1]) if ":" in s else 1]
            elif k == "picam":
                from picamera2 import Picamera2
                self.picam = Picamera2()
                size = (self.width or 1280, self.height or 720)
                # "RGB888" yields BGR byte order = what OpenCV expects
                self.picam.configure(self.picam.create_video_configuration(main={"size": size, "format": "RGB888"}))
                self.picam.start()
            elif k == "snapshot":
                import requests
                self.url, self.http = s[9:], requests.Session()
        except Exception as e:
            print(f"[camera] open failed: {e}")

    def _close(self):
        for o, m in ((self.cap, "release"), (self.picam, "stop")):
            try:
                if o: getattr(o, m)()
            except Exception:
                pass
        self.cap = self.picam = None

    # ---------------------------------------------------------------- read
    def _grab(self):
        k = self.kind
        try:
            if k in ("webcam", "cv", "gst"):
                if not self.cap or not self.cap.isOpened():
                    return None
                ok, f = self.cap.read()
                if not ok and self.is_file:           # loop video files
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok, f = self.cap.read()
                if self.is_file:
                    time.sleep(1 / (self.cap.get(cv2.CAP_PROP_FPS) or 30))
                return f if ok else None
            if k == "screen":
                return cv2.cvtColor(np.array(self.sct.grab(self.mon)), cv2.COLOR_BGRA2BGR)
            if k == "picam":
                return self.picam.capture_array() if self.picam else None
            if k == "snapshot":
                r = self.http.get(self.url, headers=self.headers, timeout=3)
                time.sleep(0.03)
                return cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
        except Exception as e:
            print(f"[camera] read error: {e}")
        return None

    def _loop(self):
        fails = 0
        while not self.stopped:
            f = self._grab()
            if f is None:
                fails += 1
                if fails > 30 or not (self.cap or self.picam or self.sct or self.kind == "snapshot"):
                    print("[camera] reconnecting...")
                    self._close(); time.sleep(2); self._open(); fails = 0
                time.sleep(0.05)
                continue
            fails = 0
            if self.width and f.shape[1] != self.width and self.kind not in ("webcam", "picam"):
                scale = self.width / f.shape[1]
                f = cv2.resize(f, None, fx=scale, fy=scale)
            with self.lock:
                self.frame, self.count = f, self.count + 1

    def read(self):
        """-> (frame or None, frame_id)"""
        with self.lock:
            return (None if self.frame is None else self.frame.copy()), self.count

    def release(self):
        self.stopped = True
        time.sleep(0.1)
        self._close()
