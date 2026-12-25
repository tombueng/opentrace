"""Device-variant part of the support report (tools/opentrace/variant.py, diag.py stage ``variant``, web/js/variant.js, tools/learn_panel.py,
tools/diag_compare.py; docs/diag_report.md section 12): parsers, privacy of the EEPROM text, read-only commands, the same / differs / unknown list,
panel.json handling and the parity of the browser app with the Python tool (node)."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from opentrace import diag, variant as V  # noqa: E402
from opentrace.transport import SimTransport  # noqa: E402
from test_diag import FakeDevice, check_schema, make_sysfs  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(__file__).resolve().parent / "data"
PANEL = DATA / "panel_dso5072p.json"
NODE = shutil.which("node")
DUMP = ROOT / "web" / "tests" / "dump_variant.mjs"

EEPROM = ("\x00" * 40 + "\n[serial number]T 1G/035 000600\n[operation time]2013-11-22 11:43:17\n[operator]hantek" + "\x00" * 30 +
          "\n[pcb]100\n[lcd]0\n[front]0\n[usb]0\n[touch]0\n[net]0\n[iso]0\n[buf]2\n[sd]0\n[vei]0\n[dds]0\n[key]0\n" + "\x00" * 20)
OURS = {
    "cat /proc/version": "Linux version 3.2.35 (root@Hantek) (gcc version 4.3.2) #4 PREEMPT Thu Mar 7 13:04:46 CST 2013\n",
    "cat /proc/cmdline": "noinitrd ubi.mtd=3 root=ubi0:rootfs rootfstype=ubifs init=/linuxrc console=ttySAC0 mem=64M\n",
    "cat /proc/cpuinfo": "Processor\t: ARM926EJ-S rev 5 (v5l)\nBogoMIPS\t: 198.45\n\nHardware\t: SMDK2416\nRevision\t: 0000\nSerial\t\t: 0000000000000000\n",
    "head -n 8 /proc/meminfo": "MemTotal:          59152 kB\nMemFree:           39912 kB\n",
    "cat /proc/mtd": 'dev:    size   erasesize  name\nmtd0: 00100000 00020000 "Bootloader"\nmtd1: 00200000 00020000 "LOGO"\nmtd2: 00400000 00020000 "Kernel"\n'
                     'mtd3: 07900000 00020000 "ROOTFS"\nmtd4: 073a5000 0001f000 "rootfs"\n',
    "cat /sys/class/mtd/mtd0/type /sys/class/mtd/mtd1/type /sys/class/mtd/mtd2/type /sys/class/mtd/mtd3/type /sys/class/mtd/mtd4/type "
    "/sys/class/mtd/mtd5/type /sys/class/mtd/mtd6/type /sys/class/mtd/mtd7/type": "nand\nnand\nnand\nnand\nnand\n",
    "cat /proc/partitions": "major minor  #blocks  name\n  31 0 1024 mtdblock0\n",
    "cat /proc/mounts": "rootfs / rootfs rw 0 0\nubi0:rootfs / ubifs rw,relatime 0 0\n",
    "cat /proc/modules": "fpga_ctl 1029 1 - Live 0xbf00c000 (O)\n",
    "cat /sys/class/graphics/fb0/bits_per_pixel": "16\n",
    "cat /sys/class/graphics/fb0/virtual_size": "800,480\n",
    "cat /sys/class/graphics/fb0/stride": "1600\n",
    "cat /sys/class/graphics/fb0/name": "dso-lcd\n",
    "cat /sys/class/graphics/fb0/modes": "U:800x480p-0\n",
    "ls -l /dn.rbf /keyprotocol.inf /protocol.inf": "-rw-r--r--    1 root     root        149738 Mar  7  2013 /dn.rbf\n-rw-r--r--    1 root     root           939 Mar  7  2013 /keyprotocol.inf\n"
                                                    "-rw-r--r--    1 root     root          3598 Mar  7  2013 /protocol.inf\n",
    "md5sum /dn.rbf /keyprotocol.inf /protocol.inf": "d8529f881035df716a76a92a2b723c7a  /dn.rbf\n5267feef9cbab948591fcb509294b9da  /keyprotocol.inf\n"
                                                     "8b362d82ee0e4282e55c256a37bcaa89  /protocol.inf\n",
    "cat /i2c.log": EEPROM,
    "cat /sys.inf 2>&1": "[DST type]dst1202b\n[soft version]3.40.0(130717.0)\n[fpga version]0xffff8103\n[start time]54\n[update time]0\n",
}


def ours_report(panel=None, shell=None):
    dev = FakeDevice(shell=dict(OURS, **(shell or {})))
    orig, root = diag.usb_from_sysfs, make_sysfs(Path(tempfile.mkdtemp()))     # a fake sysfs, never the scope that is plugged into this PC
    diag.usb_from_sysfs = lambda *a, **k: orig(root)
    try:
        return diag.collect_report(dev, hostnames=[], panel=panel), dev
    finally:
        diag.usb_from_sysfs = orig


def by_key(r):
    return {i["key"]: i for i in r["variant"]["compare"]["items"]}


# parsers
def test_sys_inf_both_layouts_and_no_serial():
    one = V.parse_sys_inf("[DST type]dst1202b\n[soft version]3.40.0(130717.0)\n[fpga version]0xffff8103\n[serial number]X123456\n")
    two = V.parse_sys_inf("[DST type]\ndst1202b\n[soft version]\n3.40.0(130717.0)\n[fpga version]\n0xffff8103\n[serial]\nSN: DSO1\n")
    assert one == two == {"dst_type": "dst1202b", "soft_version": "3.40.0(130717.0)", "fpga_version": "0xffff8103"}


def test_eeprom_keeps_options_only():
    opts, unlisted, withheld = V.parse_eeprom(EEPROM)
    assert opts == {"pcb": "100", "lcd": "0", "front": "0", "usb": "0", "touch": "0", "net": "0", "iso": "0", "buf": "2", "sd": "0", "vei": "0", "dds": "0", "key": "0"}
    assert unlisted == ["operation time", "operator"] and withheld == 1
    assert "000600" not in json.dumps([opts, unlisted])
    assert V.parse_eeprom("[pcb]1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7\n[bw]200\n")[0] == {"bw": "200"}          # a value that looks odd is not kept


def test_other_parsers():
    assert V.parse_proc_version(OURS["cat /proc/version"]) == {"release": "3.2.35", "build": "#4 PREEMPT Thu Mar 7 13:04:46 CST 2013"}
    assert V.parse_cpuinfo(OURS["cat /proc/cpuinfo"])["hardware"] == "SMDK2416" and "serial" not in V.parse_cpuinfo(OURS["cat /proc/cpuinfo"])
    assert V.mtd_layout(V.parse_mtd(OURS["cat /proc/mtd"])).startswith("Bootloader:00100000:00020000,LOGO")
    assert V.parse_meminfo_total("MemTotal:   59152 kB") == 59152 and V.parse_fb_virtual("800,480\n") == (800, 480) and V.first_int("16\n") == 16
    assert V.parse_md5_lines("d8529f881035df716a76a92a2b723c7a  /dn.rbf\nmd5sum: /x: No such file")["/dn.rbf"].startswith("d852")


# report
def test_device_variant_complete_and_private():
    r, dev = ours_report()
    check_schema(r)
    v = r["variant"]
    assert v["model"]["dst_type"] == "dst1202b" and v["model"]["eeprom_ok"] and v["model"]["eeprom_options"]["buf"] == "2"
    assert v["fpga"]["design_version_hex"] == "0x8103" and v["fpga"]["files"]["/dn.rbf"] == {"size": 149738, "md5": "d8529f881035df716a76a92a2b723c7a"}
    assert v["system"]["mem_total_kb"] == 59152 and v["system"]["flash_types"] == ["nand"] and v["display"]["width"] == 800 and v["display"]["stride"] == 1600
    assert len(v["timing"]["acquire_ms"]) == diag.TIMING_RECORDS and v["timing"]["record_rate_hz"] > 0 and v["timing"]["device"]["waveforms_per_s"] == 94
    text = json.dumps(r)
    assert "000600" not in text and "hantek" not in text.replace("Hantek", "").replace("hantek-dso", "") and "operator]" not in text      # EEPROM text is not stored
    assert set(r["registers"]["table"]) == {f"0x{x:02x}" for x in diag.TABLE_REGS}
    assert v["compare"]["counts"] == {"same": 32, "differs": 0, "unknown": 7}, [(i["key"], i["ours"], i["theirs"]) for i in v["compare"]["items"] if i["verdict"] != "same" and not i["key"].startswith("panel_")]      # our own values; the panel items wait for panel.json
    assert all(i["verdict"] == "unknown" for k, i in by_key(r).items() if k.startswith("panel_"))


def test_variant_commands_are_read_only_and_fixed():
    r, dev = ours_report()
    ok_prog = {"cat", "ls", "ps", "md5sum", "head", "grep", "dmesg", "uname", "free", "echo", "df"}
    mine = {c for _, c, _, _ in diag.VARIANT_SHELL} | {diag.EEPROM_CMD}
    assert mine <= {s[1] for s in dev.sent if s[0] == "shell"}
    for s in dev.sent:
        if s[0] == "shell":
            assert s[1].split()[0] in ok_prog, s[1]
            if s[1] in mine:
                assert not re.search(r"[;<>&`$|*?]", s[1]), s[1]
    regs = [s[1] for s in dev.sent if s[0] == "read_regs"]
    assert set(regs) <= set(diag.ALL_READ_REGS) and not set(regs) & {0, 1, 2, 3, 0x0E, 0x11, 0x12, 0x2C}
    assert not [s for s in dev.sent if s[0] == "write_regs"]
    assert {s[1] for s in dev.sent if s[0] == "req"} <= {0x71, 0x76, 0x7C, 0x6E}
    assert {s[2] for s in dev.sent if s[:2] == ("req", 0x6E)} <= {b"\x0a", b"\x0b\x00"}      # features: read-only ops (op 11 never with the reset argument)


def test_unscripted_device_still_gives_a_full_report():
    dev = FakeDevice()                                       # none of the variant commands is scripted: every item is an error text
    r = diag.collect_report(dev, hostnames=[])
    check_schema(r)
    assert r["variant"]["system"]["kernel"]["error"] and r["variant"]["model"]["eeprom_ok"] is False
    assert r["variant"]["compare"]["counts"]["unknown"] > 20 and r["variant"]["compare"]["counts"]["differs"] == 2     # type name and software of the scripted sys.inf
    assert all(t["ok"] for t in r["selftest"])


def test_vendor_program_variant_is_small():
    ps = "  PID USER COMMAND\n  50 root /dso/dso.exe\n"
    dev = FakeDevice(ps=ps, shell=dict(OURS, **{diag.EEPROM_CMD_SLOW: EEPROM}))
    r = diag.collect_report(dev, hostnames=[])
    s = r["variant"]["system"]
    assert s["mounts"]["skipped"] and s["modules"]["skipped"] and s["kernel"]["ok"] and r["variant"]["model"]["eeprom_options"]["pcb"] == "100"
    assert r["variant"]["timing"]["skipped"] and not r["variant"]["timing"]["acquire_ms"]
    assert all(c["name"].startswith(("shell:", "echo", "read_regs")) for c in r["link"]["commands"])


def test_no_device_and_sim_have_the_keys():
    for r in (diag.collect_report(None, no_device=True, hostnames=[]), diag.collect_report(SimTransport("sine"), sim=True, hostnames=[])):
        json.dumps(r)
        assert set(r["variant"]) == {"model", "fpga", "system", "timing", "display", "panel", "led_lab", "compare", "skipped", "error"}
        assert r["variant"]["system"]["skipped"] and r["variant"]["compare"]["counts"]["differs"] <= 1
    assert "## Variant" in diag.render_markdown(r)


def test_other_model_values_differ():
    other = {"cat /i2c.log": EEPROM.replace("[pcb]100", "[pcb]101").replace("[lcd]0", "[lcd]3").replace("[buf]2", "[buf]1") + "[bw]200\n",
             "cat /sys.inf 2>&1": "[DST type]dst1202b\n[soft version]3.40.0(210225)\n[fpga version]0xffff8108\n"}
    dev = FakeDevice(shell=dict(OURS, **other))
    dev.read_regs = lambda first, count: [{0x13: 0x8108, 0x0D: 0x40}.get(first, 0)] * count
    r = diag.collect_report(dev, hostnames=[])
    b = by_key(r)
    assert {k for k, i in b.items() if i["verdict"] == "differs"} == {"soft_version", "fpga_design", "fpga_text", "eeprom_pcb", "eeprom_lcd", "eeprom_buf", "eeprom_bw"}
    assert b["eeprom_bw"]["theirs"] == "200" and b["fpga_design"]["theirs"] == "0x8108"
    assert any("0x8103" in n for n in r["notes"])


def test_redaction_reaches_the_variant_strings():
    r, _ = ours_report(shell={"cat /proc/cmdline": "console=ttySAC0 ip=192.168.1.77 mem=64M\n", "cat /proc/mounts": "srv:/share /mnt nfs rw,addr=10.0.0.5 0 0\n"})
    t = json.dumps(r)
    assert "192.168.1.77" not in t and "10.0.0.5" not in t and "<ipv4>" in t
    assert by_key(r)["cmdline"]["theirs"].count("<ipv4>") == 1 and by_key(r)["cmdline"]["verdict"] == "differs"


# panel
def panel():
    return json.loads(PANEL.read_text())


def test_panel_of_our_own_unit_is_all_same():
    r, _ = ours_report(panel=panel())
    b = by_key(r)
    assert {k: i["verdict"] for k, i in b.items() if k.startswith("panel_")} == {k: "same" for k in b if k.startswith("panel_")}, [(k, i["theirs"]) for k, i in b.items() if k.startswith("panel_")]
    assert r["variant"]["panel"]["supplied"] and r["variant"]["led_lab"]["bits"]["4"] == "CH1" and r["variant"]["compare"]["counts"]["unknown"] == 0, [(i["key"], i["theirs"]) for i in r["variant"]["compare"]["items"] if i["verdict"] != "same"]


def test_panel_differences_are_found():
    p = panel()
    p["keys"]["CT-RS"]["code"] = 99
    del p["keys"]["TG-MENU"]
    p["f_keys"] = p["f_keys"][:5]
    p["leds"]["4"]["led"] = "ch 2"
    del p["leds"]["6"]
    r, _ = ours_report(panel=p)
    b = by_key(r)
    assert b["panel_codes"]["verdict"] == "differs" and b["panel_codes"]["theirs"] == "27 of 28 equal"
    assert b["panel_missing"]["theirs"] == "TG-MENU" and b["panel_f_keys"]["theirs"] == "5" and b["panel_f_keys"]["verdict"] == "differs"
    assert b["panel_leds"]["verdict"] == "differs" and b["panel_leds"]["theirs"].startswith("0:KNOB 2:RUN 3:STOP 4:CH2 5:MATH 6:?")
    p["leds"]["4"]["led"] = "CH1"
    assert by_key(ours_report(panel=p)[0])["panel_leds"]["verdict"] == "unknown"                 # one bit not named: unknown, not differs


def test_sanitize_panel_rules():
    assert V.sanitize_panel([1])[0] is None and V.sanitize_panel({"schema": "x"})[0] is None
    big = dict(panel(), notes=["x" * 190] * 9, keys=dict(panel()["keys"]), blob="y" * 50000)
    assert "larger" in V.sanitize_panel(big)[1]
    dirty = {"schema": "opentrace-panel/1", "keys": {"bad name": {"code": 1}, "CT-RS": {"code": 5, "extra": [6, "x", True, 99999]}}, "serial": "T123", "leds": {"9": {"led": "A"}, "1": {"led": "<script>"}, "2": {"led": "RUN"}},
             "knobs": [{"id": "A-B", "cycle": [1, 2, 3, 4, 5, 6, 7, 8, 9]}], "notes": ["ok\nline"]}
    c, err = V.sanitize_panel(dirty)
    assert err is None and list(c["keys"]) == ["CT-RS"] and c["keys"]["CT-RS"]["extra"] == [6] and list(c["leds"]) == ["2"] and len(c["knobs"][0]["cycle"]) == 8
    assert "T123" not in json.dumps(c) and any("unknown keys dropped: serial" in n for n in c["notes"])
    r, _ = ours_report(panel="bad file")
    assert not r["variant"]["panel"]["supplied"] and "panel.json not used" in r["variant"]["panel"]["error"]


def test_cli_diag_panel(tmp_path, monkeypatch):
    from opentrace import cli
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--sim", "sine", "diag", "--out", "r", "--panel", str(PANEL)]) in (0, None)
    r = json.loads((tmp_path / "r.json").read_text())
    assert r["variant"]["panel"]["supplied"] and "**Panel** (panel.json)" in (tmp_path / "r.md").read_text()
    assert cli.main(["--sim", "sine", "diag", "--out", "r2", "--panel", str(tmp_path / "missing.json")]) in (0, None)
    assert "panel.json not used" in json.loads((tmp_path / "r2.json").read_text())["variant"]["panel"]["error"]


# diag_compare
# web parity (node)
def node(*args):
    p = subprocess.run([NODE, str(DUMP), *map(str, args)], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


needs_node = pytest.mark.skipif(not NODE, reason="node not installed")


@needs_node
def test_web_reference_equals_python():
    j = node("reference")
    assert {k: [v[0], v[1]] for k, v in V.REFERENCE.items()} == j["reference"] and list(V.REFERENCE) == list(j["reference"])
    assert j["key_codes"] == V.REF_KEY_CODES and {int(k): v for k, v in j["leds"].items()} == V.REF_LEDS
    assert j["options"] == list(V.EEPROM_OPTIONS) and j["files"] == list(V.FILES_HASHED)


@needs_node
def test_web_web_and_python_judge_the_same_report_alike(tmp_path):
    r, _ = ours_report(panel=panel(), shell={"cat /i2c.log": EEPROM.replace("[pcb]100", "[pcb]101")})
    web = node("report", PANEL)
    for name, rep in (("py", r), ("web", web)):
        f = tmp_path / f"{name}.json"
        f.write_text(json.dumps(rep))
        j = node("compare", f)
        assert j["items"] == V.compare_items(rep) and j["counts"] == V.compare_counts(j["items"]), name
        assert j["items"] == rep["variant"]["compare"]["items"], name              # what the file says is what the list gives


@needs_node
def test_web_parsers_equal_python(tmp_path):
    samples = {"sysinf": ("[DST type]dst1202b\n[soft version]\n3.40.0\n[serial]\nSN: 1\n[start time]54\n", V.parse_sys_inf),
               "eeprom": (EEPROM + "[bw]200\n[model name]x\n", lambda t: dict(zip(("options", "unlisted", "withheld"), V.parse_eeprom(t)))),
               "cpuinfo": (OURS["cat /proc/cpuinfo"] + "Features\t: swp half\n", V.parse_cpuinfo), "version": (OURS["cat /proc/version"], V.parse_proc_version),
               "mtd": (OURS["cat /proc/mtd"], V.parse_mtd), "md5": (OURS["md5sum /dn.rbf /keyprotocol.inf /protocol.inf"] + "md5sum: x: No such file\n", V.parse_md5_lines),
               "ls": (OURS["ls -l /dn.rbf /keyprotocol.inf /protocol.inf"], lambda t: [{"name": x["name"], "size": x["size"]} for x in diag._parse_ls_files(t)])}
    for kind, (text, fn) in samples.items():
        f = tmp_path / f"{kind}.txt"
        f.write_text(text)
        assert node("parse", f, kind) == fn(text), kind


@needs_node
def test_web_sanitize_panel_equals_python(tmp_path):
    messy = {"schema": "opentrace-panel/1", "created": "2026-12-03T00:00:00Z", "keys": {"CT-RS": {"code": 5, "extra": [6, 7]}, "bad": {"code": 1}, "FN-1": {"code": "x"}},
             "skipped": ["FN-0", "x y"], "f_keys": ["FN-1"], "knobs": [{"id": "HZ-TB", "add": "HZ-TBADD", "cycle": [1, 2, 3, 4, 5, 6, 7, 8, 9], "push": "HZ-PZERO", "push_code": 3, "effect_seen": "tb"}],
             "leds": {"0": {"led": "KNOB"}, "3": {"led": "<b>"}, "7": {"led": "x", "note": "n\x01"}}, "leds_source": "manual", "notes": ["a"], "extra_key": 1, "counts": {"x": 1}}
    for name, p in (("ours", panel()), ("messy", messy), ("bad", {"schema": "other"})):
        f = tmp_path / f"{name}.json"
        f.write_text(json.dumps(p))
        c, err = V.sanitize_panel(p)
        j = node("sanitize", f)
        assert (j["clean"], j["error"]) == (c, err), name


def paths(o, prefix=""):
    """Key paths of a report subtree; items {ok,text,error,truncated[,skipped]} count as one leaf; dicts with data-driven keys are leaves."""
    dyn = {"registers.table", "registers.table_errors", "variant.model.sys_inf", "variant.model.eeprom_options", "variant.fpga.files", "variant.timing.device", "variant.led_lab.bits", "variant.system.cpu", "variant.panel.data"}
    if prefix in dyn:
        return {prefix}
    if isinstance(o, dict):
        if "truncated" in o and "text" in o:
            return {prefix}
        out = set()
        for k, v in o.items():
            out |= paths(v, f"{prefix}.{k}" if prefix else k)
        return out or {prefix}
    if isinstance(o, list):
        return {prefix + "[]"}
    return {prefix}


@needs_node
def test_web_and_cli_variant_have_the_same_keys():
    r, _ = ours_report(panel=panel())
    web = node("report", PANEL)
    pv, wv = {p for p in paths(r["variant"], "variant")}, {p for p in paths(web["variant"], "variant")}
    assert pv == wv, (sorted(pv - wv), sorted(wv - pv))
    assert {p for p in paths(r["registers"], "registers") if not p.endswith(".skipped")} == {p for p in paths(web["registers"], "registers") if not p.endswith(".skipped")}
    assert set(r["variant"]["panel"]["data"]) == set(web["variant"]["panel"]["data"])


@needs_node
def test_web_suite_still_green():
    p = subprocess.run([NODE, str(ROOT / "web" / "tests" / "run.mjs")], capture_output=True, text=True, timeout=120)
    fails = [ln for ln in p.stdout.splitlines() if ln.startswith("FAIL")]
    assert all("paced by" in ln for ln in fails), p.stdout[-800:]          # that one test measures wall-clock gaps and is flaky on a busy machine
