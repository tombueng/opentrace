"""Robustness tests of otd: one test per reviewed finding, plus a short run of the link fuzzer (tools/otd_fuzz.py) in the sanitizer build.
Host build like test_otd_host.py; the AddressSanitizer tests use `make host-asan` and are skipped when the toolchain cannot build it."""
import os
import struct
import subprocess
import time
from pathlib import Path

import pytest

import otd_fuzz
from test_otd_host import ASSETS, OTD_DIR, Client, binary, cli, frame, pytestmark, start  # noqa: F401  (fixtures)
from test_otd_ui import spawn, wait_for  # noqa: F401  (fixtures)

FB_BYTES = 800 * 480 * 2


# sanitizer build
@pytest.fixture(scope="session")
def asan_binary():
    r = subprocess.run(["make", "-C", str(OTD_DIR), "host-asan"], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("sanitizer build not available: " + (r.stderr or r.stdout)[-300:])
    return OTD_DIR / "otd_host_asan"


@pytest.fixture
def start_asan(asan_binary, tmp_path):
    """start_asan(*args) -> Client on otd_host_asan; at the end the process must be alive and its stderr free of sanitizer reports"""
    started = []

    def _start(*args):
        d = tmp_path / f"a{len(started)}"
        d.mkdir()
        err = open(d / "stderr.txt", "wb")
        env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0", UBSAN_OPTIONS="print_stacktrace=1")
        proc = subprocess.Popen([str(asan_binary), "-a", str(ASSETS), "-l", "otd.sock", *args], cwd=d, stdout=subprocess.DEVNULL, stderr=err, env=env)
        cli_ = Client(d / "otd.sock")
        started.append((proc, cli_, d))
        return cli_

    yield _start
    for proc, c, d in started:
        alive = proc.poll() is None
        try:
            c.request(0x43, 0x7E)
        except Exception:
            pass
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        c.close()
        text = (d / "stderr.txt").read_bytes().decode("latin-1")
        assert alive, "otd_host_asan died:\n" + text[-3000:]
        assert not any(m.decode() in text for m in otd_fuzz.SAN_MARKERS), text[-3000:]


# link.c
def test_blit_offset_does_not_wrap_around(cli):
    """0x65: offset + length must not wrap in 32 bit (0xFFFFFFF0 + 32) and write outside the frame buffer"""
    assert cli.request(0x43, 0x65, struct.pack("<I", 0xFFFFFFF0) + bytes(32)) == b"\x01"
    assert cli.request(0x43, 0x65, struct.pack("<I", 0x80000000) + bytes(8)) == b"\x01"
    assert cli.request(0x43, 0x65, struct.pack("<I", FB_BYTES + 1)) == b"\x01"
    assert cli.request(0x43, 0x65, struct.pack("<I", FB_BYTES - 4) + bytes(4)) == b"\x00"       # the last bytes stay writable
    assert cli.echo(b"alive") == b"alive"


def test_acquire_delay_and_timeout_are_clamped(cli):
    """0x62: a delay of 2^32 us (71 min) or a timeout of 65 s must not starve the watchdog heartbeat; limits are 2 s / 10 s"""
    t0 = time.time()
    r = cli.request(0x43, 0x62, struct.pack("<IH", 0xFFFFFFFF, 3000))
    dt = time.time() - t0
    assert r[0] == 0 and 1.8 < dt < 6, (r[:3], dt)
    assert cli.echo(b"alive") == b"alive"


def test_register_sleep_budget(cli):
    """0x60 op 1: one pause > 200 ms or more than 3 s in one frame is refused with an error record (index of the record)"""
    t0 = time.time()
    assert cli.request(0x43, 0x60, struct.pack("<BBH", 1, 0, 30000)) == b"\x01\x00"            # 300 ms: refused at once
    assert time.time() - t0 < 1
    pl = struct.pack("<BBH", 0, 0x18, 1000) + struct.pack("<BBH", 1, 0, 20000) * 20           # 20 x 200 ms
    t0 = time.time()
    r = cli.request(0x43, 0x60, pl)
    dt = time.time() - t0
    assert r == b"\x01\x10" and 2.5 < dt < 4.5, (r, dt)                                        # record 16 (index 16 with the write in front)
    assert cli.request(0x43, 0x60, struct.pack("<BBH", 1, 0, 1) + struct.pack("<BBH", 0, 0x18, 19000)) == b"\x00"   # normal use is untouched


def test_garbage_flood_is_skipped_fast(cli):
    """resync: 64 KB of bytes without a frame head and 13000 heads with length 1 must not take quadratic time"""
    t0 = time.time()
    cli.s.sendall(bytes([1]) * 65000)
    assert cli.echo(b"x") == b"x"
    cli.s.sendall(bytes([0x53, 1, 0, 0, 0]) * 13000)                                            # length 1: no frame, skipped
    assert cli.echo(b"y") == b"y"
    assert time.time() - t0 < 5


def test_half_frame_expires(cli):
    """a frame that claims 65535 bytes and then stops (host gone, new session) must not swallow the next frames:
    after 3 s without data the half frame is dropped"""
    cli.s.sendall(bytes([0x53, 0xFF, 0xFF, 0x00, 0x01, 0x02]))
    time.sleep(3.6)
    assert cli.echo(b"after") == b"after"


def test_read_file_refuses_cut_paths_and_never_blocks(cli, tmp_path):
    """0x10: a path of more than 1023 bytes is refused, not cut to another file name; a FIFO without writer must not block the device"""
    f = tmp_path / "secret.bin"
    f.write_bytes(b"data")
    path = b"/" * (1023 - len(str(f))) + str(f).encode()
    assert len(path) == 1023

    def read(p):
        cli.s.sendall(frame(0x53, 0x10, b"\x00" + p))
        got = b""
        while True:
            h, c, pl = cli.recv()
            assert (h, c) == (0x53, 0x90)
            if pl[0] == 2:
                return got
            got += pl[1:]

    assert read(path) == b"data"                                                                # exactly 1023 bytes: fine
    assert read(path + b"JUNK") == b""                                                          # 1027: refused, not cut to the first name
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    t0 = time.time()
    assert read(str(fifo).encode()) == b""
    assert time.time() - t0 < 5
    assert cli.echo(b"alive") == b"alive"


def test_write_file_refuses_long_paths(cli, tmp_path):
    """0x50: the same for writing; a cut path must not create a file the sender never named"""
    f = tmp_path / "w.bin"
    path = b"/" * (1023 - len(str(f))) + str(f).encode()
    assert cli.request(0x43, 0x50, b"\x00" + path + b"JUNK") == b"\x01"
    assert not f.exists()
    assert cli.request(0x43, 0x50, b"\x00" + path) == b""
    assert cli.request(0x43, 0x50, b"\x01abc") == b""
    assert cli.request(0x43, 0x50, b"\x02" + bytes([(97 + 98 + 99) & 255])) == b""
    assert f.read_bytes() == b"abc"


# menu, ticker, keys
def test_pulse_time_step_from_500_ms(cli):
    """time_step(): 5 x 10^9 must not wrap to 705 ms in 32 bit; the step after 500 ms is 1 s"""
    assert cli.config(tb=14, trig=1, neg=0, when=2, time_ns=500_000_000) == 0
    assert cli.ui_key(42) == 0 and cli.ui_key(42) == 0                                          # TG-MENU twice: page "Trigger type"
    assert cli.status()["menu_page"] == 5
    assert cli.ui_key(4) == 0                                                                   # F4: TIME +
    assert cli.status()["pulse_time_ns"] == 1_000_000_000
    assert cli.ui_key(3) == 0                                                                   # F3: TIME -
    assert cli.status()["pulse_time_ns"] == 500_000_000


def test_unknown_key_code_is_logged_with_all_digits(spawn):
    """panel_key(): codes 0x100..0xFFF keep their high digit in the log"""
    c, d = spawn()
    c.request(0x43, 0x67, struct.pack("<H", 0x123))
    assert wait_for(lambda: (d / "otd.keys").exists() and b"code=0x" in (d / "otd.keys").read_bytes(), 5)
    assert b"code=0x123 (291)" in (d / "otd.keys").read_bytes()
    assert c.echo(b"x") == b"x"


def test_sim_source_with_unusable_parameters_is_refused(cli):
    """0x69 (host only): a negative frequency must not give a negative table index in the UART / CAN models"""
    for spec in ("can:-500000", "uart:-9600", "sine:nan", "sine:inf", "square:-1", "sine:1e30", "sine:1000:1e9", "i2c:-1"):
        assert cli.set_src(0, spec) == 1, spec
    assert cli.set_src(0, "sine:1000:50") == 0
    assert cli.set_src(0, "can") == 0
    assert cli.echo(b"x") == b"x"


def test_simulated_uart_and_can_before_time_zero(start_asan):
    """hw_sim: a record that starts before the simulated time zero (long sample period, trigger shortly after the start; the registers
    of 0x60 may set any combination) must not index the UART / CAN tables negatively"""
    c = start_asan("-t", "14", "-1", "uart", "-2", "can")
    assert c.write_regs([(0x02, 0xFFFF), (0x03, 0), (0x0D, 0), (0x0E, 0), (0x0F, 0), (0x2E, 1), (0x2D, 2), (0x2D, 0)]) == b"\x00"
    info, a, b = c.acquire(3000)
    assert info["ok"]
    for spec in ("can:500000", "i2c:100000", "i2cclk", "ringing:0", "uart:9600"):
        assert c.set_src(0, spec) == 0
        assert c.set_src(1, spec) == 0
        assert c.acquire(3000)[0]["ok"], spec
    assert c.echo(b"x") == b"x"


def test_ticker_repeat_counter_is_bounded(start_asan):
    """remote_log(): the repeat counter is limited; at 100000 the ticker line (48 bytes) must not overflow when that entry
    sits in the fourth line. Needs the sanitizer build (the stack buffer is small and in ui.c)."""
    c = start_asan("-t", "14")
    pl = struct.pack("<BBhHBB", 14, 0, -1000, 0xFFFF, 0, 2)                                     # "CONFIG tb=14 rise lv=-1000 normal single": 40 characters
    f = frame(0x43, 0x70, pl)
    for _ in range(200):
        c.s.sendall(f * 600)
        c._recvn(600 * 6)                                                                       # the 600 answers (6 bytes each): never leave the device blocked on a full socket
    assert c.echo(b"x") == b"x"
    for key in (20, 21, 22):                                                                    # three newer entries: the repeated one moves to line 4
        assert c.ui_key(key) == 0
    time.sleep(0.5)                                                                             # two UI ticks draw the ticker
    assert c.echo(b"y") == b"y"


def test_detect_survives_config_to_a_scan_timebase(start_asan):
    """autodet: CONFIG tb=23..31 during DETECT must not index probed[] / topscore[] / topc[] beyond TB_HI"""
    c = start_asan("-t", "14")
    assert c.detect(0)["result"] == 0
    assert c.config(tb=23) == 0
    time.sleep(4.5)
    assert c.config(tb=14, mode=0) == 0
    d = wait_for(lambda: (x := c.detect(1))["state"] not in (0, 1) and x, 30)
    assert d and d["state"] in (2, 3), d
    assert c.echo(b"x") == b"x"


# assets
def test_damaged_font_and_missing_assets_end_the_program_cleanly(binary, tmp_path):
    """ui_init() exits with 5 (boot.sh then starts the original program); font.bin must be validated, not trusted"""
    good = (ASSETS / "font.bin").read_bytes()
    bad_tab = bytearray(good)
    bad_tab[4:6] = struct.pack("<H", 65535)                                                     # first table claims 65535 glyphs
    bad_off = bytearray(good)
    n0 = struct.unpack("<H", good[4:6])[0]
    assert n0 > 2
    bad_off[4 + 4 + 8:4 + 4 + 12] = struct.pack("<I", 0x7FFF0000)                              # bitmap offset of the first glyph beyond the blob
    cases = {"truncated": good[:len(good) // 2], "tiny": good[:5], "table": bytes(bad_tab), "offset": bytes(bad_off)}
    for name, blob in cases.items():
        d = tmp_path / name
        d.mkdir()
        (d / "bg.raw").symlink_to(ASSETS / "bg.raw")
        (d / "font.bin").write_bytes(blob)
        p = subprocess.run([str(binary), "-a", str(d), "-l", "s.sock", "-n", "1"], cwd=d, capture_output=True, timeout=20)
        assert p.returncode == 5, (name, p.returncode, p.stderr[-300:])
    d = tmp_path / "nobg"
    d.mkdir()
    (d / "font.bin").write_bytes(good)
    assert subprocess.run([str(binary), "-a", str(d), "-l", "s.sock"], cwd=d, capture_output=True, timeout=20).returncode == 5
    d = tmp_path / "nofont"
    d.mkdir()
    (d / "bg.raw").symlink_to(ASSETS / "bg.raw")
    assert subprocess.run([str(binary), "-a", str(d), "-l", "s.sock"], cwd=d, capture_output=True, timeout=20).returncode == 5
    d = tmp_path / "ok"                                                                         # the undamaged font still starts (and -n 3 ends after three records)
    d.mkdir()
    (d / "bg.raw").symlink_to(ASSETS / "bg.raw")
    (d / "font.bin").write_bytes(good)
    assert subprocess.run([str(binary), "-a", str(d), "-l", "s.sock", "-n", "3"], cwd=d, capture_output=True, timeout=30).returncode == 0


# detect.c
def test_detect_with_out_of_range_sample_period_ends(asan_binary, tmp_path):
    """detect_analyze() with a period above INT_MAX: the bit time of the DMX decoder must not turn negative (uart_stream() would never advance).
    The device only passes sample periods up to 200 ms; anything above 1 s is refused (no cards)."""
    import numpy as np
    n = 4064
    t = np.arange(n)
    a = np.where((t // 16) % 2, 60, -60).astype(np.int8)
    rec = b"".join(struct.pack("<IB", period, 1) + a.tobytes() + a[::-1].tobytes() for period in (0xFFFFFFFF, 4000000000, 2000000000, 0, 1000000001, 200000000, 10))
    f = tmp_path / "r.bin"
    f.write_bytes(rec)
    p = subprocess.run([str(OTD_DIR / "fuzz_detect_asan"), str(f)], capture_output=True, text=True, timeout=30, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"))
    assert p.returncode == 0, p.stderr[-2000:]
    assert p.stdout.split()[0] == "7"


def test_detect_survives_random_and_damaged_records(asan_binary, tmp_path):
    f = tmp_path / "r.bin"
    f.write_bytes(otd_fuzz.detect_records(1500, 4242))
    p = subprocess.run([str(OTD_DIR / "fuzz_detect_asan"), str(f)], capture_output=True, text=True, timeout=120, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"))
    assert p.returncode == 0, p.stderr[-2000:]


def test_detect_arm_core_under_qemu_equals_host(tmp_path):
    """the recognition compiled for the ARM (soft float, -march=armv5te) and run in qemu-arm gives the very result of the host build,
    on real records of the corpus and on damaged ones (alignment, int width and soft-float surprises would show here)"""
    import shutil
    import numpy as np
    if not shutil.which("qemu-arm") or not shutil.which("arm-linux-gnueabi-gcc"):
        pytest.skip("qemu-arm or arm-linux-gnueabi-gcc missing")
    r = subprocess.run(["make", "-C", str(OTD_DIR), "detect_host_arm", "detect_host"], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("static ARM libc not available: " + r.stderr[-200:])
    import json
    rng = np.random.default_rng(5)
    recs = otd_fuzz.corpus()[::7][:24]
    recs += [(p, otd_fuzz.mutate(rng, a), otd_fuzz.mutate(rng, b)) for p, a, b in otd_fuzz.corpus()[3::31][:8]]
    for i, (period, a, b) in enumerate(recs):
        (tmp_path / "a.raw").write_bytes(a.tobytes())
        (tmp_path / "b.raw").write_bytes(b.tobytes())
        out = []
        for cmd in ([str(OTD_DIR / "detect_host")], ["qemu-arm", str(OTD_DIR / "detect_host_arm")]):
            p = subprocess.run(cmd + [str(period), str(tmp_path / "a.raw"), str(tmp_path / "b.raw")], capture_output=True, text=True, timeout=60)
            assert p.returncode == 0, p.stderr
            d = json.loads(p.stdout)
            d.pop("us")
            out.append(d)
        assert out[0] == out[1], f"record {i}, period {period} ns"


# the fuzzer itself
def test_fuzz_short_run(asan_binary, tmp_path):
    """20 s of random and mutated frames against the sanitizer build: no report, still answering echo, no register outside the positive
    list written. Timing findings (echo late, no reply) on a loaded machine get one more try with another seed."""
    last = None
    for seed in (20240601, 20240602):
        wd = tmp_path / f"fz{seed}"
        wd.mkdir()
        try:
            st = otd_fuzz.run_link(asan_binary, wd, 20, 3000, seed, quiet=True)
        except otd_fuzz.Finding as e:
            last = str(e)
            if "sanitizer" in last or "exit" in last or "was written" in last or "malformed" in last or "checksum" in last:
                pytest.fail(last)                                                               # a real finding: no second try
            continue
        assert st["frames"] >= 3000
        return
    pytest.fail("fuzz run failed twice: " + str(last))
