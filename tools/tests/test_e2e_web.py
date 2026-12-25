"""End-to-end, web workbench (Experimental): the built-in simulator feeds a known waveform; headless Chrome renders the workbench; the page script (web/tests/e2e_probe.js)
measures the scope canvas from its pixels and reads the measurement cards, and the truth is computed from the waveform functions of the source itself.
Needs node and google-chrome; skipped without them."""
import json
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
pytestmark = pytest.mark.skipif(not (shutil.which("node") and shutil.which("google-chrome")), reason="needs node and google-chrome")


@pytest.fixture(scope="module")
def server():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    p = subprocess.Popen(["python3", "-m", "http.server", str(port), "--bind", "127.0.0.1"], cwd=ROOT / "web", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.8)
    yield port
    p.kill()


def probe(port, source):
    url = f"http://127.0.0.1:{port}/?sim=1&interval=100&drift=0&pick={source}"
    r = subprocess.run(["node", str(ROOT / "web/tests/cdpeval.mjs"), url, "6", str(ROOT / "web/tests/e2e_probe.js")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


def cardval(j, ch, kind):
    c = next(c for c in j["cards"] if c["ch"] == str(ch) and c["kind"] == kind)
    u = c["unit"]
    scale = {"m": 1e-3, "µ": 1e-6, "k": 1e3, "M": 1e6}.get(u[0], 1.0) if len(u) > 1 and u[1:] in ("V", "Hz", "s") else 1.0
    return c["num"] * scale


@pytest.mark.parametrize("source", ["sine", "square"])
def test_cards_canvas_and_truth_agree(server, source):
    j = probe(server, source)
    for ch in (0, 1):
        t, m, vdiv = j["truth"][ch], j["meas"][ch], j["vdiv"][ch]
        pp_canvas = m["pp_div"] * vdiv
        assert pp_canvas == pytest.approx(t["pp"], abs=0.08 * t["pp"] + 0.12), (source, ch, pp_canvas, t["pp"])      # the trace: its height in divisions x V/div (noise of 0.7 counts rides on it)
        pp_card = cardval(j, ch, "vpp")
        assert pp_card == pytest.approx(t["pp"], abs=0.08 * t["pp"] + 0.12), (source, ch, pp_card, t["pp"])           # the card
        assert pp_card == pytest.approx(pp_canvas, abs=0.12 * vdiv + 0.1), (source, ch, pp_card, pp_canvas)           # and the card says what the picture shows
        f_canvas = 1.0 / (m["period_px"] * j["tdiv"] * 10 / j["W"]) if m["period_px"] else None
        f_truth = j["nominal"]["freq"][ch]
        assert f_canvas is not None and f_canvas == pytest.approx(f_truth, rel=0.01), (source, ch, f_canvas)
        assert cardval(j, ch, "freq") == pytest.approx(f_truth, rel=0.003), (source, ch)
    # RMS and mean of CH1 (cards CH1: frequency, pk-pk, rms, mean)
    assert cardval(j, 0, "rms") == pytest.approx(j["truth"][0]["rms"], rel=0.03, abs=0.05), source
    assert abs(cardval(j, 0, "mean") - j["truth"][0]["mean"]) < 0.06, source


def bus_text(port, source):
    url = f"http://127.0.0.1:{port}/?sim=1&interval=100&drift=0&add=busdec&pick={source}"
    r = subprocess.run(["node", str(ROOT / "web/tests/cdpeval.mjs"), url, "5", str(ROOT / "web/tests/e2e_bus_probe.js")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    return " ".join(json.loads(r.stdout))


@pytest.mark.parametrize("source,must", [
    # truth: web/js/simsources.js (UART: the text "OpenTrace" at 9600 baud; I2C: sensor 0x48, write pointer 0, read 0x19 0x80 with a NAK; CAN: id 0x123, data DE AD BE EF at 500 kbit/s)
    ("uart", ["UART", "9.6 kBd", "OpenTrace", "ERRORS | 0"]),
    ("i2c", ["I2C", "100 kHz", "WRITE", "READ", "0x48", "ERRORS | 0"]),
    ("can", ["CAN", "500 kbit/s", "0x123", "DEADBEEF", "ERRORS | 0", "CRC ok"]),
])
def test_bus_decoder_reports_the_known_payload(server, source, must):
    t = bus_text(server, source)
    missing = [m for m in must if m not in t]
    assert not missing, (source, missing, t[:600])
