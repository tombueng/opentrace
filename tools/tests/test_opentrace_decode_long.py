"""Scope.decode_long and the CLI command decode-long (simulator; the history path through a fake 0x75 service)."""
import json
import struct
from pathlib import Path

import numpy as np
import pytest

from opentrace import Scope, cli
from opentrace.transport import SimTransport, TransportError

try:
    import analysis  # noqa: F401
    HAVE_ANALYSIS = True
except Exception:
    HAVE_ANALYSIS = False
pytestmark = pytest.mark.skipif(not HAVE_ANALYSIS, reason="tools/analysis not available")

TOOLS = Path(__file__).resolve().parent.parent


def run_json(capsys, *args):
    rc = cli.main(list(args) + ["--json"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    return json.loads(out.out)


# Scope.decode_long
@pytest.mark.parametrize("source,proto", [("uart", "uart"), ("can", "can"), ("dmx", "dmx"), ("i2c", "i2c"), ("ws2812", "ws2812")])
def test_decode_long_recognises_the_simulator_sources(source, proto):
    sc = Scope.sim(source, sync=False)
    d = sc.decode_long(8)
    assert d["protocol"] == proto, d["notes"]
    assert d["n_records"] == 8 and len(d["records"]) == 8 and len(d["gaps"]) == 7
    assert d["n_telegrams"] == len(d["telegrams"]) > 0
    cov = d["coverage"]
    assert 0 < cov["seen_pct"] < 100 and cov["gaps"] == 7 and len(cov["bar"]) == 60
    # the blind time of the simulator is at least the 2.1 ms FIFO read plus the 10 ms request / response
    assert all(g["kind"] == "unseen gap" and g["length_ms"] >= 10.0 for g in d["gaps"])
    assert all(r["span_ms"] > 0 and r["period_ns"] > 0 for r in d["records"])


def test_decode_long_uart_text_and_markers():
    d = Scope.sim("uart", sync=False, text="Hello OpenTrace\r\n").decode_long(20)
    assert d["protocol"] == "uart" and d["params"]["baud"] == 115200
    texts = [t["text"] for t in d["telegrams"] if t["status"] == "complete"]
    assert all(t == "Hello OpenTrace\\r\\n" for t in texts)
    assert d["streams"]["text"].count("⟨gap") == 19
    assert d["n_partial"] > 0                       # a random cut hits the message most of the time


def test_decode_long_sync_records_give_complete_messages():
    d = Scope.sim("uart", sync=True).decode_long(6)
    assert d["n_complete"] == 6                      # the trigger sits on the start bit: every record starts with a whole message
    assert all(t["check"] == "framing ok" for t in d["telegrams"] if t["status"] == "complete")
    assert all(t["text"] == "Hello OpenTrace\\r\\n" for t in d["telegrams"] if t["status"] == "complete")


def test_decode_long_can_diff_and_database(tmp_path_factory):
    db = TOOLS / "tests" / "data" / "can_db_demo.json"
    d = Scope.sim("can", sync=False, id=0x100, data=b"\x05\x11\x22\x33").decode_long(6, can_db=str(db))
    comp = [t for t in d["telegrams"] if t["status"] == "complete"]
    assert comp and comp[0]["diff"] == {"first": True}
    assert all(t["diff"]["changed_bytes"] == [] for t in comp[1:])
    assert "ENGINE_STATUS" in comp[0]["layers"][0]["summary"]


def test_decode_long_i2c_names_the_device():
    d = Scope.sim("i2c", sync=True).decode_long(3)
    t = next(x for x in d["telegrams"] if "addr" in x["fields"])
    assert t["fields"]["addr"] == 0x48 and "temperature" in t["layers"][0]["summary"]


def test_decode_long_dmx_universe():
    sc = Scope.sim("dmx", sync=False, slots=24)
    d = sc.decode_long(16)
    u = d["universe"]
    assert u["n_slots"] == 512 and u["n_seen"] > 0 and len(u["value"]) == 512 and len(u["age_ms"]) == 512
    first = [v for v in u["value"] if v is not None]
    assert len(first) == u["n_seen"]


def test_decode_long_ws2812_pixels():
    d = Scope.sim("ws2812", sync=False).decode_long(10)
    assert d["pixels"] is not None and d["pixels"]["n_seen"] >= 1
    p = {x["led"]: (x["r"], x["g"], x["b"]) for x in d["pixels"]["leds"]}
    expect = {0: (255, 0, 0), 1: (0, 255, 0), 2: (0, 0, 255), 3: (255, 255, 255)}
    assert all(expect[k] == v for k, v in p.items())


def test_decode_long_with_given_records_and_object():
    sc = Scope.sim("uart", sync=False)
    recs = sc.capture(5, raw=True)
    res = sc.decode_long(recs, as_object=True)
    assert res.protocol == "uart" and len(res.records) == 5
    assert res.to_dict()["n_records"] == 5
    again = sc.decode_long(recs + recs[:2])              # duplicates are dropped
    assert again["duplicates_dropped"] == 2 and again["n_records"] == 5
    assert any("duplicate" in n for n in again["notes"])


def test_decode_long_explicit_options():
    sc = Scope.sim("uart", sync=False)
    d = sc.decode_long(6, protocol="uart", channel=1, uart_mode="frames", idle_chars=2.0)
    assert d["params"]["uart_mode"] == "frames" and d["source"] == "ch1"
    with pytest.raises(ValueError):
        sc.decode_long(2, protocol="modem")
    with pytest.raises(ValueError):
        sc.decode_long(2, protocol="uart", channel="x")


def test_decode_long_nothing_recognised():
    d = Scope.sim("dc").decode_long(3)
    assert d["protocol"] is None and d["telegrams"] == [] and d["coverage"]["records"] == 3


def test_decode_long_history_is_not_supported_by_the_simulator():
    with pytest.raises(TransportError):
        Scope.sim("uart").decode_long(5, history=True)


# history path through a fake 0x75 service (no hardware, no socket)
HDR = "<HIIIIHHHBIBBhHBBBBIIIIBI"


class FakeHistory(SimTransport):
    """SimTransport that also answers the history ops 0 (info), 2 (header) and 3 (samples) from a list of Records."""

    def __init__(self, records, **kw):
        super().__init__("uart", **kw)
        self.stored = records
        self.requests = []

    def history_request(self, payload):
        self.requests.append(bytes(payload))
        op = payload[0]
        if op == 0:
            cnt = len(self.stored)
            return bytes([0]) + struct.pack("<HHIIH", cnt, 512, cnt, cnt, 0) + struct.pack("<BBBBHII", 1, 1, 0, 0, 0, 0, 100)
        pos = struct.unpack_from("<H", payload, 1)[0]
        if not 1 <= pos <= len(self.stored):
            return bytes([1])
        r = self.stored[pos - 1]
        if op == 2:
            t_ms = int(round(r.timestamp_s * 1e3))
            vals = (pos, pos, 100 + pos, t_ms, 0, 0x40, len(self.stored), 0, 0, 0, r.timebase, 0, 0, 0, 1, 0, 0, 0, 0,
                    int(r.period_ns), 2300, 12000, 0, 0)
            return bytes([0]) + struct.pack(HDR, *vals)
        if op == 3:
            ch, off, n = struct.unpack_from("<BHH", payload, 3)
            x = (r.raw1 if ch == 0 else r.raw2)[off:off + n].astype(np.int8)
            return bytes([0]) + struct.pack("<HBHH", pos, ch, off, n) + x.tobytes()
        return bytes([3])


def test_history_header_struct_is_60_bytes():
    assert struct.calcsize(HDR) == 60


def test_decode_long_from_the_history():
    live = Scope.sim("uart", sync=False)
    recs = live.capture(7, raw=True)
    sc = Scope(FakeHistory(recs))
    d = sc.decode_long(5, history=True)                      # the newest 5, oldest first
    assert d["n_records"] == 5 and [r["history_pos"] for r in d["records"]] == [3, 4, 5, 6, 7]
    assert d["protocol"] == "uart" and d["telegrams"]
    # t_ms has 1 ms resolution and the read time (2.3 ms) is subtracted: the gap error says so
    assert all(g["err_ms"] == 2.0 for g in d["gaps"])
    full = sc.decode_long(None, history=True)
    assert full["n_records"] == 7
    # the same decode from the live records agrees on what was seen
    ref = live.decode_long(recs)
    assert [t["text"] for t in ref["telegrams"]] == [t["text"] for t in full["telegrams"]]
    # fetching a record twice and handing both over does not double the telegrams
    twice = sc.decode_long([sc.history_get(3), sc.history_get(3), sc.history_get(4)])
    assert twice["duplicates_dropped"] == 1 and twice["n_records"] == 2


# CLI
def test_cli_decode_long_json(capsys):
    d = run_json(capsys, "--sim", "uart", "decode-long", "--records", "20")
    assert d["protocol"] == "uart" and d["n_records"] == 20 and len(d["gaps"]) == 19
    assert {"telegrams", "coverage", "records", "gaps", "streams", "universe", "pixels", "notes"} <= set(d)
    assert d["coverage"]["seen_pct"] < 100


def test_cli_decode_long_text(capsys):
    rc = cli.main(["--sim", "uart", "decode-long", "--records", "6", "--limit", "5"])
    out = capsys.readouterr().out
    assert rc == 0 and "stitched decode: uart" in out and "coverage:" in out and "unseen gap after record 0" in out


def test_cli_decode_long_options_and_other_sources(capsys):
    d = run_json(capsys, "--sim", "can", "decode-long", "--records", "6", "--protocol", "can", "--channel", "1")
    assert d["protocol"] == "can"
    d = run_json(capsys, "--sim", "dmx", "--sim-opt", "slots=24", "decode-long", "--records", "10", "--dmx-slots", "512")
    assert d["protocol"] == "dmx" and d["universe"]["frame_slots"] == 512
    d = run_json(capsys, "--sim", "ws2812", "decode-long", "--records", "6", "--leds", "4", "--timebase", "11")
    assert d["pixels"]["n_leds"] == 4
    db = TOOLS / "tests" / "data" / "can_db_demo.json"
    d = run_json(capsys, "--sim", "can", "--sim-opt", "id=0x100", "decode-long", "--records", "4", "--can-db", str(db))
    assert any(t["layers"] for t in d["telegrams"])


def test_cli_decode_long_does_not_change_the_default_sync(capsys):
    d = run_json(capsys, "--sim", "uart", "--sim-opt", "sync=True", "decode-long", "--records", "4")
    assert d["n_complete"] == 4
    assert cli.DEFAULTS["sim_opt"] == []                  # the shared default list was not modified


def test_cli_decode_long_errors(capsys):
    assert cli.main(["--sim", "uart", "decode-long", "--protocol", "modem", "--json"]) == 2
    assert "unknown protocol" in json.loads(capsys.readouterr().out)["error"]
    assert cli.main(["--sim", "uart", "decode-long", "--history", "--json"]) == 5      # the simulator has no history
    assert json.loads(capsys.readouterr().out)["type"] == "TransportError"
    with pytest.raises(SystemExit):
        cli.main(["decode-long", "--records", "x"])
