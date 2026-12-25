"""An independent judge of the scope picture (Experimental). It takes the 800 x 480 RGB565 screenshot of otd and works out, from the pixels alone, what a
person at the scope would see: the grid (found from its dots, not from constants of the firmware), the traces by their colour, the zero and trigger markers,
the cards and bars (read with the glyph reader of textread.py). Tests compare these readings with the signal that was fed in and with the numbers the
screen claims; nothing here calls into otd or trusts a value it computed."""
import re
from dataclasses import dataclass, field

import numpy as np

from . import textread as tr

W, H = 800, 480
BG = np.array([8, 12, 16])
BORDER_COLOR = (32, 48, 64)


def rgb_from565(fb):
    fb = np.asarray(fb, dtype=np.uint16)
    return np.stack([((fb >> 11) & 31) << 3, ((fb >> 5) & 63) << 2, (fb & 31) << 3], -1).astype(np.uint8)


def _colors(rgb, top=14):
    keys = rgb[..., 0].astype(np.int32) * 65536 + rgb[..., 1].astype(np.int32) * 256 + rgb[..., 2]
    vals, counts = np.unique(keys, return_counts=True)
    order = np.argsort(-counts)[:top]
    return [((int(vals[i]) >> 16, (int(vals[i]) >> 8) & 255, int(vals[i]) & 255), int(counts[i])) for i in order]


@dataclass
class Frame:
    x0: int
    y0: int
    x1: int
    y1: int                           # inner box, x1 / y1 exclusive

    @property
    def w(self):
        return self.x1 - self.x0

    @property
    def h(self):
        return self.y1 - self.y0


@dataclass
class Grid:
    xs: list
    ys: list
    px_x: float
    px_y: float
    nx: float
    ny: float
    color: tuple


def _runs(v):
    """longest run of True in a 1-d bool array -> (start, length)"""
    best = (0, 0)
    n = 0
    for i, b in enumerate(v):
        if b:
            n += 1
            if n > best[1]:
                best = (i - n + 1, n)
        else:
            n = 0
    return best


def find_frame(rgb):
    """the rectangle that holds the grid: border = long straight lines of one colour; the vertical lines give the height, the horizontal ones the width"""
    cand = [c for c, n in _colors(rgb, 16) if n > 600 and not (abs(np.array(c) - BG).sum() < 6)]
    for c in cand:
        m = (rgb == np.array(c, np.uint8)).all(-1)
        vs = [(x,) + _runs(m[:, x]) for x in range(0, 700) if m[:, x].sum() >= 380]
        vs = [v for v in vs if v[2] >= 190]
        hs = [(y,) + _runs(m[y, :]) for y in range(20, 470) if m[y, :700].sum() >= 560]
        hs = [h for h in hs if 560 <= h[2] < 760]          # the line over the whole screen width is the top bar's edge
        if len(vs) >= 2 and len(hs) >= 2:
            lx, rx = vs[0][0], vs[-1][0]
            ty, by = hs[0][0], hs[-1][0]
            return Frame(int(lx) + 1, int(ty) + 1, int(rx), int(by))
    return None


def find_grid(rgb, fr):
    """grid lines from their dots: the dark colour whose pixels pile up in a few columns and rows at an even spacing (banners and panels do not)"""
    g = rgb[fr.y0:fr.y1, fr.x0:fr.x1]
    cands = []
    for c, n in _colors(g, 16):
        if abs(np.array(c) - BG).sum() < 6 or n < 400 or max(c) > 110:       # grid dots are dark; traces and text are bright
            continue
        m = (g == np.array(c, np.uint8)).all(-1)
        cands.append((int(m.sum(0).max()), c, m))
    for _, c, m in sorted(cands, key=lambda t: -t[0]):
        cs, rs = m.sum(0), m.sum(1)
        if cs.max() < 0.12 * fr.h:
            continue
        xs, ys = _merge([int(i) for i in np.flatnonzero(cs >= 0.45 * cs.max())]), _merge([int(i) for i in np.flatnonzero(rs >= 0.45 * rs.max())])
        if len(xs) < 3 or len(ys) < 3:
            continue
        dx, dy = np.diff(xs), np.diff(ys)
        px, py = float(np.median(dx)), float(np.median(dy))
        # an even raster: every gap is a whole multiple of the pitch
        if any(abs(d / px - round(d / px)) > 0.1 for d in dx) or any(abs(d / py - round(d / py)) > 0.1 for d in dy):
            continue
        return Grid([fr.x0 + x for x in xs], [fr.y0 + y for y in ys], px, py, fr.w / px, fr.h / py, c)
    return None


def _merge(v):
    out = []
    for i in v:
        if out and i - out[-1][-1] <= 1:
            out[-1].append(i)
        else:
            out.append([i])
    return [float(np.mean(g)) for g in out]


# traces

def chan_mask(rgb, color, thr=0.6, perp=0.15):
    """pixels whose colour is the channel colour at least `thr` strong (anti-aliased edges stay out)"""
    c = np.array(color, np.float32) - BG
    d = rgb.astype(np.float32) - BG
    proj = (d @ c) / float(c @ c)
    res = np.linalg.norm(d - proj[..., None] * c, axis=-1) / float(np.linalg.norm(c))
    return (proj >= thr) & (res < perp)


@dataclass
class Trace:
    top: np.ndarray                   # per column: first lit row (absolute y), nan = none
    bot: np.ndarray
    mid: np.ndarray                   # mean lit row
    x0: int                           # absolute x of column 0
    cover: float                      # share of columns with a lit pixel

    def valid(self):
        return ~np.isnan(self.mid)


def extract_trace(rgb, fr, color, skip=None, thr=0.6):
    """the trace of one channel inside the grid. skip = list of rectangles (x0, y0, x1, y1) that other things cover (toast, popups)."""
    sub = rgb[fr.y0:fr.y1, fr.x0:fr.x1]
    m = chan_mask(sub, color, thr)
    weak = chan_mask(sub, color, 0.3)                   # steep edges of a fast signal are drawn thin and dim: used only in columns with no strong pixel
    for (a, b, c, d) in skip or []:
        sl = (slice(max(0, b - fr.y0), max(0, d - fr.y0)), slice(max(0, a - fr.x0), max(0, c - fr.x0)))
        m[sl] = False
        weak[sl] = False
    n = m.shape[1]
    top = np.full(n, np.nan)
    bot = np.full(n, np.nan)
    mid = np.full(n, np.nan)
    ys = np.arange(m.shape[0])
    for x in range(n):
        r = ys[m[:, x]]
        if not len(r):
            r = ys[weak[:, x]]
        if len(r):
            top[x], bot[x], mid[x] = r[0] + fr.y0, r[-1] + fr.y0, r.mean() + fr.y0
    return Trace(top, bot, mid, fr.x0, float((~np.isnan(mid)).mean()))


def find_overlays(rgb, fr):
    """cards that float over the grid (key fact, notice line, popups): rectangles of one panel colour, found band by band; [] when there are none"""
    sub = rgb[fr.y0:fr.y1, fr.x0:fr.x1]
    out = []
    for c, n in _colors(sub, 10):
        if abs(np.array(c) - BG).sum() < 6 or n < 3000 or max(c) > 60:
            continue
        m = (sub == np.array(c, np.uint8)).all(-1)
        rows = m.sum(1) > 120
        y = 0
        while y < len(rows):
            if rows[y]:
                y1 = y
                while y1 < len(rows) and rows[y1]:
                    y1 += 1
                if y1 - y > 12:
                    cols = np.flatnonzero(m[y:y1].sum(0) > (y1 - y) * 0.5)
                    if len(cols) > 120:
                        out.append((fr.x0 + int(cols[0]), fr.y0 + y, fr.x0 + int(cols[-1]) + 1, fr.y0 + y1))
                y = y1
            else:
                y += 1
    return out


# measuring a trace in divisions

@dataclass
class TraceStats:
    n: int
    vpp_div: float
    vmax_div: float
    vmin_div: float
    mean_div: float
    freq_div: float | None            # cycles per horizontal division (None: fewer than two edges)
    duty: float | None
    crossings: int
    jumps: int
    ups: list = field(default_factory=list)       # x of rising mid-level crossings (columns, sub-pixel)
    downs: list = field(default_factory=list)
    px_x: float = 40.0

    def high_div(self):
        """time of the first complete high phase in divisions (rising to falling edge), None when no such pair is on the screen"""
        for u in self.ups:
            d = [x for x in self.downs if x > u]
            if d:
                return (d[0] - u) / self.px_x
        return None

    def period_div(self):
        if len(self.ups) >= 2:
            return (self.ups[-1] - self.ups[0]) / (len(self.ups) - 1) / self.px_x
        if len(self.downs) >= 2:
            return (self.downs[-1] - self.downs[0]) / (len(self.downs) - 1) / self.px_x
        return None


def trace_stats(tr_, zero_y, px_x, px_y, seg=None):
    """voltage values of the trace in divisions (up positive) against the zero marker; zero crossings of the mid level give the repetition rate"""
    ok = tr_.valid()
    if seg is not None:
        sel = np.zeros_like(ok)
        sel[seg[0]:seg[1]] = True
        ok = ok & sel
    if ok.sum() < 20:
        return None
    top = (zero_y - tr_.top[ok]) / px_y
    bot = (zero_y - tr_.bot[ok]) / px_y
    mid = (zero_y - tr_.mid[ok]) / px_y
    vmax, vmin = float(np.nanmax(top)), float(np.nanmin(bot))
    half = 0.5 * (vmax + vmin)
    xs = np.flatnonzero(ok)
    v = (zero_y - tr_.mid) / px_y
    # edges of the mid level with a 15 % band against ripple
    band = 0.075 * (vmax - vmin)
    state, ups, downs, last = None, [], [], None
    for x in xs:
        val = v[x]
        if val > half + band and state != 1:
            if state == 0 and last is not None:
                x0, v0 = last
                ups.append(x0 + (half - v0) / (val - v0) * (x - x0) if val != v0 else x)
            state = 1
        elif val < half - band and state != 0:
            if state == 1 and last is not None:
                x0, v0 = last
                downs.append(x0 + (half - v0) / (val - v0) * (x - x0) if val != v0 else x)
            state = 0
        last = (x, val)
    freq = None
    if len(ups) >= 2:
        freq = (len(ups) - 1) / ((ups[-1] - ups[0]) / px_x)
    duty = float((v[xs] > half).mean())
    jumps = int((np.abs(np.diff(v[xs])) > 0.45 * (vmax - vmin + 1e-9)).sum())
    return TraceStats(int(ok.sum()), vmax - vmin, vmax, vmin, float(np.nanmean(mid)), freq, duty, len(ups), jumps, ups, downs, px_x)


# markers

def find_markers(rgb, fr, trig_color, ch_colors):
    """zero-volt markers at the left of the grid, the trigger point triangle on the top edge and the level marker at the right edge:
    centroids of the pixels in the colour (None when not found)"""
    out = {}
    for ch, col in ch_colors.items():
        reg = rgb[fr.y0:fr.y1, max(0, fr.x0 - 14):fr.x0 - 1]
        m = chan_mask(reg, col, 0.5)
        ys, xs = np.nonzero(m)
        out[f"zero{ch}"] = float(ys.mean() + fr.y0) if len(ys) >= 6 else None
    t = np.array(trig_color, np.float32)
    top = rgb[fr.y0:fr.y0 + 12, fr.x0:fr.x1].astype(np.float32)
    mt = (np.abs(top - t).sum(-1) < 40)
    ys, xs = np.nonzero(mt)
    out["trig_x"] = float(xs.mean() + fr.x0) if len(xs) >= 6 else None
    # the trigger level marker (a disc with a T) at the right edge has the colour of the trigger source channel
    right = rgb[fr.y0:fr.y1, fr.x1 + 1:fr.x1 + 16]
    for ch, col in ch_colors.items():
        ys, xs = np.nonzero(chan_mask(right, col, 0.6))
        out[f"level{ch}_y"] = float(ys.mean() + fr.y0) if len(ys) >= 30 else None
    return out


# numbers

SI = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}


@dataclass
class Quantity:
    value: float                      # in the base unit
    unit: str                         # base unit without prefix: Hz, V, s, %, ...
    decimals: int
    text: str
    lsd: float = 0.0                  # value of the last shown digit in base units: a correct display is off by at most half of it


def parse_quantity(text):
    """'10.000 kHz' -> 10000.0 Hz; '-12.5 mV'; '80 us' (the micro glyph is read as it is in the font); None when the text is not a plain quantity"""
    t = text.replace("\u2212", "-").strip()
    m = re.match(r"^([+\-]?)(\d+(?:\.\d+)?)\s*([pnuµ\u00b5mkKMG]?)(Hz|V|s|A|W|%|dB|Sa/s|S/s|B|\u00b0)?$", t)
    if not m:
        return None
    sign, num, pre, unit = m.groups()
    dec = len(num.split(".")[1]) if "." in num else 0
    scale = SI[pre]
    return Quantity(float(num) * scale * (-1 if sign == "-" else 1), unit or "", dec, text, 10 ** (-dec) * scale)


# cards, bars (text)

@dataclass
class Block:
    x0: int
    y0: int
    x1: int
    y1: int
    read: tr.Read

    @property
    def text(self):
        return self.read.text

    @property
    def ok(self):
        return self.read.coverage >= 0.7 and bool(self.read.text)


def read_blocks(rgb, box, gap=9, pad=5, local=False):
    """cut the region into blocks of ink and read each one -> [Block] in reading order (lines first); a block that is not text (sparkline, mini-map) comes back with a low coverage"""
    x0, y0, x1, y1 = box
    reg = rgb[y0:y1, x0:x1]
    out = []
    for (a, b, c, d) in tr.split_blocks(reg, gap=gap, local=local):
        ya, yb, xa, xb = max(0, b - pad), min(reg.shape[0], d + pad), max(0, a - pad), min(reg.shape[1], c + pad)
        out.append(Block(x0 + xa, y0 + ya, x0 + xb, y0 + yb, tr.read_text(reg[ya:yb, xa:xb], local=local)))
    return out


@dataclass
class Card:
    index: int
    y0: int
    y1: int
    accent: tuple
    label: str
    value: str
    qty: Quantity | None
    sub: str
    blocks: list = field(default_factory=list)


def saturated(c):
    return max(c) - min(c) > 60


def find_cards(rgb):
    """the stable-value cards of the right column: an accent bar of the channel colour per card (x 668 .. 676); [] while a menu hides them"""
    col = None
    best = 0
    for x in range(664, 680):
        sat = [saturated(tuple(int(v) for v in rgb[y, x])) for y in range(36, 478)]
        n = sum(sat)
        if n > best:
            best, col = n, x
    if col is None or best < 60:
        return []
    out, y = [], 36
    while y < 478:
        if saturated(tuple(int(v) for v in rgb[y, col])):
            y1 = y
            while y1 < 478 and tuple(rgb[y1, col]) == tuple(rgb[y, col]):
                y1 += 1
            if y1 - y >= 30:
                out.append((y, y1, tuple(int(v) for v in rgb[y, col])))
            y = y1
        else:
            y += 1
    cards = []
    for k, (a, b, c) in enumerate(out):
        y0, y1 = a - 8, b + 8
        reg = rgb.copy()
        sub = reg[y0 + 2:y1 - 1, col + 6:797]                # the sparkline is drawn in the accent colour: take it out so that the text beside it stays a block of its own
        sub[chan_mask(sub, c, 0.45, 0.10)] = BG
        blocks = read_blocks(reg, (col + 6, y0 + 2, 797, y1 - 1), gap=10)
        ordered = []
        for bl in sorted(blocks, key=lambda t: (t.y0 + t.y1)):
            if ordered and abs((bl.y0 + bl.y1) / 2 - ordered[-1][0].y0 / 2 - ordered[-1][0].y1 / 2) < 9:
                ordered[-1].append(bl)
            else:
                ordered.append([bl])
        ordered = [sorted(v, key=lambda t: t.x0) for v in ordered]
        label = ordered[0][0].text if ordered else ""
        value = ordered[1][0].text if len(ordered) > 1 else ""
        subtxt = ""
        if len(ordered) > 2:
            texts = [t for t in ordered[2] if t.ok]
            subtxt = texts[-1].text if texts else ""
        cards.append(Card(k, y0, y1, c, label, value, parse_quantity(value), subtxt, blocks))
    return cards


def find_sections(rgb, y=447):
    """the panels of the bottom strip as x ranges"""
    row = rgb[y]
    panel = None
    for c, n in _colors(rgb[y - 2:y + 3], 6):
        if abs(np.array(c) - BG).sum() >= 6 and max(c) < 60:
            panel = c
            break
    if panel is None:
        return []
    m = (row == np.array(panel, np.uint8)).all(-1)
    out, x = [], 0
    while x < W:
        if m[x]:
            x1 = x
            while x1 < W and m[x1]:
                x1 += 1
            if x1 - x >= 30:
                out.append((x, x1))
            x = x1
        else:
            x += 1
    return out


@dataclass
class Section:
    x0: int
    x1: int
    blocks: list

    @property
    def texts(self):
        return [b.text for b in self.blocks if b.ok]


def read_bottom(rgb):
    out = []
    for (a, b) in find_sections(rgb):
        out.append(Section(a, b, read_blocks(rgb, (a + 2, 441, b - 2, 479), gap=7, pad=2)))
    return out


def read_top(rgb):
    return read_blocks(rgb, (0, 2, W, 32), gap=8, pad=2)


# the whole screen

CH_ORDER = ("1", "2", "M", "H", "T")


def _badge_color(rgb, a, b):
    """fill colour of the badge at the left end of a bottom panel (the strongest saturated colour in its first 28 columns); None for an outlined / dark badge"""
    reg = rgb[446:474, a + 3:a + 27].reshape(-1, 3)
    cnt = {}
    for p in map(tuple, reg):
        if saturated(p) or max(p) > 150:
            cnt[p] = cnt.get(p, 0) + 1
    if not cnt:
        return None
    c, n = max(cnt.items(), key=lambda kv: kv[1])
    return tuple(int(v) for v in c) if n > 120 else None


class Screen:
    """everything the judge reads from one picture; the readings are made when asked for and kept"""

    def __init__(self, fb=None, rgb=None, assume_frame=False):
        """assume_frame: an open menu hides the right border of the grid; the frame is then taken from the left, top and bottom borders and the 640 px width"""
        self.rgb = rgb if rgb is not None else rgb_from565(fb)
        self._c = {}
        if assume_frame:
            m = (self.rgb == np.array(BORDER_COLOR, np.uint8)).all(-1)
            cols = [x for x in range(0, 40) if m[:, x].sum() >= 380]
            rows = [y for y in range(20, 80) if m[y, :40].sum() >= 20]
            if cols and rows:
                self._c['frame'] = Frame(cols[0] + 1, rows[0] + 1, cols[0] + 641, rows[0] + 401)

    def _get(self, key, fn):
        if key not in self._c:
            self._c[key] = fn()
        return self._c[key]

    @property
    def frame(self):
        fr = self._get("frame", lambda: find_frame(self.rgb))
        if fr is None:
            raise AssertionError("no scope frame found in the picture")
        return fr

    @property
    def grid(self):
        g = self._get("grid", lambda: find_grid(self.rgb, self.frame))
        if g is None:
            raise AssertionError("no grid found in the picture (dots at an even raster)")
        return g

    @property
    def overlays(self):
        """rectangles of cards floating over the grid (they hide the trace behind them)"""
        return self._get("overlays", lambda: find_overlays(self.rgb, self.frame))

    @property
    def sections(self):
        """bottom panels: {'1': (x0, x1), '2': ..., 'M': ..., 'H': ..., 'T': ...} in order of position"""
        def f():
            secs = [s for s in find_sections(self.rgb) if s[1] <= 668]
            return dict(zip(CH_ORDER, secs))
        return self._get("sections", f)

    @property
    def colors(self):
        """channel colours from the badges: {'1': rgb, '2': rgb, 'M': rgb or None, 'T': rgb}"""
        def f():
            out = {}
            for k, (a, b) in self.sections.items():
                if k in ("1", "2", "M", "T"):
                    out[k] = _badge_color(self.rgb, a, b)
            return out
        return self._get("colors", f)

    @property
    def markers(self):
        def f():
            cc = {int(k): v for k, v in self.colors.items() if k in ("1", "2") and v}
            return find_markers(self.rgb, self.frame, self.colors.get("T") or (248, 136, 56), cc)
        return self._get("markers", f)

    def trace(self, ch, thr=0.6):
        key = ("trace", ch, thr)
        return self._get(key, lambda: extract_trace(self.rgb, self.frame, self.colors[str(ch)], self.overlays, thr))

    def stats(self, ch, seg=None, pitch=None):
        """pitch=(px per division x, y): when the dots of the grid are hidden (a stored record under a notice) the 16 x 8 raster of the frame is assumed"""
        t = self.trace(ch)
        z = self.markers.get(f"zero{ch}")
        if z is None:
            return None
        px, py = pitch or (self.grid.px_x, self.grid.px_y)
        return trace_stats(t, z, px, py, seg)

    @property
    def cards(self):
        return self._get("cards", lambda: find_cards(self.rgb))

    def section_lines(self, key):
        """text lines of one bottom panel: the big value first (digits and units only), then what stands to the right of it, line by line (see textread)"""
        def f():
            a, b = self.sections[key]
            x0 = a + {"1": 30, "2": 30, "H": 30, "T": 50}.get(key, 4)         # the trigger panel has the slope icon in front of the value
            reg = self.rgb[444:477, x0:b - 4]
            first = tr.read_lines(reg, first_charset=tr.VALUE_CHARS, max_lines=1, max_gap=7)
            out = list(first)
            rest = reg.copy()
            if first:
                # take exactly the pixels of the big value out (not its neighbours): what is left is the small text stacked beside it
                rest[first[0].footprint] = np.array(first[0].bg, np.uint8)
            for (xa, ya, xb, yb) in tr.split_blocks(rest, gap=14, columns_first=True):
                seg = rest[max(0, ya - 3):yb + 3, max(0, xa - 3):xb + 3]
                if (yb - ya) >= 5 and (xb - xa) >= 5:
                    out.append(tr.read_text(seg))
            return out
        return self._get(("lines", key), f)

    def trigger_slope(self):
        """'rising' or 'falling' from the little step icon of the trigger panel: its filled triangle stands on its base (rising) or hangs from it (falling)"""
        a, b = self.sections["T"]
        reg = self.rgb[444:477, a + 30:a + 50].astype(int)
        m = (np.abs(reg - BG).sum(-1) > 150) & (reg.max(-1) > 150)
        widths = []
        for row in m:
            best = run = 0
            for v in row:
                run = run + 1 if v else 0
                best = max(best, run)
            widths.append(best)
        ymax = int(np.argmax(widths))
        up = sum(1 for k in range(ymax - 1, -1, -1) if 0 < widths[k] < widths[k + 1])
        down = sum(1 for k in range(ymax + 1, len(widths)) if 0 < widths[k] < widths[k - 1])
        return "rising" if up > down else "falling" if down > up else None

    def collisions(self, limit=3):
        """bottom panels whose big value runs into the small text beside it: [(panel, text, touching pixels)]"""
        out = []
        for k in self.sections:
            if k in ("1", "2", "H", "T"):
                ls = self.section_lines(k)
                if ls and ls[0].touching > limit:
                    out.append((k, ls[0].text, ls[0].touching))
        return out

    def qty(self, key, unit):
        """the first quantity with this base unit (V, s, S/s, Hz ...) among the text of a bottom panel; None when there is none"""
        return next((q for q in quantities_in(self.section_lines(key)) if q.unit == unit), None)

    def top_lines(self):
        return self._get("top", lambda: [b for b in read_top(self.rgb)])

    def region(self, x0, y0, x1, y1):
        return self.rgb[y0:y1, x0:x1]

    def save(self, path):
        from PIL import Image
        Image.fromarray(self.rgb).save(path)


def quantities_in(lines):
    """all plain quantities among the text of some lines: the first token or two of each line"""
    out = []
    for r in lines:
        t = tr.norm(r.text)
        m = re.match(r"^([+\-−]?\d+(?:\.\d+)?\s*[pnuµµmkKMG]?(?:Hz|V|s|A|W|%|dB|Sa/s|S/s)?)", t)
        if m:
            q = parse_quantity(m.group(1))
            if q:
                out.append(q)
    return out


# menus

@dataclass
class Tile:
    col: int                          # 0 = the column beside the keys (rightmost)
    row: int
    label: str
    value: str
    reads: list
    box: tuple
    clipped: bool = False
    tag_gap: int | None = None        # pixels between the label and the F tag in the same tile (first column only)

    @property
    def legible(self):
        return all(r.coverage >= 0.8 for r in self.reads)


def _tile_here(rgb, x0, y0):
    """is there a menu tile at this place: its panel colour (a dark colour that is not the page background) covers most of it"""
    reg = rgb[y0 + 2:y0 + 82, x0 + 2:x0 + 128].reshape(-1, 3)
    keys = reg[:, 0].astype(np.int32) * 65536 + reg[:, 1].astype(np.int32) * 256 + reg[:, 2]
    vals, counts = np.unique(keys, return_counts=True)
    k = int(vals[counts.argmax()])
    c = (k >> 16, (k >> 8) & 255, k & 255)
    return counts.max() > 0.5 * len(keys) and abs(np.array(c) - BG).sum() > 12 and max(c) < 70


def _read_tile(job):
    """label (with the F tag that may share its rows in the first column) and value of one tile"""
    col, row, reg = job
    top, bottom = reg[:34], reg[30:]
    tops = tr.read_lines(top, allowed=("xs", "s", "sb", "m"), max_lines=2, max_gap=14)
    tag = next((r for r in tops if len(tr.norm(r.text)) <= 3 and tr.norm(r.text).startswith("F") and col == 0), None)
    labs = [r for r in tops if r is not tag and r.text.strip()]
    lab = labs[0] if labs else (tops[0] if tops else tr.read_text(top))
    val = tr.read_lines(bottom, allowed=("xs", "s", "sb", "l", "m", "xl", "xxl"), max_lines=1, max_gap=14)
    return col, row, lab, val, reg.shape[1], tag


_POOL = None


def _pool():
    global _POOL
    if _POOL is None:
        import multiprocessing as mp
        from concurrent.futures import ProcessPoolExecutor
        _POOL = ProcessPoolExecutor(max_workers=min(8, mp.cpu_count()), mp_context=mp.get_context("fork"))
    return _POOL


def read_menu(rgb, columns=4):
    """the soft-key menu: tiles of 130 x 84 pixels in rows of five, columns from the right edge (the column with the F tags) to the left;
    a tile is one small label over a larger value. Empty slots (no ink) are left out; a column is there when its tiles are. The tiles are read in parallel."""
    jobs = []
    for col in range(columns):
        x0 = 668 - 134 * col
        if not any(_tile_here(rgb, x0, 34 + 88 * r) for r in range(5)):
            break
        for row in range(5):
            y0 = 34 + 88 * row
            if _tile_here(rgb, x0, y0):
                jobs.append((col, row, rgb[y0 + 3:y0 + 82, x0 + 6:x0 + 126].copy()))
    tiles = []
    for col, row, lab, val, width, tag in _pool().map(_read_tile, jobs):
        reads = [lab] + list(val)
        if not lab.text.strip() and not val:
            continue
        x0, y0 = 668 - 134 * col, 34 + 88 * row
        t = Tile(col, row, tr.norm(lab.text), tr.norm(" ".join(r.text for r in val)), reads, (x0, y0, x0 + 130, y0 + 84))
        t.clipped = any(r.ink and r.bbox[2] >= width - 1 for r in reads)          # ink up to the right edge of the tile: text that does not fit
        t.tag_gap = (tag.box[0] - lab.box[2]) if tag is not None and tag.chars and lab.chars else None      # free pixels between the label and the F tag of the row
        tiles.append(t)
    return tiles
