"""MCP server (python3 -m opentrace mcp): handshake, tools, errors and the real stdio protocol, all on the simulator."""
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from opentrace import mcp_server
from opentrace.scope import Scope

TOOLS = Path(__file__).resolve().parent.parent
try:
    import analysis  # noqa: F401
    HAVE_ANALYSIS = True
except Exception:
    HAVE_ANALYSIS = False
needs_analysis = pytest.mark.skipif(not HAVE_ANALYSIS, reason="tools/analysis missing")


class Client:
    """In-process client: one request -> one decoded response."""

    def __init__(self, source="square", **kw):
        self.srv = mcp_server.McpServer(Scope.sim(source), sim=True, **kw)
        self.n = 0

    def raw(self, line):
        out = self.srv.handle_line(line)
        return None if out is None else json.loads(out)

    def rpc(self, method, params=None):
        self.n += 1
        return self.raw(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}))

    def init(self, version="2025-03-26"):
        r = self.rpc("initialize", {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        self.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        return r

    def call(self, name, **args):
        r = self.rpc("tools/call", {"name": name, "arguments": args})
        res = r["result"]
        return json.loads(res["content"][0]["text"]), res["isError"]


@pytest.fixture
def c():
    cl = Client(rate_per_s=0)
    cl.init()
    return cl


# -- handshake -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("want,got", [("2024-11-05", "2024-11-05"), ("2025-03-26", "2025-03-26"), ("2099-01-01", "2025-03-26")])
def test_initialize_negotiates_version(want, got):
    r = Client().init(want)["result"]
    assert r["protocolVersion"] == got
    assert r["serverInfo"]["name"] == "opentrace" and "tools" in r["capabilities"] and "resources" in r["capabilities"]


def test_requests_before_initialize_are_refused():
    cl = Client()
    assert cl.rpc("tools/list")["error"]["code"] == -32002
    assert cl.rpc("ping")["result"] == {}


def test_notification_gets_no_answer(c):
    assert c.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}})) is None


def test_unknown_method(c):
    assert c.rpc("prompts/list")["error"]["code"] == -32601


# -- listing ------------------------------------------------------------------------------------------------------
EXPECTED = {"describe", "explain_state", "set_timebase", "set_trigger", "capture", "measure", "insights", "decode", "find_edges",
            "search", "find_event", "count_events", "autoset", "read_log", "sim_set_source", "signal_integrity", "vertical_state", "set_vertical", "autorange", "restore_vertical",
            "get_horizontal_position", "set_horizontal_position", "screenshot"}


def test_tools_list_has_schemas(c):
    tools = c.rpc("tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == EXPECTED
    for t in tools:
        assert t["description"] and len(t["description"]) > 40
        s = t["inputSchema"]
        assert s["type"] == "object" and s["additionalProperties"] is False
        assert t["annotations"]["destructiveHint"] is (t["name"] in {"set_vertical", "autorange", "restore_vertical"})      # these switch relays: clients should ask first


def test_screenshot_tool_returns_a_png_image(c):
    import base64
    r = c.rpc("tools/call", {"name": "screenshot", "arguments": {}})["result"]
    assert not r["isError"] and [b["type"] for b in r["content"]] == ["text", "image"]
    meta = json.loads(r["content"][0]["text"])
    assert meta["width"] == 800 and meta["height"] == 480 and meta["experimental"] and meta["simulated"]
    png = base64.b64decode(r["content"][1]["data"])
    assert r["content"][1]["mimeType"] == "image/png" and png[:8] == b"\x89PNG\r\n\x1a\n"


def test_no_write_tools_exposed(c):
    names = {t["name"] for t in c.rpc("tools/list")["result"]["tools"]}
    assert not {n for n in names if any(w in n for w in ("reg", "shell", "write", "install", "flash", "file"))}


def test_resources(c):
    lst = c.rpc("resources/list")["result"]["resources"]
    assert {r["uri"] for r in lst} == {"opentrace://state", "opentrace://capabilities"}
    cap = json.loads(c.rpc("resources/read", {"uri": "opentrace://capabilities"})["result"]["contents"][0]["text"])
    assert cap["channels"] == 2 and cap["record_samples"] == 4064
    st = json.loads(c.rpc("resources/read", {"uri": "opentrace://state"})["result"]["contents"][0]["text"])
    assert "summary" in st
    assert c.rpc("resources/read", {"uri": "opentrace://nope"})["error"]["code"] == -32002


# -- tools ----------------------------------------------------------------------------------------------------------
def test_describe(c):
    d, err = c.call("describe")
    assert not err
    assert d["channels"] == 2 and d["resolution_bits"] == 8 and d["record_samples"] == 4064 and d["counts_per_division"] == 25
    assert [t["index"] for t in d["timebases"]][:2] == [9, 10] and d["timebases"][-1]["index"] == 31
    assert any(t["index"] == 22 and t["verified"] for t in d["timebases"]) and not d["timebases"][-1]["verified"]
    assert set(d["decode_protocols"]) >= {"uart", "can", "i2c", "spi", "dmx", "ws2812", "onewire"} and d["hints"]
    assert "square" in d["simulator_sources"]


def test_explain_state_before_and_after(c):
    d, err = c.call("explain_state")
    assert not err and "No setup" in d["summary"] and "No record" in d["summary"]
    c.call("set_timebase", timebase=14, vdiv=0.5)
    c.call("set_trigger", slope="fall", mode="normal", level=10)
    c.call("capture")
    d, _ = c.call("explain_state")
    n = d["numbers"]
    assert n["timebase"]["index"] == 14 and n["trigger"]["slope"] == "fall" and n["trigger"]["mode"] == "normal"
    assert n["trigger"]["level_counts"] == 10 and n["trigger"]["level_v"] == pytest.approx(0.2)
    assert "falling edge" in d["summary"] and "normal" in d["summary"] and n["last_record"]["ch1_freq_hz"] == pytest.approx(1000, rel=0.01)


def test_set_timebase(c):
    d, err = c.call("set_timebase", timebase=15, vdiv=2)
    assert not err and d["timebase"] == 15 and d["sample_period_ns"] == 1000.0 and d["vdiv"] == [2.0, 2.0]
    d, err = c.call("set_timebase", timebase=25)
    assert not err and "not verified" in d["warning"]
    d, err = c.call("set_timebase", timebase="auto")
    assert not err and 9 <= d["timebase"] <= 22


def test_set_trigger_edge_and_pulse(c):
    d, err = c.call("set_trigger", type="pulse", when=">", width_ns=300000, polarity="pos", mode="auto")
    assert not err and d["type"] == "pulse" and d["when"] == ">" and d["width_ns"] == 300000 and d["polarity"] == "pos"
    d, err = c.call("set_trigger", type="edge", slope="rise", level="auto")
    assert not err and d["type"] == "edge" and d["slope"] == "rise"
    d, err = c.call("set_trigger", level_v=0.5)
    assert not err and d["level"] == pytest.approx(12.5)


def test_capture_summary(c):
    c.call("set_timebase", timebase=14)
    d, err = c.call("capture", records=2)
    assert not err and d["count"] == 2
    r = d["records"][0]
    assert r["samples"] == 4064 and r["trigger_index"] == 2022 and r["triggered"] and "samples" not in r["channels"]["ch1"]
    st = r["channels"]["ch1"]["stats"]
    assert st["freq_hz"] == pytest.approx(1000, rel=0.01) and st["duty"] == pytest.approx(0.5, abs=0.02) and st["vpp"] > 100
    assert r["channels"]["ch1"]["edge_list"]["count"] == 3 and r["units"]["stats"]["freq_hz"] == "Hz"
    assert len(json.dumps(d)) < 12000


@pytest.mark.parametrize("raw,key", [("decimated", "values"), ("minmax", "max"), ("edges", "edges"), ("lossless_b64", "bytes")])
def test_capture_raw_modes_bounded(c, raw, key):
    d, err = c.call("capture", raw=raw, max_points=64)
    assert not err
    s = d["records"][0]["channels"]["ch1"]["samples"]
    assert key in s
    if raw in ("decimated", "minmax"):
        assert len(s[key]) <= 64
    if raw == "lossless_b64":
        assert len(s["bytes"]) < 6000


def test_capture_raw_decimated_full_length_is_allowed(c):
    d, err = c.call("capture", raw="decimated", max_points=4064)
    assert not err and len(d["records"][0]["channels"]["ch1"]["samples"]["values"]) == 4064


def test_measure(c):
    d, err = c.call("measure", channel=1)
    m = d["measurements"][0]
    assert not err and "ch2" not in m and m["ch1"]["freq_hz"] == pytest.approx(1000, rel=0.01) and d["units"]["freq_hz"] == "Hz"
    d, _ = c.call("measure", channel="both", records=2)
    assert len(d["measurements"]) == 2 and "ch2" in d["measurements"][0]
    d, err = c.call("measure", new=False)
    assert not err


def test_measure_without_record_and_new_false():
    cl = Client()
    cl.init()
    d, err = cl.call("find_edges", new=False)
    assert err and "no record" in d["error"] and d["hint"]


def test_find_edges(c):
    d, err = c.call("find_edges", channel=1, max_edges=2)
    assert not err and d["count"] == 3 and len(d["edges"]) == 2 and d["truncated"]
    assert d["interval_ns"]["median"] == pytest.approx(500000, rel=0.02)
    assert {e["kind"] for e in d["edges"]} <= {"rising", "falling"}


def test_search(c):
    d, err = c.call("search", condition="freq<2000", max_records=5)
    assert not err and d["found"] == 1 and d["hits"][0]["reason"]
    d, err = c.call("search", condition="freq>100000", max_records=3)
    assert not err and d["found"] == 0 and "note" in d


def test_search_bad_condition(c):
    d, err = c.call("search", condition="banana")
    assert err and d["kind"] == "invalid_parameters" and "unknown condition" in d["error"]


@needs_analysis
def test_insights_and_decode_uart():
    cl = Client("uart", rate_per_s=0)
    cl.init()
    cl.call("set_timebase", timebase=15)
    cl.call("set_trigger", slope="fall", level=33)
    d, err = cl.call("insights")
    assert not err and d["cards"] and "UART" in d["cards"][0]["title"] and "titel" not in d["cards"][0]
    d, err = cl.call("decode", protocol="uart", channel=1, max_frames=3, options={"baud": 115200})
    assert not err and d["recognised"] and "Hello" in d["results"][0]["text"] and len(d["results"][0]["frames"]) <= 3
    d, err = cl.call("decode", protocol="auto", new=False)
    assert not err and d["results"][0]["protocol"].lower().startswith("uart")


@needs_analysis
@pytest.mark.parametrize("src,proto", [("can", "can"), ("i2c", "i2c"), ("spi", "spi"), ("dmx", "dmx"), ("ws2812", "ws2812"), ("onewire", "onewire")])
def test_decode_every_protocol_runs(src, proto):
    cl = Client(src, rate_per_s=0)
    cl.init()
    d, err = cl.call("autoset", mode="detect")
    assert not err
    d, err = cl.call("decode", protocol=proto)
    assert not err and isinstance(d["results"], list)


@needs_analysis
def test_autoset_detect_finds_uart():
    cl = Client("uart", rate_per_s=0)
    cl.init()
    d, err = cl.call("autoset", mode="detect")
    assert not err and d["timebase"] is not None and d["applied"]


def test_autoset_timebase(c):
    c.call("sim_set_source", source="sine", options={"freq": 5000})
    d, err = c.call("autoset")
    assert not err and 9 <= d["timebase"] <= 22 and d["type"] == "edge"
    d, _ = c.call("measure", channel=1)
    assert d["measurements"][0]["ch1"]["freq_hz"] == pytest.approx(5000, rel=0.02)


def test_sim_set_source_errors(c):
    d, err = c.call("sim_set_source", source="nonsense")
    assert err
    d, err = c.call("sim_set_source", options={"nonsense": 1})
    assert err and d["hint"]


def test_read_log_server_and_device(c):
    c.call("set_timebase", timebase=13)
    d, err = c.call("read_log", limit=5)
    assert not err and d["entries"][-1]["tool"] == "set_timebase" and d["entries"][-1]["changes_setup"] is True
    d, err = c.call("read_log", source="device")
    assert err and d["kind"] == "transport" and d["hint"]


# -- errors ---------------------------------------------------------------------------------------------------------------
def test_unknown_tool_is_protocol_error(c):
    r = c.rpc("tools/call", {"name": "write_register", "arguments": {}})
    assert r["error"]["code"] == -32602 and "unknown tool" in r["error"]["message"]
    assert c.rpc("tools/call", {"arguments": {}})["error"]["code"] == -32602


@pytest.mark.parametrize("tool,args,text", [
    ("set_timebase", {}, "missing required"),
    ("set_timebase", {"timebase": 99}, "outside"),
    ("set_timebase", {"timebase": "fast"}, "timebase"),
    ("set_timebase", {"timebase": 14, "bogus": 1}, "unknown parameter"),
    ("set_trigger", {}, "no trigger parameter"),
    ("set_trigger", {"slope": "up"}, "one of"),
    ("set_trigger", {"level": 500}, "-128..127"),
    ("set_trigger", {"level": "high"}, "level"),
    ("set_trigger", {"level": 1, "level_v": 1}, "either"),
    ("set_trigger", {"width_ns": 1}, ">= 20"),
    ("capture", {"records": 0}, ">= 1"),
    ("capture", {"records": 1000}, "<= 20"),
    ("capture", {"records": 10, "raw": "decimated"}, "limited"),
    ("capture", {"raw": "everything"}, "one of"),
    ("capture", {"max_points": "many"}, "expected integer"),
    ("capture", {"records": True}, "expected integer"),
    ("measure", {"channel": 3}, "one of"),
    ("decode", {"protocol": "ethernet"}, "one of"),
    ("decode", {"options": {"baud": [1]}}, "expected"),
    ("search", {}, "missing required"),
    ("search", {"condition": "x" * 500}, "longer"),
    ("find_edges", {"max_edges": 10 ** 6}, "<= 1000"),
])
def test_invalid_arguments_are_tool_errors(c, tool, args, text):
    d, err = c.call(tool, **args)
    assert err, d
    assert text in d["error"] and d["hint"] and d["kind"] in ("invalid_parameters",)


def test_arguments_must_be_object(c):
    r = c.rpc("tools/call", {"name": "describe", "arguments": [1]})["result"]
    assert r["isError"]


def test_bad_decoder_option_is_tool_error():
    pytest.importorskip("analysis")
    cl = Client("uart", rate_per_s=0)
    cl.init()
    d, err = cl.call("decode", protocol="uart", options={"no_such_option": 1})
    assert err and d["hint"]


def test_timeout_has_hint():
    cl = Client("square", rate_per_s=0)
    cl.init()
    cl.call("set_trigger", mode="normal", level=120)             # above the signal: never triggers
    d, err = cl.call("capture", timeout_ms=50)
    assert err and d["kind"] == "no_record" and "auto" in d["hint"]


def test_malformed_json_and_invalid_requests(c):
    assert c.raw("{not json")["error"]["code"] == -32700
    assert c.raw(b"\xff\xfe")["error"]["code"] == -32700
    assert c.raw("[1, 2")["error"]["code"] == -32700
    assert c.raw("42")["error"]["code"] == -32600
    assert c.raw(json.dumps({"jsonrpc": "1.0", "id": 1, "method": "ping"}))["error"]["code"] == -32600
    assert c.raw(json.dumps({"jsonrpc": "2.0", "id": 1, "method": 5}))["error"]["code"] == -32600
    assert c.raw(json.dumps({"jsonrpc": "2.0", "id": [1], "method": "ping"}))["error"]["code"] == -32600
    assert c.raw(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": [1]}))["error"]["code"] == -32602
    assert c.raw("") is None and c.raw("   \n") is None
    assert c.rpc("ping")["result"] == {}                          # still alive


def test_batch(c):
    out = json.loads(c.srv.handle_line(json.dumps([
        {"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}])))
    assert [r["id"] for r in out] == [1, 2]
    assert c.raw("[]")["error"]["code"] == -32600


def test_request_too_large():
    cl = Client(max_request_bytes=2000)
    cl.init()
    big = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "search", "arguments": {"condition": "a" * 5000}}})
    r = cl.raw(big)
    assert r["error"]["code"] == -32600 and "too large" in r["error"]["message"]
    assert cl.rpc("ping")["result"] == {}


def test_result_too_large_is_tool_error():
    cl = Client(max_result_chars=3000)
    cl.init()
    d, err = cl.call("describe")
    assert err and "too large" in d["error"] and d["hint"]


def test_rate_limit():
    cl = Client(rate_per_s=3)
    cl.init()
    res = [cl.call("explain_state") for _ in range(6)]
    assert [e for _, e in res][:3] == [False] * 3 and any(e and d["kind"] == "rate_limited" for d, e in res[3:])


def test_internal_failure_does_not_kill_server(c, monkeypatch):
    def boom(a):
        raise RuntimeError("kaboom")
    monkeypatch.setitem(c.srv._tools["describe"], "fn", boom)
    d, err = c.call("describe")
    assert err and d["kind"] == "internal" and "kaboom" in d["error"]
    assert c.rpc("ping")["result"] == {}


def test_serve_loop_skips_overlong_line_without_buffering():
    srv = mcp_server.McpServer(Scope.sim("sine"), sim=True, max_request_bytes=500)
    inp = io.BytesIO(b"x" * 3000 + b"\n" + b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
    out = io.StringIO()
    mcp_server.serve(srv, inp, out)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["error"]["code"] == -32600 and lines[1] == {"jsonrpc": "2.0", "id": 1, "result": {}}


# -- real process over stdio -------------------------------------------------------------------------------------------------
def _session(requests, *args, raw_lines=()):
    inp = "\n".join([json.dumps(r) for r in requests] + list(raw_lines)) + "\n"
    p = subprocess.run([sys.executable, "-m", "opentrace", "mcp", *args], cwd=TOOLS, input=inp, capture_output=True, text=True, timeout=120)
    return p, [json.loads(x) for x in p.stdout.splitlines()]


def test_subprocess_protocol():
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "set_timebase", "arguments": {"timebase": 14}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "capture", "arguments": {"raw": "minmax", "max_points": 32}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}]
    p, out = _session(reqs, "--sim", "square", "--rate-limit", "0", raw_lines=["{broken"])
    assert p.returncode == 0, p.stderr
    assert [o.get("id") for o in out] == [1, 2, 3, 4, 5, None]               # the notification gets no answer
    assert out[0]["result"]["protocolVersion"] == "2024-11-05"
    assert {t["name"] for t in out[1]["result"]["tools"]} == EXPECTED
    cap = json.loads(out[3]["result"]["content"][0]["text"])
    assert cap["records"][0]["channels"]["ch1"]["stats"]["freq_hz"] == pytest.approx(1000, rel=0.01)
    assert out[4]["error"]["code"] == -32602 and out[5]["error"]["code"] == -32700


def test_subprocess_stdout_is_only_json_and_sim_options():
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "measure", "arguments": {"channel": 1}}}]
    p, out = _session(reqs, "--sim", "square", "--sim-opt", "freq=2e3", "--timebase", "13", "--rate-limit", "0")
    m = json.loads(out[1]["result"]["content"][0]["text"])
    assert m["measurements"][0]["ch1"]["freq_hz"] == pytest.approx(2000, rel=0.02) and m["measurements"][0]["record"]["timebase"] == 13


def test_subprocess_needs_a_source():
    p = subprocess.run([sys.executable, "-m", "opentrace", "mcp"], cwd=TOOLS, input="", capture_output=True, text=True, timeout=60)
    assert p.returncode == 2 and "choose a source" in p.stderr and p.stdout == ""


def test_subprocess_eof_ends_cleanly():
    p = subprocess.run([sys.executable, "-m", "opentrace", "mcp", "--sim", "sine"], cwd=TOOLS, input="", capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and p.stdout == ""
