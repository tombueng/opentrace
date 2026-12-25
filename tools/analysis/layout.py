"""Auto layout of the screen: vertical channel layout, annotation placement, window placement.

Prototype of the algorithms described in docs/ui/auto_mode.md.  The core is integer only (no floats, no
division in the inner loops except by powers of two) so that it can be ported to the ARM926 (no FPU) one to one.

Three parts, one shared data structure (the occupancy grid of 8 x 8 pixel blocks, one Python int per row,
in C three ``uint32`` per row):

``plan_layout``         where do CH1 / CH2 go vertically (position in ADC counts, V/div index, 60..80 % fill)
``place_annotations``   where do measurement labels, dimension arrows and decoder bubbles go
``WindowPlacer``        where do the pop-up windows (histogram, spectrum, peak table, trend, toast) go

Geometry: waveform area 640 x 400 px = 16 x 8 divisions, 25 counts per division, 2 px per count, zero count at
row 200.  Blocks: 80 x 50.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

GRID_W, GRID_H = 640, 400
BLOCK = 8
PX_PER_COUNT = 2
COUNTS_PER_DIV = 25
DIVS = 8
HALF_COUNTS = GRID_H // PX_PER_COUNT // 2           # 100 counts above / below the centre line
VDIV_MV = (2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000)     # range index 0..10, at the input
FILL_LO, FILL_HI = 60, 80                           # target fill of a strip in percent of its height
FLAT_PP = 6                                         # counts: below this a channel is "flat" (DC or noise only)
Y_ZERO = GRID_H // 2


# (a) vertical layout
@dataclass
class ChannelStats:
    """What the layout needs to know about one channel (all in screen counts of the CURRENT setting)."""
    enabled: bool = True
    low: int = 0               # robust low / high level (0.5 % / 99.5 % quantile of the record)
    high: int = 0
    noise: int = 0             # median |x[i] - x[i-1]|
    range_idx: int = 5         # current V/div index into VDIV_MV
    position: int = 0          # current position in counts (the raw records already contain it)

    @property
    def pp(self):
        return self.high - self.low

    @property
    def mid(self):
        return (self.high + self.low) // 2


def stats_from_record(x, range_idx=5, position=0, enabled=True):
    """Integer statistics of one record from a 256-bin histogram (the C version: 4064 increments + 2 scans)."""
    xi = np.asarray(x).astype(np.int32) + 128
    n = len(xi)
    h = np.bincount(xi, minlength=256)
    c = np.cumsum(h)
    k = n // 200
    low = int(np.searchsorted(c, k, side="right")) - 128
    high = int(np.searchsorted(c, n - k, side="left")) - 128
    d = np.abs(np.diff(xi))
    hd = np.bincount(d, minlength=256)
    noise = int(np.searchsorted(np.cumsum(hd) * 2, len(d), side="left"))
    return ChannelStats(enabled, low, high, noise, range_idx, position)


@dataclass
class Caps:
    """What the device can do.  Currently both are False: the analog stage is not written."""
    range: bool = True
    position: bool = True
    pos_limit: int = 100          # |position| limit in counts (the real limit depends on the range [?])


@dataclass
class ChannelPlan:
    ch: int
    enabled: bool
    range_idx: int
    position: int
    center: int = 0               # where the signal middle ends up (screen counts, + = up)
    low: int = 0                  # expected low / high level on the screen
    high: int = 0
    fill_pct: int = 0             # peak-to-peak in percent of the strip height
    range_changed: bool = False
    position_changed: bool = False
    clipped: bool = False         # does not fit even at the largest range
    flat: bool = False            # DC / noise only: range is left alone
    clamped: bool = False         # position limit reached, signal not centred
    notes: list = field(default_factory=list)


@dataclass
class LayoutPlan:
    mode: str                     # 'none', 'single', 'bands', 'stack', 'overlay', 'fixed'
    ch1: ChannelPlan
    ch2: ChannelPlan
    overlap: int = 0              # counts of overlap between the two traces (0 = separated)
    notes: list = field(default_factory=list)

    def channels(self):
        return (self.ch1, self.ch2)


def rescale(v, old_idx, new_idx):
    """v counts at range old_idx expressed in counts at range new_idx (integer, round half away from zero)."""
    num = v * VDIV_MV[old_idx]
    den = VDIV_MV[new_idx]
    return (2 * num + den) // (2 * den) if num >= 0 else -((-2 * num + den) // (2 * den))


def pick_range(pp, cur_idx, strip, lo_pct=FILL_LO, hi_pct=FILL_HI, ref=None, lim=None):
    """Best range index for a peak-to-peak of ``pp`` counts (at ``cur_idx``) in a strip of ``strip`` counts.

    Score = distance of the fill (percent) from the window lo..hi, candidates up to 95 % fill; ties go to the
    larger range (less zoom).  ``ref`` = middle of the signal relative to the position-0 line (counts at
    ``cur_idx``), ``lim`` = position limit: a range at which the middle could not be centred any more is skipped.
    Returns (idx, fill_pct, clipped)."""
    best = None
    for idx in range(len(VDIV_MV)):
        if ref is not None and lim is not None and abs(rescale(ref, cur_idx, idx)) > lim and idx != cur_idx:
            continue
        pp_new = rescale(pp, cur_idx, idx)
        fill = pp_new * 100 // strip
        if fill > 95 and idx < len(VDIV_MV) - 1:
            continue
        d = lo_pct - fill if fill < lo_pct else (fill - hi_pct if fill > hi_pct else 0)
        key = (d, -idx)
        if best is None or key < best[0]:
            best = (key, idx, fill)
    _, idx, fill = best
    return idx, fill, fill > 100


def _chan_plan(ch, st, center, strip, caps, force_idx, fill=(FILL_LO, FILL_HI)):
    cp = ChannelPlan(ch, st.enabled, st.range_idx, st.position)
    if not st.enabled:
        return cp
    pp = st.pp
    cp.flat = pp < FLAT_PP
    idx = st.range_idx
    if force_idx is not None:
        idx = force_idx
    elif caps.range and not cp.flat:
        idx, _, _ = pick_range(pp, st.range_idx, strip, *fill, ref=st.mid - st.position,
                               lim=caps.pos_limit if caps.position else None)
    cp.range_idx = idx
    cp.range_changed = idx != st.range_idx
    pp_new = rescale(pp, st.range_idx, idx)
    cp.fill_pct = pp_new * 100 // strip
    cp.clipped = pp_new > 2 * HALF_COUNTS
    ref_old = st.mid - st.position                 # middle of the signal relative to the position-0 line
    ref_new = rescale(ref_old, st.range_idx, idx)
    pos = center - ref_new
    if caps.position:
        lim = caps.pos_limit
        if pos > lim or pos < -lim:
            cp.clamped = True
            pos = max(-lim, min(lim, pos))
            cp.notes.append("position limit reached")
    else:
        pos = st.position
    cp.position = pos
    cp.position_changed = pos != st.position
    cp.center = pos + ref_new
    cp.low = cp.center - pp_new // 2
    cp.high = cp.low + pp_new
    return cp


def plan_layout(ch1, ch2, caps=None, mode="auto", force_range=(None, None), fill=(FILL_LO, FILL_HI)):
    """Vertical layout of the two channels.

    ``ch1`` / ``ch2``: :class:`ChannelStats`.  ``mode``: 'auto' (bands if both fit, else stack), 'overlay'
    (both centred, one common range).  Returns a :class:`LayoutPlan`.

    Rules
    * one channel: strip = whole screen (200 counts), centred, fill 60..80 %;
    * two channels, range selectable: CH1 in the upper band (centre +50), CH2 in the lower band (centre -50),
      each band 100 counts (4 div), fill 60..80 % of the band, so the traces never overlap;
    * two channels, range fixed: bands only if both peak-to-peak values are <= 90 counts, else 'stack': CH1
      pinned to the top, CH2 to the bottom, the overlap is reported;
    ``fill`` = (lo, hi) percent of the strip; decoded buses use (45, 65) to leave room for the bubbles.
    * nothing selectable (today): 'fixed', only the overlap of the current traces is reported.
    """
    caps = caps or Caps()
    plan_notes = []
    en = [s for s in (ch1, ch2) if s.enabled]
    if not en:
        return LayoutPlan("none", ChannelPlan(1, False, ch1.range_idx, ch1.position),
                          ChannelPlan(2, False, ch2.range_idx, ch2.position))
    if not caps.position:
        a = _chan_plan(1, ch1, 0, 2 * HALF_COUNTS, caps, force_range[0] if caps.range else ch1.range_idx, fill=fill)
        b = _chan_plan(2, ch2, 0, 2 * HALF_COUNTS, caps, force_range[1] if caps.range else ch2.range_idx, fill=fill)
        a.position, b.position = ch1.position, ch2.position
        a.center, b.center = ch1.mid, ch2.mid
        a.low, a.high, b.low, b.high = ch1.low, ch1.high, ch2.low, ch2.high
        ov = _overlap(a, b)
        plan_notes.append("position not settable: layout cannot be applied")
        return LayoutPlan("fixed", a, b, ov, plan_notes)
    if len(en) == 1:
        c1 = _chan_plan(1, ch1, 0, 2 * HALF_COUNTS, caps, force_range[0], fill=fill)
        c2 = _chan_plan(2, ch2, 0, 2 * HALF_COUNTS, caps, force_range[1], fill=fill)
        return LayoutPlan("single", c1, c2, 0)
    if mode == "overlay":
        # one common range from the larger peak-to-peak, both centred
        m = max(ch1, ch2, key=lambda s: rescale(s.pp, s.range_idx, 0))
        idx, _, _ = pick_range(m.pp, m.range_idx, 2 * HALF_COUNTS)
        if force_range[0] is not None:
            idx = force_range[0]
        if not caps.range:
            idx = None
        c1 = _chan_plan(1, ch1, 0, 2 * HALF_COUNTS, caps, idx if idx is not None else ch1.range_idx, fill=fill)
        c2 = _chan_plan(2, ch2, 0, 2 * HALF_COUNTS, caps, idx if idx is not None else ch2.range_idx, fill=fill)
        return LayoutPlan("overlay", c1, c2, min(c1.high, c2.high) - max(c1.low, c2.low) if True else 0,
                          ["overlaid on purpose"])
    band = HALF_COUNTS
    if caps.range or (ch1.pp <= 90 and ch2.pp <= 90):
        c1 = _chan_plan(1, ch1, band // 2, band, caps, force_range[0] if caps.range else ch1.range_idx, fill=fill)
        c2 = _chan_plan(2, ch2, -band // 2, band, caps, force_range[1] if caps.range else ch2.range_idx, fill=fill)
        if not caps.range:
            c1.fill_pct, c2.fill_pct = ch1.pp * 100 // band, ch2.pp * 100 // band
        return LayoutPlan("bands", c1, c2, _overlap(c1, c2), plan_notes)
    # stack: pinned to top and bottom, minimal overlap
    c1 = _chan_plan(1, ch1, 0, 2 * HALF_COUNTS, caps, ch1.range_idx, fill=fill)
    c2 = _chan_plan(2, ch2, 0, 2 * HALF_COUNTS, caps, ch2.range_idx, fill=fill)
    top = HALF_COUNTS - 5
    ctr1 = max(-top, min(top, top - ch1.pp // 2))
    ctr2 = -max(-top, min(top, top - ch2.pp // 2))
    c1 = _chan_plan(1, ch1, ctr1, 2 * HALF_COUNTS, caps, ch1.range_idx, fill=fill)
    c2 = _chan_plan(2, ch2, ctr2, 2 * HALF_COUNTS, caps, ch2.range_idx, fill=fill)
    plan_notes.append("amplitudes too large for separate bands at this range: stacked with overlap")
    return LayoutPlan("stack", c1, c2, _overlap(c1, c2), plan_notes)


def _overlap(a, b):
    if not (a.enabled and b.enabled):
        return 0
    return max(0, min(a.high, b.high) - max(a.low, b.low))


class LayoutPlanner:
    """Plan with hysteresis, so that the layout does not hunt between records.

    * a range change needs ``debounce`` identical proposals in a row (immediately if the signal is clipped);
      while the current range gives a fill of 30..95 % it is kept;
    * a position change smaller than ``pos_tol`` counts is ignored."""

    def __init__(self, caps=None, mode="auto", debounce=3, pos_tol=6, keep_lo=30, keep_hi=95):
        self.caps, self.mode = caps or Caps(), mode
        self.debounce, self.pos_tol, self.keep_lo, self.keep_hi = debounce, pos_tol, keep_lo, keep_hi
        self.votes = [None, None]
        self.count = [0, 0]

    def update(self, s1, s2):
        plan = plan_layout(s1, s2, self.caps, self.mode)
        force = [None, None]
        for k, (st, cp) in enumerate(zip((s1, s2), plan.channels())):
            if not st.enabled or cp.flat or not cp.range_changed:
                self.votes[k], self.count[k] = None, 0
                continue
            strip = 2 * HALF_COUNTS if plan.mode == "single" else HALF_COUNTS
            fill_now = st.pp * 100 // strip
            if fill_now > 100:
                continue                                    # clipped: change at once
            if self.keep_lo <= fill_now <= self.keep_hi:
                force[k] = st.range_idx
                self.votes[k], self.count[k] = None, 0
                continue
            if self.votes[k] == cp.range_idx:
                self.count[k] += 1
            else:
                self.votes[k], self.count[k] = cp.range_idx, 1
            if self.count[k] < self.debounce:
                force[k] = st.range_idx
        if force != [None, None]:
            plan = plan_layout(s1, s2, self.caps, self.mode, tuple(force))
        for st, cp in zip((s1, s2), plan.channels()):
            if st.enabled and not cp.range_changed and abs(cp.position - st.position) <= self.pos_tol:
                cp.center += st.position - cp.position
                cp.low += st.position - cp.position
                cp.high += st.position - cp.position
                cp.position = st.position
                cp.position_changed = False
        return plan


# trace pixels
def trace_spans(x, start=432, length=3200, w=GRID_W, h=GRID_H):
    """Per pixel column the (lowest, highest) pixel row of the trace; the previous sample is included so steep
    edges and slopes are closed.  ``x``: int8 record, samples start..start+length are shown on ``w`` columns.
    Returns two int16 arrays (lo, hi)."""
    x = np.asarray(x)
    ys = np.clip(Y_ZERO - PX_PER_COUNT * x.astype(np.int32), 0, h - 1)
    lo = np.empty(w, np.int16)
    hi = np.empty(w, np.int16)
    last = int(ys[max(0, start - 1)])
    for c in range(w):
        a = start + c * length // w
        b = max(a + 1, start + (c + 1) * length // w)
        seg = ys[a:b]
        lo[c] = min(int(seg.min()), last)
        hi[c] = max(int(seg.max()), last)
        last = int(seg[-1])
    return lo, hi


# occupancy grid and operation counting
@dataclass
class Canvas:
    """Placement area in pixels.  ``margins`` = free pixels (multiples of 8) outside the grid where labels may
    sit (left, top, right, bottom); coordinates of labels are relative to the grid origin, margins negative."""
    w: int = GRID_W
    h: int = GRID_H
    margins: tuple = (0, 0, 0, 0)

    @property
    def ncols(self):
        return (self.margins[0] + self.w + self.margins[2]) // BLOCK

    @property
    def nrows(self):
        return (self.margins[1] + self.h + self.margins[3]) // BLOCK

    @property
    def c0(self):
        return self.margins[0] // BLOCK

    @property
    def r0(self):
        return self.margins[1] // BLOCK


class Ops:
    """Counts the elementary operations of one placement run."""

    def __init__(self):
        self.col = 0        # pixel columns read while building the occupancy
        self.mark = 0       # single-bit marks
        self.row = 0        # row-wide bit operations (AND / shift / test)
        self.near = 0       # nearest-set-bit queries
        self.ann = 0        # annotations / variants handled (bookkeeping)
        self.sat = 0        # integral image cells

    def cycles(self, words=3):
        # [estimate] ARM926: ~3 cycles per word operation, 10 per CLZ query incl. masks, 6 per column, 4 per mark
        return self.col * 6 + self.mark * 4 + self.row * words * 3 + self.near * (words * 4 + 8) \
            + self.ann * 150 + self.sat * 5

    def ms(self, mhz=200, words=3, cache_factor=2.0):
        return self.cycles(words) * cache_factor / (mhz * 1000.0)

    def total(self):
        return self.col + self.mark + self.row + self.near + self.ann + self.sat

    def __repr__(self):
        return (f"Ops(col={self.col}, mark={self.mark}, row={self.row}, near={self.near}, ann={self.ann}, "
                f"sat={self.sat}, ~{self.ms():.2f} ms)")


def _norm_traces(trace_pixels):
    if isinstance(trace_pixels, np.ndarray):
        a = trace_pixels
        if a.ndim == 2:
            a = a[None]
        return [(a[k, :, 0], a[k, :, 1]) for k in range(a.shape[0])]
    if trace_pixels and isinstance(trace_pixels[0], np.ndarray) and trace_pixels[0].ndim == 1:
        return [tuple(trace_pixels)]
    return [tuple(t) for t in trace_pixels]


def build_occupancy(trace_pixels, canvas=None, reserved=(), margin=3, ops=None):
    """Occupancy rows (bit c of rows[r] = block (c, r) holds trace) from per-column spans.

    ``trace_pixels``: list of (lo, hi) arrays of ``canvas.w`` entries; ``lo > hi`` or ``lo < 0`` = empty column.
    ``reserved``: pixel rectangles (x, y, w, h) that must stay free (markers, fixed widgets)."""
    canvas = canvas or Canvas()
    ops = ops or Ops()
    nb = canvas.w // BLOCK
    rows = [0] * canvas.nrows
    for lo, hi in _norm_traces(trace_pixels):
        lo = np.asarray(lo, np.int32).copy()
        hi = np.asarray(hi, np.int32).copy()
        empty = (lo < 0) | (hi < lo)
        lo[empty] = 10 ** 6
        hi[empty] = -10 ** 6
        blo = lo[:nb * BLOCK].reshape(nb, BLOCK).min(axis=1)
        bhi = hi[:nb * BLOCK].reshape(nb, BLOCK).max(axis=1)
        ops.col += 2 * canvas.w
        for b in range(nb):
            if blo[b] > bhi[b]:
                continue
            r0 = max(0, (int(blo[b]) - margin) // BLOCK)
            r1 = min(canvas.h // BLOCK - 1, (int(bhi[b]) + margin) // BLOCK)
            bit = 1 << (b + canvas.c0)
            for r in range(r0, r1 + 1):
                rows[r + canvas.r0] |= bit
            ops.mark += r1 - r0 + 1
    for (x, y, w, h) in reserved:
        mark_rect(rows, canvas, x, y, w, h, ops)
    return rows


def mark_rect(rows, canvas, x, y, w, h, ops=None):
    """Mark the pixel rectangle (grid coordinates) as occupied."""
    c0 = (x + canvas.margins[0]) // BLOCK
    c1 = (x + canvas.margins[0] + w - 1) // BLOCK
    r0 = (y + canvas.margins[1]) // BLOCK
    r1 = (y + canvas.margins[1] + h - 1) // BLOCK
    c0, r0 = max(0, c0), max(0, r0)
    c1, r1 = min(canvas.ncols - 1, c1), min(canvas.nrows - 1, r1)
    if c1 < c0 or r1 < r0:
        return
    m = ((1 << (c1 - c0 + 1)) - 1) << c0
    for r in range(r0, r1 + 1):
        rows[r] |= m
    if ops:
        ops.row += r1 - r0 + 1


def free_rows(occ, canvas):
    full = (1 << canvas.ncols) - 1
    return [full & ~o for o in occ]


def _runs(free, wb, ops):
    """run[r] bit c = blocks c .. c+wb-1 of row r are all free (doubling, log2(wb) steps)."""
    run = list(free)
    cov = 1
    while cov < wb:
        step = min(cov, wb - cov)
        run = [a & (a >> step) for a in run]
        ops.row += len(run)
        cov += step
    return run


def fit_masks(free, wb, hb, ops):
    """fit[r] bit c = a rectangle of wb x hb blocks with its top-left block at (c, r) is completely free."""
    run = _runs(free, wb, ops)
    cov = 1
    fit = run
    while cov < hb:
        step = min(cov, hb - cov)
        fit = [fit[r] & (fit[r + step] if r + step < len(fit) else 0) for r in range(len(fit))]
        ops.row += len(fit)
        cov += step
    return fit


def _nearest_bit(m, c):
    """Set bit of m closest to c (ties: the lower one), or -1."""
    lo = m & ((1 << (c + 1)) - 1) if c >= 0 else 0
    hi = (m >> c) << c if c >= 0 else m
    cl = lo.bit_length() - 1 if lo else -1
    ch = (hi & -hi).bit_length() - 1 if hi else -1
    if cl < 0:
        return ch
    if ch < 0:
        return cl
    return cl if c - cl <= ch - c else ch


def best_fits(fit, pref, wts, rows_rng, cols_rng, ops, keep=6):
    """Candidate positions sorted by integer cost.  pref = (pc, pr); wts = (wx, w_up, w_down)."""
    pc, pr = pref
    wx, wu, wd = wts
    cmask = ((1 << (cols_rng[1] + 1)) - 1) & ~((1 << cols_rng[0]) - 1)
    out = []
    for r in range(max(0, rows_rng[0]), min(len(fit) - 1, rows_rng[1]) + 1):
        m = fit[r] & cmask
        ops.row += 1
        if not m:
            continue
        ops.near += 1
        c = _nearest_bit(m, pc)
        dr = r - pr
        cost = wx * abs(c - pc) + (wu * -dr if dr < 0 else wd * dr)
        out.append((cost, c, r))
    out.sort()
    return out[:keep]


# (c) annotation placement
@dataclass
class Ann:
    """One thing to put on the screen.  Pixel coordinates are grid coordinates (0..639, 0..399)."""
    key: str                      # stable id between frames ("freq", "hi", "pw", "b:3" ...)
    kind: str                     # 'label', 'dim', 'vdim', 'bubble', 'hline', 'vline'
    prio: int                     # 0..100
    texts: list = field(default_factory=list)       # variants, longest first
    ax: int = 0                   # anchor
    ay: int = 0
    x0: int = 0                   # dim / bubble / vline span
    x1: int = 0
    y0: int = 0                   # vdim span (y0 < y1), hline y
    y1: int = 0
    ch: int = 1
    group: str = ""
    align: str = "N"              # label: side of the anchor: N S E W NE NW SE SW
    side: str = "both"            # dim: 'above', 'below' or 'both'
    pref_col: int | None = None   # vdim: preferred pixel column
    leader: bool = True           # label: draw a connector to the anchor


@dataclass
class Placed:
    ann: Ann
    text: str = ""
    variant: int = 0
    x: int = 0                    # rectangle in grid pixels
    y: int = 0
    w: int = 0
    h: int = 0
    leader: tuple | None = None   # ((x, y), (x, y)) from the label to the anchor
    orient: str = ""              # dim: 'above' (text above the arrow) or 'below'; vdim: 'right' / 'left'
    arrow: tuple | None = None    # dim: (x0, x1, y); vdim: (x, y0, y1)
    held: bool = False
    cells: tuple = (0, 0, 0, 0)   # block rectangle c, r, wb, hb (internal, canvas block coordinates)


@dataclass
class PlaceResult:
    placed: list
    dropped: list                 # keys that found no room
    ops: Ops
    label_rows: list              # occupancy of the placed labels (for the window placer)
    trace_rows: list


class PlaceState:
    """Memory between frames: previous rectangles, appear / upgrade counters (hysteresis)."""

    def __init__(self, appear=2, upgrade=3, stick=10, hold_miss=1):
        self.prev = {}            # key -> (c, r, wb, hb, variant, orient)
        self.seen = {}            # key -> consecutive frames in which the item could be placed
        self.up = {}              # key -> consecutive frames in which a longer variant would have fit
        self.miss = {}            # key -> consecutive frames without a place
        self.prev_trace = None
        self.appear, self.upgrade, self.stick, self.hold_miss = appear, upgrade, stick, hold_miss
        self.frame = 0


def default_measure(s):
    return 6 * len(s)


PAD = 2
MAX_LEADER = 14                    # blocks (Manhattan) between the wish and the place of a label


def _leader(rect, anchor):
    x, y, w, h = rect
    ax, ay = anchor
    px = min(max(ax, x), x + w)
    py = min(max(ay, y), y + h)
    if abs(ax - px) <= 3 and abs(ay - py) <= 3:
        return None
    return ((px, py), (ax, ay))


def _leader_cells(rect, anchor, canvas):
    """Block cells along the leader (DDA at block level, at most 24 steps)."""
    (x0, y0), (x1, y1) = _leader(rect, anchor) or ((0, 0), (0, 0))
    if (x0, y0) == (0, 0) and (x1, y1) == (0, 0):
        return []
    c0, r0 = (x0 + canvas.margins[0]) // BLOCK, (y0 + canvas.margins[1]) // BLOCK
    c1, r1 = (x1 + canvas.margins[0]) // BLOCK, (y1 + canvas.margins[1]) // BLOCK
    n = max(abs(c1 - c0), abs(r1 - r0), 1)
    cells = []
    for i in range(1, n):
        cells.append((c0 + (c1 - c0) * i // n, r0 + (r1 - r0) * i // n))
    return cells[:24]


def _blk(v, margin):
    return (v + margin) // BLOCK


def place_annotations(trace_pixels, annotations, canvas=None, state=None, measure=None, text_h=10,
                      reserved=(), ops=None, occupancy=None):
    """Find places for the annotations.

    Returns a :class:`PlaceResult`.  Rules: highest priority first; a label is put where no trace and no
    earlier label is (blocks of 8 x 8 px, nearest free place to the preferred spot); long text variants are
    tried first, then shorter ones; if nothing fits the annotation is dropped; ``state`` keeps the places
    between frames (an item stays where it is as long as the place stays free)."""
    canvas = canvas or Canvas()
    measure = measure or default_measure
    ops = ops or Ops()
    st = state
    if occupancy is None:
        trace_rows = build_occupancy(trace_pixels, canvas, reserved, ops=ops)
    else:
        trace_rows = list(occupancy)
    occ = list(trace_rows)
    if st is not None and st.prev_trace is not None and len(st.prev_trace) == len(occ):
        occ = [a | b for a, b in zip(occ, st.prev_trace)]              # one frame of memory against flicker
        ops.row += len(occ)
    lab = [0] * canvas.nrows
    free = free_rows([a | b for a, b in zip(occ, lab)], canvas)
    placed, dropped = [], []
    mx, my = canvas.margins[0], canvas.margins[1]
    nc, nr = canvas.ncols, canvas.nrows

    # items: groups of bubbles are one item
    items = []
    groups = {}
    for a in annotations:
        if a.kind == "bubble" and a.group:
            groups.setdefault(a.group, []).append(a)
        else:
            items.append((a.prio, a.key, [a]))
    for g, lst in groups.items():
        items.append((max(a.prio for a in lst), g, lst))
    items.sort(key=lambda t: (-t[0], t[1]))

    def commit(c, r, wb, hb):
        m = ((1 << wb) - 1) << c
        for rr in range(r, r + hb):
            lab[rr] |= m
            free[rr] &= ~m
        ops.row += hb

    def rect_free(c, r, wb, hb):
        if c < 0 or r < 0 or c + wb > nc or r + hb > nr:
            return False
        m = ((1 << wb) - 1) << c
        ops.row += hb
        return all((free[rr] & m) == m for rr in range(r, r + hb))

    for prio, ikey, lst in items:
        ops.ann += 1
        a0 = lst[0]
        if a0.kind in ("hline", "vline"):
            placed.append(Placed(a0, "", 0))
            continue
        if a0.kind == "bubble":
            _place_bubbles(lst, placed, dropped, canvas, free, trace_rows, measure, text_h, commit, rect_free, ops, st)
            continue
        got = _place_one(a0, canvas, free, measure, text_h, commit, rect_free, ops, st, lab)
        if got is None and a0.kind == "vdim":
            # no free column between the levels (a sine fills every column): plain label instead of an arrow
            fb = Ann(a0.key, "label", a0.prio, a0.texts[:1] + a0.texts[1:], ax=a0.pref_col or a0.ax,
                     ay=(a0.y0 + a0.y1) // 2, ch=a0.ch, align="E", leader=False)
            got = _place_one(fb, canvas, free, measure, text_h, commit, rect_free, ops, st, lab)
        if got is None:
            dropped.append(a0.key)
            if st is not None:
                st.seen[a0.key] = 0
                st.miss[a0.key] = st.miss.get(a0.key, 0) + 1
        else:
            placed.append(got)

    if st is not None:
        keys = {p.ann.key for p in placed}
        for p in placed:
            if p.ann.kind in ("hline", "vline"):
                continue
            st.seen[p.ann.key] = st.seen.get(p.ann.key, 0) + 1
            st.miss[p.ann.key] = 0
            st.prev[p.ann.key] = (*p.cells, p.variant, p.orient)
        for k in list(st.prev):
            if k not in keys and k not in {a.key for a in annotations}:
                st.prev.pop(k, None)
                st.seen.pop(k, None)
        # appear delay: an item is shown from its ``appear``-th consecutive placement on
        shown = []
        if st.frame == 0:                                   # first frame: show everything at once
            for p in placed:
                st.seen[p.ann.key] = st.appear
        for p in placed:
            if p.ann.kind in ("hline", "vline") or st.seen.get(p.ann.key, 0) >= st.appear:
                shown.append(p)
            else:
                dropped.append(p.ann.key)
        placed = shown
        st.prev_trace = trace_rows
        st.frame += 1
    return PlaceResult(placed, dropped, ops, lab, trace_rows)


def _size_label(a, text, measure, text_h):
    tw = measure(text)
    return tw, text_h, (tw + 2 * PAD, text_h + 2 * PAD)


def _align_pref(align, ac, ar, wb, hb):
    return {
        "N": (ac - wb // 2, ar - hb), "S": (ac - wb // 2, ar + 1),
        "E": (ac + 1, ar - hb // 2), "W": (ac - wb, ar - hb // 2),
        "NE": (ac, ar - hb), "NW": (ac - wb + 1, ar - hb),
        "SE": (ac, ar + 1), "SW": (ac - wb + 1, ar + 1),
    }[align]


def _place_one(a, canvas, free, measure, text_h, commit, rect_free, ops, st, lab):
    mx, my = canvas.margins[0], canvas.margins[1]
    nc, nr = canvas.ncols, canvas.nrows
    prev = st.prev.get(a.key) if st else None
    start_v = 0
    if prev is not None:
        # a longer variant than the previous one is tried only when it fit for ``upgrade`` frames in a row
        start_v = prev[4]
    nv = len(a.texts)
    order = list(range(nv))
    tried_up = False
    best_up_fit = False
    for v in order:
        ops.ann += 1
        text = a.texts[v]
        tw = measure(text)
        if a.kind == "label":
            wpx, hpx = tw + 2 * PAD, text_h + 2 * PAD
            wb, hb = (wpx + BLOCK - 1) // BLOCK, (hpx + BLOCK - 1) // BLOCK
            ac, ar = _blk(a.ax, mx), _blk(a.ay, my)
            pc, pr = _align_pref(a.align, ac, ar, wb, hb)
            cols = (0, nc - wb)
            wts = (1, 2, 2)
            orients = [""]
        elif a.kind == "dim":
            xa, xb = a.x0, a.x1
            cx = (xa + xb) // 2
            ci0, ci1 = (xa + 1 + mx + BLOCK - 1) // BLOCK, (xb + mx) // BLOCK - 1       # blocks inside the span
            tc0, tc1 = _blk(cx - tw // 2 - PAD, mx), _blk(cx + tw // 2 + PAD - 1, mx)
            c0b, c1b = (min(ci0, tc0), max(ci1, tc1)) if ci1 >= ci0 else (tc0, tc1)
            wb = c1b - c0b + 1
            hb = (text_h + 6 + BLOCK - 1) // BLOCK
            wpx, hpx = wb * BLOCK, hb * BLOCK
            ar = _blk(a.ay, my)
            pc = c0b
            cols = (c0b, c0b)
            orients = ["above", "below"] if a.side == "both" else [a.side]
        elif a.kind == "vdim":
            wpx, hpx = tw + 2 * PAD, text_h + 2 * PAD
            orients = ["right"]
            wb, hb = (wpx + BLOCK - 1) // BLOCK, (hpx + BLOCK - 1) // BLOCK
        else:
            return None

        # sticky: previous rectangle if still free and still close to the wish
        if prev is not None and v >= start_v - 0:
            pc_, pr_, pwb, phb, pv, por = prev
            if v == pv and pwb >= wb and phb >= hb:
                ok = rect_free(pc_, pr_, pwb, phb)
                if ok and a.kind == "dim":
                    ok = por in orients and (pc_ <= cols[0]) and (pc_ + pwb - 1 >= c1b) \
                        and abs((pr_ + (phb if por == "above" else -1)) - ar) <= 4
                if ok and a.kind == "label":
                    ok = abs(pc_ - pc) + abs(pr_ - pr) <= st.stick
                if ok and a.kind != "vdim":
                    return _make(a, v, text, canvas, pc_, pr_, pwb, phb, por, commit, ops, measure, text_h)
        if a.kind == "vdim":
            res = _place_vdim(a, text, wb, hb, canvas, free, ops, rect_free, commit, measure, text_h, v, st, prev)
            if res is not None:
                return res
            continue
        # upgrade rule: variants longer than the previous one count frames
        if prev is not None and v < start_v:
            tried_up = True
        # scan
        cands = []
        fit = fit_masks(free, wb, hb, ops)
        for o in orients:
            if a.kind == "dim":
                pr_ = ar - hb if o == "above" else ar + 1
                wts_ = (1, 1, 3) if o == "above" else (1, 3, 1)
                for cost, c, r in best_fits(fit, (pc, pr_), wts_, (0, nr - hb), cols, ops):
                    cands.append((cost, c, r, o))
            else:
                for cost, c, r in best_fits(fit, (pc, pr), wts, (0, nr - hb), cols, ops):
                    cands.append((cost, c, r, ""))
        cands.sort()
        if prev is not None and v < start_v and not cands:
            st.up[a.key] = 0
        for cost, c, r, o in cands:
            if a.kind == "label" and abs(c - pc) + abs(r - pr) > MAX_LEADER:
                continue                        # too far from what it labels: better no label than a lost one
            if a.kind == "label":
                cells = _leader_cells((c * BLOCK - mx, r * BLOCK - my, wb * BLOCK, hb * BLOCK), (a.ax, a.ay), canvas)
                if any(rr < nr and cc < nc and rr >= 0 and cc >= 0 and (rect_cell_lab(lab, cc, rr)) for cc, rr in cells):
                    continue
            if prev is not None and v < start_v:
                st.up[a.key] = st.up.get(a.key, 0) + 1
                if st.up[a.key] < st.upgrade:
                    best_up_fit = True
                    break                       # keep the shorter, previously placed variant for now
            return _make(a, v, text, canvas, c, r, wb, hb, o, commit, ops, measure, text_h)
        if best_up_fit:
            best_up_fit = False
            continue
    if prev is not None and tried_up and st is not None:
        st.up[a.key] = 0
    return None


def rect_cell_lab(lab, c, r):
    return (lab[r] >> c) & 1


def _make(a, v, text, canvas, c, r, wb, hb, orient, commit, ops, measure, text_h):
    mx, my = canvas.margins[0], canvas.margins[1]
    commit(c, r, wb, hb)
    x, y = c * BLOCK - mx, r * BLOCK - my
    w, h = wb * BLOCK, hb * BLOCK
    p = Placed(a, text, v, x, y, w, h, None, orient, None, False, (c, r, wb, hb))
    tw = measure(text)
    if a.kind == "label":
        p.w, p.h = tw + 2 * PAD, text_h + 2 * PAD
        p.leader = _leader((p.x, p.y, p.w, p.h), (a.ax, a.ay)) if a.leader else None
    elif a.kind == "dim":
        p.arrow = (a.x0, a.x1, y + h - 3 if orient == "above" else y + 3)
        # extension lines from the arrow to the measured points
        p.leader = ((a.x0, p.arrow[2]), (a.x0, a.ay))
    return p


def _place_vdim(a, text, wb, hb, canvas, free, ops, rect_free, commit, measure, text_h, v, st, prev):
    """Vertical dimension arrow between two levels with its text beside it."""
    mx, my = canvas.margins[0], canvas.margins[1]
    nc, nr = canvas.ncols, canvas.nrows
    r0, r1 = _blk(a.y0, my) + 1, _blk(a.y1, my) - 1          # interior rows (ends sit on the level lines)
    if r1 < r0:
        r1 = r0
    rm = max(0, min(nr - hb, (r0 + r1) // 2 - hb // 2))
    acc = (1 << nc) - 1
    for r in range(r0, r1 + 1):
        acc &= free[r]
    ops.row += r1 - r0 + 1
    fit = fit_masks(free, wb, hb, ops)
    ftxt = fit[rm]
    ops.row += 1
    right = acc & (ftxt >> 1)
    left = acc & (ftxt << wb)
    pc = _blk(a.pref_col if a.pref_col is not None else a.ax, mx)
    best = None
    for side, m in (("right", right), ("left", left)):
        m &= (1 << nc) - 1
        if m:
            ops.near += 1
            c = _nearest_bit(m, pc)
            cost = abs(c - pc)
            if best is None or cost < best[0]:
                best = (cost, c, side)
    if best is None:
        return None
    _, c, side = best
    tc = c + 1 if side == "right" else c - wb
    commit(c, r0, 1, r1 - r0 + 1)
    commit(tc, rm, wb, hb)
    ax = c * BLOCK - mx + BLOCK // 2
    tx = tc * BLOCK - mx
    p = Placed(a, text, v, tx, rm * BLOCK - my, measure(text) + 2 * PAD, text_h + 2 * PAD, None, side,
               (ax, a.y0, a.y1), False, (tc, rm, wb, hb))
    return p


def _place_bubbles(lst, placed, dropped, canvas, free, trace_rows, measure, text_h, commit, rect_free, ops, st):
    """All bubbles of one decoded bus on one common row, above the trace."""
    mx, my = canvas.margins[0], canvas.margins[1]
    nr = canvas.nrows
    hb = (text_h + 2 * PAD + BLOCK - 1) // BLOCK
    items = []
    for a in lst:
        c0 = (a.x0 + 1 + mx + BLOCK - 1) // BLOCK
        c1 = (a.x1 + mx) // BLOCK - 1
        wb = c1 - c0 + 1
        if wb < 1:
            dropped.append(a.key)
            continue
        wpx = (a.x1 - a.x0) - 2
        v = next((i for i, t in enumerate(a.texts) if measure(t) + 2 <= wpx), None)
        if v is None:
            dropped.append(a.key)
            continue
        items.append((a, c0, wb, v))
    if not items:
        return
    # preferred row: just above the highest trace pixel under the group
    top = min((r for r in range(nr) if any((trace_rows[r] >> c) & 1 for _, c0, wb, _ in items for c in range(c0, c0 + wb))),
              default=nr // 2)
    pref = max(0, top - hb)
    best = None
    for r in range(0, nr - hb + 1):
        nfit = 0
        for a, c0, wb, v in items:
            m = ((1 << wb) - 1) << c0
            ops.row += hb
            if all((free[rr] & m) == m for rr in range(r, r + hb)):
                nfit += 1
        key = (-nfit, (pref - r) * 3 if r < pref else (r - pref))
        if best is None or key < best[0]:
            best = (key, r)
    if best is None or -best[0][0] == 0:
        dropped.extend(a.key for a, *_ in items)
        return
    r = best[1]
    if st is not None:
        prow = st.prev.get("grp:" + lst[0].group)
        if prow is not None:
            rp = prow[1]
            n_prev = sum(1 for a, c0, wb, v in items
                         if all((free[rr] & (((1 << wb) - 1) << c0)) == (((1 << wb) - 1) << c0) for rr in range(rp, min(nr, rp + hb))))
            ops.row += len(items) * hb
            if rp + hb <= nr and n_prev >= -best[0][0]:
                r = rp
        st.prev["grp:" + lst[0].group] = (0, r, 0, 0, 0, "")
    for a, c0, wb, v in items:
        m = ((1 << wb) - 1) << c0
        if all((free[rr] & m) == m for rr in range(r, r + hb)):
            commit(c0, r, wb, hb)
            p = Placed(a, a.texts[v], v, a.x0 + 1, r * BLOCK - my, a.x1 - a.x0 - 2, hb * BLOCK - 2, None, "", None,
                       False, (c0, r, wb, hb))
            placed.append(p)
        else:
            dropped.append(a.key)


# windows (histogram, spectrum, peak table, trend, toast, cursor card)
W_TRACE, W_LABEL = 4, 24          # integer weight of an occupied block under a window


@dataclass
class Win:
    key: str
    w: int
    h: int
    prio: int = 50                          # 80 = window of the active function, 30 = info card
    min_w: int = 0                          # smaller size when there is no room (0 = cannot shrink)
    min_h: int = 0
    corners: tuple = ("NE", "NW", "SE", "SW")      # preference order
    anchor: tuple | None = None             # pixel (x, y) the window belongs to (cursor, measured spot)
    can_hide: bool = False


@dataclass
class WinPlace:
    key: str
    x: int
    y: int
    w: int
    h: int
    shrunk: bool = False
    hidden: bool = False
    cover: int = 0                          # blocks of trace under the window
    cover_labels: int = 0                   # blocks of annotations under the window
    cost: int = 0
    moved: bool = False


class _WState:
    def __init__(self):
        self.pos = None             # (c, r, wb, hb, shrunk)
        self.since = 0
        self.glide = None           # (from_xy, to_xy, frames_left, total)
        self.hidden = False


CORNER_PEN = 6
HIDE_PCT = 25                     # info cards are hidden when more than this percent of their blocks cover trace
MOVE_PEN = 10


class WindowPlacer:
    """Places fixed-size windows into the free areas (least trace covered), with hold time and hysteresis.

    ``update`` is called once per frame; it only does work when the content, the window set or a user event
    changed (otherwise ``skipped`` is True and the cached places are returned)."""

    def __init__(self, canvas=None, hold_ms=1500, hyst_pct=30, glide_frames=3, step=2):
        self.canvas = canvas or Canvas()
        self.hold_ms, self.hyst_pct, self.glide_frames, self.step = hold_ms, hyst_pct, glide_frames, step
        self.state = {}
        self.sig = None
        self.cache = {}
        self.skipped = False
        self.ops = Ops()
        self.last_event = -10 ** 9
        self.recheck_at = 0               # a hold time that runs out forces one re-evaluation

    def event(self, now_ms):
        """User turned a knob or pressed a key: hold times are void from now on."""
        self.last_event = now_ms
        self.sig = None

    def _sat(self, trace_rows, label_rows, ops):
        cv = self.canvas
        nc, nr = cv.ncols, cv.nrows
        sat = np.zeros((nr + 1, nc + 1), np.int32)
        cellw = np.zeros((nr, nc), np.int32)
        for r in range(nr):
            t, l = trace_rows[r], label_rows[r]
            for c in range(nc):
                cellw[r, c] = (W_LABEL if (l >> c) & 1 else (W_TRACE if (t >> c) & 1 else 0))
        ops.sat += nr * nc
        sat[1:, 1:] = cellw.cumsum(0).cumsum(1)
        return sat

    def _rect_cost(self, sat, c, r, wb, hb):
        return int(sat[r + hb, c + wb] - sat[r, c + wb] - sat[r + hb, c] + sat[r, c])

    def update(self, trace_rows, label_rows, windows, now_ms=0, event=False):
        cv = self.canvas
        ops = Ops()
        self.ops = ops
        if event:
            self.last_event = now_ms
        sig = (tuple(trace_rows), tuple(label_rows), tuple((w.key, w.w, w.h, w.anchor) for w in windows))
        gliding = any(s.glide for s in self.state.values())
        if sig == self.sig and not event and not gliding and now_ms < self.recheck_at:
            self.skipped = True
            return self.cache
        self.skipped = False
        self.sig = sig
        sat = self._sat(trace_rows, label_rows, ops)
        c_lo, c_hi = cv.c0, cv.c0 + cv.w // BLOCK
        r_lo, r_hi = cv.r0, cv.r0 + cv.h // BLOCK
        out = {}
        taken = []                                    # block rectangles of windows placed in this frame
        for w in sorted(windows, key=lambda w: (-w.prio, w.key)):
            ops.ann += 1
            st = self.state.setdefault(w.key, _WState())
            sizes = [(w.w, w.h, False)]
            if w.min_w and w.min_h and (w.min_w, w.min_h) != (w.w, w.h):
                sizes.append((w.min_w, w.min_h, True))
            best_all = None
            for sw, sh, shr in sizes:
                wb, hb = (sw + BLOCK - 1) // BLOCK, (sh + BLOCK - 1) // BLOCK
                cands = self._candidates(wb, hb, c_lo, c_hi, r_lo, r_hi)
                for c, r in cands:
                    if any(c < tc + twb + 1 and tc < c + wb + 1 and r < tr + thb + 1 and tr < r + hb + 1
                           for tc, tr, twb, thb in taken):
                        continue
                    cost = self._rect_cost(sat, c, r, wb, hb)
                    ops.row += 4
                    pen = self._pref(w, c, r, wb, hb, c_lo, c_hi, r_lo, r_hi)
                    tot = cost * 4 + pen
                    if shr:
                        tot += 40                       # a shrunk window must be clearly better to be chosen
                    if best_all is None or tot < best_all[0]:
                        best_all = (tot, c, r, wb, hb, shr, cost, sw, sh)
            if best_all is None:
                st.hidden = True
                out[w.key] = WinPlace(w.key, 0, 0, 0, 0, False, True)
                continue
            tot, c, r, wb, hb, shr, cost, sw, sh = best_all
            # cover statistics are recomputed on the chosen rectangle below
            # decide between the best candidate and staying where we are
            keep = None
            if st.pos is not None and not st.hidden:
                pc_, pr_, pwb, phb, pshr = st.pos
                ok = pc_ >= c_lo and pr_ >= r_lo and pc_ + pwb <= c_hi and pr_ + phb <= r_hi
                ok = ok and not any(pc_ < tc + twb + 1 and tc < pc_ + pwb + 1 and pr_ < tr + thb + 1 and tr < pr_ + phb + 1
                                    for tc, tr, twb, thb in taken)
                if ok:
                    cur = self._rect_cost(sat, pc_, pr_, pwb, phb)
                    ops.row += 4
                    cur_tot = cur * 4 + self._pref(w, pc_, pr_, pwb, phb, c_lo, c_hi, r_lo, r_hi)
                    cur_raw = cur
                    user = self.last_event >= st.since and event
                    held = (now_ms - st.since) < self.hold_ms and not user
                    big_win = cost * 100 <= cur_raw * (100 - self.hyst_pct)
                    same = (pc_, pr_) == (c, r)
                    if user:
                        keep = None
                    elif cur_raw == 0 or held or not big_win:
                        keep = (pc_, pr_, pwb, phb, pshr, cur)
                    _ = cur_tot
            if keep is not None:
                c, r, wb, hb, shr, cost = keep
                moved = False
            else:
                moved = st.pos is None or (st.pos[0], st.pos[1]) != (c, r)
                if moved:
                    old = st.pos
                    st.since = now_ms
                    if old is not None and not st.hidden and self.glide_frames > 0:
                        st.glide = (old[0] * BLOCK, old[1] * BLOCK, self.glide_frames, self.glide_frames)
                st.pos = (c, r, wb, hb, shr)
            st.pos = (c, r, wb, hb, shr)
            st.hidden = False
            # hide info cards that would sit on labels or cover much trace
            cover_l = self._count(label_rows, c, r, wb, hb)
            cover_t = self._count(trace_rows, c, r, wb, hb)
            cells = wb * hb
            if w.can_hide and (cover_l > 0 or cover_t * 100 > HIDE_PCT * cells):
                st.hidden = True
                st.pos = None
                out[w.key] = WinPlace(w.key, 0, 0, 0, 0, shr, True, cover_t, cover_l, cost)
                continue
            taken.append((c, r, wb, hb))
            x, y = c * BLOCK - cv.margins[0], r * BLOCK - cv.margins[1]
            if st.glide:
                fx, fy, left, total = st.glide
                fx, fy = fx - cv.margins[0], fy - cv.margins[1]
                f = total - left + 1
                x = fx + (x - fx) * f // (total + 1)
                y = fy + (y - fy) * f // (total + 1)
                st.glide = (st.glide[0], st.glide[1], left - 1, total) if left > 1 else None
            out[w.key] = WinPlace(w.key, x, y, sw if not shr else w.min_w, sh if not shr else w.min_h, shr, False,
                                  cover_t, cover_l, cost, moved)
        self.recheck_at = min((s.since + self.hold_ms for s in self.state.values()
                               if s.pos is not None and s.since + self.hold_ms > now_ms), default=10 ** 18)
        self.cache = out
        return out

    def _count(self, rows, c, r, wb, hb):
        m = ((1 << wb) - 1) << c
        n = 0
        for rr in range(r, r + hb):
            n += bin(rows[rr] & m).count("1")
        return n

    def _candidates(self, wb, hb, c_lo, c_hi, r_lo, r_hi):
        cs = list(range(c_lo, c_hi - wb + 1, self.step))
        rs = list(range(r_lo, r_hi - hb + 1, self.step))
        if not cs or not rs:
            return []
        if cs[-1] != c_hi - wb:
            cs.append(c_hi - wb)
        if rs[-1] != r_hi - hb:
            rs.append(r_hi - hb)
        return [(c, r) for r in rs for c in cs]

    def _pref(self, w, c, r, wb, hb, c_lo, c_hi, r_lo, r_hi):
        corners = {"NW": (c_lo, r_lo), "NE": (c_hi - wb, r_lo), "SW": (c_lo, r_hi - hb), "SE": (c_hi - wb, r_hi - hb)}
        pen = 99999
        for i, k in enumerate(w.corners):
            cc, rr = corners[k]
            pen = min(pen, CORNER_PEN * i + (abs(c - cc) + abs(r - rr)))
        if w.anchor is not None:
            ac = (w.anchor[0] + self.canvas.margins[0]) // BLOCK
            ar = (w.anchor[1] + self.canvas.margins[1]) // BLOCK
            pen += (abs(c + wb // 2 - ac) + abs(r + hb // 2 - ar)) // 2
        st = self.state.get(w.key)
        if st is not None and st.pos is not None and (st.pos[0], st.pos[1]) != (c, r):
            pen += MOVE_PEN
        return pen
