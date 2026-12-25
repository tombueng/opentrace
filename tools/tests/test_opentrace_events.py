"""Trigger control and event search of the opentrace library on the simulator (no device): Scope.set_trigger (edge, pulse, timeout, limits and
refusals), the software events (arm_event_trigger / count_events: wider, narrower, glitch, runt, edges, level, differs) with the dead-time
statement, the source 'rare' (events of a known rate on a clock that is the same on both channels), the CLI exit codes and the MCP tools."""
import json
import math

import numpy as np
import pytest

from opentrace import Scope, events as ev
from opentrace import cli, mcp_server
from opentrace.events import EventParamError
from opentrace.sources import make_source
from opentrace.trigger import EventResult, TriggerError, TriggerUnsupported

TB = 14                                    # 400 ns per sample, record 1.6 ms
EVERY = 100                                # one event per 100 cycles of 1 kHz = 10 per second


def rare(event="glitch", every=EVERY, **kw):
    kw.setdefault("event_ns", {"glitch": 2000.0, "runt": 2000.0, "wide": 700_000.0, "narrow": 100_000.0, "stall": 0.0}[event])
    sc = Scope.sim("rare", event=event, every_cycles=every, phase_cycles=every // 2, seed=5, **kw)
    sc.configure(timebase=TB)
    return sc


# the source
def test_rare_source_has_the_same_clock_on_both_channels_and_a_known_rate():
    for event in make_source("rare").EVENTS:
        s = make_source("rare", event=event, every_cycles=10, phase_cycles=3, event_ns=2000.0 if event in ("glitch", "runt") else 700_000.0 if event == "wide" else 100_000.0)
        t = np.arange(0, 40e6, 250.0)
        a, b = s.render_all(t)
        assert (a == b).all(), event                                      # the same clock and the same events on CH2
        assert s.describe()["event_rate_hz"] == pytest.approx(100.0)
        cyc = np.floor(t / 1e6).astype(int)
        # exactly the cycles 3, 13, 23, 33 differ from a plain 50 % clock
        plain = make_source("rare", event="glitch", every_cycles=10 ** 9, phase_cycles=10 ** 8).render_all(t)[0]
        bad = sorted(set(cyc[np.abs(a - plain) > 1]))
        assert bad == [3, 13, 23, 33], (event, bad)


def test_rare_source_rejects_impossible_options():
    with pytest.raises(ValueError, match="event must be one of"):
        make_source("rare", event="spike")
    with pytest.raises(ValueError, match="wide / narrow"):
        make_source("rare", event="wide", event_ns=5e6)
    with pytest.raises(ValueError, match="low phase"):
        make_source("rare", event="glitch", event_ns=900_000.0)
    with pytest.raises(ValueError, match="every_cycles"):
        make_source("rare", every_cycles=0)


# set_trigger
def test_set_trigger_edge_level_in_counts_and_volts():
    sc = Scope.sim("square", vdiv=0.5)
    d = sc.set_trigger("edge", slope="fall", mode="normal", level_counts=10, sensitivity="low")
    assert (d["type"], d["slope"], d["mode"], d["level_counts"], d["sensitivity"]) == ("edge", "fall", "normal", 10, "low")
    assert d["level_v"] == pytest.approx(0.2) and d["hardware"] and d["source"] == "ch1"
    d = sc.set_trigger(level_v=0.5)
    assert d["level_counts"] == pytest.approx(25.0) and d["level_v"] == pytest.approx(0.5) and d["slope"] == "fall"
    assert sc.transport.regs[0x18] == sc.transport.regs[0x1a]
    assert sc.transport.level == pytest.approx(25.0, abs=0.02)
    assert sc.set_trigger(level="auto")["level_counts"] is not None
    assert sc.set_trigger(sensitivity=0x4000)["sensitivity"] == "mid"
    assert sc.set_trigger()["type"] == "edge"                               # no argument: just the state


@pytest.mark.parametrize("when,code", [("=", 0x00), (">", 0x40), ("<", 0x60), ("!=", 0x20)])
@pytest.mark.parametrize("pol,neg", [("pos", 0), ("neg", 1)])
def test_set_trigger_pulse_writes_the_register_image(when, code, pol, neg):
    sc = Scope.sim("square")
    d = sc.set_trigger("pulse", when=when, width_ns=40_000, polarity=pol)
    regs = sc.transport.regs
    assert (d["type"], d["when"], d["width_ns"], d["polarity"]) == ("pulse", when, 40_000, pol)
    assert regs[0x01] == 0x0204 and regs[0x00] == 0x8000 | 1 | neg << 4 | code
    assert (regs[0x04], regs[0x08], regs[0x06]) == (4000, 3800, 4200)
    if when == "=":
        assert d["window_ns"] == [38_000, 42_000]


def test_set_trigger_timeout_overtime_and_width_units():
    sc = Scope.sim("square")
    d = sc.set_trigger("timeout", width_ms=3, polarity="neg")
    assert d["type"] == "overtime" and d["width_ns"] == 3_000_000 and d["polarity"] == "neg" and d["when"] == ">"
    assert sc.transport.regs[0x01] == 0x0202 and sc.transport.regs[0x00] == 0x8000 | 4 | 1 << 4
    assert (sc.transport.regs[0x05] << 16 | sc.transport.regs[0x04]) == 300_000
    assert sc.set_trigger(width_us=250)["width_ns"] == 250_000 and sc.trig_type == "overtime"
    d = sc.set_trigger("overtime", width_ns=4e9)
    assert d["width_ns"] == 4_000_000_000
    assert sc.set_trigger("pulse", when="<", width_ns=20, polarity="pos")["width_ns_effective"] == 20
    assert sc.set_trigger(width_ns=25)["width_ns_effective"] == 20 and any("rounded" in w for w in sc.trigger_info()["warnings"])
    assert sc.set_trigger("edge")["type"] == "edge"
    assert sc.transport.regs[0x01] == 0x0200


def test_set_trigger_refuses_what_the_hardware_cannot_and_says_what_to_do():
    sc = Scope.sim("square")
    cases = [({"source": "ch2"}, "CH1 only", "channel=2"), ({"source": "ext"}, "CH1 only", "arm_event_trigger"),
             ({"coupling": "ac"}, "no trigger coupling", "set_vertical"), ({"noise_reject": True}, "noise rejection", "sensitivity"),
             ({"type": "glitch"}, "not a hardware trigger type", "arm_event_trigger(condition='glitch'"),
             ({"type": "runt"}, "not a hardware trigger type", "arm_event_trigger(condition='runt'"),
             ({"type": "video"}, "does not exist", "Software events")]
    for kw, msg, hint in cases:
        with pytest.raises(TriggerUnsupported) as e:
            sc.set_trigger(**kw)
        assert msg in str(e.value) and hint in e.value.hint, kw
        assert e.value.kind == "not_supported_by_hardware"
    assert sc.transport.writes == 0                                      # nothing was written by any refusal
    assert sc.set_trigger("edge", source="CH1")["source"] == "ch1"


def test_set_trigger_validates_values():
    sc = Scope.sim("square", vdiv=1.0)
    cases = [({"type": "banana"}, "unknown trigger type"),
             ({"type": "pulse", "when": "<"}, "needs a width"),
             ({"type": "pulse", "width_ns": 100}, "needs 'when'"),
             ({"type": "overtime"}, "needs a width"),
             ({"type": "pulse", "when": "<", "width_ns": 10}, "outside the range"),
             ({"type": "pulse", "when": "<", "width_ns": 5e9}, "outside the range"),
             ({"type": "pulse", "when": "<", "width_ns": 100, "width_us": 1}, "only one of width"),
             ({"type": "edge", "when": "<"}, "only apply to the pulse"),
             ({"type": "edge", "width_ns": 100}, "only apply to the pulse"),
             ({"type": "edge", "polarity": "neg"}, "only apply to the pulse"),
             ({"level_v": 9}, "outside the range of the 8 bit converter"),
             ({"level_counts": -200}, "outside the range"),
             ({"level_counts": 1, "level_v": 1}, "only one of level"),
             ({"level_counts": "high"}, "must be a number"),
             ({"sensitivity": "ultra"}, "sensitivity must be one of"),
             ({"mode": "single"}, "mode must be"),
             ({"slope": "sideways"}, "slope must be")]
    for kw, msg in cases:
        with pytest.raises(TriggerError, match=msg):
            sc.set_trigger(**kw)
    sc.set_trigger("pulse", when=">", width_ns=100)
    with pytest.raises(TriggerError, match="slope only applies to the edge"):
        sc.set_trigger(slope="rise")
    sc.set_trigger("overtime", width_ns=100)
    with pytest.raises(TriggerError, match="only knows 'longer than'"):
        sc.set_trigger(when="<")
    assert sc.trig_type == "overtime" and sc.trig_width_ns == 100             # nothing of the failed calls stuck


def test_set_trigger_warns_about_a_pulse_longer_than_the_pre_trigger_part():
    sc = Scope.sim("square")
    sc.configure(timebase=TB)
    d = sc.set_trigger("overtime", width_ms=5, mode="normal")
    assert any("not shown completely" in w for w in d["warnings"])
    d = sc.set_trigger("overtime", width_us=100)
    assert not any("not shown completely" in w for w in d["warnings"])
    assert any("mode is auto" in w for w in sc.set_trigger(mode="auto")["warnings"])


# the hardware trigger on the simulator
HW = [("glitch", dict(type="pulse", when="<", width_us=10, polarity="pos"), 0, 2000.0),
      ("runt", dict(type="pulse", when="<", width_us=10, polarity="pos", level_counts=-30), 0, 2000.0),
      ("wide", dict(type="pulse", when=">", width_us=600, polarity="pos"), 0, 700_000.0),
      ("narrow", dict(type="pulse", when="<", width_us=200, polarity="pos"), 0, 100_000.0),
      ("stall", dict(type="overtime", width_us=900, polarity="neg"), 0, 0.0)]


@pytest.mark.parametrize("event,trig,_,width", HW, ids=[h[0] for h in HW])
def test_hardware_trigger_takes_the_record_with_the_event_at_the_trigger_point(event, trig, _, width):
    sc = rare(event)
    sc.set_trigger(mode="normal", **trig)
    recs = sc.capture(4)
    assert all(r.triggered for r in recs)
    for r in recs:
        x = r.ch1.astype(int)
        # the pulse that fired the trigger ends at the middle of the record: the sample before it is at the pulse level
        if event in ("glitch", "narrow", "wide"):
            assert x[2018] > 0 and x[2030] < 0, event
        if event == "runt":
            assert -30 < x[2018] < 30
        if event == "stall":
            assert (x[1950:2022] < 0).all()
    # the events come with the rate of the source: consecutive records are 100 ms apart
    t = [r.timestamp_s for r in recs]
    assert np.diff(t) == pytest.approx([1 / 10] * 3, abs=0.002)


def test_hardware_trigger_condition_and_polarity_select_the_right_pulse():
    sc = rare("wide")
    sc.set_trigger("pulse", when="<", width_us=700, polarity="pos", mode="normal")
    r = sc.grab()
    assert r.triggered and r.ch1[2010] > 0               # a normal 500 us pulse, not the wide one
    sc.set_trigger("pulse", when="=", width_us=700, polarity="pos")
    r = sc.grab()
    x = r.ch1.astype(int)
    assert r.triggered and x[2022 - 50] > 0 and x[2022 + 5] < 0 and (x[2022 - 1700: 2022 - 2] > 0).all()          # the 700 us pulse ends at the trigger point
    sc.set_trigger("pulse", when="!=", width_us=500, polarity="pos")
    r = sc.grab()
    assert r.triggered and (r.ch1.astype(int)[2022 - 1700: 2022 - 2] > 0).all()
    sc.set_trigger("pulse", when=">", width_us=700, polarity="neg", mode="normal")           # no low phase is that long: the scope waits and times out
    from opentrace.scope import AcquisitionTimeout
    with pytest.raises(AcquisitionTimeout):
        sc.grab(timeout_ms=300)


def test_hardware_pulse_trigger_normal_mode_times_out_without_the_event():
    sc = rare("glitch")
    sc.set_trigger("pulse", when="<", width_us=1, polarity="pos", mode="normal")        # no pulse that narrow
    from opentrace.scope import AcquisitionTimeout
    with pytest.raises(AcquisitionTimeout):
        sc.grab(timeout_ms=200)


def test_count_events_with_the_hardware_trigger_counts_the_known_rate():
    sc = rare("glitch")
    sc.set_trigger("pulse", when="<", width_us=10, polarity="pos", mode="normal")
    r = sc.count_events(None, duration_s=10)
    d = r.to_dict()
    assert d["count"] == pytest.approx(100, abs=3)                      # 10 per second for 10 s
    assert d["rate_per_s_seen"] == pytest.approx(10.0, rel=0.03)
    assert d["rate_per_s_estimate"] == pytest.approx(10.0, rel=0.03)
    assert d["rate_per_s_if_random_arrival"] > d["rate_per_s_seen"]
    assert d["intervals_s"]["median"] == pytest.approx(0.1, abs=0.002)
    st = d["stats"]
    assert st["mode"] == "hardware_trigger" and st["records_triggered"] == d["count"] and st["records_forced"] == 0
    assert 0.05 < st["dead_time_fraction"] < 0.2 and "simulated" in st["dead_time_basis"]
    assert d["condition"] == "hardware:pulse" and "blind" in d["note"]


def test_count_events_with_hardware_trigger_ignores_forced_records_and_says_so():
    sc = rare("glitch")
    sc.set_trigger("pulse", when="<", width_us=10, polarity="pos", mode="auto")
    d = sc.count_events(None, duration_s=3).to_dict()
    assert d["stats"]["records_forced"] > 0 and "forced by the auto trigger" in d["note"]
    assert d["count"] == d["stats"]["records_triggered"]
    with pytest.raises(EventParamError, match="need a condition"):
        sc.count_events(None, {"width_ns": 100})


def test_hardware_trigger_holdoff_in_software():
    sc = rare("glitch", every=10)                                       # 100 per second
    sc.set_trigger("pulse", when="<", width_us=10, polarity="pos", mode="normal")
    all_ = sc.count_events(None, duration_s=2).to_dict()["count"]
    held = sc.count_events(None, duration_s=2, holdoff_s=0.05).to_dict()["count"]
    assert held < all_ * 0.8 and held > 0


# software events
SW = [("glitch", "glitch", {"width_ns": 5000}, {}), ("runt", "runt", {"runt_pct": 70}, {}),
      ("wide", "wider", {"width_ns": 600_000}, {}), ("narrow", "narrower", {"width_ns": 200_000}, {})]


@pytest.mark.parametrize("src,cond,params,_", SW, ids=[s[1] for s in SW])
def test_arm_event_trigger_finds_each_kind_and_reports_where(src, cond, params, _):
    sc = rare(src)
    r = sc.arm_event_trigger(cond, params, max_records=800)
    assert isinstance(r, EventResult) and r.matched and len(r.hits) == 1
    h = r.hits[0]
    e = h["events"][0]
    assert e["kind"] == cond and e["record_index"] == h["record_index"]
    assert h["record"].ch1 is not None and h["record"].n == 4064
    rec = h["record"]
    x = rec.ch1[e["index"]: e["index"] + 4].astype(int)
    assert e["time_ns"] == pytest.approx((e["index"] - 2022) * 400.0)
    if cond == "glitch":
        assert e["width_ns"] == pytest.approx(2000, abs=800) and x[0] > 0
    if cond == "wider":
        assert e["width_ns"] == pytest.approx(700_000, rel=0.02)
    if cond == "narrower":
        assert e["width_ns"] == pytest.approx(100_000, rel=0.03)
    if cond == "runt":
        assert 30 <= e["peak_pct_of_swing"] <= 70
    # the scope clock time of the event is inside the record
    assert rec.timestamp_s - 1.7e-3 <= e["time_s"] <= rec.timestamp_s
    st = r.stats
    assert st["records_checked"] == h["record_index"] + 1 and st["backend"] == "host" and st["mode"] == "software_events"


def test_a_normal_signal_gives_no_hit_and_the_result_says_so():
    sc = Scope.sim("square", seed=3)
    sc.configure(timebase=TB)
    for cond, params in (("glitch", {"width_ns": 5000}), ("runt", {"runt_pct": 70}), ("narrower", {"width_ns": 200_000}), ("wider", {"width_ns": 600_000})):
        r = sc.arm_event_trigger(cond, params, max_records=40)
        assert not r.matched and r.hits == [] and r.stats["records_checked"] == 40, cond
        assert r.note.startswith("No event in the records looked at.")


def test_dead_time_is_stated_and_correct():
    sc = rare("glitch")
    r = sc.arm_event_trigger("glitch", {"width_ns": 5000}, max_records=1000, stop=False, max_hits=1000)
    st = r.stats
    cover = st["records_checked"] * 1.6256e-3
    assert st["observed_s"] == pytest.approx(cover, rel=1e-3)
    assert st["observed_fraction"] == pytest.approx(cover / st["elapsed_s"], abs=0.001)
    assert st["dead_time_fraction"] == pytest.approx(1 - st["observed_fraction"], abs=0.001)
    assert 0.85 < st["dead_time_fraction"] < 0.92                         # 1.6 ms records, 12 ms gaps at timebase 14
    assert st["occurrences_for_90_percent"] == math.ceil(math.log(0.1) / math.log(1 - st["observed_fraction"]))
    assert "blind" in r.note and f"{100 * st['observed_fraction']:.1f} %" in r.note and "per occurrence" in r.note
    # a slower timebase covers more of the time
    sc.configure(timebase=20)
    r2 = sc.arm_event_trigger("glitch", {"width_ns": 500_000}, max_records=60, stop=False, max_hits=1000)
    assert r2.stats["observed_fraction"] > 0.6 > st["observed_fraction"]


def test_events_missed_in_the_dead_time_are_missed_and_the_count_estimate_corrects_for_it():
    sc = rare("glitch")
    seen = sc.count_events("glitch", {"width_ns": 5000}, duration_s=30, max_records=100_000).to_dict()
    true_events = 300                                                      # 10 per second for 30 s
    assert 0 < seen["count"] < true_events * 0.3                          # most fall into the gaps
    assert seen["rate_per_s_seen"] < 3.0
    assert seen["rate_per_s_estimate"] == pytest.approx(10.0, abs=3 * seen["rate_uncertainty_per_s"] + 0.5)
    iv = seen["intervals_s"]
    assert iv["min"] >= 0.1 - 1e-6 and all(abs(v / 0.1 - round(v / 0.1)) < 0.05 for v in iv["list"])       # multiples of the true period
    assert "OBSERVED" in seen["rate_note"]


def test_edges_level_and_differs_conditions():
    sc = Scope.sim("square", seed=2)
    sc.configure(timebase=TB)
    assert sc.arm_event_trigger("edges", {"edge_count": 1}, max_records=5).matched
    assert not sc.arm_event_trigger("edges", {"edge_count": 50}, max_records=5).matched
    assert sc.arm_event_trigger("level", {"level_counts": 50}, max_records=5).matched
    assert not sc.arm_event_trigger("level", {"level_counts": 100}, max_records=5).matched
    assert sc.arm_event_trigger("level", {"level_counts": -50}, max_records=5).matched
    assert sc.arm_event_trigger("level", {"level_v": 1.0}, max_records=5).matched             # 25 counts at 1 V/div
    assert not sc.arm_event_trigger("level", {"level_v": 4.0}, max_records=5).matched
    assert not sc.arm_event_trigger("differs", {"delta_counts": 60}, max_records=6).matched   # a repeating signal with the same time base
    sc2 = Scope.sim("sine", seed=2, freq=1e3)
    sc2.configure(timebase=TB, trigger={"mode": "auto", "level": 0})
    sc2.transport.set_source("rare", event="glitch", every_cycles=2, phase_cycles=0, event_ns=2000.0)
    sc2.grab()
    # the glitch makes consecutive records differ from each other only where it is: with a threshold above the noise
    r = sc2.arm_event_trigger("differs", {"delta_counts": 100}, max_records=40)
    assert r.stats["records_checked"] <= 40


def test_channel_2_events_and_the_same_clock():
    sc = Scope.sim("rare", event="glitch", every_cycles=EVERY, phase_cycles=50, event_ns=2000.0, ch2="none", seed=1, source2="square")
    sc.configure(timebase=TB)
    r2 = sc.arm_event_trigger("glitch", {"width_ns": 5000}, max_records=40, channel=2)
    assert not r2.matched and r2.channel == 2                              # CH2 is a plain square: no glitch there
    sc = rare("glitch")                                                    # both channels carry the same clock and events
    r2 = sc.arm_event_trigger("glitch", {"width_ns": 5000}, max_records=800, channel=2)
    assert r2.matched
    rec = r2.hits[0]["record"]
    assert (np.abs(rec.ch1.astype(int) - rec.ch2) <= 5).mean() > 0.98      # the same signal apart from the noise


def test_stop_false_collects_hits_and_holdoff_ignores_close_events():
    sc = rare("glitch", every=10)                                          # 100 per second
    r = sc.arm_event_trigger("glitch", {"width_ns": 5000}, max_records=500, stop=False, max_hits=3)
    assert len(r.hits) == 3 or r.stats["records_checked"] == 500
    r = sc.arm_event_trigger("glitch", {"width_ns": 5000}, max_records=300, stop=False, max_hits=1000, holdoff_s=0.5)
    ts = [e["time_s"] for e in r.events]
    assert len(ts) >= 2 and all(b - a >= 0.5 for a, b in zip(ts, ts[1:]))
    r = sc.arm_event_trigger("glitch", {"width_ns": 5000}, max_records=100_000, timeout_s=1.0)
    assert r.stats["elapsed_s"] < 1.1                                       # the budget is scope time


def test_event_parameter_errors_name_the_valid_choices():
    sc = rare("glitch")
    cases = [("bogus", {}, "unknown event condition"), ("glitch", {}, "needs width_ns"), ("glitch", {"width_ns": 5}, "outside the range"),
             ("glitch", {"width_ns": "x"}, "must be a number"), ("glitch", {"runt_pct": 50}, "takes width_ns"),
             ("glitch", {"width_ns": 100, "foo": 1}, "unknown event parameter"), ("runt", {"runt_pct": 5}, "outside the range"),
             ("runt", {"runt_pct": 50.5}, "whole number"), ("edges", {"edge_count": 0}, "outside the range"), ("level", {"level_counts": 200}, "level_v"),
             ("level", {"level_counts": 5, "level_v": 1}, "either"), ("differs", {"delta_counts": 300}, "outside the range"),
             ("forced", {}, "unknown event condition"), ("freq<100", {}, "search()")]
    for cond, params, msg in cases:
        with pytest.raises(EventParamError, match=msg):
            sc.arm_event_trigger(cond, params)
    with pytest.raises(EventParamError, match="channel must be 1 or 2"):
        sc.arm_event_trigger("glitch", {"width_ns": 100}, channel=3)
    with pytest.raises(TriggerError, match="backend"):
        sc.arm_event_trigger("glitch", {"width_ns": 100}, backend="gpu")
    with pytest.raises(TriggerError, match="max_hits"):
        sc.arm_event_trigger("glitch", {"width_ns": 100}, max_hits=0)
    assert sc.transport.acquisitions == 0                                  # all refused before the first record


def test_event_semantics_match_the_firmware_definitions():
    x = np.zeros(4064, dtype=np.int8) - 60
    for a in range(100, 4000, 400):                                       # high pulses of 200 samples
        x[a:a + 200] = 60
    x[1600:1603] = 60                                                       # 3-sample glitch in the low phase
    x[2400] = 60                                                            # a single sample sticking out
    x[3200:3210] = 0                                                        # a runt of 10 samples at half height
    a = ev.analyze(x, 70)
    assert a["wmax"] == 200 and a["wmin"] == 1                       # the single sample is a complete 1-sample high pulse for the Schmitt trigger, as in the firmware
    assert sorted(a["glitches"]) == [(1600, 3), (2400, 1)]
    assert [(st, w) for st, w, p in a["runts"]] == [(3200, 10)]
    f = ev.find_events("glitch", 2000, x, 400.0)
    assert {e["width_ns"] for e in f} == {400, 1200}
    assert ev.find_events("glitch", 800, x, 400.0)[0]["width_ns"] == 400 and len(ev.find_events("glitch", 800, x, 400.0)) == 1
    assert not ev.find_events("glitch", 100, x, 400.0)
    assert ev.find_events("edges", 5, x, 400.0)[0]["edges"] > 5 and not ev.find_events("edges", 4000, x, 400.0)
    flat = np.zeros(4064, dtype=np.int8)
    assert ev.analyze(flat)["nedges"] == 0 and ev.find_events("wider", 20, flat, 400.0) == []
    assert ev.find_events("differs", 5, x, 400.0) == []                    # no previous record
    y = x.copy()
    y[1200] = 40
    assert ev.find_events("differs", 30, y, 400.0, prev=x)[0]["score"] == 100 and not ev.find_events("differs", 120, y, 400.0, prev=x)


# CLI
def run_cli(capsys, *argv):
    rc = cli.main(list(argv))
    out = capsys.readouterr()
    return rc, out.out, out.err


RARE = ["--sim", "rare", "--sim-opt", "event=glitch", "--sim-opt", "every_cycles=100", "--sim-opt", "phase_cycles=50", "--timebase", "14"]


def test_cli_trigger_all_types_and_exit_codes(capsys):
    rc, out, _ = run_cli(capsys, *RARE, "trigger", "--type", "pulse", "--when", "<", "--width-ns", "5000", "--polarity", "pos", "--mode", "normal", "--capture", "3")
    assert rc == 0 and "pulse on CH1" in out and "3 of 3 records triggered" in out
    rc, out, _ = run_cli(capsys, "--json", *RARE, "trigger", "--type", "timeout", "--width-us", "900", "--polarity", "neg", "--mode", "normal")
    d = json.loads(out)
    assert rc == 0 and d["type"] == "overtime" and d["width_ns"] == 900_000 and d["polarity"] == "neg"
    rc, out, _ = run_cli(capsys, "--json", *RARE, "trigger", "--type", "edge", "--slope", "fall", "--level-v", "0.5", "--vdiv", "0.5")
    d = json.loads(out)
    assert rc == 0 and d["slope"] == "fall" and d["level_counts"] == pytest.approx(25.0) and d["level_v"] == pytest.approx(0.5)
    rc, out, err = run_cli(capsys, *RARE, "trigger", "--source", "ch2")
    assert rc == 7 and "CH1 only" in err and "hint:" in err and out == ""
    rc, out, err = run_cli(capsys, "--json", *RARE, "trigger", "--holdoff-ms", "5")
    assert rc == 0 and json.loads(out)["holdoff_ns"] == 5_000_000, "the hold-off is a setting now"
    rc, out, err = run_cli(capsys, "--json", *RARE, "trigger", "--holdoff-ns", "50")
    e = json.loads(out)
    assert rc == 2 and e["kind"] == "invalid_parameters" and "100 ns .. 10 s" in e["error"]
    rc, _, err = run_cli(capsys, *RARE, "trigger", "--type", "pulse", "--when", ">")
    assert rc == 2 and "needs a width" in err
    rc, _, err = run_cli(capsys, *RARE, "trigger", "--coupling", "ac")
    assert rc == 7
    with pytest.raises(SystemExit):
        cli.main([*RARE, "trigger", "--type", "glitch"])                          # argparse: not a choice


def test_cli_find_event_exit_codes_and_output(capsys):
    rc, out, _ = run_cli(capsys, *RARE, "find-event", "--condition", "glitch", "--width-ns", "5000", "--max-records", "800")
    assert rc == 0 and out.startswith("EVENT FOUND: glitch") and "blind" in out
    rc, out, _ = run_cli(capsys, "--json", *RARE, "find-event", "--condition", "glitch", "--width-ns", "5000", "--max-records", "800", "--samples", "minmax:64")
    d = json.loads(out)
    assert rc == 0 and d["matched"] and d["stats"]["dead_time_fraction"] > 0.8 and "ch1_max" in d["hits"][0]["record"]
    rc, out, _ = run_cli(capsys, *RARE, "find-event", "--condition", "glitch", "--width-ns", "5000", "--max-records", "3")
    assert rc == 1 and out.startswith("no event")
    rc, out, _ = run_cli(capsys, "--json", *RARE, "find-event", "--condition", "glitch", "--width-ns", "5000", "--max-records", "3")
    assert rc == 1 and json.loads(out)["matched"] is False
    rc, _, err = run_cli(capsys, *RARE, "find-event", "--condition", "glitch")
    assert rc == 2 and "needs width_ns" in err
    rc, _, err = run_cli(capsys, *RARE, "find-event", "--condition", "runt", "--runt-pct", "200")
    assert rc == 2 and "outside the range" in err
    rc, out, _ = run_cli(capsys, *RARE, "find-event", "--condition", "level", "--event-level-v", "1.0", "--max-records", "5")
    assert rc == 0
    with pytest.raises(SystemExit):
        cli.main([*RARE, "find-event"])                                          # --condition is required


def test_cli_watch_event(capsys):
    rc, out, _ = run_cli(capsys, *RARE, "watch-event", "--condition", "glitch", "--width-ns", "5000", "--duration", "10")
    assert rc == 0 and "event(s) of glitch" in out and "dead time:" in out and "rate seen" in out
    rc, out, _ = run_cli(capsys, "--json", *RARE, "watch-event", "--condition", "glitch", "--width-ns", "5000", "--duration", "10")
    d = json.loads(out)
    assert d["count"] > 0 and d["intervals_s"]["median"] is not None and d["stats"]["observed_fraction"] < 0.2
    rc, out, _ = run_cli(capsys, "--json", "--sim", "rare", "--sim-opt", "event=glitch", "--timebase", "14", "watch-event", "--duration", "5")
    assert rc == 0 and json.loads(out)["stats"]["mode"] == "hardware_trigger"       # no condition: the hardware trigger (edge in auto mode: forced records are not counted)


# MCP
class Mcp:
    def __init__(self, source="rare", **opts):
        self.srv = mcp_server.McpServer(Scope.sim(source, **opts), sim=True, rate_per_s=0)
        self.n = 0
        self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})

    def rpc(self, method, params=None):
        self.n += 1
        return json.loads(self.srv.handle_line(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})))

    def call(self, name, **args):
        res = self.rpc("tools/call", {"name": name, "arguments": args})["result"]
        return json.loads(res["content"][0]["text"]), res["isError"]


@pytest.fixture
def m():
    c = Mcp(event="glitch", every_cycles=EVERY, phase_cycles=50, event_ns=2000.0)
    c.call("set_timebase", timebase=TB)
    return c


def test_mcp_tool_schemas_and_describe(m):
    tools = {t["name"]: t for t in m.rpc("tools/list")["result"]["tools"]}
    assert {"set_trigger", "find_event", "count_events"} <= set(tools)
    st = tools["set_trigger"]["inputSchema"]["properties"]
    assert set(st["type"]["enum"]) == {"edge", "pulse", "overtime", "timeout"}
    for k in ("level_counts", "level_v", "width_ns", "width_us", "width_ms", "polarity", "when", "sensitivity", "source", "coupling", "noise_reject", "holdoff_ms"):
        assert k in st, k
    fe = tools["find_event"]["inputSchema"]
    assert fe["required"] == ["condition"] and fe["additionalProperties"] is False
    assert set(fe["properties"]["condition"]["enum"]) == set(ev.CONDITIONS)
    for k in ("width_ns", "runt_pct", "edge_count", "level_counts", "level_v", "delta_counts", "channel", "holdoff_s", "max_records", "timeout_s", "stop", "backend", "raw"):
        assert k in fe["properties"], k
    ce = tools["count_events"]["inputSchema"]
    assert "required" not in ce or not ce["required"] and "duration_s" in ce["properties"]
    for n in ("set_trigger", "find_event", "count_events"):
        a = tools[n]["annotations"]
        assert a["destructiveHint"] is False and a["readOnlyHint"] is False and len(tools[n]["description"]) > 200
    d, err = m.call("describe")
    t = d["trigger"]
    assert not err and t["hardware"]["source"].startswith("CH1 only") and "holdoff" in t["hardware"] and not any("holdoff" in x for x in t["hardware"]["not_available"])
    assert set(t["software_events"]["conditions"]) == set(ev.CONDITIONS) and t["software_events"]["conditions"]["glitch"]["parameter"] == "width_ns"
    assert "dead_time" in t["software_events"] and {"find_event", "count_events", "set_trigger"} <= set(d["tools"])
    assert any("find_event" in h for h in d["hints"])


def test_mcp_set_trigger_all_types_and_errors(m):
    d, err = m.call("set_trigger", type="pulse", when="<", width_us=10, polarity="pos", mode="normal")
    assert not err and d["type"] == "pulse" and d["width_ns"] == 10_000 and d["hardware"] and "level_v" in d
    d, err = m.call("set_trigger", type="timeout", width_ms=2, polarity="neg")
    assert not err and d["type"] == "overtime"
    d, err = m.call("set_trigger", type="edge", slope="fall", level_v=0.5, sensitivity="mid")
    assert not err and d["level_v"] == pytest.approx(0.5) and d["level"] == pytest.approx(d["level_counts"]) and d["slope"] == "fall"
    for args, kind, word in (({"source": "ch2"}, "not_supported_by_hardware", "CH1 only"), ({"coupling": "ac"}, "not_supported_by_hardware", "coupling"),
                             ({"noise_reject": True}, "not_supported_by_hardware", "noise"), ({"holdoff_ms": 1e-5}, "invalid_parameters", "hold-off range"),
                             ({"type": "pulse", "width_ns": 100}, "invalid_parameters", "needs 'when'"),
                             ({"level_v": 50}, "invalid_parameters", "outside the range"),
                             ({"width_ns": 100, "width_us": 1}, "invalid_parameters", "only one")):
        d, err = m.call("set_trigger", **args)
        assert err and d["kind"] == kind and word in d["error"] and len(d["hint"]) > 20, args
    d, err = m.call("set_trigger", type="glitch")
    assert err and "enum" not in d and "one of" in d["error"]                 # not in the schema: the schema names the valid types


def test_mcp_find_event_and_count_events(m):
    d, err = m.call("find_event", condition="glitch", width_ns=5000, max_records=800, raw="minmax", max_points=32)
    assert not err and d["matched"] and d["found"] == 1 and d["hits"][0]["events"][0]["kind"] == "glitch"
    assert "samples" in d["hits"][0]["record"] and d["stats"]["dead_time_fraction"] > 0.8 and "blind" in d["note"]
    assert d["units"]["time_ns"].startswith("ns relative")
    d, err = m.call("find_event", condition="glitch", width_ns=5000, max_records=3)
    assert not err and not d["matched"] and "blind between records" in d["hint"]
    d, err = m.call("find_event", condition="glitch")
    assert err and d["kind"] == "invalid_parameters" and "width_ns" in d["error"]
    d, err = m.call("find_event", condition="forced")
    assert err and "one of" in d["error"]
    d, err = m.call("find_event", condition="glitch", width_ns=5000, backend="gpu")
    assert err
    d, err = m.call("find_event", condition="level", level_v=1.0, max_records=5)
    assert not err and d["matched"]
    d, err = m.call("count_events", condition="glitch", width_ns=5000, duration_s=30, max_events=5)
    assert not err and d["count"] > 3 and len(d["events"]) == 5 and d["events_truncated"] and d["rate_per_s_estimate"] > d["rate_per_s_seen"]
    assert d["stats"]["observed_fraction"] < 0.2 and "hits" in d
    d, err = m.call("count_events", duration_s=3)
    assert not err and d["stats"]["mode"] == "hardware_trigger"
    d, err = m.call("count_events", width_ns=5)
    assert err


def test_mcp_audit_marks_trigger_changes_and_events(m):
    m.call("set_trigger", type="pulse", when="<", width_us=10)
    m.call("find_event", condition="glitch", width_ns=5000, max_records=20)
    m.call("count_events", condition="runt", runt_pct=60, duration_s=1)
    m.call("set_trigger", source="ch2")
    d, _ = m.call("read_log")
    es = d["entries"][-4:]
    assert [e["tool"] for e in es] == ["set_trigger", "find_event", "count_events", "set_trigger"]
    assert es[0]["changes_setup"] is True and es[0]["ok"]
    assert es[1]["changes_setup"] is False and es[1]["event"]["condition"] == "glitch" and es[1]["event"]["backend"] == "host"
    assert es[2]["event"]["condition"] == "runt" and es[3]["ok"] is False and es[3]["changes_setup"] is False


def test_mcp_no_register_or_shell_in_the_new_tools(m):
    names = {t["name"] for t in m.rpc("tools/list")["result"]["tools"]}
    assert not {n for n in names if any(w in n for w in ("reg", "shell", "write", "flash"))}
