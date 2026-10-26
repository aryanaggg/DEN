"""Unit tests for the shared gesture module (no camera, network, or UI)."""
from collections import deque

import numpy as np

from gesture import aim_hits, compute_push, draw_landmarks, draw_zones, is_pointing


class LM:
    def __init__(self, x, y):
        self.x, self.y = x, y


def make_landmarks(points):
    return [LM(x, y) for x, y in points]


def test_is_pointing_true():
    # everything neutral except index extended toward top of frame
    pts = [(0.5, 0.5)] * 21
    pts[8] = (0.5, 0.2)   # index tip extended
    pts[6] = (0.5, 0.4)   # index pip
    lm = make_landmarks(pts)
    assert is_pointing(lm) is True


def test_is_pointing_false_when_middle_extended():
    pts = [(0.5, 0.5)] * 21
    pts[8] = (0.5, 0.2)
    pts[6] = (0.5, 0.4)
    pts[12] = (0.5, 0.2)  # middle also extended -> not pointing
    pts[10] = (0.5, 0.4)
    lm = make_landmarks(pts)
    assert is_pointing(lm) is False


def test_aim_hits():
    lm = make_landmarks([(0.5, 0.5)] * 21)
    lm[5] = LM(0.5, 0.5)
    lm[8] = LM(0.6, 0.5)
    # ray runs right from x=50; zone x in [55,75], y in [45,55] -> hit
    assert aim_hits(lm, 100, 100, [0.55, 0.45, 0.75, 0.55]) is True
    # ray y=50 never enters zone y in [60,70] -> miss
    assert aim_hits(lm, 100, 100, [0.5, 0.6, 0.9, 0.7]) is False


def test_compute_push():
    hist = [(0.0, 100.0), (0.2, 110.0), (0.3, 130.0)]
    t = {"push_window": 0.4, "push_ratio": 1.22}
    assert compute_push(hist, 0.3, t) is True
    t2 = {"push_window": 0.4, "push_ratio": 2.0}
    assert compute_push(hist, 0.3, t2) is False
    assert compute_push([], 0.3, t) is False


def test_draw_landmarks_and_zones_do_not_crash():
    import cv2
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    lm = make_landmarks([(0.5, 0.5)] * 21)
    draw_landmarks(frame, lm, 100, 100)
    devices = {"a": {"zone": [0.1, 0.1, 0.9, 0.9]}}
    draw_zones(frame, {"a": True}, devices, 100, 100)
    draw_zones(frame, {}, devices, 100, 100)
