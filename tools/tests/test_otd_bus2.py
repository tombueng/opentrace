"""LIN, Modbus RTU and CAN FD: recognition (detect.c), bus view decoders (busdec.c) and the host simulation sources (hw_sim.c).
* synthetic records of bus2_synth.py through detect_host (card: protocol, rate, core information, checksum / CRC state) and busview_host
  (events, cells, flags, the curve rebuilt from the events)
* negative cases: random bytes, text on a UART, classic CAN stays CAN, a wrong CRC / checksum is marked, a bad identifier parity gives no LIN card
* host simulation sources lin / modbus / canfd (same signal on both channels, CH2 = "same") become sure and open the bus view
Needs gcc and make; the simulation tests also need ui_build/bg.raw (tools/ui_assets.py)."""
import json
import subprocess
import time

import numpy as np
import pytest

import analysis_synth as syn
import bus2_synth as b2
import detect_harness as oc
from test_otd_busview import EK, FL_ERR, FL_NACK, FL_READ, harness as bv_harness, recon_error, sim, state  # noqa: F401
from test_otd_host import ASSETS, OTD_DIR, binary, pytestmark  # noqa: F401
from test_otd_ui import spawn, wait_for  # noqa: F401

EK.update(LIN_BREAK=22, LIN_SYNC=23, LIN_PID=24, LIN_DATA=25, LIN_CHK=26, MB_ADDR=27, MB_FUNC=28, MB_DATA=29, MB_CRC=30)
DK = dict(UART=10, CAN=11, LIN=17, MODBUS=18, CANFD=19)
CTRL_FD, CTRL_BRS, CTRL_ESI = 0x100, 0x200, 0x400
FL_PART = 128


@pytest.fixture(scope="module")
def det():
    try:
        oc.build_harness()
    except Exception as exc:                                       # noqa: BLE001
        pytest.skip(f"cannot build detect_host: {exc}")


@pytest.fixture
def card(det, tmp_path):
    def run(x, period, x2=None, **kw):
        r = oc.run_c(x, x if x2 is None else x2, period, tmp_path, **kw)      # CH2 carries the same line (same rate)
        return r["cards"]
    return run


@pytest.fixture
def decode(bv_harness, tmp_path):
    def run(x, period, kind=0):
        p1 = tmp_path / "a.raw"
        np.asarray(x, dtype=np.int8).tofile(p1)
        out = subprocess.run([str(bv_harness), str(int(period)), str(p1), str(p1), str(kind)], capture_output=True, text=True, check=True).stdout
        j = json.loads(out)
        j["events"] = [dict(zip(("kind", "s", "e", "v", "flags", "msg", "idx", "lane", "nb"), e)) for e in j.pop("ev", [])]
        return j
    return run


def of(j, kind):
    return [e for e in j["events"] if e["kind"] == EK[kind]]


def top(cards, kind):
    return next((c for c in cards if c["kind"] == kind), None)


# LIN
def test_lin_card_rate_id_checksum(card):
    x = b2.lin_record([(0x23, [1, 2, 3, 4], {}), (0x10, [9, 8], {})], 19200, 2000, r=syn.rng(1))
    cards = card(x, 2000)
    c = cards[0]
    assert c["kind"] == DK["LIN"] and c["valid"] == 1 and c["rate"] == 19200 and c["id"] == 0x23, c
    assert c["title"].startswith("LIN 19200 Bd ID 0x23") and "enhanced ok" in c["l1"], c
    assert c["conf"] >= 90
    assert top(cards, DK["UART"]) is None or top(cards, DK["UART"])["rank"] < c["rank"]


def test_lin_classic_checksum_for_diagnostic_id_and_other_baud(card):
    x = b2.lin_record([(0x3C, [0, 1, 2, 3, 4, 5, 6, 7], {})], 9600, 4000, r=syn.rng(2))
    c = card(x, 4000)[0]
    assert c["kind"] == DK["LIN"] and c["rate"] == 9600 and c["id"] == 0x3C and "classic ok" in c["l1"], c
    x = b2.lin_record([(0x05, [7, 7], {}), (0x06, [1], {})], 10417, 2000, r=syn.rng(3))
    c = card(x, 2000)[0]
    assert c["kind"] == DK["LIN"] and c["rate"] == 10417, c


def test_lin_wrong_checksum_is_marked(card, decode):
    x = b2.lin_record([(0x12, [5, 6, 7], {"bad_chk": True}), (0x13, [1], {"bad_chk": True})], 19200, 2000, r=syn.rng(4))
    c = card(x, 2000)[0]
    assert c["kind"] == DK["LIN"] and "CHK BAD" in c["l1"] and "BAD" in c["l2"], c
    assert c["conf"] < 90                                          # the header is certain, the response is not verified
    j = decode(x, 2000, DK["LIN"])
    chk = of(j, "LIN_CHK")
    assert chk and all(e["flags"] & FL_ERR for e in chk) and j["nerr"] >= 1


def test_lin_header_only_and_parity_error(card, decode):
    c = card(b2.lin_record([(0x10, None), (0x11, None), (0x12, None)], 19200, 2000, r=syn.rng(5)), 2000)[0]
    assert c["kind"] == DK["LIN"] and c["id"] == 0x10 and c["conf"] >= 60, c
    bad = b2.lin_record([(0x10, None, {"bad_parity": True})], 19200, 2000, r=syn.rng(6))
    assert top(card(bad, 2000), DK["LIN"]) is None, "a header with a wrong ID parity is no LIN card"
    mixed = b2.lin_record([(0x10, [1], {}), (0x11, None, {"bad_parity": True})], 19200, 2000, r=syn.rng(6))
    j = decode(mixed, 2000, DK["LIN"])
    assert [bool(e["flags"] & FL_ERR) for e in of(j, "LIN_PID")] == [False, True], "the view flags the wrong parity"


def test_lin_events_cells_and_curve(decode):
    x = b2.lin_record([(0x23, [0x11, 0x22, 0x33], {}), (0x2A, [0xAA], {})], 19200, 2000, r=syn.rng(7))
    j = decode(x, 2000, DK["LIN"])
    assert j["bus"] == DK["LIN"] and j["ok"] and j["nerr"] == 0
    assert [e["v"] & 63 for e in of(j, "LIN_PID")] == [0x23, 0x2A]
    assert [e["v"] for e in of(j, "LIN_DATA")] == [0x11, 0x22, 0x33, 0xAA]
    assert all(e["v"] == 0x55 and e["nb"] == 10 for e in of(j, "LIN_SYNC"))
    assert all(14 <= e["v"] <= 15 for e in of(j, "LIN_BREAK")) or all(e["v"] in (13, 14) for e in of(j, "LIN_BREAK"))
    assert all(e["flags"] & FL_READ for e in of(j, "LIN_CHK")), "enhanced checksum is flagged"
    assert j["nmsg"] == 2
    assert recon_error(j) < 0.03, j["recon"]


# Modbus RTU
REQ = b2.modbus_frame([1, 3, 0, 0, 0, 2])
RSP = b2.modbus_frame([1, 3, 4, 0, 10, 0, 20])


def test_modbus_card_baud_format_address_function(card):
    x = b2.modbus_record([REQ, RSP, REQ], 9600, 10000, r=syn.rng(10))
    cards = card(x, 10000)
    c = cards[0]
    assert c["kind"] == DK["MODBUS"] and c["valid"] == 1 and c["rate"] == 9600 and c["id"] == 1, c
    assert c["title"] == "Modbus 9600 Bd 8E1: addr 1 fn 3" and "01 03" in c["l1"] and "CRC ok" in c["l2"] and "BAD" not in c["l2"], c
    assert top(cards, DK["UART"]) is None or top(cards, DK["UART"])["rank"] < c["rank"], "the UART card must not outrank the Modbus card"
    x = b2.modbus_record([b2.modbus_frame([17, 16, 0, 1, 0, 1, 2, 0, 5]), b2.modbus_frame([17, 16, 0, 1, 0, 1])], 19200, 4000, parity="N", stop=2, r=syn.rng(11))
    c = card(x, 4000)[0]
    assert c["kind"] == DK["MODBUS"] and c["id"] == 17 and "19200 Bd 8N2" in c["title"] and "fn 16" in c["title"], c


def test_modbus_wrong_crc_is_marked(card, decode):
    x = b2.modbus_record([REQ, b2.modbus_frame([1, 3, 4, 0, 10, 0, 20], bad_crc=True), REQ], 19200, 10000, r=syn.rng(12))
    c = card(x, 10000)[0]
    assert c["kind"] == DK["MODBUS"] and "CRC BAD" in c["l2"] and "2 CRC ok" in c["l2"], c
    j = decode(x, 10000, DK["MODBUS"])
    crc = of(j, "MB_CRC")
    assert [bool(e["flags"] & FL_ERR) for e in crc] == [False, True, False]
    assert j["nerr"] == 1
    # only wrong CRCs: still Modbus by structure (address, function, length), not by the CRC
    x = b2.modbus_record([b2.modbus_frame([1, 3, 0, 0, 0, 2], bad_crc=True)] * 3, 9600, 10000, r=syn.rng(13))
    cards = card(x, 10000)
    c = top(cards, DK["MODBUS"])
    assert c and c["conf"] <= 75 and "CRC BAD" in c["l2"], cards[:2]
    assert cards[0]["kind"] == DK["MODBUS"], "the UART card is derated behind it"


def test_modbus_rs485_pair_and_events(card, decode):
    a, b = b2.modbus_record([REQ, RSP], 9600, 10000, differential=True, r=syn.rng(14))
    cards = card(a, 10000, b)
    assert cards[0]["kind"] == DK["MODBUS"] and cards[0]["src"] == 2 and "RS-485" in cards[0]["title"], cards[0]
    j = decode(b2.modbus_record([REQ, RSP], 9600, 10000, r=syn.rng(15)), 10000, DK["MODBUS"])
    assert j["bus"] == DK["MODBUS"] and j["ok"] and j["nerr"] == 0 and j["nmsg"] == 2
    assert [e["v"] for e in of(j, "MB_ADDR")] == [1, 1] and [e["v"] for e in of(j, "MB_FUNC")] == [3, 3]
    assert [e["v"] for e in of(j, "MB_CRC")] == [REQ[-2] | REQ[-1] << 8, RSP[-2] | RSP[-1] << 8]
    assert [e["v"] for e in of(j, "MB_DATA") if e["msg"] == 1] == [4, 0, 10, 0, 20]
    assert all(e["nb"] == 22 for e in of(j, "MB_CRC")), "two characters of 11 cells"
    assert recon_error(j) < 0.03, j["recon"]


def test_random_bytes_are_no_modbus_no_lin(card):
    r = syn.rng(20)
    for seed in range(6):
        data = list(syn.rng(100 + seed).integers(0, 256, 40))
        x = syn.uart_record(bytes(data), 9600, 10000, parity="E", r=r)
        cards = card(x, 10000)
        assert top(cards, DK["MODBUS"]) is None and top(cards, DK["LIN"]) is None and top(cards, DK["CANFD"]) is None, (seed, cards[:3])
    # random bytes in random short frames separated by gaps: no frame passes address + function + length + CRC
    rr = syn.rng(21)
    frames = [list(rr.integers(0, 256, int(rr.integers(4, 12)))) for _ in range(5)]
    x = b2.modbus_record(frames, 9600, 10000, r=r)
    cards = card(x, 10000)
    assert top(cards, DK["MODBUS"]) is None, cards[:3]


def test_plain_text_stays_uart_and_classic_can_stays_can(card):
    x = syn.uart_record("Hello OpenTrace", 115200, 200, r=syn.rng(30), idle_before=30)
    c = card(x, 200)[0]
    assert c["kind"] == DK["UART"] and c["rate"] == 115200, c
    x = syn.can_record([(0x2B0, list(range(8))), (0x123, [0xAA, 0x55])], 500000, 200, r=syn.rng(31), idle_bits=20)
    cards = card(x, 200)
    assert cards[0]["kind"] == DK["CAN"] and cards[0]["valid"] == 1, cards[0]
    assert all(c["kind"] != DK["CANFD"] for c in cards)
    x = syn.uart_record("OTD:42\r\n", 9600, 2000, parity="E", r=syn.rng(32), idle_before=30)
    cards = card(x, 2000)
    assert cards[0]["kind"] == DK["UART"] and top(cards, DK["MODBUS"]) is None


# CAN FD
def test_canfd_card_rates_id_and_crc(card):
    x = b2.canfd_record([(0x123, list(range(1, 9)))], 500000, 2000000, 40, r=syn.rng(40))
    cards = card(x, 40)
    c = cards[0]
    assert c["kind"] == DK["CANFD"] and c["valid"] == 1 and c["rate"] == 500000 and c["rate2"] == 2000000 and c["id"] == 0x123, c
    assert c["title"] == "CAN FD 500k/2M ID 0x123" and "CRC ok" in c["l2"] and "01 02 03" in c["l1"], c
    assert all(k["kind"] != DK["CAN"] or k["rank"] < c["rank"] for k in cards), "the classic CAN card does not outrank the FD card"


@pytest.mark.parametrize("nom,dat,period,ident,kw,n", [
    (1000000, 5000000, 40, 0x1ABCDEF, {"ext": True}, 20),        # 29 bit ID, 21 bit CRC (> 16 bytes)
    (500000, 2000000, 100, 0x7FF, {}, 4),
    (250000, 1000000, 100, 0x001, {}, 3),
    (500000, 500000, 100, 0x42, {"brs": False}, 5),               # no bit rate switch
])
def test_canfd_variants(card, nom, dat, period, ident, kw, n):
    x = b2.canfd_record([(ident, [(i * 37 + 5) & 255 for i in range(n)] if n in b2.FD_LEN else [0] * 8, kw)], nom, dat, period, r=syn.rng(41))
    c = card(x, period)[0]
    assert c["kind"] == DK["CANFD"] and c["rate"] == nom and c["id"] == ident and "CRC ok" in c["l2"], c
    assert c["rate2"] == (dat if kw.get("brs", True) else nom), c


def test_canfd_wrong_crc_is_marked_and_not_valid_crc(card, decode):
    x = b2.canfd_record([(0x123, [1, 2, 3, 4], {"bad_crc": True})], 500000, 2000000, 100, r=syn.rng(42))
    c = card(x, 100)[0]
    assert c["kind"] == DK["CANFD"] and "CRC BAD" in c["l2"] and c["conf"] <= 75, c
    j = decode(x, 100, DK["CANFD"])
    crc = of(j, "CAN_CRC")
    assert crc and crc[0]["flags"] & FL_ERR and j["nerr"] >= 1
    x = b2.canfd_record([(0x123, [1, 2, 3, 4], {"bad_sc": True})], 500000, 2000000, 100, r=syn.rng(43))
    assert decode(x, 100, DK["CANFD"])["nerr"] >= 1, "a wrong stuff count is an error"


def test_canfd_events_cells_and_curve(decode):
    data = [0xDE, 0xAD, 0xBE, 0xEF, 1, 2, 3, 4]
    x = b2.canfd_record([(0x2B0, data, {"esi": False})], 500000, 2000000, 100, r=syn.rng(44))
    j = decode(x, 100, DK["CANFD"])
    assert j["bus"] == DK["CANFD"] and j["ok"] and j["nerr"] == 0
    assert [e["v"] for e in of(j, "CAN_ID")] == [0x2B0]
    ctrl = of(j, "CAN_CTRL")[0]
    assert ctrl["v"] == 8 | CTRL_FD | CTRL_BRS, hex(ctrl["v"])
    assert [e["v"] for e in of(j, "CAN_DATA")] == data
    assert not of(j, "CAN_CRC")[0]["flags"] & FL_ERR and not of(j, "CAN_ACK")[0]["flags"] & FL_NACK
    assert recon_error(j) < 0.03, j["recon"]
    # ESI + extended + no ACK
    x = b2.canfd_record([(0x1234567, [1], {"ext": True, "esi": True, "ack": False})], 500000, 1000000, 100, r=syn.rng(45))
    j = decode(x, 100, DK["CANFD"])
    assert of(j, "CAN_CTRL")[0]["v"] == 1 | CTRL_FD | CTRL_BRS | CTRL_ESI
    assert of(j, "CAN_ACK")[0]["flags"] & FL_NACK


def test_classic_can_still_decodes_as_can(decode):
    x = syn.can_record([(0x2B0, list(range(8))), (0x123, [0xDE, 0xAD])], 500000, 400, r=syn.rng(46))
    j = decode(x, 400)
    assert j["bus"] == DK["CAN"] and j["nerr"] == 0
    assert [e["v"] for e in of(j, "CAN_CTRL")] == [8, 2]                      # plain DLC, no FD bits


# host simulation (hw_sim.c sources)
SIMS = {                                      # source, timebase, expected bus kind; CH2 = same
    "lin": ("lin", 17, DK["LIN"]),
    "modbus": ("modbus", 18, DK["MODBUS"]),
    "canfd": ("canfd", 12, DK["CANFD"]),
}


@pytest.mark.parametrize("name", list(SIMS))
def test_simulation_sources_become_sure_and_the_view_opens(spawn, monkeypatch, name):
    src, tb, kind = SIMS[name]
    monkeypatch.setenv("OTD_HINT_MS", "250")
    c, d = spawn(files={"settings.cfg": "sound=2\n"}, args=("-t", str(tb), "-1", src, "-2", "same"))
    st = wait_for(lambda: (s := state(d)).get("state") == "active" and int(s.get("ev", 0)) >= 3 and int(s.get("nrec", 0)) >= 3 and s, timeout=40)
    assert st, state(d)
    assert int(st["bus"]) == kind
    assert int(st["cost"]) < 20000
    fb = c.screenshot()
    assert (fb[40:430, 20:650] != fb[40, 20]).any()


# CAN FD node table (stream over records of the generator)
def test_canfd_node_table_counts_frames_data_and_the_fd_flag(bv_harness, tmp_path):
    frames = [(0x123, [1, 2, 3, 4, 5, 6, 7, 8]), (0x200, [9, 9]), (0x123, [2, 2, 3, 4, 5, 6, 7, 9])]
    x = b2.canfd_record(frames, 500000, 2000000, 100, r=syn.rng(50))
    f = tmp_path / "fd.raw"
    np.asarray(x, dtype=np.int8).tofile(f)
    host = OTD_DIR / "busstream_host"
    r = subprocess.run(["make", "-C", str(OTD_DIR), "busstream_host"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-300:]
    j = json.loads(subprocess.run([str(host), "100", str(DK["CANFD"]), "0", f"{f}@100"], capture_output=True, text=True, check=True).stdout)
    nodes = {n["id"]: n for n in j["nodes"]}
    assert set(nodes) <= {0x123, 0x200} and nodes[0x123]["fd"] == 1 and nodes[0x123]["cnt"] >= 1
    assert nodes[0x123]["data"][:2] in ([1, 2], [2, 2]) and j["frames"] == sum(n["cnt"] for n in j["nodes"])
