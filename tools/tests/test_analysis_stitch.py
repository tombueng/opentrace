"""Stitched decode (analysis.stitch): synthetic streams that are cut into records on purpose.

Ground truth comes from the stream builders (stitch_synth.py).  Invariants checked for every cut: no telegram that lies completely
inside a record (and is delimited by an idle line) is lost, nothing is counted twice, a cut telegram is only joined across an
unseen gap when both sides show an idle line, every gap is marked and the coverage matches the record windows.
"""
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

import stitch_synth as SS
from analysis import stack, stitch
from analysis_synth import N

DATA = Path(__file__).resolve().parent / "data"
T_OFF = 1000.0                       # t_ms of the stream time 0


def ms(ns):
    return T_OFF + ns * 1e-6


def flat_record(t_end_ms, period_ns=1000.0, n=N, **kw):
    d = {"ch1": np.zeros(n, dtype=np.int8), "ch2": np.zeros(n, dtype=np.int8), "period_ns": period_ns, "t_ms": t_end_ms}
    d.update(kw)
    return d


def noisy(seed, t_end_ms, **kw):
    r = np.random.default_rng(seed)
    d = flat_record(t_end_ms, **kw)
    d["ch1"] = r.integers(-3, 3, N).astype(np.int8)
    return d


# records, duplicates, time line, coverage
def test_prepare_sorts_and_drops_duplicates():
    a, b, c = noisy(1, 100.0), noisy(2, 120.0), noisy(3, 140.0)
    recs, dups = stitch.prepare_records([c, a, b, dict(a), dict(c)])
    assert dups == 2
    assert [round(r.t1_ms) for r in recs] == [100, 120, 140]
    assert [r.index for r in recs] == [0, 1, 2]
    assert recs[0].t0_ms == pytest.approx(100.0 - N * 1000.0 * 1e-6)


def test_identical_samples_at_another_time_are_not_duplicates():
    a = noisy(1, 100.0)
    recs, dups = stitch.prepare_records([a, dict(a, t_ms=200.0)])
    assert dups == 0 and len(recs) == 2


def test_duplicate_by_record_number():
    a = noisy(1, 100.0, rec_seq=7)
    b = noisy(2, 100.5, rec_seq=7)                    # other samples, same device record number, 0.5 ms apart
    recs, dups = stitch.prepare_records([a, b])
    assert dups == 1 and len(recs) == 1


def test_tuple_and_record_inputs():
    from opentrace import Scope
    sc = Scope.sim("uart", sync=False)
    rr = sc.capture(3, raw=True)
    tup = [(r.raw1, r.raw2, r.period_ns, r.timestamp_s * 1e3) for r in rr]
    a, _ = stitch.prepare_records(rr)
    b, _ = stitch.prepare_records(tup)
    assert [x.t1_ms for x in a] == pytest.approx([x.t1_ms for x in b])


def test_coverage_and_gaps():
    n_ms = N * 1000.0 * 1e-6                          # 4.064 ms
    ends = [10.0, 10.0 + n_ms + 3.0 + n_ms, 0, 0]
    ends = []
    t = 20.0
    gaps = [3.0, 5.0, 1.5]
    for g in gaps + [None]:
        t += n_ms
        ends.append(t)
        if g is not None:
            t += g
    recs, _ = stitch.prepare_records([flat_record(e) for e in ends])
    g, cov = stitch.build_timeline(recs)
    assert len(g) == 3 and [round(x["length_ms"], 6) for x in g] == gaps
    assert all(x["kind"] == "unseen gap" and x["err_ms"] == 0 for x in g)
    total = 4 * n_ms + sum(gaps)
    assert cov["total_ms"] == pytest.approx(total)
    assert cov["seen_ms"] == pytest.approx(4 * n_ms)
    assert cov["seen_pct"] == pytest.approx(100 * 4 * n_ms / total)
    assert [s["kind"] for s in cov["timeline"]] == ["seen", "unseen gap"] * 3 + ["seen"]
    assert len(cov["bar"]) == 60 and set(cov["bar"]) <= set("#+.") and "." in cov["bar"]


def test_gap_error_from_history_resolution_and_overlap():
    n_ms = N * 1000.0 * 1e-6
    a = flat_record(100.0, ts_res_ms=1.0)
    b = flat_record(100.0 + n_ms + 0.4, ts_res_ms=1.0)       # gap 0.4 ms +- 2 ms
    c = flat_record(100.0 + 2 * n_ms + 0.4 - 3.0, ts_res_ms=1.0)   # overlaps b by 3 ms
    recs, _ = stitch.prepare_records([a, b, c])
    gaps, cov = stitch.build_timeline(recs)
    assert gaps[0]["length_ms"] == pytest.approx(0.4) and gaps[0]["err_ms"] == 2.0 and gaps[0]["overlap_ms"] == 0.0
    assert gaps[1]["length_ms"] == 0.0 and gaps[1]["overlap_ms"] == pytest.approx(3.0)
    assert cov["seen_ms"] <= cov["total_ms"] + 1e-9                 # overlaps are not counted twice
    res = stitch.stitch_records([a, b, c], "uart")
    assert any("overlap" in n for n in res.notes)


def test_history_record_uses_read_time_and_resolution():
    from opentrace.record import Record
    z = np.zeros(N, dtype=np.int8)
    r = Record(z, z, 14, 400.0, 2022, True, 5.0, {"from_history": True, "read_us": 2300, "pos": 4, "rec_seq": 9}, z, z, index=4)
    recs, _ = stitch.prepare_records([r])
    assert recs[0].t1_ms == pytest.approx(5000.0 - 2.3) and recs[0].res_ms == 1.0 and recs[0].pos == 4


def test_empty_and_unrecognised():
    res = stitch.stitch_records([])
    assert res.protocol is None and res.telegrams == [] and res.coverage["records"] == 0
    res = stitch.stitch_records([flat_record(10.0), flat_record(30.0)])
    assert res.protocol is None and any("no protocol" in n for n in res.notes) and len(res.records) == 2
    assert res.coverage["gaps"] == 1
    with pytest.raises(ValueError):
        stitch.stitch_records([flat_record(1.0)], "nonsense")


# UART
BAUD = 9600
BIT = 1e9 / BAUD
PERIOD = 10000.0                     # 10 us: 10.4 samples per bit, 40.6 ms per record
LINES = [f"Line {k:02d}: hello world\r\n".encode() for k in range(16)]
PLANS = [(5e6, [9e6, 14e6, 3e6]), (7.3e6, [1e6]), (0.5e6, [20e6, 2e6]), (12.9e6, [0.4e6, 31e6]), (21e6, [6.7e6, 6.7e6, 2e6])]


def uart_expectations(st, starts, period, tc_bits=10, idle_bits=3.5):
    """Truth messages that must come out complete: fully inside one record and delimited (a previous message in the record or an
    idle lead of 3.5 character times plus margin)."""
    must = set()
    for ws in starts:
        we = ws + N * period
        for k, m in enumerate(st.truth):
            if m["t0"] >= ws and m["t1"] <= we:
                prev_in = k > 0 and st.truth[k - 1]["t0"] >= ws
                if prev_in or m["t0"] - ws >= (idle_bits * tc_bits + 3) * BIT:
                    must.add(m["data"])
    return must


@pytest.mark.parametrize("first,gaps", PLANS)
def test_uart_lines_cut_invariants(first, gaps):
    st, _ = SS.uart_stream(LINES, BAUD, pause_bits=80)
    starts = SS.plan(first, 7, PERIOD, gaps)
    recs = SS.cut(st, starts, PERIOD, seed=int(first) % 97)
    res = stitch.stitch_records(recs, "uart")
    assert res.protocol == "uart" and res.params["baud"] == BAUD and res.params["uart_mode"] == "lines"
    complete = [bytes.fromhex(t.fields["bytes"]) for t in res.telegrams if t.status == "complete"]
    assert len(complete) == len(set(complete)), "a complete line was counted twice"
    assert set(complete) <= set(LINES)
    must = uart_expectations(st, starts, PERIOD)
    assert must <= set(complete), f"lost: {sorted(must - set(complete))}"
    # every partial telegram with text is a piece of exactly one line
    for t in res.telegrams:
        if t.status == "partial" and t.fields.get("bytes"):
            b = bytes.fromhex(t.fields["bytes"])
            assert sum(1 for L in LINES if b in L) >= 1, b
            assert not t.joined
    # coverage and gaps
    assert len(res.gaps) == 6 and res.coverage["records"] == 7
    for g, gap in zip(res.gaps, [gaps[i % len(gaps)] for i in range(6)]):
        assert g["kind"] == "unseen gap" and g["length_ms"] == pytest.approx(gap * 1e-6, abs=1e-6)
    seen = 7 * N * PERIOD
    total = seen + sum(gaps[i % len(gaps)] for i in range(6))
    assert res.coverage["seen_pct"] == pytest.approx(100 * seen / total, abs=1e-6)
    # text stream contains a marker for every border
    assert res.streams["text"].count("⟨gap") == 6


def test_uart_no_loss_when_stream_is_cut_every_way():
    """Many different start offsets: complete lines are exactly the fully visible delimited ones."""
    st, _ = SS.uart_stream(LINES, BAUD, pause_bits=80)
    for off in np.linspace(0.2e6, 30e6, 9):
        starts = SS.plan(off, 3, PERIOD, [4.1e6])
        recs = SS.cut(st, starts, PERIOD, seed=5)
        res = stitch.stitch_records(recs, "uart")
        complete = [bytes.fromhex(t.fields["bytes"]) for t in res.telegrams if t.status == "complete"]
        assert len(complete) == len(set(complete))
        assert uart_expectations(st, starts, PERIOD) <= set(complete)


def test_uart_join_only_across_an_idle_pause():
    msg = b"AT+CGMR=1,2\r\n"
    st, _ = SS.uart_stream([msg, b"OK\r\n"], BAUD, pause_bits=200, char_gap_bits=20)
    ch = st.truth[0]["chars"]
    i, j = 3, 7

    def cut2(a_end, b_start):
        recs = SS.cut(st, [a_end - N * PERIOD, b_start], PERIOD, seed=1)
        return stitch.stitch_records(recs, "uart")
    # both borders inside a 20 bit pause (14 bit idle visible on each side): joined with the gap marker
    res = cut2(ch[i][0] + 10 * BIT + 14 * BIT, ch[j][0] - 14 * BIT)
    joined = [t for t in res.telegrams if t.joined]
    assert len(joined) == 1
    t = joined[0]
    assert t.status == "partial" and t.records == [0, 1] and len(t.gaps_inside) == 1
    assert t.text.startswith("AT+C⟨gap ") and t.text.endswith("⟩=1,2\\r\\n")
    assert t.gaps_inside[0]["length_ms"] == pytest.approx(res.gaps[0]["length_ms"])
    assert any("unseen gap" in r for r in t.reasons)
    assert t.fields["bytes"] == b"AT+C=1,2\r\n".hex()                     # no byte invented for the gap
    # A ends inside a character: not joined
    res = cut2(ch[i][0] + 4.5 * BIT, ch[j][0] - 14 * BIT)
    assert not any(t.joined for t in res.telegrams)
    # B starts inside a character: not joined
    res = cut2(ch[i][0] + 10 * BIT + 14 * BIT, ch[j][0] + 3.5 * BIT)
    assert not any(t.joined for t in res.telegrams)
    # idle too short on one side (3 bit times of pause): not joined
    res = cut2(ch[i][0] + 10 * BIT + 3 * BIT, ch[j][0] - 14 * BIT)
    assert not any(t.joined for t in res.telegrams)
    # a joined message needs the same baud rate on both sides and a gap below max_join_gap_ms
    recs = SS.cut(st, [ch[i][0] + 10 * BIT + 14 * BIT - N * PERIOD, ch[j][0] - 14 * BIT], PERIOD, seed=1)
    assert not any(t.joined for t in stitch.stitch_records(recs, "uart", max_join_gap_ms=1.0).telegrams)


def test_uart_back_to_back_text_is_never_joined():
    st, _ = SS.uart_stream([b"The quick brown fox jumps over the lazy dog\r\n"] * 3, BAUD, pause_bits=60)
    t0 = st.truth[1]["t0"]
    recs = SS.cut(st, [t0 + 20 * BIT - N * PERIOD / 2, t0 + 20 * BIT + 2e6], PERIOD, seed=2)
    res = stitch.stitch_records(recs, "uart")
    assert not any(t.joined for t in res.telegrams)
    assert all(t.status == "partial" for t in res.telegrams if t.fields.get("fragment") or t.records == [1])


def test_uart_unsynchronised_head_is_reported_not_decoded():
    st, _ = SS.uart_stream([b"ABCDEFGHIJKLMNOPQRSTUVWXYZ\r\n"] * 2, BAUD, pause_bits=60)
    t0 = st.truth[0]["t0"]
    recs = SS.cut(st, [t0 + 5.5 * BIT], PERIOD, seed=2, n=9000)        # starts inside the first character
    res = stitch.stitch_records(recs, "uart")
    frag = [t for t in res.telegrams if t.fields.get("fragment")]
    assert frag and frag[0].status == "partial" and frag[0].text == ""
    assert "unverified_bytes" in frag[0].fields
    assert any("not synchronised" in n for n in res.records[0]["notes"])
    # the second message, preceded by an idle line, decodes completely
    assert any(t.status == "complete" and t.text.startswith("ABC") for t in res.telegrams)


def test_uart_frames_mode_splits_at_idle_gaps():
    msgs = [bytes([0x11, 0x22, 0x33, 0x44]), bytes([0x55, 0x66]), bytes([0x77, 0x88, 0x99, 0x01])]
    st, _ = SS.uart_stream(msgs, BAUD, pause_bits=60)
    res = stitch.stitch_records(SS.cut(st, [0.0], PERIOD, seed=1), "uart", uart_mode="frames")
    got = [bytes.fromhex(t.fields["bytes"]) for t in res.telegrams if t.status == "complete"]
    assert got == msgs


def test_uart_parity_errors_are_reported():
    st, _ = SS.uart_stream([b"HELLO 1234567890\r\n"], BAUD, pause_bits=60, parity="E")
    rec = SS.cut(st, [0.0], PERIOD, seed=1)
    res = stitch.stitch_records(rec, "uart")
    t = [x for x in res.telegrams if x.text][0]
    assert t.status == "complete" and t.check == "parity/framing ok"


# decoder stacking: Modbus, AT
def mb(addr, func, body):
    f = bytes([addr, func]) + bytes(body)
    c = stack.crc16_modbus(f)
    return f + bytes([c & 0xFF, c >> 8])


def test_modbus_crc_vectors():
    assert stack.crc16_modbus(bytes([1, 3, 0, 0, 0, 10])) == 0xCDC5          # classic example frame 01 03 00 00 00 0A C5 CD
    p = stack.parse_modbus(bytes.fromhex("010300000 00AC5CD".replace(" ", "")))
    assert p["crc"] == "ok" and p["kind"] == "request" and "Read Holding Registers" in p["summary"] and "quantity 10" in p["summary"]
    resp = mb(1, 3, [4, 0, 10, 0, 11])
    p = stack.parse_modbus(resp)
    assert p["kind"] == "response" and p["registers"] == [10, 11]
    bad = bytearray(resp)
    bad[4] ^= 0x40
    p = stack.parse_modbus(bytes(bad))
    assert p is not None and p["crc"] == "bad"
    exc = stack.parse_modbus(mb(1, 0x83, [2]))
    assert exc["kind"] == "exception" and "illegal data address" in exc["summary"]
    assert stack.parse_modbus(b"Hello") is None and stack.parse_modbus(b"\x01\x03") is None
    assert stack.parse_modbus(mb(255, 3, [0, 0, 0, 1])) is None             # address above 247


def test_at_parser():
    a = stack.parse_at("AT+CSQ?")
    assert a["kind"] == "command" and a["command"] == "AT+CSQ" and a["form"] == "query"
    assert stack.parse_at("AT+CWJAP=\"net\",\"pw\"")["form"] == "set"
    assert stack.parse_at("AT+GMR")["form"] == "execute"
    assert stack.parse_at("AT+CMGF=?")["form"] == "test"
    assert stack.parse_at("AT")["form"] == "attention"
    assert stack.parse_at("ATE0")["command"] == "ATE" and stack.parse_at("ATD123;")["command"] == "ATD"
    r = stack.parse_at("+CSQ: 23,99")
    assert r["kind"] == "response" and r["args"] == "23,99"
    assert stack.parse_at("OK")["kind"] == "response" and stack.parse_at("ERROR")["form"] == "error"
    assert stack.parse_at("+CME ERROR: 10")["form"] == "error"
    assert stack.parse_at("Hello") is None and stack.parse_at("") is None


def test_uart_modbus_layer_with_crc_in_a_cut_stream():
    frames = [mb(1, 3, [0, 0, 0, 10][:0] or [0, 0, 0, 10]), mb(1, 3, [4, 0, 10, 0, 11]), mb(2, 6, [0, 1, 0, 3]), mb(1, 0x83, [2])]
    bad = bytearray(mb(1, 4, [2, 0, 7]))
    bad[3] ^= 0x01                                                 # corrupt a data byte, CRC stays
    frames.append(bytes(bad))
    st, _ = SS.uart_stream(frames, BAUD, pause_bits=120)
    r = np.random.default_rng(3)
    s0, s1 = st.truth[0]["t0"] - 45 * BIT, st.truth[3]["t0"] - 45 * BIT
    n0 = int((st.truth[2]["t1"] + 45 * BIT - s0) / PERIOD)                     # record A ends 45 bit times after frame 2
    res = stitch.stitch_records([st.record(s0, PERIOD, r, n0), st.record(s1, PERIOD, r, 5000)], "uart")
    assert res.params["uart_mode"] == "frames"
    comp = [t for t in res.telegrams if t.status == "complete"]
    lay = {bytes.fromhex(t.fields["bytes"]): t for t in comp}
    assert frames[0] in lay and "crc16 ok" in lay[frames[0]].check
    assert lay[frames[0]].layers[0]["layer"] == "modbus" and "Read Holding Registers" in lay[frames[0]].layers[0]["summary"]
    assert frames[1] in lay and "response" in lay[frames[1]].layers[0]["summary"]
    assert frames[2] in lay and "Write Single Register" in lay[frames[2]].layers[0]["summary"]
    assert frames[3] in lay and "exception" in lay[frames[3]].layers[0]["summary"]
    assert frames[4] in lay and "crc16 bad" in lay[frames[4]].layers[0]["check"]
    assert "crc16 bad" in lay[frames[4]].check or lay[frames[4]].layers[0]["crc"] == "bad"


def test_uart_at_layer():
    lines = [b"AT\r\n", b"AT+CSQ?\r\n", b"+CSQ: 23,99\r\n", b"OK\r\n", b"AT+CWJAP=\"x\",\"y\"\r\n", b"ERROR\r\n"]
    st, _ = SS.uart_stream(lines, 19200, pause_bits=60)
    recs = SS.cut(st, [0.0], 5000.0, seed=3, n=20000)
    res = stitch.stitch_records(recs, "uart")
    forms = [(t.layers[0]["detail"]["kind"], t.layers[0]["detail"]["form"]) for t in res.telegrams if t.layers]
    assert forms == [("command", "attention"), ("command", "query"), ("response", "info"), ("response", "ok"),
                     ("command", "set"), ("response", "error")]


# CAN
CAN_PERIOD = 500.0


def can_frames(n):
    return [(0x100 + (k % 4), bytes([k % 256, 0x11, 0x22, (k * 3) % 256])) for k in range(n)]


def can_cut(first=0.3e6, count=8, gaps=(3e6, 5e6, 1.2e6), frames=150, seed=2):
    st = SS.can_stream(can_frames(frames), 500000, idle_bits=20)
    starts = SS.plan(first, count, CAN_PERIOD, list(gaps))
    return st, starts, SS.cut(st, starts, CAN_PERIOD, seed=seed)


def can_must(st, starts, period, bit=2000.0):
    must = set()
    for ws in starts:
        we = ws + N * period
        for f in st.truth:
            if f["t0"] >= ws + 12 * bit and f["t1"] <= we - 2 * bit:
                must.add((f["id"], f["data"]))
    return must


@pytest.mark.parametrize("first,gaps", [(0.3e6, (3e6, 5e6, 1.2e6)), (0.9e6, (0.2e6,)), (1.7e6, (7.7e6, 0.5e6))])
def test_can_cut_invariants(first, gaps):
    st, starts, recs = can_cut(first, 8, gaps)
    res = stitch.stitch_records(recs, "can")
    assert res.protocol == "can" and res.params["bitrate"] == 500000
    truth = {(f["id"], f["data"]) for f in st.truth}
    ok = [(t.fields["id"], bytes.fromhex(t.fields["data"])) for t in res.telegrams if t.status == "complete" and t.fields["crc_ok"]]
    assert len(ok) == len(set(ok)), "a frame was counted twice"
    assert set(ok) <= truth
    must = can_must(st, starts, CAN_PERIOD)
    assert must and must <= set(ok), f"lost {sorted(must - set(ok))}"
    for t in res.telegrams:
        if t.status == "partial" and t.fields["id"] is not None:
            assert t.fields["id"] in {f["id"] for f in st.truth}
    # ordering and time stamps lie inside the record windows
    ts = [t.t_ms for t in res.telegrams]
    assert ts == sorted(ts)
    for t in res.telegrams:
        w0, w1 = res.records[t.record]["t0_ms"], res.records[t.record]["t1_ms"]
        assert w0 - 1e-6 <= t.t_ms <= w1 + 1e-6


def test_can_frame_times_match_the_truth():
    st, starts, recs = can_cut()
    res = stitch.stitch_records(recs, "can")
    by = {(f["id"], f["data"]): f for f in st.truth}
    for t in res.telegrams:
        if t.status == "complete" and t.fields["crc_ok"]:
            f = by[(t.fields["id"], bytes.fromhex(t.fields["data"]))]
            assert abs(t.t_ms - ms(f["t0"])) < 2 * 2e-3        # within two bit times


def test_can_diff_to_previous_same_id():
    st, starts, recs = can_cut(0.3e6, 8)
    res = stitch.stitch_records(recs, "can")
    last = {}
    n_diff = 0
    for t in res.telegrams:
        if t.status != "complete" or not t.fields["crc_ok"]:
            continue
        key = t.fields["id"]
        data = bytes.fromhex(t.fields["data"])
        if key not in last:
            assert t.diff == {"first": True}
        else:
            prev_t, prev = last[key]
            exp = [i for i in range(4) if data[i] != prev[i]]
            assert t.diff["changed_bytes"] == exp and t.diff["prev_data"] == prev.hex()
            assert t.diff["unseen_gap_between"] == (prev_t.record != t.record)
            assert t.diff["dt_ms"] == pytest.approx(t.t_ms - prev_t.t_ms)
            n_diff += 1
        last[key] = (t, data)
    assert n_diff >= 3 and any(t.diff and t.diff.get("unseen_gap_between") for t in res.telegrams)


def test_can_signal_names_from_json_list():
    db = stack.CanDb.load(DATA / "can_db_demo.json")
    st, starts, recs = can_cut(0.3e6, 4)
    res = stitch.stitch_records(recs, "can", can_db=DATA / "can_db_demo.json")
    named = [t for t in res.telegrams if t.layers]
    assert named and named[0].layers[0]["layer"] == "can-db"
    first = next(t for t in res.telegrams if t.status == "complete" and t.fields["id"] == 0x100)
    dec = first.layers[0]["detail"]
    assert dec["name"] == "ENGINE_STATUS"
    d = bytes.fromhex(first.fields["data"])
    sig = {s["name"]: s for s in dec["signals"]}
    assert sig["counter"]["value"] == d[0] and sig["rpm"]["value"] == pytest.approx(((d[2] << 8) | d[1]) * 0.25)
    assert "ENGINE_STATUS:" in first.layers[0]["summary"]
    assert db.decode(0x999, b"\x00") is None
    res2 = stitch.stitch_records(recs, "can", can_db=json.loads((DATA / "can_db_demo.json").read_text()))
    assert [t.layers for t in res2.telegrams] == [t.layers for t in res.telegrams]


def test_can_db_bit_layouts():
    db = stack.CanDb.from_obj({"0x10": {"name": "M", "signals": [
        {"name": "le", "start": 4, "length": 12, "byte_order": "little", "factor": 0.1, "offset": -5, "unit": "V"},
        {"name": "be", "start": 0, "length": 8, "byte_order": "big"},
        {"name": "s", "start": 16, "length": 8, "byte_order": "little", "signed": True},
        {"name": "mode", "start": 24, "length": 2, "values": {"1": "run"}},
        {"name": "far", "start": 40, "length": 8}]}, "0x18FF0001x": {"name": "EXT"}})
    d = db.decode(0x10, bytes([0xAB, 0xCD, 0xFE, 0x01]))
    s = {x["name"]: x for x in d["signals"]}
    assert s["le"]["raw"] == 0xCDA and s["le"]["value"] == pytest.approx(0xCDA * 0.1 - 5) and s["le"]["unit"] == "V"
    assert s["be"]["raw"] == 0xAB and s["s"]["raw"] == -2 and s["mode"]["label"] == "run"
    assert d["missing"] == ["far"]
    assert db.decode(0x18FF0001, b"", True)["name"] == "EXT" and db.decode(0x18FF0001, b"", False) is None
    assert stack.can_text(d).startswith("M: le=")


def test_can_duplicates_and_shuffle_change_nothing():
    st, starts, recs = can_cut(0.3e6, 6)
    a = stitch.stitch_records(recs, "can")
    shuffled = [recs[i] for i in (3, 0, 5, 1, 1, 4, 2, 0, 5)]
    b = stitch.stitch_records(shuffled, "can")
    assert b.duplicates_dropped == 3
    assert [(t.kind, round(t.t_ms, 6), t.text, t.status) for t in a.telegrams] == \
           [(t.kind, round(t.t_ms, 6), t.text, t.status) for t in b.telegrams]
    assert a.coverage["seen_pct"] == b.coverage["seen_pct"] and len(a.gaps) == len(b.gaps)


def test_can_auto_protocol_and_partial_frames_not_joined():
    st, starts, recs = can_cut(0.3e6, 5)
    res = stitch.stitch_records(recs, "auto")
    assert res.protocol == "can" and res.source == "ch1"
    assert not any(t.joined for t in res.telegrams)
    assert res.n_partial >= 1 and any("record ends inside the frame" in " ".join(t.reasons) for t in res.telegrams)


def test_can_bad_crc_reported():
    frames = [(0x200, b"\x01\x02\x03", {}), (0x201, b"\x04\x05", {"bad_crc": True}), (0x202, b"\x06", {})]
    st = SS.can_stream(frames, 500000)
    res = stitch.stitch_records(SS.cut(st, [0.0], CAN_PERIOD, seed=1), "can")
    checks = {t.fields["id"]: t.check for t in res.telegrams}
    assert checks[0x200].startswith("crc15 ok") and checks[0x201].startswith("crc15 bad") and checks[0x202].startswith("crc15 ok")


def test_can_pair_differential_source():
    from analysis_synth import can_record, rng
    r = rng(4)
    h, l = can_record([(0x321, b"\xAA\xBB")], 500000, 500.0, t0_ns=10000.0, r=r, differential=True)
    recs = [{"ch1": h, "ch2": l, "period_ns": 500.0, "t_ms": 5.0}]
    res = stitch.stitch_records(recs, "can", channel="pair")
    assert res.source == "pair" and [t.fields["id"] for t in res.telegrams if t.status == "complete"] == [0x321]


# DMX
DMX_PERIOD = 1000.0


def dmx_universe(nframes=8, nslots=512):
    return [[(i * 7 + f * 13 + 3) % 256 for i in range(nslots)] for f in range(nframes)]


def check_universe(res, st):
    """Every merged slot equals the truth value of the frame it was seen in, at the right slot time."""
    u = res.universe
    n = 0
    for k in range(u["n_slots"]):
        v = u["value"][k]
        if v is None:
            assert u["t_ms"][k] is None and u["age_ms"][k] is None
            continue
        n += 1
        t = u["t_ms"][k]
        fr = [f for f in st.truth if ms(f["t0"]) - 0.05 <= t <= ms(f["t1"]) + 0.05]
        assert len(fr) == 1, f"slot {k + 1}: time {t} in no frame"
        f = fr[0]
        assert f["slots"][k] == v, f"slot {k + 1}"
        assert abs(t - ms(f["slot_t"][k])) < 0.06, f"slot {k + 1} time"          # one slot = 44 us
        assert u["age_ms"][k] == pytest.approx(u["age_ref_ms"] - t) and u["age_ms"][k] >= 0
    assert n == u["n_seen"]
    return n


def test_dmx_universe_merged_from_many_records():
    st = SS.dmx_stream(dmx_universe(8))
    starts = SS.plan(0.5e6, 30, DMX_PERIOD, [4e6, 6.1e6, 2.3e6])
    recs = SS.cut(st, starts, DMX_PERIOD, seed=2)
    res = stitch.stitch_records(recs, "dmx", dmx_slots=512)
    assert res.protocol == "dmx"
    seen = check_universe(res, st)
    assert 150 < seen <= 512
    assert res.universe["frame_slots"] == 512 and len(res.universe["value"]) == 512
    # a record that holds only slots (no break) is listed, not placed
    assert res.universe["unanchored"] and all("record" in x for x in res.universe["unanchored"])
    # without the slot count and without a frame from break to break the tails are not placed (but nothing wrong is)
    res0 = stitch.stitch_records(recs, "dmx")
    n0 = check_universe(res0, st)
    assert res0.universe["frame_slots"] is None and n0 < seen
    assert any("frame length unknown" in n for n in res0.notes)


def test_dmx_tail_fragments_are_anchored_by_the_next_break():
    st = SS.dmx_stream(dmx_universe(3))
    f1 = st.truth[1]
    # a record that ends 1.5 ms after the break of frame 2 starts: it holds the last ~25 slots of frame 1 and the break
    t_end = st.truth[2]["t0"] + 1.5e6
    recs = SS.cut(st, [t_end - N * DMX_PERIOD], DMX_PERIOD, seed=3)
    res = stitch.stitch_records(recs, "dmx", dmx_slots=512)
    tail = [t for t in res.telegrams if t.fields.get("tail")]
    assert len(tail) == 1 and tail[0].status == "partial"
    first = tail[0].fields["first_slot"]
    assert tail[0].fields["slots"] == f1["slots"][first - 1:512]
    assert 512 - first + 1 >= 40
    check_universe(res, st)


def test_dmx_frame_length_learned_from_complete_frames():
    frames = [[(i * 5 + f) % 256 for i in range(24)] for f in range(40)]
    st = SS.dmx_stream(frames)                                   # 24 slots: 1.1 ms per frame, several per record
    starts = SS.plan(0.2e6, 6, DMX_PERIOD, [3.3e6, 1.9e6])
    res = stitch.stitch_records(SS.cut(st, starts, DMX_PERIOD, seed=4), "dmx")
    assert res.universe["frame_slots"] == 24
    comp = [t for t in res.telegrams if t.status == "complete"]
    assert comp and all(t.fields["n_slots"] == 24 and t.check == "slots ok" for t in comp)
    assert res.universe["n_seen"] == 24
    fr = {tuple(f["slots"]) for f in st.truth}
    assert all(tuple(t.fields["slots"]) in fr for t in comp)
    assert len(comp) == len({tuple(t.fields["slots"]) for t in comp})        # every frame once
    check_universe(res, st)


def test_dmx_slots_only_record_is_listed_not_placed():
    st = SS.dmx_stream(dmx_universe(1))
    f = st.truth[0]
    start = f["slot_t"][100]                                     # inside the frame, no break in the record
    res = stitch.stitch_records(SS.cut(st, [start], DMX_PERIOD, seed=1), "dmx", dmx_slots=512)
    assert res.universe["n_seen"] == 0 and len(res.universe["unanchored"]) == 1
    t = res.telegrams[0]
    assert t.status == "partial" and "slot numbers unknown" in t.reasons[0]


def test_dmx_too_slow_sample_period_is_reported():
    st = SS.dmx_stream(dmx_universe(1, 8))
    res = stitch.stitch_records(SS.cut(st, [0.0], 2000.0, seed=1), "dmx")
    assert res.telegrams == [] and any("1.3 us" in n for n in res.records[0]["notes"])


# WS2812
WS_PERIOD = 100.0


def strip_frames(nled, nframes, seed=1):
    r = np.random.default_rng(seed)
    base = [tuple(int(x) for x in r.integers(0, 256, 3)) for _ in range(nled)]
    out = []
    for f in range(nframes):
        out.append([((p[0] + 17 * f) % 256, (p[1] + 5 * f) % 256, p[2]) for p in base])
    return out


def check_pixels(res, st, nled):
    px = res.pixels
    for p in px["leds"]:
        t = p["t_ms"]
        fr = [f for f in st.truth if ms(f["t0"]) - 0.002 <= t <= ms(f["t1"]) + 0.002]
        assert len(fr) == 1
        assert (p["r"], p["g"], p["b"]) == fr[0]["pixels"][p["led"]], f"LED {p['led']}"
        assert 0 <= p["led"] < nled and p["age_ms"] >= 0
    leds = [p["led"] for p in px["leds"]]
    assert leds == sorted(set(leds))
    return len(leds)


def test_ws2812_strip_longer_than_a_record():
    frames = strip_frames(60, 12)
    st = SS.ws_stream(frames)                                    # 60 LEDs = 1.8 ms; a record holds 13
    starts = SS.plan(0.0, 36, WS_PERIOD, [0.2e6, 0.35e6, 0.05e6])
    res = stitch.stitch_records(SS.cut(st, starts, WS_PERIOD, seed=2), "ws2812", leds=60)
    assert res.protocol == "ws2812" and res.pixels["n_leds"] == 60
    n = check_pixels(res, st, 60)
    assert n >= 15
    assert res.pixels["unanchored"], "frames without any reset in the record are listed, not placed"
    assert any(t.fields.get("first_led", 0) > 0 and t.status == "partial" for t in res.telegrams)
    # without the strip length the tail fragments are not placed
    res0 = stitch.stitch_records(SS.cut(st, starts, WS_PERIOD, seed=2), "ws2812")
    n0 = check_pixels(res0, st, 60)
    assert res0.pixels["n_leds"] is None and n0 < n and any("strip length unknown" in x for x in res0.notes)


def test_ws2812_short_strip_learns_its_length_and_frames_are_complete_once():
    frames = strip_frames(8, 30)
    st = SS.ws_stream(frames)                                    # 8 LEDs = 0.24 ms + 80 us reset: many frames per record
    starts = SS.plan(0.1e6, 5, WS_PERIOD, [2.3e6, 0.7e6])
    res = stitch.stitch_records(SS.cut(st, starts, WS_PERIOD, seed=3), "ws2812")
    assert res.pixels["n_leds"] == 8
    comp = [t for t in res.telegrams if t.status == "complete"]
    assert comp
    fr = {tuple(map(tuple, f["pixels"])) for f in st.truth}
    got = [tuple(map(tuple, t.fields["pixels"])) for t in comp]
    assert set(got) <= fr and len(got) == len(set(got))
    assert check_pixels(res, st, 8) == 8


def test_ws2812_order_option():
    st = SS.ws_stream([[(10, 20, 30), (40, 50, 60)]])
    res = stitch.stitch_records(SS.cut(st, [0.0], WS_PERIOD, seed=1), "ws2812", order="GRB")
    assert [(p["r"], p["g"], p["b"]) for p in res.pixels["leds"]] == [(10, 20, 30), (40, 50, 60)]
    res = stitch.stitch_records(SS.cut(st, [0.0], WS_PERIOD, seed=1), "ws2812", order="RGB")
    assert [(p["r"], p["g"], p["b"]) for p in res.pixels["leds"]] == [(20, 10, 30), (50, 40, 60)]


# I2C, SPI
def test_i2c_cut_invariants_and_names():
    tx = [(0x48, 1, [0x1A, k], True, [True, False]) if k % 2 else (0x3C, 0, [0x00, k, 0xAF], True, [True] * 3) for k in range(60)]
    tx += [(0x68, 0, [0x75], True, [True]) for _ in range(0)]
    st = SS.i2c_stream(tx)
    period = 1000.0
    starts = SS.plan(0.1e6, 8, period, [3e6, 5e6, 1.2e6])
    res = stitch.stitch_records(SS.cut(st, starts, period, seed=2), "i2c")
    assert res.protocol == "i2c"
    comp = [(t.fields["addr"], tuple(t.fields["data"])) for t in res.telegrams if t.status == "complete"]
    assert len(comp) == len(set(comp))
    truth = {(x["addr"], tuple(x["data"])) for x in st.truth}
    assert set(comp) <= truth
    must = set()
    for ws in starts:
        for x in st.truth:
            if x["t0"] >= ws + 30e3 and x["t1"] <= ws + N * period - 10e3:
                must.add((x["addr"], tuple(x["data"])))
    assert must and must <= set(comp)
    names = {t.fields["addr"]: t.layers[0]["summary"] for t in res.telegrams if t.layers}
    assert "OLED" in names[0x3C] and "temperature" in names[0x48]
    r48 = next(t for t in res.telegrams if t.fields.get("addr") == 0x48 and t.status == "complete")
    assert r48.check == "ack ok" and "if LM75/TMP102" in r48.layers[0]["summary"]      # master NAK on the last read byte is normal
    w = next(t for t in res.telegrams if t.fields.get("addr") == 0x3C)
    assert w.fields["rw"] == "W"


def test_i2c_names_table():
    assert "temperature" in stack.i2c_name(0x48) and "BME280" in stack.i2c_name(0x76) and stack.i2c_name(0x7A) == "reserved address"
    assert stack.i2c_name(0x33) is None and stack.i2c_name(0) == "general call"
    stack.register_i2c_device(0x33, "my sensor")
    try:
        assert stack.i2c_name(0x33) == "my sensor"
    finally:
        stack._I2C_USER.pop(0x33)
    a = stack.i2c_annotate(0x48, 1, [0x19, 0x00])
    assert "25.00 C" in a["note"]
    assert stack.i2c_annotate(0x48, 1, [0xE7, 0x00])["note"].endswith("-25.00 C")


def test_i2c_nak_address_and_cut_transaction():
    tx = [(0x50, 0, [1, 2], False, [False, False]), (0x3C, 0, [0x10, 0x20, 0x30], True, [True] * 3)]
    st = SS.i2c_stream(tx)
    period = 1000.0
    # the record ends inside the second transaction
    t_end = st.truth[1]["t0"] + 0.8 * (st.truth[1]["t1"] - st.truth[1]["t0"])
    res = stitch.stitch_records(SS.cut(st, [t_end - N * period], period, seed=1), "i2c")
    first = res.telegrams[0]
    assert first.fields["addr"] == 0x50 and first.check.startswith("address NAK") and first.status == "complete"
    last = res.telegrams[-1]
    assert last.fields["addr"] == 0x3C and last.status == "partial" and "STOP" in last.reasons[0]


def test_spi_bursts_are_listed_per_record():
    from analysis_synth import spi_record
    recs = []
    sets = [[0x9F, 0x12, 0x34, 0xA5], [0x01, 0x02, 0x03, 0x04], [0xDE, 0xAD, 0xBE, 0xEF]]
    for i, w in enumerate(sets):
        clk, dat = spi_record(w, 1e6, 100.0, mode=0, t0_ns=60e3, r=np.random.default_rng(i))
        recs.append({"ch1": clk, "ch2": dat, "period_ns": 100.0, "t_ms": 10.0 + 25 * i})
    res = stitch.stitch_records(recs, "spi")
    assert res.protocol == "spi"
    flat = [bytes(w) for w in sets]
    for ri in range(3):                                          # one burst per word (clock pauses between them); all bytes in order
        got = b"".join(bytes.fromhex(t.fields["bytes"]) for t in res.telegrams if t.record == ri and t.status == "complete")
        assert got == bytes(sets[ri]), (ri, got.hex())
    assert len(res.gaps) == 2 and res.coverage["seen_pct"] < 100


# misc
def test_result_dict_is_json_and_text_renders():
    st, starts, recs = can_cut(0.3e6, 4)
    res = stitch.stitch_records(recs, "can")
    from opentrace._json import dumps
    d = json.loads(dumps(res.to_dict()))
    assert d["protocol"] == "can" and d["n_records"] == 4 and d["coverage"]["gaps"] == 3
    assert d["n_telegrams"] == len(d["telegrams"]) == d["n_complete"] + d["n_partial"]
    assert {"id", "kind", "t_ms", "record", "status", "check", "text", "hex", "diff"} <= set(d["telegrams"][0])
    txt = res.text()
    assert "coverage:" in txt and "unseen gap after record 0" in txt
    assert len(res.to_dict(max_telegrams=3)["telegrams"]) == 3
    assert [r["index"] for r in d["records"]] == [0, 1, 2, 3] and all("head" in r and "tail" in r for r in d["records"])


def test_records_with_different_baud_rates_are_not_joined():
    st1, _ = SS.uart_stream([b"AT+CGMR\r\n"], 9600, pause_bits=200, char_gap_bits=20)
    st2, _ = SS.uart_stream([b"AT+CGMR\r\n"], 19200, pause_bits=200, char_gap_bits=20)
    c1, c2 = st1.truth[0]["chars"], st2.truth[0]["chars"]
    b1, b2 = 1e9 / 9600, 1e9 / 19200
    ra = SS.cut(st1, [c1[3][0] + 24 * b1 - N * 10000.0], 10000.0, seed=1)
    rb = SS.cut(st2, [c2[5][0] - 24 * b2], 10000.0, seed=1)
    rb[0]["t_ms"] += ra[0]["t_ms"]
    res = stitch.stitch_records(ra + rb, "uart")
    assert not any(t.joined for t in res.telegrams)


def test_idle_records_between_do_not_join_telegrams():
    msg = b"AT+CGMR=1,2\r\n"
    st, _ = SS.uart_stream([msg], BAUD, pause_bits=400, char_gap_bits=20)
    ch = st.truth[0]["chars"]
    a = SS.cut(st, [ch[3][0] + 10 * BIT + 14 * BIT - N * PERIOD], PERIOD, seed=1)
    b = SS.cut(st, [ch[7][0] - 14 * BIT], PERIOD, seed=1)
    mid = flat_record(a[0]["t_ms"] + 10.0 + 40.64)
    mid["ch1"] = np.full(N, 45, dtype=np.int8)
    b[0]["t_ms"] = mid["t_ms"] + 8.0 + 40.64
    assert any(t.joined for t in stitch.stitch_records(a + [dict(b[0], t_ms=a[0]["t_ms"] + 8.0 + 40.64)], "uart").telegrams)
    res = stitch.stitch_records(a + [mid] + b, "uart")
    assert not any(t.joined for t in res.telegrams)            # an unseen record in between: the neighbours are not adjacent
