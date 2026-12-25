#!/usr/bin/env python3
"""Build target/splash_data.h from ui_assets/frames/opentrace-animated.svg.

Parses the SVG (stdlib + numpy only), flattens paths to polygons (M L H V A Z,
tolerance 0.25 px at 480x480), converts strokes of rects / circles / lines /
polygons to filled rings (outer contour visually CCW, holes CW, all shapes are
nonzero-fill), keeps the two trace polylines as strokes (partial drawing at run
time) and extracts the CSS timeline (keyframe windows, easing, durations).

Output units: coordinates are int16 in 1/16 viewBox unit (512 x 512 canvas).
"""
import math
import os
import re
import sys
import xml.etree.ElementTree as ET

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "ui_assets/frames/opentrace-animated.svg")
OUT = os.path.join(ROOT, "target/splash_data.h")

VIEW = 512.0
TARGET_PX = 480.0
TOL = 0.25 * VIEW / TARGET_PX          # flattening tolerance in viewBox units
Q = 16                                  # fixed point: 1/16 unit
MAXDATA = 6144

ANIM = dict(NONE=0, FADE=1, FADE_OPAQUE=2, SLIDE=3, MOVE=4, TRACE=5)


# helpers
def strip_ns(tag):
    return tag.split("}")[-1]


def parse_color(s):
    s = s.strip()
    assert s.startswith("#") and len(s) == 7, s
    return tuple(int(s[i:i + 2], 16) for i in (1, 3, 5))


def rgb565(c):
    return ((c[0] >> 3) << 11) | ((c[1] >> 2) << 5) | (c[2] >> 3)


def mat_mul(a, b):
    """a o b (apply b first). Matrix = (a,b,c,d,e,f): x' = a x + c y + e."""
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5])


def mat_apply(m, p):
    return (m[0] * p[0] + m[2] * p[1] + m[4], m[1] * p[0] + m[3] * p[1] + m[5])


IDENT = (1, 0, 0, 1, 0, 0)


def translate(x, y):
    return (1, 0, 0, 1, x, y)


def rotate(deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return (c, s, -s, c, 0, 0)


def parse_transform(s):
    m = IDENT
    if not s:
        return m
    for fn, args in re.findall(r"(\w+)\s*\(([^)]*)\)", s):
        v = [float(x) for x in re.findall(r"-?\d*\.?\d+", args)]
        if fn == "translate":
            m = mat_mul(m, translate(v[0], v[1] if len(v) > 1 else 0))
        elif fn == "rotate":
            m = mat_mul(m, rotate(v[0]))
        else:
            raise ValueError("transform " + fn)
    return m


def step_angle(r):
    """Angular step so that the chord error stays below TOL."""
    if r <= TOL:
        return math.pi / 2
    return min(math.pi / 2, 2 * math.acos(1 - TOL / r))


# CSS
EASINGS = {
    "ease-out": (0, 0, 0.58, 1), "ease": (0.25, 0.1, 0.25, 1),
    "ease-in": (0.42, 0, 1, 1), "ease-in-out": (0.42, 0, 0.58, 1),
    "linear": (0, 0, 1, 1),
}


def parse_decl(body):
    d = {}
    for part in body.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            d[k.strip()] = v.strip()
    return d


def parse_css(css):
    kf = {}
    for m in re.finditer(r"@keyframes\s+([\w-]+)\s*\{((?:[^{}]*\{[^{}]*\})*)\s*\}", css):
        stops = []
        for s in re.finditer(r"([\d.%,\s]+)\{([^}]*)\}", m.group(2)):
            pcts = [float(p.strip().rstrip("%")) for p in s.group(1).split(",") if p.strip()]
            stops.append((pcts, parse_decl(s.group(2))))
        stops.sort(key=lambda s: min(s[0]))
        kf[m.group(1)] = stops
    rest = re.sub(r"@keyframes\s+[\w-]+\s*\{(?:[^{}]*\{[^{}]*\})*\s*\}", "", css)
    classes = {}
    for m in re.finditer(r"\.([\w-]+)\s*\{([^}]*)\}", rest):
        decl = parse_decl(m.group(2))
        spec = {}
        if "stroke-dasharray" in decl:
            spec["dash"] = float(decl["stroke-dasharray"])
        a = decl.get("animation")
        if a:
            cb = re.search(r"cubic-bezier\(([^)]*)\)", a)
            if cb:
                ease = tuple(float(x) for x in cb.group(1).split(","))
                a = a.replace(cb.group(0), "")
            else:
                ease = (0.25, 0.1, 0.25, 1)
                for k, v in EASINGS.items():
                    if re.search(r"(?<![\w-])" + k + r"(?![\w-])", a):
                        ease = v
            toks = a.split()
            name = toks[0]
            dur = [float(t[:-1]) * 1000 for t in toks if re.fullmatch(r"[\d.]+s", t)][0]
            spec.update(name=name, dur=dur, ease=ease)
        classes[m.group(1)] = spec
    return kf, classes


def make_anim(spec, kf):
    """Reduce a CSS animation to a window [t0, t0+tlen] + typed endpoints."""
    stops = kf[spec["name"]]
    first, last = stops[0], stops[-1]
    dur = spec["dur"]
    t0 = round(max(first[0]) / 100 * dur)
    t1 = round(min(last[0]) / 100 * dur)
    a = dict(t0=t0, tlen=t1 - t0, ease=spec["ease"], dur=dur)
    f, l = first[1], last[1]
    if "stroke-dashoffset" in f:
        dash = spec["dash"]
        a["kind"] = "trace"
        a["len0"] = dash - float(f["stroke-dashoffset"])
        a["len1"] = dash - float(l["stroke-dashoffset"])
    elif "transform" in f:
        def tr(s):
            r = {"t": (0.0, 0.0), "rot": 0.0}
            m = re.search(r"translate\(\s*(-?[\d.]+)(?:px)?\s*,\s*(-?[\d.]+)", s)
            if m:
                r["t"] = (float(m.group(1)), float(m.group(2)))
            m = re.search(r"translateY\(\s*(-?[\d.]+)", s)
            if m:
                r["t"] = (0.0, float(m.group(1)))
            m = re.search(r"rotate\(\s*(-?[\d.]+)", s)
            if m:
                r["rot"] = float(m.group(1))
            return r
        s0, s1 = tr(f["transform"]), tr(l["transform"])
        a["tr0"], a["tr1"], a["rot"] = s0["t"], s1["t"], s1["rot"]
        assert s0["rot"] == s1["rot"]
        a["kind"] = "move" if "rotate" in f["transform"] else "slide"
        a["op0"], a["op1"] = float(f.get("opacity", 1)), float(l.get("opacity", 1))
    else:
        a["kind"] = "fade"
        a["op0"], a["op1"] = float(f["opacity"]), float(l["opacity"])
    return a


def ease_table(e):
    """65 samples (u16) of cubic-bezier(e) y over x in [0,1]."""
    x1, y1, x2, y2 = e

    def bx(s):
        return 3 * (1 - s) ** 2 * s * x1 + 3 * (1 - s) * s * s * x2 + s ** 3

    def by(s):
        return 3 * (1 - s) ** 2 * s * y1 + 3 * (1 - s) * s * s * y2 + s ** 3

    out = []
    for i in range(65):
        u = i / 64
        lo, hi = 0.0, 1.0
        for _ in range(60):
            mid = (lo + hi) / 2
            if bx(mid) < u:
                lo = mid
            else:
                hi = mid
        out.append(int(round(by((lo + hi) / 2) * 65535)))
    out[0], out[-1] = 0, 65535
    return out


# geometry
def arc_points(x1, y1, rx, ry, phi_deg, fa, fs, x2, y2):
    if (x1, y1) == (x2, y2):
        return []
    rx, ry = abs(rx), abs(ry)
    if rx == 0 or ry == 0:
        return [(x2, y2)]
    phi = math.radians(phi_deg)
    cp, sp = math.cos(phi), math.sin(phi)
    dx2, dy2 = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx2 + sp * dy2, -sp * dx2 + cp * dy2
    lam = x1p ** 2 / rx ** 2 + y1p ** 2 / ry ** 2
    if lam > 1:
        rx *= math.sqrt(lam)
        ry *= math.sqrt(lam)
    num = rx ** 2 * ry ** 2 - rx ** 2 * y1p ** 2 - ry ** 2 * x1p ** 2
    den = rx ** 2 * y1p ** 2 + ry ** 2 * x1p ** 2
    co = math.sqrt(max(0.0, num / den))
    if fa == fs:
        co = -co
    cxp, cyp = co * rx * y1p / ry, -co * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2
    th1 = math.atan2((y1p - cyp) / ry, (x1p - cxp) / rx)
    dth = math.atan2((-y1p - cyp) / ry, (-x1p - cxp) / rx) - th1
    if not fs and dth > 0:
        dth -= 2 * math.pi
    if fs and dth < 0:
        dth += 2 * math.pi
    n = max(1, math.ceil(abs(dth) / step_angle(max(rx, ry))))
    pts = []
    for k in range(1, n + 1):
        th = th1 + dth * k / n
        ex, ey = rx * math.cos(th), ry * math.sin(th)
        pts.append((cx + ex * cp - ey * sp, cy + ex * sp + ey * cp))
    pts[-1] = (x2, y2)
    return pts


def parse_path(d):
    toks = re.findall(r"[A-Za-z]|-?\d*\.?\d+(?:[eE]-?\d+)?", d)
    subs, cur = [], None
    x = y = sx = sy = 0.0
    i, cmd = 0, None

    def num():
        nonlocal i
        v = float(toks[i])
        i += 1
        return v

    while i < len(toks):
        if toks[i].isalpha():
            cmd = toks[i]
            i += 1
            if cmd in "Zz":
                if cur:
                    subs.append(cur)
                cur = None
                x, y = sx, sy
            continue
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            nx, ny = num(), num()
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            sx, sy = x, y
            if cur:
                subs.append(cur)
            cur = [(x, y)]
            cmd = "l" if rel else "L"
        elif c == "L":
            nx, ny = num(), num()
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            cur.append((x, y))
        elif c == "H":
            nx = num()
            x = x + nx if rel else nx
            cur.append((x, y))
        elif c == "V":
            ny = num()
            y = y + ny if rel else ny
            cur.append((x, y))
        elif c == "A":
            rx, ry, rot, fa, fs = num(), num(), num(), int(num()), int(num())
            nx, ny = num(), num()
            if rel:
                nx, ny = x + nx, y + ny
            cur.extend(arc_points(x, y, rx, ry, rot, fa, fs, nx, ny))
            x, y = nx, ny
        else:
            raise ValueError("path command " + cmd)
    if cur:
        subs.append(cur)
    return subs


def clean(poly):
    out = []
    for p in poly:
        if not out or (abs(p[0] - out[-1][0]) > 1e-9 or abs(p[1] - out[-1][1]) > 1e-9):
            out.append(p)
    while len(out) > 1 and abs(out[0][0] - out[-1][0]) < 1e-9 and abs(out[0][1] - out[-1][1]) < 1e-9:
        out.pop()
    return out


def area(poly):
    """Signed shoelace sum in y-down coordinates (negative = visually CCW)."""
    a = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        a += x0 * y1 - x1 * y0
    return a / 2


def orient(poly, outer=True):
    a = area(poly)
    if (outer and a > 0) or (not outer and a < 0):
        return poly[::-1]
    return poly


def point_in(poly, p):
    x, y = p
    inside = False
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        if (y0 > y) != (y1 > y):
            if x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
                inside = not inside
    return inside


def normalise_fill(contours, rule):
    """Orient contours so that plain nonzero filling gives the SVG result."""
    out = []
    for i, c in enumerate(contours):
        if rule == "evenodd" or len(contours) > 1:
            # probe with the polygon centroid-ish: first vertex nudged to the middle of edge 0
            p = ((c[0][0] + c[1][0]) / 2, (c[0][1] + c[1][1]) / 2)
            depth = sum(1 for j, o in enumerate(contours) if j != i and point_in(o, p))
            out.append(orient(c, depth % 2 == 0))
        else:
            out.append(orient(c, True))
    return out


def circle_poly(cx, cy, r):
    n = max(8, math.ceil(2 * math.pi / step_angle(r)))
    return [(cx + r * math.cos(2 * math.pi * k / n), cy + r * math.sin(2 * math.pi * k / n)) for k in range(n)]


def rrect_poly(x, y, w, h, r):
    r = max(0.0, min(r, w / 2, h / 2))
    if r <= 1e-9:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    n = max(1, math.ceil((math.pi / 2) / step_angle(r)))
    pts = []
    for cx, cy, a0 in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0), (x + r, y + h - r, 90), (x + r, y + r, 180)):
        for k in range(n + 1):
            a = math.radians(a0 + 90.0 * k / n)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def stroke_rrect(x, y, w, h, rx, sw):
    hw = sw / 2
    outer = rrect_poly(x - hw, y - hw, w + 2 * hw, h + 2 * hw, rx + hw)
    res = [orient(clean(outer), True)]
    if w - 2 * hw > 0 and h - 2 * hw > 0:
        res.append(orient(clean(rrect_poly(x + hw, y + hw, w - 2 * hw, h - 2 * hw, max(rx - hw, 0))), False))
    return res


def stroke_line(x1, y1, x2, y2, sw, cap):
    hw = sw / 2
    dx, dy = x2 - x1, y2 - y1
    L = math.hypot(dx, dy)
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux
    if cap == "butt":
        return [orient([(x1 + nx * hw, y1 + ny * hw), (x2 + nx * hw, y2 + ny * hw),
                        (x2 - nx * hw, y2 - ny * hw), (x1 - nx * hw, y1 - ny * hw)], True)]
    th = math.atan2(uy, ux)
    n = max(2, math.ceil(math.pi / step_angle(hw)))
    pts = []
    for cx, cy, a0 in ((x2, y2, th - math.pi / 2), (x1, y1, th + math.pi / 2)):
        for k in range(n + 1):
            a = a0 + math.pi * k / n
            pts.append((cx + hw * math.cos(a), cy + hw * math.sin(a)))
    return [orient(clean(pts), True)]


def stroke_polygon_round(pts, sw):
    """Closed convex polygon with round joins -> outer (arcs) + inner (mitre) rings."""
    hw = sw / 2
    n = len(pts)
    cx = sum(p[0] for p in pts) / n
    cy = sum(p[1] for p in pts) / n
    norms = []
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        dx, dy = x1 - x0, y1 - y0
        L = math.hypot(dx, dy)
        nx, ny = dy / L, -dx / L
        mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        if (mx + nx - cx) ** 2 + (my + ny - cy) ** 2 < (mx - cx) ** 2 + (my - cy) ** 2:
            nx, ny = -nx, -ny
        norms.append((nx, ny))
    outer, inner = [], []
    for i in range(n):
        n0, n1 = norms[i - 1], norms[i]
        a0, a1 = math.atan2(n0[1], n0[0]), math.atan2(n1[1], n1[0])
        da = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi
        k = max(1, math.ceil(abs(da) / step_angle(hw)))
        for j in range(k + 1):
            a = a0 + da * j / k
            outer.append((pts[i][0] + hw * math.cos(a), pts[i][1] + hw * math.sin(a)))
        d = 1 + n0[0] * n1[0] + n0[1] * n1[1]
        inner.append((pts[i][0] - hw * (n0[0] + n1[0]) / d, pts[i][1] - hw * (n0[1] + n1[1]) / d))
    return [orient(clean(outer), True), orient(inner, False)]


# scene
class Item:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def bbox_of(contours):
    xs = [p[0] for c in contours for p in c]
    ys = [p[1] for c in contours for p in c]
    return (min(xs), min(ys), max(xs), max(ys))


def overlap(a, b):
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def build_scene(root, kf, classes):
    items = []
    grads = {}
    for g in root.iter():
        if strip_ns(g.tag) == "linearGradient":
            stops = [(float(s.get("offset").rstrip("%")) / 100, parse_color(s.get("stop-color")))
                     for s in g if strip_ns(s.tag) == "stop"]
            grads[g.get("id")] = stops
    bg = None

    def anim_for(el, inherited):
        for c in (el.get("class") or "").split():
            if c in classes and "name" in classes[c]:
                return make_anim(classes[c], kf), classes[c]
        return inherited

    def walk(el, M, owner):
        nonlocal bg
        for ch in el:
            tag = strip_ns(ch.tag)
            if tag in ("style", "defs"):
                continue
            own = anim_for(ch, owner)
            M2 = mat_mul(M, parse_transform(ch.get("transform")))
            if tag == "g":
                if own and own[0]["kind"] == "move" and own is not owner:
                    a = own[0]
                    base = mat_mul(M, IDENT)
                    lin = (M[0], M[1], M[2], M[3], 0, 0)
                    a["abs0"] = mat_apply(M, a["tr0"])
                    a["abs1"] = mat_apply(M, a["tr1"])
                    walk(ch, mat_mul(lin, rotate(a["rot"])), own)
                else:
                    walk(ch, M2, own)
                continue
            if tag == "rect" and ch.get("fill") and ch.get("width") == "512":
                bg = parse_color(ch.get("fill"))
                continue
            handle(ch, tag, M2, own, grads, items, bg)

    walk(root, IDENT, None)
    return items, bg, grads


def paint(el, key):
    v = el.get(key)
    return None if v in (None, "none") else v


def handle(el, tag, M, own, grads, items, bg):
    f, s = paint(el, "fill"), paint(el, "stroke")
    sw = float(el.get("stroke-width", 1))
    cap = el.get("stroke-linecap", "butt")
    fnum = lambda k, d=0.0: float(el.get(k, d))
    out = []   # (contours local, color)

    def emit(contours, color, rule="nonzero"):
        out.append((contours, color, rule))

    if tag == "path":
        subs = [clean(p) for p in parse_path(el.get("d"))]
        subs = [p for p in subs if len(p) >= 3] if f else subs
        if f:
            emit(subs, parse_color(f), el.get("fill-rule", "nonzero"))
        if s:
            assert s.startswith("url(") and own and own[0]["kind"] == "trace", "static path strokes unsupported"
            gid = s[5:-1]
            pl = [mat_apply(M, p) for p in subs[0]]
            items.append(Item(kind="trace", pts=pl, width=sw, grad=grads[gid], anim=own[0], color=None))
            return
    elif tag == "line":
        assert s
        emit(stroke_line(fnum("x1"), fnum("y1"), fnum("x2"), fnum("y2"), sw, cap), parse_color(s))
    elif tag == "rect":
        x, y, w, h = fnum("x"), fnum("y"), fnum("width"), fnum("height")
        rx = fnum("rx")
        if f:
            emit([orient(clean(rrect_poly(x, y, w, h, rx)), True)], parse_color(f))
        if s:
            emit(stroke_rrect(x, y, w, h, rx, sw), parse_color(s))
    elif tag == "circle":
        cx, cy, r = fnum("cx"), fnum("cy"), fnum("r")
        assert not s
        emit([orient(circle_poly(cx, cy, r), True)], parse_color(f))
    elif tag == "polygon":
        pts = [tuple(float(v) for v in p.split(",")) for p in el.get("points").split()]
        if f:
            emit([orient(pts, True)], parse_color(f))
        if s:
            assert el.get("stroke-linejoin") == "round"
            emit(stroke_polygon_round(pts, sw), parse_color(s))
    else:
        raise ValueError(tag)
    for contours, color, rule in out:
        contours = normalise_fill(contours, rule) if rule == "evenodd" else contours
        ct = [[mat_apply(M, p) for p in c] for c in contours]
        items.append(Item(kind="poly", contours=ct, color=color, anim=own[0] if own else None, bg_fill=False))


def merge_items(items, bg):
    # drop background-coloured fills that cover nothing; keep the rest in painter order
    kept = []
    for it in items:
        if it.kind == "poly":
            it.bbox = bbox_of(it.contours)
        else:
            xs = [p[0] for p in it.pts]
            ys = [p[1] for p in it.pts]
            it.bbox = (min(xs), min(ys), max(xs), max(ys))
        kept.append(it)
    res = []
    for idx, it in enumerate(items):
        if it.kind == "poly" and it.color == bg:
            # compare against everything painted before this item (excluding itself)
            prev = [o for o in items[:idx] if o.bbox is not None]
            # footprint of moving things: use the union over both endpoints
            hit = False
            for o in prev:
                bb = full_bbox(o)
                if overlap(bb, full_bbox(it)):
                    hit = True
            if not hit:
                continue
            it.opaque = True
        else:
            it.opaque = False
        res.append(it)
    merged = []
    for it in res:
        if (merged and it.kind == "poly" and merged[-1].kind == "poly" and merged[-1].color == it.color
                and merged[-1].anim is it.anim and merged[-1].opaque == it.opaque):
            merged[-1].contours += it.contours
            merged[-1].bbox = (min(merged[-1].bbox[0], it.bbox[0]), min(merged[-1].bbox[1], it.bbox[1]),
                               max(merged[-1].bbox[2], it.bbox[2]), max(merged[-1].bbox[3], it.bbox[3]))
        else:
            merged.append(it)
    return merged


def full_bbox(it):
    """bbox over the whole animation (slide / move)."""
    x0, y0, x1, y1 = it.bbox
    if it.kind == "trace":
        r = it.width / 2
        return (x0 - r, y0 - r, x1 + r, y1 + r)
    a = it.anim
    if a and a["kind"] == "slide":
        dy = a["tr0"][1] - a["tr1"][1]
        return (x0, y0, x1, y1 + max(dy, 0))
    if a and a["kind"] == "move":
        ax, ay = a["abs0"]
        bx, by = a["abs1"]
        return (x0 + min(ax, bx), y0 + min(ay, by), x1 + max(ax, bx), y1 + max(ay, by))
    return (x0, y0, x1, y1)


def quant(v):
    return int(round(v * Q))


def emit_header(items, bg, grads, path):
    pts, cnts, shapes = [], [], []
    eases = []
    for it in items:
        a = it.anim
        e = None
        if a:
            e = tuple(a["ease"])
            if e not in eases:
                eases.append(e)
    gl = []
    moves = []
    cb = [1e9, 1e9, -1e9, -1e9]
    for it in items:
        a = it.anim
        fb = full_bbox(it)
        cb = [min(cb[0], fb[0]), min(cb[1], fb[1]), max(cb[2], fb[2]), max(cb[3], fb[3])]
        row = [0] * 10
        row[0] = len(pts) // 2
        if it.kind == "poly":
            cs = []
            for c in it.contours:
                q = [(quant(p[0]), quant(p[1])) for p in c]
                q = clean(q)
                if len(q) >= 3:
                    cs.append(q)
            row[1] = len(cs)
            row[2] = len(cnts)
            for q in cs:
                cnts.append(len(q))
                for p in q:
                    pts += [p[0], p[1]]
            row[3] = rgb565(it.color)
        else:
            q = [(quant(p[0]), quant(p[1])) for p in it.pts]
            row[1] = 1 | (1 << 8)
            row[2] = len(cnts)
            cnts.append(len(q))
            for p in q:
                pts += [p[0], p[1]]
            row[8] = quant(it.width / 2)
            stops = it.grad
            gx = (quant(min(p[0] for p in it.pts)), quant(max(p[0] for p in it.pts)))
            gl.append((gx, stops))
            row[9] = len(gl)
        if a:
            row[4], row[5] = a["t0"], a["tlen"]
            k = a["kind"]
            ez = eases.index(tuple(a["ease"]))
            if k == "trace":
                assert abs(a["len0"]) < 1e-9
                an, row[7] = ANIM["TRACE"], quant(a["len1"])
            elif k == "fade":
                an = ANIM["FADE_OPAQUE"] if it.opaque else ANIM["FADE"]
            elif k == "slide":
                an, row[7] = ANIM["SLIDE"], quant(a["tr0"][1] - a["tr1"][1])
            else:
                an = ANIM["MOVE"]
                row[7] = len(moves) // 4
                moves += [quant(a["abs0"][0]), quant(a["abs0"][1]), quant(a["abs1"][0]), quant(a["abs1"][1])]
            row[6] = an | (ez << 4)
        else:
            row[6] = ANIM["NONE"]
        shapes.append(row)

    margin = 1.0
    cbx = [quant(cb[0] - margin), quant(cb[1] - margin), quant(cb[2] + margin), quant(cb[3] + margin)]
    tabs = [ease_table(e) for e in eases]
    tend = max(it.anim["t0"] + it.anim["tlen"] for it in items if it.anim)
    tend = int(math.ceil(max(a["dur"] for a in {id(i.anim): i.anim for i in items if i.anim}.values())))
    tend = max(tend, max(i.anim["t0"] + i.anim["tlen"] for i in items if i.anim))

    def arr(name, typ, vals, per=12, hexv=False):
        s = "static const %s %s[%d] = {\n" % (typ, name, len(vals))
        for i in range(0, len(vals), per):
            chunk = vals[i:i + per]
            s += "  " + ",".join(("0x%04X" % v) if hexv else str(v) for v in chunk) + ",\n"
        return s + "};\n"

    def arr2(name, typ, rows, per=64):
        s = "static const %s %s[%d][%d] = {\n" % (typ, name, len(rows), len(rows[0]))
        for r in rows:
            s += "  {"
            for i in range(0, len(r), per):
                s += (",\n   " if i else "") + ",".join(str(v) for v in r[i:i + per])
            s += "},\n"
        return s + "};\n"

    size = 2 * len(pts) + len(cnts) + 2 * 10 * len(shapes) + 2 * 65 * len(tabs) + 2 * len(moves)
    grad_bytes = 0
    gx_arr, gs_arr = [], []
    for (gx, stops) in gl:
        gx_arr += list(gx)
        for off, col in stops:
            gs_arr += [int(round(off * 255)), col[0], col[1], col[2]]
        grad_bytes += 4 + 4 * len(stops)
    size += grad_bytes
    nst = len(gl[0][1]) if gl else 0
    assert all(len(g[1]) == nst for g in gl)

    h = "/* Generated by tools/splash_build.py from ui_assets/frames/opentrace-animated.svg. Do not edit.\n"
    h += " * units: int16 = 1/16 viewBox unit (canvas 512x512); outer contours visually CCW, holes CW; fill = nonzero.\n"
    h += " * data size: %d bytes (%d points, %d contours, %d shapes) */\n" % (size, len(pts) // 2, len(cnts), len(shapes))
    h += "#define SD_NSHAPES %d\n#define SD_T_END %d\n#define SD_BG565 0x%04X\n" % (len(shapes), tend, rgb565(bg))
    h += "#define SD_NSTOPS %d\n" % nst
    h += "#define SD_CX0 %d\n#define SD_CY0 %d\n#define SD_CX1 %d\n#define SD_CY1 %d\n" % tuple(cbx)
    h += "#define SD_DATA_BYTES %d\n" % size
    h += "/* shape: pt_off, nc|kind<<8, cn_off, rgb565, t0_ms, tlen_ms, anim|ease<<4, param, radius, grad+1\n"
    h += "   anim: 0 none, 1 fade, 2 fade (opaque), 3 slide-up, 4 move, 5 trace-draw; kind: 0 polygon set, 1 stroke polyline */\n"
    h += arr2("sd_shape", "unsigned short", shapes)
    h += arr("sd_pts", "short", pts, per=16)
    h += arr("sd_cnt", "unsigned char", cnts, per=24)
    h += arr2("sd_ease", "unsigned short", tabs, per=13)
    if moves:
        h += arr("sd_move", "short", moves, per=4)
    if gl:
        h += arr("sd_gx", "short", gx_arr, per=2)
        h += arr("sd_gs", "unsigned char", gs_arr, per=4)
    with open(path, "w") as fh:
        fh.write(h)
    return size, len(pts) // 2, len(cnts), len(shapes), cb


def main():
    tree = ET.parse(SRC)
    root = tree.getroot()
    css = "".join(e.text or "" for e in root.iter() if strip_ns(e.tag) == "style")
    kf, classes = parse_css(css)
    items, bg, grads = build_scene(root, kf, classes)
    items = merge_items(items, bg)
    size, npts, ncnt, nsh, cb = emit_header(items, bg, grads, OUT)
    print("splash_data.h: %d bytes data, %d points, %d contours, %d shapes, content bbox %s"
          % (size, npts, ncnt, nsh, tuple(round(v, 1) for v in cb)))
    for it in items:
        print("  %-5s anim=%-6s opaque=%s col=%s" % (it.kind, it.anim and it.anim["kind"], getattr(it, "opaque", None), it.color))
    if size > MAXDATA:
        print("ERROR: data larger than %d bytes" % MAXDATA)
        sys.exit(1)


if __name__ == "__main__":
    main()
