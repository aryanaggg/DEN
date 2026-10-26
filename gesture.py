"""Shared gesture detection logic.

Pure functions with no camera, network, or framework dependencies so they can be
unit tested in isolation and reused by the web engine and the desktop window.
"""
import cv2
import numpy as np

# MediaPipe hand landmark connections (21 landmarks).
CONNECTIONS = [
    (0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12), (9, 13), (13, 14), (14, 15),
    (15, 16), (13, 17), (17, 18), (18, 19), (19, 20), (0, 17),
]

DEFAULT_TUNING = {
    "dwell": 1.0,
    "push_ratio": 1.22,
    "push_window": 0.4,
    "cooldown": 2.5,
}


def is_pointing(lm):
    """True when only the index finger is extended (index tip vs knuckle base)."""
    d = lambda i: np.hypot(lm[i].x - lm[0].x, lm[i].y - lm[0].y)
    ext = lambda t, p: d(t) > d(p) * 1.05
    return ext(8, 6) and not ext(12, 10) and not ext(16, 14) and not ext(20, 18)


def aim_hits(lm, w, h, zone):
    """True if the aim ray (index knuckle 5 -> fingertip 8) crosses the zone."""
    p1 = np.array([lm[8].x * w, lm[8].y * h])
    v = p1 - np.array([lm[5].x * w, lm[5].y * h])
    x1, y1, x2, y2 = zone[0] * w, zone[1] * h, zone[2] * w, zone[3] * h
    for s in np.linspace(0, 11, 60):
        x, y = p1 + v * s
        if x1 <= x <= x2 and y1 <= y <= y2:
            return True
    return False


def draw_landmarks(frame, lm, w, h):
    """Draw the hand skeleton and return pixel points."""
    pts = [(int(p.x * w), int(p.y * h)) for p in lm]
    for a, b in CONNECTIONS:
        cv2.line(frame, pts[a], pts[b], (255, 255, 255), 1)
    for p in pts:
        cv2.circle(frame, p, 3, (0, 0, 255), -1)
    return pts


def compute_push(hist, now, t):
    """True when the hand has pushed toward the camera within the tap window."""
    recent = [s for tt, s in hist if now - tt <= t["push_window"]]
    if not recent:
        return False
    return hist[-1][1] / max(min(recent), 1) >= t["push_ratio"]


def draw_zones(frame, aimed, devices, w, h):
    """Draw each device zone; green when aimed, gray otherwise."""
    for n, d in devices.items():
        z = d.get("zone")
        if not z:
            continue
        col = (0, 255, 0) if aimed.get(n) else (210, 210, 210)
        cv2.rectangle(frame, (int(z[0] * w), int(z[1] * h)),
                      (int(z[2] * w), int(z[3] * h)), col, 2)
        cv2.putText(frame, n, (int(z[0] * w) + 4, int(z[1] * h) + 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 1)
