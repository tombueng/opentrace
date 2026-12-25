"""opentrace.Scope against the host build of the firmware over the link: it takes time base, trigger and vertical settings from the scope instead of
assuming its own, never overwrites what was set at the scope, and converts counts to volts with the vertical position of the channel."""
import struct

import numpy as np
import pytest

from opentrace import Scope, _tb, measure as ms
from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_screen import HostTransport
from test_otd_ui import spawn, wait_for  # noqa: F401  (fixtures)


class DeviceTransport(HostTransport):
    reflects_device = True

    def sync_config(self, tb, slope, auto, level, sens, trigger=None, holdoff=None):
        self.c.request(0x43, 0x70, struct.pack("<BBhHBB", tb, slope, 0x7FFF if level is None else int(round(level)), 0xFFFF if sens is None else sens, 1 if auto else 0, 0xFF))


@pytest.fixture
def scope(spawn):
    c, _ = spawn()
    assert wait_for(lambda: c.status()["stat"][0]["n"] >= 5)
    return c, Scope(DeviceTransport(c))


def device_config(c, tb, slope, level, auto):
    r = c.request(0x43, 0x70, struct.pack("<BBhHBB", tb, slope, level, 0xFFFF, auto, 0xFF))
    assert r[0] == 0, r[:1]


def test_settings_come_from_the_scope(scope):
    c, s = scope
    device_config(c, 17, 1, 30, 0)                       # as if set at the panel
    st = s.settings()
    assert st["read_from"] == "scope"
    assert st["timebase_index"] == 17 and st["time_per_div_s"] == pytest.approx(_tb.time_per_div_s(17))
    assert st["trigger"]["slope"] == "fall" and st["trigger"]["mode"] == "normal"
    assert st["trigger"]["level_v"] == pytest.approx((30 - s.vzero[0]) / 25 * s.vdiv[0])


def test_capture_does_not_overwrite_the_panel(scope):
    c, s = scope
    device_config(c, 17, 0, 0, 1)
    r = s.grab()
    assert r.timebase == 17
    assert s.transport.c.request(0x43, 0x71, b"")[2] == 17


def test_changing_one_thing_keeps_the_others(scope):
    c, s = scope
    device_config(c, 17, 1, 20, 1)
    s.set_trigger(level_v=0.4)
    p = c.request(0x43, 0x71, b"")
    assert p[2] == 17 and p[3] == 1 and p[8] == 1
    assert struct.unpack_from("<h", p, 4)[0] == round(0.4 / s.vdiv[0] * 25 + s.vzero[0])


def test_volts_are_relative_to_the_vertical_position():
    x = np.full(1000, 60, dtype=np.int8)
    m = ms.measure(x, 100.0, vdiv=5.0, zero=50.0)
    assert m["vmean_v"] == pytest.approx(2.0) and m["vmax_v"] == pytest.approx(2.0) and m["vrms_v"] == pytest.approx(2.0)


def test_zero_line_with_a_calibrated_range():
    """DSO5072P, CH2 at 5 V/div (5.4346 V per 25 ADC counts): one division of position moves the trace by 23 ADC counts, two by 46."""
    from opentrace.vertical import raw_zero
    assert [raw_zero(p, 5.0, 5.434575) for p in (0, 25, 50, -25, -50)] == [0, 23, 46, -23, -46]
    assert raw_zero(25, 0, 0) == 25                   # range unknown: no scaling


def test_record_says_how_to_read_it():
    s = Scope.sim("square")
    d = s.grab().to_dict(samples="minmax:64")
    assert d["time_per_div_s"] > 0 and len(d["volts_per_count"]) == 2 and "volts =" in d["units"]
    assert max(d["ch1_max_v"]) == pytest.approx(max(d["ch1_max"]) * d["volts_per_count"][0], abs=1e-4)
