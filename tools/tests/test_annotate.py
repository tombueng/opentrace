"""Auto mode: vertical layout, annotations, placement, window placement, trigger advice (synthetic records).

Covers: non-overlap of labels with each other and with the trace, priorities, shortening / dropping, stability over
100 noisy records, edge cases (trace fills the screen, no room, no signal), window placement with hold time,
hysteresis, immediate re-evaluation on a knob event, and the run-time budget in counted operations.
"""
import numpy as np
import pytest

import analysis_synth as S
from analysis import annotate as A
from analysis import autotrig as T
from analysis import layout as L

P100 = 100.0


# signal makers (counts, one sample = period)
def square(freq=12.5e3, duty=0.5, lo=-40, hi=40, seed=1, period=P100, n=4064, noise=0.8, phase_ns=0.0):
    T_ns = 1e9 / freq
    tg = []
    t = 20e3 + phase_ns
    while t < n * period:
        tg += [t, t + duty * T_ns]
        t += T_ns
    return S.to_adc(S.toggles_render(0, tg, lo, hi, period, 0.0, n=n, rise_ns=18.0), S.rng(seed), noise)


def sine(freq=1250.0, amp=40, seed=1, period=1000.0, off=0, noise=0.8):
    return S.to_adc(S.sine(freq, amp, period, off), S.rng(seed), noise)


def burst(seed=1):
    t = np.arange(4064) * 1e-6
    v = np.zeros(4064)
    for s in (0.55e-3, 1.85e-3, 3.15e-3):
        m = (t >= s) & (t < s + 0.4e-3)
        v[m] = np.where(np.sin(2 * np.pi * 25e3 * (t[m] - s)) > 0, 82.0, 0.0)
    return S.to_adc(v - 41, S.rng(seed))


def frame(x, period, **kw):
    return A.annotate_frame(x, None, period, enable=(True, False), **kw)


def rects(res):
    return [p for p in res.placed if p.ann.kind not in ("hline", "vline")]


def assert_clean(res):
    """No two labels share a block and no label block holds trace."""
    seen = set()
    for p in rects(res):
        c, r, wb, hb = p.cells
        for rr in range(r, r + hb):
            for cc in range(c, c + wb):
                assert (cc, rr) not in seen, f"{p.ann.key} overlaps another label at block {(cc, rr)}"
                seen.add((cc, rr))
                assert not (res.trace_rows[rr] >> cc) & 1, f"{p.ann.key} sits on the trace at block {(cc, rr)}"


# (a) vertical layout
def test_rescale_and_pick_range_window():
    assert L.rescale(100, 5, 5) == 100
    assert L.rescale(25, 6, 5) == 50 and L.rescale(-25, 6, 5) == -50
    for pp in (3, 10, 40, 77, 150, 400):
        for strip in (100, 200):
            idx, fill, clipped = L.pick_range(pp, 7, strip)
            assert fill <= 95 or clipped
            others = [L.rescale(pp, 7, i) * 100 // strip for i in range(11)]
            in_win = [f for f in others if 60 <= f <= 80]
            if in_win:
                assert 60 <= fill <= 80
            elif idx not in (0, 10):
                assert fill >= 30, "1-2-5 steps: a ratio of 2.5 can leave 32 %"


def apply_plan(x, st, cp, seed=1):
    """What the record would look like after the device applied the plan (counts rescaled, noise added)."""
    ref = (x.astype(float) - st.position) * L.VDIV_MV[st.range_idx] / L.VDIV_MV[cp.range_idx] + cp.position
    return np.clip(np.rint(ref), -127, 127)


def test_single_channel_fill_and_centre():
    for amp in (6, 15, 40, 60, 90):
        x = sine(amp=amp, off=2)
        st = L.stats_from_record(x, 5, 0)
        plan = L.plan_layout(st, L.ChannelStats(enabled=False))
        assert plan.mode == "single"
        cp = plan.ch1
        assert 40 <= cp.fill_pct <= 95 or cp.range_idx in (0, 10)
        y = apply_plan(x, st, cp)
        lo, hi = np.percentile(y, [0.5, 99.5])
        assert abs((lo + hi) / 2) <= 6, "centred"
        assert hi - lo <= 200


def test_two_channels_bands_do_not_overlap():
    a = sine(amp=80, off=10)
    b = square(lo=0, hi=100, seed=2)
    s1, s2 = L.stats_from_record(a, 5, 0), L.stats_from_record(b, 5, 0)
    plan = L.plan_layout(s1, s2)
    assert plan.mode == "bands" and plan.overlap == 0
    ya, yb = apply_plan(a, s1, plan.ch1), apply_plan(b[:4064], s2, plan.ch2)
    assert np.percentile(ya, 0.5) > np.percentile(yb, 99.5), "CH1 band lies above CH2 band"
    for cp in plan.channels():
        assert 35 <= cp.fill_pct <= 95
        assert abs(cp.position) <= 100 or cp.clamped


def test_two_channels_fixed_range_stack_and_overlay():
    a, b = sine(amp=70), sine(amp=65, seed=2)
    s1, s2 = L.stats_from_record(a, 5, 0), L.stats_from_record(b, 5, 0)
    plan = L.plan_layout(s1, s2, L.Caps(range=False))
    assert plan.mode == "stack" and plan.overlap == max(0, s1.pp + s2.pp - 190)
    assert plan.ch1.center > 0 > plan.ch2.center
    small = L.plan_layout(L.stats_from_record(sine(amp=20), 5, 0), L.stats_from_record(sine(amp=20), 5, 0),
                          L.Caps(range=False))
    assert small.mode == "bands" and small.overlap == 0
    ov = L.plan_layout(s1, s2, mode="overlay")
    assert ov.mode == "overlay" and ov.ch1.range_idx == ov.ch2.range_idx
    assert abs(ov.ch1.center) <= 2 and abs(ov.ch2.center) <= 2


def test_nothing_settable_today():
    s1, s2 = L.stats_from_record(sine(amp=70), 5, 7), L.stats_from_record(sine(amp=65), 5, -3)
    plan = L.plan_layout(s1, s2, L.Caps(range=False, position=False))
    assert plan.mode == "fixed"
    assert plan.ch1.position == 7 and plan.ch2.position == -3 and not plan.ch1.range_changed
    assert plan.notes


def test_no_signal_and_disabled():
    flat = np.full(4064, 3, np.int8)
    st = L.stats_from_record(flat, 5, 0)
    plan = L.plan_layout(st, L.ChannelStats(enabled=False))
    assert plan.ch1.flat and plan.ch1.range_idx == 5, "a flat channel keeps its range"
    none = L.plan_layout(L.ChannelStats(enabled=False), L.ChannelStats(enabled=False))
    assert none.mode == "none"


def test_position_limit_is_reported():
    x = sine(amp=10, off=90)
    st = L.stats_from_record(x, 5, 0)
    plan = L.plan_layout(st, L.ChannelStats(enabled=False), L.Caps(pos_limit=40))
    assert plan.ch1.clamped and abs(plan.ch1.position) == 40


def test_planner_does_not_hunt():
    pl = L.LayoutPlanner()
    changes, last = 0, None
    for k in range(100):
        # amplitude wobbles around the point where the proposal would flip
        amp = 41 + int(np.random.default_rng(k).integers(-3, 4))
        x = sine(amp=amp, seed=k, off=int(np.random.default_rng(k + 500).integers(-2, 3)))
        st = L.stats_from_record(x, 5, 0)
        plan = pl.update(st, L.ChannelStats(enabled=False))
        key = (plan.ch1.range_idx, plan.ch1.position)
        if last is not None and key != last:
            changes += 1
        last = key
    assert changes <= 1


# (b) annotations: content
def keys(aset):
    return {a.key for a in aset.anns}


def test_square_wave_annotations():
    aset, res, _ = frame(square(duty=0.3), P100)
    k = keys(aset)
    assert {"1:freq", "1:hi", "1:lo", "1:tH", "1:tL", "1:vpp", "1:hline_hi", "1:hline_lo"} <= k
    freq = next(a for a in aset.anns if a.key == "1:freq")
    assert freq.texts[0].startswith("12.5 kHz")
    tH = next(a for a in aset.anns if a.key == "1:tH")
    assert "30 %" in tH.texts[0] and "24.0 us" in tH.texts[0]
    assert_clean(res)


def test_sine_annotations_use_the_fitted_frequency():
    aset, res, _ = frame(sine(), 1000.0)
    freq = next(a for a in aset.anns if a.key == "1:freq")
    assert freq.texts[0].startswith("1.25 kHz")
    assert "1:tH" not in keys(aset)
    assert_clean(res)


def test_noise_gets_no_time_dimensions():
    x = S.to_adc(np.zeros(4064), S.rng(3), noise=14)
    aset, res, _ = frame(x, 1000.0)
    assert not ({"1:freq", "1:tH", "1:tL"} & keys(aset))
    assert_clean(res)


def test_no_signal_and_dc():
    aset, res, _ = frame(np.zeros(4064, np.int8), P100)
    assert "1:freq" not in keys(aset)
    dc = frame(np.full(4064, 30, np.int8), P100)
    assert "1:hi" in keys(dc[0]) and dc[0].kinds[1] == "dc"


def test_burst_block_gap_markers():
    aset, res, _ = frame(burst(), 1000.0, view=A.View(100, 3600))
    k = keys(aset)
    assert {"1:block", "1:gap", "1:bstart", "1:bend", "1:nedge"} <= k
    blk = next(a for a in aset.anns if a.key == "1:block")
    assert "380 us" in blk.texts[0]
    gap = next(a for a in aset.anns if a.key == "1:gap")
    assert "920 us" in gap.texts[0]
    assert_clean(res)


def test_uart_bubbles_share_one_row_and_show_bytes():
    x = S.uart_record("Hello!", 115200, 1000.0, t0_ns=0.0, lo=0, hi=80, r=S.rng(8), idle_before=4)
    aset, res, _ = frame(x, 1000.0, view=A.View(0, 900))
    bub = [p for p in res.placed if p.ann.kind == "bubble"]
    assert len(bub) == 6
    assert len({p.y for p in bub}) == 1
    assert [p.text.split()[0] for p in bub][:2] == ["0x48", "0x65"]
    assert_clean(res)


def test_i2c_and_can_bubbles():
    tr = [(0x48, 0, [0x01, 0x60], True, [True, True])]
    sda, scl = S.i2c_record(tr, 100e3, 500.0, t0_ns=0.0, r=S.rng(9), lo=0, hi=60)
    aset, res, _ = A.annotate_frame(sda, scl, 500.0, view=A.View(0, 3200))
    texts = [p.text for p in res.placed if p.ann.kind == "bubble"]
    assert any("0x48" in t for t in texts) and "0x60" in texts
    x = S.can_record([(0x1A3, bytes([0x11, 0x22]))], 250000, 400.0, t0_ns=0.0, lo=0, hi=80, r=S.rng(4))
    aset, res, _ = frame(x, 400.0, view=A.View(280, 900))
    texts = [p.text for p in res.placed if p.ann.kind == "bubble"]
    assert any("1A3" in t for t in texts)
    assert_clean(res)


# (c) placement: collisions, priorities, shortening, edge cases
def empty_spans(w=640):
    return [(np.full(w, -1, np.int16), np.full(w, -1, np.int16))]


def flat_spans(y, w=640):
    return [(np.full(w, y, np.int16), np.full(w, y, np.int16))]


def label(key, prio, text="TEXT 12.3 V", ax=320, ay=200, **kw):
    return L.Ann(key, "label", prio, [text], ax=ax, ay=ay, **kw)


def test_all_scenes_are_clean():
    scenes = [frame(square(), P100), frame(square(duty=0.2, seed=2), P100), frame(sine(), 1000.0),
              frame(burst(), 1000.0, view=A.View(100, 3600))]
    for _, res, _ in scenes:
        assert_clean(res)


def test_priorities_when_room_is_short():
    # a trace leaves room for only a few labels: the ones that get dropped must be the least important
    spans = flat_spans(200)
    anns = [label(f"a{i}", 100 - i * 3, text="XXXXXXXX", ax=320, ay=200) for i in range(30)]
    res = L.place_annotations(spans, anns, L.Canvas(w=640, h=400))
    placed = [p.ann.prio for p in res.placed]
    dropped = [next(a.prio for a in anns if a.key == k) for k in res.dropped]
    if dropped:
        assert max(dropped) <= min(placed)
    assert 3 < len(placed) < 30 and dropped
    assert_clean(res)


def test_long_text_is_shortened_when_room_is_small():
    # free window of 5 x 4 blocks: only the short variant fits
    lo = np.full(640, 0, np.int16)
    hi = np.full(640, 399, np.int16)
    lo[96:152] = -1
    hi[96:152] = -1
    ann = L.Ann("x", "label", 90, ["a very long label text", "short"], ax=120, ay=200)
    res = L.place_annotations([(lo, hi)], [ann], L.Canvas())
    assert len(res.placed) == 1 and res.placed[0].variant == 1 and res.placed[0].text == "short"
    assert 96 <= res.placed[0].x and res.placed[0].x + res.placed[0].w <= 152


def test_trace_fills_the_screen():
    full = [(np.zeros(640, np.int16), np.full(640, 399, np.int16))]
    anns = [label("a", 100), L.Ann("d", "dim", 90, ["10 us"], ax=100, ay=100, x0=100, x1=200),
            L.Ann("v", "vdim", 80, ["Vpp 1 V"], y0=50, y1=300, ax=30)]
    res = L.place_annotations(full, anns, L.Canvas())
    assert not rects(res) and set(res.dropped) == {"a", "d", "v"}
    # with a free margin on the right the label goes there, outside the grid
    res2 = L.place_annotations(full, [label("a", 100, ax=632)], L.Canvas(margins=(0, 0, 96, 0)))
    assert len(rects(res2)) == 1 and rects(res2)[0].x >= 640
    # a real record that fills the whole picture
    x = np.rint(120 * np.sin(np.arange(4064) * 0.9)).astype(np.int8)
    aset, res3, _ = frame(x, 1000.0)
    assert_clean(res3)


def test_no_annotations_and_empty_trace():
    res = L.place_annotations(empty_spans(), [], L.Canvas())
    assert res.placed == [] and res.dropped == []
    res = L.place_annotations(empty_spans(), [label("a", 50)], L.Canvas())
    assert len(res.placed) == 1


def test_label_has_leader_when_displaced():
    spans = flat_spans(200)
    res = L.place_annotations(spans, [label("a", 50, ay=200, align="N")], L.Canvas())
    p = res.placed[0]
    assert p.y + p.h <= 200
    far = L.place_annotations([(np.full(640, 150, np.int16), np.full(640, 250, np.int16))],
                              [label("a", 50, ay=200)], L.Canvas())
    assert far.placed and far.placed[0].leader is not None


def test_dim_arrow_between_edges():
    spans = flat_spans(200)
    ann = L.Ann("d", "dim", 80, ["T 100 us"], ax=100, ay=190, x0=100, x1=300, side="above")
    res = L.place_annotations(spans, [ann], L.Canvas())
    p = res.placed[0]
    assert p.arrow[0] == 100 and p.arrow[1] == 300 and p.y + p.h <= 200


# stability over 100 records with noise
def run_frames(make, period, n=100, view=None, **kw):
    st = A.AutoState()
    hist = []
    for k in range(n):
        x = make(k)
        aset, res, _ = A.annotate_frame(x, None, period, state=st, view=view or A.View(), enable=(True, False), **kw)
        assert_clean(res)
        shown = {p.ann.key: (p.cells, p.text) for p in rects(res)}
        hist.append(shown)
    return hist


def jumps(hist):
    pos, txt, appear = {}, {}, 0
    prev = set()
    for h in hist:
        for k, (cells, text) in h.items():
            if k in pos and pos[k] != cells:
                pos[k + "#n"] = pos.get(k + "#n", 0)
            pos.setdefault(k + "#n", 0)
            if k in pos and k + "#last" in pos and pos[k + "#last"] != cells:
                pos[k + "#n"] += 1
            pos[k + "#last"] = cells
            pos[k] = cells
            if k + "#t" in txt and txt[k + "#t"] != text:
                txt[k + "#tn"] = txt.get(k + "#tn", 0) + 1
            txt[k + "#t"] = text
        if set(h) != prev:
            appear += 1
        prev = set(h)
    moves = {k: v for k, v in pos.items() if k.endswith("#n")}
    tchg = {k: v for k, v in txt.items() if k.endswith("#tn")}
    return moves, tchg, appear


@pytest.mark.parametrize("name,make,period,view", [
    ("square", lambda k: square(seed=k, phase_ns=float(np.random.default_rng(k).normal(0, 60))), P100, None),
    ("sine", lambda k: sine(seed=k, noise=2.0), 1000.0, None),
])
def test_100_noisy_records_do_not_jump(name, make, period, view):
    hist = run_frames(make, period, 100, view)
    moves, tchg, appear = jumps(hist)
    assert appear <= 4, f"{name}: the set of shown labels changed {appear} times"
    assert sum(moves.values()) <= 6, f"{name}: label moved {moves}"
    assert sum(tchg.values()) <= 6, f"{name}: digits changed {tchg}"
    assert len(hist[-1]) >= 4


def test_uart_bubbles_are_stable():
    def make(k):
        return S.uart_record("Hello!", 115200, 1000.0, t0_ns=0.0, lo=0, hi=80, r=S.rng(k), idle_before=4)
    hist = run_frames(make, 1000.0, 100, A.View(0, 900))
    moves, tchg, appear = jumps(hist)
    assert appear <= 3 and max(moves.values()) <= 2 and not tchg


def test_new_item_appears_after_two_frames_and_stays():
    st = L.PlaceState()
    spans = flat_spans(200)
    base = label("a", 90, ax=100, ay=100)
    r1 = L.place_annotations(spans, [base], L.Canvas(), st)
    assert len(rects(r1)) == 1                       # first frame: everything is shown at once
    r2 = L.place_annotations(spans, [base, label("b", 80, ax=400, ay=100)], L.Canvas(), st)
    assert {p.ann.key for p in rects(r2)} == {"a"}   # "b" waits one frame
    r3 = L.place_annotations(spans, [base, label("b", 80, ax=400, ay=100)], L.Canvas(), st)
    assert {p.ann.key for p in rects(r3)} == {"a", "b"}
    pa = [p for p in rects(r3) if p.ann.key == "a"][0].cells
    assert pa == [p for p in rects(r1)][0].cells


def test_label_keeps_its_place_while_free():
    st = L.PlaceState()
    spans = flat_spans(200)
    cells = None
    for k in range(10):
        a = label("a", 90, ax=100 + (k % 3), ay=100 + (k % 2))      # anchor jitters by 1 or 2 px
        res = L.place_annotations(spans, [a], L.Canvas(), st)
        c = rects(res)[0].cells
        cells = cells or c
        assert c == cells


# windows
def top_heavy_rows():
    """Two traces in the upper half, the lower half is empty."""
    lo = np.full(640, 40, np.int16)
    hi = np.full(640, 150, np.int16)
    return L.build_occupancy([(lo, hi)], L.Canvas())


def win_set():
    return [L.Win("LEVELS", 200, 120, 80, 150, 90), L.Win("SPECTRUM", 200, 120, 70, 150, 90)]


def test_windows_go_where_the_trace_is_not():
    rows = top_heavy_rows()
    pl = L.WindowPlacer()
    out = pl.update(rows, [0] * len(rows), win_set(), 0)
    for w in out.values():
        assert not w.hidden and w.y >= 150 and w.cover == 0
    a, b = out["LEVELS"], out["SPECTRUM"]
    assert a.x + a.w <= b.x or b.x + b.w <= a.x or a.y + a.h <= b.y or b.y + b.h <= a.y, "windows do not overlap"


def test_windows_when_everything_is_full():
    rows = L.build_occupancy([(np.zeros(640, np.int16), np.full(640, 399, np.int16))], L.Canvas())
    pl = L.WindowPlacer()
    wins = [L.Win("LEVELS", 200, 120, 80, 150, 90), L.Win("CARD", 150, 60, 30, can_hide=True)]
    out = pl.update(rows, [0] * len(rows), wins, 0)
    assert out["CARD"].hidden
    assert out["LEVELS"].shrunk and (out["LEVELS"].w, out["LEVELS"].h) == (150, 90)
    out2 = L.WindowPlacer().update([0] * 50, [0] * 50, wins, 0)
    assert not out2["CARD"].hidden and not out2["LEVELS"].shrunk and out2["LEVELS"].cover == 0


def test_window_labels_are_avoided():
    rows = [0] * 50
    lab = [0] * 50
    for r in range(0, 50):
        lab[r] = (0b1111111111 << 70)                # annotations in the upper right corner
    out = L.WindowPlacer().update(rows, lab, [L.Win("W", 200, 120, 80)], 0)
    assert out["W"].cover_labels == 0


def test_hold_time_and_hysteresis():
    pl = L.WindowPlacer(hold_ms=1500, hyst_pct=30)
    rows = top_heavy_rows()
    z = [0] * len(rows)
    w = [L.Win("W", 200, 120, 80, corners=("SE", "SW", "NE", "NW"))]
    p0 = pl.update(rows, z, w, 0)["W"]
    assert (p0.x, p0.y) != (0, 0)
    # the trace grows into the window a little (< 30 % better elsewhere): window stays
    rows2 = list(rows)
    rows2[40] |= 0b111 << 60
    p1 = pl.update(rows2, z, w, 400)["W"]
    assert (p1.x, p1.y) == (p0.x, p0.y)
    # the whole lower right corner becomes busy: much better place elsewhere, but hold time not over
    rows3 = list(rows)
    for r in range(30, 50):
        rows3[r] |= ((1 << 80) - 1) & ~((1 << 40) - 1)
    p2 = pl.update(rows3, z, w, 800)["W"]
    assert (p2.x, p2.y) == (p0.x, p0.y), "hold time not over"
    p3 = pl.update(rows3, z, w, 1700)["W"]
    assert p3.x < p0.x - 100 or p3.cover < p2.cover, "after the hold time the clearly better place is taken"
    assert p3.cover * 100 <= p2.cover * 70 or p2.cover == 0


def test_knob_event_reevaluates_at_once_with_glide():
    pl = L.WindowPlacer(hold_ms=2000, glide_frames=3)
    z = [0] * 50
    w = [L.Win("W", 200, 120, 80, corners=("SE", "SW", "NE", "NW"))]
    rows = top_heavy_rows()
    p0 = pl.update(rows, z, w, 0)["W"]
    # user turns the position knob: trace moves down into the window, event given in the same frame
    rows2 = [0] * 50
    for r in range(25, 50):
        rows2[r] = ((1 << 80) - 1) & ~((1 << 40) - 1)
    quiet = pl.update(rows2, z, w, 100)["W"]
    assert (quiet.x, quiet.y) == (p0.x, p0.y), "without an event the hold time keeps the window"
    got = pl.update(rows2, z, w, 200, event=True)["W"]
    assert got.moved, "event: re-evaluated within one frame"
    target = None
    for k in range(5):
        cur = pl.update(rows2, z, w, 300 + 30 * k)["W"]
        if k == 0:
            assert (cur.x, cur.y) != (p0.x, p0.y)
        target = cur
    assert target.cover < p0.cover + 1 and target.x < p0.x


def test_unchanged_content_is_skipped():
    pl = L.WindowPlacer()
    rows = top_heavy_rows()
    z = [0] * len(rows)
    a = pl.update(rows, z, win_set(), 0)
    assert not pl.skipped and pl.ops.total() > 0
    b = pl.update(rows, z, win_set(), 33)
    assert pl.skipped and pl.ops.total() == 0 and a == b


def test_windows_stable_over_100_noisy_records():
    st = A.AutoState()
    pl = L.WindowPlacer()
    wins = win_set()
    moves, last = 0, None
    for k in range(100):
        x = sine(seed=k, noise=2.0, amp=30, off=60)
        aset, res, _ = A.annotate_frame(x, None, 1000.0, state=st, enable=(True, False))
        out = pl.update(res.trace_rows, res.label_rows, wins, now_ms=k * 33)
        pos = {n: (w.x, w.y) for n, w in out.items()}
        if last is not None and pos != last:
            moves += 1
        last = pos
        assert all(not w.hidden for w in out.values())
    assert moves <= 1


# run-time budget
def test_budget_30ms_on_the_target():
    worst = 0.0
    scenes = [frame(square(), P100), frame(burst(), 1000.0, view=A.View(100, 3600))]
    x = S.uart_record("Hello World, this is a long line!", 115200, 1000.0, t0_ns=0.0, lo=0, hi=80, r=S.rng(8))
    scenes.append(frame(x, 1000.0, view=A.View(0, 4000)))
    tr = [(0x48, 0, [0x01, 0x60, 0xA5], True, [True] * 3)]
    sda, scl = S.i2c_record(tr, 100e3, 500.0, t0_ns=0.0, r=S.rng(9), lo=0, hi=60)
    scenes.append(A.annotate_frame(sda, scl, 500.0, view=A.View(0, 3200)))
    for _, res, _ in scenes:
        worst = max(worst, res.ops.ms())
    pl = L.WindowPlacer()
    rows = scenes[0][1]
    out = pl.update(rows.trace_rows, rows.label_rows, win_set(), 0)
    assert worst + pl.ops.ms() < 30.0
    assert worst < 10.0, f"estimate {worst:.2f} ms leaves enough margin for the analysis itself"


# (d) trigger advice
def test_trigger_square_middle_hysteresis_slope():
    x = square(duty=0.25, lo=-20, hi=60)
    a = T.advise_trigger(x, P100)
    assert a.mode == "edge" and abs(a.level_counts - 20) <= 3
    assert 2 <= a.hysteresis_counts <= 80 // 3
    assert a.slope == "rise" and not a.auto
    d = a.to_action()
    assert d["source"] == "CH1" and d["level_counts"] == a.level_counts
    a2 = T.advise_trigger(square(duty=0.75, seed=2), P100)
    assert a2.slope == "fall"


def test_trigger_hysteresis_grows_with_noise():
    quiet = T.advise_trigger(square(noise=0.5), P100)
    noisy = T.advise_trigger(square(noise=4.0, seed=3), P100)
    assert noisy.hysteresis_counts >= quiet.hysteresis_counts and noisy.hysteresis_counts >= 12


def test_trigger_sine_level_in_the_middle():
    a = T.advise_trigger(sine(amp=30, off=15), 1000.0)
    assert abs(a.level_counts - 15) <= 3 and a.mode == "edge"


def test_trigger_uart_start_bit():
    x = S.uart_record("Hello!", 115200, 1000.0, t0_ns=0.0, lo=0, hi=80, r=S.rng(8), idle_before=4)
    a = T.advise_trigger(x, 1000.0)
    assert a.slope == "fall" and abs(a.level_counts - 40) <= 6
    assert any("UART" in r for r in a.reasons)


def test_trigger_burst_start_from_the_gap():
    a = T.advise_trigger(burst(), 1000.0)
    assert a.mode == "overtime" and a.polarity == "low"
    # carrier period 40 us (gaps inside the block up to 20 us), pause 920 us
    assert 1.5 * 20e3 <= a.width_ns <= 0.8 * 920e3
    assert a.block_start_after_ns and abs(a.block_start_after_ns - (920e3 - a.width_ns)) < 30e3
    alts = {x.mode: x for x in a.alternatives}
    assert set(alts) == {"edge", "pulse"}
    e = alts["edge"]
    assert e.slope == "rise" and 380e3 <= e.holdoff_ns <= 0.95 * 1300e3
    assert a.to_action()["width_ns"] == a.width_ns


def test_trigger_dc_and_noise():
    a = T.advise_trigger(np.full(4064, 20, np.int8), P100)
    assert a.auto and a.confidence < 0.5
    n = T.advise_trigger(S.to_adc(np.zeros(4064), S.rng(2), noise=6), 1000.0)
    assert n.holdoff_ns >= T.HOLDOFF_MIN_NS


def test_trigger_pattern_holdoff_from_block_period():
    bits = [1, 0, 1, 1, 0, 0, 1, 0, 1, 1, 1, 0, 0, 1]
    x = S.packet_record(bits, 1000.0, 130e3, 100.0 * 25, lead_ns=9000.0, r=S.rng(12))
    a = T.advise_trigger(x, 100.0 * 25)
    assert T.HOLDOFF_MIN_NS <= a.holdoff_ns <= T.HOLDOFF_MAX_NS
    assert a.holdoff_ns % 10 == 0
