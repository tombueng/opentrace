"""Link command 0x66 (the screen picture, Experimental) on the host build of otd: the picture is composed from the back buffer like the capture of SAVE TO USB
(never from the frame buffer on the device), frozen at offset 0 and read in pieces; optionally run-length coded. Also the Python side (opentrace.screen, Scope.screen)."""
import struct
import time

import numpy as np
import pytest

from opentrace import Scope, screen as scr
from opentrace.transport import Transport
from hantek import KEY_INDEX as K
from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import press
from test_otd_ui import spawn, wait_for  # noqa: F401  (fixtures)
from test_otd_vertical import COL_CH1, key, kspawn

FB = 768000


def snap(c, flags, count=60000):
    """all pieces of one picture -> (bytes, number of requests, total from the first reply)"""
    data, off, total, n = b"", 0, None, 0
    while total is None or off < total:
        r = c.request(0x43, 0x66, struct.pack("<IHB", off, count, flags))
        assert r[0] == 0, r[:1]
        total = struct.unpack_from("<I", r, 1)[0]
        data += r[5:]
        off += len(r) - 5
        n += 1
        assert len(r) > 5 or off >= total
    return data, n, total


class HostTransport(Transport):
    name = "otd-host"

    def __init__(self, c):
        self.c = c

    def write_regs(self, items):
        self.c.write_regs(items)

    def read_regs(self, first, count):
        return self.c.read_regs(first, count)

    def acquire(self, delay_us=0, timeout_ms=3000):
        return self.c.acquire(timeout_ms, delay_us)

    def shell(self, command):
        return ""

    def device_request(self, cmd, payload):
        return self.c.request(0x43, cmd, bytes(payload))

    def sleep(self, seconds):
        time.sleep(seconds)


@pytest.fixture
def live(spawn):
    c, _ = spawn()
    assert wait_for(lambda: c.status()["stat"][0]["n"] >= 10)
    return c


def test_raw_snapshot_is_the_whole_picture_in_pieces(live):
    data, n, total = snap(live, 2)
    assert total == FB and len(data) == FB and n == 13           # 60000 byte pieces
    px = np.frombuffer(data, "<u2").reshape(480, 800)
    assert len(np.unique(px)) > 20                                # a real screen, not an empty buffer
    fb = live.screenshot()                                        # the host frame buffer (old request): they agree outside the animated grid
    top = (px[:30] == fb[:30]).mean()
    assert top > 0.97, top


def test_menu_is_in_the_picture(live):
    before, _, _ = snap(live, 2)
    press(live, "MENU-MEASURE")
    time.sleep(0.5)
    after = np.frombuffer(snap(live, 2)[0], "<u2").reshape(480, 800)
    b = np.frombuffer(before, "<u2").reshape(480, 800)
    right = (after[:, 640:] != b[:, 640:]).mean()                 # the menu lies on the right side of the grid
    assert right > 0.05, right


def test_rle_decodes_to_the_raw_picture_and_is_small(live):
    for _ in range(3):
        raw, _, _ = snap(live, 2)
        z, n, total = snap(live, 3)
        assert total == len(z) and total < FB // 4 and n <= 3
        px = scr.rle_decode(z)
        rawpx = np.frombuffer(raw, "<u2")
        if (px == rawpx).mean() > 0.999:                          # the screen may change between the two pictures (traces): almost everything is equal
            break
    assert (px == rawpx).mean() > 0.97
    assert scr.rle_encode(px) == z                                # the reference encoder and the firmware make the same stream


def test_picture_is_frozen_between_pieces(live):
    first = live.request(0x43, 0x66, struct.pack("<IHB", 0, 30000, 2))
    press(live, "MENU-MEASURE")                                   # the screen changes while the picture is read
    time.sleep(0.4)
    a = live.request(0x43, 0x66, struct.pack("<IHB", 30000, 30000, 2))
    c2 = live.request(0x43, 0x66, struct.pack("<IHB", 30000, 30000, 2))
    assert a == c2 and a[0] == 0                                  # the same piece twice: no new picture was taken without offset 0
    full = first[5:] + a[5:]
    assert len(full) == 60000


def test_errors(live):
    assert live.request(0x43, 0x66, struct.pack("<IHB", 100, 10, 2))[0] == 3            # no frozen picture of this kind yet: start at offset 0
    snap(live, 2)
    assert live.request(0x43, 0x66, struct.pack("<IHB", 100, 10, 3))[0] == 3            # frozen raw, asked for RLE
    assert live.request(0x43, 0x66, struct.pack("<IHB", FB + 1, 10, 2))[0] == 2
    r = live.request(0x43, 0x66, struct.pack("<IHB", FB, 10, 2))
    assert r[0] == 0 and len(r) == 5                                                     # exactly at the end: empty piece
    r = live.request(0x43, 0x66, struct.pack("<IHB", FB - 4, 60000, 2))
    assert r[0] == 0 and len(r) == 9                                                     # the count is cut to the end
    assert live.request(0x43, 0x66, struct.pack("<I", 0xFFFFFFFF))[0] == 2              # old style request without count: still answered


def test_old_request_still_reads_the_host_frame_buffer(live):
    fb = live.screenshot()
    assert fb.shape == (480, 800)


def test_python_screen_and_png(live, tmp_path):
    sc = Scope(HostTransport(live))
    s = sc.screen()
    assert s.rgb.shape == (480, 800, 3) and s.info["rle"] and s.info["transfer_bytes"] < FB // 4
    f = s.save(tmp_path / "s.png")
    from PIL import Image
    im = Image.open(f)
    assert im.size == (800, 480) and np.array_equal(np.asarray(im.convert("RGB")), s.rgb)
    s2 = sc.screen(rle=False)
    assert s2.info["requests"] == 13 and s2.info["transfer_bytes"] == FB


def test_old_firmware_answer_is_explained():
    with pytest.raises(scr.ScreenUnavailable) as e:
        scr.fetch(lambda p: b"\x01")
    assert "older otd" in str(e.value) or "too old" in str(e.value) or "update otd" in str(e.value)
    with pytest.raises(scr.ScreenUnavailable):
        scr.fetch(lambda p: b"")


def test_rle_codec_properties():
    rng = np.random.default_rng(3)
    for px in (np.zeros(800 * 480, "<u2"), rng.integers(0, 65536, 800 * 480).astype("<u2"), np.tile(np.arange(5, dtype="<u2"), 800 * 96)):
        z = scr.rle_encode(px)
        assert np.array_equal(scr.rle_decode(z), px) and len(z) <= int(px.nbytes * 1.01)
    with pytest.raises(ValueError):
        scr.rle_decode(b"\x7f\x00")                                # a literal run that is cut off


def test_sim_transport_picture(tmp_path):
    sc = Scope.sim("sine")
    sc.capture()
    s = sc.screen()
    assert s.info["simulated"] and s.rgb.shape == (480, 800, 3)


def test_a_channel_that_is_off_has_no_trace_in_the_picture(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert wait_for(lambda: c.status()["stat"][0]["n"] >= 10)

    def traces():
        px = np.frombuffer(snap(c, 2)[0], "<u2").reshape(480, 800)[36:436, 14:654]
        return int((px == COL_CH1).sum())
    on_px = traces()
    assert on_px > 300
    key(c, "VT-CH1-MENU")
    key(c, "FN-4")                                                # CH1 off
    time.sleep(0.5)
    assert traces() < on_px // 20
