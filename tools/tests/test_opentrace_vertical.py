"""Vertical front end of opentrace (Scope.vertical_state / set_vertical / snapshot / restore / autorange) on the simulator front end.
The rules of the simulator are those of analog.c (the same rules are run against the host build of otd in test_opentrace_vertical_host.py)."""
import numpy as np
import pytest

from opentrace import Scope
from opentrace.scope import AcquisitionTimeout
from opentrace.vertical import VerticalError, VerticalValueError, range_for, shown_vdiv_values


def live(source="sine", **kw):
    return Scope.sim(source, frontend="live", **kw)


def kind_of(fn, *a, **kw):
    with pytest.raises(VerticalError) as e:
        fn(*a, **kw)
    return e.value


# state (read only)
def test_state_is_read_only_and_complete():
    sc = live()
    s = sc.vertical_state()
    c = s["channels"]["ch1"]
    assert c["range_index"] == 5 and c["probe"] == 10 and c["vdiv_v"] == pytest.approx(1.0) and c["input_vdiv_v"] == pytest.approx(0.1)
    assert c["coupling"] == "dc" and c["bw_limit"] is False and c["position_counts"] == 0 and c["enabled"] is True and c["invert"] is False
    assert s["relay"] == {"changes_in_window": 0, "limit": 40, "remaining": 40, "window_s": 600, "wait_s": 0}
    assert s["gate"]["writable"] is True and s["gate"]["live"] is True
    assert sc.transport.fe.writes == 0 and sc.vertical_changes == 0


def test_default_simulator_has_a_closed_gate_and_keeps_the_software_factor():
    sc = Scope.sim("sine")
    s = sc.vertical_state()
    assert s["gate"]["writable"] is False and "-K" in s["gate"]["reason"] and s["range_known"] is False
    assert sc.vdiv == (1.0, 1.0)
    rec = sc.grab()
    assert rec.vdiv == (1.0, 1.0) and rec.vdiv_source == "software"
    e = kind_of(sc.set_vertical, 1, vdiv=0.5)
    assert e.kind == "gate_closed" and "-K" in str(e)
    assert sc.vertical_state()["channels"]["ch1"]["range_index"] == 5


def test_frontend_off_means_old_firmware():
    sc = Scope.sim("sine", frontend="off")
    assert kind_of(sc.vertical_state).kind == "unavailable"
    rec = sc.grab()
    assert rec.vdiv == (1.0, 1.0) and "probe factor unknown, assuming 1x" in sc.vdiv_info()["note"]


# set_vertical
def test_set_range_scales_signal_and_volts():
    sc = live()
    sc.transport.set_source(amp=20)
    sc.configure(timebase=14)
    a = sc.grab()
    st = sc.set_vertical(1, vdiv=0.5)
    assert st["change"] == {"param": "range", "channel": 1, "changed": True, "from": 5, "to": 4, "relay_changes": 0, "firmware_calls": 1}
    assert st["channels"]["ch1"]["vdiv_v"] == pytest.approx(0.5) and st["channels"]["ch2"]["range_index"] == 5
    assert sc.vdiv == (pytest.approx(0.5), pytest.approx(1.0)) and sc.vdiv_source == "device"
    b = sc.grab()
    assert b.vdiv[0] == pytest.approx(0.5) and b.vdiv_source == "device" and b.probe == (10.0, 10.0)
    ratio = np.ptp(b.ch1.astype(float)) / np.ptp(a.ch1.astype(float))
    assert ratio == pytest.approx(2.0, rel=0.1)                                 # 100 mV -> 50 mV per division at the input: 2 x the counts
    m = sc.measure(b, 1)
    assert m["vpp_v"] == pytest.approx(m["vpp"] * 0.5 / 25)


def test_walks_range_by_range_and_counts_the_divider_relay_once():
    sc = live()
    st = sc.set_vertical(1, vdiv=10.0)                                          # range 5 -> 8 with a 10x probe: 200 mV, 500 mV, 1 V per division at the input
    assert st["channels"]["ch1"]["range_index"] == 8 and st["change"]["firmware_calls"] == 3
    assert st["change"]["relay_changes"] == 1 and st["relay"]["remaining"] == 39
    st = sc.set_vertical(1, vdiv=1.0)
    assert st["change"]["relay_changes"] == 1 and st["relay"]["remaining"] == 38


def test_one_change_per_call_and_value_checks():
    sc = live()
    assert isinstance(kind_of(sc.set_vertical, 1, vdiv=0.5, coupling="ac"), VerticalValueError)
    assert isinstance(kind_of(sc.set_vertical, 1), VerticalValueError)
    e = kind_of(sc.set_vertical, 1, vdiv=0.3)
    assert e.kind == "value_not_allowed" and e.allowed == shown_vdiv_values(10) and "0.5" in e.hint
    assert kind_of(sc.set_vertical, 3, vdiv=1.0).kind == "value_not_allowed"
    assert kind_of(sc.set_vertical, 1, coupling="xx").kind == "value_not_allowed"
    assert kind_of(sc.set_vertical, 1, position=5).kind == "value_not_allowed"
    assert kind_of(sc.set_vertical, 1, probe=5).kind == "value_not_allowed"
    assert kind_of(sc.set_vertical, 1, bw_limit="yes").kind == "value_not_allowed"
    assert sc.transport.fe.writes == 0 and sc.vertical_changes == 0
    assert range_for(0.5, 10) == 4 and range_for(0.05, 1) == 4


def test_sensitive_ranges_need_allow():
    sc = live()
    e = kind_of(sc.set_vertical, 1, vdiv=0.02)                                 # 2 mV/div at the input with a 10x probe
    assert e.kind == "sensitive_range" and sc.vertical_state()["channels"]["ch1"]["range_index"] == 5
    st = sc.set_vertical(1, vdiv=0.02, allow_sensitive=True)
    assert st["channels"]["ch1"]["range_index"] == 0


def test_coupling_goes_through_ac_and_costs_two_relay_changes():
    sc = live()
    st = sc.set_vertical(2, coupling="gnd")
    assert st["channels"]["ch2"]["coupling"] == "gnd" and st["change"]["relay_changes"] == 2 and st["relay"]["remaining"] == 38
    assert sc.grab().ch2.std() < 3                                             # grounded input: only noise
    st = sc.set_vertical(2, coupling="ac")
    assert st["change"]["relay_changes"] == 1
    assert sc.set_vertical(2, coupling="ac")["change"]["changed"] is False     # nothing to do: no write, no relay
    assert sc.vertical_state()["relay"]["remaining"] == 37


def test_bandwidth_position_enabled_probe_invert():
    sc = live("sine")
    assert sc.set_vertical(1, bw_limit=True)["channels"]["ch1"]["bw_limit"] is True
    st = sc.set_vertical(1, position=-2)
    assert st["channels"]["ch1"]["position_counts"] == -50 and st["channels"]["ch1"]["position_div"] == -2
    assert sc.set_vertical(1, position_counts=25)["channels"]["ch1"]["position_counts"] == 25
    st = sc.set_vertical(2, enabled=False)
    assert st["channels"]["ch2"]["enabled"] is False and st["menu_page"] == -1 and st["channels"]["ch1"]["enabled"] is True
    st = sc.set_vertical(1, probe=100)
    assert st["channels"]["ch1"]["probe"] == 100 and st["channels"]["ch1"]["vdiv_v"] == pytest.approx(10.0) and st["menu_page"] == -1
    assert sc.vdiv[0] == pytest.approx(10.0)
    assert sc.set_vertical(1, probe=1)["channels"]["ch1"]["vdiv_v"] == pytest.approx(0.1)
    assert sc.set_vertical(1, invert=True)["channels"]["ch1"]["invert"] is True
    assert sc.vertical_state()["relay"]["remaining"] == 39                       # only the bandwidth limit used a relay


def test_position_moves_the_trace():
    sc = live("dc")
    sc.configure(timebase=14)
    base = sc.grab().ch1.mean()
    sc.set_vertical(1, position=2)
    assert sc.grab().ch1.mean() == pytest.approx(base + 50, abs=2)


# limits and error cases
def test_relay_limit_refuses_cleanly_and_recovers_with_the_window():
    sc = live()
    for i in range(40):
        sc.set_vertical(1, bw_limit=bool(i % 2 == 0))
    s = sc.vertical_state()
    assert s["relay"]["remaining"] == 0 and s["relay"]["wait_s"] > 0
    e = kind_of(sc.set_vertical, 1, bw_limit=True)
    assert e.kind == "relay_limit" and "next relay change" in str(e)
    assert sc.vertical_state()["channels"]["ch1"]["bw_limit"] is False         # unchanged
    assert sc.set_vertical(1, position=1)["change"]["changed"]                  # settings without a relay still work
    sc.transport.sleep(601)                                                    # the window slides (simulated time)
    assert sc.vertical_state()["relay"]["remaining"] == 40
    assert sc.set_vertical(1, bw_limit=True)["change"]["changed"]


def test_a_change_that_needs_more_relays_than_left_changes_nothing():
    sc = live()
    for i in range(39):
        sc.set_vertical(1, bw_limit=bool(i % 2 == 0))
    assert sc.vertical_state()["relay"]["remaining"] == 1
    e = kind_of(sc.set_vertical, 2, coupling="gnd")                            # needs 2
    assert e.kind == "relay_limit" and sc.vertical_state()["channels"]["ch2"]["coupling"] == "dc"     # not stopped half way at AC
    e = kind_of(sc.set_vertical, 2, coupling="ac", max_relay_changes=0)
    assert isinstance(e, VerticalValueError)


def test_max_relay_changes_parameter():
    sc = live()
    assert kind_of(sc.set_vertical, 1, coupling="gnd", max_relay_changes=1).kind == "value_not_allowed"
    assert sc.set_vertical(1, coupling="gnd", max_relay_changes=2)["change"]["changed"]


def test_locked_front_end_and_closed_gate():
    sc = live()
    sc.transport.fe.fault = True
    e = kind_of(sc.set_vertical, 1, vdiv=0.5)
    assert e.kind == "channel_locked" and "restart" in str(e)
    sc2 = Scope.sim("sine")                                                    # default boot: the gate stays closed
    assert kind_of(sc2.set_vertical, 1, vdiv=0.5).kind == "gate_closed"
    assert sc2.transport.fe.writes == 0


def test_library_never_opens_the_gate():
    sc = Scope.sim("sine")
    for f in (lambda: sc.set_vertical(1, vdiv=0.5), lambda: sc.set_vertical(1, enabled=False), lambda: sc.autorange(1), lambda: sc.restore_vertical(sc.vertical_snapshot())):
        try:
            f()
        except VerticalError:
            pass
    fe = sc.transport.fe
    assert fe.armed is False and fe.live is False and fe.writes == 0
    assert not [n for n in dir(Scope) if "gate" in n or n.startswith("arm_") and n != "arm_event_trigger" or "cold" in n]      # arm_event_trigger is the software trigger, not the analog stage


def test_menu_open_refuses_the_software_settings():
    sc = live()
    sc.transport.fe.menu_page = 3
    assert kind_of(sc.set_vertical, 1, enabled=False).kind == "menu_busy"


def test_session_limit_counts_changes_but_not_restore():
    sc = live()
    sc.vertical_change_limit = 2
    snap = sc.vertical_snapshot()
    sc.set_vertical(1, vdiv=0.5)
    sc.set_vertical(1, position=1)
    e = kind_of(sc.set_vertical, 1, position=2)
    assert e.kind == "session_limit" and sc.vertical_changes == 2
    assert sc.restore_vertical(snap)["changed"] is True
    assert sc.vertical_state()["channels"]["ch1"]["range_index"] == 5


# snapshot, restore, scope
def test_snapshot_and_restore():
    sc = live()
    snap = sc.vertical_snapshot()
    sc.set_vertical(1, vdiv=2.0)
    sc.set_vertical(1, coupling="ac")
    sc.set_vertical(2, bw_limit=True)
    sc.set_vertical(2, position=-1)
    sc.set_vertical(2, enabled=False)
    sc.set_vertical(1, probe=1)
    res = sc.restore_vertical(snap)
    assert len(res["restored"]) == 6
    assert sc.vertical_snapshot()["channels"] == snap["channels"]
    assert sc.vdiv == (pytest.approx(1.0), pytest.approx(1.0))
    assert sc.restore_vertical(snap)["changed"] is False
    assert kind_of(sc.restore_vertical, {"x": 1}).kind == "value_not_allowed"


def test_restore_checks_the_whole_quota_first():
    sc = live()
    snap = sc.vertical_snapshot()
    sc.set_vertical(1, coupling="gnd")
    sc.set_vertical(2, coupling="gnd")                                          # 4 relay changes used
    for i in range(35):
        sc.set_vertical(1, bw_limit=bool(i % 2 == 0))                           # 39 used, the last bw state is True
    sc.set_vertical(1, bw_limit=False) if sc.vertical_state()["channels"]["ch1"]["bw_limit"] else None
    rem = sc.vertical_state()["relay"]["remaining"]
    assert rem <= 1
    e = kind_of(sc.restore_vertical, snap)                                      # needs 4 relay changes
    assert e.kind == "relay_limit"
    st = sc.vertical_state()["channels"]
    assert st["ch1"]["coupling"] == "gnd" and st["ch2"]["coupling"] == "gnd"      # nothing was started


def test_vertical_scope_restores_also_after_an_exception():
    sc = live()
    with sc.vertical_scope():
        sc.set_vertical(1, vdiv=0.2)
        sc.set_vertical(2, coupling="ac")
    assert sc.vertical_state()["channels"]["ch1"]["range_index"] == 5 and sc.vertical_state()["channels"]["ch2"]["coupling"] == "dc"
    with pytest.raises(RuntimeError):
        with sc.vertical_scope():
            sc.set_vertical(1, vdiv=2.0)
            raise RuntimeError("boom")
    assert sc.vertical_state()["channels"]["ch1"]["range_index"] == 5
    assert sc.vertical_restore_error is None


def test_vertical_scope_reports_a_failed_restore():
    sc = live()
    with pytest.raises(VerticalError):
        with sc.vertical_scope():
            sc.set_vertical(1, coupling="gnd")
            sc.transport.fe.relay_t = [sc.transport.fe._now()] * 40            # the quota is gone: DC cannot be restored
    assert sc.vertical_restore_error is not None
    with pytest.warns(RuntimeWarning):
        with pytest.raises(RuntimeError):
            with sc.vertical_scope():
                sc.set_vertical(1, position=1)
                sc.transport.fe.fault = True
                raise RuntimeError("x")


# autorange
def sine_scope(amp, **opts):
    sc = Scope.sim("sine", frontend="live", seed=3, **opts)
    sc.transport.set_source(amp=amp)
    sc.configure(timebase=13, trigger={"level": 0})
    return sc


def fill(sc, ch=1):
    r = sc.grab()
    x = r.channel(ch).astype(float)
    return (np.percentile(x, 99.8) - np.percentile(x, 0.2)) / 200, int(np.sum(np.abs(r.raw1 if ch == 1 else r.raw2) >= 127))


def test_autorange_small_signal_converges_with_allow_sensitive():
    sc = sine_scope(6)                                                          # 12 counts peak to peak at the default range
    res = sc.autorange(1, allow_sensitive=True)
    assert res["status"] == "converged" and res["range_index"] == 2
    f, clip = fill(sc)
    assert 0.55 <= f <= 0.85 and clip == 0
    assert res["changes"] <= 4 and res["steps"][0]["action"] == "measure" and res["state"]["channels"]["ch1"]["range_index"] == 2


def test_autorange_small_signal_stops_at_the_sensitive_limit_without_allow():
    sc = sine_scope(6)
    res = sc.autorange(1)
    assert res["status"] == "best_available" and res["range_index"] == 3 and sc.vertical_state()["channels"]["ch1"]["range_index"] == 3


def test_autorange_large_signal():
    sc = sine_scope(100)                                                        # 200 counts peak to peak: too big for the grid
    res = sc.autorange(1)
    assert res["status"] in ("converged", "best_available") and res["range_index"] == 6
    f, clip = fill(sc)
    assert f <= 0.8 and clip == 0 and res["changes"] == 1


def test_autorange_overdriven_signal():
    sc = sine_scope(600)                                                        # clipped at the start: amplitude 600 counts
    res = sc.autorange(1)
    assert res["status"] == "converged" and res["changes"] <= 3
    assert res["steps"][0]["clipped"] is True
    f, clip = fill(sc)
    assert 0.55 <= f <= 0.85 and clip == 0


def test_autorange_limits_the_number_of_changes():
    sc = sine_scope(6000)
    res = sc.autorange(1, max_changes=1)
    assert res["status"] == "max_changes" and res["changes"] == 1 and sc.vertical_changes == 1
    sc2 = sine_scope(6000)
    res = sc2.autorange(1, max_changes=0)
    assert res["changes"] == 0 and res["status"] == "max_changes"


def test_autorange_no_signal_gives_up_after_two_steps():
    sc = Scope.sim("dc", frontend="live", seed=3)
    sc.transport.set_source(level=0)
    sc.configure(timebase=13, trigger={"level": 0})
    res = sc.autorange(1)
    assert res["status"] == "no_signal" and res["changes"] <= 2


def test_autorange_stops_cleanly_at_the_relay_limit():
    sc = sine_scope(2000)                                                       # needs the divider (range >= 7)
    fe = sc.transport.fe
    fe.relay_t = [fe._now()] * 40
    res = sc.autorange(1)
    assert res["status"] == "relay_limit" and res["changes"] <= 2
    assert any(s.get("refused") and s["kind"] == "relay_limit" for s in res["steps"])
    assert res["state"]["channels"]["ch1"]["range_index"] < 7                   # the state is a valid one: nothing half done


def test_autorange_with_a_closed_gate_is_refused_without_a_write():
    sc = Scope.sim("sine")
    res = sc.autorange(1)
    assert res["status"] == "refused" and res["changes"] == 0 and sc.transport.fe.writes == 0


def test_autorange_uses_the_last_record_when_it_is_current():
    sc = sine_scope(25)                                                         # 50 counts peak to peak
    sc.grab()
    n = sc.stats["records"]
    res = sc.autorange(1, max_changes=0)
    assert res["steps"][0]["source"] == "last record" and sc.stats["records"] == n
    sc.set_vertical(1, vdiv=2.0)                                                # the last record is stale now
    res = sc.autorange(1, max_changes=0)
    assert res["steps"][0]["source"].endswith("new records")


def test_autorange_no_record_is_reported():
    sc = Scope.sim("sine", frontend="live", seed=3)
    sc.configure(timebase=13, trigger={"mode": "normal", "level": 100})         # never triggers
    sc.transport.set_source("dc")
    res = sc.autorange(1)
    assert res["status"] == "no_record"


# volts from the device
def test_volts_follow_the_real_range_and_probe():
    sc = Scope.sim("sine", frontend="live", vdiv=(7.0, 7.0))                    # a user value is only a fallback
    sc.configure(timebase=13)
    rec = sc.grab()
    assert rec.vdiv == (pytest.approx(1.0), pytest.approx(1.0)) and sc.vdiv_info()["source"] == "device"
    sc.set_vertical(1, probe=100)
    rec = sc.grab()
    m = sc.measure(rec, 1)
    assert rec.vdiv[0] == pytest.approx(10.0) and rec.probe == (100.0, 10.0)
    assert m["vpp_v"] == pytest.approx(m["vpp"] * 10.0 / 25)
    assert rec.to_dict("none")["probe"] == [100.0, 10.0] and rec.to_dict("none")["vdiv_v"][0] == pytest.approx(10.0)


def test_unverified_range_uses_the_software_value_and_says_so():
    sc = Scope.sim("sine", vdiv=(2.0, 2.0))                                     # closed gate: the range is the firmware's assumption
    sc.configure(timebase=13)
    rec = sc.grab()
    assert rec.vdiv == (2.0, 2.0) and rec.vdiv_source == "software"
    info = sc.vdiv_info()
    assert info["source"] == "software" and "not readable" in info["note"] and info["probe"] == [10.0, 10.0]
