"""Insight engine, overlay, zoom tour and tips of otd (target/otd/insight.c, overlay.c, tour.c, tips.c; docs/insight_overlay.md).

Two levels:
* the C unit harness tools/tests/otd_insight_unit.c (sanitizer build when possible) runs the four modules on generated records: features with their
  places, the placement of the labels (no overlap with each other, with the reserved windows and with the trace pixels, checked here independently from the
  samples), lock-in, immediate re-evaluation, geometry from the struct, the zoom round trip;
* the whole host build (otd_host) over the link command 0x6e: features on the simulated signals, the display separation of CH1 / CH2 (screenshot), F1 tour and
  any key ends it, the menu entry, settings, tips shown once, nothing written to the analog stage.
"""
import os
import struct
import subprocess
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from test_otd_host import OTD_DIR, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import press  # noqa: F401
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

HERE = os.path.dirname(os.path.abspath(__file__))
CENTER = 2022
KINDS = ["period", "frequency", "pk-pk", "high level", "low level", "rise time", "fall time", "overshoot", "duty", "high pulse", "low pulse", "burst",
         "glitch", "block start", "block end", "dc level", "noise", "clipping"]
BUBBLE, BADGE, CAPTION = 0, 3, 4


# the unit harness
@pytest.fixture(scope="module")
def unit(tmp_path_factory):
    out = tmp_path_factory.mktemp("insight") / "otd_insight_unit"
    srcs = [os.path.join(HERE, "otd_insight_unit.c")] + [str(OTD_DIR / f) for f in ("insight.c", "overlay.c", "tour.c", "tips.c", "integrity.c", "intg_live.c", "intg_text.c")]
    base = ["gcc", "-DHOST", "-O1", "-g", "-Wall", "-Wextra", "-I", str(OTD_DIR), "-o", str(out)]
    san = ["-fsanitize=address,undefined", "-fno-sanitize=shift-base", "-fno-sanitize-recover=all"]
    r = subprocess.run(base + san + srcs + ["-lm"], capture_output=True, text=True)
    if r.returncode != 0:
        r = subprocess.run(base + srcs + ["-lm"], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("cannot build the insight unit harness: " + r.stderr[-300:])

    def run(*args, dump=None):
        a = [str(out)] + [str(x) for x in args]
        if dump:
            a += ["-d", str(dump)]
        p = subprocess.run(a, capture_output=True, text=True, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"))
        assert p.returncode == 0, p.stderr[-1500:]
        d = {"feats": [], "prims": [], "xf": {}, "views": [], "tipbits": [], "raw": p.stdout}
        for ln in p.stdout.splitlines():
            w = ln.split()
            if not w:
                continue
            if w[0] == "FEAT":
                name = " ".join(w[1:w.index("ch")])
                kv = dict(zip(w[w.index("ch"):][0::2], map(int, w[w.index("ch"):][1::2])))
                kv["kind"] = name
                d["feats"].append(kv)
            elif w[0] == "PRIM":
                i = w.index("text")
                kv = dict(zip(w[1:i][0::2], map(int, w[1:i][1::2])))
                kv["text"] = " ".join(w[i + 1:])
                d["prims"].append(kv)
            elif w[0] == "CH":
                d.setdefault("ch", {})[int(w[1])] = dict(zip(w[2::2], map(int, w[3::2])))
            elif w[0] == "XF":
                d["xf"][int(w[1])] = (int(w[3]), int(w[5]), int(w[7]))
            elif w[0] == "VIEWCHG":
                d["views"].append(tuple(map(int, w[1:])))
            elif w[0] == "TIPBIT":
                d["tipbits"].append((int(w[1]), int(w[2])))
            elif w[0] in ("OV", "COST"):
                d[w[0]] = dict(zip(w[1::2], map(int, w[2::2])))
            elif w[0] in ("TIPS", "VIEW", "PLANS_BEFORE_LAST", "TICKS"):
                d[w[0]] = [int(x) for x in w[1:]]
            elif w[0] == "TOUR_START":
                d["tour_start"] = int(w[1])
        return d

    return run


def feat(d, kind, ch=0):
    r = [f for f in d["feats"] if f["kind"] == kind and f["ch"] == ch]
    return r[0] if r else None


def rects(d):
    return [p for p in d["prims"] if p["type"] in (BUBBLE, BADGE, CAPTION)]


def overlap(a, b):
    w = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    h = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return w > 0 and h > 0


def trace_pixels(path, d, gw=640, gh=400, nch=2):
    """per channel and pixel column the (lowest, highest) trace row after the display transform of the harness (an affine map read from XF)"""
    smp = np.fromfile(path, dtype=np.int8).reshape(2, 4064).astype(int)
    span = gw * 5
    start = CENTER - span // 2
    out = []
    for c in range(nch):
        y0, y1, y2 = d["xf"][c]                      # rows the harness maps the raw rows 100, 200 and 300 to
        slope = (y2 - y0) / 200.0
        lo = np.zeros(gw, int)
        hi = np.zeros(gw, int)
        for x in range(gw):
            ys = [y1 + (gh // 2 - 2 * int(v) - 200) * slope for v in smp[c, start + x * 5:start + x * 5 + 6]]
            lo[x], hi[x] = int(min(ys)), int(max(ys))
        out.append((lo, hi))
    return out


def assert_clear(d, traces, gw=640, gh=400, reserved=(), chans=(0,)):
    """no label rectangle touches a trace pixel, a reserved window or another label; everything lies inside the grid"""
    R = rects(d)
    for i, a in enumerate(R):
        assert a["x"] >= 0 and a["y"] >= 0 and a["x"] + a["w"] <= gw and a["y"] + a["h"] <= gh, ("outside the grid", a)
        for b in R[i + 1:]:
            assert not overlap(a, b), ("labels overlap", a, b)
        for r in reserved:
            assert not overlap(a, {"x": r[0], "y": r[1], "w": r[2], "h": r[3]}), ("label over a reserved window", a, r)
        for c in chans:
            lo, hi = traces[c]
            for x in range(max(0, a["x"] + 1), min(gw, a["x"] + a["w"] - 1)):
                assert hi[x] < a["y"] + 1 or lo[x] > a["y"] + a["h"] - 2, ("label over the trace", a, c, x, int(lo[x]), int(hi[x]))


# insight: features
def test_square_features(unit):
    d = unit("sq:100:50:3:-50:50")                                      # 100 samples of 100 ns, +-50 counts of 40 mV, rise 3 samples
    assert d["ch"][0]["digital"] == 1 and d["ch"][0]["lvl_hi"] == 50 and d["ch"][0]["lvl_lo"] == -50
    f = feat(d, "period")
    assert f["value"] == pytest.approx(10_000_000, rel=0.01) and f["conf"] >= 50           # 10 us in ps
    assert feat(d, "frequency")["value"] == pytest.approx(100_000_000, rel=0.01)           # 100 kHz in mHz
    assert feat(d, "high level")["value"] == 2_000_000 and feat(d, "low level")["value"] == -2_000_000        # +-2 V in uV
    assert feat(d, "high pulse")["value"] == pytest.approx(5_000_000, rel=0.02)
    assert feat(d, "duty")["value"] == pytest.approx(500, abs=15)
    assert feat(d, "rise time")["value"] == pytest.approx(0.8 * 3 * 100_000, rel=0.25)    # 10..90 % of a 3 sample ramp
    f = feat(d, "period")
    assert (f["x1"] - f["x0"]) / 16 == pytest.approx(100, abs=1), "the arrow spans one period (1/16 sample units)"
    assert all(f["stable"] >= 2000 for f in d["feats"]), "stable_ms follows the age of the values"
    assert d["COST"]["insight"] < 4000, "budget: 4 ms per record"


def test_sine_has_no_edge_features_but_levels_and_noise_is_not_invented(unit):
    d = unit("sine:250:-75:75")
    assert d["ch"][0]["digital"] == 0
    assert feat(d, "high level")["value"] == 3_000_000 and feat(d, "low level")["value"] == -3_000_000
    assert feat(d, "period")["value"] == pytest.approx(25_000_000, rel=0.02)
    assert feat(d, "noise") is None, "a clean quantised sine has no noise"
    assert feat(d, "clipping") is None


def test_noise_is_measured(unit):
    d = unit("sine:250:-75:75", "-n", 4)                                # uniform +-4 counts: sigma 2.6
    f = feat(d, "noise")
    assert f and 20 <= f["aux"] <= 40, f
    d = unit("dc:10", "-n", 3)
    assert d["ch"][0]["flat"] == 1, "a swing that is only noise is flat"


def test_burst_block_start_and_end(unit):
    d = unit("burst:12:20:1500:-40:40")                                 # 20 cycles of 12 samples starting at sample 1500
    b = feat(d, "burst")
    assert b["aux"] == 40 and b["x0"] / 16 == pytest.approx(1500, abs=2) and b["x1"] / 16 == pytest.approx(1500 + 234, abs=3)
    assert feat(d, "block start")["x0"] == b["x0"] and feat(d, "block end")["x0"] == b["x1"]
    assert b["value"] == pytest.approx(234 * 100_000, rel=0.02)


def test_glitch(unit):
    d = unit("glitch:60:-40:40:2000:2")
    g = feat(d, "glitch")
    assert g and g["value"] == pytest.approx(2 * 100_000, rel=0.35) and g["x0"] / 16 == pytest.approx(2000, abs=2)
    assert feat(unit("sq:60:50:2:-40:40"), "glitch") is None, "regular pulses are no glitches"


def test_dc_and_clipping(unit):
    d = unit("dc:30")
    f = feat(d, "dc level")
    assert d["ch"][0]["flat"] == 1 and f["value"] == 1_200_000
    d = unit("sq:100:50:3:-127:127")
    c = feat(d, "clipping")
    assert c and c["flags"] & 8 and c["conf"] >= 80


# overlay: placement
@pytest.mark.parametrize("name,args,res,chans", [
    ("square", ("sq:100:50:3:-50:50",), (), (0,)),
    ("sine", ("sine:250:-75:75",), (), (0,)),
    ("two", ("sine:250:-75:75", "sq:80:30:2:-60:60"), (), (0, 1)),
    ("burst", ("burst:12:20:1500:-40:40",), (), (0,)),
    ("glitch+window", ("glitch:60:-40:40:2000:2", "-r", "440,300,200,100"), ((440, 300, 200, 100),), (0,)),
    ("full", ("sine:250:-60:60", "sq:100:30:2:-50:50", "-m", "2"), (), (0, 1)),
])
def test_no_overlap_anywhere(unit, tmp_path, name, args, res, chans):
    dump = tmp_path / "rec.bin"
    d = unit(*args, dump=dump)
    assert d["OV"]["overlap"] == 0, "the self check of the engine"
    assert len(rects(d)) >= 3, name
    assert_clear(d, trace_pixels(dump, d), reserved=res, chans=chans)


def test_separation_in_display_space(unit, tmp_path):
    dump = tmp_path / "rec.bin"
    d = unit("sine:250:-75:75", "sq:80:30:2:-60:60", dump=dump)       # both centred at zero: they overlap
    assert d["OV"]["sep"] == 1
    traces = trace_pixels(dump, d)
    top0, bot0 = traces[0][0].min(), traces[0][1].max()
    top1, bot1 = traces[1][0].min(), traces[1][1].max()
    assert bot0 < top1, ("CH1 must be above CH2 with no overlap", (top0, bot0), (top1, bot1))
    d1 = unit("sine:250:-75:75", "sq:80:30:2:-60:60", "-A", "0")
    assert d1["OV"]["sep"] == 0 and d1["xf"][0] == (100, 200, 300), "AUTO off: identity, nothing moved (annotations only describe)"
    d2 = unit("sine:250:-75:75", "sq:80:30:2:-60:60", "-m", "2", "-A", "0")
    assert d2["OV"]["sep"] == 0 and d2["xf"][0] == (100, 200, 300), "annotate FULL without AUTO: still nothing moves"
    d3 = unit("sine:250:-75:75", "sq:80:30:2:-60:60", "-m", "0", "-A", "1")
    assert d3["OV"]["sep"] == 1, "AUTO LAYOUT separates the channels whether or not the annotations are on"
    dc = unit("sine:250:-75:75", "sq:80:30:2:-60:60", "-c")             # cursors on: the display stays true to the cursors
    assert dc["OV"]["sep"] == 0


def test_single_channel_that_fills_the_grid_is_shrunk_for_room(unit):
    d0 = unit("sq:100:50:3:-100:100", "-A", "0")
    assert d0["OV"]["sep"] == 0 and d0["xf"][0] == (100, 200, 300), "no AUTO: the curve stays as it is"
    d = unit("sq:100:50:3:-100:100")                                      # 400 px: the whole grid
    assert d["OV"]["sep"] == 1
    y0, y1, y2 = d["xf"][0]
    assert y2 - y1 == pytest.approx(100 * 0.8 * 1.0, abs=25), "about 80 % around the middle"


def test_annotate_off_draws_no_labels(unit):
    d = unit("sq:100:50:3:-50:50", "-m", "0")
    assert [p for p in d["prims"] if p["type"] == BUBBLE] == [] and d["OV"]["lines"] == 0


def test_auto_shows_less_than_full(unit):
    a = unit("sq:100:50:3:-50:50", "-m", "1")
    f = unit("sq:100:50:3:-50:50", "-m", "2")
    ta = " | ".join(p["text"] for p in a["prims"] if p["type"] == BUBBLE)
    tf = " | ".join(p["text"] for p in f["prims"] if p["type"] == BUBBLE)
    assert "tr " not in ta and "tf " not in ta and ("tr " in tf or "tf " in tf), (ta, tf)
    assert len(f["prims"]) >= len(a["prims"])


def test_geometry_comes_from_the_struct(unit, tmp_path):
    d = unit("sq:40:50:2:-50:50", "-g", "320,200")
    assert rects(d), "labels on a half size grid"
    for p in rects(d):
        assert 0 <= p["x"] and p["x"] + p["w"] <= 320 and 0 <= p["y"] and p["y"] + p["h"] <= 200, p
    R = rects(d)
    for i, a in enumerate(R):
        for b in R[i + 1:]:
            assert not overlap(a, b)
    assert d["OV"]["overlap"] == 0


def test_lock_in_and_no_replan_storm(unit):
    a = unit("sq:100:50:3:-50:50", "-t", 100)
    b = unit("sq:100:50:3:-50:50", "-t", 160)
    key = lambda d: sorted((p["key"], p["type"], p["x"], p["y"], p["w"], p["h"]) for p in d["prims"] if p["type"] in (0, 1, 2))
    assert key(a) == key(b), "a placement stays where it is while nothing changes"
    assert b["OV"]["plans"] <= 12, "re-evaluation is rare on a static signal (lock 1.5 s)"


def test_knob_or_window_changes_replan_at_once(unit):
    before = unit("sq:100:50:3:-50:50", "-t", 40)
    after = unit("sq:100:50:3:-50:50", "-t", 41, "-R", "40,0,0,640,200")        # at the last step a window opens over the top half
    assert after["OV"]["plans"] == before["OV"]["plans"] + 1, "the very next evaluation plans again"
    for p in rects(after):
        assert not overlap(p, {"x": 0, "y": 0, "w": 640, "h": 200}), ("moved out of the new window at once", p)


# tour and tips (unit level)
def test_tour_round_trip_returns_to_the_full_view(unit):
    d = unit("sq:100:50:3:-50:50", "-T", "-t", 800)
    assert d["tour_start"] == 1
    v = d["views"]
    assert v[0][1:] == (422, 3200)
    zoomed = [x for x in v if x[2] < 3200]
    assert zoomed and min(x[2] for x in zoomed) >= 48
    assert v[-1][1:] == (422, 3200) and d["VIEW"] == [422, 3200], "back to the same view"
    spans = [x[2] for x in v[:8]]
    assert spans[1] > spans[2] > spans[3] or spans[1] > spans[2], "the zoom animates over several frames"


def test_tips_once_one_at_a_time(unit):
    d = unit("sq:100:50:3:-50:50", "-t", 700)
    bits = d["tipbits"]
    assert bits, "a tip was shown"
    seen = 0
    last = -1000
    for step, b in bits:
        new = b & ~seen
        assert bin(new).count("1") == 1, "one tip at a time"
        assert (b & seen) == seen, "a seen tip stays seen"
        assert step - last >= 90 or last < 0, "a pause between two tips"
        seen, last = b, step
    d2 = unit("sq:100:50:3:-50:50", "-t", 1400)
    assert len(d2["tipbits"]) <= 6


# the whole thing over the link
def dump(c):
    r = c.request(0x43, 0x6e, b"\x00")
    d = {"mode": r[3], "tour": r[4], "tour_step": r[5], "tour_steps": r[6], "sep": r[7], "lines": r[8], "badges": r[9], "dropped": r[10], "tips_on": r[11]}
    (d["cost_us"], d["cost_max"], d["cost_avg"], d["ov_cost"], d["ov_cost_max"], d["plans"], d["gen"], d["overlap"], d["tips_seen"]) = struct.unpack("<IIIIIIIiI", r[12:48])
    d["view"] = struct.unpack("<HH", r[48:52])
    d["xf"] = [struct.unpack("<BHh", r[52 + 5 * i:57 + 5 * i]) for i in range(2)]
    d["tourbadge"] = r[62]
    o, feats, prims = 64, [], []
    for _ in range(r[1]):
        k, ch, conf, fl = r[o:o + 4]
        y, y2, x0, x1, v, unc, st, aux = struct.unpack("<hhiiqIII", r[o + 4:o + 36])
        feats.append(dict(kind=KINDS[k], ch=ch, conf=conf, flags=fl, y=y, y2=y2, x0=x0, x1=x1, value=v, unc=unc, stable=st, aux=aux))
        o += 36
    for _ in range(r[2]):
        t, col, font, key, prio, dash = r[o:o + 6]
        x, y, w, h = struct.unpack("<hhhh", r[o + 6:o + 14])
        prims.append(dict(type=t, col=col, key=key, prio=prio, x=x, y=y, w=w, h=h, text=r[o + 14:o + 86].split(b"\0")[0].decode("utf-8", "replace")))
        o += 86
    d["feats"], d["prims"] = feats, prims
    return d


def fk(d, kind, ch=0):
    r = [f for f in d["feats"] if f["kind"] == kind and f["ch"] == ch]
    return r[0] if r else None


def enable(c, mode=1):
    """the other otd tests run with the insight features off (the host build starts with them off unless OTD_INSIGHT=1: stable pictures for the other tests); here they are switched on like the device default"""
    assert c.request(0x43, 0x6e, bytes([1, mode])) == b"\x00"
    assert c.request(0x43, 0x6e, bytes([3, 1])) == b"\x00"
    assert c.request(0x43, 0x6e, bytes([4, 1])) == b"\x00"
    return c


def ready(c, kind="period", ch=0, timeout=10):
    return wait_for(lambda: (d := dump(c)) and fk(d, kind, ch) and fk(d, kind, ch)["stable"] > 800 and d["plans"] > 1 and d, timeout=timeout)


def test_link_features_on_the_simulated_signals(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine", "-2", "square"))
    enable(c)
    d = ready(c)
    assert d, "no stable period feature"
    f = fk(d, "frequency")
    assert f["value"] == pytest.approx(10_000_000, rel=0.002) and f["unc"] < f["value"] // 100, "10 kHz with its uncertainty"
    assert fk(d, "pk-pk")["conf"] >= 70 and fk(d, "pk-pk")["value"] in range(5_800_000, 6_200_000)
    assert d["mode"] == 1 and d["overlap"] == 0 and d["cost_avg"] < 4000, d
    texts = [p["text"] for p in d["prims"] if p["type"] == BUBBLE]
    assert any("T " in t or "us" in t for t in texts), texts
    print("insight cost: avg %d us, max %d us; overlay plan: %d us (host build)" % (d["cost_avg"], d["cost_max"], d["ov_cost_max"]))


def test_traces_do_not_overlap_on_screen_and_hardware_is_untouched(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine", "-2", "square"))
    enable(c)
    assert c.request(0x43, 0x6e, bytes([1, 0])) == b"\x00"                  # annotate off: the true positions
    time.sleep(0.6)
    sh0 = c.shadow()
    fb0 = np.asarray(c.screenshot()).copy()
    assert c.request(0x43, 0x6e, bytes([1, 1])) == b"\x00"                  # annotate auto
    time.sleep(1.0)
    assert dump(c)["sep"] == 0, "annotations alone never move a trace: the separation needs AUTO"
    assert c.request(0x43, 0x6e, bytes([24, 1]))[1] == 1                    # AUTO 1 LAYOUT (what the first AUTOSET press does)
    d = wait_for(lambda: (dd := dump(c)) and dd["sep"] and dd["xf"][0][0] and dd["xf"][1][0] and dd)
    assert d, "CH1 and CH2 overlap at the true position: separated in the display"
    assert d["xf"][0][2] < 0 < d["xf"][1][2], "CH1 up, CH2 down"
    time.sleep(0.8)
    fb1 = np.asarray(c.screenshot()).copy()
    assert c.shadow() == sh0, "no register of the analog stage was written"
    def ext(fb, col, tol=40):
        reg = fb[40:430, 16:652].astype(int)
        dd = (((reg >> 11) & 31) - (col >> 11)) ** 2 * 64 + ((((reg >> 5) & 63) - ((col >> 5) & 63)) ** 2) * 16 + ((reg & 31) - (col & 31)) ** 2 * 64
        ys = np.nonzero((dd < 700).sum(axis=1) > 3)[0]
        return (int(ys.min()), int(ys.max())) if len(ys) else None
    ch1 = (0xFF >> 3) << 11 | (0xD4 >> 2) << 5 | (0x3B >> 3)
    ch2 = (0x22 >> 3) << 11 | (0xD3 >> 2) << 5 | (0xEE >> 3)
    e0, e1 = ext(fb0, ch1), ext(fb0, ch2)
    s1, s2 = ext(fb1, ch1), ext(fb1, ch2)
    assert e0 and e1 and s1 and s2
    assert e0[1] > e1[0] and e1[1] > e0[0], "sanity: at the true position the traces overlap"
    assert s1[1] < s2[0], ("CH1 above CH2 on the screen", s1, s2)


def test_label_and_line_pixels_reach_the_screen(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    enable(c)
    d = ready(c)
    assert d
    bub = [p for p in d["prims"] if p["type"] == BUBBLE]
    assert bub
    c.request(0x43, 0x6e, bytes([1, 0]))
    time.sleep(0.7)
    off = np.asarray(c.screenshot()).copy()
    c.request(0x43, 0x6e, bytes([1, 1]))
    assert ready(c)
    time.sleep(0.6)
    on = np.asarray(c.screenshot()).copy()
    p = bub[0]
    reg = (slice(36 + p["y"], 36 + p["y"] + p["h"]), slice(14 + p["x"], 14 + p["x"] + p["w"]))
    assert (on[reg] != off[reg]).mean() > 0.3, "the label is drawn at its place"
    assert (on[36:436, 14:654] != off[36:436, 14:654]).any()


def test_f1_tour_and_any_key_ends_it(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square:100000:50"))
    enable(c)
    assert ready(c, "period") or ready(c, "rise time"), "nothing to tour"
    assert c.ui_key(K["FN-1"]) == 0                                          # F1 with the menu closed: the tour, not the menu
    d = wait_for(lambda: (dd := dump(c)) and dd["tour"] and dd)
    assert d and c.status()["menu_page"] == -1 and d["tour_steps"] >= 1
    zoomed = wait_for(lambda: (dd := dump(c)) and dd["view"][1] < 3200 and dd, timeout=4)
    assert zoomed, "the view zooms to a feature"
    assert c.ui_key(K["HZ-TBADD"]) == 0     # any other key ends it
    d = dump(c)
    assert d["tour"] == 0 and d["view"] == (CENTER - 1600, 3200), "ended cleanly: the full view is back"
    press(c, "FN-1")                                                         # the physical F1 key does the same
    assert wait_for(lambda: dump(c)["tour"], timeout=3)
    press(c, "FN-1")                                                         # F1 again ends it
    assert wait_for(lambda: not dump(c)["tour"], timeout=3)
    assert dump(c)["view"][1] == 3200


def test_tour_badge_in_idle_and_setting(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square:100000:50"))
    enable(c)
    d = wait_for(lambda: (dd := dump(c)) and dd["badges"] & 1 and dd, timeout=24)          # the welcome hint goes first (about 12 s), and the features it waits for come after the calm phase of 3 s
    assert d, "F1 > TOUR shows when the scope is idle and has found something"
    assert wait_for(lambda: any(p["type"] == BADGE and p["text"] == "F1 > TOUR" for p in dump(c)["prims"]), timeout=3), "the badge is placed at the right edge"
    assert c.request(0x43, 0x6e, bytes([4, 0])) == b"\x00"
    assert wait_for(lambda: not dump(c)["badges"] & 1, timeout=3), "the badge can be switched off"


def test_menu_entry_annotate_cycles_and_persists(spawn, monkeypatch):
    monkeypatch.setenv("OTD_INSIGHT", "1")                                   # the device default: Auto
    c, d0 = spawn(args=("-t", "14", "-1", "sine"), files={})
    assert dump(c)["mode"] == 1, "the default is Auto"
    c.ui_key(K["MENU-DISPLAY"])
    assert c.status()["menu_page"] == 3
    press(c, "FN-6")                                                         # MODE: the second column, entries 5 .. 9
    press(c, "FN-4")                                                         # row 3 of the second column = entry 8: ANNOTATE
    assert wait_for(lambda: dump(c)["mode"] == 2, timeout=3), "Auto -> Full"
    press(c, "FN-4")
    assert wait_for(lambda: dump(c)["mode"] == 0, timeout=3), "Full -> Off"
    press(c, "FN-4")
    assert wait_for(lambda: dump(c)["mode"] == 1, timeout=3), "Off -> Auto"
    press(c, "FN-4")                                                         # Full: saved
    assert wait_for(lambda: dump(c)["mode"] == 2, timeout=3)
    c.request(0x43, 0x7e)
    time.sleep(1.0)
    assert "annot=2" in (d0 / "settings.cfg").read_text()


def test_tips_are_shown_once_and_remembered(spawn, tmp_path):
    c, d0 = spawn(args=("-t", "14", "-1", "square:100000:50"))
    enable(c)
    d = wait_for(lambda: (dd := dump(c)) and dd["tips_seen"] and dd, timeout=20)
    assert d, "a tip was shown"
    seen = d["tips_seen"]
    c.request(0x43, 0x7e)
    time.sleep(1.0)
    cfg = (d0 / "settings.cfg").read_text()
    assert "tips=%d" % seen in cfg or "tips=" in cfg
    c2, _ = spawn(args=("-t", "14", "-1", "square:100000:50"), d=d0)
    enable(c2)
    d2 = dump(c2)
    assert d2["tips_seen"] & seen == seen, "the seen flags come back from settings.cfg"
    assert c2.request(0x43, 0x6e, bytes([2])) == b"\x00" and dump(c2)["tips_seen"] == 0


def test_help_page_lists_the_tips(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    enable(c)
    time.sleep(0.5)
    area = (slice(48, 424), slice(34, 634))
    c.ui_key(K["CT-HELP"])
    time.sleep(0.4)
    keys = np.asarray(c.screenshot()).copy()
    press(c, "FN-7")                                                         # the 7th tab of the help: TIPS
    time.sleep(0.4)
    tips = np.asarray(c.screenshot()).copy()
    assert (tips[area] != keys[area]).mean() > 0.01, "the TIPS page replaced the KEYS page"
    text_px = (tips[60:330, 40:620] != tips[60:330, 40:41]).sum()
    assert text_px > 2000, "the page has text lines"


def test_cost_is_reported(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine", "-2", "square"))
    enable(c)
    d = ready(c)
    assert d and 0 < d["cost_avg"] < 4000 and d["ov_cost_max"] < 20000, d


def test_reference_follows_the_display_separation(spawn):
    """a reference of the live signal is drawn with the same display mapping as the live trace (ghost image of CH1 / CH2 at the true position
    otherwise): with the separation active, showing the reference of the same signal does not add any visible pixel"""
    c, _ = spawn(args=("-t", "14", "-1", "square:1000:50", "-2", "square:1000:50"))
    enable(c)
    c.request(0x43, 0x6e, bytes([24, 1]))                                   # AUTO 1 LAYOUT: the separation needs AUTO now
    d = wait_for(lambda: (dd := dump(c)) and dd["sep"] and dd["xf"][0][0] and dd["xf"][1][0] and dd)
    assert d, "the separation is active (CH1 and CH2 overlap at the true position)"
    time.sleep(1.0)
    assert c.config(mode=1) == 0                                            # stop: a still picture
    time.sleep(0.8)
    base = np.asarray(c.screenshot()).copy()[36:436, 14:654]
    assert c.request(0x43, 0x78, bytes([1, 0]) + struct.pack("<H", 0))[0] == 0      # R1 <- the live record (both channels)
    time.sleep(0.8)
    with_ref = np.asarray(c.screenshot()).copy()[36:436, 14:654]
    diff = with_ref != base
    diff[:130, :460] = False                                                # the command ticker
    assert diff.sum() < 60, "the reference lies exactly behind the live traces: %d pixels differ (ghost images at the true position)" % diff.sum()
    # the same after the separation changes: switch it off and on again
    c.request(0x43, 0x6e, bytes([24, 0]))
    time.sleep(0.6)
    c.request(0x43, 0x6e, bytes([24, 1]))
    assert wait_for(lambda: (dd := dump(c)) and dd["sep"] and dd["xf"][0][0] and dd)
    time.sleep(0.8)
    again = np.asarray(c.screenshot()).copy()[36:436, 14:654]
    dd_ = (again != with_ref)
    dd_[:130] = False
    dd_[370:400, :330] = False                                               # the notice line (AUTO 1/3 LAYOUT) lives 3.5 s
    dd_[374:400, 230:570] = False                                            # the welcome tip may come up in the meantime
    assert dd_.sum() < 60, "same picture after the mapping changed"
