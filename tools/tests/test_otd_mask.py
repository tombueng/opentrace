"""otd mask test pass / fail (mask.c, 0x79 MASK, menu page Mask, STATUS extension, Scope.mask_*; host simulation, the same C code as on the device):
pass with the same signal, fail with a changed one (source change with 0x69), the tolerance band in counts and samples, the actions stop / count / log
(file mask.csv), time base mismatch, every n-th record, restart with the saved setting, robustness."""
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from opentrace import Scope
from opentrace.transport import SimTransport, TransportError
from test_otd_history import fill, hist, info, live_ch, samples  # noqa: F401
from test_otd_host import ASSETS, NSAMP, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_measure import spawn  # noqa: F401  (fixture: a device in its own directory, OTD_TMP set)
from test_otd_ref import DevTransport, ref, slot_info
from test_otd_ui import AMBER, count, wait_for

COUNT, STOP, LOG = 0, 1, 2
SINE = "sine:10000:60"


def mask(c, op, *args, fmt=""):
    return c.request(0x43, 0x79, bytes([op]) + struct.pack("<" + fmt, *args))


def mset(c, slot=0, chan=1, x=4, y=4, action=COUNT, min_n=0, max_out=None):
    if max_out is None:                                                 # the payload without the byte: the default (4)
        return mask(c, 0, slot, chan, x, y, action, min_n, fmt="BBBHBB")
    return mask(c, 0, slot, chan, x, y, action, min_n, max_out, fmt="BBBHBBB")


def minfo(c):
    r = mask(c, 2)
    assert r[0] == 0 and len(r) == 17
    d = dict(zip(("on", "state", "slot", "chan", "x"), r[1:6]))
    d["y"], = struct.unpack_from("<H", r, 6)
    d["action"], d["min_n"], d["nth"], d["tb_ok"] = r[8:12]
    d["cost"], = struct.unpack_from("<I", r, 12)
    d["max_out"] = r[16]
    return d


def mstat(c, reset=0):
    r = mask(c, 3, reset, fmt="B")
    assert r[0] == 0 and len(r) == 1 + 1 + 40 + 2 + 8
    d = {"state": r[1]}
    keys = ("pass", "fail", "skipped", "notb", "rate", "dev", "ms", "seq", "rows", "dropped")
    d.update(zip(keys, struct.unpack_from("<10I", r, 2)))
    d["pending"], = struct.unpack_from("<H", r, 42)
    d["last_viol"], d["max_viol"] = struct.unpack_from("<II", r, 44)
    return d


def running(c):
    return wait_for(lambda: c.status()["frames"] > 3, 10)


def ready(spawn, source=SINE, env=None, d=None, args=("-t", "14"), store=True):
    c, d, sc = spawn((*args, "-1", source), env, d)
    running(c)
    if store:
        assert ref(c, 1, 0, 0, fmt="BH")[0] == 0                       # R1 <- the live record
    return c, d, sc


def test_pass_with_the_same_signal(spawn):
    c, d, sc = ready(spawn)
    r = mset(c, 0, 1, 4, 4, COUNT)
    assert r[0] == 0
    i = minfo(c)
    assert (i["on"], i["state"], i["slot"], i["chan"], i["x"], i["y"], i["action"], i["tb_ok"]) == (1, 1, 0, 1, 4, 4, COUNT, 1)
    assert wait_for(lambda: mstat(c)["pass"] >= 30, 10)
    s = mstat(c)
    assert s["fail"] == 0 and s["state"] == 1 and s["rate"] == 0 and s["notb"] == 0
    st = c.request(0x43, 0x71)
    assert len(st) == 318 and st[217] == 1
    p, f = struct.unpack_from("<II", st, 218)
    assert f == 0 and p >= s["pass"] and st[226] == 1 and st[227] == 1
    assert info(c)["hits"] == 0, "nothing marked in the history"
    assert 0 < i["cost"] or minfo(c)["cost"] > 0


def test_fail_when_the_signal_changes_and_the_band(spawn):
    c, d, sc = ready(spawn, SINE)
    assert mset(c, 0, 1, 4, 4, COUNT)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10)
    assert c.set_src(0, "square:1000:60") == 0                           # another signal on CH1
    assert wait_for(lambda: mstat(c)["fail"] >= 10, 10)
    s = mstat(c)
    assert s["dev"] > 4 and s["rate"] > 0 and s["state"] == 1 and s["seq"] > 0
    # the band: a sine of 52 counts (8 less than the reference) is inside +-12, outside +-4
    assert c.set_src(0, "sine:10000:52") == 0
    assert mset(c, 0, 1, 12, 4, COUNT)[0] == 0
    time.sleep(0.4)
    mstat(c, 1)
    assert wait_for(lambda: mstat(c)["pass"] >= 20, 10) and mstat(c)["fail"] == 0
    assert mset(c, 0, 1, 3, 4, COUNT)[0] == 0
    assert wait_for(lambda: mstat(c)["fail"] >= 10, 10) and mstat(c)["dev"] >= 1
    # only the channel that is selected counts: CH2 changes, CH1 (selected) is the reference signal again
    assert c.set_src(0, SINE) == 0
    assert mset(c, 0, 1, 4, 4, COUNT)[0] == 0
    time.sleep(0.4)
    assert c.set_src(1, "square:1000:60") == 0
    time.sleep(0.4)
    mstat(c, 1)
    assert wait_for(lambda: mstat(c)["pass"] >= 15, 10) and mstat(c)["fail"] == 0
    assert mset(c, 0, 3, 4, 4, COUNT)[0] == 0                            # both channels: the CH2 reference was another signal
    assert wait_for(lambda: mstat(c)["fail"] >= 5, 10)
    assert mset(c, 0, 2, 4, 4, COUNT)[0] == 0                            # CH2 only: its reference (taken before the change) differs now
    assert wait_for(lambda: mstat(c)["fail"] >= 5, 10)


def test_horizontal_tolerance(spawn):
    """1010 Hz instead of 1000 Hz: the edges of the record sit about 12 samples later than in the reference"""
    c, d, sc = ready(spawn, "square:1000:60")
    for y, fails in ((16, False), (4, True), (30, False), (0, True)):
        assert c.set_src(0, "square:1000:60") == 0
        assert mset(c, 0, 1, 2, y, COUNT)[0] == 0
        time.sleep(0.3)
        mstat(c, 1)                                                      # (a record of the old source may still have been in flight)
        assert wait_for(lambda: mstat(c)["pass"] >= 10, 10) and mstat(c)["fail"] == 0
        assert c.set_src(0, "square:1010:60") == 0
        time.sleep(0.3)
        mstat(c, 1)
        if fails:
            assert wait_for(lambda: mstat(c)["fail"] >= 5, 10), y
        else:
            assert wait_for(lambda: mstat(c)["pass"] >= 15, 10) and mstat(c)["fail"] == 0, y


def test_action_stop_shows_the_fail_record(spawn):
    c, d, sc = ready(spawn)
    assert mset(c, 0, 1, 4, 4, STOP)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10)
    assert c.set_src(0, "square:1000:60") == 0
    assert wait_for(lambda: c.status()["mode"] == 1, 10), "the device stops at the first fail"
    s = mstat(c)
    assert s["state"] == 2 and s["fail"] == 1 and minfo(c)["state"] == 2 and c.request(0x43, 0x71)[217] == 2
    n = info(c)
    assert n["hits"] == 1 and n["view"] == 0
    assert hist(c, 2, n["count"], fmt="H")[-5] == 1, "the fail record is the newest one of the history and flagged"
    assert (samples(c, n["count"], 0) == live_ch(c)[0]).all(), "the display shows the fail record"
    assert not (live_ch(c)[0] == read_ref0(c)).all()
    time.sleep(0.6)
    assert mstat(c)["fail"] == 1, "stopped: no further records are tested"
    # RUN: the test goes on, the next fail stops again
    assert c.config(mode=0) == 0
    assert wait_for(lambda: c.status()["mode"] == 1, 10) and mstat(c)["fail"] == 2
    # back to the good signal: it keeps passing
    assert c.set_src(0, SINE) == 0
    assert mask(c, 3, 1, fmt="B")[0] == 0
    assert c.config(mode=0) == 0
    time.sleep(0.5)
    p0 = mstat(c)["pass"]
    assert wait_for(lambda: mstat(c)["pass"] > p0 + 10) and c.status()["mode"] == 0 and mstat(c)["fail"] == 0


def read_ref0(c):
    from test_otd_ref import read_ref
    return read_ref(c, 0, 0)


def test_action_count_marks_the_history_and_the_hit_list(spawn):
    c, d, sc = ready(spawn)
    assert mset(c, 0, 1, 4, 4, COUNT)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10)
    assert c.set_src(0, "square:1000:60") == 0
    assert wait_for(lambda: mstat(c)["fail"] >= 20, 10)
    assert c.set_src(0, SINE) == 0
    time.sleep(0.5)
    assert c.config(mode=1) == 0
    time.sleep(0.3)
    s, n = mstat(c), info(c)
    assert s["fail"] >= 20 and 0 < n["hits"] <= s["fail"] + 1
    # the hit list holds fail records only (square), the history flags them
    r = hist(c, 7, 0, fmt="B")
    assert r[0] == 0 and r[7] > 0, "listed"
    r = hist(c, 7, 1, 1, fmt="BH")
    assert r[0] == 0
    smp = hist(c, 7, 2, 1, 0, 0, 4064, fmt="BHBHH")
    hit = np.frombuffer(smp[8:], dtype=np.int8)
    refc = read_ref0(c)
    assert (np.abs(hit.astype(int) - refc.astype(int)) > 8).sum() > 100, "it is a square wave, the reference is a sine"
    marks = [p for p in range(1, n["count"] + 1) if hist(c, 2, p, fmt="H")[-5] == 1]
    assert len(marks) == n["hits"] and len(marks) >= 15
    assert c.status()["mode"] == 1 and s["state"] == 1


def test_action_log_writes_mask_csv(spawn):
    c, d, sc = ready(spawn, env={"OTD_MASK_FLUSH_MS": "100"})
    assert mset(c, 0, 1, 4, 4, LOG)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10)
    assert not (d / "mask.csv").exists(), "nothing is written while nothing fails"
    t0 = c.request(0x43, 0x71)
    assert c.set_src(0, "square:1000:60") == 0
    assert wait_for(lambda: mstat(c)["fail"] >= 12, 10)
    assert c.set_src(0, SINE) == 0
    time.sleep(0.5)
    s = mstat(c)
    assert wait_for(lambda: (d / "mask.csv").exists(), 5)
    time.sleep(0.4)
    rows = [ln for ln in (d / "mask.csv").read_text().splitlines()]
    assert rows[0] == "t_ms,rec_seq,fail_no,chan,first_sample,dev_counts,violations"
    data = [list(map(int, ln.split(","))) for ln in rows[1:]]
    s = mstat(c)
    assert len(data) == s["rows"] and s["rows"] >= 12 and s["pending"] == 0
    assert [r[2] for r in data] == list(range(1, len(data) + 1)), "fail numbers count up"
    assert all(r[3] == 1 and r[5] > 4 and r[6] > 0 for r in data) and all(-1600 <= r[4] < 1600 for r in data)
    assert [r[0] for r in data] == sorted(r[0] for r in data)
    # the same through the link (0x79 op 4) and the Python API
    r = sc.mask_log_read()
    assert r.decode().splitlines()[:len(rows)] == rows
    assert len(sc.mask_log_rows()) == len(data)
    assert mask(c, 4, 0, 10, fmt="IH")[0] == 0 and mask(c, 4, 0, 2001, fmt="IH") == b"\x01"
    assert mask(c, 4, 0xFFFFFFFF, 10, fmt="IH")[0] == 0 and len(mask(c, 4, 0xFFFFFFFF, 10, fmt="IH")) == 9
    # the file never grows past its limit (flash): rows beyond it are dropped and counted
    c2, d2, _ = ready(spawn, env={"OTD_MASK_FLUSH_MS": "50", "OTD_MASK_MAX": "600"})
    assert mset(c2, 0, 1, 4, 4, LOG)[0] == 0
    assert c2.set_src(0, "square:1000:60") == 0
    assert wait_for(lambda: mstat(c2)["dropped"] > 5, 10)
    time.sleep(0.3)
    assert 0 < (d2 / "mask.csv").stat().st_size <= 600


def test_time_base_mismatch_is_not_tested(spawn):
    c, d, sc = ready(spawn)
    assert mset(c, 0, 1, 4, 4, COUNT)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10)
    assert c.config(tb=15) == 0
    time.sleep(0.5)
    mstat(c, 1)
    assert wait_for(lambda: mstat(c)["notb"] >= 10, 10)
    s = mstat(c)
    assert s["pass"] == 0 and s["fail"] == 0 and minfo(c)["tb_ok"] == 0 and minfo(c)["on"] == 1
    assert c.config(tb=14) == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10, 10) and mstat(c)["fail"] == 0 and minfo(c)["tb_ok"] == 1


def test_every_nth_record_and_cost(spawn):
    c, d, sc = ready(spawn)
    assert mset(c, 0, 1, 4, 4, COUNT, 8)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10, 20)
    s, i = mstat(c), minfo(c)
    assert i["min_n"] == 8 and i["nth"] >= 8
    assert s["skipped"] >= 6 * s["pass"], "every 8th record is tested, the others are counted as skipped"
    assert mset(c, 0, 1, 4, 4, COUNT, 65) == b"\x01" and mset(c, 0, 1, 4, 4, COUNT, 1)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10, 10) and minfo(c)["nth"] >= 1


def test_card_and_menu(spawn):
    c, d, sc = ready(spawn)
    assert c.ui_key(K["MENU-SR"]) == 0 and c.ui_key(K["MENU-SR"]) == 0 and c.status()["menu_page"] == 13
    assert c.ui_key(K["FN-0"]) == 0 and minfo(c)["on"] == 1 and minfo(c)["state"] == 1       # MASK on with R1
    assert c.ui_key(K["FN-2"]) == 0 and minfo(c)["x"] == 6                                    # V tolerance 4 -> 6
    assert c.ui_key(K["FN-3"]) == 0 and minfo(c)["y"] == 8                                    # H tolerance 4 -> 8
    assert c.ui_key(K["FN-4"]) == 0 and minfo(c)["action"] == STOP
    assert c.ui_key(K["FN-4"]) == 0 and minfo(c)["action"] == LOG and c.ui_key(K["FN-4"]) == 0 and minfo(c)["action"] == COUNT
    assert minfo(c)["chan"] == 3                                                              # default: both channels
    assert c.ui_key(K["FN-5"]) == 0 and minfo(c)["chan"] == 1
    assert c.ui_key(K["FN-5"]) == 0 and minfo(c)["chan"] == 2 and c.ui_key(K["FN-5"]) == 0 and minfo(c)["chan"] == 3
    assert c.ui_key(K["FN-1"]) == 0 and minfo(c)["slot"] == 1 and minfo(c)["on"] == 0, "R2 is empty: the test is off, a notice says why"
    assert c.ui_key(K["FN-0"]) == 0 and minfo(c)["on"] == 0
    assert c.ui_key(K["FN-1"]) == 0 and c.ui_key(K["FN-1"]) == 0 and c.ui_key(K["FN-1"]) == 0 and minfo(c)["slot"] == 0
    assert c.ui_key(K["FN-0"]) == 0 and minfo(c)["on"] == 1
    # the action STOP was armed for a moment (FN-4 cycles STOP -> LOG -> COUNT): on a loaded machine one forced (untriggered) record of the sine can fail
    # the mask in that moment and stops the run for good, then no record is tested any more. Start the run again before the real failure is awaited.
    assert c.config(mode=0) == 0
    assert c.set_src(0, "square:1000:60") == 0
    assert wait_for(lambda: mstat(c)["fail"] >= 3, 40), (mstat(c), minfo(c), c.status()["mode"])                                       # a wait condition, not a pace: on a loaded runner the test runs only every n-th record
    assert c.ui_key(K["FN-6"]) == 0 and minfo(c)["max_out"] == 8, "OUTLIERS 4 -> 8"      # 0, 1, 2, 4, 8, 16, 32
    assert c.ui_key(K["FN-6"]) == 0 and minfo(c)["max_out"] == 16 and mstat(c)["pass"] < 5, "a change restarts the counters"
    # the card on the grid: amber (fail) with the rate, after a while
    assert wait_for(lambda: card_amber(c), 20), "amber card MASK R1: FAIL"
    assert c.ui_key(K["FN-0"]) == 0 and minfo(c)["on"] == 0 and c.request(0x43, 0x71)[217] == 0


def card_amber(c):
    return count(c.screenshot(), AMBER, slice(340, 420), (220, 360)) > 20          # the card lies behind the menu: with two columns open it moves left of them (docs/ui/paint_order.md)


def test_reference_changes_under_the_mask(spawn):
    c, d, sc = ready(spawn)
    assert mset(c, 0, 1, 4, 4, COUNT)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10)
    assert ref(c, 3, 0, fmt="B")[0] == 0                                 # hiding does not matter
    assert minfo(c)["on"] == 1
    assert c.set_src(0, "square:1000:60") == 0
    time.sleep(0.4)
    assert ref(c, 1, 0, 0, fmt="BH")[0] == 0                             # a new reference (the square wave): the counters restart, the band is new
    assert minfo(c)["on"] == 1
    assert wait_for(lambda: mstat(c)["pass"] >= 10, 10) and mstat(c)["fail"] == 0
    assert ref(c, 4, 0, fmt="B")[0] == 0                                 # cleared: the mask test ends
    assert minfo(c)["on"] == 0 and minfo(c)["state"] == 0 and mstat(c)["state"] == 0
    assert mset(c, 0, 1, 4, 4, COUNT)[0] == 2, "the slot is empty"
    assert mset(c, 3, 1, 4, 4, COUNT)[0] == 2
    assert ref(c, 1, 0, 0, fmt="BH")[0] == 0 and mset(c, 0, 1, 4, 4, COUNT)[0] == 0
    c.request(0x43, 0x78, bytes([6, 0, 1, 14, 0, 0, 0, 0, 0]))           # a transfer begins on the slot: the mask goes off
    assert minfo(c)["on"] == 0


def test_settings_survive_a_restart(spawn):
    c, d, sc = ready(spawn, env={"OTD_SETTINGS_MS": "50"})
    assert mset(c, 0, 3, 7, 12, LOG, 2, 9)[0] == 0
    time.sleep(0.4)
    c.request(0x43, 0x7e)
    time.sleep(0.6)
    txt = (d / "settings.cfg").read_text()
    for kv in ("mask=1", "msl=0", "mch=3", "mx=7", "my=12", "mact=2", "mmin=2", "mout=9"):
        assert kv in txt.split(), kv
    c2, _, _ = ready(spawn, d=d, store=False)
    i = minfo(c2)
    assert (i["on"], i["state"], i["slot"], i["chan"], i["x"], i["y"], i["action"], i["min_n"], i["max_out"]) == (1, 1, 0, 3, 7, 12, LOG, 2, 9)
    assert wait_for(lambda: mstat(c2)["pass"] + mstat(c2)["skipped"] >= 10, 10)
    mask(c2, 1)
    time.sleep(0.4)
    c2.request(0x43, 0x7e)
    time.sleep(0.6)
    assert "mask=0" in (d / "settings.cfg").read_text().split()
    c3, _, _ = ready(spawn, d=d, store=False)
    assert minfo(c3)["on"] == 0 and minfo(c3)["x"] == 7
    # a mask that was saved for an empty slot does not start
    (d / "ref" / "r1.ref").unlink()
    c3.request(0x43, 0x7e)
    time.sleep(0.5)
    (d / "settings.cfg").write_text("mask=1\nmsl=0\nmch=1\nmx=4\nmy=4\nmact=0\nmmin=1\n")
    c4, _, _ = spawn(("-t", "14", "-1", SINE), None, d)
    running(c4)
    assert minfo(c4)["on"] == 0 and minfo(c4)["state"] == 0
    (d / "settings.cfg").write_text("mask=1\nmsl=9\nmch=77\nmx=999\nmy=99999\nmact=7\nmmin=500\nrefshow=zz\nm=1\nmask\n=\n")
    c4.request(0x43, 0x7e)
    time.sleep(0.5)
    c5, _, _ = spawn(("-t", "14", "-1", SINE), None, d)
    running(c5)
    assert minfo(c5)["on"] == 0 and c5.echo(b"ok") == b"ok"


def test_robustness_bad_parameters(spawn):
    c, d, sc = ready(spawn)
    assert mset(c, 0, 1, 4, 4, COUNT)[0] == 0
    for pl in (b"", b"\x00", b"\x00\x00\x01\x04\x04", b"\x05", b"\x06\x00", b"\xff", b"\x04", b"\x04\x00\x00\x00\x00\x00"):
        r = c.request(0x43, 0x79, pl)
        assert len(r) == 1 and r[0] in (1, 3), (pl, r)
    bad = [(4, 1, 4, 4, 0, 0), (0, 0, 4, 4, 0, 0), (0, 4, 4, 4, 0, 0), (0, 1, 128, 4, 0, 0), (0, 1, 255, 4, 0, 0), (0, 1, 4, 201, 0, 0),
           (0, 1, 4, 65535, 0, 0), (0, 1, 4, 4, 3, 0), (0, 1, 4, 4, 255, 0), (0, 1, 4, 4, 0, 65), (255, 1, 4, 4, 0, 0)]
    for b in bad:
        assert mset(c, *b) == b"\x01", b
    assert minfo(c)["on"] == 1 and minfo(c)["x"] == 4, "refused settings change nothing"
    for b in ((0, 1, 0, 0, 0, 0), (0, 3, 127, 200, 2, 64), (1, 2, 1, 1, 1, 1)):
        r = mset(c, *b)
        assert r[0] == (2 if b[0] else 0)
    assert mask(c, 1)[0] == 0 and mask(c, 1)[0] == 0 and minfo(c)["on"] == 0
    assert mask(c, 3, 0, fmt="B")[0] == 0 and mask(c, 3, 1, fmt="B")[0] == 0 and mask(c, 3)[0] == 0
    rng = np.random.default_rng(11)
    mset(c, 0, 3, 127, 200, STOP, 1)
    for _ in range(300):
        pl = bytes(rng.integers(0, 256, int(rng.integers(0, 12))).astype(np.uint8))
        if pl[:1] == b"\x00":
            pl = b"\x07" + pl[1:]
        c.request(0x43, 0x79, pl)
    assert c.echo(b"alive") == b"alive" and c.status()["frames"] > 0
    # window of 200 samples on every side with the widest band: still a valid, quick test
    assert mset(c, 0, 3, 127, 200, COUNT)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 5, 10) and mstat(c)["fail"] == 0


def test_python_api(spawn):
    sim = Scope(SimTransport("sine"))
    for call in (sim.mask_info, sim.mask_status, sim.mask_clear, sim.mask_log_read, lambda: sim.mask_set(1)):
        with pytest.raises(TransportError, match="not supported by simulator"):
            call()
    c, d, _ = ready(spawn, store=False)
    sc = Scope(DevTransport(c))
    with pytest.raises(LookupError):
        sc.mask_set(1)                                                   # R1 is empty
    sc.ref_store(1, "live")
    r = sc.mask_set(1, x=5, y=6, action="log", channels="ch1", every=2)
    assert r["on"] and r["state"] == "testing" and (r["reference"], r["x"], r["y"], r["action"], r["channels"], r["every_min"]) == (1, 5, 6, "log", "ch1", 2)
    strip = lambda i: {k: v for k, v in i.items() if k != "cost_us"}   # cost_us is a live timing figure
    assert strip(sc.mask_info()) == strip(sc.mask_info()) and sc.mask_info()["timebase_matches"]
    assert wait_for(lambda: sc.mask_status()["pass"] >= 5, 10)
    st = sc.mask_status()
    assert st["state"] == "testing" and st["fail"] == 0 and st["fail_rate"] == 0.0
    assert sc.mask_status(reset=True)["pass"] >= 0 and sc.mask_status()["pass"] < st["pass"] + 5
    for bad in ({"reference": 0}, {"reference": 5}, {"x": 128}, {"y": 201}, {"x": -1}, {"every": 65}, {"action": "bogus"}, {"channels": "ch3"}):
        with pytest.raises(ValueError):
            sc.mask_set(**bad)
    assert sc.mask_clear()["state"] == "off" and not sc.mask_info()["on"]
    assert sc.mask_log_rows() == []


def test_outliers_are_tolerated_up_to_max_out(spawn):
    """a reference with n isolated samples 40 counts off (band without horizontal tolerance, so the clean live sine is outside the band at exactly those
    samples): the record passes with max_out >= n and fails below"""
    from test_otd_ref import read_ref
    c, d, sc = ready(spawn, SINE)
    clean = read_ref(c, 0, 0).astype(int)
    assert mset(c, 0, 1, 6, 0, COUNT, 0, 0)[0] == 0                      # the clean reference, no outliers allowed: passes
    mstat(c, 1)
    assert wait_for(lambda: mstat(c)["pass"] >= 15, 10) and mstat(c)["fail"] == 0 and mstat(c)["max_viol"] == 0
    n = 5
    bad = clean.copy()
    for k in range(n):
        bad[1500 + 220 * k] += 40
    assert sc.ref_put(2, np.clip(bad, -128, 127).astype(np.int8), None, timebase=14)["saved"]
    for max_out, passes in ((0, False), (n - 1, False), (n, True), (n + 3, True), (255, True)):
        assert mset(c, 1, 1, 6, 0, COUNT, 0, max_out)[0] == 0
        assert minfo(c)["max_out"] == max_out
        time.sleep(0.2)
        mstat(c, 1)
        if passes:
            assert wait_for(lambda: mstat(c)["pass"] >= 15, 10) and mstat(c)["fail"] == 0, max_out
        else:
            assert wait_for(lambda: mstat(c)["fail"] >= 15, 10) and mstat(c)["pass"] == 0, max_out
        s = mstat(c)
        assert s["last_viol"] == n and s["max_viol"] == n, (max_out, s)
    # the default (payload without the byte) is 4: five outliers fail
    assert mset(c, 1, 1, 6, 0, COUNT, 0)[0] == 0 and minfo(c)["max_out"] == 4
    assert wait_for(lambda: mstat(c)["fail"] >= 10, 10)
    st = c.request(0x43, 0x71)
    assert len(st) == 318 and st[228] == 4 and struct.unpack_from("<H", st, 229)[0] == n
    assert mstat(c)["dev"] == 40 - 6, "worst deviation outside the band"


def test_despike_single_samples_do_not_count(spawn):
    """source 'spiky' = sine with single-sample spikes of +40 counts: they are in the live records, but a single sample that sticks out of both
    neighbours by more than half the band is not a violation, even with max_out 0"""
    c, d, sc = ready(spawn, SINE)
    assert c.set_src(0, "spiky") == 0
    time.sleep(0.4)
    seen = 0
    for _ in range(60):                                                   # the spikes are really in the records
        a = live_ch(c)[0].astype(int)
        seen += int((a - np.roll(a, 1) > 30).sum() > 0 and (a - np.roll(a, -1) > 30).sum() > 0)
        time.sleep(0.01)
    assert seen >= 2, "the simulated records contain spikes"
    assert mset(c, 0, 1, 4, 4, COUNT, 0, 0)[0] == 0
    time.sleep(0.2)
    mstat(c, 1)
    assert wait_for(lambda: mstat(c)["pass"] + mstat(c)["fail"] >= 150, 20)
    s = mstat(c)
    assert s["fail"] <= s["pass"] // 20 + 1, s                           # (a spike at a zero crossing may move the trigger: rare)
    # a wide excursion is not a spike: two neighbouring samples are not despiked, a square wave fails
    assert c.set_src(0, "square:1000:60") == 0
    assert wait_for(lambda: mstat(c)["fail"] >= 10, 10)


def test_mask_fail_records_are_pinned_and_filterable(spawn):
    """the mask fail records are pinned (automatic pin) and outlive the ring; the filter 'fails' visits them only"""
    from test_otd_history import CAP, pins, pinfo
    c, d, sc = ready(spawn, SINE)
    assert mset(c, 0, 1, 4, 4, COUNT)[0] == 0
    assert wait_for(lambda: mstat(c)["pass"] >= 10)
    assert c.set_src(0, "square:1000:60") == 0
    assert wait_for(lambda: mstat(c)["fail"] >= 5, 10)
    assert c.set_src(0, SINE) == 0
    t0 = info(c)["total"]
    assert wait_for(lambda: info(c)["total"] > t0 + CAP + 20, timeout=60)
    assert c.config(mode=1) == 0
    d = pinfo(c)
    assert d["pool"] > 0 and 0 < d["pins"] <= 32, "fail records left the ring as pins"
    assert pins(c, 5, 3, fmt="B")[1:] == b"\x03"
    seen = []
    c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["MENU-CURSOR"])                       # the History page: there the position knob walks through the records
    assert c.ui_key(K["HZ-PSUB"]) == 0
    seen.append(info(c)["view"])
    for _ in range(40):
        c.ui_key(K["HZ-PSUB"])
        v = info(c)["view"]
        if v == seen[-1]:
            break
        seen.append(v)
    assert len(seen) == d["pins"] and all(pins(c, 8, v, fmt="H")[3] & 2 for v in seen), "only fail records, every one of them"
    assert pins(c, 5, 0, fmt="B")[0] == 0
