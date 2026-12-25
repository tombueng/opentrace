"""``features`` key of the support report (tools/opentrace/diag.py collect_features; docs/diag_report.md section 13): settings.cfg decoded, two read-only 0x6e ops,
skipped without otd, rendering."""
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from opentrace import diag  # noqa: E402
from opentrace.transport import SimTransport, TransportError  # noqa: E402
from test_diag import FakeDevice, check_schema  # noqa: E402

CFG = ("sleep=900\nmenurows=5\nfkeys=1\ntips=4101\ntipson=1\nannot=1\ntourbadge=1\nsound=2\nclick=1\ngeiger=1\njingle=1\nsound_direct=0\nscheme=1\nrcards=1\nbg=night.raw\n"
       "carpg=2\nsuggest=1\nsub0=3\nsub1=0\npina=3074\npinb=515\nbvm=2\nbvy=1\nwifi password=hunter2\n")
BV = b"\x00" + struct.pack("<BIIIIHHII", 2, 800, 1500, 9000, 12000, 40, 3, 17, 5) + struct.pack("<hhhh", 0, 0, 0, 0) + struct.pack("<I", 250)
LOOP = b"\x00\x02" + struct.pack("<QII", 5000, 100, 90) + struct.pack("<QII", 7, 1, 7)


class Dev(FakeDevice):
    def __init__(self, cfg=CFG, **kw):
        super().__init__(shell={"cat /own/ui/settings.cfg 2>&1": cfg}, **kw)

    def device_request(self, cmd, payload):
        if cmd == 0x6E:
            self.sent.append(("req", cmd, bytes(payload)))
            if payload == b"\x0a":
                return BV
            if payload == b"\x0b\x00":
                return LOOP
            raise AssertionError(payload)
        return super().device_request(cmd, payload)


def test_features_from_settings_and_ops():
    dev = Dev()
    r = diag.collect_report(dev, hostnames=[])
    check_schema(r)
    f = r["features"]
    assert f["sound"] == {"level": 2, "level_name": "normal", "click": 1, "geiger": 1, "jingle": 1, "direct_pwm": 0}
    assert f["scheme"] == {"index": 1, "name": "Panel", "background": "night.raw", "right_cards": 1}
    assert f["annotation"]["mode_name"] == "auto" and f["busview"]["enabled"] is True and f["busview"]["mode_name"] == "auto"
    assert f["menu"] == {"rows": 5, "fkey_panel": 1} and f["pins"]["count"] == 2 and f["insight"]["suggestions"] == 1 and f["insight"]["overlay_sub_masks"] == [3, 0]
    assert f["tips"]["seen_bits"] == 4101 and f["tips"]["seen"] == ["tour", "separated", "sound"]      # bits 0, 2, 12
    assert f["cost"]["busview"]["decode_us"] == 800 and f["cost"]["busview"]["stream_events"] == 40 and f["cost"]["busview"]["feed_us"] == 250
    assert f["cost"]["loop"] == [{"us": 5000, "calls": 100, "max_us": 90}, {"us": 7, "calls": 1, "max_us": 7}]
    assert "hunter2" not in json.dumps(f) and f["gaps"] and "tips" not in f["unsaved_keys"] and "bvy" not in f["unsaved_keys"]
    assert {s[2] for s in dev.sent if s[:2] == ("req", 0x6E)} == {b"\x0a", b"\x0b\x00"}      # reads only: op 11 never with the reset argument
    assert not [s for s in dev.sent if s[0] == "write_regs"]
    md = diag.render_markdown(r)
    assert "## Features" in md and "Panel / night.raw" in md and "Pinned entries | 2" in md


def test_tip_bits_follow_the_firmware_enum():
    f = diag.decode_features(diag.parse_settings_cfg("tips=%d\n" % ((1 << 0) | (1 << 15))))
    assert f["tips"]["seen"] == ["tour", "welcome"] and len(f["tips"]["unseen"]) == 14 and len(diag.TIP_NAMES) == 16


def test_missing_keys_are_defaults_and_old_otd_has_no_ops():
    dev = FakeDevice()                                     # default settings.cfg has none of the keys; 0x6e is not scripted
    r = diag.collect_report(dev, hostnames=[])
    f = r["features"]
    assert f["settings_ok"] and f["sound"]["level"] is None and f["busview"]["enabled"] is None and f["pins"]["count"] == 0 and f["tips"]["seen"] is None
    assert "sound" in f["unsaved_keys"] and "error" in f["cost"]["busview"] and "error" in f["cost"]["loop"]
    check_schema(r)


def test_skipped_without_otd_or_device():
    for r in (diag.collect_report(None, no_device=True, hostnames=[]), diag.collect_report(SimTransport("sine"), sim=True, hostnames=[])):
        assert r["features"]["skipped"] and r["features"]["gaps"]
        json.dumps(r)
        assert "## Features" in diag.render_markdown(r)
    vendor = diag.collect_report(FakeDevice(ps="  PID USER COMMAND\n  50 root /dso/dso.exe\n"), hostnames=[])
    assert vendor["features"]["skipped"] == "otd is not running"


def test_bad_replies_do_not_stop_the_report():
    class Bad(Dev):
        def device_request(self, cmd, payload):
            if cmd == 0x6E:
                raise TransportError("op unknown")
            return FakeDevice.device_request(self, cmd, payload)
    r = diag.collect_report(Bad(), hostnames=[])
    assert r["features"]["sound"]["level_name"] == "normal" and "op unknown" in r["features"]["cost"]["busview"]["error"]
