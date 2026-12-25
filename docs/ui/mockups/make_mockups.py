#!/usr/bin/env python3
"""Mock-up generator for the DSO5072P replacement user interface.

Renders 800x480 PNGs of the planned screens. Everything is drawn with the primitives a
small C program on the scope can afford, and nothing else:

  * filled rectangles, 1-px horizontal / vertical / dotted lines, Bresenham and Wu lines
  * rounded rectangles from a per-radius corner coverage table
  * vertical two-colour gradients (one colour per row)
  * constant-alpha rectangle blending (panels over the waveform)
  * glyphs from a pre-baked 4-bit alpha atlas (Inter, Fira Code, both SIL OFL) and the
    project's own 5x7 bitmap font (target/font5x7.h)
  * waveforms as per-column min/max spans with a hit-count intensity buffer and a 1-px halo
  * small pre-baked alpha sprites (the LED glow)

The final image is quantised to RGB565, so the PNGs show what the panel can display.
Run:  python3 make_mockups.py            (writes the PNGs next to this script)
Fonts: fonts-inter and fonts-firacode (Debian/Ubuntu packages). Random data uses fixed seeds,
so the output is reproducible byte for byte on the same library versions.
"""

import colorsys
import math
import os
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
W, H = 800, 480

# Palette (dark theme). Hex values are the design values; the PNG shows their RGB565 form.


def hx(s):
    s = s.lstrip("#")
    return np.array([int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)], np.float32)


C = {
    "bg": hx("#0A0D13"),        # screen background
    "grid_bg": hx("#0B0F16"),   # waveform area
    "panel": hx("#121822"),     # cards
    "panel_hi": hx("#1A2230"),  # raised / focused card
    "panel_lo": hx("#0E131B"),
    "border": hx("#253044"),
    "grid_dot": hx("#27313F"),  # division dots
    "grid_axis": hx("#3A4659"), # centre cross and ticks
    "text": hx("#E6ECF5"),
    "text2": hx("#9AA6B8"),
    "text3": hx("#5E6A7D"),
    "ch1": hx("#FFD43B"),
    "ch2": hx("#22D3EE"),
    "math": hx("#F472B6"),
    "trig": hx("#FF8A3D"),
    "run": hx("#22C55E"),
    "stop": hx("#EF4444"),
    "wait": hx("#F59E0B"),
    "remote": hx("#A78BFA"),
    "remote_dk": hx("#2A2150"),
    "ok": hx("#34D399"),
    "err": hx("#F43F5E"),
    "info": hx("#60A5FA"),
    # decoder field colours, identical for every protocol
    "f_start": hx("#34D399"),
    "f_addr": hx("#FB923C"),
    "f_ctrl": hx("#A78BFA"),
    "f_data": hx("#60A5FA"),
    "f_crc": hx("#2DD4BF"),
    "f_idle": hx("#64748B"),
    "f_err": hx("#F43F5E"),
    "black": hx("#000000"),
    "white": hx("#FFFFFF"),
}


def mix(a, b, t):
    return a * (1 - t) + b * t


def dim(c, t):
    """Colour c at brightness t over the screen background."""
    return mix(C["bg"], c, t)


# Fonts: pre-baked 4-bit alpha atlas, integer advances, tabular digits.

FONT_DIR = "/usr/share/fonts"
INTER = {
    "Medium": FONT_DIR + "/opentype/inter/Inter-Medium.otf",
    "SemiBold": FONT_DIR + "/opentype/inter/Inter-SemiBold.otf",
    "Bold": FONT_DIR + "/opentype/inter/Inter-Bold.otf",
}
MONO = FONT_DIR + "/truetype/firacode/FiraCode-Medium.ttf"
FALLBACK = FONT_DIR + "/truetype/dejavu/DejaVuSans.ttf"

CHARSET = "".join(chr(c) for c in range(0x20, 0x7F)) + "µ°±ΩΔσ·×→←↑↓✓…−≈—"


class Font:
    def __init__(self, path, size, tabular=True, track=0):
        if not os.path.exists(path):
            path = FALLBACK
        f = ImageFont.truetype(path, size)
        self.size = size
        self.track = track
        self.glyphs = {}
        digit_adv = max(f.getlength(d) for d in "0123456789")
        for ch in CHARSET:
            adv = f.getlength(ch)
            x0, y0, x1, y1 = f.getbbox(ch, anchor="ls")
            shift = 0
            if tabular and ch in "0123456789":
                shift = round((digit_adv - adv) / 2)
                adv = digit_adv
            if x1 > x0 and y1 > y0:
                im = Image.new("L", (x1 - x0, y1 - y0), 0)
                ImageDraw.Draw(im).text((-x0, -y0), ch, font=f, fill=255, anchor="ls")
                a = np.asarray(im, np.float32) / 255.0
                a = np.round(a * 15) / 15  # 4-bit coverage, as stored in the C atlas
            else:
                a = None
            self.glyphs[ch] = (a, x0 + shift, y0, int(round(adv)))
        hb = f.getbbox("H", anchor="ls")
        self.cap = hb[3] - hb[1]
        asc, desc = f.getmetrics()
        self.asc, self.desc = asc, desc

    def width(self, s):
        return sum(self.glyphs.get(ch, self.glyphs["?"])[3] + self.track for ch in s) - (self.track if s else 0)


class Font5x7:
    """The project's own bitmap font (target/font5x7.h), upper case only, cell 6x8."""

    def __init__(self, path):
        src = open(path).read()
        body = src[src.index("{", src.index("font[64][5]")) + 1:]
        nums = re.findall(r"0x[0-9a-fA-F]+|\d+", body)
        vals = [int(n, 0) for n in nums][: 64 * 5]
        self.cols = [vals[i * 5:(i + 1) * 5] for i in range(64)]
        self.cap = 7

    def width(self, s, scale=1):
        return len(s) * 6 * scale - scale


F = {}


def load_fonts():
    F["xs"] = Font(INTER["SemiBold"], 10, track=1)     # small caps labels
    F["s"] = Font(INTER["Medium"], 12)                 # body labels
    F["sb"] = Font(INTER["SemiBold"], 12)
    F["m"] = Font(INTER["SemiBold"], 15)               # values in lists
    F["l"] = Font(INTER["SemiBold"], 19)               # card values
    F["xl"] = Font(INTER["SemiBold"], 24)              # hero values
    F["xxl"] = Font(INTER["Bold"], 30)
    F["badge"] = Font(INTER["Bold"], 13)
    F["mono"] = Font(MONO, 12)
    F["mono_s"] = Font(MONO, 11)
    F["mono_m"] = Font(MONO, 14)
    F["px"] = Font5x7(os.path.join(ROOT, "target", "font5x7.h"))


# Canvas: the frame-buffer primitives

_corner_cache = {}


def corner_table(r):
    """Coverage of a quarter circle, r x r, 4x4 supersampled (a C table per radius)."""
    if r in _corner_cache:
        return _corner_cache[r]
    ss = 4
    t = np.zeros((r, r), np.float32)
    for y in range(r):
        for x in range(r):
            n = 0
            for sy in range(ss):
                for sx in range(ss):
                    px = x + (sx + 0.5) / ss
                    py = y + (sy + 0.5) / ss
                    if (px - r) ** 2 + (py - r) ** 2 <= r * r:
                        n += 1
            t[y, x] = n / (ss * ss)
    t = np.round(t * 15) / 15
    _corner_cache[r] = t
    return t


class Canvas:
    def __init__(self, bg=None):
        self.px = np.zeros((H, W, 3), np.float32)
        self.px[:] = C["bg"] if bg is None else bg
        self.clip = (0, 0, W, H)

    # basic
    def _clip(self, x0, y0, x1, y1):
        cx0, cy0, cx1, cy1 = self.clip
        return max(x0, cx0), max(y0, cy0), min(x1, cx1), min(y1, cy1)

    def fill(self, x, y, w, h, col, a=1.0):
        x0, y0, x1, y1 = self._clip(int(x), int(y), int(x + w), int(y + h))
        if x1 <= x0 or y1 <= y0:
            return
        if a >= 1:
            self.px[y0:y1, x0:x1] = col
        else:
            self.px[y0:y1, x0:x1] = self.px[y0:y1, x0:x1] * (1 - a) + col * a

    def blend_mask(self, x, y, m, col, a=1.0):
        h, w = m.shape
        x0, y0, x1, y1 = self._clip(int(x), int(y), int(x) + w, int(y) + h)
        if x1 <= x0 or y1 <= y0:
            return
        mm = m[y0 - int(y):y1 - int(y), x0 - int(x):x1 - int(x)][..., None] * a
        self.px[y0:y1, x0:x1] = self.px[y0:y1, x0:x1] * (1 - mm) + col * mm

    def add_mask(self, x, y, m, col, a=1.0):
        h, w = m.shape
        x0, y0, x1, y1 = self._clip(int(x), int(y), int(x) + w, int(y) + h)
        if x1 <= x0 or y1 <= y0:
            return
        mm = m[y0 - int(y):y1 - int(y), x0 - int(x):x1 - int(x)][..., None] * a
        self.px[y0:y1, x0:x1] = np.minimum(255, self.px[y0:y1, x0:x1] + col * mm)

    def hline(self, x0, x1, y, col, a=1.0, step=1, phase=0):
        for x in range(int(x0) + phase, int(x1) + 1, step):
            self.fill(x, y, 1, 1, col, a)

    def vline(self, x, y0, y1, col, a=1.0, step=1, phase=0):
        if step == 1:
            self.fill(x, min(y0, y1), 1, abs(y1 - y0) + 1, col, a)
            return
        for y in range(int(y0) + phase, int(y1) + 1, step):
            self.fill(x, y, 1, 1, col, a)

    def dashed_h(self, x0, x1, y, col, on=4, off=3, a=1.0):
        x = x0
        while x <= x1:
            self.fill(x, y, min(on, x1 - x + 1), 1, col, a)
            x += on + off

    def dashed_v(self, x, y0, y1, col, on=4, off=3, a=1.0):
        y = y0
        while y <= y1:
            self.fill(x, y, 1, min(on, y1 - y + 1), col, a)
            y += on + off

    def rect(self, x, y, w, h, col, a=1.0):
        self.fill(x, y, w, 1, col, a)
        self.fill(x, y + h - 1, w, 1, col, a)
        self.fill(x, y, 1, h, col, a)
        self.fill(x + w - 1, y, 1, h, col, a)

    def vgrad(self, x, y, w, h, c0, c1):
        for i in range(h):
            t = i / max(1, h - 1)
            self.fill(x, y + i, w, 1, mix(c0, c1, t))

    def hgrad(self, x, y, w, h, c0, c1):
        for i in range(w):
            t = i / max(1, w - 1)
            self.fill(x + i, y, 1, h, mix(c0, c1, t))

    # rounded shapes
    def rmask(self, w, h, r):
        m = np.ones((h, w), np.float32)
        r = min(r, w // 2, h // 2)
        if r > 0:
            t = corner_table(r)
            m[:r, :r] = t
            m[:r, w - r:] = t[:, ::-1]
            m[h - r:, :r] = t[::-1, :]
            m[h - r:, w - r:] = t[::-1, ::-1]
        return m

    def rrect(self, x, y, w, h, r, col, a=1.0):
        self.blend_mask(x, y, self.rmask(int(w), int(h), r), col, a)

    def rrect_outline(self, x, y, w, h, r, col, a=1.0, t=1):
        outer = self.rmask(int(w), int(h), r)
        inner = np.zeros_like(outer)
        inner[t:h - t, t:w - t] = self.rmask(int(w) - 2 * t, int(h) - 2 * t, max(0, r - t))
        self.blend_mask(x, y, np.clip(outer - inner, 0, 1), col, a)

    def rrect_grad(self, x, y, w, h, r, c0, c1):
        m = self.rmask(int(w), int(h), r)
        for i in range(h):
            t = i / max(1, h - 1)
            self.blend_mask(x, y + i, m[i:i + 1], mix(c0, c1, t))

    def circle(self, cx, cy, rad, col, a=1.0):
        d = int(math.ceil(rad * 2)) + 2
        yy, xx = np.mgrid[0:d, 0:d].astype(np.float32)
        ox, oy = cx - rad - 1, cy - rad - 1
        ix, iy = int(math.floor(ox)), int(math.floor(oy))
        dist = np.sqrt((xx + ix + 0.5 - cx) ** 2 + (yy + iy + 0.5 - cy) ** 2)
        m = np.clip(rad - dist + 0.5, 0, 1)
        self.blend_mask(ix, iy, m, col, a)

    def tri(self, pts, col, a=1.0):
        """Filled triangle (small icons), 4x4 supersampled coverage."""
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        x0, y0 = int(math.floor(min(xs))), int(math.floor(min(ys)))
        x1, y1 = int(math.ceil(max(xs))), int(math.ceil(max(ys)))
        w, h = x1 - x0 + 1, y1 - y0 + 1
        ss = 4
        yy, xx = np.mgrid[0:h * ss, 0:w * ss].astype(np.float32)
        xx = x0 + (xx + 0.5) / ss
        yy = y0 + (yy + 0.5) / ss

        def edge(p, q):
            return (q[0] - p[0]) * (yy - p[1]) - (q[1] - p[1]) * (xx - p[0])

        e0, e1, e2 = edge(pts[0], pts[1]), edge(pts[1], pts[2]), edge(pts[2], pts[0])
        inside = ((e0 >= 0) & (e1 >= 0) & (e2 >= 0)) | ((e0 <= 0) & (e1 <= 0) & (e2 <= 0))
        m = inside.reshape(h, ss, w, ss).mean(axis=(1, 3)).astype(np.float32)
        self.blend_mask(x0, y0, m, col, a)

    # lines
    def line(self, x0, y0, x1, y1, col, a=1.0):
        """Bresenham."""
        x0, y0, x1, y1 = int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx + dy
        while True:
            self.fill(x0, y0, 1, 1, col, a)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def wu_line(self, x0, y0, x1, y1, col, a=1.0):
        """Xiaolin Wu anti-aliased line (sparklines, icons)."""
        steep = abs(y1 - y0) > abs(x1 - x0)
        if steep:
            x0, y0, x1, y1 = y0, x0, y1, x1
        if x0 > x1:
            x0, x1, y0, y1 = x1, x0, y1, y0
        dx = x1 - x0
        g = (y1 - y0) / dx if dx else 1.0
        y = y0
        for x in range(int(round(x0)), int(round(x1)) + 1):
            fy = math.floor(y)
            f = y - fy
            if steep:
                self.fill(fy, x, 1, 1, col, a * (1 - f))
                self.fill(fy + 1, x, 1, 1, col, a * f)
            else:
                self.fill(x, fy, 1, 1, col, a * (1 - f))
                self.fill(x, fy + 1, 1, 1, col, a * f)
            y += g

    def polyline(self, pts, col, a=1.0):
        for p, q in zip(pts, pts[1:]):
            self.wu_line(p[0], p[1], q[0], q[1], col, a)

    # text
    def text(self, x, y, s, font, col, anchor="ls", a=1.0):
        """anchor: horizontal l/m/r, vertical s (baseline), m (middle of caps), t (cap top)."""
        if isinstance(font, str):
            font = F[font]
        if isinstance(font, Font5x7):
            return self.text5x7(x, y, s, col, 1, anchor, a)
        w = font.width(s)
        if anchor[0] == "m":
            x -= w // 2
        elif anchor[0] == "r":
            x -= w
        if anchor[1] == "m":
            y += font.cap // 2
        elif anchor[1] == "t":
            y += font.cap
        pen = int(x)
        for ch in s:
            g = font.glyphs.get(ch, font.glyphs["?"])
            m, ox, oy, adv = g
            if m is not None:
                self.blend_mask(pen + ox, int(y) + oy, m, col, a)
            pen += adv + font.track
        return pen

    def text5x7(self, x, y, s, col, scale=1, anchor="lt", a=1.0):
        fnt = F["px"]
        w = fnt.width(s, scale)
        if anchor[0] == "m":
            x -= w // 2
        elif anchor[0] == "r":
            x -= w
        if anchor[1] == "m":
            y -= (7 * scale) // 2
        elif anchor[1] == "s":
            y -= 7 * scale
        for i, ch in enumerate(s.upper()):
            c = ord(ch) - 0x20
            if c < 0 or c > 63:
                c = 0
            for cx in range(5):
                bits = fnt.cols[c][cx]
                for cy in range(7):
                    if bits >> cy & 1:
                        self.fill(x + i * 6 * scale + cx * scale, y + cy * scale, scale, scale, col, a)
        return x + w

    # output
    def save(self, name):
        p = np.clip(np.round(self.px), 0, 255).astype(np.uint16)
        r, g, b = p[..., 0] >> 3, p[..., 1] >> 2, p[..., 2] >> 3  # RGB565
        out = np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)], -1).astype(np.uint8)
        path = os.path.join(HERE, name)
        Image.fromarray(out, "RGB").save(path, optimize=True)
        print("wrote", path)


# Waveform rendering: per-column min/max spans, hit counts, halo


class Phosphor:
    """Hit-count buffer for one trace area (the C version: uint8 per pixel and channel)."""

    def __init__(self, x, y, w, h):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.hits = np.zeros((h, w), np.float32)

    def add(self, ys, xs_per_sample, x_start=0.0, weight_span=0.35):
        """ys: pixel rows (float, area coordinates) of consecutive samples.
        Each sample lands in column floor(x_start + i * xs_per_sample)."""
        cols = np.floor(x_start + np.arange(len(ys)) * xs_per_sample).astype(int)
        yi = np.round(ys).astype(int)
        prev = None
        for c in np.unique(cols):
            if c < 0 or c >= self.w:
                prev = yi[cols == c][-1] if np.any(cols == c) else prev
                continue
            seg = yi[cols == c]
            lo, hi = seg.min(), seg.max()
            if prev is not None:
                lo, hi = min(lo, prev), max(hi, prev)
            lo, hi = max(lo, 0), min(hi, self.h - 1)
            if hi >= lo:
                self.hits[lo:hi + 1, c] += weight_span
            for v in seg:
                if 0 <= v < self.h:
                    self.hits[v, c] += 1.0
            prev = seg[-1]

    def render(self, cv, col, ref, floor=0.42, halo=0.24):
        lit = self.hits > 0
        inten = np.where(lit, floor + (1 - floor) * np.clip(self.hits / ref, 0, 1), 0)
        # 1-px halo: lit pixels' neighbours that are not lit themselves
        nb = np.zeros_like(lit)
        nb[1:, :] |= lit[:-1, :]
        nb[:-1, :] |= lit[1:, :]
        nb[:, 1:] |= lit[:, :-1]
        nb[:, :-1] |= lit[:, 1:]
        ring = nb & ~lit
        cv.blend_mask(self.x, self.y, ring.astype(np.float32) * halo, col)
        cv.blend_mask(self.x, self.y, inten.astype(np.float32), col)


# Shared screen furniture

# Main screen geometry (see ui_concept.md, section 3)
TOP_H = 32
GX, GY, GW, GH = 14, 36, 640, 400      # 16 x 8 divisions of 40 x 50 px
DIV_X, DIV_Y = 40, 50
COL_X, COL_W = 670, 130                 # right context column
SLOT_Y0, SLOT_H = 34, 74                # six soft-key slots, FN-1..FN-6
BOT_Y, BOT_H = 440, 40


def grid(cv, x=GX, y=GY, w=GW, h=GH, nx=16, ny=8):
    cv.fill(x, y, w, h, C["grid_bg"])
    dx, dy = w // nx, h // ny
    # division dots every 5th pixel along each division line, centre cross solid-ish
    for i in range(1, nx):
        gx = x + i * dx
        if i == nx // 2:
            continue
        cv.vline(gx, y + 1, y + h - 2, C["grid_dot"], step=5, phase=0)
    for j in range(1, ny):
        gy = y + j * dy
        if j == ny // 2:
            continue
        cv.hline(x + 1, x + w - 2, gy, C["grid_dot"], step=5, phase=0)
    cx, cy = x + w // 2, y + h // 2
    cv.vline(cx, y, y + h - 1, C["grid_axis"], a=0.55, step=2)
    cv.hline(x, x + w - 1, cy, C["grid_axis"], a=0.55, step=2)
    for i in range(nx * 5):
        tx = x + i * dx // 5
        cv.fill(tx, cy - 2, 1, 5, C["grid_axis"], 0.8)
    for j in range(ny * 5):
        ty = y + j * dy // 5
        cv.fill(cx - 2, ty, 5, 1, C["grid_axis"], 0.8)
    cv.rect(x - 1, y - 1, w + 2, h + 2, C["border"])


def pill(cv, x, y, w, h, fill, text, font, tcol, r=None, a=1.0):
    cv.rrect(x, y, w, h, h // 2 if r is None else r, fill, a)
    cv.text(x + w // 2, y + h // 2, text, font, tcol, "mm")


def badge(cv, x, y, s, text, fill, tcol=None):
    cv.rrect(x, y, s, s, 5, fill)
    cv.text(x + s // 2, y + s // 2, text, "badge", C["black"] if tcol is None else tcol, "mm")


def value_unit(cv, x, y, val, unit, fv="l", fu="s", cv_col=None, cu_col=None, anchor="l", gap=3):
    """Big number, smaller dimmer unit, sharing one baseline."""
    vc = C["text"] if cv_col is None else cv_col
    uc = C["text2"] if cu_col is None else cu_col
    wv = F[fv].width(val)
    wu = F[fu].width(unit) if unit else 0
    tot = wv + (gap + wu if unit else 0)
    if anchor == "r":
        x -= tot
    elif anchor == "m":
        x -= tot // 2
    cv.text(x, y, val, fv, vc)
    if unit:
        cv.text(x + wv + gap, y, unit, fu, uc)
    return x + tot


def top_bar(cv, state="RUN", status="TRIG'D", mode_tab=None, trig_mode="AUTO"):
    cv.vgrad(0, 0, W, TOP_H, hx("#161D29"), hx("#0F141C"))
    cv.fill(0, TOP_H - 1, W, 1, C["border"])
    scol = {"RUN": C["run"], "STOP": C["stop"], "SINGLE": C["info"], "WAIT": C["wait"]}[state]
    pill(cv, 8, 6, 56, 20, scol, state, "badge", hx("#05130A") if state == "RUN" else C["black"], r=5)
    dotc = {"TRIG'D": C["run"], "AUTO": C["wait"], "WAIT": C["wait"], "STOP": C["stop"]}.get(status, C["text2"])
    cv.circle(76, 16, 3.2, dotc)
    xe = cv.text(84, 16, status, "sb", C["text"], "lm")
    if trig_mode:
        cv.text(xe + 6, 16, trig_mode, "xs", C["text3"], "lm")
    x = 150
    if mode_tab:
        x = mode_tab(cv, x)
    return x


def clock(cv, x=792, t="21:47"):
    cv.text(x, 16, t, "sb", C["text2"], "rm")


def record_minimap(cv, x, y, w, h, chans, total=4064, view=(428, 3628), trig=2028):
    cv.rrect(x, y, w, h, 4, C["panel_lo"])
    cv.rrect_outline(x, y, w, h, 4, C["border"])
    for data, col, lo, hi in chans:
        n = len(data)
        for c in range(w - 4):
            a0 = int(c * n / (w - 4))
            a1 = max(a0 + 1, int((c + 1) * n / (w - 4)))
            seg = data[a0:a1]
            y0 = y + 2 + (h - 4) * (1 - (seg.max() - lo) / (hi - lo))
            y1 = y + 2 + (h - 4) * (1 - (seg.min() - lo) / (hi - lo))
            cv.fill(x + 2 + c, int(y0), 1, max(1, int(y1) - int(y0) + 1), col, 0.85)
    vx0 = x + 2 + int(view[0] * (w - 4) / total)
    vx1 = x + 2 + int(view[1] * (w - 4) / total)
    cv.fill(x + 2, y + 1, vx0 - x - 2, h - 2, C["bg"], 0.55)
    cv.fill(vx1, y + 1, x + w - 2 - vx1, h - 2, C["bg"], 0.55)
    cv.rect(vx0, y, vx1 - vx0, h, C["text2"], 0.9)
    tx = x + 2 + int(trig * (w - 4) / total)
    cv.tri([(tx - 4, y - 1), (tx + 4, y - 1), (tx, y + 4)], C["trig"])


def ground_marker(cv, y, label, col):
    """Channel zero level: a tag on the left edge of the grid pointing right."""
    y = int(y)
    cv.rrect(0, y - 7, 11, 14, 3, col)
    cv.tri([(10, y - 7), (10, y + 7), (GX + 1, y)], col)
    cv.text5x7(3, y - 3, label, C["black"])


def trig_level_marker(cv, y, col):
    y = int(y)
    x = GX + GW + 1
    cv.tri([(x + 4, y - 7), (x + 4, y + 7), (x - 1, y)], col)
    cv.rrect(x + 3, y - 7, 12, 14, 3, col)
    cv.text5x7(x + 6, y - 3, "T", C["black"])


def trig_pos_marker(cv, x):
    x = int(x)
    cv.tri([(x - 6, GY), (x + 6, GY), (x, GY + 7)], C["trig"])


def edge_icon(cv, x, y, col, rising=True, s=10):
    """Rising-edge glyph drawn with lines: _/‾ with an arrow."""
    if rising:
        cv.fill(x, y + s, s // 2, 1, col)
        cv.fill(x + s // 2, y, 1, s + 1, col)
        cv.fill(x + s // 2, y, s // 2 + 1, 1, col)
        cv.tri([(x + s // 2 - 3, y + s // 2 + 1), (x + s // 2 + 4, y + s // 2 + 1), (x + s // 2 + 0.5, y + s // 2 - 4)], col)
    else:
        cv.fill(x, y, s // 2, 1, col)
        cv.fill(x + s // 2, y, 1, s + 1, col)
        cv.fill(x + s // 2, y + s, s // 2 + 1, 1, col)
        cv.tri([(x + s // 2 - 3, y + s // 2 - 1), (x + s // 2 + 4, y + s // 2 - 1), (x + s // 2 + 0.5, y + s // 2 + 4)], col)


def lock_icon(cv, x, y, col, s=1.0):
    cv.rrect(x, y + 6, 11, 9, 2, col)
    cv.rrect_outline(x + 2, y, 7, 10, 3, col, t=2)
    cv.fill(x + 5, y + 9, 1, 3, C["black"])


def link_icon(cv, x, y, col):
    cv.rrect_outline(x, y + 2, 9, 7, 3, col, t=2)
    cv.rrect_outline(x + 6, y + 2, 9, 7, 3, col, t=2)


def knob_icon(cv, x, y, col):
    cv.circle(x + 6, y + 6, 6, col)
    cv.circle(x + 6, y + 6, 4, C["panel_hi"])
    cv.fill(x + 6, y, 1, 4, col)


def channel_card(cv, x, y, w, h, num, col, val, unit, meta1, meta2, on=True, flagged=False):
    cv.rrect(x, y, w, h, 6, C["panel"])
    if flagged is not False:
        cv.rrect_outline(x, y, w, h, 6, flagged if not isinstance(flagged, bool) else C["remote"], t=2)
    if not on:
        cv.rrect_outline(x + 6, y + 8, 22, 22, 5, C["text3"])
        cv.text(x + 17, y + 19, num, "badge", C["text3"], "mm")
        return
    badge(cv, x + 6, y + 8, 22, num, col)
    value_unit(cv, x + 36, y + 26, val, unit, "l", "sb")
    cv.text(x + w - 8, y + 16, meta1, "xs", C["text2"], "rm")
    cv.text(x + w - 8, y + 29, meta2, "xs", C["text2"], "rm")


def bottom_strip(cv, flag=None):
    y, h = BOT_Y + 1, BOT_H - 3
    channel_card(cv, 2, y, 152, h, "1", C["ch1"], "1.00", "V", "DC 10×", "BW FULL",
                 flagged=(C["ch1"] if flag == "ch1sel" else flag == "ch1"))
    channel_card(cv, 158, y, 152, h, "2", C["ch2"], "2.00", "V", "DC 10×", "BW 20M", flagged=(flag == "ch2"))
    channel_card(cv, 314, y, 36, h, "M", C["math"], "", "", "", "", on=False)
    # horizontal
    x = 354
    cv.rrect(x, y, 150, h, 6, C["panel"])
    if flag == "h":
        cv.rrect_outline(x, y, 150, h, 6, C["remote"], t=2)
    badge(cv, x + 6, y + 8, 22, "H", hx("#CBD5E1"))
    value_unit(cv, x + 36, y + 26, "200", "µs", "l", "sb")
    cv.text(x + 142, y + 16, "1 MS/s", "xs", C["text2"], "rm")
    tx = x + 142 - F["xs"].width("0.000 s")
    cv.tri([(tx - 9, y + 23), (tx - 3, y + 23), (tx - 6, y + 28)], C["trig"])
    cv.text(x + 142, y + 29, "0.000 s", "xs", C["text2"], "rm")
    # trigger
    x = 508
    cv.rrect(x, y, 158, h, 6, C["panel"])
    if flag == "t":
        cv.rrect_outline(x, y, 158, h, 6, C["remote"], t=2)
    badge(cv, x + 6, y + 8, 22, "T", C["trig"])
    edge_icon(cv, x + 35, y + 13, C["ch1"], True, 11)
    value_unit(cv, x + 52, y + 26, "0.80", "V", "l", "sb")
    cv.text(x + 150, y + 16, "EDGE", "xs", C["text2"], "rm")
    cv.text(x + 150, y + 29, "DC", "xs", C["text2"], "rm")


# Synthetic signals (8-bit, 25 counts per division, like the real ADC path)


def adc(volts, vdiv, pos_div, rng, noise=0.6):
    counts = volts / vdiv * 25 + pos_div * 25 + rng.normal(0, noise, len(volts))
    return np.clip(np.round(counts), -128, 127)


def counts_to_y(counts, y_center=GY + GH / 2):
    return y_center - counts * 2.0 - GY       # 2 px per count, area coordinates


def main_signals(seed, jitter=0.0):
    rng = np.random.default_rng(seed)
    n = 4064
    dt = 1e-6                                       # 200 us/div -> 1 us per sample
    t = (np.arange(n) - 2028) * dt + jitter
    f1 = 1250.0
    # CH1 sine, trigger at 0.80 V rising -> shift so that the crossing sits at t = 0
    amp = 1.62
    ph = math.asin(0.80 / amp)
    s1 = amp * np.sin(2 * math.pi * f1 * t + ph)
    ch1 = adc(s1, 1.0, 1.9, rng, 0.38)
    # CH2 PWM 10 kHz whose duty follows the sine (the sine, encoded)
    fc = 10000.0
    duty = 0.5 + 0.4 * np.sin(2 * math.pi * f1 * t + ph)
    phase = (t * fc) % 1.0
    lvl = np.where(phase < duty, 4.98, 0.03)
    ch2 = adc(lvl, 2.0, -2.2, rng, 0.42)
    return ch1, ch2


def draw_main_traces(cv, records=6):
    ph1 = Phosphor(GX, GY, GW, GH)
    ph2 = Phosphor(GX, GY, GW, GH)
    for k in range(records):
        ch1, ch2 = main_signals(100 + k, jitter=(k - records / 2) * 0.15e-6)
        sl = slice(428, 428 + 3200)
        ph2.add(counts_to_y(ch2[sl]), 0.2)
        ph1.add(counts_to_y(ch1[sl]), 0.2)
    ph2.render(cv, C["ch2"], ref=records * 2.2)
    ph1.render(cv, C["ch1"], ref=records * 2.2)


def measure_column(cv, items, x=COL_X, focus=None):
    rng = np.random.default_rng(7)
    for k, (chan, label, val, unit, sub) in enumerate(items):
        y = SLOT_Y0 + k * SLOT_H
        col = C["ch1"] if chan == 1 else C["ch2"]
        cv.rrect(x, y, COL_W - 2, SLOT_H - 3, 6, C["panel"])
        cv.fill(x, y + 8, 3, SLOT_H - 19, col)
        cv.text(x + 10, y + 15, ("CH%d " % chan) + label, "xs", C["text2"], "lm")
        value_unit(cv, x + 10, y + 42, val, unit, "l", "s")
        # sparkline: last 48 measurements
        vals = np.cumsum(rng.normal(0, 1, 40))
        vals = (vals - vals.min()) / max(1e-6, (vals.max() - vals.min()))
        pts = [(x + 10 + i * 1.2, y + 64 - v * 9) for i, v in enumerate(vals)]
        cv.polyline(pts, col, 0.55)
        cv.text(x + COL_W - 10, y + 62, sub, "xs", C["text3"], "rs")


MEASURES = [
    (1, "FREQ", "1.2500", "kHz", "±0.01%"),
    (1, "PK-PK", "3.24", "V", "σ 9 mV"),
    (1, "RMS", "1.146", "V", "AC+DC"),
    (2, "FREQ", "10.000", "kHz", "±0.01%"),
    (2, "+WIDTH", "50.0", "µs", "10…90"),
    (2, "HIGH", "4.98", "V", "LOW 0.03"),
]


def main_screen(cv, flag=None):
    def tab(cv, x):
        ch1, ch2 = main_signals(100)
        record_minimap(cv, 178, 6, 220, 20, [(ch1, C["ch1"], -128, 128), (ch2, C["ch2"], -128, 128)])
        cv.text(410, 16, "4k", "sb", C["text"], "lm")
        cv.text(430, 16, "NORMAL", "xs", C["text2"], "lm")
        cv.text(492, 16, "31 wfm/s", "xs", C["text3"], "lm")
        return 560

    top_bar(cv, "RUN", "TRIG'D", tab)
    grid(cv)
    cv.clip = (GX, GY, GX + GW, GY + GH)
    draw_main_traces(cv)
    cv.clip = (0, 0, W, H)
    trig_pos_marker(cv, GX + GW // 2)
    ground_marker(cv, GY + GH / 2 - 1.9 * 50, "1", C["ch1"])
    ground_marker(cv, GY + GH / 2 + 2.2 * 50, "2", C["ch2"])
    trig_level_marker(cv, GY + GH / 2 - (1.9 + 0.8) * 50, C["ch1"])
    bottom_strip(cv, flag)
    measure_column(cv, MEASURES)


# Screens


def screen_main():
    cv = Canvas()
    main_screen(cv)
    clock(cv)
    cv.save("01_main_two_channels.png")


# Remote-control overlay


def remote_badge(cv, x, client="USB", rate="38 cmd/s", locked=True, y=5):
    """Top-bar indicator: who is in control, how busy, whether the panel is locked."""
    w = 112
    cv.rrect(x, y, w, 22, 6, C["remote"])
    if locked:
        lock_icon(cv, x + 7, y + 2, hx("#1B1240"))
    cv.text(x + 24, y + 11, "REMOTE", "badge", hx("#1B1240"), "lm")
    cv.text(x + w - 7, y + 11, client, "xs", hx("#1B1240"), "rm")
    cv.text(x - 8, y + 11, rate, "xs", C["remote"], "rm")


TICKER = [
    # (t, client, command, result kind, result text, duration)
    ("+0.000", "USB", ":TIMebase:SCALe 200e-6", "ok", "OK", "0.9 ms"),
    ("+0.004", "USB", ":CHAN2:SCALe 2", "ok", "OK", "1.2 ms"),
    ("+0.006", "ETH", ":MEASure:FREQuency? CHAN1", "val", "1.25003E+03", "0.3 ms"),
    ("+0.011", "USB", ":CHAN3:SCALe 1", "err", "ERR -114 no CHAN3", "0.1 ms"),
    ("+0.019", "USB", ":WAVeform:DATA? CHAN1,CHAN2  ×24", "val", "8 128 B each", "3.8 ms"),
    ("+0.020", "USB", ":TRIGger:LEVel 0.80", "ok", "OK", "0.7 ms"),
]


def ticker(cv, x, y, w, lines=TICKER, title_right="FRONT PANEL LOCKED"):
    row = 15
    h = 20 + row * len(lines) + 4
    # translucent backdrop: 82 % of a dark violet-black over the waveform
    cv.fill(x, y, w, h, hx("#08070F"), 0.82)
    cv.fill(x, y, w, 1, C["remote"], 0.7)
    cv.fill(x, y, 3, h, C["remote"])
    xe = cv.text(x + 12, y + 10, "REMOTE COMMANDS", "xs", C["remote"], "lm")
    cv.text(xe + 12, y + 10, "USB host  ·  ETH 192.168.4.20 (read only)", "xs", C["text2"], "lm")
    lock_icon(cv, x + w - 16, y + 3, C["remote"])
    cv.text(x + w - 22, y + 10, title_right, "xs", C["remote"], "rm")
    for i, (t, cl, cmd, kind, res, dur) in enumerate(lines):
        yy = y + 20 + i * row
        newest = i == len(lines) - 1
        age = (len(lines) - 1 - i) / max(1, len(lines) - 1)     # 0 newest .. 1 oldest
        ta = 1.0 - 0.45 * age
        if newest:
            cv.fill(x + 3, yy, w - 3, row, C["remote_dk"], 0.9)
        cv.text(x + 12, yy + 8, t, "mono_s", C["text3"], "lm", a=ta)
        tagc = C["remote"] if cl == "USB" else C["f_crc"]
        cv.rrect(x + 62, yy + 2, 32, 12, 3, dim(tagc, 0.28), ta)
        cv.text(x + 78, yy + 8, cl, "xs", tagc, "mm", a=ta)
        cv.text(x + 102, yy + 8, cmd, "mono", C["text"] if newest else C["text2"], "lm", a=ta)
        rc = {"ok": C["ok"], "err": C["err"], "val": C["ch2"]}[kind]
        rx = x + 390
        if kind == "val":
            cv.text(rx, yy + 8, "→", "s", rc, "lm", a=ta)
            cv.text(rx + 16, yy + 8, res, "mono", rc, "lm", a=ta)
        elif kind == "err":
            cv.rrect(rx, yy + 2, F["mono"].width(res) + 10, 12, 3, dim(rc, 0.3), ta)
            cv.text(rx + 5, yy + 8, res, "mono", rc, "lm", a=ta)
        else:
            cv.text(rx, yy + 8, "✓ " + res, "sb", rc, "lm", a=ta)
        cv.text(x + w - 10, yy + 8, dur, "mono_s", C["text3"], "rm", a=ta)
    return h


def screen_remote():
    cv = Canvas()
    main_screen(cv, flag="t")
    # top bar: remote badge replaces the clock area
    remote_badge(cv, 680, "USB")
    # violet hairline under the top bar and around the screen: "someone else is driving"
    cv.fill(0, TOP_H - 1, W, 1, C["remote"], 0.8)
    cv.rect(0, 0, W, H, C["remote"], 0.9)
    cv.rect(1, 1, W - 2, H - 2, C["remote"], 0.35)
    # ticker docked at the emptier (lower) edge of the grid
    lines = TICKER[2:]
    h = 20 + 15 * len(lines) + 4
    ticker(cv, GX, GY + GH - h, GW, lines)
    cv.save("02_remote_overlay.png")


def screen_remote_toast():
    cv = Canvas()
    main_screen(cv, flag=None)
    remote_badge(cv, 680, "USB")
    cv.fill(0, TOP_H - 1, W, 1, C["remote"], 0.8)
    cv.rect(0, 0, W, H, C["remote"], 0.9)
    cv.rect(1, 1, W - 2, H - 2, C["remote"], 0.35)
    # collapsed ticker: one line, newest command only
    lines = TICKER[-1:]
    ticker(cv, GX, GY + GH - 39, GW, lines)
    # toast after a front-panel key press while locked
    tw, th = 420, 74
    tx, ty = GX + (GW - tw) // 2, GY + 150
    cv.rrect(tx + 3, ty + 4, tw, th, 10, C["black"], 0.5)     # cheap drop shadow
    cv.rrect(tx, ty, tw, th, 10, hx("#17132B"))
    cv.rrect_outline(tx, ty, tw, th, 10, C["remote"], t=2)
    lock_icon(cv, tx + 18, ty + 16, C["remote"])
    cv.text(tx + 40, ty + 25, "Front panel is locked", "m", C["text"], "lm")
    cv.text(tx + 40, ty + 45, "USB host is in control since 21:31 (16 min).", "s", C["text2"], "lm")
    cv.text(tx + 40, ty + 62, "Press RUN/STOP three times to take over.", "s", C["remote"], "lm")
    for i in range(3):
        cv.circle(tx + tw - 50 + i * 14, ty + 25, 4, C["remote"] if i == 0 else C["text3"])
    cv.save("02b_remote_locked_toast.png")


# Soft-key menu (right column), CH1 menu as example


def segmented(cv, x, y, w, opts, sel, col):
    h = 18
    cv.rrect(x, y, w, h, 5, C["panel_lo"])
    sw = w / len(opts)
    for i, o in enumerate(opts):
        if i == sel:
            cv.rrect(int(x + i * sw + 1), y + 1, int(sw) - 2, h - 2, 4, col)
            cv.text(int(x + i * sw + sw / 2), y + h // 2, o, "xs", C["black"], "mm")
        else:
            cv.text(int(x + i * sw + sw / 2), y + h // 2, o, "xs", C["text2"], "mm")


def menu_column(cv, title, col, items, focus=None):
    # title lives in the top bar above the column
    cv.fill(COL_X - 4, 0, W - COL_X + 4, TOP_H - 1, C["panel_hi"])
    cv.fill(COL_X - 4, TOP_H - 3, W - COL_X + 4, 2, col)
    cv.text(COL_X + 6, 16, title, "m", C["text"], "lm")
    cv.text(W - 8, 16, "MENU", "xs", C["text3"], "rm")
    for k, it in enumerate(items):
        y = SLOT_Y0 + k * SLOT_H
        x = COL_X
        foc = focus == k
        cv.rrect(x, y, COL_W - 2, SLOT_H - 3, 6, C["panel_hi"] if foc else C["panel"])
        if foc:
            cv.rrect_outline(x, y, COL_W - 2, SLOT_H - 3, 6, col, t=2)
        # notch pointing at the physical key FN-(k+1)
        cv.tri([(W - 1, y + SLOT_H // 2 - 6), (W - 1, y + SLOT_H // 2 + 6), (W - 7, y + SLOT_H // 2)], C["text3"] if not foc else col)
        cv.text(x + 10, y + 14, it["label"], "xs", C["text2"], "lm")
        cv.text(x + COL_W - 14, y + 14, "F%d" % (k + 1), "xs", C["text3"], "rm")
        if it["kind"] == "seg":
            cv.text(x + 10, y + 36, it["value"], "l", C["text"], "lm")
            segmented(cv, x + 8, y + 48, COL_W - 18, it["opts"], it["sel"], col)
        elif it["kind"] == "knob":
            value_unit(cv, x + 10, y + 44, it["value"], it["unit"], "l", "s")
            knob_icon(cv, x + COL_W - 30, y + 32, col if foc else C["text3"])
            cv.text(x + 10, y + 60, it["hint"], "xs", C["text3"], "lm")
        elif it["kind"] == "toggle":
            cv.text(x + 10, y + 40, it["value"], "l", C["text"], "lm")
            tw = 30
            tx, ty = x + COL_W - 18 - tw, y + 32
            on = it["on"]
            cv.rrect(tx, ty, tw, 16, 8, col if on else C["panel_lo"])
            cv.circle(tx + (tw - 8 if on else 8), ty + 8, 6, C["white"] if on else C["text3"])
            cv.text(x + 10, y + 60, it["hint"], "xs", C["text3"], "lm")
        elif it["kind"] == "page":
            cv.text(x + 10, y + 40, it["value"], "m", C["text"], "lm")
            cv.text(x + 10, y + 60, it["hint"], "xs", C["text3"], "lm")


def screen_menu():
    cv = Canvas()
    main_screen(cv, flag="ch1sel")
    cv.fill(COL_X, TOP_H, W - COL_X, H - TOP_H, C["bg"])
    items = [
        dict(label="COUPLING", kind="seg", value="DC", opts=["DC", "AC", "GND"], sel=0),
        dict(label="BANDWIDTH", kind="seg", value="Full", opts=["FULL", "20M"], sel=0),
        dict(label="PROBE", kind="seg", value="10×", opts=["1×", "10×", "100×"], sel=1),
        dict(label="OFFSET", kind="knob", value="+1.90", unit="div", hint="push: zero"),
        dict(label="INVERT", kind="toggle", value="Off", on=False, hint="F5 toggles"),
        dict(label="MORE", kind="page", value="Label, unit", hint="page 1 / 2"),
    ]
    menu_column(cv, "Channel 1", C["ch1"], items, focus=3)
    cv.save("03_main_menu_ch1.png")


# Analyzer: shared furniture

FIELD = {"start": "f_start", "addr": "f_addr", "ctrl": "f_ctrl", "data": "f_data", "crc": "f_crc",
         "idle": "f_idle", "err": "f_err", "ack": "f_start"}


def field(cv, x0, x1, y, h, kind, text="", font="mono_s"):
    col = C[FIELD[kind]]
    x0i = int(round(x0))
    w = int(round(x1)) - x0i
    if w < 2:
        return
    r = min(4, w // 2, h // 2)
    cv.rrect(x0i, y, w, h, r, dim(col, 0.24))
    cv.rrect_outline(x0i, y, w, h, r, col, 0.9)
    if text:
        for t in ((text,) if isinstance(text, str) else text):
            if F[font].width(t) <= w - 6:
                cv.text(x0i + w // 2, y + h // 2, t, font, mix(col, C["white"], 0.6), "mm")
                break


def lane_bg(cv, x, y, w, h, label=None, right=None):
    cv.rrect(x, y, w, h, 6, C["grid_bg"])
    cv.rrect_outline(x, y, w, h, 6, C["border"])
    if label:
        cv.text(x + 10, y + 11, label, "xs", C["text2"], "lm")
    if right:
        cv.text(x + w - 10, y + 11, right, "xs", C["text3"], "rm")


GUT = 58   # right gutter of analyzer lanes for level labels


def gutter_labels(cv, xr, items):
    """Level labels in the lane's right gutter: (y, main text, optional second line)."""
    for y, a, b in items:
        y = int(y)
        cv.fill(xr - GUT - 1, y, 5, 1, C["text3"])
        cv.text(xr - GUT + 8, y if b is None else y - 5, a, "xs", C["text2"], "lm")
        if b:
            cv.text(xr - GUT + 8, y + 6, b, "xs", C["text3"], "lm")


def stat_tile(cv, x, y, w, h, label, val, unit="", sub=None, vcol=None, scol=None):
    cv.rrect(x, y, w, h, 6, C["panel"])
    cv.text(x + 10, y + 13, label, "xs", C["text2"], "lm")
    value_unit(cv, x + 10, y + 38, val, unit, "l", "s", vcol)
    if sub:
        cv.text(x + 10, y + 53, sub, "xs", C["text3"] if scol is None else scol, "lm")


def analyzer_tab(proto, sources, info, info_col=None):
    def tab(cv, x):
        x = 190
        cv.rrect_outline(x, 6, 70, 20, 5, C["text3"])
        cv.text(x + 35, 16, "ANALYZE", "xs", C["text2"], "mm")
        x += 80
        x = cv.text(x, 16, proto, "m", C["text"], "lm") + 8
        for num, col in sources:
            badge_small(cv, x, 7, num, col)
            x += 22
        cv.text(x + 6, 16, info, "xs", C["text2"] if info_col is None else info_col, "lm")
        return x
    return tab


def badge_small(cv, x, y, num, col):
    cv.rrect(x, y, 18, 18, 4, col)
    cv.text(x + 9, y + 9, num, "xs", C["black"], "mm")


def check_icon(cv, x, y, col):
    cv.wu_line(x, y + 4, x + 3, y + 7, col)
    cv.wu_line(x + 3, y + 7, x + 9, y, col)
    cv.wu_line(x, y + 5, x + 3, y + 8, col, 0.6)
    cv.wu_line(x + 3, y + 8, x + 9, y + 1, col, 0.6)


def softkey_column(cv, title, col, items, focus=0):
    cv.fill(COL_X - 4, 0, W - COL_X + 4, TOP_H - 1, C["panel_hi"])
    cv.fill(COL_X - 4, TOP_H - 3, W - COL_X + 4, 2, col)
    cv.text(COL_X + 6, 16, title, "m", C["text"], "lm")
    for k, (label, value, hint) in enumerate(items):
        y = SLOT_Y0 + k * SLOT_H
        foc = k == focus
        cv.rrect(COL_X, y, COL_W - 2, SLOT_H - 3, 6, C["panel_hi"] if foc else C["panel"])
        if foc:
            cv.rrect_outline(COL_X, y, COL_W - 2, SLOT_H - 3, 6, col, t=2)
        cv.tri([(W - 1, y + SLOT_H // 2 - 6), (W - 1, y + SLOT_H // 2 + 6), (W - 7, y + SLOT_H // 2)],
               col if foc else C["text3"])
        cv.text(COL_X + 10, y + 14, label, "xs", C["text2"], "lm")
        cv.text(COL_X + COL_W - 14, y + 14, "F%d" % (k + 1), "xs", C["text3"], "rm")
        cv.text(COL_X + 10, y + 38, value, "m", C["text"], "lm")
        if hint:
            cv.text(COL_X + 10, y + 57, hint, "xs", C["text3"], "lm")


# WS2812 synthetic stream

WS_N = 32
WS_SEL = 21


def ws_pixels():
    out = []
    for i in range(WS_N):
        hue = (0.0 + i / WS_N * 0.92) % 1.0
        r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
        br = 0.40
        d = 23 - i                       # a bright "comet" travelling up the strip
        if 0 <= d < 8:
            br = max(br, 1.0 - d * 0.085)
            wht = max(0.0, 0.75 - d * 0.3)
            r, g, b = r + (1 - r) * wht, g + (1 - g) * wht, b + (1 - b) * wht
        if i > 26:
            br = 0.40 * (1 - (i - 26) * 0.17)
        out.append(tuple(int(round(255 * br * v)) for v in (r, g, b)))
    return out


def ws_bits(pixels):
    bits = []
    for r, g, b in pixels:
        for byte in (g, r, b):                       # GRB on the wire, MSB first
            for k in range(7, -1, -1):
                bits.append(byte >> k & 1)
    return bits


def ws_timing(bits, seed=5):
    rng = np.random.default_rng(seed)
    hi = np.where(np.array(bits) == 1,
                  np.clip(0.79 + rng.normal(0, 0.012, len(bits)), 0.76, 0.83),
                  np.clip(0.39 + rng.normal(0, 0.011, len(bits)), 0.36, 0.42))
    per = 1.25 + rng.normal(0, 0.004, len(bits))
    starts = np.concatenate([[0.0], np.cumsum(per)[:-1]])
    return starts, hi, per


def ws_wave(starts, hi, t, rng):
    """Analogue level at times t (us): sum of smooth edges, a little ringing, noise."""
    v = np.zeros_like(t)
    tau = 0.006
    for s, h in zip(starts, hi):
        if s > t[-1] + 0.1 or s + 1.3 < t[0] - 0.1:
            continue
        for te, sg in ((s, 1), (s + h, -1)):
            x = (t - te) / tau
            v += sg / (1 + np.exp(-np.clip(x, -50, 50)))
            dtr = np.maximum(t - te, 0)
            ring = np.where(t > te, np.exp(-dtr / 0.018) * np.sin(2 * math.pi * dtr / 0.03), 0)
            v += sg * 0.05 * ring
    volts = 0.05 + 4.9 * v
    return volts / 1.0 * 25 - 62 + rng.normal(0, 0.7, len(t))   # 1 V/div, position -2.5 div


def norm_color(p):
    m = max(p)
    if m == 0:
        return np.array([26, 34, 48], np.float32), 0.0
    return np.array([255 * v / m for v in p], np.float32), m / 255


_glow = {}


def glow_sprite(r):
    if r not in _glow:
        d = 2 * r + 1
        yy, xx = np.mgrid[0:d, 0:d].astype(np.float32)
        dist = np.sqrt((xx - r) ** 2 + (yy - r) ** 2) / r
        a = np.clip(1 - dist, 0, 1) ** 2
        _glow[r] = np.round(a * 15) / 15
    return _glow[r]


def led(cv, cx, cy, p, size=16, glow=14, scaled=True):
    col, br = norm_color(p)
    if not scaled:
        col = np.array(p, np.float32)
    if br > 0:
        g = glow_sprite(glow)
        cv.add_mask(cx - glow, cy - glow, g, col, 0.30 + 0.35 * br)
    cv.rrect(cx - size // 2, cy - size // 2, size, size, 4, col if br > 0 else C["panel_hi"])
    if br > 0:
        cv.rrect(cx - size // 2 + 3, cy - size // 2 + 2, size // 2 - 1, 3, 1, C["white"], 0.35)
    else:
        cv.rrect_outline(cx - size // 2, cy - size // 2, size, size, 4, C["border"])


def hist_bars(cv, x, y, w, h, values, lo, hi, nbins, col, spec=None, logx=False):
    if logx:
        v = np.log10(np.asarray(values))
        lo, hi = math.log10(lo), math.log10(hi)
    else:
        v = np.asarray(values)
    hist, _ = np.histogram(v, bins=nbins, range=(lo, hi))
    if spec:
        for (a, b, sc) in spec:
            xa = x + int((a - lo) / (hi - lo) * w)
            xb = x + int((b - lo) / (hi - lo) * w)
            cv.fill(xa, y, xb - xa, h, sc, 0.12)
            cv.dashed_v(xa, y, y + h - 1, sc, 2, 2, 0.6)
            cv.dashed_v(xb, y, y + h - 1, sc, 2, 2, 0.6)
    mx = max(1, hist.max())
    bw = w / nbins
    for i, c in enumerate(hist):
        if c == 0:
            continue
        bh = max(2, int(round(math.sqrt(c / mx) * (h - 2))))
        cv.fill(int(x + i * bw), y + h - bh, max(1, int(bw) - 1), bh, col, 0.9)
    cv.fill(x, y + h, w, 1, C["border"])


# WS2812 analyzer screen


def screen_ws2812():
    cv = Canvas()
    pixels = ws_pixels()
    bits = ws_bits(pixels)
    starts, hi, per = ws_timing(bits)
    rng = np.random.default_rng(11)

    top_bar(cv, "RUN", "TRIG'D", analyzer_tab("WS2812", [("1", C["ch1"])], "GRB  ·  auto-detected"), trig_mode=None)
    # capture status on the right of the top bar
    cv.text(668, 16, "STITCHED 26/26", "xs", C["text2"], "rm")
    cv.rrect(676, 11, 60, 10, 3, C["panel_lo"])
    cv.rrect(676, 11, 60, 10, 3, C["ok"], 0.85)
    clock(cv)

    # zoom lane: 28 bits around the selected pixel, 10 ns per sample
    LX, LY, LW, LH = 12, 38, 776, 120
    lane_bg(cv, LX, LY, LW, LH, "CH1  ·  PIXEL %d  ·  10 ns/sample" % WS_SEL, "threshold 2.50 V ± 0.40 V  ·  1.25 µs per bit")
    b0 = WS_SEL * 24 - 2
    t0 = starts[b0]
    span = 28 * 1.25
    t = np.arange(0, span, 0.01) + t0
    counts = ws_wave(starts, hi, t, rng)
    y_hi, y_lo = LY + 26, LY + 70
    # threshold and hysteresis band
    ymid = (y_hi + y_lo) // 2
    cv.fill(LX + 1, ymid - 5, LW - 2, 11, C["ch1"], 0.05)
    cv.dashed_h(LX + 4, LX + LW - 5, ymid, C["ch1"], 3, 4, 0.35)
    ph = Phosphor(LX + 1, LY + 1, LW - 2, LH - 2)
    ys = y_hi + (counts - counts.max() + 2) * 0 + (1 - (counts - (-60)) / (125)) * (y_lo - y_hi) - (LY + 1)
    ph.add(ys, (LW - 2) / len(t))
    ph.render(cv, C["ch1"], ref=3.0)
    pxb = (LW - 2) / 28.0

    def bx(tt):
        return LX + 1 + (tt - t0) / span * (LW - 2)

    # bit cells and values
    yb = LY + 78
    for k in range(28):
        i = b0 + k
        x0 = bx(starts[i])
        x1 = bx(starts[i] + per[i])
        cv.vline(int(x0), LY + 22, yb - 2, C["border"], 0.6)
        v = bits[i]
        inside = 2 <= k < 26
        kind = "data" if inside else "idle"
        cv.rrect(int(x0) + 1, yb, int(x1 - x0) - 2, 14, 3, dim(C[FIELD[kind]], 0.30 if v else 0.14))
        cv.text(int((x0 + x1) / 2), yb + 7, str(v), "mono_s", mix(C[FIELD[kind]], C["white"], 0.55) if v else C["text3"], "mm")
    # bytes G R B
    yb2 = yb + 18
    names = ("G", "R", "B")
    tint = (hx("#4ADE80"), hx("#F87171"), hx("#60A5FA"))
    p = pixels[WS_SEL]
    vals = (p[1], p[0], p[2])
    for j in range(3):
        i0 = WS_SEL * 24 + j * 8
        x0 = bx(starts[i0])
        x1 = bx(starts[i0 + 7] + per[i0 + 7])
        col = tint[j]
        cv.rrect(int(x0) + 1, yb2, int(x1 - x0) - 2, 18, 4, dim(col, 0.22))
        cv.rrect_outline(int(x0) + 1, yb2, int(x1 - x0) - 2, 18, 4, col, 0.9)
        cv.text(int((x0 + x1) / 2), yb2 + 9, "%s  0x%02X  %d" % (names[j], vals[j], vals[j]), "mono", mix(col, C["white"], 0.5), "mm")
    # neighbours (partial bytes)
    cv.text(LX + 30, yb2 + 9, "px %d" % (WS_SEL - 1), "xs", C["text3"], "mm")
    cv.text(LX + LW - 30, yb2 + 9, "px %d" % (WS_SEL + 1), "xs", C["text3"], "mm")
    # dimension marker on the first '1' bit of the pixel: T1H
    for k in range(2, 26):
        if bits[b0 + k]:
            i = b0 + k
            break
    xa, xb = bx(starts[i]), bx(starts[i] + hi[i])
    yd = LY + 20
    cv.fill(int(xa), yd, int(xb - xa) + 1, 1, C["text"], 0.8)
    cv.fill(int(xa), yd - 3, 1, 7, C["text"], 0.8)
    cv.fill(int(xb), yd - 3, 1, 7, C["text"], 0.8)
    cv.text(int(xb) + 6, yd + 1, "T1H %.2f µs" % hi[i], "xs", C["text"], "lm")
    for k in range(2, 26):
        if not bits[b0 + k] and k > 8:
            i = b0 + k
            break
    xa, xb = bx(starts[i]), bx(starts[i] + hi[i])
    cv.fill(int(xa), yd, int(xb - xa) + 1, 1, C["text2"], 0.8)
    cv.fill(int(xa), yd - 3, 1, 7, C["text2"], 0.8)
    cv.fill(int(xb), yd - 3, 1, 7, C["text2"], 0.8)
    cv.text(int(xb) + 6, yd + 1, "T0H %.2f µs" % hi[i], "xs", C["text2"], "lm")

    # frame barcode: one pixel column per bit, segment per LED
    SX, PITCH = 16, 24
    by0, by1 = 168, 184
    xa_z = bx(starts[WS_SEL * 24])
    xb_z = bx(starts[WS_SEL * 24 + 23] + per[WS_SEL * 24 + 23])
    sx0 = SX + PITCH * WS_SEL
    # magnifier funnel from the zoom lane to the selected segment
    for yy in range(LY + LH, by0 - 1):
        f = (yy - (LY + LH)) / (by0 - 1 - (LY + LH))
        a = xa_z + (sx0 - xa_z) * f
        b = xb_z + (sx0 + PITCH - xb_z) * f
        cv.fill(int(a), yy, int(b - a), 1, C["white"], 0.06)
    cv.wu_line(xa_z, LY + LH, sx0, by0 - 1, C["white"], 0.35)
    cv.wu_line(xb_z, LY + LH, sx0 + PITCH, by0 - 1, C["white"], 0.35)
    for i in range(WS_N):
        col, br = norm_color(pixels[i])
        for b in range(24):
            v = bits[i * 24 + b]
            hgt = 14 if v else 5
            cv.fill(SX + i * PITCH + b, by1 - hgt, 1, hgt, col, 0.9 if br > 0 else 0.5)
    cv.text(4, by1 - 4, "", "xs", C["text3"], "ls")

    # LED strip
    ly = 202
    cv.rrect_outline(sx0 - 3, by0 - 4, PITCH + 6, 260 - by0 + 4, 6, C["white"], 0.7)
    for i in range(WS_N):
        cx = SX + i * PITCH + PITCH // 2
        led(cv, cx, ly, pixels[i])
        col, br = norm_color(pixels[i])
        cv.fill(cx - 8, ly + 11, 16, 2, C["panel_hi"])
        cv.fill(cx - 8, ly + 11, max(1, int(16 * br)), 2, C["text2"])
    rows = ((1, hx("#4ADE80")), (0, hx("#F87171")), (2, hx("#60A5FA")))
    for rj, (ci, col) in enumerate(rows):
        yy = 220 + rj * 10
        cv.text5x7(3, yy, "GRB"[rj], dim(col, 0.8))
        for i in range(WS_N):
            cx = SX + i * PITCH + PITCH // 2
            v = pixels[i][ci]
            cv.text5x7(cx - 5, yy, "%02X" % v, mix(dim(col, 0.35 + 0.65 * v / 255), C["text3"], 0.15 if v else 0.6))
    for i in range(0, WS_N, 4):
        cx = SX + i * PITCH + PITCH // 2
        cv.text(cx, 258, str(i), "xs", C["text3"], "ms")
    cv.text(SX + WS_N * PITCH - 2, 258, "32 px", "xs", C["text2"], "rs")

    # cards
    cy0, ch = 266, 208
    # pixel card
    x = 12
    cv.rrect(x, cy0, 244, ch, 8, C["panel"])
    cv.text(x + 12, cy0 + 15, "PIXEL", "xs", C["text2"], "lm")
    cv.text(x + 52, cy0 + 15, "%d / %d" % (WS_SEL, WS_N), "sb", C["text"], "lm")
    p = pixels[WS_SEL]
    col, br = norm_color(p)
    g = glow_sprite(30)
    cv.add_mask(x + 50 - 30, cy0 + 78 - 30, g, np.array(p, np.float32), 0.55)
    cv.rrect(x + 16, cy0 + 44, 68, 68, 12, np.array(p, np.float32))
    cv.rrect_outline(x + 16, cy0 + 44, 68, 68, 12, C["white"], 0.18)
    cv.text(x + 50, cy0 + 126, "as sent", "xs", C["text3"], "mm")
    for j, (nm, ci, tc) in enumerate((("G", 1, hx("#4ADE80")), ("R", 0, hx("#F87171")), ("B", 2, hx("#60A5FA")))):
        yy = cy0 + 48 + j * 26
        v = p[ci]
        cv.text(x + 100, yy, nm, "sb", tc, "lm")
        cv.text(x + 146, yy, "%d" % v, "m", C["text"], "rm")
        cv.text(x + 152, yy, "%02X" % v, "mono", C["text3"], "lm")
        cv.rrect(x + 176, yy - 3, 56, 6, 3, C["panel_lo"])
        if v:
            cv.rrect(x + 176, yy - 3, max(6, int(56 * v / 255)), 6, 3, tc)
    cv.fill(x + 12, cy0 + 140, 220, 1, C["border"])
    cv.text(x + 12, cy0 + 158, "WIRE", "xs", C["text3"], "lm")
    cv.text(x + 64, cy0 + 158, "%02X %02X %02X" % (p[1], p[0], p[2]), "mono_m", C["text"], "lm")
    cv.text(x + 160, cy0 + 158, "G R B", "xs", C["text3"], "lm")
    cv.text(x + 12, cy0 + 182, "RGB", "xs", C["text3"], "lm")
    cv.text(x + 64, cy0 + 182, "#%02X%02X%02X" % p, "mono_m", C["text"], "lm")
    cv.text(x + 232, cy0 + 15, "bits %d…%d" % (WS_SEL * 24, WS_SEL * 24 + 23), "xs", C["text3"], "rm")

    # frame card
    x = 264
    cv.rrect(x, cy0, 256, ch, 8, C["panel"])
    cv.text(x + 12, cy0 + 15, "FRAME", "xs", C["text2"], "lm")
    cv.text(x + 244, cy0 + 15, "#18 342", "xs", C["text3"], "rm")
    tiles = [("PIXELS", "32", "", "768 bits"), ("FRAME RATE", "60.0", "Hz", "16.67 ms"),
             ("DATA", "960", "µs", "+ reset"), ("RESET GAP", "302", "µs", "min 50 µs"),
             ("BIT RATE", "800.2", "kHz", "1.250 µs/bit"), ("ERRORS", "0", "", "0 of 18 342 frames")]
    for k, (lab, val, unit, sub) in enumerate(tiles):
        tx = x + 12 + (k % 2) * 122
        ty = cy0 + 30 + (k // 2) * 58
        cv.text(tx, ty + 6, lab, "xs", C["text3"], "lm")
        vcol = C["ok"] if lab == "ERRORS" else None
        e = value_unit(cv, tx, ty + 30, val, unit, "xl" if k < 2 else "l", "s", vcol)
        if lab == "ERRORS":
            check_icon(cv, e + 6, ty + 18, C["ok"])
        cv.text(tx, ty + 44, sub, "xs", C["text3"], "lm")

    # timing card
    x = 528
    cv.rrect(x, cy0, 260, ch, 8, C["panel"])
    cv.text(x + 12, cy0 + 15, "TIMING", "xs", C["text2"], "lm")
    cv.text(x + 248, cy0 + 15, "high times, 768 bits", "xs", C["text3"], "rm")
    hx0, hy0, hw, hh = x + 14, cy0 + 28, 232, 50
    hist_bars(cv, hx0, hy0, hw, hh, hi, 0.0, 1.25, 116, C["ch1"],
              spec=[(0.25, 0.55, C["f_data"]), (0.65, 0.95, C["f_data"])])
    for tv in (0.0, 0.4, 0.8, 1.2):
        xx = hx0 + int(tv / 1.25 * hw)
        cv.fill(xx, hy0 + hh + 1, 1, 3, C["text3"])
        cv.text(xx, hy0 + hh + 14, ("%.1f" % tv) + (" µs" if tv == 1.2 else ""), "xs", C["text3"], "ms" if tv < 1.2 else "rs")
    cv.text(hx0 + int(0.40 / 1.25 * hw), hy0 + 8, "0", "xs", C["text2"], "mm")
    cv.text(hx0 + int(0.80 / 1.25 * hw), hy0 + 8, "1", "xs", C["text2"], "mm")
    rowsT = [("T0H", "0.39", "0.36…0.42", "0.25…0.55"), ("T1H", "0.79", "0.76…0.83", "0.65…0.95"),
             ("T0L", "0.86", "0.82…0.90", "0.70…1.00"), ("T1L", "0.46", "0.42…0.50", "0.30…0.60")]
    for k, (nm, mean, rng_s, spec) in enumerate(rowsT):
        yy = cy0 + 122 + k * 15
        cv.text(x + 14, yy, nm, "sb", C["text2"], "lm")
        cv.text(x + 82, yy, mean, "mono", C["text"], "rm")
        cv.text(x + 90, yy, rng_s, "mono_s", C["text2"], "lm")
        cv.text(x + 248, yy, spec, "mono_s", C["text3"], "rm")
    cv.text(x + 248, cy0 + 106, "SPEC", "xs", C["text3"], "rm")
    cv.text(x + 90, cy0 + 106, "MIN…MAX", "xs", C["text3"], "lm")
    cv.text(x + 82, cy0 + 106, "µs", "xs", C["text3"], "rm")
    cv.fill(x + 12, cy0 + 176, 236, 1, C["border"])
    check_icon(cv, x + 14, cy0 + 187, C["ok"])
    cv.text(x + 30, cy0 + 192, "worst margin  110 ns", "sb", C["ok"], "lm")
    cv.text(x + 248, cy0 + 192, "T1H max", "xs", C["text3"], "rm")
    cv.save("05_ws2812_analyzer.png")


# Auto-detect screen


def thumb(cv, x, y, w, h, ys, col):
    cv.rrect(x, y, w, h, 5, C["grid_bg"])
    cv.rrect_outline(x, y, w, h, 5, C["border"])
    for i in range(1, 4):
        cv.hline(x + 2, x + w - 3, y + i * h // 4, C["grid_dot"], step=4)
    ph = Phosphor(x + 1, y + 1, w - 2, h - 2)
    ph.add(ys, (w - 2) / len(ys))
    ph.render(cv, col, ref=2.0, halo=0.18)


def clip_text(s, font, w):
    if F[font].width(s) <= w:
        return s
    while s and F[font].width(s + "…") > w:
        s = s[:-1]
    return s + "…"


def candidate_row(cv, x, y, w, rank, name, params, conf, reason, col, top=False):
    h = 34
    if top:
        cv.rrect(x, y, w, h, 6, C["panel_hi"])
        cv.rrect_outline(x, y, w, h, 6, col, 0.6)
    cv.text(x + 12, y + 13, str(rank), "sb", C["text3"] if not top else col, "lm")
    xe = cv.text(x + 28, y + 13, name, "m" if top else "sb", C["text"] if top else C["text2"], "lm")
    params = clip_text(params, "s", x + w - 140 - (xe + 8))
    cv.text(xe + 8, y + 13, params, "s", C["text2"] if top else C["text3"], "lm")
    cv.text(x + 28, y + 27, clip_text(reason, "xs", w - 40), "xs", C["text3"], "lm")
    bx0, bw = x + w - 132, 80
    cv.rrect(bx0, y + 10, bw, 8, 4, C["panel_lo"])
    cc = C["ok"] if conf >= 80 else (C["wait"] if conf >= 40 else C["text3"])
    cv.rrect(bx0, y + 10, max(8, int(bw * conf / 100)), 8, 4, cc)
    cv.text(x + w - 12, y + 14, "%d %%" % conf, "m" if top else "sb", cc, "rm")


def screen_autodetect():
    cv = Canvas()

    def tab(cv, x):
        x = 190
        cv.rrect_outline(x, 6, 70, 20, 5, C["text3"])
        cv.text(x + 35, 16, "ANALYZE", "xs", C["text2"], "mm")
        cv.text(x + 80, 16, "Auto-detect", "m", C["text"], "lm")
        cv.text(x + 186, 16, "3 captures  ·  200 µs, 20 µs, 2 µs/div  ·  0.9 s", "xs", C["text2"], "lm")
        return x

    top_bar(cv, "RUN", "DONE", tab, trig_mode=None)
    rng = np.random.default_rng(3)
    X0, CW = 12, 652

    # CH1 card
    y = 38
    cv.rrect(X0, y, CW, 162, 8, C["panel"])
    badge(cv, X0 + 10, y + 9, 22, "1", C["ch1"])
    cv.text(X0 + 42, y + 20, "CH1", "m", C["text"], "lm")
    cv.text(X0 + 84, y + 20, "5 V logic  ·  idle LOW  ·  0.05 / 4.95 V  ·  1 536 edges in 406 µs", "s", C["text2"], "lm")
    # thumbnail: the 2 us/div capture, 32 bits at 10 ns per sample
    pixels = ws_pixels()
    bits = ws_bits(pixels)
    st, hi, per = ws_timing(bits, 9)
    t = np.arange(0, 40.6, 0.05) + st[100]
    lvl = np.zeros_like(t)
    for s0, h0 in zip(st[95:140], hi[95:140]):
        a0, b0 = np.searchsorted(t, [s0, s0 + h0])
        lvl[a0:b0] = 1
    ys = 6 + (1 - lvl) * 44 + rng.normal(0, 0.4, len(t))
    thumb(cv, X0 + 10, y + 38, 190, 58, ys, C["ch1"])
    cv.text(X0 + 105, y + 106, "2 µs/div: two pulse widths", "xs", C["text3"], "ms")
    # pulse width histogram (log)
    widths = list(hi) * 2 + list(per - hi) * 2 + [302.0]
    hx0, hy0 = X0 + 10, y + 116
    hist_bars(cv, hx0, hy0, 190, 24, widths, 0.01, 1000, 95, C["ch1"], logx=True)
    for k, lab in ((0, "10 ns"), (2, "1 µs"), (4, "100 µs")):
        xx = hx0 + int(k * 190 / 5)
        cv.text(xx, hy0 + 36, lab, "xs", C["text3"], "ms" if 0 < k < 5 else ("ls" if k == 0 else "rs"))
    cx0, cw = X0 + 214, CW - 224
    candidate_row(cv, cx0, y + 36, cw, 1, "WS2812", "800 kHz · GRB", 97,
                  "high times 0.39 / 0.79 µs, period 1.25 µs, 302 µs gaps", C["ch1"], top=True)
    candidate_row(cv, cx0, y + 74, cw, 2, "PWM-coded serial", "generic, 800 kbit/s", 41,
                  "same clusters, no fixed byte framing assumed", C["ch1"])
    candidate_row(cv, cx0, y + 108, cw, 3, "UART TTL", "2.5 Mbd?", 4,
                  "edges not on a common bit grid", C["ch1"])

    # CH2 card
    y = 206
    cv.rrect(X0, y, CW, 162, 8, C["panel"])
    badge(cv, X0 + 10, y + 9, 22, "2", C["ch2"])
    cv.text(X0 + 42, y + 20, "CH2", "m", C["text"], "lm")
    cv.text(X0 + 84, y + 20, "bipolar ±6 V  ·  idle −6.1 V  ·  crosses 0 V  ·  412 edges in 8.1 ms", "s", C["text2"], "lm")
    tt = np.arange(0, 2000, 2.0)
    lv = -np.ones_like(tt)
    bit = 8.666
    msg = b"rx 44.0 Hz"
    pos = 80.0
    for ch_ in msg:
        frame = [0] + [(ch_ >> k) & 1 for k in range(8)] + [1]
        for v in frame:
            a, b = np.searchsorted(tt, [pos, pos + bit])
            lv[a:b] = -1 if v else 1
            pos += bit
        pos += bit * (1 if ch_ % 3 else 3)
    ys2 = 30 - lv * 22 + rng.normal(0, 0.5, len(tt))
    thumb(cv, X0 + 10, y + 38, 190, 58, ys2, C["ch2"])
    cv.text(X0 + 105, y + 106, "0 V", "xs", C["text3"], "ms")
    widths2 = []
    for n in range(1, 9):
        widths2 += [n * bit * (1 + rng.normal(0, 0.004))] * int(60 / n)
    widths2 += [400.0, 900.0, 2300.0]
    hx0, hy0 = X0 + 10, y + 116
    hist_bars(cv, hx0, hy0, 190, 24, widths2, 0.01, 1000, 95, C["ch2"], logx=True)
    for k, lab in ((0, "10 ns"), (2, "1 µs"), (4, "100 µs")):
        xx = hx0 + int(k * 190 / 5)
        cv.text(xx, hy0 + 36, lab, "xs", C["text3"], "ms" if 0 < k < 5 else ("ls" if k == 0 else "rs"))
    candidate_row(cv, cx0, y + 36, cw, 1, "RS-232", "115 200 Bd · 8N1", 93,
                  "idle −6 V, edges on an 8.67 µs grid, all stop bits found", C["ch2"], top=True)
    candidate_row(cv, cx0, y + 74, cw, 2, "UART, inverted TTL", "115 200 Bd", 58,
                  "same framing, but the levels say RS-232", C["ch2"])
    candidate_row(cv, cx0, y + 108, cw, 3, "RS-485, one wire", "115 200 Bd", 9,
                  "swing too large, crosses 0 V", C["ch2"])

    # pair card
    y = 374
    cv.rrect(X0, y, CW, 100, 8, C["panel"])
    cv.rrect(X0 + 10, y + 10, 22, 22, 5, C["panel_hi"])
    cv.text(X0 + 21, y + 21, "±", "badge", C["text2"], "mm")
    cv.text(X0 + 42, y + 21, "CH1 + CH2 as a differential pair", "m", C["text"], "lm")
    cv.text(X0 + 42, y + 44, "Not a pair: correlation +0.02, idle levels 0.05 V and −6.1 V, no common edges.",
            "s", C["text2"], "lm")
    cv.text(X0 + 42, y + 64, "Pair buses need both probes on the same pair (CH1 on the + wire):", "s", C["text3"], "lm")
    xx = X0 + 42
    for nm in ("CAN  H / L", "RS-485  A / B", "USB  D+ / D−"):
        w_ = F["sb"].width(nm) + 18
        cv.rrect_outline(xx, y + 74, w_, 18, 5, C["text3"])
        cv.text(xx + w_ // 2, y + 83, nm, "sb", C["text3"], "mm")
        xx += w_ + 8

    softkey_column(cv, "Detected", C["ok"], [
        ("CH1", "WS2812", "F1: decode"),
        ("CH2", "RS-232", "F2: decode"),
        ("PAIR", "—", "nothing found"),
        ("SCAN", "Again", "3 timebases"),
        ("REPEAT", "Off", "rescan every 2 s"),
        ("", "Back", "to the scope"),
    ], focus=0)
    cv.save("04_autodetect.png")


# RS-232 / UART screen

LOG = [
    ("21:46:12.380", "boot: led-controller v0.9.3, 2 outputs"),
    ("21:46:12.402", "wifi: connected, rssi -61 dBm"),
    ("21:46:12.436", "dmx: universe 1 rx 44.0 Hz, 512 slots"),
    ("21:46:12.471", "led: out0 frame 1832, 144 px, 4.32 ms"),
    ("21:46:12.503", "led: out1 frame 1832, 32 px, 0.96 ms"),
    ("21:46:12.539", "temp: board 41.5 C, psu 12.1 V"),
    ("21:46:12.574", "led: out0 frame 1834, 144 px, 4.32 ms"),
    ("21:46:12.606", "dmx: slot 1..6 = 255 60 18 0 0 128"),
    ("21:46:12.641", "led: out1 frame 1835, 32 px, 0.96 ms"),
    ("21:46:12.677", "cmd> status"),
    ("21:46:12.680", "ok: uptime 12.7 s, heap 182 kB free"),
    ("21:46:12.712", "led: out0 frame 1837, 144 px, 4.3\x00 ms"),
]


def uart_wave(text, bit, dt, n, start, rng, idle_bits=None):
    t = np.arange(n) * dt
    lv = -np.ones(n)                       # mark = -6 V
    pos = start
    spans = []
    for k, ch_ in enumerate(text.encode()):
        frame = [0] + [(ch_ >> j) & 1 for j in range(8)] + [1]
        c0 = pos
        for v in frame:
            a, b = int(math.ceil(pos / dt)), int(math.ceil((pos + bit) / dt))
            lv[a:b] = -1 if v else 1
            pos += bit
        spans.append((c0, pos, ch_))
        pos += bit * (idle_bits[k] if idle_bits else 0)
    volts = 6.05 * lv
    # slew: average with neighbours (driver slew ~ 0.4 us)
    volts = np.convolve(volts, [0.25, 0.5, 0.25], mode="same")
    return t, volts + rng.normal(0, 0.06, n), spans


def screen_uart():
    cv = Canvas()
    rng = np.random.default_rng(21)
    top_bar(cv, "RUN", "TRIG'D", analyzer_tab("RS-232", [("2", C["ch2"])], "115 200 Bd  8N1  ·  2 µs/sample"), trig_mode=None)
    clock(cv)
    bit = 1e6 / 115384.0
    dt = 2.0
    line = "led: out0 frame 1834, 144 px, 4.32 ms"
    idle = [0] * len(line)
    idle[4] = 2
    idle[15] = 1
    t, volts, spans = uart_wave(line, bit, dt, 4064, 60.0, rng, idle)
    LX, LY, LW, LH = 12, 38, 776, 128
    win0, win1 = 40.0, 840.0
    lane_bg(cv, LX, LY, LW, LH, "CH2  ·  2 V/div  ·  inverted logic (RS-232 levels)", "800 µs shown of 8.1 ms")
    yz = LY + 56
    TW = LW - 2 - GUT
    cv.dashed_h(LX + 4, LX + TW, yz, C["text3"], 2, 4, 0.7)
    gutter_labels(cv, LX + LW, [(yz - 6.05 * 4.8, "+6 V", "space 0"), (yz, "0 V", None),
                                (yz + 6.05 * 4.8, "−6 V", "mark 1")])
    sel = (t >= win0) & (t < win1)
    ys = (yz - volts[sel] * 4.8) - (LY + 1)
    ph = Phosphor(LX + 1, LY + 1, TW, LH - 2)
    ph.add(ys, TW / sel.sum())
    ph.render(cv, C["ch2"], ref=1.5)

    def bx(tt):
        return LX + 1 + (tt - win0) / (win1 - win0) * TW

    yb = LY + 104
    for c0, c1, ch_ in spans:
        if c1 < win0 or c0 > win1:
            continue
        # sample points: centres of the data bits
        for j in range(10):
            tc = c0 + (j + 0.5) * bit
            if win0 < tc < win1:
                v = -6.05 if (j == 9 or (0 < j < 9 and (ch_ >> (j - 1)) & 1)) else 6.05
                cv.fill(int(bx(tc)) - 1, int(yz - v * 4.8) - 1, 3, 3, C["white"], 0.85)
        x_s0, x_s1 = bx(c0), bx(c0 + bit)
        x_d1 = bx(c0 + 9 * bit)
        x_e = bx(c1)
        if x_s0 > LX and x_e < LX + TW:
            field(cv, x_s0, x_s1, yb, 16, "start")
            txt = ("'%s' %02X" % (chr(ch_), ch_)) if ch_ != 32 else "SP 20"
            field(cv, x_s1 + 1, x_d1, yb, 16, "data", txt)
            field(cv, x_d1 + 1, x_e, yb, 16, "idle")
    # overview of the whole record
    oy = LY + LH + 6
    cv.rrect(LX, oy, LW, 22, 5, C["panel_lo"])
    for c0, c1, ch_ in spans:
        a, b = LX + 4 + c0 / 8128 * (LW - 8), LX + 4 + c1 / 8128 * (LW - 8)
        cv.fill(int(a), oy + 5, max(1, int(b - a) - 1), 12, C["f_data"], 0.55)
    a, b = LX + 4 + win0 / 8128 * (LW - 8), LX + 4 + win1 / 8128 * (LW - 8)
    cv.rect(int(a), oy + 1, int(b - a), 20, C["text"], 0.9)
    cv.text(LX + LW - 8, oy + 11, "record 8.1 ms  ·  37 chars", "xs", C["text3"], "rm")

    # terminal
    ty0, th = 198, 206
    cv.rrect(12, ty0, 776, th, 8, hx("#090C11"))
    cv.rrect_outline(12, ty0, 776, th, 8, C["border"])
    cv.text(24, ty0 + 14, "TERMINAL", "xs", C["text2"], "lm")
    cv.text(96, ty0 + 14, "one capture per line, triggered on the first start bit after idle", "xs", C["text3"], "lm")
    segmented(cv, 640, ty0 + 5, 138, ["ASCII", "HEX", "BOTH"], 0, C["ch2"])
    for i, (ts, txt) in enumerate(LOG):
        yy = ty0 + 34 + i * 14
        last = i == len(LOG) - 1
        cv.text(24, yy, ts, "mono_s", C["text3"], "lm")
        x = 116
        if txt.startswith("cmd>"):
            cv.rrect(x - 4, yy - 7, F["mono"].width(txt) + 8, 14, 3, C["panel_hi"])
        for chx in txt:
            if chx == "\x00":
                cv.rrect(x, yy - 6, 8, 12, 2, dim(C["err"], 0.45))
                cv.rrect_outline(x, yy - 6, 8, 12, 2, C["err"])
                x += F["mono"].width("0")
                continue
            x = cv.text(x, yy, chx, "mono", C["text"] if not last else C["ch2"], "lm")
        if last:
            cv.text(x + 12, yy, "framing error at char 33 (stop bit = space)", "xs", C["err"], "lm")
            cv.fill(x + 4, yy - 6, 2, 12, C["ch2"])
    # stats
    sy = 410
    tiles = [("BAUD", "115 384", "", "+0.16 % vs nominal"), ("BIT TIME", "8.666", "µs", "4.3 samples/bit"),
             ("LEVELS", "±6.05", "V", "−6.1 / +6.0 V"), ("CHARACTERS", "2 941", "", "in 214 lines"),
             ("ERRORS", "1", "FE", "parity: none"), ("SAMPLE MARGIN", "38", "%", "of a bit, worst")]
    tw = 776 // 6
    for k, (lab, val, unit, sub) in enumerate(tiles):
        stat_tile(cv, 12 + k * tw, sy, tw - 4, 64, lab, val, unit, sub, vcol=C["err"] if lab == "ERRORS" else None)
    cv.save("06_rs232_decode.png")


# CAN screen


def can_crc15(bits):
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= 0x4599
    return crc


def can_frame(ident, data):
    raw = [0] + [(ident >> (10 - i)) & 1 for i in range(11)] + [0, 0, 0] + [(len(data) >> (3 - i)) & 1 for i in range(4)]
    for byte in data:
        raw += [(byte >> (7 - i)) & 1 for i in range(8)]
    crc = can_crc15(raw)
    raw_crc = raw + [(crc >> (14 - i)) & 1 for i in range(15)]
    # field map on destuffed bit indices
    fields = [("start", 0, 1, "SOF"), ("addr", 1, 12, ("ID %03X" % ident, "%03X" % ident)), ("ctrl", 12, 15, ""),
              ("ctrl", 15, 19, ("DLC %d" % len(data), "%d" % len(data)))]
    for k, byte in enumerate(data):
        fields.append(("data", 19 + 8 * k, 27 + 8 * k, "%02X" % byte))
    n_pre = len(raw)
    fields.append(("crc", n_pre, n_pre + 15, ("CRC %04X ✓" % crc, "CRC %04X" % crc, "%04X" % crc)))
    # bit stuffing
    out, stuff, map_idx = [], [], []
    run_v, run_n = None, 0
    for i, b in enumerate(raw_crc):
        out.append(b)
        map_idx.append(i)
        if b == run_v:
            run_n += 1
        else:
            run_v, run_n = b, 1
        if run_n == 5:
            out.append(1 - b)
            stuff.append(len(out) - 1)
            map_idx.append(None)
            run_v, run_n = 1 - b, 1
    tail_start = len(out)
    out += [1, 0, 1] + [1] * 7 + [1] * 3       # CRC delim, ACK slot, ACK delim, EOF, IFS
    return out, stuff, map_idx, fields, crc, tail_start


def screen_can():
    cv = Canvas()
    rng = np.random.default_rng(31)
    top_bar(cv, "RUN", "TRIG'D", analyzer_tab("CAN", [("1", C["ch1"]), ("2", C["ch2"])], "500 kbit/s  ·  H / L  ·  200 ns/sample"), trig_mode=None)
    clock(cv)
    ident, data = 0x1A3, [0x12, 0x0F, 0xA0, 0x7C, 0x00, 0x00, 0x3B, 0xE8]
    bits, stuff, map_idx, fields, crc, tail = can_frame(ident, data)
    bit = 2.0
    pre = 6
    seq = [1] * pre + bits + [1] * 6
    dt = 0.2
    nb = len(seq)
    t = np.arange(0, nb * bit, dt)
    idx = np.minimum((t / bit).astype(int), nb - 1)
    dom = 1 - np.array(seq)[idx]
    ack_pos = pre + tail + 1
    amp = np.where(idx == ack_pos, 1.08, 1.0)
    dom_s = np.convolve(dom * amp, [0.2, 0.6, 0.2], mode="same")
    canh = 2.5 + 1.0 * dom_s + rng.normal(0, 0.025, len(t))
    canl = 2.5 - 1.0 * dom_s + rng.normal(0, 0.025, len(t))
    LX, LY, LW, LH = 12, 38, 776, 144
    lane_bg(cv, LX, LY, LW, LH, "CH1 CAN_H  ·  CH2 CAN_L  ·  1 V/div", "frame 3 of 4 in this record")

    def vy(v):
        return LY + 74 - (v - 2.5) * 34

    TW = LW - 2 - GUT
    cv.dashed_h(LX + 4, LX + TW, int(vy(2.5)), C["text3"], 2, 4, 0.6)
    gutter_labels(cv, LX + LW, [(vy(3.5), "3.5 V", "H dom."), (vy(2.5), "2.5 V", "recess."),
                                (vy(1.5), "1.5 V", "L dom.")])
    span = nb * bit
    for arr, col in ((canl, C["ch2"]), (canh, C["ch1"])):
        ph = Phosphor(LX + 1, LY + 1, TW, LH - 2)
        ph.add(vy(arr) - (LY + 1), TW / len(t))
        ph.render(cv, col, ref=1.5)

    def bx(k):
        return LX + 1 + (k * bit) / span * TW

    for s in stuff:
        xs_ = bx(pre + s + 0.5)
        cv.tri([(xs_ - 3, LY + 22), (xs_ + 3, LY + 22), (xs_, LY + 27)], C["f_ctrl"], 0.9)
    # legend for the stuff marks
    cv.tri([(LX + 300, LY + 8), (LX + 306, LY + 8), (LX + 303, LY + 13)], C["f_ctrl"], 0.9)
    cv.text(LX + 312, LY + 11, "stuff bit (%d in this frame)" % len(stuff), "xs", C["text3"], "lm")
    # destuffed index -> stuffed position
    pos_of = {}
    for sidx, di in enumerate(map_idx):
        if di is not None:
            pos_of[di] = sidx
    yb = LY + LH - 26
    for kind, a, b, txt in fields:
        xa = bx(pre + pos_of[a])
        xb = bx(pre + pos_of[b - 1] + 1)
        field(cv, xa + 0.5, xb - 0.5, yb, 18, kind, txt)
    field(cv, bx(pre + tail) + 0.5, bx(pre + tail + 1) - 0.5, yb, 18, "idle")
    field(cv, bx(pre + tail + 1) + 0.5, bx(pre + tail + 2) - 0.5, yb, 18, "ack", "")
    field(cv, bx(pre + tail + 2) + 0.5, bx(pre + tail + 3) - 0.5, yb, 18, "idle")
    field(cv, bx(pre + tail + 3) + 0.5, bx(pre + tail + 10) - 0.5, yb, 18, "idle", "EOF")
    xa = bx(pre + tail + 1.5)
    cv.tri([(xa - 3, LY + 22), (xa + 3, LY + 22), (xa, LY + 27)], C["f_start"])
    cv.text(int(xa) + 6, LY + 25, "ACK", "xs", C["f_start"], "lm")

    # frame table
    tx0, ty0, tw, th = 12, 190, 560, 214
    cv.rrect(tx0, ty0, tw, th, 8, C["panel"])
    cols = [("TIME s", 14), ("ID", 92), ("DLC", 140), ("DATA", 176), ("CRC", 398), ("ACK", 452)]
    for nm, cx in cols:
        cv.text(tx0 + cx, ty0 + 14, nm, "xs", C["text3"], "lm")
    cv.text(tx0 + tw - 14, ty0 + 14, "PERIOD", "xs", C["text3"], "rm")
    rows = [
        ("12.0412", 0x0C4, [0x1F, 0x40, 0x00, 0x00], "OK", "10.0 ms"),
        ("12.0418", 0x2F0, [0x00, 0x01], "OK", "20.0 ms"),
        ("12.0423", 0x1A3, data, "OK", "10.0 ms"),
        ("12.0427", 0x3B5, [0x77, 0x10, 0x00, 0x00, 0x4E, 0x20], "OK", "50.0 ms"),
        ("12.0832", 0x0C4, [0x1F, 0x48, 0x00, 0x00], "OK", "10.0 ms"),
        ("12.0838", 0x7DF, [0x02, 0x01, 0x0D, 0x00, 0x00, 0x00, 0x00, 0x00], "OK", "—"),
        ("12.0841", 0x7E8, [0x03, 0x41, 0x0D, 0x32, 0xAA, 0xAA, 0xAA, 0xAA], "OK", "—"),
        ("12.0845", 0x1A3, [0x12, 0x10, 0xA0, 0x7C, 0x00, 0x00, 0x3B, 0xE8], "OK", "10.0 ms"),
        ("12.1250", 0x5A0, [0xFF], "NO ACK", "—"),
    ]
    for i, (tm, idn, dat, ack, perd) in enumerate(rows):
        yy = ty0 + 34 + i * 20
        if i == 2:
            cv.rrect(tx0 + 6, yy - 9, tw - 12, 19, 4, C["panel_hi"])
            cv.fill(tx0 + 6, yy - 9, 3, 19, C["f_addr"])
        if i in (3, 7):
            cv.dashed_h(tx0 + 14, tx0 + tw - 14, yy + 10, C["border"], 3, 3)
        cv.text(tx0 + 14, yy, tm, "mono", C["text2"], "lm")
        cv.text(tx0 + 92, yy, "%03X" % idn, "mono", C["f_addr"], "lm")
        cv.text(tx0 + 140, yy, str(len(dat)), "mono", C["f_ctrl"], "lm")
        cv.text(tx0 + 176, yy, " ".join("%02X" % b for b in dat), "mono", mix(C["f_data"], C["white"], 0.45), "lm")
        cv.text(tx0 + 398, yy, "✓", "sb", C["f_crc"], "lm")
        if ack == "OK":
            cv.text(tx0 + 452, yy, "✓", "sb", C["f_start"], "lm")
        else:
            cv.rrect(tx0 + 448, yy - 7, 40, 14, 3, dim(C["err"], 0.35))
            cv.text(tx0 + 468, yy, "NAK", "xs", C["err"], "mm")
        cv.text(tx0 + tw - 14, yy, perd, "mono", C["text3"], "rm")

    # id summary
    sx0, sw = 580, 208
    cv.rrect(sx0, ty0, sw, th, 8, C["panel"])
    cv.text(sx0 + 12, ty0 + 14, "IDS SEEN", "xs", C["text2"], "lm")
    cv.text(sx0 + 128, ty0 + 14, "N", "xs", C["text3"], "rm")
    cv.text(sx0 + sw - 12, ty0 + 14, "PERIOD", "xs", C["text3"], "rm")
    ids = [(0x0C4, 412, "10.0 ms"), (0x1A3, 405, "10.0 ms"), (0x2F0, 203, "20.0 ms"), (0x3B5, 81, "50.0 ms"),
           (0x5A0, 12, "irreg."), (0x7DF, 3, "—"), (0x7E8, 3, "—")]
    mx = 412
    for i, (idn, n, perd) in enumerate(ids):
        yy = ty0 + 34 + i * 25
        cv.text(sx0 + 12, yy, "%03X" % idn, "mono", C["f_addr"], "lm")
        cv.rrect(sx0 + 46, yy - 3, 48, 6, 3, C["panel_lo"])
        cv.rrect(sx0 + 46, yy - 3, max(6, int(48 * n / mx)), 6, 3, C["f_data"])
        cv.text(sx0 + 128, yy, str(n), "mono_s", C["text2"], "rm")
        cv.text(sx0 + sw - 12, yy, perd, "mono_s", C["text3"], "rm")
    # stats
    sy = 410
    tiles = [("BIT RATE", "500.0", "kbit/s", "−0.02 %"), ("SAMPLE POINT", "80", "%", "10 samples/bit"),
             ("BUS LOAD", "≈ 38", "%", "from idle time"), ("CAPTURED", "1 119", "", "≈ 6 % of all frames"),
             ("ERRORS", "0", "", "1 without ACK"), ("DIFF LEVEL", "2.03", "V", "recessive 0.01 V")]
    tw_ = 776 // 6
    for k, (lab, val, unit, sub) in enumerate(tiles):
        stat_tile(cv, 12 + k * tw_, sy, tw_ - 4, 64, lab, val, unit, sub)
    cv.save("07_can_decode.png")


# DMX512 (RS-485) universe screen


def dmx_universe():
    v = np.zeros(513, int)          # index 1..512
    v[1:7] = [255, 60, 18, 0, 0, 128]          # RGB par + strobe/mode
    v[7:13] = [200, 200, 180, 0, 0, 0]
    v[17:21] = [255, 128, 64, 0]                # dimmer pack
    v[101:117] = [127, 0, 96, 0, 255, 0, 8, 0, 0, 200, 0, 0, 255, 0, 0, 0]   # moving head
    for i in range(60):                          # 60 RGB pixels at 200..379
        r, g, b = colorsys.hsv_to_rgb((i / 60.0 * 0.8 + 0.55) % 1.0, 1.0, 0.9)
        v[200 + 3 * i:203 + 3 * i] = [int(r * 255), int(g * 255), int(b * 255)]
    v[401:405] = [255, 255, 255, 255]
    return v


def screen_dmx():
    cv = Canvas()
    rng = np.random.default_rng(41)
    top_bar(cv, "RUN", "TRIG'D", analyzer_tab("DMX512", [("1", C["ch1"]), ("2", C["ch2"])], "RS-485  ·  250 kBd 8N2"), trig_mode=None)
    cv.text(668, 16, "STITCHED 6/6", "xs", C["text2"], "rm")
    cv.rrect(676, 11, 60, 10, 3, C["ok"], 0.85)
    clock(cv)
    uni = dmx_universe()
    # lane: break, MAB, start code, first slots (1 us per sample)
    LX, LY, LW, LH = 12, 38, 776, 112
    lane_bg(cv, LX, LY, LW, LH, "CH1 A  ·  CH2 B  ·  2 V/div  ·  1 µs/sample", "start of frame #9 120")
    TW = LW - 2 - GUT
    bit = 4.0
    seq = [1] * 10 + [0] * 30 + [1] * 3          # idle, break 120 us, MAB 12 us
    slots = [0] + list(uni[1:12])
    marks = []
    for k, val in enumerate(slots):
        a = len(seq)
        seq += [0] + [(val >> j) & 1 for j in range(8)] + [1, 1]
        marks.append((a, len(seq), k, val))
        seq += [1] * (1 if k % 4 == 3 else 0)
    t = np.arange(0, len(seq) * bit, 1.0)
    lv = np.array(seq)[np.minimum((t / bit).astype(int), len(seq) - 1)]
    lv = np.convolve(lv * 2 - 1, [0.25, 0.5, 0.25], mode="same")
    A = 2.5 + 1.25 * lv + rng.normal(0, 0.03, len(t))
    B = 2.5 - 1.25 * lv + rng.normal(0, 0.03, len(t))

    def vy(volt):
        return LY + 50 - (volt - 2.5) * 19

    gutter_labels(cv, LX + LW, [(vy(3.75), "A > B", "mark 1"), (vy(2.5), "2.5 V", None), (vy(1.25), "A < B", "space 0")])
    cv.dashed_h(LX + 4, LX + TW, int(vy(2.5)), C["text3"], 2, 4, 0.6)
    for arr, col in ((B, C["ch2"]), (A, C["ch1"])):
        ph = Phosphor(LX + 1, LY + 1, TW, LH - 2)
        ph.add(vy(arr) - (LY + 1), TW / len(t))
        ph.render(cv, col, ref=1.5)

    def bx(b):
        return LX + 1 + b * bit / (len(seq) * bit) * TW

    yb = LY + LH - 24
    field(cv, bx(10), bx(40), yb, 16, "ctrl", ("BREAK 120 µs", "BREAK"))
    field(cv, bx(40) + 1, bx(43), yb, 16, "ctrl", ("MAB", ""))
    for a, b, k, val in marks:
        field(cv, bx(a), bx(a + 1), yb, 16, "start")
        if k == 0:
            field(cv, bx(a + 1) + 1, bx(a + 9), yb, 16, "addr", ("SC 00", "00"))
        else:
            field(cv, bx(a + 1) + 1, bx(a + 9), yb, 16, "data", ("%d: %d" % (k, val), "%d" % val))
        field(cv, bx(a + 9) + 1, bx(b), yb, 16, "idle")

    # universe grid: 32 x 16 slots
    gx0, gy0, cw, chh = 34, 172, 23, 14
    cv.text(12, 162, "UNIVERSE 1", "xs", C["text2"], "lm")
    cv.text(90, 162, "512 slots, 32 per row  ·  value 0…255  ·  coloured blocks: patched RGB fixtures (slot 200 on)", "xs", C["text3"], "lm")
    patch_rgb = range(200, 380)
    sel = 101
    for i in range(512):
        slot = i + 1
        r_, c_ = divmod(i, 32)
        x, y = gx0 + c_ * cw, gy0 + r_ * chh
        val = uni[slot]
        tc = C["text"] if val > 0 else dim(C["text3"], 0.7)
        if slot in patch_rgb:
            base = 200 + 3 * ((slot - 200) // 3)
            rgb = np.array(uni[base:base + 3], np.float32)
            col = mix(C["panel_lo"], rgb, 0.62)
            lum = (0.3 * col[0] + 0.59 * col[1] + 0.11 * col[2]) / 255
            tc = C["black"] if lum > 0.42 else C["white"]
            gap = 2 if slot == base + 2 else 1
        else:
            col = mix(C["panel_lo"], hx("#2B6CB0"), val / 255) if val else C["panel_lo"]
            gap = 1
        cv.fill(x, y, cw - gap, chh - 1, col)
        txt = "%d" % val
        cv.text5x7(x + cw // 2 - F["px"].width(txt) // 2, y + 3, txt, tc)
        if slot == sel:
            cv.rect(x - 1, y - 1, cw + 1, chh + 1, C["white"])
    for r_ in range(16):
        cv.text(gx0 - 4, gy0 + r_ * chh + 7, str(r_ * 32 + 1), "xs", C["text3"], "rm")
    # changed-recently markers
    for slot in (2, 3, 101, 102, 110):
        i = slot - 1
        r_, c_ = divmod(i, 32)
        cv.fill(gx0 + c_ * cw + cw - 4, gy0 + r_ * chh, 3, 3, C["wait"])

    # bottom: selected slot + stats
    sy = 410
    cv.rrect(12, sy, 200, 64, 6, C["panel"])
    cv.text(22, sy + 13, "SLOT 101", "xs", C["text2"], "lm")
    cv.text(200, sy + 13, "changed 0.4 s ago", "xs", C["wait"], "rm")
    value_unit(cv, 22, sy + 42, "127", "", "xl")
    cv.text(84, sy + 34, "0x7F  ·  50 %", "mono", C["text2"], "lm")
    cv.rrect(84, sy + 44, 114, 6, 3, C["panel_lo"])
    cv.rrect(84, sy + 44, 57, 6, 3, hx("#2B6CB0"))
    tiles = [("FRAME RATE", "44.0", "Hz", "22.7 ms"), ("BREAK / MAB", "120", "µs", "MAB 12 µs"),
             ("SLOTS", "512", "", "start code 00"), ("BAUD", "250.0", "k", "+0.05 %"),
             ("ERRORS", "0", "", "6 windows")]
    tw_ = (776 - 204) // 5
    for k, (lab, val, unit, sub) in enumerate(tiles):
        stat_tile(cv, 216 + k * tw_, sy, tw_ - 4, 64, lab, val, unit, sub)
    cv.save("08_dmx512_universe.png")


# Style sheet: palette, type scale, components


def screen_style():
    cv = Canvas()
    cv.text(12, 22, "Style sheet", "xl", C["text"], "ls")
    cv.text(150, 22, "dark theme  ·  all values RGB888 design values, shown here after RGB565 rounding", "s", C["text2"], "ls")
    groups = [
        ("SURFACES", ["bg", "grid_bg", "panel_lo", "panel", "panel_hi", "border", "grid_dot", "grid_axis"]),
        ("TEXT", ["text", "text2", "text3"]),
        ("SIGNALS", ["ch1", "ch2", "math", "trig"]),
        ("STATE", ["run", "stop", "wait", "info", "remote", "ok", "err"]),
        ("DECODE FIELDS", ["f_start", "f_addr", "f_ctrl", "f_data", "f_crc", "f_idle", "f_err"]),
    ]
    y = 40
    for title, keys in groups:
        cv.text(12, y + 8, title, "xs", C["text2"], "lm")
        x = 120
        for k in keys:
            c = C[k]
            cv.rrect(x, y, 18, 18, 4, c)
            cv.rrect_outline(x, y, 18, 18, 4, C["border"])
            cv.text(x + 24, y + 5, k, "xs", C["text2"], "lm")
            cv.text(x + 24, y + 15, "#%02X%02X%02X" % tuple(int(v) for v in c), "mono_s", C["text3"], "lm")
            x += 84
        y += 28
    # type scale
    y = 196
    cv.fill(12, y - 10, 776, 1, C["border"])
    cv.text(12, y + 4, "TYPE", "xs", C["text2"], "lm")
    samples = [("xs", "Inter SemiBold 10, +1 px tracking", "CH1 FREQ  ·  LABELS IN CAPS"),
               ("s", "Inter Medium 12", "Body text, hints, units"),
               ("m", "Inter SemiBold 15", "List values  1.2500 kHz"),
               ("l", "Inter SemiBold 19", "Card values 0.80 V"),
               ("xl", "Inter SemiBold 24", "Hero 60.0 Hz"),
               ("xxl", "Inter Bold 30", "Big 3.24 V"),
               ("mono", "Fira Code Medium 12", ":TRIGger:LEVel 0.80  12 0F A0"),
               ("px", "5x7 bitmap, x1", "HEX TABLES 0123456789ABCDEF")]
    yy = y + 22
    for key, desc, sample in samples:
        cv.text(120, yy, key, "mono_s", C["text3"], "ls")
        cv.text(160, yy, desc, "s", C["text2"], "ls")
        if key == "px":
            cv.text5x7(400, yy - 7, sample, C["text"])
        else:
            cv.text(400, yy, sample, key, C["text"], "ls")
        yy += {"xs": 18, "s": 18, "m": 22, "l": 26, "xl": 30, "xxl": 30, "mono": 18, "px": 16}[key]
    # components
    y = 410
    cv.fill(12, y - 10, 776, 1, C["border"])
    cv.text(12, y + 4, "PARTS", "xs", C["text2"], "lm")
    x = 120
    for st in ("RUN", "STOP", "SINGLE", "WAIT"):
        scol = {"RUN": C["run"], "STOP": C["stop"], "SINGLE": C["info"], "WAIT": C["wait"]}[st]
        pill(cv, x, y - 6, 62, 20, scol, st, "badge", C["black"], r=5)
        x += 68
    for num, col in (("1", C["ch1"]), ("2", C["ch2"]), ("M", C["math"]), ("H", hx("#CBD5E1")), ("T", C["trig"])):
        badge(cv, x, y - 7, 22, num, col)
        x += 28
    remote_badge(cv, x + 84, "USB", y=y - 7)
    x = 120
    y2 = 448
    for kind, txt in (("start", "S"), ("addr", "ID 1A3"), ("ctrl", "DLC 8"), ("data", "'l' 6C"), ("crc", "CRC ✓"),
                      ("ack", "ACK"), ("idle", "EOF"), ("err", "FE")):
        w_ = max(24, F["mono_s"].width(txt) + 14)
        field(cv, x, x + w_, y2, 18, kind, txt)
        x += w_ + 6
    cv.save("09_style_sheet.png")


def main():
    load_fonts()
    screen_main()
    screen_remote()
    screen_remote_toast()
    screen_menu()
    screen_autodetect()
    screen_ws2812()
    screen_uart()
    screen_can()
    screen_dmx()
    screen_style()


if __name__ == "__main__":
    main()
