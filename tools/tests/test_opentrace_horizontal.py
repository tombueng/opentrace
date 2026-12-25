"""Horizontal position, zoom window and hold-off through the library, the command line and the MCP server (opentrace/horizontal.py), on the simulator and
against the host build of otd (the same C code as on the scope). Experimental; a display setting plus the trigger hold-off registers, never anything else."""
import json
import struct

import pytest

from opentrace import Scope
from opentrace import horizontal as H
from opentrace import cli
from opentrace.horizontal import HorizontalError, HorizontalUnsupported
from opentrace.trigger import TriggerError
from test_mcp_server import Client
from test_opentrace_vertical_host import scope_for
from test_otd_host import binary, pytestmark, start  # noqa: F401  (fixtures)


@pytest.fixture
def sc():
    s = Scope.sim("sine")
    s.configure(timebase=14)
    return s


# arithmetic

def test_limits_spans_and_steps():
    assert H.limits_of(0) == (-442, 422) and H.span_of(0) == 3200
    assert [H.span_of(z) for z in range(6)] == [3200, 1600, 800, 400, 200, 100]
    assert [H.step_of(z) for z in range(6)] == [5, 2, 1, 1, 1, 1]
    for z in range(6):
        lo, hi = H.limits_of(z)
        assert H.start_of(hi, z) == 0 and H.start_of(lo, z) == 4064 - H.span_of(z)
        assert H.start_of(hi + 500, z) == 0 and H.start_of(lo - 500, z) == 4064 - H.span_of(z)
    assert H.start_of(0, 0) == 422 and H.start_of(200, 2) == 2022 - 400 - 200


def test_rescale_keeps_the_time():
    assert H.rescale(200, 14, 17, 0) == 20 and H.rescale(-200, 14, 17, 0) == -20 and H.rescale(-25, 14, 17, 0) == -2
    assert H.rescale(420, 17, 14, 0) == 422 and H.rescale(0, 14, 17, 0) == 0


def test_holdoff_series_and_readout():
    assert [H.holdoff_step(50, 1), H.holdoff_step(100, 1), H.holdoff_step(200, 1), H.holdoff_step(500, 1)] == [100, 200, 500, 1000]
    assert H.holdoff_step(1_000_000_000, 1) == 1_000_000_000 and H.holdoff_step(10, -1) == 10 and H.holdoff_step(70, -1) == 50 and H.holdoff_step(70, 1) == 100
    assert [H.format_position(x) for x in (0, 12400, -1250000, 40, 123456, 2e9)] == ["0 ns", "+12.4 us", "-1.25 ms", "+40 ns", "+123 us", "+2.00 s"]


def test_zoom_index_accepts_numbers_and_x_text():
    assert [H.zoom_index(z) for z in (1, 2, 4, 8, 16, 32, "x4", " X8 ", 2.0)] == [0, 1, 2, 3, 4, 5, 2, 3, 1]
    for bad in (3, 64, 0, "x3", None, "abc"):
        with pytest.raises(HorizontalError):
            H.zoom_index(bad)


# the library on the simulator

def test_info_defaults(sc):
    d = sc.horizontal_info()
    assert d["position_samples"] == 0 and d["position_s"] == 0 and d["zoom"] == 1 and d["window_samples"] == 3200 and d["first_sample"] == 422
    assert d["limits_samples"] == [-442, 422] and d["limits_div"] == [-2.21, 2.11] and d["trigger_sample"] == 2022
    assert d["sample_period_ns"] == 400 and d["window_s"] == pytest.approx(3200 * 400e-9) and d["holdoff_ns"] == 500
    assert d["experimental"] and "trigger delay" in d["not_confirmed"]


def test_set_position_in_every_unit(sc):
    d = sc.set_horizontal_position(position_div=1)
    assert d["position_samples"] == 200 and d["position_s"] == pytest.approx(200 * 400e-9) and d["delay_s"] == pytest.approx(-200 * 400e-9) and d["first_sample"] == 222
    assert d["position_text"] == "+80.0 us" and d["position_div"] == 1.0
    assert sc.set_horizontal_position(position_s=40e-6)["position_samples"] == 100
    assert sc.set_horizontal_position(delay_s=40e-6)["position_samples"] == -100
    assert sc.set_horizontal_position(position_samples=-50)["position_samples"] == -50
    assert sc.set_horizontal_position()["position_samples"] == -50, "nothing given: a read"
    assert sc.set_horizontal_position(center=True)["position_samples"] == 0
    assert sc.reset_horizontal_position()["position_samples"] == 0


def test_zoom_and_the_press_keep_each_other(sc):
    sc.set_horizontal_position(position_div=1)
    d = sc.set_horizontal_position(zoom=4)
    assert (d["zoom"], d["window_samples"], d["position_samples"], d["first_sample"]) == (4, 800, 200, 2022 - 400 - 200)
    assert d["limits_samples"] == [2022 - 400 - 3264, 2022 - 400]
    d = sc.set_horizontal_position(center=True)
    assert (d["position_samples"], d["zoom"]) == (0, 4), "the press centres, the zoom stays"
    d = sc.set_horizontal_position(position_div=6, zoom="x2")
    assert (d["zoom"], d["position_samples"]) == (2, 1200) and d["limits_samples"] == [-1242, 1222]
    d = sc.set_horizontal_position(zoom=1)
    assert (d["zoom"], d["position_samples"]) == (1, 422), "a position that no longer fits is clamped"


def test_refusals_say_what_is_allowed(sc):
    for kw in ({"position_div": 3}, {"position_div": -3}, {"position_samples": 423}, {"position_s": 1.0}, {"delay_s": -1.0}):
        with pytest.raises(HorizontalError) as e:
            sc.set_horizontal_position(**kw)
        assert e.value.hint and e.value.allowed == [-442, 422] and "divisions" in str(e.value)
    with pytest.raises(HorizontalError, match="only one"):
        sc.set_horizontal_position(position_div=1, position_s=1e-6)
    with pytest.raises(HorizontalError, match="center=True"):
        sc.set_horizontal_position(position_div=1, center=True)
    for bad in (float("nan"), "x", True):
        with pytest.raises(HorizontalError):
            sc.set_horizontal_position(position_div=bad)
    with pytest.raises(HorizontalError, match="zoom"):
        sc.set_horizontal_position(zoom=3)
    assert sc.horizontal_info()["position_samples"] == 0, "nothing changed"


def test_the_position_is_kept_in_time_on_a_new_timebase(sc):
    sc.set_horizontal_position(position_s=80e-6)
    assert sc.horizontal_info()["position_samples"] == 200
    sc.configure(timebase=17)
    assert sc.horizontal_info()["position_samples"] == 20 and sc.horizontal_info()["position_s"] == pytest.approx(80e-6)
    sc.configure(timebase=14)
    assert sc.horizontal_info()["position_samples"] == 200


def test_holdoff_api(sc):
    assert sc.holdoff_info()["holdoff_ns"] == 500
    assert sc.set_holdoff(us=2)["holdoff_ns"] == 2000 and sc.transport.regs[0x0a] == 200
    assert sc.set_holdoff(step=1)["holdoff_ns"] == 5000 and sc.set_holdoff(step=-1)["holdoff_ns"] == 2000
    assert sc.set_holdoff(s=10)["holdoff_ns"] == 10_000_000_000 and sc.transport.regs[0x0b] == 1_000_000_000 >> 16
    assert sc.set_holdoff(ns=100)["holdoff_ns"] == 100
    assert sc.set_holdoff(ms=1.5)["holdoff_ns"] == 1_500_000
    assert sc.set_holdoff(ns=96)["holdoff_ns"] == 100, "rounded to the 10 ns step"
    for kw in ({"ns": 94}, {"ns": 10_000_000_100}, {"us": 0.05}, {"s": 11}):
        with pytest.raises(HorizontalError, match="100 ns .. 10 s"):
            sc.set_holdoff(**kw)
    with pytest.raises(HorizontalError, match="exactly one"):
        sc.set_holdoff()
    with pytest.raises(HorizontalError, match="exactly one"):
        sc.set_holdoff(ns=200, us=1)
    assert sc.holdoff_info()["holdoff_ns"] == 100


def test_holdoff_survives_a_new_setup_and_reaches_the_registers(sc):
    sc.set_holdoff(us=20)
    sc.configure(timebase=15, trigger={"slope": "fall"})
    assert sc.transport.regs[0x0a] == 2000 and sc.holdoff_info()["holdoff_ns"] == 20_000
    s2 = Scope.sim("sine")
    s2.configure(timebase=14)
    assert s2.transport.regs[0x0a] == 50 and s2.transport.regs[0x0b] == 0, "never set by a script: the default 500 ns as before"


def test_set_trigger_takes_the_holdoff(sc):
    d = sc.set_trigger(holdoff_ns=2000)
    assert d["holdoff_ns"] == 2000 and sc.holdoff_info()["holdoff_ns"] == 2000
    d = sc.set_trigger(slope="fall", holdoff_ms=0.01)
    assert d["holdoff_ns"] == 10_000 and d["slope"] == "fall"
    assert sc.trigger_info()["holdoff_ns"] == 10_000 and "100 ns .. 10 s" in sc.trigger_info()["limits"]["holdoff"]
    with pytest.raises(TriggerError, match="only one"):
        sc.set_trigger(holdoff_ns=500, holdoff_ms=1)
    for kw in ({"holdoff_ns": 50}, {"holdoff_ms": 20000}, {"holdoff_ns": float("inf")}, {"holdoff_ms": True}):
        with pytest.raises(TriggerError):
            sc.set_trigger(**kw)
    assert sc.holdoff_info()["holdoff_ns"] == 10_000


def test_a_transport_without_the_command_raises_unsupported():
    from opentrace.transport import Transport

    class Plain(Transport):
        name = "plain"

        def write_regs(self, items): pass

        def read_regs(self, first, count): return [0] * count

        def acquire(self, delay_us=0, timeout_ms=3000): raise NotImplementedError

        def shell(self, command): return ""

    s = Scope(Plain())
    with pytest.raises(HorizontalUnsupported) as e:
        s.horizontal_info()
    assert e.value.hint and "otd" in e.value.hint
    with pytest.raises(HorizontalUnsupported):
        s.set_holdoff(us=1)


# against the host build of otd

def test_against_otd_host(start):
    c = start("-t", "14", "-1", "square")
    s = scope_for(c)
    d = s.horizontal_info()
    assert d["limits_samples"] == [-442, 422] and d["holdoff_ns"] == 500 and d["sample_period_ns"] == 400
    d = s.set_horizontal_position(position_div=-1.5, zoom=2)
    assert (d["position_samples"], d["zoom"], d["first_sample"], d["window_samples"]) == (-300, 2, 2022 - 800 + 300, 1600)
    st = c.request(0x43, 0x71)
    assert struct.unpack_from("<hBHHI", st, 301) == (-300, 1, 1600, 1522, 50)
    with pytest.raises(HorizontalError):
        s.set_horizontal_position(position_div=40, zoom=1)
    assert s.set_holdoff(us=7)["holdoff_ns"] == 7000 and c.shadow()[0x0a] == 700
    s.configure(timebase=15, trigger={"slope": "fall"})
    assert s.holdoff_info()["holdoff_ns"] == 7000 and c.shadow()[0x0a] == 700, "the device keeps its own hold-off through a new setup from the library"
    assert s.set_trigger(holdoff_ms=0.003)["holdoff_ns"] == 3000
    assert s.reset_horizontal_position()["position_samples"] == 0
    assert s.horizontal_info()["zoom"] == 2 and s.horizontal_info()["window_samples"] == 1600


# MCP server

@pytest.fixture
def mcp():
    cl = Client("sine", rate_per_s=0)
    cl.init()
    cl.srv.scope.configure(timebase=14)
    return cl


def rpc(cl, name, **args):
    return cl.call(name, **args)


def test_mcp_tools_exist_and_are_marked(mcp):
    tools = {t["name"]: t for t in mcp.rpc("tools/list")["result"]["tools"]}
    assert tools["get_horizontal_position"]["annotations"]["readOnlyHint"] is True
    t = tools["set_horizontal_position"]
    assert t["annotations"]["readOnlyHint"] is False and t["annotations"]["destructiveHint"] is False and "Experimental" in t["description"] and "display only" in t["description"]
    assert "holdoff_ms" in tools["set_trigger"]["inputSchema"]["properties"] and "holdoff_ns" in tools["set_trigger"]["inputSchema"]["properties"]
    assert "confirm" not in t["inputSchema"]["properties"], "a display setting needs no confirmation"


def test_mcp_set_and_get_horizontal_position(mcp):
    d, err = rpc(mcp, "get_horizontal_position")
    assert not err and d["position_samples"] == 0 and d["limits_samples"] == [-442, 422]
    d, err = rpc(mcp, "set_horizontal_position", position_div=1.5)
    assert not err and d["position_samples"] == 300
    d, err = rpc(mcp, "set_horizontal_position", position_us=-40.0, zoom=2)
    assert not err and d["position_samples"] == -100 and d["zoom"] == 2
    d, err = rpc(mcp, "set_horizontal_position", delay_us=40.0)
    assert not err and d["position_samples"] == -100, "a delay of +40 us = the screen centre 40 us after the trigger = the trigger point 40 us left of the centre"
    d, err = rpc(mcp, "set_horizontal_position", position_samples=50)
    assert not err and d["position_samples"] == 50
    d, err = rpc(mcp, "set_horizontal_position", center=True)
    assert not err and d["position_samples"] == 0 and d["zoom"] == 2
    assert mcp.srv.calls[-1]["changes_setup"] is True


def test_mcp_refusals_have_kind_and_hint(mcp):
    d, err = rpc(mcp, "set_horizontal_position")
    assert err and d["kind"] == "invalid_parameters" and "get_horizontal_position" in d["hint"]
    d, err = rpc(mcp, "set_horizontal_position", position_div=30)
    assert err and d["kind"] == "invalid_parameters" and "divisions" in d["error"] and d["hint"]
    d, err = rpc(mcp, "set_horizontal_position", zoom=3)
    assert err and d["kind"] == "invalid_parameters", "zoom is an enum in the schema"
    d, err = rpc(mcp, "set_horizontal_position", position_div=1, position_us=2)
    assert err and "only one" in d["error"]
    d, err = rpc(mcp, "get_horizontal_position")
    assert not err and d["position_samples"] == 0, "nothing changed"


def test_mcp_set_trigger_with_holdoff(mcp):
    d, err = rpc(mcp, "set_trigger", holdoff_ms=0.002)
    assert not err and d["holdoff_ns"] == 2000
    d, err = rpc(mcp, "set_trigger", slope="fall", holdoff_ns=800)
    assert not err and d["holdoff_ns"] == 800 and d["slope"] == "fall"
    d, err = rpc(mcp, "set_trigger", holdoff_ns=50)
    assert err and d["kind"] == "invalid_parameters" and "100 ns .. 10 s" in d["error"]
    dd, err = rpc(mcp, "describe")
    hw = dd["trigger"]["hardware"]
    assert "holdoff" in hw and not any("holdoff" in x for x in hw["not_available"]) and "set_horizontal_position" in hw["trigger_point"]


# command line

def run_cli(capsys, *args):
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_cli_horizontal(capsys):
    rc, out, err = run_cli(capsys, "--json", "--sim", "sine", "horizontal", "--div", "1", "--zoom", "4")
    d = json.loads(out)
    assert rc == 0 and d["position_samples"] == 200 and d["zoom"] == 4 and d["window_samples"] == 800
    rc, out, err = run_cli(capsys, "--sim", "sine", "horizontal")
    assert rc == 0 and "position 0" in out and "Experimental" in out and "display only" in out
    rc, out, err = run_cli(capsys, "--sim", "sine", "--timebase", "14", "horizontal", "--us", "-80", "--holdoff-ns", "2000")
    assert rc == 0 and "-200 samples" in out and "hold-off 2000 ns" in out
    rc, out, err = run_cli(capsys, "--json", "--sim", "sine", "horizontal", "--div", "9")
    assert rc == 2 and json.loads(out)["hint"], "out of range: exit 2 with a hint"
    rc, out, err = run_cli(capsys, "--sim", "sine", "horizontal", "--div", "9")
    assert rc == 2 and "hint:" in err and "divisions" in err
    rc, out, err = run_cli(capsys, "--json", "--sim", "sine", "trigger", "--holdoff-ms", "0.01")
    assert rc == 0 and json.loads(out)["holdoff_ns"] == 10_000
    rc, out, err = run_cli(capsys, "--json", "--sim", "sine", "trigger", "--holdoff-ns", "30")
    assert rc == 2
    rc, out, err = run_cli(capsys, "--json", "--sim", "sine", "horizontal", "--center", "--div", "1")
    assert rc == 2
