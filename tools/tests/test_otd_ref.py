"""otd reference curves (ref.c, 0x78 REF, menu page Reference, Scope.ref_*; host simulation, the same C code as on the device):
store the live / shown / a history record, the dim layer behind the live traces (screenshot pixels), time base match, files in /own/ref
(here $OTD_TMP/ref: written only by the commands, loaded at start), show / hide / clear, read and write chunks, robustness."""
import os
import struct
import subprocess
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from opentrace import Scope
from opentrace.transport import SimTransport, Transport, TransportError
from test_otd_history import fill, hist, info, live_ch, samples  # noqa: F401
from test_otd_host import ASSETS, NSAMP, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_measure import spawn  # noqa: F401  (fixture: a device in its own directory, OTD_TMP set)
from test_otd_ui import wait_for

GX, GY, GW, GH = 14, 36, 640, 400
FILE_SIZE = 32 + 2 * NSAMP


class DevTransport(Transport):
    """the Scope API against the host build of the device service (0x75 history, other commands through device_request)"""
    name = "socket"

    def __init__(self, cli):
        self.cli = cli

    def write_regs(self, items):
        raise TransportError("not needed")

    def read_regs(self, first, count):
        raise TransportError("not needed")

    def acquire(self, delay_us=0, timeout_ms=3000):
        raise TransportError("not needed")

    def shell(self, command):
        raise TransportError("not needed")

    def history_request(self, payload):
        return self.cli.request(0x43, 0x75, bytes(payload))

    def device_request(self, cmd, payload):
        return self.cli.request(0x43, cmd, bytes(payload))


def ref(c, op, *args, fmt=""):
    return c.request(0x43, 0x78, bytes([op]) + struct.pack("<" + fmt, *args))


def slot_info(c):
    r = ref(c, 0)
    assert r[0] == 0 and r[1] == 4 and len(r) == 3 + 4 * 15
    out = []
    for i in range(4):
        fl, tb, slope, level, sens, period, t_ms = struct.unpack_from("<BBBhHII", r, 3 + 15 * i)
        out.append({"stored": bool(fl & 1), "shown": bool(fl & 2), "match": bool(fl & 4), "saved": bool(fl & 8), "tb": tb, "period": period})
    return out, r[2]


def read_ref(c, slot, ch):
    out = b""
    while len(out) < NSAMP:
        n = min(2032, NSAMP - len(out))
        r = ref(c, 5, slot, ch, len(out), n, fmt="BBHH")
        assert r[0] == 0 and struct.unpack_from("<BBHH", r, 1) == (slot, ch, len(out), n)
        out += r[7:]
    return np.frombuffer(out, dtype=np.int8)


def settle(c, mode=1):
    """stop the acquisition (a still screen) and wait until the display has drawn the stopped record"""
    assert c.config(mode=mode) == 0
    time.sleep(0.5)


def grid(c):
    return c.screenshot()[GY:GY + GH, GX:GX + GW].astype(int)


def reds(fb):
    return (fb >> 11) & 31


def greens(fb):
    return (fb >> 5) & 63


def diff_pixels(a, b):
    """changed pixels of the grid without the command ticker at its top left (REMOTE commands show up there)"""
    ch = a != b
    ch[:130, :460] = False
    return ch


def test_store_live_and_overlay_pixels(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:60"))
    wait_for(lambda: c.status()["frames"] > 5)
    assert slot_info(c)[0] == [{"stored": False, "shown": False, "match": False, "saved": False, "tb": 0, "period": 0}] * 4
    r = ref(c, 1, 0, 0, fmt="BH")                                       # slot R1 <- the live record
    assert r == b"\x00\x01"
    s, tb = slot_info(c)
    assert tb == 14 and s[0] == {"stored": True, "shown": True, "match": True, "saved": True, "tb": 14, "period": 400}
    assert not s[1]["stored"]
    f = d / "ref" / "r1.ref"
    assert f.stat().st_size == FILE_SIZE and f.read_bytes()[:4] == b"OTR1"
    assert c.request(0x43, 0x71)[226:228] == bytes([1, 1])             # STATUS: R1 stored and shown
    # the live signal changes to a flat line: the reference (sine) is the only thing left to draw in the upper and lower part of the grid
    assert c.set_src(0, "dc:30") == 0
    time.sleep(0.4)
    settle(c)
    shown = grid(c)
    assert ref(c, 3, 0, fmt="B") == b"\x00"
    time.sleep(0.4)
    hidden = grid(c)
    assert not slot_info(c)[0][0]["shown"] and c.request(0x43, 0x71)[226:228] == bytes([1, 0])
    changed = diff_pixels(shown, hidden)
    assert changed.sum() > 400, "the reference is drawn"
    # thin and dim: every pixel that the reference adds is a blend of the channel colour (green 6 bit: yellow 53, cyan 52) with about 1/3
    assert greens(shown[changed]).max() <= 32 and (greens(shown[changed]) > greens(hidden[changed])).all()
    cols = np.nonzero(changed.any(axis=0))[0]
    assert cols.min() < 20 and cols.max() > GW - 20, "all over the width"
    # the live line is not touched by it: where the live trace is, the pixels are the same
    live = (reds(hidden) >= 30) & (greens(hidden) >= 50)
    live[:80, :230] = False
    assert live.sum() > 300 and not changed[live].any()
    assert ref(c, 2, 0, fmt="B") == b"\x00"
    time.sleep(0.4)
    assert not diff_pixels(grid(c), shown).any(), "show again: the same picture (no flicker, no drift)"


def test_reference_lies_behind_the_live_trace(spawn):
    """same signal as live: the reference is covered by the trace (the layer is behind it): no pixel differs"""
    c, d, sc = spawn(("-t", "14", "-1", "dc:30"))
    wait_for(lambda: c.status()["frames"] > 5)
    settle(c)
    base = grid(c)
    assert ref(c, 1, 0, 0, fmt="BH")[0] == 0
    time.sleep(0.4)
    assert not diff_pixels(grid(c), base).any()


def test_timebase_must_match(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "dc:30"))
    wait_for(lambda: c.status()["frames"] > 3)
    assert c.set_src(0, "sine:10000:60") == 0
    time.sleep(0.3)
    assert ref(c, 1, 0, 0, fmt="BH")[0] == 0
    assert c.set_src(0, "dc:30") == 0
    time.sleep(0.3)
    settle(c)
    with_ref = grid(c)
    ref(c, 3, 0, fmt="B")
    time.sleep(0.4)
    without = grid(c)
    assert diff_pixels(with_ref, without).sum() > 300
    ref(c, 2, 0, fmt="B")
    assert c.config(tb=15, mode=1) == 0                                  # another time base: not drawn, and said so in the info
    time.sleep(0.6)
    s, tb = slot_info(c)
    assert tb == 15 and s[0]["stored"] and s[0]["shown"] and not s[0]["match"] and s[0]["tb"] == 14
    other = grid(c)
    ref(c, 3, 0, fmt="B")
    time.sleep(0.4)
    assert not diff_pixels(grid(c), other).any(), "no reference pixel at a different time base"
    ref(c, 2, 0, fmt="B")
    assert c.config(tb=14, mode=1) == 0
    time.sleep(0.6)
    assert slot_info(c)[0][0]["match"]
    assert diff_pixels(grid(c), without).sum() > 300


def test_store_from_history_and_shown(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "glitch"))
    fill(c, 40)
    assert c.config(mode=1) == 0
    n = info(c)["count"]
    assert ref(c, 1, 1, 7, fmt="BH") == b"\x00\x01"                      # history position 7 into R2
    assert (read_ref(c, 1, 0) == samples(c, 7, 0)).all() and (read_ref(c, 1, 1) == samples(c, 7, 1)).all()
    hist(c, 1, 12, fmt="H")                                               # browse to position 12: the shown record
    assert info(c)["view"] == 12
    assert ref(c, 1, 2, fmt="B")[0] == 0                                           # source omitted = the shown record, R3
    assert (read_ref(c, 2, 0) == samples(c, 12, 0)).all()
    assert (read_ref(c, 2, 0) == live_ch(c)[0]).all()
    hist(c, 1, 0, fmt="H")                                                # back to live
    assert ref(c, 1, 3, 0xFFFF, fmt="BH")[0] == 0                          # the shown record = the live one now
    assert (read_ref(c, 3, 0) == live_ch(c)[0]).all()
    assert ref(c, 1, 0, n + 1, fmt="BH")[0] == 1 and ref(c, 1, 0, 0xFFFE, fmt="BH")[0] == 1
    s, _ = slot_info(c)
    assert [x["stored"] for x in s] == [False, True, True, True] and all(x["saved"] for x in s[1:])
    assert s[1]["tb"] == 14
    hist(c, 5, 2, fmt="B")                                                # history empty
    assert ref(c, 1, 0, 5, fmt="BH")[0] == 2


def test_files_only_on_command_and_restart(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:60"), {"OTD_SETTINGS_MS": "50"})
    wait_for(lambda: c.status()["frames"] > 3)
    ref(c, 1, 0, 0, fmt="BH")
    ref(c, 1, 2, 0, fmt="BH")
    f1, f3 = d / "ref" / "r1.ref", d / "ref" / "r3.ref"
    assert f1.exists() and f3.exists() and not (d / "ref" / "r2.ref").exists()
    m1 = (f1.stat().st_mtime_ns, f3.stat().st_mtime_ns)
    a, b = read_ref(c, 0, 0).copy(), read_ref(c, 2, 1).copy()
    for _ in range(3):                                                    # show, hide, menu, keys, time: no file write
        ref(c, 3, 0, fmt="B"); ref(c, 2, 0, fmt="B")
        c.ui_key(K["MENU-SR"]); c.ui_key(K["FN-2"]); c.ui_key(K["FN-2"]); c.ui_key(K["MENU-SR"]); c.ui_key(K["MENU-SR"])
    time.sleep(0.8)
    assert (f1.stat().st_mtime_ns, f3.stat().st_mtime_ns) == m1
    ref(c, 3, 2, fmt="B")                                                 # R3 hidden: settings.cfg says so, the file stays
    assert wait_for(lambda: "refshow=1" in (d / "settings.cfg").read_text(), 3)
    assert f3.stat().st_mtime_ns == m1[1]
    assert not list((d / "ref").glob("*.tmp"))
    c.request(0x43, 0x7e)
    time.sleep(0.5)
    c2, _, sc2 = spawn(("-t", "14", "-1", "sine:10000:60"), {"OTD_SETTINGS_MS": "50"}, d)
    s, _ = slot_info(c2)
    assert [(x["stored"], x["shown"], x["saved"]) for x in s] == [(True, True, True), (False, False, False), (True, False, True), (False, False, False)]
    assert (read_ref(c2, 0, 0) == a).all() and (read_ref(c2, 2, 1) == b).all()
    assert s[0]["tb"] == 14 and s[0]["period"] == 400
    ref(c2, 4, 0, fmt="B")                                                # clear: the file is deleted
    assert not f1.exists() and f3.exists()
    assert not slot_info(c2)[0][0]["stored"] and c2.request(0x43, 0x71)[226:228] == bytes([4, 0])


def test_damaged_files_are_ignored(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:60"))
    wait_for(lambda: c.status()["frames"] > 3)
    ref(c, 1, 0, 0, fmt="BH")
    good = (d / "ref" / "r1.ref").read_bytes()
    c.request(0x43, 0x7e)
    time.sleep(0.5)
    (d / "ref" / "r1.ref").write_bytes(good[:-1])                         # one byte short
    (d / "ref" / "r2.ref").write_bytes(good + b"x")                       # one byte too long
    bad = bytearray(good)
    bad[100] ^= 0x55                                                      # checksum
    (d / "ref" / "r3.ref").write_bytes(bytes(bad))
    (d / "ref" / "r4.ref").write_bytes(b"garbage" * 100)
    c2, _, _ = spawn(("-t", "14", "-1", "sine:10000:60"), {}, d)
    assert [x["stored"] for x in slot_info(c2)[0]] == [False] * 4
    assert c2.echo(b"x") == b"x"
    (d / "ref" / "r1.ref").write_bytes(b"")                               # empty
    assert wait_for(lambda: c2.status()["frames"] > 3, 5)                 # storing needs a record: the second instance has just started
    assert ref(c2, 1, 0, 0, fmt="BH")[0] == 0 and slot_info(c2)[0][0]["stored"]


def test_write_and_read_chunks_roundtrip(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "dc:30"))
    wait_for(lambda: c.status()["frames"] > 3)
    rng = np.random.default_rng(3)
    a = rng.integers(-100, 100, NSAMP).astype(np.int8)
    b = (np.arange(NSAMP) % 200 - 100).astype(np.int8)
    r = sc.ref_put(2, a, b, timebase=14)
    assert r == {"slot": 2, "saved": True}
    s = sc.ref_info()
    assert s[1]["stored"] and s[1]["shown"] and s[1]["saved"] and s[1]["timebase"] == 14 and s[1]["period_ns"] == 400 and s[1]["matches"]
    rec = sc.ref_get(2)
    assert (rec.ch1 == a).all() and (rec.ch2 == b).all() and rec.timebase == 14 and rec.period_ns == 400 and rec.info["reference"] == 2
    assert (d / "ref" / "r2.ref").stat().st_size == FILE_SIZE
    # a Record can be written, too, into another slot and another time base
    sc.ref_put(4, rec, timebase=16)
    assert sc.ref_info()[3]["timebase"] == 16 and not sc.ref_info()[3]["matches"]
    # a transfer that is not finished does not make the slot usable
    ref(c, 6, 0, 1, 14, 0, 0, 0, fmt="BBBBHH")                            # begin R1, no commit
    assert not slot_info(c)[0][0]["stored"]
    assert ref(c, 6, 0, 0, 14, 0, 0, 4, fmt="BBBBHH") == b"\x01"           # length does not match the data
    assert ref(c, 6, 0, 0, 14, 0, 0, 4, fmt="BBBBHH") == b"\x01"
    assert ref(c, 6, 0, 0, 14, 0, 0, 2, fmt="BBBBHH") + b"" == b"\x01"
    assert c.request(0x43, 0x78, bytes([6, 0, 0, 14, 0, 0, 0, 2, 0, 5, 6])) == b"\x00"
    assert not slot_info(c)[0][0]["stored"]
    assert c.request(0x43, 0x78, bytes([6, 0, 2, 14, 1, 0, 0, 1, 0, 9])) == b"\x00"       # commit with the last bytes
    s, _ = slot_info(c)
    assert s[0]["stored"] and s[0]["saved"] and read_ref(c, 0, 0)[:2].tolist() == [5, 6] and read_ref(c, 0, 1)[0] == 9


def test_robustness_bad_parameters(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:60"))
    wait_for(lambda: c.status()["frames"] > 3)
    for pl in (b"", b"\x01", b"\x02", b"\x03", b"\x04", b"\x05", b"\x05\x00\x00\x00\x00", b"\x06\x00", b"\x06" + bytes(7), b"\x07", b"\xff", b"\x08\x00"):
        r = c.request(0x43, 0x78, pl)
        assert len(r) == 1 and r[0] in (1, 3), (pl, r)
    for slot in (4, 5, 127, 255):
        assert ref(c, 1, slot, 0, fmt="BH")[0] == 1 and ref(c, 2, slot, fmt="B")[0] == 1 and ref(c, 3, slot, fmt="B")[0] == 1 and ref(c, 4, slot, fmt="B")[0] == 1
        assert ref(c, 5, slot, 0, 0, 10, fmt="BBHH")[0] == 1 and c.request(0x43, 0x78, bytes([6, slot, 3, 14, 0, 0, 0, 0, 0]))[0] == 1
    assert ref(c, 2, 0, fmt="B")[0] == 2 and ref(c, 3, 0, fmt="B")[0] == 2           # empty slot
    assert ref(c, 5, 0, 0, 0, 10, fmt="BBHH")[0] == 2
    assert ref(c, 4, 0, fmt="B")[0] == 0                                  # clearing an empty slot is fine
    assert ref(c, 1, 0, 0, fmt="BH")[0] == 0
    for ch, off, n in ((2, 0, 4), (0, NSAMP + 1, 0), (0, 4000, 65), (0, NSAMP, 1), (1, 0xFFFF, 0xFFFF), (255, 0, 1)):
        assert ref(c, 5, 0, ch, off, n, fmt="BBHH")[0] == 1, (ch, off, n)
    assert ref(c, 5, 0, 0, NSAMP, 0, fmt="BBHH")[0] == 0 and ref(c, 5, 0, 1, 0, NSAMP, fmt="BBHH")[0] == 0
    assert c.request(0x43, 0x78, bytes([6, 1, 1, 8, 0, 0, 0, 0, 0]))[0] == 1       # time base 8 / 32 do not exist
    assert c.request(0x43, 0x78, bytes([6, 1, 1, 32, 0, 0, 0, 0, 0]))[0] == 1
    assert c.request(0x43, 0x78, bytes([6, 1, 0, 14, 0, 0, 0, 0, 0]))[0] == 2      # chunk without begin
    assert c.request(0x43, 0x78, bytes([6, 1, 1, 14, 2, 0, 0, 0, 0]))[0] == 1      # bad channel (begin is refused before)
    assert c.request(0x43, 0x78, bytes([6, 1, 1, 14, 0, 0xFF, 0x0F, 2, 0, 1, 2]))[0] == 1   # offset 4095 + 2 > 4064
    # a long run of junk does not hurt
    rng = np.random.default_rng(5)
    for _ in range(300):
        pl = bytes(rng.integers(0, 256, int(rng.integers(0, 14))).astype(np.uint8))
        c.request(0x43, 0x78, pl)
    assert c.echo(b"alive") == b"alive" and c.status()["frames"] > 0
    st, _ = slot_info(c)
    assert len(st) == 4


def test_menu_reference_page(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:60"))
    wait_for(lambda: c.status()["frames"] > 3)
    assert c.ui_key(K["MENU-SR"]) == 0 and c.status()["menu_page"] == 12
    assert c.ui_key(K["FN-1"]) == 0                                       # STORE into R1
    s, _ = slot_info(c)
    assert s[0]["stored"] and s[0]["shown"] and not s[1]["stored"]
    assert c.ui_key(K["FN-0"]) == 0 and c.ui_key(K["FN-1"]) == 0          # slot R2, store
    assert slot_info(c)[0][1]["stored"]
    assert c.ui_key(K["FN-2"]) == 0 and not slot_info(c)[0][1]["shown"]   # SHOW off
    assert c.ui_key(K["FN-2"]) == 0 and slot_info(c)[0][1]["shown"]
    assert c.ui_key(K["FN-4"]) == 0 and not any(x["shown"] for x in slot_info(c)[0])   # ALL: hide all
    assert c.ui_key(K["FN-4"]) == 0 and all(x["shown"] for x in slot_info(c)[0][:2])
    assert c.ui_key(K["FN-3"]) == 0 and not slot_info(c)[0][1]["stored"]  # CLEAR the selected one (R2)
    assert c.ui_key(K["FN-2"]) == 0 and slot_info(c)[0][0]["shown"]       # SHOW on an empty slot: nothing happens
    assert c.ui_key(K["FN-5"]) == 0 and c.ui_key(K["FN-6"]) == 0
    assert c.ui_key(K["MENU-SR"]) == 0 and c.status()["menu_page"] == 13  # Mask page
    assert c.ui_key(K["MENU-SR"]) == 0 and c.status()["menu_page"] == -1
    assert c.ui_key(K["MENU-SR"]) == 0 and c.status()["menu_page"] == 12
    assert c.ui_key(K["FN-MZERO"]) == 0 and c.status()["menu_page"] == -1
    # a stopped record from the history is stored by the same key: the shown record
    assert c.config(mode=1) == 0
    fill(c, 5)
    hist(c, 1, 3, fmt="H")
    c.ui_key(K["MENU-SR"]); c.ui_key(K["FN-0"]); c.ui_key(K["FN-0"])    # the slot was R2 -> R3 -> R4
    c.ui_key(K["FN-1"])
    assert slot_info(c)[0][3]["stored"] and (read_ref(c, 3, 0) == samples(c, 3, 0)).all()


def test_python_api(spawn):
    sim = Scope(SimTransport("sine"))
    for call in (sim.ref_info, lambda: sim.ref_store(1), lambda: sim.ref_get(1), sim.mask_info, sim.mask_status, sim.mask_clear,
                 lambda: sim.mask_set(1)):
        with pytest.raises(TransportError, match="not supported by simulator"):
            call()
    c, d, _ = spawn(("-t", "14", "-1", "sine:10000:60"))
    sc = Scope(DevTransport(c))
    wait_for(lambda: c.status()["frames"] > 3)
    assert [m["stored"] for m in sc.ref_info()] == [False] * 4
    for bad in (0, 5, -1, "1", None):
        with pytest.raises(ValueError):
            sc.ref_store(bad)
    with pytest.raises(ValueError):
        sc.ref_store(1, "bogus")
    with pytest.raises(LookupError):
        sc.ref_get(1)
    with pytest.raises(LookupError):
        sc.ref_show(1)
    assert sc.ref_store(1, "live") == {"slot": 1, "saved": True}
    assert sc.ref_store(2) == {"slot": 2, "saved": True}
    sc.ref_hide(2)
    i = sc.ref_info()
    assert i[0]["shown"] and not i[1]["shown"] and i[1]["stored"] and i[0]["matches"]
    rec = sc.ref_get(1)
    assert rec.n == NSAMP and rec.timebase == 14 and rec.ch1.dtype == np.int8
    with pytest.raises(ValueError):
        sc.ref_store(3, 9999)                                            # no such history position
    sc.ref_clear(1)
    assert not sc.ref_info()[0]["stored"]
    assert sc.history_info()["count"] >= 0
    with pytest.raises(ValueError):
        sc.ref_put(1, np.zeros(10, dtype=np.int8), timebase=14)
    with pytest.raises(ValueError):
        sc.ref_put(1, np.zeros(NSAMP, dtype=np.int8))
