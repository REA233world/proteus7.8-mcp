"""Mapping between schematic coordinates (thou) and canvas client pixels.

ISIS shows the snapped cursor position in the status bar ("x: +1400.0 y: -300.0").
We read it with OCR at a couple of points to build a linear map for the current
view, then always work at "zoom to whole sheet" so the map stays valid.
"""
from __future__ import annotations

import re
import time

import numpy as np

from . import win

_ocr = None


def ocr():
    global _ocr
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr = RapidOCR()
    return _ocr


NUM = r"([+-]?\s*\d+(?:\.\d+)?)"


def read_status_xy(p: "win.Proteus"):
    """OCR the coordinate cell of the status bar -> (x, y) in thou or None."""
    cell = p.status_cells[-1]
    im = win.capture(cell)
    im = im.crop((0, 0, min(im.width, 420), im.height))
    im = im.resize((im.width * 2, im.height * 2))
    res, _ = ocr()(np.array(im))
    s = " ".join(r[1] for r in (res or [])).replace(",", ".").replace("O", "0").replace("o", "0")
    m = re.search(r"[xX]\s*:?\s*" + NUM + r".*?[yY]\s*:?\s*" + NUM, s)
    if not m:
        nums = re.findall(r"[+-]\s*\d+(?:\.\d+)?", s)
        if len(nums) >= 2:
            return float(nums[0].replace(" ", "")), float(nums[1].replace(" ", "")), s
        return None
    return float(m.group(1).replace(" ", "")), float(m.group(2).replace(" ", "")), s


class ViewMap:
    """x_px = ax * x_thou + bx ; y_px = ay * y_thou + by"""

    def __init__(self, ax, bx, ay, by, canvas_size):
        self.ax, self.bx, self.ay, self.by = ax, bx, ay, by
        self.canvas_size = canvas_size

    def to_px(self, x, y):
        return self.ax * x + self.bx, self.ay * y + self.by

    def to_thou(self, px, py):
        return (px - self.bx) / self.ax, (py - self.by) / self.ay

    def as_dict(self):
        return dict(ax=self.ax, bx=self.bx, ay=self.ay, by=self.by, canvas=self.canvas_size,
                    px_per_100thou=round(abs(self.ax) * 100, 2))


def calibrate(p: "win.Proteus", fg: "win.Foreground"):
    """Needs Proteus in the foreground (fg). Returns a ViewMap."""
    _, _, cw, ch = win.win32gui.GetClientRect(p.canvas)
    pts = [(int(cw * 0.2), int(ch * 0.2)), (int(cw * 0.8), int(ch * 0.8))]
    obs = []
    p.command(win.CMD["snap_10th"])  # fine snap => readings accurate to 10 thou
    try:
        obs = _read_points(p, fg, pts)
    finally:
        p.command(win.CMD["snap_100"])
    (p1x, p1y, t1x, t1y), (p2x, p2y, t2x, t2y) = obs
    if t1x == t2x or t1y == t2y:
        raise win.ProteusError(f"degenerate calibration readings {obs}")
    ax = (p2x - p1x) / (t2x - t1x)
    ay = (p2y - p1y) / (t2y - t1y)
    bx = p1x - ax * t1x
    by = p1y - ay * t1y
    return ViewMap(ax, bx, ay, by, (cw, ch)), obs


def _read_points(p, fg, pts):
    obs = []
    for px, py in pts:
        fg.move(px, py, steps=4)
        fg.move(px + 1, py, steps=1)
        time.sleep(0.25)
        r = None
        for _ in range(3):
            r = read_status_xy(p)
            if r:
                break
            time.sleep(0.2)
        if not r:
            raise win.ProteusError("could not read cursor coordinates from the status bar")
        obs.append((px + 1, py, r[0], r[1]))
    return obs
