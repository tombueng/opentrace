"""Regression tests: hit tick limit, atomic busgold.bin, stop at hit pins the hit, settings buffer, text context, golden file checksum and
loading, sliced golden comparison, buffer sizes. Host simulation, plus a C unit program (otd_r7_unit.c) for busgold.c."""
import os
import re
import struct
import subprocess
import time
from pathlib import Path

import pytest

from test_otd_busview import state
from test_otd_history import hist, info, pinfo, plist
from test_otd_host import OTD_DIR, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_ui_details import (BQ, GOOD, bus, can_rec, gold, gstat, qstat, query, save_golden, src,  # noqa: F401
                             the_stream_has, golden)
from test_otd_sound import log
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

SRC = OTD_DIR


def fnv(b):
    h = 2166136261
    for x in b:
        h = ((h ^ x) * 16777619) & 0xFFFFFFFF
    return h


def v2_file(bus_=11, period=400, items=((0, 0x100, 8, 0, 0), (50, 0x1, 9, 0, 0)), cs=True, version=2):
    body = b"OTDG" + bytes([version, bus_]) + struct.pack("<H", len(items)) + struct.pack("<I", period)
    for t, v, kind, flags, msg in items:
        body += struct.pack("<IIBBH", t, v, kind, flags, msg)
    return body + (struct.pack("<I", fnv(body)) if version == 2 and cs else b"")


# 1. the tick of a hit
def test_a_lasting_hit_ticks_five_times_then_once_per_second(spawn, monkeypatch):
    c, d = bus(spawn, monkeypatch, {"g": can_rec(GOOD), "h": can_rec([(0x100, [1, 2, 3]), (0x200, [4, 5]), (0x300, [7])])}, "g",
               files={"settings.cfg": "sound=2\nclick=0\ngeiger=1\nbussound=1\n"})
    assert the_stream_has(d)
    assert query(c, BQ["ID"], 0x100) == 0
    t0 = time.time()
    for i in range(40):                                              # a new hit about every 0.1 s: the source alternates (the stream takes only records that differ from the one before)
        src(c, "h" if i % 2 == 0 else "g")
        time.sleep(0.1)
    dt = time.time() - t0
    hits = qstat(c)["hits"]
    ok = len(log(d, "hittick", "ok"))
    assert hits >= 12, hits
    # no record tick without a trigger (geiger=1), so what sounded is the tick of the hits: limited like the tone
    assert ok <= 5 + int(dt) + 2, (ok, hits, dt)
    assert len(log(d, "hittick", "drop")) > 10, "the others were held back"


# 2. busgold.bin atomic
def test_saving_goes_through_a_temp_file_and_a_failed_write_keeps_the_old_reference(spawn, monkeypatch):
    other = [(0x100, [1, 2, 3]), (0x200, [4, 5]), (0x300, [6]), (0x400, [8, 9])]
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD), "o": can_rec(other)})
    save_golden(c)
    f = d / "busgold.bin"
    assert f.exists() and not (d / "busgold.tmp").exists(), "no temp file is left behind"
    first = f.read_bytes()
    (d / "busgold.tmp").mkdir()                                      # the temp file cannot be created: a full or read-only flash
    src(c, "o")
    assert wait_for(lambda: int(state(d).get("sn", 0)) >= 14, timeout=10)
    time.sleep(0.5)
    r = gold(c, 0)
    assert r[0] == 3, f"saved in memory, file not written: {r.hex()}"
    assert f.read_bytes() == first, "the file on flash is the old reference, untouched"
    (d / "busgold.tmp").rmdir()
    r = gold(c, 0)
    assert r[0] == 0 and f.read_bytes() != first and not (d / "busgold.tmp").exists()


def test_a_damaged_file_is_said_and_the_check_stays_off(spawn, monkeypatch):
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD)})
    save_golden(c)
    blob = (d / "busgold.bin").read_bytes()
    bad = blob[:40] + bytes([blob[40] ^ 1]) + blob[41:]               # a bit error: the checksum
    c2, d2 = golden(spawn, monkeypatch, {"g": can_rec(GOOD)}, files={"busgold.bin": bad, "settings.cfg": "bvo=1\n"})
    st = gstat(c2)
    assert st["n"] == 0 and st["on"] == 0, st
    assert wait_for(lambda: "file damaged" in (d2 / "notice.log").read_text() if (d2 / "notice.log").exists() else True, timeout=2)


def test_loading_a_file_never_clears_the_reference_in_memory(spawn, monkeypatch):
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD)})
    n = save_golden(c)
    f = d / "busgold.bin"
    good = f.read_bytes()
    f.write_bytes(good[:60])                                          # damaged on flash
    assert gold(c, 6)[0] != 0
    assert gstat(c)["n"] == n, "the valid reference in memory stays"
    f.unlink()
    assert gold(c, 6)[0] != 0 and gstat(c)["n"] == n
    f.write_bytes(good)
    assert gold(c, 6)[0] == 0 and gstat(c)["n"] == n


# 6. file checks
@pytest.mark.parametrize("name,blob,ok", [
    ("v2 good", v2_file(), True),
    ("v1 without checksum", v2_file(version=1), True),
    ("v2 without checksum", v2_file(cs=False), False),
    ("v2 wrong checksum", v2_file()[:-1] + b"\x55", False),
    ("bus not a decoder", v2_file(bus_=99), False),
    ("bus none", v2_file(bus_=0), False),
    ("period 0", v2_file(period=0), False),
    ("kind unknown", v2_file(items=((0, 1, 250, 0, 0),)), False),
])
def test_the_golden_file_is_checked(spawn, monkeypatch, name, blob, ok):
    c, d = golden(spawn, monkeypatch, {"g": can_rec(GOOD)}, files={"busgold.bin": blob})
    assert (gstat(c)["n"] > 0) == ok, name


# 3. stop at hit pins the hit
def test_stop_at_hit_pins_the_hit_record_or_says_it_was_not_stored(spawn, monkeypatch):
    other = [(0x100, [1, 2, 3]), (0x555, [9]), (0x300, [6])]
    for store in (1, 0):
        c, d = bus(spawn, monkeypatch, {"g": can_rec(GOOD), "o": can_rec(other)}, "g")
        assert the_stream_has(d)
        time.sleep(0.5)
        assert c.request(0x43, 0x75, bytes([5, store]))[0] == 0
        n0 = info(c)["count"]
        assert query(c, BQ["ID"], 0x555) == 0
        assert c.request(0x43, 0x6e, bytes([15, 3, 1]))[0] == 0
        src(c, "o")
        assert wait_for(lambda: c.status()["mode"] == 1, timeout=10), "stopped"
        assert qstat(c)["hits"] == 1
        if store:
            n = info(c)["count"]
            assert plist(c) == [n], f"the newest record is pinned: {plist(c)} of {n}"
        else:
            assert info(c)["count"] == n0 and pinfo(c)["pins"] == 0, "nothing stored: no old record is pinned instead"


# 4. settings buffer
def test_settings_buffer_holds_the_largest_file_and_is_checked_before_the_blocks():
    m = (SRC / "menu.c").read_text()
    assert "char b[4096], *p = b;" in m
    body = m[m.index("static void settings_write(void)"):m.index("void settings_poll(void)")]
    assert body.count("FIT();") >= 4 and "write_out:" in body, "room is checked before every block of another module"


def test_the_largest_settings_file_fits_with_room_to_spare(spawn, monkeypatch):
    monkeypatch.setenv("OTD_SETTINGS_MS", "10")
    cfg = "".join(f"{k}=4294967295\n" for k in (
        "sleep brightness persist avg cards hint fkeys ledlevel menurows uizoom bussound tips tipson annot tourbadge suggest sub0 sub1 snapcur sound click geiger jingle "
        "sound_direct scheme rcards carpg care bvm bvr bvg bvc bvf bvh bvs bvt bvw bvl bvy bvn bvj bvk bvo bvp bvq bve bvz bvv bva bvb bvd0 bvd1 bvd2 bvd3 bvd4 bvd5 bvd6 bvd7 pina pinb pinc pind pine pinf ping pinh").split())
    cfg += "".join(f"sv{i}=4294967295\n" for i in range(6)) + "".join(f"sn{s}{i}=4294967295\n" for s in ("aa", "ab") for i in range(9))
    c, d = spawn(files={"settings.cfg": cfg}, args=("-t", "14", "-1", "sine"))
    time.sleep(0.5)
    assert query(c, BQ["ID"], 7) == 0                                # a change of a setting: the file is written again
    time.sleep(1.0)
    text = (d / "settings.cfg").read_text()
    keys = re.findall(r"^([a-z0-9_]+)=", text, re.M)
    assert text.endswith("\n") and "mout=" in text and len(text) < 4096
    # the worst case of every line the file can have: key + '=' + 10 digits + newline, all optional keys present
    extra = ["pin" + ch for ch in "abcdefgh"] + [f"bvd{i}" for i in range(8)] + [f"sv{i}" for i in range(6)] + [f"sn{s}{i}" for s in ("aa", "ab") for i in range(9)] + ["bg"]
    worst = sum(len(k) + 12 for k in set(keys) | set(extra)) + 24
    assert worst < 4096 - 768, f"worst case {worst} bytes: every check of the writer keeps 768 bytes in reserve"


# 5, 7: unit program
@pytest.fixture(scope="module")
def unit(tmp_path_factory):
    exe = OTD_DIR.parent.parent / "tools" / "work" / "r7unit"
    exe.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["gcc", "-DHOST", "-Wall", "-Wextra", "-fsanitize=address,undefined", f"-I{OTD_DIR}", "-o", str(exe), str(Path(__file__).with_name("otd_r7_unit.c"))] + \
          [str(OTD_DIR / f) for f in ("busgold.c", "busstream.c", "busdec.c", "detect.c")] + ["-lm"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    r = subprocess.run([str(exe)], capture_output=True, text=True, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"))
    return dict(l.split() for l in r.stdout.splitlines() if len(l.split()) == 2), r


@pytest.mark.parametrize("name", ["text_found_whole", "text_8_marked", "context_is_message_start", "text_rescan_keeps_marks", "short_context_keeps_marks"])
def test_text_search_context_and_marks(unit, name):
    res, r = unit
    assert res.get(name) == "ok", r.stdout + r.stderr


@pytest.mark.parametrize("name", ["slice_first_call_stops", "slice_all_messages_in_the_end", "slice_many_calls", "slice_bounded_per_call", "slice_nothing_lost"])
def test_the_golden_assignment_works_in_slices(unit, name):
    res, r = unit
    assert res.get(name) == "ok", r.stdout + r.stderr


@pytest.mark.parametrize("name", ["pack_length", "unpack_ok", "bit_error_refused", "cut_refused", "v1_still_read"])
def test_golden_file_format_2(unit, name):
    res, r = unit
    assert res.get(name) == "ok", r.stdout + r.stderr


def test_the_comparison_goes_on_after_a_slice_when_nothing_new_arrives():
    s = (SRC / "busview.c").read_text()
    assert "void busview_poll(void)" in s and "gd_more()" in s
    assert "busview_poll();" in (SRC / "main.c").read_text()


# 8. buffer sizes, text from settings
def test_buffers_have_room_for_the_longest_texts():
    s = (SRC / "busview.c").read_text()
    assert "char t[112];" in s and "char t[80];" not in s[s.index("static void stream_scan"):s.index("static void mk_build")]
    assert '" msg"' not in s, "GOLDEN DEV: 10 + 4 + 10 digits fit the 28 bytes of a menu value"
    assert s.count("static unsigned char buf[GD_FILE_MAX]") == 0, "one buffer for all golden file work"


def test_a_text_condition_with_unprintable_characters_ends_at_the_first_of_them(spawn):
    abcd = int.from_bytes(b"ABCD", "little")
    c, d = spawn(files={"settings.cfg": f"bvq=5\nbve=8\nbva={abcd}\nbvb=0\n"}, args=("-t", "14", "-1", "sine"))
    q = qstat(c)
    assert q["kind"] == BQ["TEXT"] and q["tn"] == 4 and q["text"] == b"ABCD", q
