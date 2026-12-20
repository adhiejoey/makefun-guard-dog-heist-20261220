#!/usr/bin/env python3
"""The Accomplice Wears a Chef Hat.

A wordless kitchen heist, drawn pixel by pixel with the Python 3
standard library only (no PIL on the grading server): a proud guard
dog boosts a raccoon into the cookie jar. Deterministic, no network.
Writes a 1024x1024 PNG to $MAKEFUN_OUTPUT_DIR/entry.png (/output).
"""

import math
import os
import struct
import zlib
from pathlib import Path

W = H = 1024          # final image size
S = 2                 # supersampling factor for smooth edges
CW, CH = W * S, H * S


def _blend(buf, i, color, alpha):
    if alpha >= 255:
        buf[i], buf[i + 1], buf[i + 2] = color
    elif alpha > 0:
        inv = 255 - alpha
        buf[i] = (color[0] * alpha + buf[i] * inv) // 255
        buf[i + 1] = (color[1] * alpha + buf[i + 1] * inv) // 255
        buf[i + 2] = (color[2] * alpha + buf[i + 2] * inv) // 255


class Canvas:
    """A tiny scanline rasterizer in 1024-space coordinates."""

    def __init__(self):
        self.buf = bytearray(CW * CH * 3)

    def _span(self, y, x0, x1, color, alpha=255):
        if y < 0 or y >= CH:
            return
        x0 = max(0, x0)
        x1 = min(CW - 1, x1)
        if x1 < x0:
            return
        base = y * CW * 3
        if alpha >= 255:
            # opaque spans are the common case: one slice assignment
            start = base + x0 * 3
            self.buf[start:base + (x1 + 1) * 3] = bytes(color) * (x1 - x0 + 1)
        elif alpha > 0:
            for x in range(x0, x1 + 1):
                _blend(self.buf, base + x * 3, color, alpha)

    def rect(self, x, y, w, h, color, alpha=255):
        for yy in range(int(y * S), int((y + h) * S)):
            self._span(yy, int(x * S), int((x + w) * S) - 1, color, alpha)

    def vgrad(self, x, y, w, h, top, bottom):
        """Vertical gradient rectangle."""
        steps = max(1, int(h * S))
        for i in range(steps):
            t = i / steps
            color = tuple(int(top[c] + (bottom[c] - top[c]) * t) for c in range(3))
            self._span(int(y * S) + i, int(x * S), int((x + w) * S) - 1, color)

    def ellipse(self, cx, cy, rx, ry, color, alpha=255):
        for yy in range(int((cy - ry) * S), int((cy + ry) * S) + 1):
            dy = (yy / S - cy) / ry
            if abs(dy) > 1:
                continue
            dx = rx * math.sqrt(1 - dy * dy)
            self._span(yy, int((cx - dx) * S), int((cx + dx) * S), color, alpha)

    def circle(self, cx, cy, r, color, alpha=255):
        self.ellipse(cx, cy, r, r, color, alpha)

    def polygon(self, points, color, alpha=255):
        ys = [p[1] for p in points]
        for yy in range(int(min(ys) * S), int(max(ys) * S) + 1):
            y = yy / S
            nodes = []
            for i in range(len(points)):
                x1, y1 = points[i]
                x2, y2 = points[(i + 1) % len(points)]
                if (y1 <= y < y2) or (y2 <= y < y1):
                    nodes.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
            nodes.sort()
            for i in range(0, len(nodes) - 1, 2):
                self._span(yy, int(nodes[i] * S), int(nodes[i + 1] * S), color, alpha)

    def line(self, p1, p2, width, color, alpha=255):
        """Thick round-capped line (a capsule), solved row by row.

        Each row's extent is the union of the two end circles and the
        strip between them, which is contiguous, so one span per row
        replaces a per-pixel distance scan.
        """
        r = width / 2
        y_lo, y_hi = min(p1[1], p2[1]) - r, max(p1[1], p2[1]) + r
        vx, vy = p2[0] - p1[0], p2[1] - p1[1]
        length = math.hypot(vx, vy) or 1.0
        for yy in range(int(y_lo * S), int(y_hi * S) + 1):
            y = yy / S
            lo, hi = None, None
            for px, py in (p1, p2):
                dy = y - py
                if abs(dy) <= r:
                    dx = math.sqrt(r * r - dy * dy)
                    lo = px - dx if lo is None else min(lo, px - dx)
                    hi = px + dx if hi is None else max(hi, px + dx)
            # strip: perpendicular distance <= r, projection within segment
            strip_lo, strip_hi = -1e9, 1e9
            if abs(vy) > 1e-9:
                a = p1[0] + ((y - p1[1]) * vx - r * length) / vy
                b = p1[0] + ((y - p1[1]) * vx + r * length) / vy
                strip_lo, strip_hi = max(strip_lo, min(a, b)), min(strip_hi, max(a, b))
            elif abs(y - p1[1]) > r:
                strip_lo, strip_hi = 1.0, -1.0
            if abs(vx) > 1e-9:
                a = p1[0] - (y - p1[1]) * vy / vx
                b = p1[0] + (length * length - (y - p1[1]) * vy) / vx
                strip_lo, strip_hi = max(strip_lo, min(a, b)), min(strip_hi, max(a, b))
            elif not (min(p1[1], p2[1]) <= y <= max(p1[1], p2[1])):
                strip_lo, strip_hi = 1.0, -1.0
            if strip_lo <= strip_hi:
                lo = strip_lo if lo is None else min(lo, strip_lo)
                hi = strip_hi if hi is None else max(hi, strip_hi)
            if lo is not None:
                self._span(yy, int(lo * S), int(hi * S), color, alpha)

    def polyline(self, points, width, color, alpha=255):
        for a, b in zip(points, points[1:]):
            self.line(a, b, width, color, alpha)

    def arc(self, cx, cy, rx, ry, a0, a1, width, color, alpha=255):
        """Elliptical arc, angles in degrees, drawn as short segments."""
        steps = max(8, int(abs(a1 - a0) / 4))
        pts = []
        for i in range(steps + 1):
            a = math.radians(a0 + (a1 - a0) * i / steps)
            pts.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
        self.polyline(pts, width, color, alpha)

    def ring(self, cx, cy, rx, ry, width, color, alpha=255):
        self.arc(cx, cy, rx, ry, 0, 360, width, color, alpha)


# Palette: a warm midnight kitchen, teal walls against amber light.
WALL_TOP = (38, 74, 84)
WALL_BOT = (24, 52, 64)
TILE_LINE = (52, 96, 104)
FLOOR = (92, 58, 40)
FLOOR_LINE = (70, 42, 28)
COUNTER_TOP = (196, 138, 82)
COUNTER_EDGE = (150, 100, 56)
CABINET = (44, 92, 88)
CABINET_DARK = (32, 70, 68)
HANDLE = (226, 190, 110)
DOG = (232, 176, 96)
DOG_DARK = (196, 134, 62)
DOG_CREAM = (250, 230, 196)
EAR = (150, 94, 48)
NOSE = (52, 36, 34)
TONGUE = (240, 120, 138)
COLLAR = (204, 64, 60)
RACCOON = (138, 140, 150)
RACCOON_DARK = (84, 86, 98)
RACCOON_CREAM = (236, 232, 222)
MASK = (40, 40, 52)
COOKIE = (214, 156, 84)
COOKIE_DARK = (170, 116, 56)
CHIP = (92, 54, 32)
GLASS = (186, 224, 228)
WHITE = (252, 250, 244)
INK = (34, 30, 34)


def draw_kitchen(c):
    """Night kitchen: tiled wall, moon window, counter, cabinets, floor."""
    c.vgrad(0, 0, W, 640, WALL_TOP, WALL_BOT)
    # wall tiles
    for x in range(0, W + 1, 128):
        c.rect(x - 2, 0, 4, 640, TILE_LINE, 90)
    for y in range(0, 641, 128):
        c.rect(0, y - 2, W, 4, TILE_LINE, 90)
    # window with moon and stars, upper left
    c.rect(56, 56, 252, 300, (18, 30, 58))
    c.rect(56, 56, 252, 300, (0, 0, 0), 0)
    for sx, sy, sr in [(96, 110, 4), (150, 84, 3), (250, 140, 4), (110, 220, 3),
                       (270, 250, 3), (190, 300, 4), (86, 310, 3), (230, 90, 3)]:
        c.circle(sx, sy, sr, (255, 244, 200))
        c.line((sx - sr * 3, sy), (sx + sr * 3, sy), 2, (255, 244, 200), 160)
        c.line((sx, sy - sr * 3), (sx, sy + sr * 3), 2, (255, 244, 200), 160)
    c.circle(238, 118, 34, (250, 238, 190))          # moon
    c.circle(224, 106, 30, (18, 30, 58))             # crescent bite
    c.rect(44, 44, 276, 16, (120, 82, 52))           # frame
    c.rect(44, 344, 276, 16, (120, 82, 52))
    c.rect(44, 44, 16, 316, (120, 82, 52))
    c.rect(304, 44, 16, 316, (120, 82, 52))
    c.rect(174, 44, 12, 316, (120, 82, 52))
    c.rect(44, 196, 276, 12, (120, 82, 52))
    # hanging pans, upper right
    c.rect(640, 40, 340, 12, (90, 64, 44))
    for px, pr in [(700, 44), (810, 54), (920, 40)]:
        c.line((px, 52), (px, 96), 8, (70, 70, 78))
        c.circle(px, 96 + pr, pr, (110, 116, 126))
        c.circle(px, 96 + pr, pr - 12, (84, 90, 100))
        c.circle(px - pr // 3, 96 + pr - pr // 3, pr // 4, (150, 156, 166), 200)
    # warm pool of light over the counter, feathered in soft steps
    for i in range(6):
        c.ellipse(620, 470, 470 - i * 34, 305 - i * 24, (255, 218, 148), 13)
    # floor with planks
    c.vgrad(0, 800, W, 224, FLOOR, (66, 40, 26))
    for y in (856, 916, 976):
        c.rect(0, y, W, 5, FLOOR_LINE)
    for x in range(60, W, 180):
        c.rect(x, 800, 5, 224, FLOOR_LINE, 160)
    # counter block: cabinets below, wooden top at y=600
    c.rect(0, 636, W, 168, CABINET)
    for x in range(24, W - 180, 196):
        c.rect(x, 656, 172, 128, CABINET_DARK)
        c.rect(x + 10, 666, 152, 108, CABINET)
        c.ellipse(x + 86, 682, 34, 7, HANDLE)
    c.rect(0, 596, W, 44, COUNTER_TOP)
    c.rect(0, 596, W, 10, (226, 170, 108))
    c.rect(0, 630, W, 10, COUNTER_EDGE)
    for x in range(30, W, 150):                      # wood grain
        c.line((x, 618), (x + 90, 618), 3, COUNTER_EDGE, 110)


def cookie(c, cx, cy, r):
    """One chocolate-chip cookie with a baked rim."""
    c.circle(cx, cy, r, COOKIE_DARK)
    c.circle(cx, cy - r * 0.08, r * 0.92, COOKIE)
    for dx, dy in [(-0.4, -0.3), (0.25, -0.45), (0.45, 0.2), (-0.15, 0.35),
                   (-0.55, 0.25), (0.05, -0.05)]:
        c.circle(cx + dx * r, cy + dy * r, max(3, r * 0.14), CHIP)
    c.arc(cx, cy, r * 0.8, r * 0.8, 200, 320, max(3, r * 0.1), (240, 196, 130), 200)



def draw_jar_and_sack(c):
    """Open cookie jar on the counter, plus an overflowing snack sack."""
    # sack of snacks, far left of the counter, spilling over
    c.polygon([(96, 596), (116, 470), (150, 440), (238, 440), (268, 470),
               (284, 596)], (168, 96, 62))
    c.polygon([(116, 470), (150, 440), (238, 440), (268, 470), (252, 500),
               (132, 500)], (140, 76, 48))
    cookie(c, 158, 438, 34)
    cookie(c, 214, 428, 38)
    cookie(c, 190, 462, 30)
    c.circle(132, 452, 16, (240, 180, 90))           # stray snack puffs
    c.circle(248, 456, 14, (240, 180, 90))
    # jar shadow, then cookies stacked inside the glass
    c.ellipse(832, 600, 118, 16, (60, 36, 20), 110)
    for cx, cy, r in [(786, 548, 44), (862, 552, 46), (824, 500, 48),
                      (780, 458, 40), (866, 462, 42), (826, 420, 40)]:
        cookie(c, cx, cy, r)
    # glass body over the cookies
    c.polygon([(742, 402), (922, 402), (934, 596), (730, 596)], GLASS, 66)
    c.line((742, 402), (730, 596), 7, (220, 242, 244), 220)
    c.line((922, 402), (934, 596), 7, (220, 242, 244), 220)
    c.line((730, 596), (934, 596), 8, (220, 242, 244), 220)
    c.ellipse(832, 402, 92, 20, (226, 246, 248), 235)   # open mouth rim
    c.ellipse(832, 402, 76, 14, (96, 62, 40), 255)      # dark inside
    cookie(c, 800, 396, 30)                              # top cookie peeking
    c.line((766, 430), (758, 560), 16, WHITE, 120)       # glass shine
    # the lid, tossed aside on the counter
    c.ellipse(968, 584, 52, 16, (196, 64, 60))
    c.ellipse(968, 576, 52, 16, (226, 92, 84))
    c.circle(968, 566, 13, (160, 44, 42))


def draw_raccoon(c):
    """The tiny thief, standing on the dog's paw, paw deep in the jar."""
    # striped tail hanging down in front of the counter, impossible
    # to mistake for anything but a raccoon's
    tail = [(628, 446), (592, 508), (596, 568), (630, 600)]
    c.polyline(tail, 48, RACCOON_DARK)
    for a, b in [((606, 484), (596, 512)), ((594, 544), (602, 572))]:
        c.line(a, b, 50, (196, 198, 208))
    # legs planted on the paw-platform, body leaning toward the jar
    c.line((646, 452), (632, 496), 34, RACCOON_DARK)
    c.line((690, 452), (692, 496), 34, RACCOON_DARK)
    c.ellipse(626, 502, 26, 13, RACCOON_DARK)
    c.ellipse(698, 502, 26, 13, RACCOON_DARK)
    c.ellipse(668, 404, 74, 82, RACCOON)             # body
    c.ellipse(676, 428, 46, 54, RACCOON_CREAM)       # belly
    # right arm reaching right and down into the jar mouth
    c.line((724, 384), (796, 398), 36, RACCOON)
    c.circle(802, 400, 22, RACCOON_DARK)
    # left arm raised in triumph, holding a cookie high and clear
    # of the dog's hat so the loot reads at a glance
    c.line((616, 376), (576, 302), 36, RACCOON)
    c.circle(574, 296, 21, RACCOON_DARK)
    cookie(c, 566, 252, 38)
    # head: ears, mask, gleeful face turned to the viewer
    c.polygon([(622, 268), (606, 208), (656, 238)], RACCOON_DARK)
    c.polygon([(726, 268), (744, 208), (692, 238)], RACCOON_DARK)
    c.polygon([(626, 252), (620, 224), (644, 240)], (240, 180, 180))
    c.polygon([(722, 252), (730, 224), (704, 240)], (240, 180, 180))
    c.circle(674, 298, 68, RACCOON)
    c.ellipse(674, 292, 66, 34, MASK)                 # bandit mask
    c.ellipse(674, 336, 44, 32, RACCOON_CREAM)       # muzzle
    c.ellipse(674, 320, 15, 11, NOSE)
    c.arc(674, 332, 30, 22, 15, 165, 7, INK)          # huge grin
    c.polygon([(662, 350), (674, 350), (668, 366)], WHITE)   # one fang
    for ex in (646, 702):                             # delighted eyes
        c.circle(ex, 292, 15, WHITE)
        c.circle(ex + 4, 294, 8, INK)
        c.circle(ex + 7, 290, 3, WHITE)
    c.arc(646, 264, 18, 10, 200, 340, 6, RACCOON_DARK)   # raised brows
    c.arc(702, 264, 18, 10, 200, 340, 6, RACCOON_DARK)
    c.ellipse(620, 330, 16, 10, (244, 150, 150), 150)    # cheeks
    c.ellipse(728, 330, 16, 10, (244, 150, 150), 150)



def draw_dog_body(c):
    """The guard dog: big body in front of the counter, paw raised."""
    # wagging tail low behind the body, tip up, motion arcs at the tip
    c.polyline([(272, 792), (188, 812), (138, 756)], 52, DOG_DARK)
    c.circle(136, 750, 29, DOG)
    for r in (52, 80):
        c.arc(140, 762, r, r, 165, 245, 7, (255, 226, 170), 200)
    # shadow, feet, body, belly
    c.ellipse(408, 896, 230, 30, (40, 24, 16), 120)
    c.ellipse(316, 880, 78, 34, DOG_DARK)
    c.ellipse(512, 880, 78, 34, DOG_DARK)
    for fx in (316, 512):
        for dx in (-34, 0, 34):
            c.line((fx + dx, 862), (fx + dx, 884), 6, EAR)
    c.ellipse(408, 668, 182, 218, DOG)
    c.ellipse(408, 716, 118, 152, DOG_CREAM)
    # raised right arm: the paw is the raccoon's platform
    c.line((540, 600), (640, 516), 72, DOG)
    c.ellipse(662, 508, 62, 26, DOG)
    c.ellipse(662, 500, 54, 20, DOG_CREAM)
    for dx in (-38, -13, 13, 38):
        c.line((662 + dx, 486), (662 + dx, 502), 6, EAR)


def draw_dog_head(c):
    """Proud face under a chef hat, other paw giving a thumbs-up."""
    # thumbs-up left arm
    c.line((262, 612), (176, 532), 66, DOG)
    c.circle(168, 522, 40, DOG)
    c.line((186, 500), (204, 448), 34, DOG)           # thumb
    c.circle(206, 444, 19, DOG_CREAM)
    for dx in (-24, 0, 24):
        c.arc(168 + dx, 528, 13, 13, 0, 180, 6, EAR)
    # floppy ears
    c.ellipse(272, 392, 52, 108, EAR)
    c.ellipse(540, 392, 52, 108, EAR)
    c.ellipse(280, 402, 30, 80, DOG_DARK)
    c.ellipse(532, 402, 30, 80, DOG_DARK)
    # head and muzzle
    c.circle(406, 378, 138, DOG)
    c.ellipse(406, 448, 92, 66, DOG_CREAM)
    c.ellipse(406, 416, 34, 25, NOSE)
    c.ellipse(394, 408, 12, 8, (120, 96, 92))         # nose shine
    c.arc(406, 438, 62, 44, 12, 168, 10, INK)         # enormous grin
    c.polygon([(352, 466), (376, 466), (364, 492)], WHITE)   # fang
    c.ellipse(406, 506, 34, 44, TONGUE)               # tongue lolling out
    c.line((406, 478), (406, 528), 6, (216, 92, 112))
    # eyes squeezed shut with pride, brows high
    c.arc(336, 356, 34, 26, 180, 360, 11, INK)
    c.arc(476, 356, 34, 26, 180, 360, 11, INK)
    c.arc(336, 318, 36, 18, 200, 340, 9, EAR)
    c.arc(476, 318, 36, 18, 200, 340, 9, EAR)
    c.ellipse(306, 430, 30, 18, (244, 150, 130), 150)    # cheeks
    c.ellipse(506, 430, 30, 18, (244, 150, 130), 150)
    # collar with a round tag: still officially on duty
    c.arc(406, 478, 128, 84, 25, 155, 30, COLLAR)
    c.circle(406, 566, 26, HANDLE)
    c.circle(406, 566, 18, (244, 214, 140))
    c.circle(406, 566, 7, (190, 150, 80))
    # chef hat, worn at a proud tilt
    c.circle(330, 238, 58, WHITE)
    c.circle(406, 204, 72, WHITE)
    c.circle(482, 238, 58, WHITE)
    c.ellipse(406, 252, 118, 44, WHITE)
    c.rect(300, 252, 212, 52, WHITE)
    c.rect(300, 292, 212, 12, (222, 224, 232))
    for hx in (348, 406, 464):
        c.line((hx, 258), (hx, 292), 6, (222, 224, 232))


def draw_finishing(c):
    """Crumbs in the air, sparkles, and the dog's share in its bowl."""
    for cx, cy, r in [(726, 330, 7), (762, 292, 6), (700, 262, 5),
                      (872, 330, 6), (906, 288, 5), (640, 210, 5),
                      (588, 262, 6), (952, 420, 6)]:
        c.circle(cx, cy, r, COOKIE)
        c.circle(cx + 2, cy + 2, max(2, r // 2), CHIP)
    for sx, sy in [(716, 196), (916, 352), (560, 168), (972, 500)]:
        c.line((sx - 18, sy), (sx + 18, sy), 6, (255, 236, 170))
        c.line((sx, sy - 18), (sx, sy + 18), 6, (255, 236, 170))
        c.circle(sx, sy, 6, (255, 246, 210))
    # the dog bowl on the floor, already holding its cut of the loot
    c.ellipse(838, 952, 128, 24, (40, 24, 16), 120)
    c.polygon([(724, 900), (952, 900), (916, 962), (760, 962)], (64, 110, 168))
    c.ellipse(838, 900, 114, 24, (96, 148, 204))
    cookie(c, 796, 888, 36)
    cookie(c, 868, 884, 40)
    cookie(c, 834, 862, 34)
    # a crumb trail from counter to bowl: evidence, cheerfully ignored
    for cx, cy, r in [(700, 856, 8), (652, 892, 7), (604, 922, 8),
                      (668, 820, 6), (730, 806, 7)]:
        c.circle(cx, cy, r, COOKIE)
        c.circle(cx + 2, cy + 1, 3, CHIP)
    cookie(c, 150, 938, 34)                           # one escaped cookie



def finish(canvas):
    """Downsample the supersampled canvas and add fine film grain.

    The grain is real texture, not padding: it keeps the flat cartoon
    colours from banding and gives the night kitchen a printed feel.
    """
    src = canvas.buf
    out = bytearray(W * H * 3)
    state = 20261220
    for y in range(H):
        for x in range(W):
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            grain = ((state >> 9) % 5) - 2
            acc = [0, 0, 0]
            for dy in range(S):
                row = ((y * S + dy) * CW + x * S) * 3
                for dx in range(S):
                    i = row + dx * 3
                    acc[0] += src[i]
                    acc[1] += src[i + 1]
                    acc[2] += src[i + 2]
            o = (y * W + x) * 3
            for ch in range(3):
                v = acc[ch] // (S * S) + grain
                out[o + ch] = 0 if v < 0 else 255 if v > 255 else v
    return out


def encode_png(pixels):
    """Encode RGB pixels as a PNG using only zlib and struct."""
    raw = bytearray()
    stride = W * 3
    for y in range(H):
        raw.append(0)                                  # filter: none
        raw += pixels[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + chunk(b"IEND", b""))


def render():
    c = Canvas()
    draw_kitchen(c)
    draw_jar_and_sack(c)
    draw_dog_body(c)
    draw_raccoon(c)
    draw_dog_head(c)
    draw_finishing(c)
    return encode_png(finish(c))


def main():
    png = render()
    assert png[:8] == b"\x89PNG\r\n\x1a\n", "output must be a whole PNG"
    assert len(png) <= 1048576, f"PNG is {len(png)} bytes, over the 1 MiB cap"
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "entry.png").write_bytes(png)
    print(f"entry.png: {W}x{H}, {len(png)} bytes")


if __name__ == "__main__":
    main()
