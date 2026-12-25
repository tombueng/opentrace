"""opentrace vertical control against the host build of otd (target/otd, `make -C target/otd host`): the same C code as on the scope, with the guarded
writer of analog.c / vert.c and a simulated front end. The analog stage is controlled only on a scope started with -K (the cold start opens the gate);
in the default boot the gate stays closed.
Not run against the real scope."""
import struct
import time

import pytest

from opentrace import Scope
from opentrace.transport import Transport
from opentrace.vertical import VerticalError, VerticalValueError
from test_otd_host import Client, binary, pytestmark, start  # noqa: F401  (fixtures)
from test_otd_ui import _afe_spawn, _op, spawn, wait_for  # noqa: F401  (fixtures)
from test_otd_vertical import cal_file, kspawn, live, vstat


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

    def sleep(self, seconds):
        time.sleep(seconds)


def scope_for(c, **kw):
    sc = Scope(HostTransport(c), **kw)
    sc.configure(timebase=14)
    return sc


def kind(fn, *a, **kw):
    with pytest.raises(VerticalError) as e:
        fn(*a, **kw)
    return e.value


@pytest.fixture
def k_scope(spawn):
    c, d = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:6", "sine:10000:6"))
    assert live(c)
    return scope_for(c), c


def test_state_reads_the_real_range_probe_and_gate(k_scope):
    sc, c = k_scope
    s = sc.vertical_state()
    ch = s["channels"]["ch1"]
    assert ch["range_index"] == 5 and ch["probe"] == 10 and ch["vdiv_v"] == pytest.approx(1.0, rel=1e-3) and ch["range_known"]
    assert s["gate"]["live"] and s["gate"]["writable"] and s["relay"]["remaining"] == 40 and s["relay"]["changes_in_window"] == 0
    rec = sc.grab()
    assert rec.vdiv_source == "device" and rec.vdiv[0] == pytest.approx(1.0, rel=1e-3) and rec.probe == (10.0, 10.0)


def test_calibration_zoom_is_part_of_the_scale(spawn):
    c, _ = spawn(files={"chk1kb": cal_file(zoom=1100)}, args=("-t", "14", "-K", "5,5"))
    assert live(c)
    sc = scope_for(c)
    assert sc.vertical_state()["channels"]["ch1"]["vdiv_v"] == pytest.approx(1.0 * 1100 / 1024, rel=1e-3)
    assert sc.grab().vdiv[0] == pytest.approx(1.0 * 1100 / 1024, rel=1e-3)


def test_every_setting_reaches_the_firmware(k_scope):
    sc, c = k_scope
    st = sc.set_vertical(1, vdiv=0.5)
    assert st["channels"]["ch1"]["range_index"] == 4 and vstat(c)[0][0]["vb"] == 4 and vstat(c)[0][1]["vb"] == 5
    assert sc.vdiv[0] == pytest.approx(0.5, rel=1e-3) and sc.grab().vdiv[0] == pytest.approx(0.5, rel=1e-3)
    st = sc.set_vertical(2, coupling="ac")
    assert vstat(c)[0][1]["couple"] == 1 and st["change"]["relay_changes"] == 1
    sc.set_vertical(1, bw_limit=True)
    assert vstat(c)[0][0]["bw"] == 1
    st = sc.set_vertical(1, position=-2)
    assert vstat(c)[0][0]["pos"] == -50 and st["channels"]["ch1"]["position_div"] == -2
    st = sc.set_vertical(2, enabled=False)
    assert vstat(c)[0][1]["on"] == 0 and c.status()["menu_page"] == -1 and st["channels"]["ch2"]["enabled"] is False
    st = sc.set_vertical(1, probe=100)
    assert vstat(c)[0][0]["probe"] == 2 and c.status()["menu_page"] == -1 and st["channels"]["ch1"]["vdiv_v"] == pytest.approx(5.0, rel=1e-3)   # range 4 = 50 mV x 100
    assert sc.set_vertical(1, invert=True)["channels"]["ch1"]["invert"] is True and vstat(c)[0][0]["inv"] == 1
    assert vstat(c)[1]["relay"] == 2                                           # AC one relay, bandwidth one relay
    assert sc.vertical_state()["relay"]["remaining"] == 38


def test_walk_across_the_divider_in_the_order_of_the_knob(k_scope):
    sc, c = k_scope
    st = sc.set_vertical(1, vdiv=10.0)                                         # range 8: three steps, the divider relay goes in before the gain 65
    assert st["channels"]["ch1"]["range_index"] == 8 and st["change"]["relay_changes"] == 1
    log = c.request(0x43, 0x7C, bytes([9]))
    vga = [struct.unpack("<H", log[3 * i + 1:3 * i + 3])[0] & 0xFF for i in range(len(log) // 3) if log[3 * i] == 0x41 and struct.unpack("<H", log[3 * i + 1:3 * i + 3])[0] & 0x0700]
    assert vga[-2:] == [65, 33]


def test_relay_limit_of_the_firmware_is_respected(spawn, monkeypatch):
    monkeypatch.setenv("OTD_RELAY_WINDOW_MS", "60000")
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert live(c)
    sc = scope_for(c)
    for i in range(40):
        sc.set_vertical(1, bw_limit=bool(i % 2 == 0), settle_s=0.0)
    s = sc.vertical_state()
    assert s["relay"]["remaining"] == 0 and s["relay"]["wait_s"] > 0
    e = kind(sc.set_vertical, 1, bw_limit=True, settle_s=0.0)
    assert e.kind == "relay_limit" and vstat(c)[0][0]["bw"] == 0
    assert sc.set_vertical(1, position=1)["change"]["changed"]                  # no relay: still possible


def test_without_k_the_gate_stays_closed_and_the_library_cannot_open_it(spawn):
    c, d = spawn(files={"chk1kb": cal_file()})
    sc = scope_for(c)
    s = sc.vertical_state()
    assert s["gate"]["writable"] is False and s["gate"]["live"] is False and "-K" in s["gate"]["reason"] and s["range_known"] is False
    for call in (lambda: sc.set_vertical(1, vdiv=0.5), lambda: sc.autorange(1), lambda: sc.restore_vertical(sc.vertical_snapshot())):
        try:
            r = call()
            assert r.get("status", "refused") == "refused" or r.get("changed") is False
        except VerticalError as e:
            assert e.kind == "gate_closed"
    assert not (d / "analog.enable").exists()
    assert vstat(c)[0][0]["vb"] == 5
    assert sc.vdiv_source == "software"                                          # the range is not verified: the software value


def test_gate_file_alone_does_not_open_the_stage_and_k_does(spawn):
    c, d = spawn(files={"analog.enable": "1\n", "chk1kb": cal_file()})        # default boot: the gate file is not enough
    sc = scope_for(c)
    assert kind(sc.set_vertical, 1, vdiv=0.5).kind == "gate_closed"
    assert vstat(c)[0][0]["vb"] == 5
    c2, _ = _afe_spawn(spawn)                                                   # -K: cold start done
    sc2 = scope_for(c2)
    st = sc2.set_vertical(1, vdiv=0.5)
    assert st["channels"]["ch1"]["range_index"] == 4 and st["gate"]["live"] is True


def test_sensitive_range_and_value_errors(k_scope):
    sc, c = k_scope
    assert kind(sc.set_vertical, 1, vdiv=0.02).kind == "sensitive_range" and vstat(c)[0][0]["vb"] == 5
    assert isinstance(kind(sc.set_vertical, 1, vdiv=0.3), VerticalValueError)
    assert kind(sc.set_vertical, 1, position=9).kind == "value_not_allowed"


def test_snapshot_restore_and_scope(k_scope):
    sc, c = k_scope
    snap = sc.vertical_snapshot()
    with sc.vertical_scope():
        sc.set_vertical(1, vdiv=2.0)
        sc.set_vertical(2, coupling="ac")
        sc.set_vertical(2, bw_limit=True)
        sc.set_vertical(1, position=1)
        sc.set_vertical(2, enabled=False)
        assert vstat(c)[0][0]["vb"] == 6 and vstat(c)[0][1]["couple"] == 1
    ch, _ = vstat(c)
    assert (ch[0]["vb"], ch[1]["couple"], ch[1]["bw"], ch[0]["pos"], ch[1]["on"]) == (5, 0, 0, 0, 1)
    assert sc.vertical_snapshot()["channels"] == snap["channels"]


def test_autorange_converges_on_the_firmware_simulation(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:6", "sine:10000:6"))
    assert live(c)
    sc = scope_for(c)
    res = sc.autorange(1, allow_sensitive=True)
    assert res["status"] == "converged" and res["range_index"] == 2 and vstat(c)[0][0]["vb"] == 2 and res["changes"] <= 4
    sc2 = scope_for(c)
    c.set_src(0, "sine:10000:100")                                              # too big at range 2 (the source is defined at range 5): clipped
    res = sc2.autorange(1)
    assert res["status"] in ("converged", "best_available") and res["changes"] <= 4 and vstat(c)[0][0]["vb"] >= 5
    assert sum(1 for s in res["steps"] if s["action"] == "set_range") == res["changes"]


def test_autorange_stops_at_the_firmware_relay_limit(spawn, monkeypatch):
    monkeypatch.setenv("OTD_RELAY_WINDOW_MS", "60000")
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:2000", "sine:10000:6"))
    assert live(c)
    sc = scope_for(c)
    for i in range(40):
        sc.set_vertical(2, bw_limit=bool(i % 2 == 0), settle_s=0.0)
    res = sc.autorange(1)                                                       # needs the divider (a huge signal), the quota is gone
    assert res["status"] == "relay_limit" and res["changes"] <= 2 and vstat(c)[0][0]["vb"] < 7
