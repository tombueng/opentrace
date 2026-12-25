"""Search and stop on bus data, the golden bus, the status tones of the bus view and the pulsing knob LED for the tip pointer
Host simulation (same C code as on the device); data comes from the synthetic bus records of
analysis_synth through the source file:<raw>:<period>. The new paths also run in the sanitizer build (class TestAsan at the end)."""
import re
import struct
import time
from pathlib import Path

import numpy as np
import pytest

import analysis_synth as syn
from hantek import KEY_INDEX as K
from test_otd_busview import SIM, click, state
from test_otd_host import OTD_DIR, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import press  # noqa: F401
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

PG_BUS, PG_SYS = 23, 4
TB, PER = 14, 400                                   # CAN at 500 kbit/s: time base 14, 400 ns per sample
BQ = dict(OFF=0, ADDR=1, BYTE=2, ID=3, ERR=4, TEXT=5)
DV_DIFF, DV_EXTRA, DV_TIME, DV_MISS = 1, 2, 4, 8


def raw(a):
    return np.asarray(a, dtype=np.int8).tobytes()


def can_rec(frames, gap_bits=0, bitrate=500000, period=PER):
    """a CAN record with `gap_bits` extra recessive bits behind every frame"""
    bits = [1] * 30
    for f in frames:
        bits += syn.can_frame_bits(f[0], f[1], **(f[2] if len(f) > 2 else {})) + [1] * gap_bits
    bits += [1] * 10
    tg, _ = syn.nrz_toggles(bits, 1e9 / bitrate, 0.0, 1)
    return syn.to_adc(syn.toggles_render(True, tg, -30, 30, period, 0.0), syn.rng(), 0.8)


GOOD = [(0x100, [1, 2, 3]), (0x200, [4, 5]), (0x300, [6])]


def bus(spawn, monkeypatch, recs, first, tb=TB, extra=(), files=None, env=None):
    """a source file per record (r1 = ch1 of `first`), the bus view open"""
    monkeypatch.setenv("OTD_HINT_MS", "250")
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    f = {f"{n}.raw": raw(a) for n, a in recs.items()}
    f.update(files or {})
    c, d = spawn(files=f, args=("-t", str(tb), "-1", f"file:{first}.raw:{PER}", "-2", "dc") + tuple(extra))
    assert wait_for(lambda: state(d).get("state") == "active", timeout=25), state(d)
    return c, d


def src(c, name):
    assert c.set_src(0, f"file:{name}.raw:{PER}") == 0


# link ops 14 (golden) and 15 (search)
def gold(c, cmd, *a):
    return c.request(0x43, 0x6e, bytes([14, cmd, *a]))


def gstat(c):
    r = gold(c, 2)
    assert r[0] == 0
    n, nm, bus_, on, tol = struct.unpack_from("<HHBBB", r, 1)
    msgs, ok, devm, diff, extra, miss, tim = struct.unpack_from("<7I", r, 8)
    what, kind, v, fil = struct.unpack_from("<BBIB", r, 36)
    return dict(n=n, nmsg=nm, bus=bus_, on=on, tol=tol, msgs=msgs, ok=ok, devmsgs=devm, diff=diff, extra=extra, miss=miss, time=tim, what=what, kind=kind, v=v, file=fil)


def items(c):
    """the newest stream items: (mark, kind, flags, gap, value); mark bit 0 = search hit, bits 1.. = deviation (DV_* << 1)"""
    r = gold(c, 8)
    k = struct.unpack_from("<H", r, 1)[0]
    return [(r[3 + 8 * i], r[4 + 8 * i], r[5 + 8 * i], r[6 + 8 * i], struct.unpack_from("<I", r, 7 + 8 * i)[0]) for i in range(k)]


def marks(c):
    return [it[0] for it in items(c)]


def query(c, kind, v=0, text=b""):
    return c.request(0x43, 0x6e, bytes([15, 0, kind]) + struct.pack("<IB", v, len(text)) + text)[0]


def qstat(c):
    r = c.request(0x43, 0x6e, bytes([15, 1]))
    kind, tn, v = struct.unpack_from("<BBI", r, 1)
    hits, stop, hist, sstate, stype, nh = struct.unpack_from("<IBBBBB", r, 15)
    return dict(kind=kind, tn=tn, v=v, text=bytes(r[7:7 + tn]), hits=hits, stop=stop, hist=hist, sstate=sstate, stype=stype, nhist=nh)


def hit_marks(c):
    return [i for i, m in enumerate(marks(c)) if m & 1]


def dev_marks(c, flag=None):
    return [m >> 1 for m in marks(c) if m >> 1 and (flag is None or m >> 1 & flag)]


def the_stream_has(d, n=3):
    return wait_for(lambda: int(state(d).get("sn", 0)) >= n, timeout=10)


# 1. search / stop at hit
EK = dict(BYTE=1, ADDR=4, DATA=5, CAN_ID=8, CAN_CRC=11)
SEARCHES = [                                                          # source, condition, kinds that may be marked, values (None: any), must the stream have hits
    ("can", BQ["ID"], 0x123, b"", {EK["CAN_ID"]}, 1),                # a CAN identifier: the ID event of the frame, not the other frame's
    ("can", BQ["ID"], 0x555, b"", set(), 0),
    ("i2c", BQ["ADDR"], 0x48, b"", {EK["ADDR"]}, 1),                  # I2C address 0x48 (7 bit)
    ("i2c", BQ["ADDR"], 0x49, b"", set(), 0),
    ("i2c", BQ["BYTE"], 0x5A, b"", {EK["DATA"]}, 1),                  # a data byte
    ("uart", BQ["TEXT"], 0, b"bus", {EK["BYTE"]}, 3),                 # three bytes in a row
    ("uart", BQ["TEXT"], 0, b"BUS", set(), 0),                        # case sensitive
    ("uart", BQ["TEXT"], 0, b"lo, bus!", {EK["BYTE"]}, 8),
    ("uart", BQ["BYTE"], ord("l"), b"", {EK["BYTE"]}, 1),
]


@pytest.mark.parametrize("name,kind,v,text,kinds,per", SEARCHES)
def test_search_marks_exactly_the_matching_events(spawn, monkeypatch, name, kind, v, text, kinds, per):
    gen, tb, period, _ = SIM[name]
    a, b = gen()
    monkeypatch.setenv("OTD_HINT_MS", "250")
    files = {"r1.raw": raw(a)}
    args = ["-t", str(tb), "-1", f"file:r1.raw:{period}"]
    if b is not None:
        files["r2.raw"] = raw(b)
        args += ["-2", f"file:r2.raw:{period}"]
    else:
        args += ["-2", "dc"]
    c, d = spawn(files=files, args=tuple(args))
    assert wait_for(lambda: state(d).get("state") == "active", timeout=25)
    assert the_stream_has(d)
    assert query(c, kind, v, text) == 0
    time.sleep(0.5)
    its = items(c)
    hit = [it for it in its if it[0] & 1]
    if not per:
        assert not hit and qstat(c)["hits"] == 0
        return
    assert hit and {it[1] for it in hit} <= kinds, hit
    if text:
        joined = bytes(it[4] for it in hit)                           # the window of the newest 200 items may cut the first copy
        assert (text * (len(hit) // len(text) + 2)).find(joined) >= 0 and len(hit) >= per - 0, "the marked bytes read the text, copy after copy"
    elif kind == BQ["BYTE"]:
        assert {it[4] for it in hit} == {v}
    else:
        assert {it[4] for it in hit} == {v}, "only the wanted address / identifier"
    assert qstat(c)["hits"] >= len(hit) // per, "the counter counts matches (a text is one), not marked events"


def test_error_search_marks_the_bad_crc(spawn, monkeypatch):
    frames = [(0x100, [1, 2]), (0x77, [1], {"bad_crc": True}), (0x101, [3])]
    c, d = bus(spawn, monkeypatch, {"e": can_rec(frames)}, "e")
    assert the_stream_has(d)
    assert query(c, BQ["ERR"]) == 0
    time.sleep(0.5)
    hit = [it for it in items(c) if it[0] & 1]
    assert hit and {it[1] for it in hit} == {EK["CAN_CRC"]} and all(it[2] & 1 for it in hit), "only the CRC of the bad frame, flagged as an error"


def test_bad_conditions_are_refused_and_the_old_one_stays(spawn, monkeypatch):
    c, d = bus(spawn, monkeypatch, {"g": can_rec(GOOD)}, "g")
    assert query(c, BQ["ID"], 0x200) == 0
    assert query(c, BQ["ADDR"], 0x80) == 1 and query(c, BQ["BYTE"], 0x100) == 1 and query(c, BQ["TEXT"], 0, b"") == 1
    assert query(c, BQ["TEXT"], 0, b"a\x01b") == 1 and query(c, 9, 0) == 1
    assert (qstat(c)["kind"], qstat(c)["v"]) == (BQ["ID"], 0x200)
    c.request(0x43, 0x6e, bytes([15, 0, 3, 0, 0, 0, 0, 9]) + b"123456789")          # nine characters: refused
    assert qstat(c)["kind"] == BQ["ID"]


def test_stop_at_a_new_hit_stops_the_acquisition_and_marks_it(spawn, monkeypatch):
    other = [(0x100, [1, 2, 3]), (0x555, [9]), (0x300, [6])]
    c, d = bus(spawn, monkeypatch, {"g": can_rec(GOOD), "o": can_rec(other)}, "g",
               files={"settings.cfg": "sound=2\nclick=1\ngeiger=1\nbussound=1\n"})
    assert the_stream_has(d)
    assert query(c, BQ["ID"], 0x555) == 0
    assert c.request(0x43, 0x6e, bytes([15, 3, 1]))[0] == 0
    time.sleep(0.6)
    assert qstat(c)["hits"] == 0 and c.status()["mode"] == 0, "running, nothing found yet"
    src(c, "o")                                                      # the frame with 0x555 arrives
    assert wait_for(lambda: qstat(c)["hits"] == 1, timeout=10), qstat(c)
    assert wait_for(lambda: c.status()["mode"] == 1, timeout=5), "STOP"
    assert state(d)["frozen"] == "1" and state(d)["scur"] != "-", "the view holds the hit item"
    assert len(hit_marks(c)) == 1
    from test_otd_sound import log
    assert log(d, "seq_hit", "ok"), "the hit tone"
    assert log(d, "tick", "ok") or log(d, "rattle", "ok"), "the geiger tick"


def test_without_stop_at_hit_the_acquisition_runs_on(spawn, monkeypatch):
    other = [(0x100, [1, 2, 3]), (0x555, [9]), (0x300, [6])]
    c, d = bus(spawn, monkeypatch, {"g": can_rec(GOOD), "o": can_rec(other)}, "g")
    assert the_stream_has(d)
    run0 = c.status()["mode"]
    assert query(c, BQ["ID"], 0x555) == 0
    src(c, "o")
    assert wait_for(lambda: qstat(c)["hits"] == 1, timeout=10)
    time.sleep(0.5)
    assert c.status()["mode"] == run0


def test_stored_records_are_searched_and_found_in_the_history_browser(spawn, monkeypatch):
    other = [(0x100, [1, 2, 3]), (0x555, [9]), (0x300, [6])]
    c, d = bus(spawn, monkeypatch, {"g": can_rec(GOOD), "o": can_rec(other)}, "g")
    assert the_stream_has(d)
    from test_otd_history import fill, hist, info, run_search
    hist(c, 5, 2, fmt="B")                                            # the ring starts empty: first records of the good bus, then the other
    fill(c, 100)
    src(c, "o")
    fill(c, 220)
    assert c.config(mode=1) == 0                                      # stop
    time.sleep(0.3)
    assert query(c, BQ["ID"], 0x555) == 0
    n = info(c)["count"]
    hits, bpos, _ = run_search(c, 7, 0)
    assert 0 < len(hits) < n, (len(hits), n)
    assert hits[0] > 90 and hits[-1] == n and hits == list(range(hits[0], n + 1)), "the records of the other bus, nothing before"
    assert info(c)["stype"] == 7
    assert query(c, BQ["ID"], 0x100) == 0                             # a new condition drops the old marks
    assert info(c)["sstate"] == 0 and info(c)["hits"] == 0
    # FIND: the first press starts the history search (no hit in the stream), the second jumps to a record with a hit
    assert query(c, BQ["ID"], 0x555) == 0
    assert hist(c, 1, 1, fmt="H")[0] == 0                             # the oldest stored record (the good bus), shown in the view
    assert wait_for(lambda: qstat(c)["hist"] == 1, timeout=5)
    assert c.request(0x43, 0x6e, bytes([15, 2, 0]))[0] == 1          # nothing in this record: the history search starts
    assert wait_for(lambda: info(c)["sstate"] == 2, timeout=10)
    assert c.request(0x43, 0x6e, bytes([15, 2, 0]))[0] == 0          # the second press: the next stored record with a hit
    v = info(c)["view"]
    assert v == hits[0] and info(c)["flags"] & 2, (v, hits[:3])
    assert wait_for(lambda: qstat(c)["hist"] == 1, timeout=5)
    assert wait_for(lambda: state(d).get("cur", "-") != "-", timeout=5), "the cursor sits on a hit event of the stored record"
    assert c.request(0x43, 0x6e, bytes([15, 2, 1]))[0] == 2           # previous: no earlier record with a hit
    assert info(c)["view"] == v
    assert c.request(0x43, 0x6e, bytes([15, 2, 0]))[0] == 0           # next: the next hit event of this record, or the next record
    assert wait_for(lambda: info(c)["view"] >= v, timeout=5)


def test_find_steps_through_the_hits_of_the_stream(spawn, monkeypatch):
    frames = [(0x100, [1, 2, 3]), (0x200, [4, 5]), (0x100, [7]), (0x300, [6])]
    c, d = bus(spawn, monkeypatch, {"g": can_rec(frames)}, "g")
    assert the_stream_has(d, 8)
    assert query(c, BQ["ID"], 0x100) == 0
    assert wait_for(lambda: qstat(c)["hits"] >= 2, timeout=5), qstat(c)
    seen = []
    for _ in range(4):
        assert c.request(0x43, 0x6e, bytes([15, 2, 0]))[0] == 0
        time.sleep(0.3)
        seen.append(int(state(d)["scur"]))
    assert state(d)["frozen"] == "1"
    assert seen == sorted(seen) and len(set(seen)) == 4, f"every press goes on to the next hit: {seen}"
    assert c.request(0x43, 0x6e, bytes([15, 2, 1]))[0] == 0
    time.sleep(0.3)
    assert int(state(d)["scur"]) == seen[2], "previous goes back one hit"


# 2. golden bus
def golden(spawn, monkeypatch, recs, files=None, first="g"):
    c, d = bus(spawn, monkeypatch, recs, first, files=files)
    assert the_stream_has(d, 8)
    return c, d


def save_golden(c):
    r = gold(c, 0)
    assert r[0] == 0, r.hex()
    return struct.unpack_from("<H", r, 1)[0]


def test_saving_keeps_the_events_of_a_good_run_in_a_file(spawn, monkeypatch):
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD)})
    assert not gstat(c)["n"] and not gstat(c)["file"]
    n = save_golden(c)
    st = gstat(c)
    assert st["n"] == n and 20 <= n <= 60 and st["nmsg"] == 3, st            # 3 frames: ID, DLC, data, CRC, ACK, EOF each
    assert st["on"] == 1 and st["bus"] == 11 and st["file"] == 1
    f = d / "busgold.bin"
    assert f.read_bytes()[:5] == b"OTDG\x02" and len(f.read_bytes()) == 12 + 12 * n + 4
    time.sleep(1.0)
    assert gstat(c)["devmsgs"] == 0 and dev_marks(c) == [], "the same bus again is no deviation"


def test_the_reference_survives_a_restart_and_a_damaged_file_is_ignored(spawn, monkeypatch):
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD)})
    n = save_golden(c)
    blob = (d / "busgold.bin").read_bytes()
    c2, d2 = golden(spawn, monkeypatch, {"g": can_rec(GOOD)}, files={"busgold.bin": blob, "settings.cfg": "bvo=1\nbvp=2\n"})
    st = gstat(c2)
    assert st["n"] == n and st["nmsg"] == 3 and st["on"] == 1 and st["tol"] == 2 and st["file"] == 1
    time.sleep(1.0)
    assert gstat(c2)["msgs"] > 0 and gstat(c2)["devmsgs"] == 0, "the same bus against the loaded reference: compared, nothing off"
    for bad in (blob[:50], blob[:12] + b"\xff" * (len(blob) - 12), b"OTDG\x03" + blob[5:], b"garbage", b"", blob[:4] + b"\x01\x0b\x00\x00" + blob[8:]):
        c3, d3 = golden(spawn, monkeypatch, {"g": can_rec(GOOD)}, files={"busgold.bin": bad})
        assert gstat(c3)["n"] == 0, f"a damaged file leaves no half reference ({len(bad)} bytes)"


DEVIATIONS = [
    # name, frames of the live bus, extra gap bits, flag that must be marked, counter that must grow, counters that stay 0
    ("other_value", [(0x100, [1, 2, 3]), (0x200, [4, 9]), (0x300, [6])], 0, DV_DIFF, "diff", ("extra", "miss")),
    ("missing_frame", [(0x100, [1, 2, 3]), (0x300, [6])], 0, DV_MISS, "miss", ("diff", "extra")),
    ("extra_frame", [(0x100, [1, 2, 3]), (0x200, [4, 5]), (0x250, [7]), (0x300, [6])], 0, DV_EXTRA, "extra", ("diff", "miss")),
    ("late_frames", GOOD, 90, DV_TIME, "time", ("diff", "extra", "miss")),
]


@pytest.mark.parametrize("name,frames,gap,flag,counter,zero", DEVIATIONS)
def test_deviations_are_marked_and_counted(spawn, monkeypatch, name, frames, gap, flag, counter, zero):
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD), "v": can_rec(frames, gap)})
    if name == "late_frames":
        save_golden(c)
        assert c.request(0x43, 0x6e, bytes([14, 4, 2]))[0] == 0        # 25 %
    else:
        save_golden(c)
    time.sleep(0.5)
    assert gstat(c)["devmsgs"] == 0
    src(c, "v")
    assert wait_for(lambda: gstat(c)[counter] > 0, timeout=10), gstat(c)
    st = gstat(c)
    assert st["devmsgs"] > 0 and st["ok"] >= 1
    for z in zero:
        assert st[z] == 0, (z, st)
    assert any(m & flag for m in dev_marks(c)), (flag, dev_marks(c))
    assert st["what"] in (flag, DV_DIFF), st
    assert wait_for(lambda: re.search(r"gdev=([1-9]\d*)", (d / "busview.state").read_text()), timeout=3), "the state file shows the deviations"


def test_a_different_data_byte_marks_that_byte_and_the_crc_that_follows_from_it(spawn, monkeypatch):
    bad = [(0x100, [1, 2, 3]), (0x200, [4, 9]), (0x300, [6])]
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD), "v": can_rec(bad)})
    save_golden(c)
    src(c, "v")
    assert wait_for(lambda: gstat(c)["diff"] > 0, timeout=10)
    time.sleep(0.5)
    its = items(c)
    dev = [it for it in its if it[0] >> 1]
    assert dev and {it[1] for it in dev} <= {10, 11}, "CAN data byte (10) and CRC (11): the identifier, DLC, ACK and the other frames are fine"
    assert {it[4] for it in dev if it[1] == 10} == {9}, "the byte that is 9 instead of 5"
    assert all(it[0] >> 1 == DV_DIFF for it in dev)
    assert gstat(c)["diff"] % 2 == 0, "data and CRC of every copy"


def test_the_check_off_marks_nothing_and_the_tolerance_decides_timing(spawn, monkeypatch):
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD), "v": can_rec(GOOD, 90)})
    save_golden(c)
    assert c.request(0x43, 0x6e, bytes([14, 4, 0]))[0] == 0              # timing not checked
    src(c, "v")
    time.sleep(2.0)
    assert gstat(c)["msgs"] > 3 and gstat(c)["time"] == 0 and gstat(c)["devmsgs"] == 0, gstat(c)
    assert c.request(0x43, 0x6e, bytes([14, 4, 3]))[0] == 0              # 50 %: the gap of 90 bits (180 us on 400 us) is off by more
    assert c.request(0x43, 0x6e, bytes([14, 5, 1]))[0] == 0              # compare the stream again
    assert wait_for(lambda: gstat(c)["time"] > 0, timeout=5), gstat(c)
    assert c.request(0x43, 0x6e, bytes([14, 3, 0]))[0] == 0              # check off
    assert c.request(0x43, 0x6e, bytes([14, 5, 0]))[0] == 0
    assert c.request(0x43, 0x6e, bytes([14, 5, 1]))[0] == 0
    time.sleep(0.8)
    assert gstat(c)["devmsgs"] == 0 and dev_marks(c) == []
    assert c.request(0x43, 0x6e, bytes([14, 3, 2]))[0] == 1 and c.request(0x43, 0x6e, bytes([14, 4, 9]))[0] == 1


def test_clearing_deletes_the_reference_and_the_file(spawn, monkeypatch):
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD)})
    save_golden(c)
    assert (d / "busgold.bin").exists()
    assert gold(c, 1)[0] == 0
    assert gstat(c)["n"] == 0 and not (d / "busgold.bin").exists()
    assert c.request(0x43, 0x6e, bytes([14, 3, 1]))[0] == 2, "no reference: the check cannot be switched on"


def test_nothing_usable_in_the_stream_is_said_and_dmx_is_refused(spawn, monkeypatch):
    gen, tb, period, _ = SIM["dmx"]
    a, b = gen()
    monkeypatch.setenv("OTD_HINT_MS", "250")
    c, d = spawn(files={"r1.raw": raw(a)}, args=("-t", str(tb), "-1", f"file:r1.raw:{period}", "-2", "dc"))
    assert wait_for(lambda: state(d).get("state") == "active", timeout=25)
    assert gold(c, 0)[0] == 2 and gstat(c)["n"] == 0


def guide_rules(c):
    r = c.request(0x43, 0x6e, b"\x07")
    n = r[2]
    return [(r[23 + 60 * i], r[24 + 60 * i], r[25 + 60 * i], bytes(r[27 + 60 * i:27 + 60 * i + 56]).split(b"\0")[0].decode()) for i in range(n)]


def test_counters_in_suggested_and_on_the_card(spawn, monkeypatch):
    bad = [(0x100, [1, 2, 3]), (0x200, [4, 9]), (0x300, [6])]
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD), "v": can_rec(bad)})
    assert not [r for r in guide_rules(c) if r[2] in (7, 8)]
    save_golden(c)
    assert query(c, BQ["ID"], 0x200) == 0
    src(c, "v")
    assert wait_for(lambda: gstat(c)["diff"] > 0, timeout=10)
    time.sleep(1.5)
    rules = {r[2]: r for r in guide_rules(c)}
    assert 8 in rules and rules[8][:2] == (PG_BUS, 28) and "deviations from the golden bus" in rules[8][3], rules
    assert 7 in rules and rules[7][:2] == (PG_BUS, 22) and "hits of id 0x200" in rules[7][3], rules
    card = (d / "card.log").read_text().splitlines()
    assert any(ln.startswith("GOLDEN BUS|") and "deviations in" in ln and "other value" in ln for ln in card), card[-3:]
    n_cards = sum(ln.startswith("GOLDEN BUS|") for ln in card)
    assert 1 <= n_cards < 20, "the card is set at most every 0.5 s"


def open_bus_page(c):
    for _ in range(4):
        if c.status()["menu_page"] == PG_BUS:
            return
        c.ui_key(K["MENU-DISPLAY"])
        time.sleep(0.2)
    assert c.status()["menu_page"] == PG_BUS


def press_entry(c, e):
    """walk the cursor (V0 turns, one entry per turn) to the column of entry e, then press its row with the F key (F1..F5 = rows 0..4, six rows per column
    on this page); the sixth row is pressed with a click of V0"""
    from test_otd_menu_cards import fmenu
    per = fmenu(c)["per"]
    assert per in (6, 7)                                                 # 32 entries: balanced columns of 7 (the rows without a key are pressed with a click of V0)
    row = e % per
    target = e if row >= 5 else e // per * per
    while (fmenu(c)["cur"] != target) if row >= 5 else (fmenu(c)["cur"] // per != e // per):
        c.ui_key(K["FN-MRIGHT"])
        time.sleep(0.05)
    if row >= 5:
        click(c)
        if e in (20, 26, 27):                                            # FIND, GOLDEN CHECK, GOLDEN TIMING change their text: the click pressed and started the value mode, the next click leaves it
            click(c)
    else:
        press(c, "FN-%d" % (row + 1))
    time.sleep(0.25)


def test_the_menu_entries_search_and_keep_the_golden_bus(spawn, monkeypatch):
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD)}, files={"settings.cfg": "sound=0\n"})
    open_bus_page(c)
    from test_otd_menu_cards import fmenu
    assert fmenu(c)["pages"][PG_BUS] == (32, 32), "entries 30 and 31 (GRID, GRID OPT) are the newest; the page is full (MAXENT 32)"
    for _ in range(2):                                                   # FIND: Off -> I2C address -> Data byte -> CAN ID
        press_entry(c, 20)
    assert qstat(c)["kind"] == 2
    press_entry(c, 20)
    assert qstat(c)["kind"] == BQ["ID"]
    for _ in range(4):                                                   # FIND VALUE: a press adds 16
        press_entry(c, 21)
    assert qstat(c)["v"] == 64
    press_entry(c, 24)                                                   # STOP AT HIT
    assert qstat(c)["stop"] == 1
    press_entry(c, 25)                                                   # GOLDEN BUS: save
    assert gstat(c)["n"] > 20 and gstat(c)["on"] == 1 and (d / "busgold.bin").exists()
    press_entry(c, 26)                                                   # GOLDEN CHECK off, on
    assert gstat(c)["on"] == 0
    press_entry(c, 26)
    assert gstat(c)["on"] == 1
    press_entry(c, 27)                                                   # GOLDEN TIMING 25 % -> 50 %
    assert gstat(c)["tol"] == 3
    press_entry(c, 29)                                                   # GOLDEN CLEAR
    assert gstat(c)["n"] == 0 and not (d / "busgold.bin").exists()
    assert wait_for(lambda: all(k in (d / "settings.cfg").read_text() for k in ("bvq=3", "bvv=64", "bvk=1", "bvp=3")), timeout=15), (d / "settings.cfg").read_text()


def test_the_search_condition_is_a_setting_and_comes_back(spawn, monkeypatch):
    text = int.from_bytes(b"bus!", "little")
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD)}, files={"settings.cfg": f"bvq=5\nbve=4\nbva={text}\nbvb=0\nbvk=1\nbvv=7\n"})
    q = qstat(c)
    assert (q["kind"], q["tn"], q["text"], q["v"], q["stop"]) == (BQ["TEXT"], 4, b"bus!", 7, 1)
    c2, d2 = golden(spawn, monkeypatch, {"g": can_rec(GOOD)}, files={"settings.cfg": "bvq=9\nbve=99\nbva=1\nbvk=7\nbvp=9\nbvo=1\n"})
    q = qstat(c2)
    assert q["kind"] == 0 and q["tn"] == 0, "values out of range are dropped"
    assert gstat(c2)["tol"] == 2 and gstat(c2)["on"] == 1


# 3. status tones
def played(d):
    f = d / "sound.log"
    rows = [ln.split() for ln in f.read_text().splitlines()] if f.exists() else []
    return [(int(t), k, o) for t, k, o in rows if k.startswith("seq_")]


def notes_of(name):
    s = (OTD_DIR / "sound.c").read_text()
    m = re.search(r"static const struct note sq_%s\[\] = \{(.*?)\};" % name, s, re.S)
    return [(int(a), int(b)) for a, b in re.findall(r"\{(\d+), (\d+)\}", m.group(1))][:-1]    # the terminator {0, 0} is dropped


def test_the_four_status_codes_differ_in_pitch_course_and_length():
    sure, hit, dev = (notes_of(n) for n in ("bus_sure", "hit", "dev"))
    pitches = lambda seq: [hz for hz, ms in seq if hz]
    length = lambda seq: sum(ms for hz, ms in seq)
    p = [pitches(x) for x in (sure, hit, dev)]
    assert p[0] == sorted(p[0]) and len(set(p[0])) == 3, "sure: three rising steps"
    assert len(p[1]) == 2 and p[1][0] == p[1][1] and p[1][0] >= 3000, "hit: two equal high beeps"
    assert len(p[2]) == 2 and p[2][0] > p[2][1], "deviation: two falling steps"
    assert len({tuple(x) for x in p}) == 3, "no two patterns alike"
    assert all(length(x) <= 400 for x in (sure, hit, dev)), "short codes"
    assert "sq_fault" not in (OTD_DIR / "sound.c").read_text(), "the fourth code, the bus fault, is the double tick (no pitch): it cannot be mistaken for the three tone sequences"
    assert "SE_TICK2" in (OTD_DIR / "sound.c").read_text()
    doc = (OTD_DIR.parent.parent / "docs" / "sound.md").read_text()
    for name in ("seq_bus_sure", "seq_hit", "seq_dev", "tick2"):
        assert re.search(r"^\| .*`%s`" % name, doc, re.M), f"{name} is in the table of docs/sound.md"
    assert re.search(r"^\| Bus sure .*\n\| Hit .*\n\| Deviation .*\n\| (Bus )?[Ff]ault", doc, re.M), "the table lists the four codes"


def test_the_status_codes_sound_one_after_the_other_and_follow_bus_sound(spawn):
    c, d = spawn(files={"settings.cfg": "sound=2\nbussound=1\ngeiger=1\n"}, args=("-t", "14", "-1", "sine"))
    time.sleep(0.3)
    from test_otd_sound import log
    n0 = len(played(d))
    for code in range(4):
        assert c.request(0x43, 0x6e, bytes([15, 4, code]))[0] == 0
        time.sleep(0.3)
    names = [k for _, k, o in played(d)[n0:] if o == "ok"]
    assert names == ["seq_bus_sure", "seq_hit", "seq_dev"], names
    assert len(log(d, "tick2", "ok")) == 1, "the fault is the double tick"
    assert c.request(0x43, 0x6e, bytes([15, 4, 7]))[0] == 1
    c2, d2 = spawn(files={"settings.cfg": "sound=2\nbussound=0\ngeiger=0\n"}, args=("-t", "14", "-1", "sine"))
    time.sleep(0.3)
    n1 = len([1 for _, k, o in played(d2) if k != "seq_start"])
    assert [c2.request(0x43, 0x6e, bytes([15, 4, k]))[0] for k in range(4)] == [1, 1, 1, 1]
    assert len([1 for _, k, o in played(d2) if k != "seq_start"]) == n1 and not log(d2, "tick2"), "BUS SOUND off: the codes are silent (the fault follows GEIGER)"


def test_lasting_hits_and_deviations_are_limited_like_other_lasting_events(spawn):
    c, d = spawn(files={"settings.cfg": "sound=2\nbussound=1\n"}, args=("-t", "14", "-1", "sine"))
    time.sleep(0.3)
    n0 = len(played(d))
    for _ in range(24):                                              # a deviation in every record: 24 calls in 4.8 s
        c.request(0x43, 0x6e, bytes([15, 4, 2]))
        time.sleep(0.2)
    dev = [x for x in played(d)[n0:] if x[1] == "seq_dev"]
    ok = [x for x in dev if x[2] == "ok"]
    assert 5 <= len(ok) <= 11, f"the first five sound, then about one per second: {len(ok)}"
    assert len(dev) >= 24 - 1 and len([x for x in dev if x[2] == "drop"]) > 8
    first = ok[:5]
    assert all(b[0] - a[0] < 400 for a, b in zip(first, first[1:])), "the first five come as they happen"


def test_a_deviation_and_a_hit_sound_in_the_flow(spawn, monkeypatch):
    bad = [(0x100, [1, 2, 3]), (0x200, [4, 9]), (0x300, [6])]
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD), "v": can_rec(bad)}, files={"settings.cfg": "sound=2\nbussound=1\ngeiger=1\n"})
    save_golden(c)
    assert query(c, BQ["ID"], 0x200) == 0
    src(c, "v")
    assert wait_for(lambda: gstat(c)["diff"] > 0 and qstat(c)["hits"] > 0, timeout=10)
    time.sleep(0.5)
    names = {k for _, k, o in played(d) if o == "ok"}
    assert {"seq_dev", "seq_hit"} <= names, names


# 4. the knob LED pulses for the tip pointer
from test_otd_guidance import TIP, guide, on  # noqa: E402,F401


def led_rows(d):
    f = d / "led.log"
    return [tuple(int(x) for x in ln.split()) for ln in f.read_text().splitlines()] if f.exists() else []


def knob_toggles(d, t_from=0):
    """(ms, state) of the changes of the knob LED (bit 0x01) of the key LED mask"""
    out, last = [], None
    for t, m in led_rows(d):
        b = m & 1
        if b != last and t >= t_from:
            out.append((t, b))
        last = b
    return out


def tip_pointer(c):
    c.request(0x43, 0x6e, bytes([2]))                                         # forget the seen tips
    c.request(0x43, 0x6e, bytes([9, TIP["scheme"]]))
    g = wait_for(lambda: (gg := guide(c)) and gg["target_live"] and gg, timeout=30)
    assert g, "the tip points at the entry"


def test_the_knob_led_pulses_on_and_off_while_a_tip_points_and_never_faster_than_250_ms(spawn, monkeypatch, on):
    monkeypatch.setenv("OTD_LED", "1")
    c, d = spawn(files={"settings.cfg": "ledlevel=2\nannot=0\n"}, args=("-t", "14", "-1", "sine"))  # annot=0: the automatic ANNOTATE tip (pointer of its own) must not come first
    time.sleep(2.4)                                                          # the boot animation (1.8 s) is over
    t_ref = led_rows(d)[-1][0] if led_rows(d) else 0
    assert len(knob_toggles(d, t_ref + 1)) == 0, "no pointer, no pulse"
    tip_pointer(c)
    time.sleep(3.2)
    tg = [x for x in knob_toggles(d) if x[0] > t_ref]
    assert len(tg) >= 6, tg
    gaps = [b[0] - a[0] for a, b in zip(tg, tg[1:])]
    assert min(gaps) >= 250, f"on / off steps of at least 250 ms (no PWM): {gaps}"
    assert max(gaps) <= 450, gaps
    assert {b for _, b in tg} == {0, 1}
    masks = {m for _, m in led_rows(d)}
    assert all(m & ~0x7F == 0 for m in masks), "only the seven LEDs"
    press(c, "FN-0"); time.sleep(0.2); press(c, "FN-3")  # the user presses the entry: the pointer is done
    assert wait_for(lambda: guide(c)["target_live"] == 0, timeout=3)
    time.sleep(0.6)
    n = len(knob_toggles(d))
    time.sleep(1.5)
    assert len(knob_toggles(d)) == n, "no more pulsing after the pointer"


@pytest.mark.parametrize("level,pulse", [(1, False), (0, False)])
def test_the_pulse_is_switchable_and_off_means_off(spawn, monkeypatch, on, level, pulse):
    monkeypatch.setenv("OTD_LED", "1")
    c, d = spawn(files={"settings.cfg": f"ledlevel={level}\n"}, args=("-t", "14", "-1", "sine"))
    time.sleep(2.4)
    t_ref = led_rows(d)[-1][0] if led_rows(d) else 0
    tip_pointer(c)
    time.sleep(2.5)
    assert len([x for x in knob_toggles(d) if x[0] > t_ref]) == 0, "the pointer does not pulse the LED when the setting says so"
    if level == 0:
        assert led_rows(d)[-1][1] == 0, "KEY LEDS off: all dark"


def test_without_the_led_module_nothing_is_driven(spawn, on):
    c, d = spawn(files={"settings.cfg": "ledlevel=2\n"}, args=("-t", "14", "-1", "sine"))                 # no -K, no OTD_LED: the original program drives the panel
    time.sleep(2.4)
    tip_pointer(c)
    time.sleep(1.5)
    assert led_rows(d) == []


def test_key_leds_entry_has_three_values_and_the_old_setting_still_means_on(spawn, on):
    c, d = spawn(files={"settings.cfg": "ledlevel=1\nsound=0\n"}, args=("-t", "14", "-1", "sine"))
    c.ui_key(K["MENU-UTILITY"])
    assert c.status()["menu_page"] == PG_SYS
    walk = [0]
    from test_otd_menu_cards import fmenu
    while fmenu(c)["cur"] != 7:
        c.ui_key(K["FN-MRIGHT"]); time.sleep(0.05); walk[0] += 1
        assert walk[0] < 20
    click(c)                                                                  # a click presses: On -> On, pulse tips
    time.sleep(0.3)
    click(c)                                                                  # back to the walk
    assert wait_for(lambda: "ledlevel=2" in (d / "settings.cfg").read_text(), timeout=15), (d / "settings.cfg").read_text()


# the new paths under AddressSanitizer + UBSan
import os  # noqa: E402
import subprocess  # noqa: E402

from test_otd_host import ASSETS, Client  # noqa: E402

SAN_MARKERS = (b"AddressSanitizer", b"runtime error", b"LeakSanitizer", b"UndefinedBehaviorSanitizer")


@pytest.fixture
def spawn_asan(tmp_path):
    """like spawn, but the sanitizer build; at the end the output of the process must hold no report"""
    r = subprocess.run(["make", "-C", str(OTD_DIR), "otd_host_asan"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    procs = []

    def _spawn(files=None, args=("-t", "14"), d=None):
        d = d or tmp_path / f"s{len(procs)}"
        d.mkdir(exist_ok=True)
        for n, t in (files or {}).items():
            (d / n).write_bytes(t) if isinstance(t, bytes) else (d / n).write_text(t)
        env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0:abort_on_error=0")
        p = subprocess.Popen([str(OTD_DIR / "otd_host_asan"), "-a", str(ASSETS), "-l", "otd.sock", *args], cwd=d, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        c = Client(d / "otd.sock")
        procs.append((p, c))
        return c, d

    yield _spawn
    for p, c in procs:
        alive = p.poll() is None
        try:
            c.request(0x43, 0x7e)
        except Exception:
            pass
        try:
            out, _ = p.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
        c.close()
        assert alive, "the process ended before the test did: " + out.decode(errors="replace")[-2000:]
        assert not any(m in out for m in SAN_MARKERS), out.decode(errors="replace")[-3000:]


def test_search_stop_golden_history_and_the_menu_run_clean_under_asan(spawn_asan, monkeypatch):
    other = [(0x100, [1, 2, 3]), (0x555, [9]), (0x300, [6])]
    bad = [(0x100, [1, 2, 3]), (0x200, [4, 9]), (0x300, [6])]
    miss = [(0x100, [1, 2, 3]), (0x300, [6])]
    extra = [(0x100, [1, 2, 3]), (0x200, [4, 5]), (0x250, [7]), (0x300, [6])]
    recs = {"g": can_rec(GOOD), "o": can_rec(other), "b": can_rec(bad), "m": can_rec(miss), "x": can_rec(extra), "l": can_rec(GOOD, 90)}
    c, d = bus(spawn_asan, monkeypatch, recs, "g", files={"settings.cfg": "sound=2\nbussound=1\n"})
    assert the_stream_has(d, 8)
    save_golden(c)
    for name, counter in (("b", "diff"), ("m", "miss"), ("x", "extra"), ("l", "time")):
        src(c, name)
        assert wait_for(lambda: gstat(c)[counter] > 0, timeout=40), (name, gstat(c))
        assert len(items(c)) > 0 and c.request(0x43, 0x6e, bytes([14, 8]))[0] == 0
    for kind, v, t in ((BQ["ID"], 0x555, b""), (BQ["TEXT"], 0, b"abcdefgh"), (BQ["ERR"], 0, b""), (BQ["ADDR"], 0x48, b""), (BQ["BYTE"], 9, b"")):
        assert query(c, kind, v, t) == 0
        assert qstat(c)["kind"] == kind
    assert query(c, BQ["ID"], 0x555) == 0
    assert c.request(0x43, 0x6e, bytes([15, 3, 1]))[0] == 0
    src(c, "o")
    assert wait_for(lambda: c.status()["mode"] == 1, timeout=40), "stop at hit"
    from test_otd_history import fill, hist, info, run_search
    # STOP AT HIT is still armed and source "o" carries the hit (id 0x555) in every record: the run would stop after a random number of records, so fill() could not reach 60. Disarm it first.
    assert c.request(0x43, 0x6e, bytes([15, 3, 0]))[0] == 0
    assert c.config(mode=0) == 0
    hist(c, 5, 2, fmt="B")
    fill(c, 60, timeout=60)
    src(c, "g")
    fill(c, 120, timeout=60)
    assert c.config(mode=1) == 0
    hits, _, _ = run_search(c, 7, 0)
    assert isinstance(hits, list)
    assert hist(c, 1, 1, fmt="H")[0] == 0
    for _ in range(4):
        c.request(0x43, 0x6e, bytes([15, 2, 0]))
        time.sleep(0.3)
    blob = (d / "busgold.bin").read_bytes()
    assert gold(c, 1)[0] == 0
    (d / "busgold.bin").write_bytes(blob[:100])
    assert gold(c, 6)[0] != 0 and gstat(c)["n"] == 0
    (d / "busgold.bin").write_bytes(blob)
    assert gold(c, 6)[0] == 0 and gstat(c)["n"] > 0
    open_bus_page(c)
    for e in (20, 21, 22, 23, 24, 25, 26, 27, 28, 29):
        press_entry(c, e)
    assert c.status()["menu_page"] != -1


def test_the_pulse_runs_clean_under_asan(spawn_asan, monkeypatch, on):
    monkeypatch.setenv("OTD_LED", "1")
    c, d = spawn_asan(files={"settings.cfg": "ledlevel=2\n"}, args=("-t", "14", "-1", "sine"))
    time.sleep(3.0)
    tip_pointer(c)
    time.sleep(2.0)
    assert len(knob_toggles(d)) >= 4


def test_the_busgold_functions_in_the_fuzz_harness(tmp_path):
    r = subprocess.run(["make", "-C", str(OTD_DIR), "fuzz_busview_asan"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    files = []
    for name, a in (("can", syn.can_record([(0x2B0, list(range(8))), (0x123, [0xDE, 0xAD]), (0x2B0, list(range(8)))], 500000, 400)), ("uart", syn.uart_record("Hello, bus!", 115200, 2000))):
        p = tmp_path / f"{name}.raw"
        p.write_bytes(raw(a))
        files.append(str(p))
    a, b = syn.i2c_record([(0x48, 0, [0x5A, 0x3C], 1, [1, 1])], 100000, 1000)
    for name, x in (("i2ca", a), ("i2cb", b)):
        p = tmp_path / f"{name}.raw"
        p.write_bytes(raw(x))
        files.append(str(p))
    for seed in (1, 2, 3, 4):
        r = subprocess.run([str(OTD_DIR / "fuzz_busview_asan"), str(seed), "250", *files], capture_output=True, text=True, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"))
        assert r.returncode == 0, r.stdout + r.stderr[-2000:]
        assert "decodes with events" in r.stdout
