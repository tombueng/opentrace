"""Time accounting of the main loop (link 0x6e op 11) and the draw rate limit (docs/performance_20261203.md).

The accounting is the way to measure on the device (tools/perf_probe.py); here only the contract is checked on the host build:
the layout of the reply, that the sections count, that the screen is drawn at a limited rate while the acquisition runs at full speed, and that a
stopped acquisition shows its last record at once.
"""
import struct
import time

import numpy as np

from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

PF = "link polls acq post layers sweep tick meas insight ann ovupd idle loop".split()


def perf(c, reset=0):
    r = c.request(0x43, 0x6e, bytes([11, reset]))
    assert r[0] == 0
    n = r[1]
    assert len(r) == 2 + 16 * n and n >= len(PF)
    out = {}
    for i in range(n):
        us, cnt, mx = struct.unpack_from("<QII", r, 2 + 16 * i)
        out[PF[i] if i < len(PF) else i] = (us, cnt, mx)
    return out


def test_accounting_reply_and_reset(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine", "-2", "square"))
    wait_for(lambda: c.status()["frames"] > 20)
    p = perf(c, 1)
    assert p["loop"][1] > 0 and p["acq"][1] > 0 and p["link"][1] > 0
    assert p["acq"][0] > 0
    q = perf(c)
    assert q["loop"][1] < p["loop"][1], "reset (arg 1) starts the sums again"


def test_draw_rate_is_limited_but_every_record_is_taken(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine", "-2", "square"))
    wait_for(lambda: c.status()["frames"] > 20)
    perf(c, 1)
    f0 = c.status()["frames"]
    time.sleep(2.0)
    p = perf(c)
    frames = c.status()["frames"] - f0
    draws = p["layers"][1]
    assert frames > 20, "the acquisition keeps running"
    assert 0 < draws <= 2.0 * 1000 / 40 + 6, f"at most about 25 draws per second, got {draws} for {frames} records"
    assert draws < frames, "not every record is drawn"


def test_stopped_acquisition_draws_its_last_record(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60"))
    wait_for(lambda: c.status()["frames"] > 5)
    assert c.config(tb=14, mode=1) == 0                                      # stop
    time.sleep(0.5)
    a = c.screenshot()
    time.sleep(0.5)
    b = c.screenshot()
    plot = a[36:436, 14:654].astype(int)
    assert len(np.unique(plot)) > 3, "the stopped record is on the screen"
    assert not (a[36:436, 14:654] != b[36:436, 14:654]).any(), "and stays"
