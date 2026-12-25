"""Trigger control and software events against the host build of otd (target/otd, `make -C target/otd host`): the same C code as on the scope with the
simulated FPGA.  Source 'rare:f:amp:kind:N' (hw_sim.c): a square clock, the same on both channels, every N-th period carries one event (kind 0 glitch,
1 runt, 2 wide pulse, 3 narrow pulse, 4 missing pulse): the rate is f / N.  Covers the register sequences of Scope.set_trigger in the C trigger unit
and the device backend of arm_event_trigger / count_events (the firmware's software trigger, link command 0x75).  Not run against the real scope."""
import time

import numpy as np
import pytest

from opentrace import Scope, events as ev
from opentrace.scope import AcquisitionTimeout
from opentrace.transport import OwndTransport, Transport
from test_otd_host import Client, binary, pytestmark, start  # noqa: F401  (fixtures)
from test_otd_ui import wait_for

CLOCK = 1000.0
N = 20                                     # an event every 20 ms
KINDS = {"glitch": 0, "runt": 1, "wide": 2, "narrow": 3, "stall": 4}


class HostTransport(Transport):
    """Scope transport on the link socket of otd_host (the same frames as USB)"""
    name = "otd-host"

    def __init__(self, client):
        self.c = client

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

    def history_request(self, payload):
        return self.c.request(0x43, 0x75, bytes(payload))

    def sleep(self, seconds):
        time.sleep(seconds)

    # the device service keeps its own copy of the setup: the same CONFIG 0x70 message as OwndTransport sends
    def _load(self):
        class Shim:
            @staticmethod
            def _request(dso, cmd, payload, retries=1, timeout=600):
                return self.c.request(0x43, cmd, bytes(payload))
        return None, Shim, None

    def _dso(self):
        return None

    sync_config = OwndTransport.sync_config


def spec(kind, n=N):
    return f"rare:{CLOCK:g}:60:{KINDS[kind]}:{n}"


def host_scope(start, kind, n=N, tb=14):
    c = start("-t", str(tb), "-1", spec(kind, n), "-2", spec(kind, n))
    sc = Scope(HostTransport(c))
    sc.configure(timebase=tb)
    return sc, c


# the source
def test_rare_source_events_have_the_documented_rate_and_the_same_clock_on_both_channels(start):
    c = start("-t", "18", "-1", spec("glitch"), "-2", spec("glitch"))                  # 10 us per sample, a record of 40.6 ms holds two events
    assert c.config(tb=18, level=0, auto=1, mode=0xFF) == 0
    counts = []
    for _ in range(12):
        info, c1, c2 = c.acquire(timeout_ms=3000)
        assert info["ok"]
        assert np.abs(c1.astype(int) - c2).max() <= 1                                  # one clock, one set of events
        counts.append(len(ev.find_events("glitch", 50_000, c1, 10_000.0)))
    assert 1.5 <= np.mean(counts) <= 2.5 and min(counts) >= 1                           # 1 kHz / 20 = 50 events per second


# hardware trigger written by Scope.set_trigger
HW = {"glitch": dict(type="pulse", when="<", width_us=100, polarity="pos"),
      "runt": dict(type="pulse", when="<", width_us=100, polarity="pos", level_counts=-30),
      "wide": dict(type="pulse", when=">", width_us=600, polarity="pos"),
      "narrow": dict(type="pulse", when="<", width_us=200, polarity="pos"),
      "stall": dict(type="overtime", width_us=900, polarity="neg")}


@pytest.mark.parametrize("kind", list(HW))
def test_set_trigger_in_the_c_trigger_unit_catches_each_event(start, kind):
    sc, c = host_scope(start, kind)
    sc.set_trigger(mode="normal", **HW[kind])
    for _ in range(3):
        r = sc.grab(timeout_ms=3000)
        assert r.triggered
        x = r.ch1.astype(int)
        if kind in ("glitch", "narrow", "wide"):
            assert x[2018] > 0 and x[2030] < 0, kind
        if kind == "stall":
            assert (x[1950:2022] < 0).all()
    st = c.status()
    assert st["trig_type"] == (4 if kind == "stall" else 1)


def test_count_events_hardware_trigger_counts_the_rate_of_the_source(start):
    sc, c = host_scope(start, "glitch")
    sc.set_trigger(mode="normal", **HW["glitch"])
    t0 = time.time()
    r = sc.count_events(None, duration_s=2.0, max_records=500, timeout_ms=1000)
    d = r.to_dict()
    assert d["stats"]["mode"] == "hardware_trigger" and d["stats"]["records_forced"] == 0
    assert d["count"] >= 10 and d["rate_per_s_seen"] <= 55 and d["rate_per_s_seen"] > 15        # 50 per second at best
    assert d["intervals_s"]["median"] == pytest.approx(0.02, abs=0.01)
    assert "estimate for the real scope" in d["stats"]["dead_time_basis"] or d["stats"]["dead_time_per_record_s"] > 0
    assert time.time() - t0 < 10


def test_trigger_state_is_visible_in_the_device_status(start):
    sc, c = host_scope(start, "glitch")
    sc.set_trigger("pulse", when="!=", width_ns=40_000, polarity="neg", mode="normal")
    st = c.shadow()
    assert st[0x01] == 0x0204 and st[0x00] == 0x8000 | 1 | 1 << 4 | 0x20
    sc.set_trigger("overtime", width_ms=3, polarity="pos")
    st = c.shadow()
    assert st[0x01] == 0x0202 and st[0x00] == 0x8000 | 4
    assert (st[0x05] << 16 | st[0x04]) == 300_000
    sc.set_trigger("edge", slope="fall", level_counts=7)
    st = c.shadow()
    assert st[0x01] == 0x0200 and st[0x00] == 0x8000 | 1 << 3


# software events in the firmware (device backend)
def linfo(sc):
    return sc.history_live_info()


@pytest.mark.parametrize("kind,cond,params", [("glitch", "glitch", {"width_ns": 50_000}), ("runt", "runt", {"runt_pct": 70}),
                                              ("wide", "wider", {"width_ns": 600_000}), ("narrow", "narrower", {"width_ns": 200_000})])
def test_device_backend_stops_on_the_match_and_returns_the_hit_record(start, kind, cond, params):
    sc, c = host_scope(start, kind)
    assert sc._event_backend("auto") == "device"
    r = sc.arm_event_trigger(cond, params, timeout_s=20, backend="auto")
    assert r.matched and len(r.hits) == 1, r.stats
    h = r.hits[0]
    assert h["events"] and h["events"][0]["kind"] == cond
    rec = h["record"]
    assert rec.n == 4064 and rec.timebase == 14
    # the host test of the hit record agrees with the firmware's
    assert ev.find_events(cond, ev.check_params(cond, params)[1], rec.ch1, rec.period_ns)
    st = r.stats
    assert st["backend"] == "device" and st["records_checked"] >= 1 and st["hits_total"] == 1 and st["mode"] == "software_events"
    assert 0 < st["observed_fraction"] <= 1 and "blind" in r.note
    assert r.extra["device_state"].startswith("stopped on the hit record")
    assert wait_for(lambda: c.status()["mode"] == 1, timeout=5)                # stop on match: the scope stays on the hit
    assert sc.history_live_info()["mode"] == "off"                              # the live trigger was switched off again
    sc.resume_run()
    assert wait_for(lambda: c.status()["mode"] == 0, timeout=5)


def test_device_backend_resume_and_no_match_leave_the_scope_running(start):
    sc, c = host_scope(start, "glitch")
    r = sc.arm_event_trigger("glitch", {"width_ns": 50_000}, timeout_s=20, resume=True)
    assert r.matched and r.extra["device_state"] == "running again"
    assert wait_for(lambda: c.status()["mode"] == 0, timeout=5)
    c.set_src(0, "sine:1000:60")
    c.set_src(1, "sine:1000:60")
    t0 = time.time()
    r = sc.arm_event_trigger("glitch", {"width_ns": 50_000}, timeout_s=1.5)
    assert not r.matched and r.hits == [] and 1.4 < time.time() - t0 < 6
    assert r.note.startswith("No event in the records looked at.") and r.stats["records_checked"] > 5
    assert c.status()["mode"] == 0 and sc.history_live_info()["mode"] == "off"


def test_device_backend_counts_events_and_reports_the_rate(start):
    sc, c = host_scope(start, "glitch")
    r = sc.count_events("glitch", {"width_ns": 50_000}, duration_s=2.0, backend="device")
    d = r.to_dict()
    st = d["stats"]
    assert st["backend"] == "device" and st["records_checked"] > 5
    assert d["count"] == st["hits_total"] and d["count"] >= 1
    assert d["rate_per_s_seen"] == pytest.approx(d["count"] / st["elapsed_s"], rel=0.01)
    assert 0 < st["observed_fraction"] <= 1 and d["rate_per_s_estimate"] >= d["rate_per_s_seen"]
    assert sc.history_live_info()["mode"] == "off"


def test_device_backend_channel_2_and_refused_parameters(start):
    sc, c = host_scope(start, "glitch")
    r = sc.arm_event_trigger("glitch", {"width_ns": 50_000}, channel=2, timeout_s=20, backend="device", resume=True)
    assert r.matched and r.channel == 2
    from opentrace.events import EventParamError
    with pytest.raises(EventParamError, match="outside the range"):
        sc.arm_event_trigger("runt", {"runt_pct": 5}, backend="device")
    assert sc.history_live_info()["mode"] == "off"                               # nothing was armed by the refusal


def test_host_backend_works_against_the_same_firmware_simulation(start):
    sc, c = host_scope(start, "glitch")
    r = sc.arm_event_trigger("glitch", {"width_ns": 50_000}, max_records=400, timeout_s=15, backend="host", timeout_ms=1000)
    assert r.matched and r.stats["backend"] == "host" and r.hits[0]["events"][0]["kind"] == "glitch"
    assert 0.0 < r.stats["observed_fraction"] < 1.0


def test_acquisition_timeout_of_a_normal_trigger_without_event(start):
    sc, c = host_scope(start, "glitch")
    sc.set_trigger("pulse", when="<", width_ns=100, polarity="pos", mode="normal")      # no pulse of 100 ns exists
    with pytest.raises(AcquisitionTimeout):
        sc.grab(timeout_ms=300)
