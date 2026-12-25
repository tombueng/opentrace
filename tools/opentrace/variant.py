"""Device-variant facts for the support report ``opentrace-diag/1``.

Pure functions, no I/O: parsers for the text the report reads from the scope (sys.inf, EEPROM option text, /proc files, framebuffer
files), the check of a ``panel.json`` written by ``tools/learn_panel.py``, and the comparison list (same / differs / unknown) of one
report against the reference values of a DSO5072P.  ``tools/diag_compare.py`` uses the same list for many reports.

Privacy: the EEPROM text of the scope holds the serial number, a date and an operator name next to the option lines.  ``parse_eeprom``
keeps only the option names of ``EEPROM_OPTIONS`` with short values; everything else is dropped (only the NAMES of other lines are
listed, never a line that mentions a serial).  Files of the original program are only ever represented by size and md5.
"""
from __future__ import annotations

import json
import re

PANEL_SCHEMA = "opentrace-panel/1"
EEPROM_OPTIONS = ("pcb", "lcd", "front", "usb", "touch", "net", "iso", "buf", "sd", "vei", "dds", "key", "bw")
FILES_HASHED = ("/dn.rbf", "/keyprotocol.inf", "/protocol.inf")          # size and md5 only, never contents
MTD_TYPE_DEVICES = tuple(range(8))
VERDICTS = ("same", "differs", "unknown")
TOL_MEM = 0.02

# Reference values of a DSO5072P.  None = not available / not present.
REFERENCE = {
    "usb_id": ("USB VID:PID", "049f:505a"),
    "dst_type": ("Internal type name (sys.inf)", "dst1202b"),
    "soft_version": ("Software version (sys.inf)", "3.40.0(130717.0)"),
    "fpga_design": ("FPGA design version (register 0x13)", "0x8103"),
    "fpga_text": ("FPGA version text (sys.inf)", "0xffff8103"),
    "rbf_size": ("FPGA bitstream file size", "149738"),
    "rbf_md5": ("FPGA bitstream md5", "d8529f881035df716a76a92a2b723c7a"),
    "keyprotocol_md5": ("Key name list file md5", "5267feef9cbab948591fcb509294b9da"),
    "protocol_md5": ("Settings layout file md5", "8b362d82ee0e4282e55c256a37bcaa89"),
    **{f"eeprom_{k}": (f"EEPROM option [{k}]", v) for k, v in zip(
        EEPROM_OPTIONS, ("100", "0", "0", "0", "0", "0", "0", "2", "0", "0", "0", "0", "absent"))},
    "cpu_processor": ("CPU", "ARM926EJ-S rev 5 (v5l)"),
    "cpu_hardware": ("Board name (cpuinfo Hardware)", "SMDK2416"),
    "kernel_release": ("Kernel release", "3.2.35"),
    "kernel_build": ("Kernel build", "#4 PREEMPT Thu Mar 7 13:04:46 CST 2013"),
    "cmdline": ("Kernel command line", "noinitrd ubi.mtd=3 root=ubi0:rootfs rootfstype=ubifs init=/linuxrc console=ttySAC0 mem=64M"),
    "mem_total_kb": ("MemTotal (kB, within 2 %)", "59152"),
    "mtd_layout": ("Flash partitions (name:size:erase size)",
                   "Bootloader:00100000:00020000,LOGO:00200000:00020000,Kernel:00400000:00020000,ROOTFS:07900000:00020000,rootfs:073a5000:0001f000"),
    "flash_type": ("Flash type (/sys/class/mtd/*/type)", "nand"),
    "fb_bpp": ("Framebuffer bits per pixel", "16"),
    "fb_width": ("Framebuffer width", "800"),
    "panel_f_keys": ("Panel: number of F keys", "8"),
    "panel_knobs": ("Panel: number of knobs (rotary)", "8"),
    "panel_push_knobs": ("Panel: knobs with a push key", "5"),
    "panel_keys": ("Panel: number of keys learned", "48"),
    "panel_missing": ("Panel: keys of our table that this panel lacks", "none"),
    "panel_codes": ("Panel: key scan codes equal to ours", "all equal"),
    "panel_leds": ("Panel: LED bit assignment (LED lab)", "0:KNOB 2:RUN 3:STOP 4:CH1 5:MATH 6:CH2"),
}
REF_LEDS = {0: "KNOB", 2: "RUN", 3: "STOP", 4: "CH1", 5: "MATH", 6: "CH2"}      # bit 1 lights an LED we cannot name; bit 7 is not used
LED_SYNONYMS = {"MULTI": "KNOB", "V0": "KNOB", "MULTIPURPOSE": "KNOB", "MULTI-PURPOSE": "KNOB", "MULTI KNOB": "KNOB", "KNOB LED": "KNOB",
                "STOPPED": "STOP", "RUNNING": "RUN", "M": "MATH", "CHANNEL 1": "CH1", "CHANNEL 2": "CH2", "CH 1": "CH1", "CH 2": "CH2"}
# press codes of our panel (DSO5072P), name -> code
REF_KEY_CODES = {
    "CT-AUTOSET": 0, "CT-RS": 48, "MENU-SR": 16, "MENU-MEASURE": 22, "MENU-ACQUIRE": 18, "MENU-UTILITY": 36, "MENU-CURSOR": 20, "MENU-DISPLAY": 4,
    "VT-MATH-MENU": 84, "VT-CH1-MENU": 50, "VT-CH1-PSUB": 41, "VT-CH1-PADD": 44, "VT-CH1-PZERO": 42, "VT-CH1-VBSUB": 92, "VT-CH1-VBADD": 88,
    "VT-CH2-MENU": 68, "VT-CH2-PSUB": 124, "VT-CH2-PADD": 125, "VT-CH2-PZERO": 121, "VT-CH2-VBSUB": 8, "VT-CH2-VBADD": 8,
    "HZ-PSUB": 108, "HZ-PADD": 104, "HZ-TBSUB": 25, "HZ-TBADD": 24, "TG-MENU": 96, "TG-PSUB": 72, "TG-PADD": 77, "TG-PZERO": 74,
}


def _clean(v, n=80):
    return re.sub(r"[^\x20-\x7e]", "", str(v)).strip()[:n]


def parse_sys_inf(text):
    """``[DST type]dst1202b`` (value on the same line) or ``[DST type]`` followed by the value line -> {dst_type: ..., soft_version: ...}.
    Sections whose name mentions a serial or a mac are dropped."""
    out, name = {}, None
    for ln in (text or "").splitlines():
        m = re.match(r"^\s*\[([^\]]{1,40})\]\s*(.*)$", ln)
        if m:
            name = re.sub(r"[^a-z0-9]+", "_", m.group(1).strip().lower()).strip("_")
            val = m.group(2).strip()
            if re.search(r"serial|mac|passw|key", name):
                name = None
                continue
            if val:
                out[name] = _clean(val)
                name = None
            continue
        if name and ln.strip():
            out[name] = _clean(ln)
            name = None
    return out


def parse_eeprom(text):
    """EEPROM / production text -> (options {name: value}, unlisted names [..], withheld count).  Values only for ``EEPROM_OPTIONS``."""
    opts, unlisted, withheld = {}, [], 0
    for ln in re.sub(r"\x00+", "\n", text or "").splitlines():
        m = re.match(r"^\s*\[([^\]]{1,40})\]\s*(.*)$", ln)
        if not m:
            continue
        name = m.group(1).strip().lower()
        if re.search(r"serial|mac|passw|ssid|key code", name):
            withheld += 1
            continue
        if name in EEPROM_OPTIONS:
            v = _clean(m.group(2), 16)
            if re.fullmatch(r"[0-9A-Za-z._-]{0,16}", v):
                opts[name] = v
        elif re.fullmatch(r"[a-z ]{1,24}", name) and name not in unlisted:
            unlisted.append(name)
    return opts, unlisted, withheld


def parse_cpuinfo(text):
    out = {}
    for ln in (text or "").splitlines():
        m = re.match(r"^\s*([A-Za-z][A-Za-z ]*?)\s*:\s*(.*)$", ln)
        if not m:
            continue
        k = m.group(1).strip().lower()
        v = _clean(m.group(2))
        if k in ("processor", "model name") and "processor" not in out:
            out["processor"] = v
        elif k == "hardware":
            out["hardware"] = v
        elif k == "revision":
            out["revision"] = v
        elif k == "bogomips":
            out["bogomips"] = v
        elif k == "cpu architecture":
            out["architecture"] = v
        elif k == "cpu part":
            out["part"] = v
        elif k == "features":
            out["features"] = v
    return out


def parse_proc_version(text):
    m = re.search(r"Linux version (\S+)", text or "")
    b = re.search(r"(#\d+ .*?)\s*$", (text or "").strip().splitlines()[0] if (text or "").strip() else "")
    return {"release": m.group(1) if m else None, "build": _clean(b.group(1), 80) if b else None}


def parse_meminfo_total(text):
    m = re.search(r"^MemTotal:\s+(\d+)\s*kB", text or "", re.M)
    return int(m.group(1)) if m else None


def parse_mtd(text):
    out = []
    for ln in (text or "").splitlines():
        m = re.match(r'^(mtd\d+):\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+"([^"]{0,32})"', ln)
        if m:
            out.append({"dev": m.group(1), "size": m.group(2).lower(), "erasesize": m.group(3).lower(), "name": m.group(4)})
    return out


def mtd_layout(parts):
    return ",".join(f"{p['name']}:{p['size']}:{p['erasesize']}" for p in parts) or None


def parse_md5_lines(text):
    out = {}
    for ln in (text or "").splitlines():
        m = re.match(r"^([0-9a-f]{32})\s+\*?(\S+)\s*$", ln.strip())
        if m:
            out[m.group(2)] = m.group(1)
    return out


def parse_fb_virtual(text):
    m = re.match(r"^\s*(\d+)\s*,\s*(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def first_int(text):
    m = re.match(r"^\s*(\d+)\s*$", (text or "").strip().splitlines()[0] if (text or "").strip() else "")
    return int(m.group(1)) if m else None


_NAME = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,23}$")
_LEDTXT = re.compile(r"^[A-Za-z0-9 _.+/-]{0,24}$")
_TOP = ("schema", "created", "tool", "keys", "skipped", "f_keys", "knobs", "leds", "leds_source", "notes", "counts")
MAX_PANEL_BYTES = 40000


def _ints(v, n):
    return [int(x) for x in v[:n] if isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 65535] if isinstance(v, list) else []


def sanitize_panel(obj):
    """Check and normalise a loaded panel.json.  -> (clean dict, None) or (None, reason).  Unknown keys are dropped."""
    if not isinstance(obj, dict):
        return None, "panel file is not a JSON object"
    if not str(obj.get("schema", "")).startswith("opentrace-panel/"):
        return None, "schema is not opentrace-panel/<n>"
    if len(json.dumps(obj)) > MAX_PANEL_BYTES:
        return None, "panel file is larger than 40 KB"
    c = {"schema": PANEL_SCHEMA if obj["schema"] == PANEL_SCHEMA else str(obj["schema"])[:24], "created": _clean(obj.get("created", ""), 24),
         "tool": _clean(obj.get("tool", ""), 40), "keys": {}, "skipped": [], "f_keys": [], "knobs": [], "leds": {}, "leds_source": None,
         "notes": [], "counts": {}}
    for k, v in (obj.get("keys") or {}).items() if isinstance(obj.get("keys"), dict) else []:
        if _NAME.match(str(k)) and isinstance(v, dict) and isinstance(v.get("code"), int) and not isinstance(v.get("code"), bool):
            c["keys"][k] = {"code": v["code"], "extra": _ints(v.get("extra"), 64)}
    for fld in ("skipped", "f_keys"):
        c[fld] = [str(x) for x in (obj.get(fld) or [])[:64] if _NAME.match(str(x))] if isinstance(obj.get(fld), list) else []
    for kb in (obj.get("knobs") or [])[:16] if isinstance(obj.get("knobs"), list) else []:
        if isinstance(kb, dict) and _NAME.match(str(kb.get("id", ""))):
            c["knobs"].append({"id": kb["id"], "add": str(kb.get("add") or "")[:24], "sub": str(kb.get("sub") or "")[:24], "cycle": _ints(kb.get("cycle"), 8),
                               "push": (str(kb["push"])[:24] if kb.get("push") else None), "push_code": kb.get("push_code") if isinstance(kb.get("push_code"), int) else None,
                               "effect_seen": _clean(kb.get("effect_seen") or "", 40) or None})
    for b, v in (obj.get("leds") or {}).items() if isinstance(obj.get("leds"), dict) else []:
        if str(b) in "01234567" and len(str(b)) == 1 and isinstance(v, dict) and _LEDTXT.match(str(v.get("led", ""))):
            c["leds"][str(b)] = {"mask": f"0x{1 << int(b):02x}", "led": str(v.get("led", "")).strip(), "note": _clean(v.get("note", ""), 60)}
    c["leds_source"] = _clean(obj.get("leds_source") or "", 20) or None
    c["notes"] = [_clean(x, 200) for x in (obj.get("notes") or [])[:10]] if isinstance(obj.get("notes"), list) else []
    c["counts"] = panel_counts(c)
    dropped = sorted(set(obj) - set(_TOP))
    if dropped:
        c["notes"].append("unknown keys dropped: " + ", ".join(_clean(x, 24) for x in dropped[:10]))
    return c, None


def panel_counts(p):
    knobs = p.get("knobs") or []
    return {"keys_learned": len(p.get("keys") or {}), "keys_skipped": len(p.get("skipped") or []), "f_keys": len(p.get("f_keys") or []),
            "knobs": len(knobs), "push_knobs": sum(1 for k in knobs if k.get("push")), "leds": len(p.get("leds") or {})}


def led_name(s):
    s = re.sub(r"\s+", " ", str(s or "").strip().upper())
    return LED_SYNONYMS.get(s, s)


def _g(o, *path):
    for p in path:
        if not isinstance(o, dict):
            return None
        o = o.get(p)
    return o


def _item_text(it):
    return it.get("text") if isinstance(it, dict) and it.get("ok") else None


def facts(r):
    """Flat {key: str or None} of what the report says about the device; works on new reports (with ``variant``) and on older ones."""
    v, dev, rg, u = r.get("variant") or {}, r.get("device") or {}, r.get("registers") or {}, r.get("usb") or {}
    f = dict.fromkeys(REFERENCE)
    if u.get("vid") and u.get("pid"):
        f["usb_id"] = f"{u['vid']}:{u['pid']}"
    sysinf = _g(v, "model", "sys_inf") or parse_sys_inf(_item_text(dev.get("sys_inf")))
    f["dst_type"], f["soft_version"], f["fpga_text"] = sysinf.get("dst_type"), sysinf.get("soft_version"), sysinf.get("fpga_version")
    d = _g(rg, "values", "0x13")
    if d is None and f["fpga_text"]:
        try:
            d = int(f["fpga_text"], 16) & 0xFFFF
        except ValueError:
            d = None
    f["fpga_design"] = None if d is None else f"0x{d:04x}"
    files = _g(v, "fpga", "files") or {}
    f["rbf_size"] = None if _g(files, "/dn.rbf", "size") is None else str(files["/dn.rbf"]["size"])
    f["rbf_md5"] = _g(files, "/dn.rbf", "md5")
    f["keyprotocol_md5"] = _g(files, "/keyprotocol.inf", "md5")
    f["protocol_md5"] = _g(files, "/protocol.inf", "md5")
    opts, ok = _g(v, "model", "eeprom_options"), _g(v, "model", "eeprom_ok")
    if ok and isinstance(opts, dict):
        for k in EEPROM_OPTIONS:
            f[f"eeprom_{k}"] = opts.get(k, "absent")
    sysd = v.get("system") or {}
    f["cpu_processor"], f["cpu_hardware"] = _g(sysd, "cpu", "processor"), _g(sysd, "cpu", "hardware")
    f["kernel_release"], f["kernel_build"] = _g(sysd, "kernel_info", "release"), _g(sysd, "kernel_info", "build")
    cl = _item_text(sysd.get("cmdline"))
    f["cmdline"] = _clean(cl, 300) if cl and cl.strip() else None
    f["mem_total_kb"] = None if sysd.get("mem_total_kb") is None else str(sysd["mem_total_kb"])
    f["mtd_layout"] = mtd_layout(sysd.get("mtd_partitions") or [])
    ft = sorted(set(sysd.get("flash_types") or []))
    f["flash_type"] = ",".join(ft) if ft else None
    disp = v.get("display") or {}
    f["fb_bpp"] = None if disp.get("bits_per_pixel") is None else str(disp["bits_per_pixel"])
    f["fb_width"] = None if disp.get("width") is None else str(disp["width"])
    panel = _g(v, "panel", "data")
    if isinstance(panel, dict):
        c = panel_counts(panel)
        f["panel_f_keys"], f["panel_knobs"], f["panel_push_knobs"], f["panel_keys"] = (str(c[k]) for k in ("f_keys", "knobs", "push_knobs", "keys_learned"))
        keys = panel.get("keys") or {}
        gone = sorted(n for n in REF_KEY_CODES if n not in keys)
        f["panel_missing"] = "none" if not gone else ", ".join(gone)
        common = [n for n in REF_KEY_CODES if n in keys]
        eq = sum(1 for n in common if keys[n].get("code") == REF_KEY_CODES[n])
        f["panel_codes"] = "all equal" if common and eq == len(common) else (f"{eq} of {len(common)} equal" if common else None)
        leds = panel.get("leds") or {}
        if leds:
            f["panel_leds"] = " ".join(f"{b}:{led_name(leds[str(b)]['led']) if str(b) in leds else '?'}" for b in REF_LEDS)
    return f


def _same(key, ours, theirs):
    if key == "mem_total_kb":
        try:
            return abs(int(theirs) - int(ours)) <= TOL_MEM * int(ours)
        except ValueError:
            return False
    if key == "panel_leds":
        t = dict(p.split(":", 1) for p in theirs.split())
        return all(t.get(str(b)) == n for b, n in REF_LEDS.items())
    return str(ours).strip() == str(theirs).strip()


def verdict(key, ours, theirs):
    if ours is None or theirs is None:
        return "unknown"
    if key == "panel_leds":
        t = dict(p.split(":", 1) for p in theirs.split())
        if any(t.get(str(b)) not in (None, "?") and t.get(str(b)) != n for b, n in REF_LEDS.items()):
            return "differs"
        return "unknown" if any(t.get(str(b)) in (None, "?") for b in REF_LEDS) else "same"
    return "same" if _same(key, ours, theirs) else "differs"


def compare_items(r):
    """The comparison list of a report: [{key, label, ours, theirs, verdict}] in the order of ``REFERENCE``."""
    f = facts(r)
    return [{"key": k, "label": lab, "ours": ours, "theirs": f[k], "verdict": verdict(k, ours, f[k])} for k, (lab, ours) in REFERENCE.items()]


def compare_counts(items):
    return {k: sum(1 for i in items if i["verdict"] == k) for k in VERDICTS}
