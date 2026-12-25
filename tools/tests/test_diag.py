"""Support report opentrace-diag/1 (tools/opentrace/diag.py, docs/diag_report.md): schema, redaction, simulator report,
error tolerance, read-only behaviour (a scripted fake device records everything that is sent), sysfs USB parsing and the CLI."""
import json
import os
import struct

import numpy as np
import pytest

from opentrace import cli, diag
from opentrace.transport import SimTransport, Transport, TransportError
from test_otd_host import binary, start  # noqa: F401  (fixtures for the otd_host test)

TOP = {"schema", "tool", "created", "mode", "host", "usb", "link", "device", "registers", "selftest", "privacy", "notes"}
HOST = {"os", "os_release", "distro", "arch", "python", "libusb", "numpy", "udev", "browser", "webusb", "error"}
USB = {"state", "vid", "pid", "manufacturer", "product", "serial_present", "serial", "bcd_device", "bcd_usb", "speed", "device_class",
       "configurations", "kernel_drivers", "cdc_subset_bound", "sysfs_path", "error"}
LINK = {"ok", "transport", "kick_needed", "echo_ms", "echo_attempts", "commands", "error"}
DEVICE = {"identity", "status", "uptime", "uptime_s", "boot_count", "processes", "otd", "own_listing", "sys_inf", "settings_cfg", "keys_cfg",
          "unknown_keys", "log", "kernel_log", "df", "free", "uname", "param_sav", "analog_writer", "error"}
PRIVACY = {"applied", "redactions", "dropped_lines", "never_included"}
SELFTEST = ["echo", "status", "acquire", "read_file", "register_read"]

PS = """  PID USER       VSZ STAT COMMAND
    1 root      1200 S    init
  101 root      9000 S    /own/otdog
  102 root     30000 S    /own/otd -t 14
"""
SERIAL = "DSO5072P12345678"
SHELL = {
    "echo sync": "sync\n",
    "cat /proc/uptime": "1234.56 1000.00\n",
    "cat /own/count 2>&1": "0\n",
    "ps": PS,
    "uname -a": "Linux dso 3.10 armv5tejl\n",
    "ls -l /own /own/ui 2>&1": "-rwxr-xr-x 1 root root 166932 Dec  1 10:00 otd\n",
    "cat /sys.inf 2>&1": f"[DST type]\nDSO5072P\n[soft version]\n3.40.0\nserial = {SERIAL}\n",
    "cat /own/ui/settings.cfg 2>&1": "backlight=80\nwifi password=hunter2\n",
    "cat /own/ui/keys.cfg 2>&1": "F1=12\n",
    "cat /tmp/otd.keys 2>&1": "0x77\n",
    "dmesg | tail -n 60": "eth0: link up 00:11:22:33:44:55 ip 192.168.1.20 gw fe80::1\nusb 1-1: new high-speed device\n",
    "df": "Filesystem 1k-blocks Used\n/dev/mtdblock3 1000 10\n",
    "free 2>&1 || head -n 6 /proc/meminfo": "total used free\n",
    "ls -l /own/otd /own/otd.prev 2>&1; md5sum /own/otd 2>&1":
        "-rwxr-xr-x    1 root     root        166932 Dec  1 10:00 /own/otd\nls: /own/otd.prev: No such file or directory\n"
        "0123456789abcdef0123456789abcdef  /own/otd\n",
    "ls -l /param/sav 2>&1": "-rw-r--r--    1 root     root         1024 Jan  1 00:00 chk1kb_ch1\n-rw-r--r--    1 root     root           64 Jan  1 00:00 a.cfg\n",
    "cat /proc/version | head -c 200": "Linux version 3.10\n",
}


def status_reply(n=237):
    b = bytearray(max(n, 114))
    b[0], b[1], b[2] = 0, 0x09, 14
    struct.pack_into("<I", b, 19, 94)
    struct.pack_into("<I", b, 23, 5000)
    struct.pack_into("<I", b, 27, 100)
    struct.pack_into("<QhHB", b, 35, 10_000_000, 150, 5300, 1)
    struct.pack_into("<H", b, 112, 512)
    struct.pack_into("<I", b, 150, 3200) if n >= 154 else None
    return bytes(b[:n])


class FakeDevice(Transport):
    """A scripted scope that records every request, so that a test can see that nothing but reads was sent."""
    name = "device"

    def __init__(self, shell=None, ps=PS):
        self.shell_map = dict(SHELL, **(shell or {}))
        self.shell_map["ps"] = ps
        self.sent = []          # (kind, ...)

    def write_regs(self, items):
        self.sent.append(("write_regs", items))
        raise AssertionError("diag must never write registers")

    def read_regs(self, first, count):
        self.sent.append(("read_regs", first, count))
        return [{0x13: 0x8103, 0x0D: 0x0040}.get(first, 0)] * count

    def acquire(self, delay_us=0, timeout_ms=3000):
        self.sent.append(("acquire",))
        ch = np.zeros(4064, dtype=np.int8)
        ch[::2] = 20
        return {"ok": True, "status": 0x40, "count": 1, "cnt": 1}, ch, ch.copy()

    def shell(self, command):
        self.sent.append(("shell", command))
        if command not in self.shell_map:
            raise TransportError("unscripted command: " + command)
        return self.shell_map[command]

    def device_request(self, cmd, payload):
        self.sent.append(("req", cmd, bytes(payload)))
        if cmd == 0x71:
            return status_reply()
        if cmd == 0x76 and payload[:1] == b"\x00":
            return b"\x00" + struct.pack("<BIIIIIIIIIHI", 1, 1000, 10000, 1 << 20, 100, 0, 3, 1, 0, 0, 0, 99999)
        if cmd == 0x76 and payload[:1] == b"\x04":
            return b"\x00" + struct.pack("<II", 100, 0) + b"t_ms,f1\n1,2\n2,3\n3,4\n"
        if cmd == 0x7C and payload == b"\x00":
            return bytes([0, 1, 0]) + struct.pack("<HHBHHHHHHH", 0, 1, 2, 0x7249, 0x7252, 0, 0, 0x4E8E, 8, 0x8000)
        raise TransportError(f"unsupported command 0x{cmd:02x}")


class Broken(Transport):
    name = "device"

    def _boom(self, *a, **k):
        raise TransportError("USB gone")

    write_regs = read_regs = acquire = shell = device_request = _boom


def keys_ok(d, keys):
    assert keys <= set(d), keys - set(d)


def check_schema(r):
    keys_ok(r, TOP)
    keys_ok(r["host"], HOST)
    keys_ok(r["usb"], USB)
    keys_ok(r["link"], LINK)
    keys_ok(r["device"], DEVICE)
    keys_ok(r["privacy"], PRIVACY)
    keys_ok(r["registers"], {"ok", "values", "fpga_version_known", "error"})
    keys_ok(r["tool"], {"name", "version", "kind"})
    assert r["schema"] == "opentrace-diag/1" and r["created"].endswith("Z") and r["tool"]["kind"] in ("cli", "web")
    assert set(r["privacy"]["redactions"]) == {"serial", "mac", "ipv6", "ipv4", "hostname", "home"}
    assert [t["name"] for t in r["selftest"]] == SELFTEST
    for t in r["selftest"]:
        keys_ok(t, {"name", "ok", "ms", "detail", "error"})
    for k in ("uptime", "boot_count", "processes", "own_listing", "sys_inf", "settings_cfg", "keys_cfg", "unknown_keys", "kernel_log", "df",
              "free", "uname"):
        keys_ok(r["device"][k], {"ok", "text", "error", "truncated"})
    json.dumps(r)


# redaction
def test_redaction_patterns():
    red = diag.Redactor(hostnames=["mypc"], serials=[SERIAL])
    src = (f"mac 00:11:22:33:44:55 and aa-bb-cc-dd-ee-ff\nip 192.168.10.7 and 10.0.0.1 loop 127.0.0.1 any 0.0.0.0\n"
           f"v6 fe80::1ff:fe23:4567:890a and 2001:db8::1 and 1:2:3:4:5:6:7:8\nhost MyPC, mypc.local, notmypcx\n"
           f"path /home/alice/oszi/x.json and C:\\Users\\Bob\\file and /Users/carol/z\nserial {SERIAL} and Serial No: ABC-99\n"
           f"time 12:34:56 version 3.40.0 std::string")
    out = red.text(src)
    for leaked in ("00:11:22:33:44:55", "aa-bb-cc-dd-ee-ff", "192.168.10.7", "10.0.0.1", "fe80::1ff", "2001:db8", "1:2:3:4:5:6:7:8", "alice", "Bob",
                   "carol", SERIAL, "ABC-99", "MyPC", "mypc.local"):
        assert leaked not in out, leaked
    for kept in ("127.0.0.1", "0.0.0.0", "12:34:56", "3.40.0", "std::string", "notmypcx", "/home/<user>/oszi/x.json"):
        assert kept in out, kept
    c = red.counts
    assert c["mac"] == 2 and c["ipv4"] == 2 and c["ipv6"] == 3 and c["home"] == 3 and c["hostname"] == 2 and c["serial"] >= 2
    again = diag.Redactor(hostnames=["mypc"], serials=[SERIAL])
    assert again.text(out) == out and sum(again.counts.values()) == 0          # idempotent


def test_secret_lines_are_dropped():
    red = diag.Redactor(hostnames=[])
    out = red.text("a=1\nwifi password=hunter2\nPSK: abc\nSSID=home\ntoken x\nkeep\n")
    assert out == "a=1\nkeep\n" and red.dropped == 4
    assert "keys.cfg" in red.text("keys.cfg")           # the word key alone is fine


def test_walk_redacts_values_not_keys():
    red = diag.Redactor(hostnames=[])
    d = red.walk({"192.168.0.1": ["x 192.168.0.1", {"k": "00:11:22:33:44:55"}], "n": 3})
    assert d == {"192.168.0.1": ["x <ipv4>", {"k": "<mac>"}], "n": 3}


# simulator
def test_sim_report():
    r = diag.collect_report(SimTransport("sine"), sim=True, hostnames=[])
    check_schema(r)
    assert r["mode"]["sim"] and r["usb"]["state"] == "skipped" and r["link"]["ok"] and r["device"]["identity"]["kind"] == "simulator"
    by = {t["name"]: t for t in r["selftest"]}
    assert by["echo"]["ok"] and by["acquire"]["ok"] and by["register_read"]["ok"] and by["status"]["ok"] is None
    assert by["acquire"]["detail"]["samples"] == [4064, 4064]
    assert r["registers"]["ok"] and set(r["registers"]["values"]) == {"0x0d", "0x13"}
    assert r["privacy"]["applied"] and r["host"]["python"] and r["host"]["os"]


def test_no_device_report():
    r = diag.collect_report(None, no_device=True, hostnames=[])
    keys_ok(r, TOP)
    assert r["link"]["skipped"] == "--no-device" and r["selftest"] == []


def test_markdown_has_the_main_lines():
    r = diag.collect_report(SimTransport("sine"), sim=True, hostnames=[], notes=["my note"])
    md = diag.render_markdown(r)
    for line in ("# OpenTrace support report", "`opentrace-diag/1`", "## Summary", "## Findings", "- my note", "## Host", "## USB", "## Link",
                 "## Self-test", "## Device", "## Registers", "## Privacy", "| echo | PASS |", "| acquire | PASS |", "Link ok", "cdc_subset bound",
                 "Never included: passwords"):
        assert line in md, line
    assert md.index("## Summary") < md.index("## Findings") < md.index("## Host") < md.index("## Self-test") < md.index("## Privacy")


# error tolerance
def test_broken_transport_still_gives_a_report():
    r = diag.collect_report(Broken(), hostnames=[])
    check_schema(r)
    assert not r["link"]["ok"] and "USB gone" in r["link"]["error"]
    assert r["device"]["skipped"] == "link is down"
    assert all(t["ok"] is False and "USB gone" in t["error"] for t in r["selftest"] if t["name"] != "status")
    assert any("did not answer" in n for n in r["notes"])
    assert "USB gone" in diag.render_markdown(r)


def test_failing_stage_goes_into_error(monkeypatch):
    def bad(report):
        raise RuntimeError("no platform info")
    monkeypatch.setattr(diag, "collect_host", bad)
    r = diag.collect_report(SimTransport("sine"), sim=True, hostnames=[])
    assert r["host"]["error"] == "RuntimeError: no platform info" and r["link"]["ok"]


def test_one_failing_device_command_does_not_stop_the_rest():
    dev = FakeDevice()
    orig = dev.device_request

    def req(cmd, payload):
        if cmd == 0x76:
            raise TransportError("log busy")
        return orig(cmd, payload)
    dev.device_request = req
    r = diag.collect_report(dev, hostnames=[])
    assert "log busy" in r["device"]["log"]["error"] and r["device"]["status"]["ok"] and r["device"]["analog_writer"]["ok"]


# a scripted scope
def test_device_report_is_complete_and_redacted():
    dev = FakeDevice()
    r = diag.collect_report(dev, hostnames=[])
    check_schema(r)
    d = r["device"]
    assert d["identity"]["kind"] == "otd" and d["uptime_s"] == 1234.56 and d["boot_count"]["text"].strip() == "0"
    assert d["otd"] == {"size": 166932, "md5": "0123456789abcdef0123456789abcdef", "prev_exists": False, "error": None}
    assert d["param_sav"]["files"] == [{"name": "chk1kb_ch1", "size": 1024}, {"name": "a.cfg", "size": 64}]
    f = d["status"]["fields"]
    assert d["status"]["length"] == 237 and f["timebase"] == 14 and f["waveforms_per_s"] == 94 and f["ch1"]["freq_mhz"] == 10_000_000
    assert f["history_capacity"] == 512 and f["blind_us"] == 3200 and f["state_text"] == "run" and f["triggered"] and f["fpga_present"]
    assert d["log"]["info"]["rows"] == 3 and d["log"]["tail"]["text"].endswith("3,4")
    aw = d["analog_writer"]
    assert aw["ok"] and aw["enabled"] is False and aw["initialised"] and aw["writes"] == 0 and aw["refused"] == 1 and aw["cold_pos1"] == 0x7249 and "vendor_r40" not in aw
    assert r["registers"]["fpga_version_known"] is True
    assert all(t["ok"] for t in r["selftest"]), r["selftest"]
    text = json.dumps(r)
    for leaked in (SERIAL, "00:11:22:33:44:55", "192.168.1.20", "fe80::1", "hunter2"):
        assert leaked not in text, leaked
    p = r["privacy"]
    assert p["redactions"]["mac"] == 1 and p["redactions"]["ipv4"] == 1 and p["redactions"]["ipv6"] == 1 and p["redactions"]["serial"] >= 1
    assert p["dropped_lines"] == 1
    assert "[soft version]" in d["sys_inf"]["text"]


def test_device_is_only_read():
    dev = FakeDevice()
    diag.collect_report(dev, hostnames=[])
    assert not [s for s in dev.sent if s[0] == "write_regs"]
    assert {s[1] for s in dev.sent if s[0] == "req"} <= {0x71, 0x76, 0x7C, 0x6E}
    assert {s[2] for s in dev.sent if s[:2] == ("req", 0x6E)} <= {b"\x0a", b"\x0b\x00"}      # features: read-only ops (op 11 never with the reset argument)
    for s in dev.sent:
        if s[0] == "req" and s[1] == 0x7C:
            assert s[2] == b"\x00"                                     # status op only, never a write / reload op
        if s[0] == "req" and s[1] == 0x76:
            assert s[2][:1] in (b"\x00", b"\x04")                      # info and read, not start / stop / clear
        if s[0] == "read_regs":
            assert s[1] in diag.ALL_READ_REGS and s[1] not in (0, 1, 2, 3, 0x0E, 0x11, 0x12)
    bad = ("rm ", "mv ", ">", "touch", "kill", "reboot", "echo 0", "tee", "dd ", "insmod", "chmod", "; sync")
    for s in dev.sent:
        if s[0] == "shell":
            assert not any(b in s[1].replace("2>&1", "") for b in bad), s[1]


def test_vendor_program_reads_less():
    ps = "  PID USER COMMAND\n  50 root /dso/dso.exe\n  51 root dsod\n"
    dev = FakeDevice(ps=ps)
    r = diag.collect_report(dev, hostnames=[])
    d = r["device"]
    assert d["identity"]["kind"] == "hantek" and d["kernel_log"]["skipped"] and d["settings_cfg"]["skipped"]
    assert not [s for s in dev.sent if s[0] == "req"]
    assert any("vendor program" in n for n in r["notes"])
    by = {t["name"]: t for t in r["selftest"]}
    assert by["status"]["ok"] is None and by["acquire"]["ok"] is None and by["echo"]["ok"]


def test_classify_ps():
    assert diag.classify_ps(PS)[0] == "otd"
    assert diag.classify_ps("1 root /own/ownd")[0] == "ownd"
    assert diag.classify_ps("1 root dso.exe")[0] == "hantek"
    assert diag.classify_ps("1 root init")[0] == "unknown"


def test_status_decode_short_reply():
    d = diag.decode_status(status_reply(114))
    assert d["length"] == 114 and "history_count" in d["fields"] and "blind_us" not in d["fields"] and "math_on" not in d["fields"]
    assert diag.decode_status(b"")["fields"] == {}


# the real otd on the PC (read only)
class HostOtdTransport(FakeDevice):
    """Registers, STATUS, LOG and AFE come from the real otd_host (C code of the device), the shell is scripted."""

    def __init__(self, client):
        super().__init__()
        self.c = client

    def device_request(self, cmd, payload):
        self.sent.append(("req", cmd, bytes(payload)))
        return self.c.request(0x43, cmd, bytes(payload))

    def read_regs(self, first, count):
        self.sent.append(("read_regs", first, count))
        return self.c.read_regs(first, count)

    def acquire(self, delay_us=0, timeout_ms=3000):
        self.sent.append(("acquire",))
        r = self.c.request(0x43, 0x62, struct.pack("<IH", delay_us, timeout_ms))
        status, count, void, tdc, cnt = struct.unpack("<HHHBI", r[1:12])
        data = np.frombuffer(r[12:12 + 8128], dtype=np.int8)
        return {"ok": r[0] == 0, "status": status, "count": count, "cnt": cnt}, data[:4064].copy(), data[4064:].copy()


def test_against_otd_host(start):
    pytest.importorskip("test_otd_host")
    from test_otd_host import ASSETS
    if not (ASSETS / "bg.raw").exists():
        pytest.skip("ui_build/bg.raw missing (tools/ui_assets.py)")
    c = start("-t", "14")
    dev = HostOtdTransport(c)
    r = diag.collect_report(dev, hostnames=[])
    check_schema(r)
    st = r["device"]["status"]
    assert st["ok"] and st["length"] >= 237 and st["fields"]["timebase"] == 14, st
    assert r["device"]["log"]["info"] is not None and r["device"]["analog_writer"]["ok"]
    assert r["device"]["analog_writer"]["writes"] == 0
    assert [t["ok"] for t in r["selftest"]] == [True] * 5, r["selftest"]
    assert r["registers"]["ok"]


# USB from sysfs
def make_sysfs(tmp_path, driver="cdc_subset"):
    root = tmp_path / "devices"
    d = root / "1-2"
    d.mkdir(parents=True)
    for n, v in {"idVendor": "049f", "idProduct": "505a", "product": "DSO5072P", "manufacturer": "Hantek", "serial": SERIAL, "bcdDevice": "0100",
                 "version": " 2.00", "speed": "480", "bDeviceClass": "02", "bConfigurationValue": "1"}.items():
        (d / n).write_text(v + "\n")
    i = d / "1-2:1.0"
    ep = i / "ep_81"
    ep.mkdir(parents=True)
    ep2 = i / "ep_02"
    ep2.mkdir()
    for n, v in {"bInterfaceNumber": "00", "bAlternateSetting": "00", "bInterfaceClass": "0a", "bInterfaceSubClass": "00", "bInterfaceProtocol": "00"}.items():
        (i / n).write_text(v + "\n")
    for e, addr in ((ep, "81"), (ep2, "02")):
        (e / "bEndpointAddress").write_text(addr + "\n")
        (e / "bmAttributes").write_text("02\n")
        (e / "wMaxPacketSize").write_text("0200\n")
    if driver:
        drv = tmp_path / "drivers" / driver
        drv.mkdir(parents=True)
        os.symlink(drv, i / "driver")
    other = root / "1-3"
    other.mkdir()
    (other / "idVendor").write_text("1d6b\n")
    (other / "idProduct").write_text("0002\n")
    return root


def test_usb_from_sysfs(tmp_path):
    u = diag.usb_from_sysfs(make_sysfs(tmp_path))
    assert u["state"] == "found" and (u["vid"], u["pid"]) == ("049f", "505a") and u["speed"] == "high" and u["product"] == "DSO5072P"
    assert u["serial_present"] and u["serial"] == "<redacted>" and u["_serial_value"] == SERIAL
    assert u["kernel_drivers"] == {"0": "cdc_subset"} and u["cdc_subset_bound"] is True and u["bcd_device"] == "0100" and u["bcd_usb"] == "0200"
    eps = u["configurations"][0]["interfaces"][0]["endpoints"]
    assert {(e["address"], e["direction"], e["type"], e["max_packet"]) for e in eps} == {("0x81", "in", "bulk", 512), ("0x02", "out", "bulk", 512)}


def test_usb_from_sysfs_without_driver_or_device(tmp_path):
    assert diag.usb_from_sysfs(make_sysfs(tmp_path, driver=None))["cdc_subset_bound"] is False
    assert diag.usb_from_sysfs(tmp_path / "nothing") is None


def test_serial_from_usb_is_redacted_everywhere(tmp_path, monkeypatch):
    root = make_sysfs(tmp_path)
    orig = diag.usb_from_sysfs
    monkeypatch.setattr(diag, "usb_from_sysfs", lambda *a, **k: orig(root))
    monkeypatch.setattr(diag.sys, "platform", "linux")
    dev = FakeDevice(shell={"cat /sys.inf 2>&1": f"model x\nunit {SERIAL} here\n"})
    r = diag.collect_report(dev, hostnames=[])
    assert r["usb"]["state"] == "found" and r["usb"]["cdc_subset_bound"] and SERIAL not in json.dumps(r)
    assert any("cdc_subset" in n for n in r["notes"])


# files and CLI
def test_write_report(tmp_path):
    r = diag.collect_report(SimTransport("sine"), sim=True, hostnames=[])
    pj, pm = diag.write_report(r, str(tmp_path / "x.json"))
    assert pj.name == "x.json" and pm.name == "x.md"
    assert json.loads(pj.read_text())["schema"] == "opentrace-diag/1" and pm.read_text().startswith("# OpenTrace support report")


def test_cli_diag_sim(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--sim", "sine", "diag"]) == 0
    out = capsys.readouterr().out
    files = sorted(p.name for p in tmp_path.iterdir())
    assert len(files) == 2 and files[0].startswith("opentrace-diag-") and files[0].endswith(".json") and files[1].endswith(".md") and "report written" in out
    assert cli.main(["--sim", "sine", "diag", "--out", "t", "--ticket", "--note", "hello"]) == 0
    assert "- hello" in capsys.readouterr().out and (tmp_path / "t.json").exists() and (tmp_path / "t.md").exists()
    assert cli.main(["--sim", "sine", "diag", "--out", "j", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "opentrace-diag/1"


def test_cli_diag_no_device(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["diag", "--no-device", "--out", "nd"]) == 0
    r = json.loads((tmp_path / "nd.json").read_text())
    keys_ok(r, TOP)
    assert r["mode"]["no_device"] and r["link"]["skipped"] == "--no-device"
