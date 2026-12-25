"""Command line (python3 -m opentrace) on the simulator."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from opentrace import cli

try:
    import analysis  # noqa: F401
    HAVE_ANALYSIS = True
except Exception:
    HAVE_ANALYSIS = False

TOOLS = Path(__file__).resolve().parent.parent


def run(capsys, *args):
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out, out.err


def run_json(capsys, *args):
    rc, out, err = run(capsys, *args, "--json")
    assert rc == 0, err
    return json.loads(out)


def test_capture_json(capsys):
    d = run_json(capsys, "--sim", "sine", "capture")
    r = d["records"][0]
    assert r["n"] == 4064 and len(r["ch1"]) == 4064 and r["trigger_index"] == 2022 and d["info"]["transport"]["transport"] == "sim"


def test_options_before_or_after_command(capsys):
    a = run_json(capsys, "--sim", "square", "--timebase", "13", "capture", "--samples", "none")
    b = run_json(capsys, "capture", "--sim", "square", "--timebase", "13", "--samples", "none")
    assert a["records"][0]["timebase"] == b["records"][0]["timebase"] == 13
    assert "ch1" not in a["records"][0]


def test_capture_samples_modes_and_text(capsys):
    d = run_json(capsys, "--sim", "pwm", "--timebase", "13", "--level", "30", "capture", "-n", "2", "--samples", "edges", "--measure")
    assert len(d["records"]) == 2 and d["records"][0]["ch1_edges"]["edges"] and d["records"][0]["measure"]["ch1"]["freq_hz"]
    rc, out, _ = run(capsys, "--sim", "sine", "--timebase", "13", "capture", "--plot", "--measure")
    assert rc == 0 and "record 0" in out and "#" in out


def test_measure_and_sim_opts(capsys):
    d = run_json(capsys, "--sim", "sine", "--sim-opt", "freq=4e3", "--sim-opt", "amp=40", "--timebase", "13", "measure", "--channel", "1")
    assert d["freq_hz"] == pytest.approx(4e3, rel=0.01) and d["vpp"] == pytest.approx(80, abs=4)
    d = run_json(capsys, "--sim", "sine", "--timebase", "13", "measure")
    assert set(d) == {"ch1", "ch2"}


def test_fft_info_sources_compress(capsys):
    d = run_json(capsys, "--sim", "sine", "--sim-opt", "freq=6e3", "--timebase", "13", "fft")
    assert d["peaks"][0]["freq_hz"] == pytest.approx(6e3, rel=0.01)
    assert run_json(capsys, "--sim", "sine", "info")["samples"] == 4064
    s = run_json(capsys, "sources")
    assert "uart" in s and "baud" in s["uart"]
    rows = run_json(capsys, "--sim", "square", "--timebase", "13", "compress")
    assert rows[0]["mode"] == "lossless"


def test_sweep(capsys):
    d = run_json(capsys, "--sim", "sine", "--timebase", "14", "sweep", "--param", "sim.freq", "--values", "1000,2000", "--metrics", "freq_hz")
    assert [r["freq_hz"] for r in d["rows"]] == pytest.approx([1e3, 2e3], rel=0.02)
    d = run_json(capsys, "--sim", "sine", "--sim-opt", "freq=20e3", "sweep", "--param", "timebase", "--values", "11:13", "--metrics", "freq_hz")
    assert [r["timebase"] for r in d["rows"]] == [11, 12, 13]
    rc, out, _ = run(capsys, "--sim", "sine", "--timebase", "14", "sweep", "--param", "sim.freq", "--values", "1000,2000")
    assert "sim.freq" in out.splitlines()[0]


def test_watch_and_search(capsys):
    d = run_json(capsys, "--sim", "sine", "--timebase", "14", "watch", "--records", "10")
    assert d["records"] == 10 and d["baseline"]["freq_hz"] == pytest.approx(1e3, rel=0.02)
    d = run_json(capsys, "--sim", "pwm", "--sim-opt", "glitch_every_ns=3e6", "--sim-opt", "glitch_phase_ns=1.07e6",
                 "--sim-opt", "glitch_width_ns=500", "--sim-opt", "glitch_amp=-40", "--timebase", "12", "--level", "30",
                 "search", "--condition", "glitch", "--max-records", "80")
    assert d["hits"] and d["hits"][0]["reason"]["glitches"]


def test_record_files(capsys, tmp_path):
    for name in ("x.npz", "x.jsonl"):
        d = run_json(capsys, "--sim", "sine", "--timebase", "13", "record", "--file", str(tmp_path / name), "-n", "3")
        assert d["records"] == 3 and (tmp_path / name).stat().st_size > 1000
    first = json.loads((tmp_path / "x.jsonl").read_text().splitlines()[0])
    assert first["opentrace"] == 1 and first["records"] == 3


@pytest.mark.skipif(not HAVE_ANALYSIS, reason="tools/analysis not available")
def test_decode_and_insights(capsys):
    d = run_json(capsys, "--sim", "uart", "--timebase", "15", "--slope", "fall", "--level", "30", "decode")
    assert d[0]["protocol"] == "UART" and "Hello" in d[0]["text"]
    d = run_json(capsys, "--sim", "can", "--timebase", "12", "--slope", "fall", "--level", "30", "decode", "--protocol", "can")
    assert d[0]["protocol"] == "CAN"
    d = run_json(capsys, "--sim", "uart", "--timebase", "auto", "--slope", "fall", "--level", "auto", "decode")
    assert "Hello" in d[0]["text"]
    d = run_json(capsys, "--sim", "sine", "--timebase", "14", "insights")
    assert d and "title" in d[0]


def test_errors_and_exit_codes(capsys):
    rc, out, err = run(capsys, "info")
    assert rc == 2 and "choose a source" in err
    rc, out, err = run(capsys, "--sim", "nosuch", "info", "--json")
    assert rc == 2 and "unknown simulator source" in json.loads(out)["error"]
    rc, out, err = run(capsys, "--sim", "sine", "--timebase", "99", "capture", "--json")
    assert rc == 2
    rc, out, err = run(capsys, "--sim", "sine", "--level", "100", "--mode", "normal", "capture", "--json")
    assert rc == 3 and json.loads(out)["type"] == "AcquisitionTimeout"


def test_device_flag_does_not_touch_hardware(capsys, monkeypatch):
    """--device info reads the settings of the scope (STATUS) and nothing else; with no reachable scope it still answers and says so."""
    try:
        import hantek
    except Exception:
        hantek = None
    if hantek is not None:
        def none_there(*a, **k):
            raise IOError("no scope")
        monkeypatch.setattr(hantek, "HantekDSO", none_there)
    d = run_json(capsys, "--device", "info")
    assert d["transport"] == {"transport": "device", "connected": False}
    assert d["settings"]["read_from"] == "this script" and d["settings"]["warnings"]


def test_module_entry_point():
    p = subprocess.run([sys.executable, "-m", "opentrace", "--sim", "sine", "capture", "--json", "--samples", "none"],
                       cwd=TOOLS, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and json.loads(p.stdout)["records"][0]["n"] == 4064


def test_screenshot_command_writes_a_png(capsys, tmp_path):
    f = tmp_path / "s.png"
    d = run_json(capsys, "--sim", "sine", "screenshot", str(f))
    assert d["file"] == str(f) and d["width"] == 800 and d["simulated"]
    assert f.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
