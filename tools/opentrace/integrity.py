"""Signal integrity of the scope (link command 0x6e op 40, target/otd/intg_live.c; format in docs/host_api.md section 10).

The device measures rise / fall time (separately, from the edge profile of many records), overshoot, ringing, settling, noise, jitter, duty, levels, droop,
plateau glitches, clipping, crosstalk and mains hum on calm records and grades them against a threshold table.  ``decode`` turns the reply into plain numbers
with units in the names, each with its uncertainty and the number of edges / records it comes from."""
import struct

Q = ["rise", "fall", "slew", "over", "under", "ring", "settle", "noise", "snr", "jitter", "duty", "high", "low", "droop", "glitch", "clip", "xtalk", "hum", "dc"]
GRADE = {0: None, 1: "good", 2: "ok", 3: "poor"}
CLASS = {1: "logic_3v3", 2: "logic_5v", 3: "analog", 4: "digital_other"}
FLAGS = {1: "unresolved", 2: "estimate", 4: "single", 8: "undersampled", 16: "not_significant", 32: "never_settles"}


def _flags(f):
    return [n for b, n in FLAGS.items() if f & b]


def decode(r):
    """reply of [40, 0] -> {"ch1": {...}, "ch2": {...}}"""
    r = bytes(r)
    if len(r) < 2 or r[0] != 0 or r[1] != 2:
        raise ValueError("signal integrity: unexpected reply (firmware without the integrity measurement?)")
    o = 2
    out = {}
    for ch in ("ch1", "ch2"):
        valid, cls, grade, digital, flat = r[o:o + 5]
        o += 5
        n_rise, n_fall = struct.unpack_from("<HH", r, o); o += 4
        recs, with_ = struct.unpack_from("<II", r, o); o += 8
        ng = r[o]; o += 1
        gl = []
        for _ in range(ng):
            d, w, a = struct.unpack_from("<qqi", r, o); o += 20
            gl.append({"delay_after_edge_ns": d / 1000.0, "width_ns": w / 1000.0, "height_counts": a})
        q = {}
        for name in Q:
            have, g, fl = r[o:o + 3]; o += 3
            v, v2, unc, aux, aux2 = struct.unpack_from("<qqIii", r, o); o += 28
            q[name] = dict(have=bool(have), grade=GRADE.get(g), flags=_flags(fl), v=v, v2=v2, unc=unc, aux=aux, aux2=aux2)
        if not valid:
            out[ch] = {"valid": False}
            continue
        e = {"valid": True, "signal_class": CLASS.get(cls, "unknown"), "grade": GRADE.get(grade), "digital": bool(digital), "flat": bool(flat)}

        def val(name, scale, unit, unc_scale=None, extra=None):
            x = q[name]
            if not x["have"]:
                return None
            d = {"value": x["v"] / scale, "unit": unit, "uncertainty": x["unc"] / (unc_scale or scale), "grade": x["grade"], "flags": x["flags"]}
            if extra:
                d.update(extra(x))
            return d
        e["rise"] = val("rise", 1000.0, "ns", extra=lambda x: {"edges_averaged": n_rise, "bound": "upper" if "unresolved" in x["flags"] else None})
        e["fall"] = val("fall", 1000.0, "ns", extra=lambda x: {"edges_averaged": n_fall, "bound": "upper" if "unresolved" in x["flags"] else None})
        if q["slew"]["have"]:
            e["edge_asymmetry"] = {"slow_over_fast": q["slew"]["aux2"] / 10.0, "slow_edge": "fall" if q["slew"]["aux"] else "rise", "grade": q["slew"]["grade"]}
            e["slew_v_per_ns"] = q["slew"]["v"] / 1e6
        e["overshoot"] = val("over", 10.0, "percent", extra=lambda x: {"volts": x["v2"] / 1e6, "edges_averaged": n_rise})
        e["undershoot"] = val("under", 10.0, "percent", extra=lambda x: {"volts": x["v2"] / 1e6, "edges_averaged": n_fall})
        e["ringing"] = val("ring", 10.0, "percent", extra=lambda x: {"frequency_hz": x["v2"] / 1000.0 or None, "swings": x["aux"], "damping_ratio": x["aux2"] / 1000.0})
        e["settling_ns"] = val("settle", 1000.0, "ns")
        e["noise"] = val("noise", 1e6, "V_rms", extra=lambda x: {"pk_pk_v": x["v2"] / 1e6})
        e["snr_db"] = val("snr", 10.0, "dB")
        e["jitter"] = val("jitter", 1000.0, "ns_rms", extra=lambda x: {"pk_pk_ns": x["v2"] / 1000.0, "edges": x["aux"], "percent_of_period": x["aux2"] / 10.0})
        e["duty"] = val("duty", 10.0, "percent")
        e["high_level"] = val("high", 1e6, "V")
        e["low_level"] = val("low", 1e6, "V")
        e["droop"] = val("droop", 10.0, "percent", extra=lambda x: {"volts": x["v2"] / 1e6, "plateau": "low" if x["aux"] else "high"})
        e["clipping"] = val("clip", 10.0, "percent", extra=lambda x: {"samples": x["aux"]})
        e["crosstalk"] = val("xtalk", 10.0, "percent_of_other_channel_swing", extra=lambda x: {"volts": x["v2"] / 1e6})
        e["mains_hum"] = val("hum", 1e6, "V_peak", extra=lambda x: {"frequency_hz": x["v2"] / 1000.0 or None})
        e["dc"] = val("dc", 1e6, "V")
        e["plateau_glitches"] = {"records_seen": recs, "records_with_glitch": with_, "latest": gl} if q["glitch"]["have"] else None
        if e["plateau_glitches"]:
            e["plateau_glitches"]["grade"] = q["glitch"]["grade"]
        e["edge_profile_edges"] = {"rising": n_rise, "falling": n_fall}
        out[ch] = {k: v for k, v in e.items() if v is not None}
    return out
