"""CLI: python3 -m opentrace vertical / autorange (simulator front end; every call starts a fresh simulator, so restore is checked with a snapshot file)."""
import json

from opentrace import cli


def run(capsys, *args):
    rc = cli.main(list(args))
    o = capsys.readouterr()
    return rc, o.out, o.err


LIVE = ("--sim", "sine", "--sim-opt", "frontend=live")


def test_state_text_and_json(capsys):
    rc, out, _ = run(capsys, *LIVE, "vertical", "--state")
    assert rc == 0 and "CH1: 1 V/div (range 100 mV at the input x probe 10x), DC, BW full, position +0 div, on" in out
    assert "relay quota: 40 of 40" in out and "gate: writable" in out
    rc, out, _ = run(capsys, *LIVE, "vertical", "--state", "--json")
    d = json.loads(out)
    assert rc == 0 and d["channels"]["ch2"]["range_index"] == 5 and d["relay"]["remaining"] == 40 and d["volts"]["source"] == "device"


def test_set_applies_one_setting_after_the_other(capsys, tmp_path):
    snap = tmp_path / "snap.json"
    rc, out, err = run(capsys, *LIVE, "vertical", "--set", "ch=1", "vdiv=0.5", "coupling=ac", "bw=on", "position=-2", "enabled=true", "--snapshot-file", str(snap), "--json")
    assert rc == 0, err
    d = json.loads(out)
    c = d["channels"]["ch1"]
    assert c["vdiv_v"] == 0.5 and c["coupling"] == "ac" and c["bw_limit"] is True and c["position_counts"] == -50 and c["enabled"] is True
    assert [x["param"] for x in d["changes"]] == ["range", "coupling", "bw_limit", "position", "enabled"] and d["relay"]["remaining"] == 38
    s = json.loads(snap.read_text())                                           # the state from before: default range
    assert s["channels"]["ch1"]["range_index"] == 5 and s["channels"]["ch1"]["coupling"] == "dc"


def test_restore_from_the_snapshot_file(capsys, tmp_path):
    snap = tmp_path / "snap.json"
    run(capsys, *LIVE, "vertical", "--set", "ch=2", "vdiv=2", "--snapshot-file", str(snap))
    rc, out, _ = run(capsys, *LIVE, "vertical", "--restore", "--snapshot-file", str(snap))      # a fresh simulator is at range 5: it is brought to the saved range 5
    assert rc == 0 and "nothing to restore" in out
    snap.write_text(json.dumps({"version": 1, "channels": {"ch1": {"range_index": 7, "probe": 10, "coupling": "ac", "bw_limit": True, "position_counts": 25, "enabled": False,
                                                                   "invert": False, "vdiv_v": 5.0},
                                "ch2": {"range_index": 5, "probe": 10, "coupling": "dc", "bw_limit": False, "position_counts": 0, "enabled": True, "invert": False, "vdiv_v": 1.0}}}))
    rc, out, err = run(capsys, *LIVE, "vertical", "--restore", "--snapshot-file", str(snap), "--json")
    d = json.loads(out)
    assert rc == 0, err
    assert d["state"]["channels"]["ch1"]["range_index"] == 7 and d["state"]["channels"]["ch1"]["coupling"] == "ac" and d["state"]["channels"]["ch1"]["enabled"] is False
    rc, out, err = run(capsys, *LIVE, "vertical", "--restore", "--snapshot-file", str(tmp_path / "missing.json"))
    assert rc == 2 and "cannot read the snapshot" in err


def test_refusals_have_their_own_exit_code(capsys, tmp_path):
    snap = str(tmp_path / "s.json")
    rc, out, err = run(capsys, "--sim", "sine", "vertical", "--set", "ch=1", "vdiv=0.5", "--snapshot-file", snap)       # closed gate
    assert rc == 6 and "gate closed" in err
    rc, out, err = run(capsys, "--sim", "sine", "vertical", "--set", "ch=1", "vdiv=0.5", "--snapshot-file", snap, "--json")
    d = json.loads(out)
    assert rc == 6 and d["kind"] == "gate_closed" and d["type"] == "VerticalError"
    rc, out, err = run(capsys, *LIVE, "vertical", "--set", "ch=1", "vdiv=0.3", "--snapshot-file", snap)
    assert rc == 2 and "1-2-5" in err or "0.3" in err
    rc, _, err = run(capsys, *LIVE, "vertical", "--set", "ch=3", "vdiv=1", "--snapshot-file", snap)
    assert rc == 2
    rc, _, err = run(capsys, *LIVE, "vertical", "--set", "ch=1", "foo=1", "--snapshot-file", snap)
    assert rc == 2 and "unknown setting" in err
    rc, _, err = run(capsys, *LIVE, "vertical", "--set", "ch=1", "vdiv=0.02", "--snapshot-file", snap)
    assert rc == 6 and "allow_sensitive" in err
    rc, _, err = run(capsys, *LIVE, "vertical", "--set", "ch=1", "vdiv=0.02", "--allow-sensitive", "--snapshot-file", snap)
    assert rc == 0


def test_autorange_command(capsys):
    rc, out, err = run(capsys, "--sim", "sine", "--sim-opt", "frontend=live", "--sim-opt", "amp=100", "--timebase", "13", "autorange", "--channel", "1")
    assert rc == 0, err
    assert "measure @" in out and "set range ->" in out and "relay quota" not in out and "change(s)" in out
    rc, out, err = run(capsys, "--sim", "sine", "--sim-opt", "frontend=live", "--sim-opt", "amp=100", "--timebase", "13", "autorange", "--channel", "2", "--max-changes", "1", "--json")
    d = json.loads(out)
    assert rc == 0 and d["channel"] == 2 and d["status"] in ("max_changes", "converged", "best_available", "no_signal") and d["changes"] <= 1
    rc, out, _ = run(capsys, "--sim", "sine", "--timebase", "13", "autorange", "--json")                               # closed gate: refused as a result, nothing changed
    assert rc == 0 and json.loads(out)["status"] == "refused"
    rc, _, err = run(capsys, *LIVE, "autorange", "--fill", "80:60")
    assert rc == 2


def test_vdiv_option_is_only_a_fallback(capsys):
    rc, out, _ = run(capsys, "--sim", "sine", "--vdiv", "2", "--timebase", "13", "capture", "--json", "--samples", "none")
    assert json.loads(out)["records"][0]["vdiv"] == [2.0, 2.0]
    rc, out, _ = run(capsys, *LIVE, "--vdiv", "2", "--timebase", "13", "capture", "--json", "--samples", "none")
    r = json.loads(out)["records"][0]
    assert r["vdiv"][0] == 1.0 and r["vdiv_source"] == "device" and r["probe"] == [10.0, 10.0]
