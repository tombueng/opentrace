#!/usr/bin/env python3
"""Renders the example pictures of the auto mode (docs/ui/mockups/auto_*.png) with the real layout code.

    python3 tools/analysis/render_annotated.py            # all pictures
    python3 tools/analysis/render_annotated.py sine uart  # chosen scenes

The pictures use the primitives of ``docs/ui/mockups/make_mockups.py`` (palette, fonts, phosphor trace, grid) and
the output of ``analysis.layout`` / ``analysis.annotate``: nothing is drawn by hand, every label, arrow and bubble
sits where ``place_annotations`` put it.  Signals are synthetic (``tools/tests/analysis_synth.py``, fixed seeds).
"""
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)
sys.path.insert(0, os.path.join(TOOLS, "tests"))
sys.path.insert(0, os.path.join(ROOT, "docs", "ui", "mockups"))

import analysis_synth as S                                    # noqa: E402
import make_mockups as mm                                     # noqa: E402
from analysis import annotate as A                            # noqa: E402
from analysis import layout as L                              # noqa: E402

GX, GY = mm.GX, mm.GY
C = mm.C
PERIOD_NS = 100.0


# drawing
def text_w(s):
    return mm.F["xs"].width(s)


def chan_col(ch):
    return C["ch1"] if ch == 1 else C["ch2"]


def draw_traces(cv, recs, view, colors, n_rec=1):
    cv.clip = (GX, GY, GX + L.GRID_W, GY + L.GRID_H)
    for rec_list, col in zip(recs, colors):
        ph = mm.Phosphor(GX, GY, L.GRID_W, L.GRID_H)
        for x in rec_list:
            sl = slice(view.start, view.start + view.length)
            ph.add(mm.counts_to_y(np.asarray(x[sl], float)), L.GRID_W / view.length)
        ph.render(cv, col, ref=max(1.5, len(rec_list) * 2.0))
    cv.clip = (0, 0, mm.W, mm.H)


def arrow_h(cv, x0, x1, y, col, a=1.0):
    cv.fill(x0, y, x1 - x0 + 1, 1, col, a)
    if x1 - x0 > 12:
        cv.tri([(x0, y), (x0 + 5, y - 2.5), (x0 + 5, y + 3.5)], col, a)
        cv.tri([(x1 + 1, y), (x1 - 4, y - 2.5), (x1 - 4, y + 3.5)], col, a)


def arrow_v(cv, x, y0, y1, col, a=1.0):
    cv.fill(x, y0, 1, y1 - y0 + 1, col, a)
    if y1 - y0 > 12:
        cv.tri([(x, y0), (x - 2.5, y0 + 5), (x + 3.5, y0 + 5)], col, a)
        cv.tri([(x, y1 + 1), (x - 2.5, y1 - 4), (x + 3.5, y1 - 4)], col, a)


def chip(cv, x, y, w, h, text, col, fill=None, border=None):
    cv.rrect(x, y, w, h, 4, C["panel"] if fill is None else fill, 0.88)
    if border is not None:
        cv.rrect_outline(x, y, w, h, 4, border, a=0.8)
    cv.text(x + w // 2, y + h // 2, text, "xs", col, "mm")


def draw_annotations(cv, res, colors=None):
    ox, oy = GX, GY
    for p in res.placed:
        a = p.ann
        col = chan_col(a.ch) if colors is None else colors(a)
        if a.kind == "hline":
            cv.dashed_h(ox, ox + L.GRID_W - 1, oy + a.y0, col, 5, 4, a=0.45)
        elif a.kind == "vline":
            cv.dashed_v(ox + a.x0, oy, oy + L.GRID_H - 1, C["trig"], 3, 4, a=0.8)
        elif a.kind == "label":
            if p.leader:
                (x0, y0), (x1, y1) = p.leader
                cv.line(ox + x0, oy + y0, ox + x1, oy + y1, col, 0.55)
                cv.circle(ox + x1 + 0.5, oy + y1 + 0.5, 1.8, col)
            chip(cv, ox + p.x, oy + p.y, p.w, p.h, p.text, col, border=col)
        elif a.kind == "dim":
            x0, x1, ya = p.arrow
            arrow_h(cv, ox + x0, ox + x1, oy + ya, col)
            for xx in (x0, x1):
                cv.dashed_v(ox + xx, oy + min(ya, a.ay), oy + max(ya, a.ay), col, 2, 3, a=0.6)
            ty = oy + p.y + (6 if p.orient == "above" else p.h - 6)
            tw = text_w(p.text)
            cx = ox + (x0 + x1) // 2
            cv.fill(cx - tw // 2 - 2, ty - 6, tw + 4, 12, C["bg"], 0.7)
            cv.text(cx, ty, p.text, "xs", col, "mm")
        elif a.kind == "vdim":
            ax, y0, y1 = p.arrow
            arrow_v(cv, ox + ax, oy + y0, oy + y1, col)
            cv.fill(ox + p.x, oy + p.y, p.w, p.h, C["bg"], 0.7)
            cv.text(ox + p.x + p.w // 2, oy + p.y + p.h // 2, p.text, "xs", col, "mm")
        elif a.kind == "bubble":
            chip(cv, ox + p.x, oy + p.y, p.w, p.h, p.text, C["text"], fill=C["panel_hi"], border=C["f_data"])


def auto_card(cv, lines, title="AUTO"):
    x, y, w = mm.COL_X, mm.SLOT_Y0, mm.COL_W - 2
    cv.rrect(x, y, w, 100, 6, C["panel"])
    cv.text(x + 10, y + 16, title, "xs", C["text2"], "lm")
    for i, (s, col) in enumerate(lines):
        cv.text(x + 10, y + 34 + 14 * i, s, "xs", col, "lm")


def top(cv, label):
    def tab(cv, x):
        mm.pill(cv, 178, 6, 46, 20, C["ok"], "AUTO", "badge", C["black"], r=5)
        cv.text(236, 16, label, "xs", C["text2"], "lm")
        return 560
    mm.top_bar(cv, "RUN", "TRIG'D", tab)


# signal makers
def vdiv(idx):
    return L.VDIV_MV[idx] / 1000.0


def counts(v_volts, idx, pos, r, noise=0.8):
    """Volts -> int8 records of our hardware at range idx and position pos (counts)."""
    return S.to_adc(v_volts / vdiv(idx) * 25 + pos, r, noise)


def two_pass(make, idx0=8, pos0=0, caps=None):
    """make(idx, pos, rng) -> record.  Runs once at a default range, plans, renders again."""
    r = S.rng(3)
    first = make(idx0, pos0, r)
    st = L.stats_from_record(first, idx0, pos0)
    plan = L.plan_layout(st, L.ChannelStats(enabled=False), caps or L.Caps())
    cp = plan.ch1
    return cp, plan


# scenes
def scene_frame(name, label, ch_lists, ctxs, view, plan_lines, annotate_args, colors=(C["ch1"], C["ch2"]),
                positions=(0, 0), extra=None):
    cv = mm.Canvas()
    top(cv, label)
    mm.grid(cv)
    recs = [c for c in ch_lists if c]
    draw_traces(cv, recs, view, [col for c, col in zip(ch_lists, colors) if c])
    mm.trig_pos_marker(cv, GX + L.GRID_W // 2)
    for k, (cl, pos) in enumerate(zip(ch_lists, positions)):
        if cl:
            mm.ground_marker(cv, GY + L.GRID_H / 2 - 2 * pos, str(k + 1), colors[k])
    mm.bottom_strip(cv)
    cv.fill(mm.COL_X - 2, mm.SLOT_Y0 - 2, mm.COL_W + 4, 380, C["bg"])
    ch1, ch2 = [cl[-1] if cl else None for cl in ch_lists]
    aset, res, spans = A.annotate_frame(ch1, ch2, PERIOD_NS, ctxs[0], ctxs[1], view, measure=text_w, text_h=10,
                                        **annotate_args)
    draw_annotations(cv, res)
    lines = [(s, C["text"]) for s in plan_lines]
    lines.append((f"{len([p for p in res.placed if p.ann.kind not in ('hline', 'vline')])} shown, {len(res.dropped)} dropped", C["text2"]))
    lines.append((f"place ~{res.ops.ms():.1f} ms ({res.ops.total() // 100 / 10:.1f}k ops)", C["text2"]))
    auto_card(cv, lines)
    if extra:
        extra(cv, res)
    mm.clock(cv)
    cv.save(name)
    return aset, res


def vdiv_text(idx):
    mv = L.VDIV_MV[idx]
    return f"{mv} mV/div" if mv < 1000 else f"{mv // 1000} V/div"


def plan_text(plan, idx_names=True):
    out = []
    for cp in plan.channels():
        if cp.enabled:
            out.append(f"CH{cp.ch} {vdiv_text(cp.range_idx)}  fill {cp.fill_pct}%")
    out.append(f"layout: {plan.mode}")
    return out


def single_scene(name, label, make_v, view, period_ns=PERIOD_NS, recs=1):
    """One channel: make_v(rng) -> volts (4064). Plan with plan_layout, then render at the recommended range."""
    r = S.rng(11)
    idx0, pos0 = 8, 0
    first = S.to_adc(make_v(r) / vdiv(idx0) * 25 + pos0, r)
    st = L.stats_from_record(first, idx0, pos0)
    plan = L.plan_layout(st, L.ChannelStats(enabled=False))
    cp = plan.ch1
    lst = [S.to_adc(make_v(S.rng(20 + k)) / vdiv(cp.range_idx) * 25 + cp.position, S.rng(40 + k)) for k in range(recs)]
    ctx = A.ChannelCtx(1, cp.range_idx, cp.position)
    lines = plan_text(plan) + [f"pos {cp.position:+d} counts"]
    return scene_frame(name, label, [lst, None], (ctx, None), view, lines, dict(enable=(True, False)),
                       positions=(cp.position, 0))


def t_axis(n=4064):
    return np.arange(n) * PERIOD_NS * 1e-9


def logic(init, toggles, lo, hi, n=4064, rise=None):
    return S.toggles_render(init, toggles, lo, hi, PERIOD_NS, 0.0, n=n, rise_ns=rise)


def scene_sine():
    def go():
        t = np.arange(4064) * 1e-6        # 1 us per sample: 3200 samples = 3.2 ms = 16 div of 200 us
        f = 1250.0
        return single_scene("auto_sine.png", "1.25 kHz sine  200 us/div",
                            lambda r: 1.62 * np.sin(2 * np.pi * f * (t - 2022e-6)) + 0.12, A.View(432, 3200))
    return with_period(1000.0, go)


def with_period(p, fn):
    global PERIOD_NS
    old = PERIOD_NS
    PERIOD_NS = p
    try:
        return fn()
    finally:
        PERIOD_NS = old


def scene_square():
    def go():
        tg = [2022 * 100.0 + 20e3 * k - 140e3 for k in range(14)]
        return single_scene("auto_square.png", "12.5 kHz square, 3.3 V logic  20 us/div",
                            lambda r: logic(0, tg, 0.0, 3.3, rise=18.0),
                            A.View(432, 3200))
    return with_period(100.0, go)


def scene_pwm():
    def go():
        P = 40e3
        t0 = 2022 * 100.0 - 130e3
        tg = []
        for k in range(14):
            tg += [t0 + k * P, t0 + k * P + 0.22 * P]
        return single_scene("auto_pwm.png", "PWM 25 kHz, duty 22 %  20 us/div",
                            lambda r: logic(0, tg, 0.0, 5.0, rise=20.0) , A.View(432, 3200))
    return with_period(100.0, go)


def _bus_scene(name, label, make_pair, view, period_ns, idx=8):
    def go():
        lo0, hi0 = 0, int(round(3.3 / vdiv(idx) * 25))
        a0, b0 = make_pair(lo0, hi0)
        two = b0 is not None
        s1 = L.stats_from_record(a0, idx, 0)
        s2 = L.stats_from_record(b0, idx, 0) if two else L.ChannelStats(enabled=False)
        plan = L.plan_layout(s1, s2, fill=(45, 65))
        cps = [plan.ch1, plan.ch2]
        recs = []
        for cp in cps[:2 if two else 1]:
            lo = cp.position
            hi = int(round(3.3 / vdiv(cp.range_idx) * 25)) + cp.position
            recs.append((lo, hi))
        a, b = make_pair(*recs[0])
        if two:
            _, b = make_pair(*recs[1])
        ctx = (A.ChannelCtx(1, plan.ch1.range_idx, plan.ch1.position), A.ChannelCtx(2, plan.ch2.range_idx, plan.ch2.position))
        lines = plan_text(plan) + [f"pos {plan.ch1.position:+d} counts"]
        return scene_frame(name, label, [[a], [b] if two else None], ctx, view, lines, dict(enable=(True, two)),
                           positions=(plan.ch1.position, plan.ch2.position))
    return with_period(period_ns, go)


def scene_uart():
    # 115200 Bd, 1 us/sample: a byte = 87 samples; view 900 samples
    def mk(lo, hi):
        x = S.uart_record("Hello!", 115200, 1000.0, t0_ns=0.0, lo=lo, hi=hi, r=S.rng(8), idle_before=4)
        return x, None
    return _bus_scene("auto_uart.png", "UART 115200 8N1  100 us/div", mk, A.View(0, 900), 1000.0)


def scene_i2c():
    def mk(lo, hi):
        tr = [(0x48, 0, [0x01, 0x60, 0xA5], True, [True, True, True]), (0x48, 1, [0x1F, 0x80], True, [True, False])]
        sda, scl = S.i2c_record(tr, 100e3, 500.0, t0_ns=0.0, r=S.rng(9), lo=lo, hi=hi)
        return sda, scl
    return _bus_scene("auto_i2c.png", "I2C 100 kHz  100 us/div", mk, A.View(0, 3200), 500.0)


def scene_can():
    def mk(lo, hi):
        x = S.can_record([(0x1A3, bytes([0x11, 0x22, 0x33, 0xA5]))], 250000, 400.0, t0_ns=0.0, lo=lo, hi=hi,
                         r=S.rng(4))
        return x, None
    return _bus_scene("auto_can.png", "CAN 250 kbit/s  80 us/div", mk, A.View(280, 900), 400.0)


def scene_burst():
    def go():
        # 100 kHz carrier bursts of 400 us every 1.3 ms, 1 us/sample (one sample = 0.2 px)
        t = np.arange(4064) * 1e-6
        v = np.zeros(4064)
        for s in (0.55e-3, 1.85e-3, 3.15e-3):
            m = (t >= s) & (t < s + 0.4e-3)
            v[m] = np.where(np.sin(2 * np.pi * 25e3 * (t[m] - s)) > 0, 3.3, 0.0)
        return single_scene("auto_burst.png", "burst 400 us / 1.3 ms  200 us/div", lambda r: v, A.View(100, 3600))
    return with_period(1000.0, go)


def scene_noise():
    def go():
        t = np.arange(4064) * 1e-6
        f = 5000.0
        return single_scene("auto_noise.png", "5 kHz sine + noise, 5 records", lambda r: 0.8 * np.sin(2 * np.pi * f * (t - 2022e-6)) + r.normal(0, 0.25, 4064),
                            A.View(432, 3200), recs=5)
    return with_period(1000.0, go)


def scene_two():
    def go():
        t = np.arange(4064) * 1e-6
        f1 = 1250.0
        ph = 2022e-6
        v1 = 1.62 * np.sin(2 * np.pi * f1 * (t - ph)) + 0.1
        duty = 0.5 + 0.4 * np.sin(2 * np.pi * f1 * (t - ph))
        v2 = np.where((t * 10000.0) % 1.0 < duty, 4.98, 0.03)
        r = S.rng(3)
        idx0 = 8
        f1_ = S.to_adc(v1 / vdiv(idx0) * 25, r)
        f2_ = S.to_adc(v2 / vdiv(idx0) * 25, r)
        plan = L.plan_layout(L.stats_from_record(f1_, idx0, 0), L.stats_from_record(f2_, idx0, 0))
        c1, c2 = plan.ch1, plan.ch2
        r1 = [S.to_adc(v1 / vdiv(c1.range_idx) * 25 + c1.position, S.rng(50))]
        r2 = [S.to_adc(v2 / vdiv(c2.range_idx) * 25 + c2.position, S.rng(51))]
        ctx = (A.ChannelCtx(1, c1.range_idx, c1.position), A.ChannelCtx(2, c2.range_idx, c2.position))
        lines = plan_text(plan) + [f"overlap {plan.overlap} counts"]
        return scene_frame("auto_two_channels.png", "two channels, band layout", [r1, r2], ctx, A.View(432, 3200), lines,
                           dict(), positions=(c1.position, c2.position))
    return with_period(1000.0, go)


# windows
def hist_window(cv, x, y, w, h, rec, col):
    cv.rrect(x, y, w, h, 6, C["panel"], 0.93)
    cv.rrect_outline(x, y, w, h, 6, C["border"])
    cv.text(x + 8, y + 12, "LEVELS", "xs", C["text2"], "lm")
    hist = np.bincount(np.asarray(rec).astype(int) + 128, minlength=256)
    nb = 48
    bins = hist[:nb * 5].reshape(-1, 5).sum(1) if False else np.add.reduceat(hist, np.linspace(0, 255, nb, dtype=int))
    bins = np.log1p(bins)
    bins = bins / max(bins.max(), 1)
    bw = (w - 16) / nb
    for i, v in enumerate(bins):
        hh = int(v * (h - 34))
        cv.fill(x + 8 + int(i * bw), y + h - 8 - hh, max(1, int(bw) - 1), hh, col, 0.9)


def spectrum_window(cv, x, y, w, h, rec, col):
    cv.rrect(x, y, w, h, 6, C["panel"], 0.93)
    cv.rrect_outline(x, y, w, h, 6, C["border"])
    cv.text(x + 8, y + 12, "SPECTRUM", "xs", C["text2"], "lm")
    s = np.abs(np.fft.rfft(np.asarray(rec[432:432 + 2048], float) * np.hanning(2048)))[:256]
    s = np.log10(s + 1)
    s = s / max(s.max(), 1)
    for i in range(w - 16):
        v = s[int(i * 256 / (w - 16))]
        hh = int(v * (h - 34))
        cv.fill(x + 8 + i, y + h - 8 - hh, 1, hh, col, 0.9)


def windows_scene(name, label, recs_fn, view, ctxs, windows_at, note, plan_lines):
    """windows_at(res_traces) -> list of (kind, x, y, w, h)"""
    cv = mm.Canvas()
    top(cv, label)
    mm.grid(cv)
    lists = recs_fn()
    draw_traces(cv, [l for l in lists if l], view, [c for l, c in zip(lists, (C["ch1"], C["ch2"])) if l])
    mm.bottom_strip(cv)
    cv.fill(mm.COL_X - 2, mm.SLOT_Y0 - 2, mm.COL_W + 4, 380, C["bg"])
    ch1, ch2 = [l[-1] if l else None for l in lists]
    aset, res, spans = A.annotate_frame(ch1, ch2, PERIOD_NS, ctxs[0], ctxs[1], view, measure=text_w, text_h=10,
                                        enable=(ch1 is not None, ch2 is not None))
    wins = windows_at(res)
    draw_annotations(cv, res, None)
    for (kind, x, y, w, h, shrunk) in wins:
        rec = ch1
        (hist_window if kind == "LEVELS" else spectrum_window)(cv, GX + x, GY + y, w, h, rec, C["ch1"])
    auto_card(cv, [(s, C["text"]) for s in plan_lines] + [(note, C["text2"])])
    mm.clock(cv)
    cv.save(name)


def scene_windows():
    def go():
        # both traces sit in the upper half (position knobs turned up), the lower half is empty
        t = np.arange(4064) * 1e-6
        x1 = S.to_adc(30 * np.sin(2 * np.pi * 1250.0 * (t - 2022e-6)) + 62, S.rng(5))
        x2 = S.to_adc(np.where((t * 8000.0) % 1.0 < 0.4, 52.0, 0.0) + 18 - 26, S.rng(6))
        lists = [[x1], [x2]]
        ctxs = (A.ChannelCtx(1, 8, 62), A.ChannelCtx(2, 8, -8))
        view = A.View(432, 3200)
        lines = ["LEVELS + SPECTRUM", "both traces in the", "upper half"]

        def fixed(res):
            # fixed placement for comparison: both windows in the upper right corner of the grid
            return [("LEVELS", 640 - 200 - 6, 6, 200, 120, False), ("SPECTRUM", 640 - 200 - 6, 6 + 120 + 6, 200, 120, False)]

        windows_scene("auto_windows_before.png", "windows at fixed places (before)", lambda: lists, view, ctxs, fixed,
                      "fixed: cover traces", lines)

        def placed(res):
            pl = L.WindowPlacer()
            wins = [L.Win("LEVELS", 200, 120, 80, 150, 90), L.Win("SPECTRUM", 200, 120, 80, 150, 90)]
            out = pl.update(res.trace_rows, res.label_rows, wins, now_ms=0)
            return [(k, o.x, o.y, o.w, o.h, o.shrunk) for k, o in out.items() if not o.hidden]
        windows_scene("auto_windows_after.png", "windows in free areas (after)", lambda: lists, view, ctxs, placed,
                      "placed by cost", lines)
    with_period(1000.0, go)

    def go2():
        # both traces fill the screen: windows shrink or disappear
        t = np.arange(4064) * 1e-6
        v = 4.2 * np.sin(2 * np.pi * 3000.0 * t)
        a = S.to_adc(v / vdiv(8) * 25 * 1.0, S.rng(1))
        b = S.to_adc(0.9 * v / vdiv(8) * 25 * 1.0 + 10, S.rng(2))
        view = A.View(432, 3200)
        ctxs = (A.ChannelCtx(1, 8, 0), A.ChannelCtx(2, 8, 0))

        summary = []

        def placed(res):
            pl = L.WindowPlacer()
            wins = [L.Win("LEVELS", 200, 120, 80, 150, 90), L.Win("SPECTRUM", 200, 120, 40, 0, 0, can_hide=True)]
            out = pl.update(res.trace_rows, res.label_rows, wins, now_ms=0)
            summary[:] = [f"{k}: " + ("hidden" if o.hidden else ("small" if o.shrunk else "shown")) for k, o in out.items()]
            return [(k, o.x, o.y, o.w, o.h, o.shrunk) for k, o in out.items() if not o.hidden]
        windows_scene("auto_windows_full.png", "traces fill the screen: small / hidden", lambda: [[a], [b]], view, ctxs,
                      placed, "info card hidden", ["LEVELS: shrunk", "SPECTRUM: hidden"])
    with_period(1000.0, go2)


SCENES = {
    "sine": scene_sine, "square": scene_square, "pwm": scene_pwm, "uart": scene_uart, "i2c": scene_i2c,
    "can": scene_can, "burst": scene_burst, "noise": scene_noise, "two": scene_two, "windows": scene_windows,
}


def main(argv):
    mm.load_fonts()
    names = argv or list(SCENES)
    for n in names:
        SCENES[n]()


if __name__ == "__main__":
    main(sys.argv[1:])
