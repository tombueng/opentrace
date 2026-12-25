"""MCP tools of the vertical front end (vertical_state, set_vertical, autorange, restore_vertical) on the simulator front end: schema, audit log, limits."""
import json

import pytest

from opentrace import mcp_server
from opentrace.scope import Scope
from test_mcp_server import Client

VERT = ("vertical_state", "set_vertical", "autorange", "restore_vertical")


class VClient(Client):
    def __init__(self, frontend="live", amp=None, **kw):
        kw.setdefault("rate_per_s", 0)
        kw.setdefault("tool_min_interval_s", {})
        sc = Scope.sim("sine", frontend=frontend, seed=3)
        if amp is not None:
            sc.transport.set_source(amp=amp)
        self.srv = mcp_server.McpServer(sc, sim=True, **kw)
        self.n = 0


@pytest.fixture
def v():
    c = VClient()
    c.init()
    return c


def test_tools_have_schemas_and_no_gate_or_register_tool(v):
    tools = {t["name"]: t for t in v.rpc("tools/list")["result"]["tools"]}
    for n in VERT:
        assert n in tools and tools[n]["inputSchema"]["type"] == "object" and tools[n]["inputSchema"]["additionalProperties"] is False
    assert tools["vertical_state"]["annotations"]["readOnlyHint"] is True
    assert tools["set_vertical"]["annotations"]["readOnlyHint"] is False and tools["set_vertical"]["annotations"]["destructiveHint"] is True
    assert tools["set_vertical"]["inputSchema"]["required"] == ["channel", "confirm"]
    props = tools["set_vertical"]["inputSchema"]["properties"]
    assert {"vdiv_v", "coupling", "bw_limit_20mhz", "position_div", "enabled", "probe_factor", "invert", "allow_sensitive", "max_relay_changes"} <= set(props)
    assert not [n for n in tools if any(w in n for w in ("gate", "arm", "register", "cold", "enable_", "raw", "shell"))]


def test_state_is_read_only_and_shows_quota_gate_and_volts(v):
    d, err = v.call("vertical_state")
    assert not err and d["relay"]["remaining"] == 40 and d["gate"]["writable"] is True and d["volts"]["source"] == "device"
    assert d["channels"]["ch1"]["vdiv_v"] == pytest.approx(1.0) and d["channels"]["ch1"]["probe"] == 10
    assert v.srv.scope.transport.fe.writes == 0
    log, _ = v.call("read_log")
    e = [c for c in log["entries"] if c["tool"] == "vertical_state"][-1]
    assert e["ok"] and e["changes_setup"] is False and "vertical" not in e


def test_set_vertical_needs_confirm_and_exactly_one_change(v):
    d, err = v.call("set_vertical", channel=1, vdiv_v=0.5)
    assert err and "confirm" in d["error"]
    d, err = v.call("set_vertical", channel=1, vdiv_v=0.5, confirm=False)
    assert err and "must be one of" in d["error"]
    d, err = v.call("set_vertical", channel=1, confirm=True)
    assert err and "exactly one" in d["error"]
    d, err = v.call("set_vertical", channel=1, confirm=True, vdiv_v=0.5, coupling="ac")
    assert err and "exactly one" in d["error"]
    d, err = v.call("set_vertical", channel=3, confirm=True, vdiv_v=0.5)
    assert err
    d, err = v.call("set_vertical", channel=1, confirm=True, position_div=5)
    assert err and "<= 4" in d["error"]
    d, err = v.call("set_vertical", channel=1, confirm=True, bogus=1)
    assert err and "unknown parameter" in d["error"]
    assert v.srv.scope.transport.fe.writes == 0


def test_set_vertical_changes_and_is_audited(v):
    d, err = v.call("set_vertical", channel=2, confirm=True, coupling="gnd")
    assert not err and d["change"]["relay_changes"] == 2 and d["relay"]["remaining"] == 38 and d["channels"]["ch2"]["coupling"] == "gnd"
    d, err = v.call("set_vertical", channel=1, confirm=True, vdiv_v=0.5)
    assert not err and d["channels"]["ch1"]["vdiv_v"] == pytest.approx(0.5) and d["volts"]["vdiv_v"][0] == pytest.approx(0.5)
    log, _ = v.call("read_log")
    es = [c for c in log["entries"] if c["tool"] == "set_vertical"]
    assert len(es) == 2 and es[0]["changes_setup"] is True
    assert es[0]["vertical"] == {"channel": 2, "param": "coupling", "from": "dc", "to": "gnd", "changed": True, "relay_changes": 2, "relay_remaining": 38, "session_changes": 1}
    assert es[1]["arguments"] == {"channel": 1, "confirm": True, "vdiv_v": 0.5}


def test_refusals_are_results_with_kind_and_hint_and_are_audited():
    c = VClient(frontend="closed")
    c.init()
    d, err = c.call("set_vertical", channel=1, confirm=True, vdiv_v=0.5)
    assert err and d["kind"] == "gate_closed" and "human" in d["hint"] and "Do not retry" in d["hint"]
    d, err = c.call("set_vertical", channel=1, confirm=True, coupling="ac")
    assert err and d["kind"] == "gate_closed"
    d, err = c.call("set_vertical", channel=1, confirm=True, enabled=False)           # software only (like the key of the panel): no gate involved
    assert not err and d["channels"]["ch1"]["enabled"] is False
    d, err = c.call("set_vertical", channel=1, confirm=True, vdiv_v=0.3)
    assert err and d["kind"] == "value_not_allowed" and "1-2-5" in d["hint"]
    d, err = c.call("set_vertical", channel=1, confirm=True, vdiv_v=0.02)
    assert err and d["kind"] == "gate_closed"
    log, _ = c.call("read_log")
    es = [e for e in log["entries"] if e["tool"] == "set_vertical"]
    assert [e["ok"] for e in es] == [False, False, True, False, False] and es[0]["vertical"]["refused"] == "gate_closed" and es[0]["changes_setup"] is False
    d, err = c.call("vertical_state")
    assert not err and d["gate"]["writable"] is False and "-K" in d["gate"]["reason"]


def test_sensitive_and_relay_limit_kinds(v):
    d, err = v.call("set_vertical", channel=1, confirm=True, vdiv_v=0.02)
    assert err and d["kind"] == "sensitive_range"
    d, err = v.call("set_vertical", channel=1, confirm=True, vdiv_v=0.02, allow_sensitive=True)
    assert not err and d["channels"]["ch1"]["range_index"] == 0
    d, err = v.call("set_vertical", channel=1, confirm=True, coupling="gnd", max_relay_changes=1)
    assert err and "max_relay_changes" in d["error"]
    fe = v.srv.scope.transport.fe
    fe.relay_t = [fe._now()] * 40
    d, err = v.call("set_vertical", channel=2, confirm=True, bw_limit_20mhz=True)
    assert err and d["kind"] == "relay_limit" and d["relay"]["remaining"] == 0 and "wait" in d["hint"]


def test_session_limit_default_20_and_configurable():
    assert mcp_server.DEFAULT_MAX_VERTICAL_CHANGES == 20
    c = VClient(max_vertical_changes=3)
    c.init()
    for p in (1, 2, 3):
        d, err = c.call("set_vertical", channel=1, confirm=True, position_div=p)
        assert not err
    d, err = c.call("set_vertical", channel=1, confirm=True, position_div=4)
    assert err and d["kind"] == "session_limit" and "--max-vertical-changes" in d["hint"]
    d, err = c.call("restore_vertical", confirm=True)                          # restoring stays possible
    assert not err and d["state"]["channels"]["ch1"]["position_counts"] == 0
    d, _ = c.call("describe")
    assert d["limits"]["vertical_changes_per_session"] == 3
    d20 = VClient()
    assert d20.srv.max_vertical_changes == 20 and d20.srv.scope.vertical_change_limit == 20


def test_rate_limit_per_tool():
    c = VClient(tool_min_interval_s={"set_vertical": 30.0})
    c.init()
    d, err = c.call("set_vertical", channel=1, confirm=True, position_div=1)
    assert not err
    d, err = c.call("set_vertical", channel=1, confirm=True, position_div=2)
    assert err and d["kind"] == "rate_limited" and "once every 30" in d["error"]
    d, err = c.call("vertical_state")                                          # other tools are not held back
    assert not err
    srv = mcp_server.McpServer(Scope.sim("sine"), sim=True)
    assert srv.tool_min_interval_s["autorange"] >= srv.tool_min_interval_s["set_vertical"] >= 1.0


def test_restore_vertical(v):
    d, err = v.call("restore_vertical", confirm=True)
    assert err and "nothing to restore" in d["error"]
    v.call("set_vertical", channel=1, confirm=True, vdiv_v=2.0)
    v.call("set_vertical", channel=1, confirm=True, coupling="ac")
    d, err = v.call("restore_vertical", confirm=True, to="before_last_change")
    assert not err and d["state"]["channels"]["ch1"]["coupling"] == "dc" and d["state"]["channels"]["ch1"]["range_index"] == 6
    d, err = v.call("restore_vertical", confirm=True)
    assert not err and d["state"]["channels"]["ch1"]["range_index"] == 5 and d["changed"] is True
    d, err = v.call("restore_vertical", confirm=True, to="nowhere")
    assert err
    log, _ = v.call("read_log")
    e = [c for c in log["entries"] if c["tool"] == "restore_vertical"][-2]
    assert e["vertical"]["to"] == "session_start" and e["vertical"]["changes"] == 1


def test_autorange_tool():
    c = VClient(amp=6)
    c.init()
    d, err = c.call("autorange", channel=1)
    assert err                                                                  # confirm missing
    d, err = c.call("autorange", channel=1, confirm=True, allow_sensitive=True)
    assert not err and d["status"] == "converged" and d["changes"] <= 4 and d["steps"][0]["action"] == "measure" and 55 <= d["fill_pct"] <= 85
    d, err = c.call("autorange", channel=1, confirm=True, max_changes=9)
    assert err
    log, _ = c.call("read_log")
    e = [x for x in log["entries"] if x["tool"] == "autorange"][-2]
    assert e["vertical"]["status"] == "converged" and e["changes_setup"] is True and "relay_remaining" in e["vertical"]
    c2 = VClient(frontend="closed")
    c2.init()
    d, err = c2.call("autorange", channel=1, confirm=True)
    assert not err and d["status"] == "refused" and d["changes"] == 0


def test_describe_and_explain_state_list_the_vertical_state(v):
    d, _ = v.call("describe")
    assert d["vertical"]["available"] and d["vertical"]["channels"]["ch1"]["vdiv_v"] == pytest.approx(1.0) and d["vertical"]["relay"]["remaining"] == 40
    assert d["volts"]["vdiv_source"] == "device" and set(VERT) <= set(d["tools"])
    e, _ = v.call("explain_state")
    assert "CH1: 1 V/div (range 100 mV at the input x probe 10x)" in e["summary"] and "Relay quota: 40 of 40" in e["summary"] and e["numbers"]["vertical"]["available"]
    c = VClient(frontend="off")
    c.init()
    d, _ = c.call("describe")
    assert d["vertical"]["available"] is False
    e, _ = c.call("explain_state")
    assert "Vertical state not readable" in e["summary"]
    assert "probe factor unknown, assuming 1x" in json.dumps(e["numbers"]["volts"])


def test_measurements_carry_vdiv_and_probe(v):
    v.call("set_vertical", channel=1, confirm=True, probe_factor=100)
    d, _ = v.call("measure", channel="both")
    m = d["measurements"][0]
    assert m["ch1"]["vdiv_v"] == pytest.approx(10.0) and m["ch1"]["probe"] == 100 and m["ch2"]["probe"] == 10
    assert m["record"]["vdiv_v"][0] == pytest.approx(10.0) and m["record"]["vdiv_source"] == "device"
    d, _ = v.call("capture")
    assert d["records"][0]["channels"]["ch1"]["stats"]["probe"] == 100
    assert d["records"][0]["channels"]["ch1"]["stats"]["vpp_v"] == pytest.approx(d["records"][0]["channels"]["ch1"]["stats"]["vpp"] * 10.0 / 25)


def test_set_timebase_vdiv_is_only_a_fallback(v):
    d, err = v.call("set_timebase", timebase=14, vdiv=7.0)
    assert not err and d["vdiv"][0] == pytest.approx(1.0)                      # the real range wins
    c = VClient(frontend="closed")
    c.init()
    d, err = c.call("set_timebase", timebase=14, vdiv=7.0)
    assert d["vdiv"] == [7.0, 7.0]
