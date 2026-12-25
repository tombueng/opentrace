"""otd (target/otd) on the PC: the same C code as on the device, built with -DHOST against the simulated FPGA
and the virtual frame buffer; the "USB" link is a Unix socket with the same frames. Needs gcc and make."""
import socket
import struct
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

import otd_fuzz
import tbtrig

ROOT = Path(__file__).resolve().parent.parent.parent
OTD_DIR = ROOT / "target" / "otd"
ASSETS = ROOT / "ui_build"
CENTER = 2022
NSAMP = 4064
FB_BYTES = 800 * 480 * 2

pytestmark = pytest.mark.skipif(not (ASSETS / "bg.raw").exists(), reason="ui_build/bg.raw missing (tools/ui_assets.py)")


def frame(head, cmd, payload=b""):
    body = bytes([head]) + struct.pack("<H", len(payload) + 2) + bytes([cmd]) + payload
    return body + bytes([sum(body) & 255])


class Client:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        for _ in range(100):
            try:
                otd_fuzz.connect_unix(self.s, path)
                break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("otd_host did not open its socket")
        self.s.settimeout(15)

    def _recvn(self, n):
        buf = b""
        while len(buf) < n:
            part = self.s.recv(n - len(buf))
            if not part:
                raise EOFError("link closed")
            buf += part
        return buf

    def recv(self):
        h = self._recvn(3)
        length = h[1] | (h[2] << 8)
        f = h + self._recvn(length)
        assert sum(f[:-1]) & 255 == f[-1], "bad checksum in reply"
        return f[0], f[3], f[4:-1]

    def request(self, head, cmd, payload=b""):
        self.s.sendall(frame(head, cmd, payload))
        h, c, p = self.recv()
        assert c == cmd | 0x80 and h == head
        return p

    def echo(self, data=b"hello"):
        return self.request(0x53, 0x00, data)

    def write_regs(self, items):
        pl = b"".join(struct.pack("<BBH", 1, 0, v) if r == "sleep" else struct.pack("<BBH", 0, r, v) for r, v in items)
        return self.request(0x43, 0x60, pl)

    def read_regs(self, first, count):
        r = self.request(0x43, 0x61, bytes([first, count]))
        return list(struct.unpack(f"<{len(r) // 2}H", r))

    def config(self, tb=0xFF, slope=0xFF, level=0x7FFF, sens=0xFFFF, auto=0xFF, mode=0xFF, sleep_s=None,
               trig=None, neg=0xFF, when=0xFF, time_ns=0xFFFFFFFF):
        """C 0x70; trig (0 edge, 1 pulse, 4 overtime) and what follows are the optional bytes after the sleep field"""
        pl = struct.pack("<BBhHBB", tb, slope, level, sens, auto, mode)
        if sleep_s is not None or trig is not None:
            pl += struct.pack("<I", 0xFFFFFFFF if sleep_s is None else sleep_s)
        if trig is not None:
            pl += struct.pack("<BBBI", trig, neg, when, time_ns)
        return self.request(0x43, 0x70, pl)[0]

    def status(self):
        p = self.request(0x43, 0x71)
        st = dict(zip(("state", "flags", "tb", "slope"), p[:4]))
        st["level"], st["sens"] = struct.unpack("<hH", p[4:8])
        st["auto"], st["mode"] = p[8], p[9]
        st["sleep_after_s"], st["idle_s"] = struct.unpack("<II", p[10:18])
        st["backlight"] = p[18]
        st["wfm_s"], st["frames"], st["period_ns"] = struct.unpack("<III", p[19:31])
        st["reg_status"], st["dac"] = struct.unpack("<HH", p[31:35])
        st["meas"] = []
        for c in range(2):
            f, pp, rms, shape = struct.unpack("<QhHB", p[35 + 13 * c:35 + 13 * c + 13])
            st["meas"].append({"f_mhz": f, "pp": pp, "rms_x100": rms, "shape": shape})
        st["asleep"] = bool(st["flags"] & 2)
        if len(p) >= 99:                                            # UI extension (docs/otd.md)
            st["stat"] = []
            for c in range(2):
                ppm, sd, n, fl, jumps = struct.unpack("<IHBBH", p[61 + 10 * c:61 + 10 * c + 10])
                st["stat"].append({"f_ppm": ppm, "pp_sd_mv": sd, "n": n, "f_unst": bool(fl & 1), "pp_unst": bool(fl & 2),
                                   "f_ok": bool(fl & 4), "jumps": jumps})
            st["menu_page"] = struct.unpack("<b", p[81:82])[0]
            (st["popups"], st["cards"], st["persist"], st["avg"], st["autoset"], st["bkl"], st["remote"],
             st["hist_kind"], st["hist_kind2"]) = struct.unpack("<9B", p[82:91])
            st["peak_hz"] = struct.unpack("<II", p[91:99])
        if len(p) >= 106:                                           # trigger type extension
            st["trig_type"], st["pulse_neg"], st["pulse_when"] = p[99], p[100], p[101]
            st["pulse_time_ns"] = struct.unpack("<I", p[102:106])[0]
        if len(p) >= 110:                                           # recognition extension
            st["detect_state"], st["detect_step"], st["detect_tb"], st["hint_on"] = p[106:110]
        return st

    def detect(self, op=0):
        """C 0x74 DETECT: op 0 start, 1 status, 2 cancel, 3 hint on, 4 hint off. Returns a dict of the reply."""
        r = self.request(0x43, 0x74, bytes([op]))
        keys = ("result", "state", "step", "steps", "tb", "conf", "kind", "valid")
        d = dict(zip(keys, r[:8]))
        parts = r[8:].split(b"\0")
        d["title"] = parts[0].decode("latin-1")
        d["hint_title"] = parts[1].decode("latin-1") if len(parts) > 1 else ""
        return d

    def ui_key(self, key):
        """C 0x72 UI_KEY: key = index in hantek.KEYS (the logic of the front panel); returns the reply byte."""
        return self.request(0x43, 0x72, struct.pack("<H", key))[0]

    def set_src(self, ch, spec):
        """host only C 0x69: new signal source for a channel"""
        return self.request(0x43, 0x69, bytes([ch]) + spec.encode())[0]

    def acquire(self, timeout_ms=3000, delay_us=0):
        r = self.request(0x43, 0x62, struct.pack("<IH", delay_us, timeout_ms))
        if r[0] != 0:
            return {"ok": False, "code": r[0]}, None, None
        status, count, void, tdc, cnt = struct.unpack("<HHHBI", r[1:12])
        d = np.frombuffer(r[12:12 + 2 * NSAMP], dtype=np.int8)
        return {"ok": True, "status": status, "count": count, "void": void, "cnt": cnt}, d[:NSAMP].copy(), d[NSAMP:].copy()

    def screenshot(self):
        data, off = b"", 0
        while off < FB_BYTES:
            r = self.request(0x43, 0x66, struct.pack("<IH", off, 60000))
            assert r[0] == 0
            data += r[5:]
            off += len(r) - 5
        assert len(data) == FB_BYTES
        return np.frombuffer(data, dtype="<u2").reshape(480, 800)

    def shadow(self):
        return list(struct.unpack("<80H", self.request(0x43, 0x68)))

    def close(self):
        self.s.close()


@pytest.fixture(scope="session")
def binary():
    r = subprocess.run(["make", "-C", str(OTD_DIR), "host"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return OTD_DIR / "otd_host"


@pytest.fixture
def start(binary, tmp_path):
    """start(*otd_host args) -> Client; every instance gets its own directory (socket, shell output)."""
    started = []

    def _start(*args):
        d = tmp_path / f"i{len(started)}"
        d.mkdir()
        proc = subprocess.Popen([str(binary), "-a", str(ASSETS), "-l", "otd.sock", *args], cwd=d,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        cli = Client(d / "otd.sock")
        started.append((proc, cli))
        return cli

    yield _start
    for proc, cli in started:
        try:
            cli.request(0x43, 0x7e)
        except Exception:
            pass
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        cli.close()


@pytest.fixture
def cli(start):
    return start("-t", "14")


def test_echo_and_unknown(cli):
    assert cli.echo(b"") == b""
    assert cli.echo(bytes(range(200))) == bytes(range(200))
    assert cli.request(0x43, 0x55, b"abc") == b""                   # unknown command: empty answer


def test_registers_positive_list(cli):
    assert cli.write_regs([(0x18, 19000), (0x19, 0x30), ("sleep", 1), (0x2e, 1)]) == b"\x00"
    for reg in (0x16, 0x1c, 0x24, 0x40):
        assert cli.write_regs([(0x02, 5), (reg, 1)]) == b"\x01\x01", hex(reg)    # second record refused
    assert cli.read_regs(0x13, 1) == [0x8103]                       # FPGA version
    assert cli.read_regs(0x0d, 1)[0] & ~0x7F == 0                   # status register
    assert cli.read_regs(0, 4) == [0, 0, 0, 0]                      # the FIFO is never read through 0x61
    assert cli.request(0x43, 0x61, bytes([0x4f, 5])) == b""        # out of range


def test_config_registers_match_tbtrig(cli):
    """The C port writes the same register image as tools/tbtrig.py for every timebase."""
    for idx in range(tbtrig.TB_MIN, tbtrig.TB_MAX + 1):
        for slope in (0, 1):
            assert cli.config(tb=idx, slope=slope, level=17, sens=0x5500, auto=1, mode=1) == 0
            sh = cli.shadow()
            for reg, val in tbtrig.timebase_image(idx, slope).items():
                assert sh[reg] == val, f"idx {idx} slope {slope} reg {reg:#04x}: {sh[reg]:#x} != {val:#x}"
            assert sh[0x18] == tbtrig.level_to_dac(17) == sh[0x1a]
            assert sh[0x19] == 0x30 and sh[0x1b] == 0x30
            assert sh[0x22] == 0x5500 and sh[0x23] == 0x30
            assert sh[0x2e] == 1
            assert cli.status()["period_ns"] == tbtrig.sample_period_ns(idx)
    assert cli.config(tb=8) == 1 and cli.config(tb=32) == 1 and cli.config(slope=2) == 1   # rejected
    assert cli.config(tb=14, auto=0, mode=1) == 0 and cli.shadow()[0x2e] == 0


@pytest.mark.parametrize("idx", [12, 13, 14, 16, 18, 19])
def test_acquire_frequency(cli, idx):
    """10 kHz sine: sample period and measured frequency agree with the configuration (as tbtrig sweep on the device)."""
    assert cli.config(tb=idx, slope=0, level=0, auto=1, mode=0) == 0
    info, c1, c2 = cli.acquire(timeout_ms=3000)
    assert info["ok"] and info["count"] == 1016 and info["void"] == 0
    assert info["status"] & 1 and info["status"] & 0x40            # done, triggered by the signal
    f = tbtrig.dominant_freq(c1, tbtrig.sample_period_ns(idx))
    assert f == pytest.approx(10000.0, rel=0.01), f
    assert int(c1.max()) - int(c1.min()) >= 120                    # amplitude 75
    step = 75 * 2 * np.pi * 1e4 * tbtrig.sample_period_ns(idx) * 1e-9          # counts per sample at the zero crossing
    assert abs(int(c1[CENTER])) <= 3 + step                        # triggered at level 0 (first sample past the threshold)
    assert c2.min() < -40 and c2.max() > 40                        # CH2: square wave


@pytest.mark.parametrize("slope,level", [(0, 30), (0, -20), (1, 30), (1, -45), (1, 0)])
def test_edge_and_level(cli, slope, level):
    # fixed sensitivity (also switches autosens_step() off): otherwise the first record races with the automatic
    # 0x39c0 -> 0x5500 switch after the first record (hysteresis 14 vs 2 counts -> centre up to 7 counts past the level)
    assert cli.config(tb=14, slope=slope, level=level, sens=0x5500, auto=1, mode=0) == 0
    for _ in range(3):
        info, c1, _ = cli.acquire()
        assert info["ok"] and info["status"] & 0x40
        assert abs(int(c1[CENTER]) - level) <= 5, (int(c1[CENTER]), level)
        before, after = int(c1[CENTER - 4]), int(c1[CENTER + 4])
        assert (after > before) if slope == 0 else (after < before), (before, after)


def test_weak_sensitivity_widens_hysteresis(cli):
    """Sensitivity 0x39c0 -> trigger point further from the level than with 0x5500."""
    cli.config(tb=14, slope=0, level=0, sens=0x5500, auto=1, mode=0)
    _, a, _ = cli.acquire()
    cli.config(sens=0x39C0)
    _, b, _ = cli.acquire()
    assert int(b[CENTER]) >= int(a[CENTER]) + 3


def test_normal_and_auto_trigger(cli):
    cli.config(tb=14, slope=0, level=120, auto=0, mode=0)         # level above the signal, normal mode: no record
    info, _, _ = cli.acquire(timeout_ms=400)
    assert not info["ok"] and info["code"] == 1
    cli.config(auto=1)
    info, c1, _ = cli.acquire(timeout_ms=3000)                     # auto: forced record, not signal triggered
    assert info["ok"] and not info["status"] & 0x40
    assert int(c1.max()) - int(c1.min()) >= 140


def test_status_and_measurements(cli):
    cli.config(tb=14, slope=0, level=0, sens=0x5500, auto=1, mode=0, sleep_s=3600)
    time.sleep(1.3)
    st = cli.status()
    assert (st["tb"], st["slope"], st["level"], st["sens"], st["auto"], st["mode"]) == (14, 0, 0, 0x5500, 1, 0)
    assert st["state"] == 0 and st["sleep_after_s"] == 3600 and not st["asleep"]
    assert st["flags"] & 4 and st["flags"] & 8                     # simulated hardware, FPGA present
    assert st["period_ns"] == 400 and st["dac"] == tbtrig.level_to_dac(0)
    assert st["backlight"] == 56
    assert st["frames"] > 5 and st["wfm_s"] > 0
    assert st["flags"] & 1                                          # last record signal-triggered
    m = st["meas"][0]
    assert m["f_mhz"] == pytest.approx(10_000_000, rel=0.01)       # 10 kHz in mHz
    assert 140 <= m["pp"] <= 160 and m["shape"] == 1               # sine
    assert st["meas"][1]["shape"] == 2                             # square on CH2


def test_modes_stop_single_run(cli):
    cli.config(tb=14, level=0, auto=1, mode=1)                     # stop
    time.sleep(0.2)
    n = cli.status()["frames"]
    time.sleep(0.4)
    st = cli.status()
    assert st["frames"] == n and st["state"] == 1
    cli.config(mode=2)                                              # single: exactly one record
    time.sleep(0.5)
    st = cli.status()
    assert st["state"] == 3 and st["frames"] == n + 1
    time.sleep(0.3)
    assert cli.status()["frames"] == n + 1
    cli.config(mode=0)                                              # run again
    time.sleep(0.4)
    st = cli.status()
    assert st["state"] == 0 and st["frames"] > n + 3


def test_screenshot(cli):
    cli.config(tb=14, slope=0, level=0, auto=1, mode=0)
    time.sleep(0.6)
    px = cli.screenshot()
    bg = np.frombuffer((ASSETS / "bg.raw").read_bytes(), dtype="<u2").reshape(480, 800)
    assert (px != 0).mean() > 0.9                                   # the chrome is there
    trace = px[36:436, 14:654]
    r, g, b = (trace >> 11) & 31, (trace >> 5) & 63, trace & 31
    yellow = (r > 24) & (g > 40) & (b < 14)                         # CH1 colour 0xFFD43B
    cyan = (r < 10) & (g > 40) & (b > 20)                           # CH2 colour 0x22D3EE
    assert yellow.sum() > 300 and cyan.sum() > 100
    ys = np.nonzero(yellow.any(axis=1))[0]
    assert ys.min() < 100 and ys.max() > 300                       # the sine spans about +-3 divisions
    changed = px != bg
    assert changed[36:436, 14:654].sum() > 1000                    # traces drawn over the grid
    assert changed[0:30, 70:190].any()                              # status area of the top bar
    assert changed[34:478, 668:800].sum() > 500                    # measurement cards
    cli.config(level=50)                                            # trigger card follows the configuration
    time.sleep(0.4)
    px2 = cli.screenshot()
    assert (px2[441:478, 508:666] != px[441:478, 508:666]).sum() > 20


def test_png_dump_at_exit(binary, tmp_path):
    p = subprocess.run([str(binary), "-a", str(ASSETS), "-l", "x.sock", "-d", "shot.png", "-n", "20"], cwd=tmp_path,
                       capture_output=True, timeout=30)
    assert p.returncode == 0, p.stderr
    data = (tmp_path / "shot.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    try:
        from PIL import Image
    except ImportError:
        return
    assert Image.open(tmp_path / "shot.png").size == (800, 480)


@pytest.mark.parametrize("src,check", [
    ("sine", lambda c: int(c.max()) - int(c.min()) >= 140),
    ("square:2000:50", lambda c: len(np.unique(c)) <= 3 and int(c.max()) - int(c.min()) >= 95),
    ("pwm:5000:60", lambda c: int(c.max()) - int(c.min()) >= 110 and (c > 0).mean() < 0.4),
    ("uart:9600:50", lambda c: len(np.unique(c)) <= 3 and c.min() < -40 and c.max() > 40),
    ("dc:40", lambda c: c.min() == c.max() == 40),
    ("noise:25", lambda c: 10 < int(c.max()) - int(c.min()) < 60 and len(np.unique(c)) > 15),
    ("ringing:1000:50", lambda c: int(c.max()) - int(c.min()) > 40),
])
def test_signal_sources(start, src, check):
    cli = start("-1", src, "-t", "16")                              # 2 us per sample: 8 ms record
    cli.config(tb=16, slope=0, level=100 if src.startswith("dc") else 0, auto=1, mode=0)
    info, c1, _ = cli.acquire(timeout_ms=3000)
    assert info["ok"]
    assert check(c1), (src, c1.min(), c1.max())


def test_bad_source_is_refused(binary, tmp_path):
    p = subprocess.run([str(binary), "-a", str(ASSETS), "-l", "x.sock", "-1", "nonsense"], cwd=tmp_path,
                       capture_output=True, timeout=10)
    assert p.returncode == 6


def test_sleep_mode(start):
    cli = start("-s", "1", "-t", "14")
    st = cli.status()
    assert not st["asleep"] and st["backlight"] == 56 and st["sleep_after_s"] == 1
    time.sleep(1.5)
    st = cli.status()                                               # STATUS is passive: it does not wake the screen
    assert st["asleep"] and 1 <= st["backlight"] < 56
    assert cli.status()["asleep"]
    assert cli.echo(b"x") == b"x"                                   # any other command wakes it
    st = cli.status()
    assert not st["asleep"] and st["backlight"] == 56
    time.sleep(1.5)
    assert cli.status()["asleep"]
    cli.request(0x43, 0x67, struct.pack("<H", 3))                   # a key press (simulated key register) wakes as well
    time.sleep(0.4)
    st = cli.status()
    assert not st["asleep"] and st["backlight"] == 56
    cli.config(sleep_s=0)                                           # never sleep
    time.sleep(1.5)
    assert not cli.status()["asleep"]
    cli.config(sleep_s=1)
    time.sleep(1.5)
    assert cli.status()["asleep"]
    cli.config(tb=14)                                               # CONFIG is a command: wakes
    assert not cli.status()["asleep"]


def test_shell_files_and_timeout(cli, tmp_path):
    assert cli.request(0x43, 0x11, b"echo hello; echo err 1>&2") == b"hello\nerr\n"
    target = str(tmp_path / "up.bin")
    data = bytes(range(256)) * 20
    assert cli.request(0x43, 0x50, b"\x00" + target.encode()) == b""
    for i in range(0, len(data), 1000):
        assert cli.request(0x43, 0x50, b"\x01" + data[i:i + 1000]) == b""
    assert cli.request(0x43, 0x50, b"\x02" + bytes([sum(data) & 255])) == b""
    assert Path(target).read_bytes() == data
    cli.s.sendall(frame(0x53, 0x10, b"\x00" + target.encode()))      # read back: chunks, then the end record
    got = b""
    while True:
        h, c, p = cli.recv()
        assert (h, c) == (0x53, 0x90)
        if p[0] == 1:
            got += p[1:]
        else:
            assert p[1] == sum(data) & 255
            break
    assert got == data
    t0 = time.time()                                                # a hanging command is killed after 6 s, the link lives on
    out = cli.request(0x43, 0x11, b"sleep 30")
    assert b"killed after timeout" in out and 6 <= time.time() - t0 < 9
    assert cli.echo(b"alive") == b"alive"


def test_blit_stream_bench(cli):
    assert cli.request(0x43, 0x65, struct.pack("<I", FB_BYTES - 2) + b"\x34\x12") == b"\x00"
    assert cli.request(0x43, 0x65, struct.pack("<I", FB_BYTES - 1) + b"\x34\x12") == b"\x01"
    assert cli.screenshot()[479, 799] == 0x1234
    cli.request(0x43, 0x64, struct.pack("<HH", 3, 100))             # stream: 3 frames, the first one was the reply
    cli.recv()
    cli.recv()
    ok, to = struct.unpack("<HH", cli.request(0x43, 0x63, struct.pack("<H", 5))[:4])
    assert ok == 5 and to == 0


def test_autolevel_moves_level_into_the_signal(start):
    """-L: nothing triggers at a level above the signal, so the device moves the level to the middle of CH1."""
    c = start("-t", "14", "-L")
    c.config(tb=14, slope=0, level=120, auto=1, mode=0)
    deadline = time.time() + 8
    st = c.status()
    while time.time() < deadline and abs(st["level"]) >= 30:
        time.sleep(0.3)
        st = c.status()
    assert st["flags"] & 16                                          # autolevel active (STATUS flag bit 4)
    assert abs(st["level"]) < 30                                     # moved from 120 into the sine
    time.sleep(0.5)
    assert c.status()["flags"] & 1                                   # now signal-triggered                                     # near the middle of the 10 kHz sine (offset 0)


def test_autolevel_off_keeps_level(start):
    c = start("-t", "14")
    c.config(tb=14, slope=0, level=120, auto=1, mode=0)
    time.sleep(1.5)
    st = c.status()
    assert st["level"] == 120 and not st["flags"] & 16
