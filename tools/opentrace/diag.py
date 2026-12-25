"""Support report ``opentrace-diag/1``: read-only facts about the PC, the USB link and the scope,
with personal data removed, as JSON plus a Markdown ticket.

    from opentrace import diag
    report = diag.collect_report(transport=SimTransport("sine"), sim=True)
    diag.write_report(report, "my-report")          # my-report.json and my-report.md

Rules: nothing is ever written to the scope (no register write, no file write, no CONFIG, no key); every stage catches its
own exceptions and puts the text into its ``error`` field; redaction runs once over the finished report.
"""
from __future__ import annotations

import datetime
import json
import os
import platform
import re
import socket
import statistics
import struct
import sys
import time
from pathlib import Path

from . import variant as V
from ._json import to_jsonable
from .transport import OwndTransport, ShellNotAuthorized, TransportError

SCHEMA = "opentrace-diag/1"
VID, PID = 0x049F, 0x505A
FPGA_VERSION = 0x8103
SAFE_REGS = (0x0D, 0x13)                     # status and FPGA version; never the FIFO (0..3) or the key register 0x0e
# read-back table: counters, fill levels and status words; never the FIFO (0..3), the key register 0x0e,
# the big-memory path (0x11, 0x12) or the external FIFO (0x2c and up): reading those consumes data
TABLE_REGS = (0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0F, 0x10, 0x13, 0x14, 0x15)
ALL_READ_REGS = tuple(sorted(set(SAFE_REGS) | set(TABLE_REGS)))
NEVER = ["passwords", "network data", "serial numbers", "/param file contents", "vendor binaries"]
REDACTION_KINDS = ("serial", "mac", "ipv6", "ipv4", "hostname", "home")

# (key, item name, shell command, byte limit); fixed list: a user cannot add a command
SHELL_ITEMS = [
    ("uptime", "cat /proc/uptime", 200),
    ("boot_count", "cat /own/count 2>&1", 200),
    ("processes", "ps", 8000),
    ("uname", "uname -a", 400),
    ("own_listing", "ls -l /own /own/ui 2>&1", 8000),
    ("sys_inf", "cat /sys.inf 2>&1", 2000),
    ("settings_cfg", "cat /own/ui/settings.cfg 2>&1", 8000),
    ("keys_cfg", "cat /own/ui/keys.cfg 2>&1", 8000),
    ("unknown_keys", "cat /tmp/otd.keys 2>&1", 2000),
    ("kernel_log", "dmesg | tail -n 60", 6000),
    ("df", "df", 3000),
    ("free", "free 2>&1 || head -n 6 /proc/meminfo", 2000),
]
VENDOR_ITEMS = ("uptime", "processes", "uname", "own_listing", "sys_inf")      # the original program's shell is slow: only these
# the shell of the OpenTrace firmware is locked until the PC is paired (docs/host_api.md section 11): the shell fields are left out, the rest of the report is complete
SKIP_PAIR = "shell is locked: pair for the full report"
NOTE_PAIR = ("The scope's shell is locked until this PC is paired, so the shell based fields (processes, file list, settings.cfg, kernel log, version files ...) were left out; "
             "everything that does not need the shell is in the report; pair for the full report: `opentrace --device pair` (press the blinking MATH key at the scope), then run diag again.")

# features stage: names of the enums in target/otd (menu.c, tips.c, insight.h, ui.c, busview.c)
SOUND_LEVELS = ("off", "quiet", "normal", "loud")
SCHEME_NAMES = ("Classic", "Panel", "High contrast", "Colour-blind safe")
ANNOTATE_MODES = ("off", "auto", "full")
BUSVIEW_MODES = ("off", "offer", "auto")
TIP_NAMES = ("tour", "annotate", "separated", "noisy", "clipped", "small", "burst", "glitch", "tourdone", "zoom", "menu", "bus", "sound", "scheme", "pins", "welcome")
FEATURE_GAPS = ["Only values that otd saves in settings.cfg are visible: a key that was never changed is absent (listed in unsaved_keys) and means the firmware default.",
                "Insight cost (0x6e op 0 dump, layout in overlay.c insight_dump) is not decoded here; menu rows actually drawn and the buzzer hardware (direct PWM works or not) have no read path."]
FEATURE_KEYS = ("sound", "click", "geiger", "jingle", "sound_direct", "scheme", "rcards", "bg", "annot", "tourbadge", "suggest", "sub0", "sub1", "tipson", "tips",
                "menurows", "fkeys", "bvm", "bvy")

# variant stage: (key, command, byte limit, also on the original program); read-only, fixed list
VARIANT_SHELL = [
    ("proc_version", "cat /proc/version", 600, True),
    ("cmdline", "cat /proc/cmdline", 800, True),
    ("cpuinfo", "cat /proc/cpuinfo", 2000, True),
    ("meminfo", "head -n 8 /proc/meminfo", 800, True),
    ("mtd", "cat /proc/mtd", 1500, True),
    ("flash_types", "cat " + " ".join(f"/sys/class/mtd/mtd{n}/type" for n in V.MTD_TYPE_DEVICES), 300, False),
    ("partitions", "cat /proc/partitions", 1500, False),
    ("mounts", "cat /proc/mounts", 3000, False),
    ("modules", "cat /proc/modules", 3000, False),
    ("fb_bpp", "cat /sys/class/graphics/fb0/bits_per_pixel", 100, True),
    ("fb_virtual", "cat /sys/class/graphics/fb0/virtual_size", 100, True),
    ("fb_stride", "cat /sys/class/graphics/fb0/stride", 100, True),
    ("fb_name", "cat /sys/class/graphics/fb0/name", 100, True),
    ("fb_modes", "cat /sys/class/graphics/fb0/modes", 300, False),
    ("file_sizes", "ls -l " + " ".join(V.FILES_HASHED), 800, True),
    ("file_md5", "md5sum " + " ".join(V.FILES_HASHED), 600, True),
]
EEPROM_CMD = "cat /i2c.log"                                       # only the option lines are kept (variant.parse_eeprom); the text is never stored
EEPROM_CMD_SLOW = "grep -e pcb -e lcd -e front -e usb -e touch -e net -e iso -e buf -e sd -e vei -e dds -e key -e bw /i2c.log"
TIMING_RECORDS = 5
VENDOR_LIMIT = 2000

# STATUS (0x71) layout, (key, offset, struct format)
STATUS_FIELDS = [
    ("state", 0, "B"), ("flags", 1, "B"), ("timebase", 2, "B"), ("slope", 3, "B"), ("level", 4, "h"), ("sensitivity", 6, "H"),
    ("auto", 8, "B"), ("mode", 9, "B"), ("sleep_after_s", 10, "I"), ("idle_s", 14, "I"), ("backlight", 18, "B"),
    ("waveforms_per_s", 19, "I"), ("records_total", 23, "I"), ("sample_period_ns", 27, "I"), ("last_status_reg", 31, "H"),
    ("trigger_dac", 33, "H"),
    ("menu_page", 81, "b"), ("popups", 82, "B"), ("cards", 83, "B"), ("persistence", 84, "B"), ("averaging", 85, "B"),
    ("autoset_running", 86, "B"), ("brightness", 87, "B"), ("remote_active", 88, "B"),
    ("hist_kind1", 89, "B"), ("hist_kind2", 90, "B"), ("spectrum_peak1_hz", 91, "I"), ("spectrum_peak2_hz", 95, "I"),
    ("trigger_type", 99, "B"), ("pulse_neg", 100, "B"), ("pulse_when", 101, "B"), ("pulse_time_ns", 102, "I"),
    ("detect_state", 106, "B"), ("detect_step", 107, "B"), ("detect_timebase", 108, "B"), ("detect_hint", 109, "B"),
    ("history_count", 110, "H"), ("history_capacity", 112, "H"), ("history_pos", 114, "H"), ("history_stored", 116, "I"),
    ("history_seq", 120, "I"), ("history_flags", 124, "B"), ("history_stride", 125, "B"), ("search_type", 126, "B"),
    ("search_state", 127, "B"), ("search_hits", 128, "H"), ("copy_us", 130, "I"), ("read_us", 134, "I"), ("clear_us", 138, "I"),
    ("interval_us", 142, "I"), ("pre_us", 146, "I"), ("blind_us", 150, "I"), ("rate_x100", 154, "I"), ("dead_permille", 158, "H"),
    ("last_read_us", 160, "I"), ("min_read_us", 164, "I"), ("max_read_us", 168, "I"),
    ("swtrig_mode", 172, "B"), ("swtrig_state", 173, "B"), ("swtrig_every", 174, "B"), ("swtrig_list", 175, "B"),
    ("swtrig_tested", 176, "I"), ("swtrig_matches", 180, "I"), ("swtrig_rate_x100", 184, "I"),
    ("settings_writes", 188, "I"), ("cursors_on", 192, "B"), ("cursor_sel", 193, "B"), ("cursor_t1", 194, "h"),
    ("cursor_t2", 196, "h"), ("cursor_v1", 198, "h"), ("cursor_v2", 200, "h"), ("card_meas", 202, "6B"),
    ("log_running", 208, "B"), ("log_rows", 209, "I"), ("log_size", 213, "I"),
    ("mask_state", 217, "B"), ("mask_pass", 218, "I"), ("mask_fail", 222, "I"), ("refs_stored", 226, "B"), ("refs_shown", 227, "B"),
    ("mask_max_out", 228, "B"), ("mask_violations", 229, "H"),
    ("math_on", 231, "B"), ("math_op", 232, "B"), ("math_scale", 233, "B"), ("math_shift", 234, "b"), ("math_cards", 235, "B"),
    ("math_detect", 236, "B"),
    ("profile_state", 312, "B"), ("profile_reason", 313, "B"), ("profile_fingerprint", 314, "I"),      # device profile (opentrace/profile.py): 0 supported, 1 readonly, 2 unknown, 3 unchecked
]
STATE_TEXT = ("run", "stopped", "single armed", "single done")


_DROP = re.compile(r"\b(passw\w*|passphrase|psk|secret|token|e?ssid|wpa\w*)\b", re.I)
_MAC = re.compile(r"\b[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}\b")
_H = r"[0-9A-Fa-f]{1,4}"
_IPV6 = re.compile(rf"(?<![\w:])(?:(?:{_H}:){{7}}{_H}|(?:{_H}(?::{_H}){{0,6}})?::(?:{_H}(?::{_H}){{0,6}})?)(?![\w:])")
_IPV4 = re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\w.])")
_HOME = re.compile(r"(/home/|/Users/|[A-Za-z]:\\Users\\)(?!<user>)[^/\\\s:\"']+")
_SERIAL_LINE = re.compile(r"(?im)^([^\n]*\bserial\b[^\n:=]*[:=][ \t]*)(?!<serial>)(\S[^\n]*)$")


class Redactor:
    """Removes personal data from strings and counts what it did.  Idempotent: its own placeholders are not matched again."""

    def __init__(self, hostnames=None, serials=()):
        self.counts = {k: 0 for k in REDACTION_KINDS}
        self.dropped = 0
        self.serials = []
        self.hosts = []
        for h in (hostnames if hostnames is not None else self._own_hosts()):
            self.add_host(h)
        for s in serials:
            self.add_serial(s)

    @staticmethod
    def _own_hosts():
        out = []
        for f in (socket.gethostname, platform.node):
            try:
                out.append(f())
            except Exception:
                pass
        return out

    def add_serial(self, s):
        s = (s or "").strip()
        if len(s) >= 3 and s not in self.serials:
            self.serials.append(s)

    def add_host(self, h):
        h = (h or "").strip()
        if len(h) >= 3 and h.lower() != "localhost" and h.lower() not in self.hosts:
            self.hosts.append(h.lower())
            self.hosts.append(h.split(".")[0].lower()) if len(h.split(".")[0]) >= 3 else None

    def _sub(self, kind, pattern, repl, text):
        def f(m):
            if callable(repl):
                r = repl(m)
                if r is None:
                    return m.group(0)
            else:
                r = repl
            self.counts[kind] += 1
            return r
        return pattern.sub(f, text)

    def text(self, s):
        if not isinstance(s, str) or not s:
            return s
        lines = s.split("\n")
        kept = [ln for ln in lines if not _DROP.search(ln)]
        self.dropped += len(lines) - len(kept)
        s = "\n".join(kept)
        for ser in sorted(self.serials, key=len, reverse=True):
            s = self._sub("serial", re.compile(re.escape(ser)), "<serial>", s)
        s = self._sub("serial", _SERIAL_LINE, lambda m: m.group(1) + "<serial>", s)
        s = self._sub("mac", _MAC, "<mac>", s)
        s = self._sub("ipv6", _IPV6, lambda m: None if m.group(0) == "::" else "<ipv6>", s)
        s = self._sub("ipv4", _IPV4, lambda m: None if m.group(0) in ("127.0.0.1", "0.0.0.0") else "<ipv4>", s)
        for h in sorted(set(self.hosts), key=len, reverse=True):
            s = self._sub("hostname", re.compile(r"(?<![\w-])" + re.escape(h) + r"(?![\w-])", re.I), "<host>", s)
        s = self._sub("home", _HOME, lambda m: m.group(1) + "<user>", s)
        return s

    def walk(self, o):
        if isinstance(o, str):
            return self.text(o)
        if isinstance(o, dict):
            return {k: self.walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [self.walk(v) for v in o]
        return o


def _err(e):
    return f"{type(e).__name__}: {e}"


def _cut(text, n):
    text = text if isinstance(text, str) else str(text)
    if len(text) > n:
        return text[:n], True
    return text, False


def _item(text="", error=None, truncated=False, skipped=None):
    d = {"ok": error is None and skipped is None, "text": text, "error": error, "truncated": truncated}
    if skipped:
        d["skipped"] = skipped
    return d


def _stage(report, name, fn, *args):
    """Run one collection stage; an exception becomes the stage's ``error`` field and the report goes on."""
    try:
        fn(*args)
    except BaseException as e:           # noqa: BLE001 - a report must never be aborted (KeyboardInterrupt is re-raised below)
        if isinstance(e, KeyboardInterrupt):
            raise
        sec = report.get(name)
        if isinstance(sec, dict):
            sec["error"] = _err(e)
        elif isinstance(sec, list):
            sec.append({"name": "stage", "ok": False, "ms": 0, "detail": None, "error": _err(e)})


def _version():
    try:
        from importlib.metadata import version
        return version("opentrace")
    except Exception:
        return "unknown"


def empty_report(kind="cli", sim=False, device=True, no_device=False):
    return {
        "schema": SCHEMA,
        "tool": {"name": "opentrace", "version": _version(), "kind": kind},
        "created": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": {"sim": bool(sim), "device": bool(device), "no_device": bool(no_device)},
        "host": {"os": None, "os_release": None, "distro": None, "arch": None, "python": None, "libusb": None, "numpy": None,
                 "udev": None, "browser": None, "webusb": None, "error": None},
        "usb": {"state": "skipped", "vid": None, "pid": None, "manufacturer": None, "product": None, "serial_present": None,
                "serial": None, "bcd_device": None, "bcd_usb": None, "speed": None, "device_class": None, "configurations": [],
                "kernel_drivers": {}, "cdc_subset_bound": None, "sysfs_path": None, "skipped": None, "error": None},
        "link": {"ok": False, "transport": None, "kick_needed": None, "echo_ms": None, "echo_attempts": 0, "commands": [],
                 "skipped": None, "error": None},
        "device": {"identity": {"kind": "unknown", "evidence": None, "error": None},
                   "status": {"ok": False, "length": None, "fields": {}, "error": None},
                   **{k: _item(skipped="not collected") for k, _, _ in SHELL_ITEMS},
                   "uptime_s": None,
                   "otd": {"size": None, "md5": None, "prev_exists": None, "error": None},
                   "log": {"info": None, "tail": _item(skipped="not collected"), "error": None},
                   "param_sav": {"files": [], "error": None},
                   "analog_writer": {"ok": False, "error": None},
                   "skipped": None, "error": None},
        "registers": {"ok": False, "values": {}, "fpga_version_known": None, "table": {}, "table_errors": {}, "skipped": None, "error": None},
        "selftest": [],
        "privacy": {"applied": False, "redactions": {k: 0 for k in REDACTION_KINDS}, "dropped_lines": 0, "never_included": list(NEVER)},
        "notes": [],
        "variant": empty_variant(),
        "features": empty_features(),
    }


def empty_features():
    return {"settings_ok": None, "sound": {}, "scheme": {}, "annotation": {}, "busview": {}, "insight": {}, "menu": {}, "pins": {}, "tips": {},
            "cost": {"busview": None, "loop": None}, "unsaved_keys": [], "gaps": list(FEATURE_GAPS), "skipped": None, "error": None}


def empty_variant():
    sk = lambda: _item(skipped="not collected")      # noqa: E731
    return {
        "model": {"dst_type": None, "soft_version": None, "fpga_version_text": None, "sys_inf": {}, "eeprom_options": {}, "eeprom_unlisted_keys": [],
                  "eeprom_withheld": 0, "eeprom_ok": None, "usb_product": None, "skipped": None, "error": None},
        "fpga": {"design_version": None, "design_version_hex": None, "known": None, "files": {}, "skipped": None, "error": None},
        "system": {"kernel": sk(), "kernel_info": {"release": None, "build": None}, "cmdline": sk(), "cpuinfo": sk(), "cpu": {}, "meminfo": sk(),
                   "mem_total_kb": None, "mtd": sk(), "mtd_partitions": [], "flash_types_item": sk(), "flash_types": [], "partitions": sk(),
                   "mounts": sk(), "modules": sk(), "skipped": None, "error": None},
        "timing": {"acquire_ms": [], "acquire_median_ms": None, "record_rate_hz": None, "echo_ms": None, "usb_speed": None, "usb_bulk_kib_s": None,
                   "device": {}, "skipped": None, "error": None},
        "display": {"bits_per_pixel": None, "virtual_size": None, "width": None, "height": None, "stride": None, "name": None, "modes": sk(),
                    "skipped": None, "error": None},
        "panel": {"supplied": False, "data": None, "skipped": "no panel.json given (python3 tools/learn_panel.py, then diag --panel FILE)", "error": None},
        "led_lab": {"supplied": False, "source": None, "bits": {}},
        "compare": {"reference": "own DSO5072P", "items": [], "counts": {"same": 0, "differs": 0, "unknown": 0}},
        "skipped": None,
        "error": None,
    }


def collect_host(report):
    h = report["host"]
    h["os"], h["os_release"], h["arch"] = platform.system(), platform.release(), platform.machine()
    h["python"] = platform.python_version()
    try:
        import numpy
        h["numpy"] = numpy.__version__
    except Exception:
        pass
    if h["os"] == "Linux":
        try:
            for ln in Path("/etc/os-release").read_text().splitlines():
                if ln.startswith("PRETTY_NAME="):
                    h["distro"] = ln.split("=", 1)[1].strip().strip('"')
        except Exception:
            pass
        paths = [Path("/etc/udev/rules.d/70-hantek-dso.rules"), Path("/usr/lib/udev/rules.d/70-hantek-dso.rules"),
                 Path("/lib/udev/rules.d/70-hantek-dso.rules")]
        found = next((str(p) for p in paths if p.exists()), None)
        h["udev"] = {"rule_installed": found is not None, "path": found}
    lib = {"pyusb": None, "backend": None, "libusb": None}
    try:
        import usb
        lib["pyusb"] = getattr(usb, "__version__", None)
        try:
            import usb.backend.libusb1 as lb
            be = lb.get_backend()
            lib["backend"] = type(be).__module__ if be is not None else None
            if be is not None:
                try:
                    import ctypes
                    v = be.lib.libusb_get_version().contents
                    lib["libusb"] = f"{v.major}.{v.minor}.{v.micro}"
                except Exception:
                    pass
        except Exception:
            pass
    except Exception as e:
        h["error"] = "pyusb: " + _err(e)
    h["libusb"] = lib


_SPEED = {"1.5": "low", "12": "full", "480": "high", "5000": "super", "10000": "super"}
_EPTYPE = {0: "control", 1: "iso", 2: "bulk", 3: "interrupt"}


def _rd(p):
    try:
        return Path(p).read_text().strip()
    except Exception:
        return None


def _hex4(s):
    return None if s is None else s.strip().lower().zfill(4)


def usb_from_sysfs(root="/sys/bus/usb/devices", vid=VID, pid=PID):
    """The scope's descriptors and the bound kernel drivers from sysfs.  Reads files only; the device is not opened."""
    base = Path(root)
    if not base.is_dir():
        return None
    for d in sorted(base.iterdir()):
        if _rd(d / "idVendor") == f"{vid:04x}" and _rd(d / "idProduct") == f"{pid:04x}":
            break
    else:
        return None
    u = {"state": "found", "vid": f"{vid:04x}", "pid": f"{pid:04x}", "manufacturer": _rd(d / "manufacturer"),
         "product": _rd(d / "product"), "bcd_device": _hex4(_rd(d / "bcdDevice")), "sysfs_path": d.name}
    ser = _rd(d / "serial")
    u["serial_present"] = ser is not None
    u["serial"] = "<redacted>" if ser else None
    u["_serial_value"] = ser
    v = _rd(d / "version")
    u["bcd_usb"] = v.replace(".", "").zfill(4) if v else None
    u["speed"] = _SPEED.get(_rd(d / "speed") or "", _rd(d / "speed"))
    cls = _rd(d / "bDeviceClass")
    u["device_class"] = int(cls, 16) if cls else None
    cfgval = _rd(d / "bConfigurationValue")
    ifaces, drivers = [], {}
    for idir in sorted(d.glob(d.name + ":*")):
        num = _rd(idir / "bInterfaceNumber")
        if num is None:
            continue
        eps = []
        for e in sorted(idir.glob("ep_*")):
            addr = _rd(e / "bEndpointAddress")
            attr = _rd(e / "bmAttributes")
            mp = _rd(e / "wMaxPacketSize")
            eps.append({"address": f"0x{int(addr, 16):02x}" if addr else None,
                        "direction": "in" if addr and int(addr, 16) & 0x80 else "out",
                        "type": _EPTYPE.get(int(attr, 16) & 3) if attr else None, "max_packet": int(mp, 16) if mp else None})
        n = int(num, 16)
        drv = idir / "driver"
        drivers[str(n)] = os.path.basename(os.path.realpath(drv)) if drv.exists() else None
        g = lambda f: (int(_rd(idir / f), 16) if _rd(idir / f) else None)      # noqa: E731
        ifaces.append({"number": n, "alt": g("bAlternateSetting"), "class": g("bInterfaceClass"), "subclass": g("bInterfaceSubClass"),
                       "protocol": g("bInterfaceProtocol"), "endpoints": eps})
    u["configurations"] = [{"value": int(cfgval) if cfgval and cfgval.isdigit() else None, "interfaces": ifaces}]
    u["kernel_drivers"] = drivers
    u["cdc_subset_bound"] = any(v == "cdc_subset" for v in drivers.values())
    return u


def usb_from_pyusb(vid=VID, pid=PID):
    """Fallback for systems without sysfs (Windows, macOS).  Reads descriptors; does not claim or configure anything."""
    import usb.core
    import usb.util
    dev = usb.core.find(idVendor=vid, idProduct=pid)
    if dev is None:
        return None
    u = {"state": "found", "vid": f"{vid:04x}", "pid": f"{pid:04x}", "bcd_device": f"{dev.bcdDevice:04x}", "bcd_usb": f"{dev.bcdUSB:04x}",
         "device_class": dev.bDeviceClass, "speed": {1: "low", 2: "full", 3: "high", 4: "super"}.get(getattr(dev, "speed", None))}
    for key, idx in (("manufacturer", dev.iManufacturer), ("product", dev.iProduct)):
        try:
            u[key] = usb.util.get_string(dev, idx) if idx else None
        except Exception:
            u[key] = None
    try:
        ser = usb.util.get_string(dev, dev.iSerialNumber) if dev.iSerialNumber else None
    except Exception:
        ser = None
    u["serial_present"] = bool(dev.iSerialNumber)
    u["serial"] = "<redacted>" if ser else None
    u["_serial_value"] = ser
    cfgs, drivers = [], {}
    for cfg in dev:
        ifaces = []
        for itf in cfg:
            eps = [{"address": f"0x{e.bEndpointAddress:02x}", "direction": "in" if e.bEndpointAddress & 0x80 else "out",
                    "type": _EPTYPE.get(e.bmAttributes & 3), "max_packet": e.wMaxPacketSize} for e in itf]
            ifaces.append({"number": itf.bInterfaceNumber, "alt": itf.bAlternateSetting, "class": itf.bInterfaceClass,
                           "subclass": itf.bInterfaceSubClass, "protocol": itf.bInterfaceProtocol, "endpoints": eps})
            if os.name == "posix" and itf.bAlternateSetting == 0:
                try:
                    drivers[str(itf.bInterfaceNumber)] = "(bound, name unknown)" if dev.is_kernel_driver_active(itf.bInterfaceNumber) else None
                except Exception:
                    drivers[str(itf.bInterfaceNumber)] = None
        cfgs.append({"value": cfg.bConfigurationValue, "interfaces": ifaces})
    u["configurations"], u["kernel_drivers"] = cfgs, drivers
    u["cdc_subset_bound"] = None
    return u


def collect_usb(report, red):
    u = report["usb"]
    found = None
    if sys.platform.startswith("linux"):
        found = usb_from_sysfs()
    if found is None and not sys.platform.startswith("linux"):
        found = usb_from_pyusb()
    if found is None:
        u["state"] = "not_found"
        u["error"] = None
        return
    ser = found.pop("_serial_value", None)
    red.add_serial(ser)
    u.update(found)


class _Run:
    """One collection run on a transport: remembers the commands that were sent."""

    def __init__(self, report, tr, red, vendor=False):
        self.r, self.tr, self.red, self.vendor = report, tr, red, vendor
        self.unauth = False                 # the scope refused the shell (not paired): no further shell commands in this run

    def cmd(self, name, cmd, fn, size=None):
        """Call fn() (a link command), record name / time / size / error in link.commands; returns the result or raises."""
        t0 = time.perf_counter()
        entry = {"name": name, "cmd": cmd, "ok": False, "ms": None, "bytes": None, "error": None}
        self.r["link"]["commands"].append(entry)
        try:
            res = fn()
            entry["ok"] = True
            entry["bytes"] = size(res) if size else (len(res) if hasattr(res, "__len__") else None)
            return res
        except BaseException as e:      # noqa: BLE001
            if isinstance(e, KeyboardInterrupt):
                raise
            entry["error"] = _err(e)
            raise
        finally:
            entry["ms"] = round((time.perf_counter() - t0) * 1000, 2)

    def shell(self, key, command, limit):
        limit = min(limit, VENDOR_LIMIT) if self.vendor else limit
        if self.unauth:
            return _item(skipped=SKIP_PAIR)
        try:
            out = self.cmd("shell:" + key, "0x11", lambda: self.tr.shell(command))
            text, cut = _cut(out, limit)
            return _item(text, None, cut)
        except ShellNotAuthorized:
            self.unauth = True
            return _item(skipped=SKIP_PAIR)
        except Exception as e:
            return _item("", _err(e))


def _echo_once(tr, quick=False):
    """One echo round trip in ms.  ``quick``: a single try with a short timeout (to tell the kick modes apart)."""
    t0 = time.perf_counter()
    if isinstance(tr, OwndTransport):
        dso = tr._dso()
        if quick:
            hantek = tr._load()[0]
            sent = b"\x00sync"
            dso._send(hantek.CMD_ECHO, sent)
            r = bytes(dso._recv(hantek.CMD_ECHO, timeout=800))
            if r != sent:
                raise TransportError(f"echo mismatch: {r!r}")
        else:
            dso.echo(b"sync")
    else:
        out = tr.shell("echo sync")
        if "sync" not in out:
            raise TransportError(f"echo mismatch: {out!r}")
    return (time.perf_counter() - t0) * 1000


def collect_link(report, run, open_device):
    """Echo round trips.  For the real scope also finds out whether the kick packet is needed (own service) or not (vendor program)."""
    lk = report["link"]
    tr = run.tr
    lk["transport"] = tr.name if tr is not None else "device"
    if open_device:
        tr.open()
        hantek = tr._load()[0]
        order = (False, True)
    else:
        hantek, order = None, (None,)
    last = None
    for rnd in range(3 if open_device else 1):
        for kick in order:
            if hantek is not None:
                hantek.KICK = kick
            lk["echo_attempts"] += 1
            try:
                t = run.cmd("echo", "0x00", lambda: _echo_once(tr, quick=hantek is not None), size=lambda r: 5)
                times = [t] + [_echo_once(tr) for _ in range(4)]
                lk["echo_ms"] = round(statistics.median(times), 2)
                lk["ok"] = True
                lk["kick_needed"] = kick if hantek is not None else None
                if hantek is not None and kick is False:
                    # the echo (head 0x53) is answered without the kick packet even by otd; the commands with head 0x43 are not: test one of them
                    try:
                        hantek.KICK = False
                        tr._dso()._flush()
                        t0 = time.perf_counter()
                        tr.device_request(0x71, b"")
                        if time.perf_counter() - t0 > 0.5:
                            raise TransportError("answer only after retries")
                    except Exception:
                        try:
                            tr._dso()._flush()
                        except Exception:
                            pass
                        hantek.KICK = True
                        lk["kick_needed"] = True
                    else:
                        hantek.KICK = False
                return
            except Exception as e:
                last = e
                try:
                    if hantek is not None:
                        tr._dso()._flush()
                except Exception:
                    pass
    raise last if last else TransportError("no echo")


def classify_ps(ps):
    m = re.search(r"^.*(?:^|[\s/])dso\.exe\b.*$", ps, re.M)
    if m:
        return "hantek", m.group(0).strip()
    m = re.search(r"^.*/own/otd\s+-t\b.*$", ps, re.M)
    if m:
        return "otd", m.group(0).strip()
    m = re.search(r"^.*/own/ownd\b.*$", ps, re.M)
    if m:
        return "ownd", m.group(0).strip()
    return "unknown", None


def decode_status(st):
    """STATUS (0x71) reply bytes -> {length, fields}; fields beyond the reply length are left out."""
    f = {}
    n = len(st)
    for key, off, fmt in STATUS_FIELDS:
        size = struct.calcsize("<" + fmt)
        if off + size > n:
            continue
        v = struct.unpack_from("<" + fmt, st, off)
        f[key] = list(v) if len(v) > 1 else v[0]
    if "profile_state" in f:
        from .profile import STATE_NAMES
        f["profile_state_text"] = STATE_NAMES.get(f["profile_state"])
    if "state" in f:
        f["state_text"] = STATE_TEXT[f["state"]] if f["state"] < len(STATE_TEXT) else None
    if "flags" in f:
        fl = f["flags"]
        f["triggered"], f["asleep"], f["simulated_hw"], f["fpga_present"] = (bool(fl & 1), bool(fl & 2), bool(fl & 4), bool(fl & 8))
    for k in (0, 1):
        o = 35 + 13 * k
        if o + 13 <= n:
            f[f"ch{k + 1}"] = dict(zip(("freq_mhz", "pkpk_counts", "rms_x100", "shape"), struct.unpack_from("<QhHB", st, o)))
        o = 61 + 10 * k
        if o + 10 <= n:
            ch = f.setdefault(f"ch{k + 1}", {})
            ch.update(zip(("freq_spread_ppm", "pkpk_spread_mv", "window_n", "spread_flags", "changes"), struct.unpack_from("<IHBBH", st, o)))
    return {"length": n, "fields": f}


def decode_afe(r):
    if len(r) < 22:
        raise ValueError(f"0x7c status reply too short ({len(r)} bytes)")
    en, live, fault, writes, refused, reason, b1, b2, c1, c2 = struct.unpack_from("<BBBHHBHHHH", r, 0)       # the last three words are reserved (0)
    return {"enabled": bool(en), "initialised": bool(live), "fault": bool(fault), "writes": writes, "refused": refused, "last_reason": reason,
            "cold_pos1": b1, "cold_pos2": b2, "last_code1": c1, "last_code2": c2}


def _skip_items(dev, keys, why):
    for k in keys:
        dev[k] = _item(skipped=why)


def collect_device(report, run):
    dev, tr = report["device"], run.tr
    sim = tr.name == "sim"
    keys = [k for k, _, _ in SHELL_ITEMS]
    if sim:
        dev["identity"].update(kind="simulator", evidence="SimTransport")
        _skip_items(dev, keys, "simulator")
        dev["log"]["tail"] = _item(skipped="simulator")
        dev["status"]["error"] = None
        dev["status"]["skipped"] = "simulator"
        dev["analog_writer"]["skipped"] = "simulator"
        dev["skipped"] = "simulator: the device service is not simulated"
        return
    # identity first: it decides how much is read
    ps = run.shell("processes", "ps", 8000)
    dev["processes"] = ps
    kind, ev = classify_ps(ps["text"]) if ps["ok"] else ("unknown", None)
    if run.unauth:                                                      # only our own firmware answers like this
        kind, ev = "otd", "the shell answered: not authorized (pair first)"
    dev["identity"].update(kind=kind, evidence=ev, error=ps["error"])
    run.vendor = kind == "hantek"
    todo = [k for k in keys if k != "processes"]
    for key, cmdline, limit in SHELL_ITEMS:
        if key == "processes":
            continue
        if run.vendor and key not in VENDOR_ITEMS:
            dev[key] = _item(skipped="vendor program: slow shell")
            continue
        dev[key] = run.shell(key, cmdline, limit)
    if dev["uptime"]["ok"]:
        m = re.match(r"\s*([\d.]+)", dev["uptime"]["text"])
        dev["uptime_s"] = float(m.group(1)) if m else None
    if not run.unauth:
        _stage(dev, "otd", _collect_otd, dev, run)
        _stage(dev, "param_sav", _collect_param_sav, dev, run)
    if run.vendor:
        dev["status"]["skipped"] = "vendor program"
        dev["analog_writer"]["skipped"] = "vendor program"
        dev["log"]["tail"] = _item(skipped="vendor program")
        return
    _stage(dev, "status", _collect_status, dev, run)
    _stage(dev, "log", _collect_log, dev, run)
    _stage(dev, "analog_writer", _collect_afe, dev, run)


def _collect_otd(dev, run):
    o = dev["otd"]
    it = run.shell("otd", "ls -l /own/otd /own/otd.prev 2>&1; md5sum /own/otd 2>&1", 2000)
    if it["error"]:
        raise IOError(it["error"])
    for ln in it["text"].splitlines():
        m = re.match(r"^\S+\s+\d+\s+\S+\s+\S+\s+(\d+)\s+.*\s/own/otd\s*$", ln)
        if m:
            o["size"] = int(m.group(1))
        m = re.match(r"^([0-9a-f]{32})\s+\S*/own/otd\s*$", ln)
        if m:
            o["md5"] = m.group(1)
    o["prev_exists"] = bool(re.search(r"/own/otd\.prev\s*$", it["text"], re.M)) and "No such file" not in "".join(
        ln for ln in it["text"].splitlines() if "otd.prev" in ln)


def _collect_param_sav(dev, run):
    it = run.shell("param_sav", "ls -l /param/sav 2>&1", 4000)
    if it["error"]:
        raise IOError(it["error"])
    files = []
    for ln in it["text"].splitlines():
        m = re.match(r"^-\S+\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\w+\s+\d+\s+[\d:]+\s+(.+)$", ln) or \
            re.match(r"^-\S+\s+\d+\s+\S+\s+\S+\s+(\d+)\s+.*?\s(\S+)$", ln)
        if m:
            files.append({"name": m.group(2), "size": int(m.group(1))})
    dev["param_sav"]["files"] = files           # names and sizes only, never contents


def _collect_status(dev, run):
    st = run.cmd("status", "0x71", lambda: run.tr.device_request(0x71, b""))
    d = decode_status(bytes(st))
    dev["status"].update(ok=True, length=d["length"], fields=d["fields"])


def _collect_log(dev, run):
    lg = dev["log"]
    r = bytes(run.cmd("log_info", "0x76", lambda: run.tr.device_request(0x76, b"\x00")))
    if len(r) < 44 or r[0] != 0:
        raise ValueError(f"0x76 info: unexpected reply ({len(r)} bytes, result {r[:1].hex()})")
    (running, interval, flush, mx, size, old, rows, writes, rot, dropped, pending, clock) = struct.unpack_from("<BIIIIIIIIIHI", r, 1)
    lg["info"] = {"running": bool(running), "interval_ms": interval, "flush_ms": flush, "max_bytes": mx, "size": size, "rows": rows,
                  "file_writes": writes, "rotations": rot, "dropped": dropped, "pending_bytes": pending, "device_ms": clock}
    if size == 0:
        lg["tail"] = _item("")
        return
    off = max(0, size - 2000)
    rd = bytes(run.cmd("log_tail", "0x76", lambda: run.tr.device_request(0x76, struct.pack("<BBIH", 4, 0, off, 2000))))
    if len(rd) < 9 or rd[0] != 0:
        raise ValueError("0x76 read: unexpected reply")
    text = rd[9:].decode(errors="replace")
    lg["tail"] = _item("\n".join(text.splitlines()[-20:]))


def parse_settings_cfg(text):
    """settings.cfg text -> {key: str}; lines without ``=`` are ignored, the last value of a key wins."""
    out = {}
    for ln in (text or "").splitlines():
        k, eq, v = ln.partition("=")
        if eq and re.fullmatch(r"[a-z0-9_]{1,16}", k.strip()):
            out[k.strip()] = v.strip()
    return out


def _num(cfg, key, names=None):
    """Integer value of a settings key (None if not saved) and, with ``names``, its name."""
    try:
        v = int(cfg[key], 0)
    except (KeyError, ValueError):
        return (None, None) if names is not None else None
    return (v, names[v] if 0 <= v < len(names) else "?") if names is not None else v


def decode_features(cfg):
    """The ``features`` subtree (without the link costs) from a parsed settings.cfg."""
    f = empty_features()
    lvl, lvl_n = _num(cfg, "sound", SOUND_LEVELS)
    f["sound"] = {"level": lvl, "level_name": lvl_n, "click": _num(cfg, "click"), "geiger": _num(cfg, "geiger"), "jingle": _num(cfg, "jingle"), "direct_pwm": _num(cfg, "sound_direct")}
    sc, sc_n = _num(cfg, "scheme", SCHEME_NAMES)
    f["scheme"] = {"index": sc, "name": sc_n, "background": cfg.get("bg") or None, "right_cards": _num(cfg, "rcards")}
    an, an_n = _num(cfg, "annot", ANNOTATE_MODES)
    f["annotation"] = {"mode": an, "mode_name": an_n, "tour_badge": _num(cfg, "tourbadge")}
    bv, bv_n = _num(cfg, "bvm", BUSVIEW_MODES)
    f["busview"] = {"mode": bv, "mode_name": bv_n, "enabled": None if bv is None else bv != 0, "layout": _num(cfg, "bvy")}
    f["insight"] = {"annotate": an_n, "suggestions": _num(cfg, "suggest"), "overlay_sub_masks": [_num(cfg, "sub0"), _num(cfg, "sub1")], "tour_badge": _num(cfg, "tourbadge"), "tips_on": _num(cfg, "tipson")}
    f["menu"] = {"rows": _num(cfg, "menurows"), "fkey_panel": _num(cfg, "fkeys")}
    f["pins"] = {"count": len([k for k in cfg if re.fullmatch(r"pin[a-z]", k)])}
    seen = _num(cfg, "tips")
    f["tips"] = {"on": _num(cfg, "tipson"), "seen_bits": seen, "seen": None if seen is None else [n for i, n in enumerate(TIP_NAMES) if seen >> i & 1],
                 "unseen": None if seen is None else [n for i, n in enumerate(TIP_NAMES) if not seen >> i & 1]}
    f["unsaved_keys"] = [k for k in FEATURE_KEYS if k not in cfg]
    f["settings_ok"] = True
    return f


def decode_busview_stats(r):
    """0x6e op 10 reply -> cost fields (target/otd/busview.c busview_stats)."""
    r = bytes(r)
    if len(r) < 1 + 1 + 16 + 4 + 8 + 8 + 4 or r[0] != 0:
        raise ValueError(f"0x6e op 10: unexpected reply ({len(r)} bytes)")
    st, dec, dec_max, draw, draw_max, n, gaps, recs, joins = struct.unpack_from("<BIIIIHHII", r, 1)
    feed = struct.unpack_from("<I", r, 1 + 1 + 16 + 4 + 8 + 8)[0]
    return {"state": st, "decode_us": dec, "decode_max_us": dec_max, "redraw_us": draw, "redraw_max_us": draw_max, "stream_events": n, "stream_gaps": gaps,
            "stream_records": recs, "stream_joins": joins, "feed_us": feed}


def decode_loop_accounting(r):
    """0x6e op 11 reply (read without reset) -> [{us, calls, max_us}] per section (PF_* of otd.h; the names are not in the reply)."""
    r = bytes(r)
    if len(r) < 2 or r[0] != 0 or len(r) < 2 + 16 * r[1]:
        raise ValueError(f"0x6e op 11: unexpected reply ({len(r)} bytes)")
    return [dict(zip(("us", "calls", "max_us"), struct.unpack_from("<QII", r, 2 + 16 * i))) for i in range(r[1])]


def collect_features(report, run):
    """What the newer otd features are set to (settings.cfg, read already by the device stage) and what two read-only 0x6e ops report.  Writes nothing:
    op 10 and op 11 with argument 0 only read (op 11 with 1 would reset the counters and is never sent)."""
    dev = report["device"]
    if report["mode"]["sim"] or run is None:
        report["features"]["skipped"] = "simulator" if report["mode"]["sim"] else "--no-device"
        return
    if dev["identity"]["kind"] != "otd" or dev["settings_cfg"].get("skipped"):
        report["features"]["skipped"] = "otd is not running" if dev["identity"]["kind"] != "otd" else dev["settings_cfg"]["skipped"]
        return
    cfg_item = dev["settings_cfg"]
    f = decode_features(parse_settings_cfg(cfg_item["text"])) if cfg_item["ok"] else empty_features()
    if not cfg_item["ok"]:
        f["settings_ok"] = False
        f["error"] = cfg_item["error"] or "settings.cfg not readable"
    report["features"] = f
    for key, payload, dec in (("busview", b"\x0a", decode_busview_stats), ("loop", b"\x0b\x00", decode_loop_accounting)):
        try:
            f["cost"][key] = dec(run.cmd("insight_op" + str(payload[0]), "0x6e", lambda p=payload: run.tr.device_request(0x6E, p)))
        except Exception as e:      # an older otd has no such op: the rest stays
            f["cost"][key] = {"error": _err(e)}


def _collect_afe(dev, run):
    r = bytes(run.cmd("afe_status", "0x7c", lambda: run.tr.device_request(0x7C, b"\x00")))     # op 0 = status only; never a write op
    dev["analog_writer"].update(ok=True, **decode_afe(r))


def collect_registers(report, run):
    rg = report["registers"]
    vals = {}
    try:
        for reg in SAFE_REGS:
            v = run.cmd(f"read_regs:{reg:#04x}", "0x61", lambda reg=reg: run.tr.read_regs(reg, 1), size=lambda r: 2 * len(r))
            vals[f"0x{reg:02x}"] = int(v[0])
            rg["values"] = dict(vals)
        rg["ok"] = True
        rg["fpga_version_known"] = vals.get("0x13") == FPGA_VERSION
    finally:
        _read_table(rg, run, vals)


def _read_table(rg, run, have):
    """Read-back table: one single-register read per entry of TABLE_REGS, each failure noted on its own (registers.table_errors)."""
    for reg in TABLE_REGS:
        key = f"0x{reg:02x}"
        if key in have:
            rg["table"][key] = have[key]
            continue
        try:
            v = run.cmd(f"read_regs:{key}", "0x61", lambda reg=reg: run.tr.read_regs(reg, 1), size=lambda r: 2 * len(r))
            rg["table"][key] = int(v[0])
        except Exception as e:                       # noqa: BLE001
            rg["table_errors"][key] = _err(e)
            break                                    # a dead register path would only repeat the timeout: stop at the first failure


def _check(report, name, fn):
    t0 = time.perf_counter()
    e = {"name": name, "ok": None, "ms": None, "detail": None, "error": None}
    report["selftest"].append(e)
    try:
        ok, detail = fn()
        e["ok"], e["detail"] = ok, detail
    except Exception as ex:
        e["ok"], e["error"] = False, _err(ex)
    e["ms"] = round((time.perf_counter() - t0) * 1000, 2)


def run_selftest(report, run):
    tr = run.tr
    sim = tr.name == "sim"
    vendor = run.vendor

    def echo():
        ms = _echo_once(tr)
        return True, f"{ms:.1f} ms"

    def status():
        if sim or vendor:
            return None, "not available on " + ("the simulator" if sim else "the vendor program")
        d = decode_status(bytes(tr.device_request(0x71, b"")))
        return d["length"] >= 110, f"length {d['length']}"

    def acquire():
        if vendor:
            return None, "not available on the vendor program (own service needed)"
        info, c1, c2 = tr.acquire(timeout_ms=3000)
        if c1 is None:
            return False, f"timeout (status {info.get('status')})"
        n1, n2 = len(c1), len(c2)
        return n1 == 4064 and n2 == 4064, {"samples": [n1, n2], "min": [int(c1.min()), int(c2.min())], "max": [int(c1.max()), int(c2.max())],
                                          "triggered": bool(info.get("status", 0) & 0x40)}

    def read_file():
        if sim:
            return None, "not available on the simulator"
        try:
            out = tr.shell("cat /proc/version | head -c 200")
        except ShellNotAuthorized:
            return None, SKIP_PAIR
        return bool(out.strip()), f"{len(out)} bytes"

    def register_read():
        if vendor:
            return None, "not available on the vendor program (own service needed)"
        a, b = tr.read_regs(0x13, 1), tr.read_regs(0x0D, 1)
        return True, {"0x13": int(a[0]), "0x0d": int(b[0])}

    for name, fn in (("echo", echo), ("status", status), ("acquire", acquire), ("read_file", read_file), ("register_read", register_read)):
        _check(report, name, fn)


def collect_variant(report, run, red):
    """Model strings, FPGA design, kernel / flash / memory, display, timing.  Reads only; ``run`` is None without a device."""
    v, dev = report["variant"], report["device"]
    m = v["model"]
    if dev["sys_inf"].get("ok"):
        si = V.parse_sys_inf(dev["sys_inf"]["text"])
        m["sys_inf"] = si
        m["dst_type"], m["soft_version"], m["fpga_version_text"] = si.get("dst_type"), si.get("soft_version"), si.get("fpga_version")
    m["usb_product"] = report["usb"].get("product")
    reg = report["registers"]["values"].get("0x13")
    if reg is not None:
        v["fpga"].update(design_version=reg, design_version_hex=f"0x{reg:04x}", known=reg == FPGA_VERSION)
    if run is None:
        for k in ("model", "fpga", "system", "timing", "display"):
            v[k]["skipped"] = "--no-device" if report["mode"]["no_device"] else "no device"
        return
    if not report["link"]["ok"] and run.tr.name != "sim":
        for k in ("model", "fpga", "system", "timing", "display"):
            v[k]["skipped"] = "link is down"
        return
    if run.tr.name == "sim":
        for k in ("model", "fpga", "system", "display"):
            v[k]["skipped"] = "simulator"
        _stage(v, "timing", _collect_timing, report, run)
        return
    it = {}
    for key, cmd, limit, vendor_ok in VARIANT_SHELL:
        it[key] = _item(skipped="vendor program: slow shell") if run.vendor and not vendor_ok else run.shell("variant_" + key, cmd, limit)
    _stage(v, "model", _variant_eeprom, v, run, red)
    s = v["system"]
    for key, name in (("proc_version", "kernel"), ("cmdline", "cmdline"), ("cpuinfo", "cpuinfo"), ("meminfo", "meminfo"), ("mtd", "mtd"),
                      ("flash_types", "flash_types_item"), ("partitions", "partitions"), ("mounts", "mounts"), ("modules", "modules")):
        s[name] = it[key]
    ok = lambda k: it[k]["text"] if it[k]["ok"] else ""      # noqa: E731
    s["kernel_info"] = V.parse_proc_version(ok("proc_version"))
    s["cpu"] = V.parse_cpuinfo(ok("cpuinfo"))
    s["mem_total_kb"] = V.parse_meminfo_total(ok("meminfo"))
    s["mtd_partitions"] = V.parse_mtd(ok("mtd"))
    s["flash_types"] = sorted(set(re.findall(r"^(nand|nor|dataflash|ubi|ram|rom|absent)\s*$", ok("flash_types"), re.M)))
    d = v["display"]
    d["bits_per_pixel"], d["stride"] = V.first_int(ok("fb_bpp")), V.first_int(ok("fb_stride"))
    d["width"], d["height"] = V.parse_fb_virtual(ok("fb_virtual"))
    d["virtual_size"] = ok("fb_virtual").strip() or None
    d["name"] = V._clean(ok("fb_name"), 32) or None
    d["modes"] = it["fb_modes"]
    sizes = {x["name"]: x["size"] for x in _parse_ls_files(ok("file_sizes"))}
    md5 = V.parse_md5_lines(ok("file_md5"))
    v["fpga"]["files"] = {n: {"size": sizes.get(n), "md5": md5.get(n)} for n in V.FILES_HASHED if n in sizes or n in md5}
    _stage(v, "timing", _collect_timing, report, run)


def _parse_ls_files(text):
    out = []
    for ln in (text or "").splitlines():
        m = re.match(r"^-\S+\s+\d+\s+\S+\s+\S+\s+(\d+)\s+.*?\s(/\S+)$", ln.strip())
        if m:
            out.append({"name": m.group(2), "size": int(m.group(1))})
    return out


def _variant_eeprom(v, run, red):
    """The EEPROM text holds the serial number: only the option lines are kept, the serial value is learned for redaction, the text is dropped."""
    m = v["model"]
    it = run.shell("variant_eeprom", EEPROM_CMD_SLOW if run.vendor else EEPROM_CMD, 2000 if run.vendor else 4000)
    if not it["ok"]:
        m["eeprom_ok"], m["error"] = False, it["error"]
        return
    for ser in re.findall(r"\[serial[^\]]*\][ \t]*([^\r\n\x00]+)", it["text"], re.I):
        red.add_serial(ser)
    opts, unlisted, withheld = V.parse_eeprom(it["text"])
    m["eeprom_options"], m["eeprom_unlisted_keys"], m["eeprom_withheld"] = opts, unlisted, withheld
    m["eeprom_ok"] = bool(opts)


def _collect_timing(report, run):
    t = report["variant"]["timing"]
    t["echo_ms"] = report["link"]["echo_ms"]
    t["usb_speed"] = report["usb"]["speed"]
    f = report["device"]["status"]["fields"] if report["device"]["status"]["ok"] else {}
    t["device"] = {k: f[k] for k in ("waveforms_per_s", "rate_x100", "sample_period_ns", "dead_permille", "copy_us", "read_us", "interval_us", "blind_us",
                                       "last_read_us", "min_read_us", "max_read_us") if k in f}
    if run.vendor:
        t["skipped"] = "vendor program: no records"
        return
    raw = []
    for _ in range(TIMING_RECORDS):
        t0 = time.perf_counter()
        info, c1, c2 = run.tr.acquire(timeout_ms=1500)
        raw.append((time.perf_counter() - t0) * 1000)
        if c1 is None:
            raise TransportError(f"record timeout (status {info.get('status')})")
        t["acquire_ms"].append(round(raw[-1], 2))
    med = max(statistics.median(raw), 1e-3)
    t["acquire_median_ms"] = round(med, 2)
    t["record_rate_hz"] = round(1000.0 / med, 1)
    t["usb_bulk_kib_s"] = round((8140 / 1024.0) / (med / 1000.0), 1)      # reply bytes of one record per second, link and device included


def attach_panel(report, panel):
    """Put a checked panel.json into the report (variant.panel, variant.led_lab).  ``panel`` is a dict, a (dict, error) result or None."""
    v = report["variant"]
    if panel is None:
        return
    clean, err = V.sanitize_panel(panel) if isinstance(panel, dict) else (None, str(panel))
    if clean is None:
        v["panel"].update(supplied=False, skipped=None, error="panel.json not used: " + str(err))
        return
    v["panel"].update(supplied=True, data=clean, skipped=None, error=None)
    if clean["leds"]:
        v["led_lab"].update(supplied=True, source=clean.get("leds_source") or "unknown", bits={b: x["led"] for b, x in sorted(clean["leds"].items())})


def make_notes(report):
    n = report["notes"]
    u, lk, dev = report["usb"], report["link"], report["device"]
    if u["state"] == "not_found":
        n.append("No scope with USB id 049f:505a was found by the host (power, cable, rear USB-B port).")
    if u["cdc_subset_bound"]:
        n.append("The kernel driver cdc_subset was bound to the scope; the host library has to detach it (WebUSB cannot).")
    if report["host"]["udev"] and not report["host"]["udev"]["rule_installed"]:
        n.append("The udev rule 70-hantek-dso.rules is not installed: access without root will fail.")
    if report["mode"]["device"] and not report["mode"]["sim"] and not report["mode"]["no_device"]:
        if not lk["ok"]:
            n.append("The scope did not answer the echo: " + (lk["error"] or "no reply"))
        elif lk["kick_needed"] is True:
            n.append("The link works only with the kick packet (own service otd / ownd).")
        elif lk["kick_needed"] is False:
            n.append("The link works without the kick packet (vendor program).")
    if dev["identity"]["kind"] == "hantek":
        n.append("The vendor program (dso.exe) runs, not otd: the device service commands were not used.")
    if (dev.get("processes") or {}).get("skipped") == SKIP_PAIR:
        n.append(NOTE_PAIR)
    reg = report["registers"]
    if reg["ok"] and reg["fpga_version_known"] is False and not report["mode"]["sim"]:
        n.append("FPGA version register 0x13 is not 0x8103: the register map of this tool was verified only for that version.")
    bad = [t["name"] for t in report["selftest"] if t["ok"] is False]
    if bad:
        n.append("Self-test failed: " + ", ".join(bad))
    stage_err = [k for k in ("host", "usb", "link", "device", "registers") if report[k].get("error")]
    if stage_err:
        n.append("Stages with an error: " + ", ".join(stage_err))


def collect_report(transport=None, *, sim=False, device=True, no_device=False, kind="cli", notes=(), hostnames=None, panel=None):
    """Collect everything.  ``transport``: a Transport (SimTransport for ``sim``); None opens the real scope (unless ``no_device``).
    Never raises: errors end up in the ``error`` fields."""
    report = empty_report(kind, sim, device and not no_device, no_device)
    red = Redactor(hostnames)
    run = None
    _stage(report, "host", collect_host, report)
    if not sim and not no_device:
        _stage(report, "usb", collect_usb, report, red)
    else:
        report["usb"]["skipped"] = "simulator" if sim else "--no-device"
    if no_device:
        report["link"]["skipped"] = "--no-device"
        report["device"]["skipped"] = report["registers"]["skipped"] = "--no-device"
    else:
        own = transport is None
        tr = transport if transport is not None else OwndTransport()
        run = _Run(report, tr, red)
        try:
            _stage(report, "link", collect_link, report, run, own)
            if report["link"]["ok"] or sim:
                _stage(report, "device", collect_device, report, run)
                _stage(report, "registers", collect_registers, report, run)
            else:
                report["device"]["skipped"] = report["registers"]["skipped"] = "link is down"
            run_selftest(report, run)
            _stage(report, "variant", collect_variant, report, run, red)
            _stage(report, "features", collect_features, report, run)
        finally:
            try:
                tr.close()
            except Exception:
                pass
    if no_device:
        _stage(report, "variant", collect_variant, report, None, red)
        _stage(report, "features", collect_features, report, None)
    attach_panel(report, panel)
    for t in notes:
        report["notes"].append(str(t))
    make_notes(report)
    return finish(report, red)


def finish(report, red):
    """Redact the whole report (not the key names) and fill ``privacy``."""
    priv = report.pop("privacy")
    for s in (report["usb"].get("serial") not in (None, "<redacted>") and [report["usb"]["serial"]] or []):
        red.add_serial(s)
    clean = red.walk(to_jsonable(report))
    items = V.compare_items(clean)
    clean["variant"]["compare"] = red.walk({"reference": clean["variant"]["compare"]["reference"], "items": items, "counts": V.compare_counts(items)})
    priv["applied"] = True
    priv["redactions"] = dict(red.counts)
    priv["dropped_lines"] = red.dropped
    clean["privacy"] = priv
    return clean


def default_name():
    return "opentrace-diag-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def write_report(report, out=None):
    """Write <name>.json and <name>.md (name = ``out`` without a .json / .md suffix; default in the current directory).  -> (json path, md path)"""
    name = out or default_name()
    for suf in (".json", ".md"):
        if name.endswith(suf):
            name = name[: -len(suf)]
    pj, pm = Path(name + ".json"), Path(name + ".md")
    pj.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    pm.write_text(render_markdown(report), encoding="utf-8")
    return pj, pm


def _c(v):
    return "-" if v is None else str(v).replace("|", "\\|").replace("\n", " ")


def _table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    out += ["| " + " | ".join(_c(c) for c in r) + " |" for r in rows]
    return out


def _details(title, item):
    if not isinstance(item, dict):
        return []
    if item.get("skipped"):
        return [f"**{title}**: skipped ({item['skipped']})", ""]
    if item.get("error"):
        return [f"**{title}**: error: {item['error']}", ""]
    t = item.get("text", "")
    return [f"<details><summary>{title}</summary>", "", "```", t.rstrip("\n") + ("\n[cut]" if item.get("truncated") else ""), "```", "</details>", ""]


def render_variant(r):
    """Markdown lines of the ``variant`` key (what separates this device from ours)."""
    v = r.get("variant")
    if not v:
        return ["not in this report (older tool)"]
    m, f, sy, ti, di, pa, le, cp = (v[k] for k in ("model", "fpga", "system", "timing", "display", "panel", "led_lab", "compare"))
    c = cp["counts"]
    L = [f"Compared with {cp['reference']}: **{c['same']} same, {c['differs']} differ, {c['unknown']} unknown**.", ""]
    L += _table(["Property", "Ours", "This device", "Result"], [[i["label"], i["ours"], i["theirs"], i["verdict"]] for i in cp["items"]])
    L += ["", "**Model**: " + ", ".join(f"{k}={x}" for k, x in m["sys_inf"].items()) + (f" - error: {m['error']}" if m["error"] else "") + (f" ({m['skipped']})" if m.get("skipped") else ""),
          "EEPROM options: " + (", ".join(f"{k}={x}" for k, x in m["eeprom_options"].items()) or "not read") + (f"; other lines present: {', '.join(m['eeprom_unlisted_keys'])}" if m["eeprom_unlisted_keys"] else "")
          + (f"; {m['eeprom_withheld']} line(s) withheld" if m["eeprom_withheld"] else ""), ""]
    L += [f"**FPGA**: design {f['design_version_hex'] or '-'}; files (size, md5 only): " + (", ".join(f"{n} {x['size']} B {x['md5']}" for n, x in f["files"].items()) or "none"), ""]
    L += ["**CPU**: " + (", ".join(f"{k}={x}" for k, x in sy["cpu"].items() if k != "features") or "-") + f"; kernel {sy['kernel_info']['release'] or '-'}; MemTotal {sy['mem_total_kb'] or '-'} kB; flash type {','.join(sy['flash_types']) or '-'}", ""]
    if sy["mtd_partitions"]:
        L += _table(["Device", "Size", "Erase size", "Name"], [[p["dev"], p["size"], p["erasesize"], p["name"]] for p in sy["mtd_partitions"]]) + [""]
    L += [f"**Display**: {di['bits_per_pixel'] or '-'} bpp, virtual size {di['virtual_size'] or '-'}, stride {di['stride'] or '-'}, name {di['name'] or '-'}", ""]
    L += [f"**Timing**: record {ti['acquire_median_ms'] or '-'} ms (median of {len(ti['acquire_ms'])}), {ti['record_rate_hz'] or '-'} records/s, "
          f"{ti['usb_bulk_kib_s'] or '-'} KiB/s, USB {ti['usb_speed'] or '-'}, echo {ti['echo_ms'] or '-'} ms; device: {ti['device'] or '-'}", ""]
    for title, key in (("Kernel version", "kernel"), ("Kernel command line", "cmdline"), ("cpuinfo", "cpuinfo"), ("meminfo (head)", "meminfo"), ("/proc/mtd", "mtd"),
                       ("Flash types", "flash_types_item"), ("/proc/partitions", "partitions"), ("/proc/mounts", "mounts"), ("/proc/modules", "modules")):
        L += _details(title, sy[key])
    L += _details("Framebuffer modes", di["modes"])
    if pa["supplied"]:
        pc = pa["data"]["counts"]
        L += ["**Panel** (panel.json): " + ", ".join(f"{k}={x}" for k, x in pc.items()) + "; skipped keys: " + (", ".join(pa["data"]["skipped"]) or "none"),
              "LED lab: " + (" ".join(f"{b}:{n}" for b, n in le["bits"].items()) or "not done") + (f" (source {le['source']})" if le["supplied"] else "")]
    else:
        L += ["**Panel**: " + (pa["error"] or pa["skipped"] or "not supplied")]
    return L + [""]


def render_features(r):
    """Markdown lines of the ``features`` key."""
    f = r.get("features")
    if not f:
        return ["not in this report (older tool)"]
    if f.get("skipped"):
        return [f"skipped: {f['skipped']}", ""]
    s, sc, an, bv, ins, mn, tp = f["sound"], f["scheme"], f["annotation"], f["busview"], f["insight"], f["menu"], f["tips"]
    L = _table(["Feature", "Value"], [
        ["Sound", f"{_c(s.get('level_name'))} (click {_c(s.get('click'))}, geiger {_c(s.get('geiger'))}, jingle {_c(s.get('jingle'))}, direct PWM {_c(s.get('direct_pwm'))})"],
        ["Scheme / background", f"{_c(sc.get('name'))} / {_c(sc.get('background'))}"], ["Annotation", an.get("mode_name")], ["Bus view", bv.get("mode_name")],
        ["Insight", f"suggestions {_c(ins.get('suggestions'))}, tour badge {_c(ins.get('tour_badge'))}, sub masks {ins.get('overlay_sub_masks')}"],
        ["Menu rows / F key panel", f"{_c(mn.get('rows'))} / {_c(mn.get('fkey_panel'))}"], ["Pinned entries", f["pins"].get("count")],
        ["Tips", f"on {_c(tp.get('on'))}, seen {len(tp['seen']) if tp.get('seen') is not None else '?'} of {len(TIP_NAMES)}"]])
    c = f["cost"]
    L += [""] + [f"**Cost** bus view (0x6e op 10): {c['busview']}", f"**Cost** loop (0x6e op 11): {c['loop']}"]
    L += ["", "Not saved (firmware default): " + (", ".join(f["unsaved_keys"]) or "none")] + [f"Gap: {g}" for g in f["gaps"]] + [""]
    return L


def render_markdown(r):
    t, h, u, lk, dev, rg, pv = r["tool"], r["host"], r["usb"], r["link"], r["device"], r["registers"], r["privacy"]
    st = r["selftest"]
    passed = sum(1 for s in st if s["ok"] is True)
    ran = sum(1 for s in st if s["ok"] is not None)
    L = ["# OpenTrace support report", "", f"`{r['schema']}` - created {r['created']} - {t['name']} {t['version']} ({t['kind']})", "", "## Summary", ""]
    L += _table(["Item", "Value"], [
        ["Scope found (USB)", u["state"]], ["Link ok", lk["ok"]], ["Kick needed", lk["kick_needed"]], ["Echo (median)", None if lk["echo_ms"] is None else f"{lk['echo_ms']} ms"],
        ["Running on the scope", dev["identity"]["kind"]], ["USB speed", u["speed"]], ["cdc_subset bound", u["cdc_subset_bound"]],
        ["Self-test", f"{passed}/{ran} passed" + (f", {len(st) - ran} skipped" if len(st) > ran else "")]])
    L += ["", "## Findings", ""]
    L += [f"- {n}" for n in r["notes"]] or ["- none"]
    L += ["", "## Host", ""]
    L += _table(["Item", "Value"], [["OS", f"{_c(h['os'])} {_c(h['os_release'])}"], ["Distribution", h["distro"]], ["Architecture", h["arch"]], ["Python", h["python"]],
                                     ["pyusb / libusb", None if not h["libusb"] else f"{h['libusb']['pyusb']} / {h['libusb']['libusb']}"],
                                     ["udev rule", None if not h["udev"] else h["udev"]["rule_installed"]], ["Error", h["error"]]])
    L += ["", "## USB", ""]
    if u["state"] in ("skipped", "not_found", "error"):
        L += [f"{u['state']}" + (f" ({u['skipped']})" if u.get("skipped") else "") + (f": {u['error']}" if u["error"] else "")]
    else:
        L += _table(["Item", "Value"], [["VID:PID", f"{u['vid']}:{u['pid']}"], ["Product", u["product"]], ["Manufacturer", u["manufacturer"]],
                                         ["bcdDevice / bcdUSB", f"{_c(u['bcd_device'])} / {_c(u['bcd_usb'])}"], ["Serial", "present (redacted)" if u["serial_present"] else "none"],
                                         ["Speed", u["speed"]], ["Kernel drivers", u["kernel_drivers"]]])
        for cfg in u["configurations"]:
            for itf in cfg["interfaces"]:
                eps = ", ".join(f"{e['address']} {e['direction']} {e['type']} {e['max_packet']}" for e in itf["endpoints"])
                L += ["", f"- configuration {_c(cfg['value'])}, interface {itf['number']} (class {_c(itf['class'])}): {eps or 'no endpoints'}"]
    L += ["", "## Link", ""]
    L += _table(["Item", "Value"], [["Transport", lk["transport"]], ["Echo attempts", lk["echo_attempts"]], ["Error", lk["error"] or lk.get("skipped")]])
    if lk["commands"]:
        L += [""] + _table(["Command", "Code", "OK", "ms", "Bytes", "Error"], [[c["name"], c["cmd"], c["ok"], c["ms"], c["bytes"], c["error"]] for c in lk["commands"]])
    L += ["", "## Self-test", ""]
    L += _table(["Check", "Result", "ms", "Detail / error"], [[s["name"], {True: "PASS", False: "FAIL", None: "skipped"}[s["ok"]], s["ms"], s["error"] or s["detail"]] for s in st]) if st else ["not run"]
    L += ["", "## Device", ""]
    ot = dev["otd"]
    rows = [["Identity", f"{dev['identity']['kind']}" + (f" ({dev['identity']['evidence']})" if dev["identity"]["evidence"] else "")],
            ["Uptime", None if dev["uptime_s"] is None else f"{dev['uptime_s']:.0f} s"], ["Boot counter", (dev["boot_count"]["text"] or "").strip() or dev["boot_count"].get("skipped")],
            ["otd size / md5", f"{_c(ot['size'])} / {_c(ot['md5'])}"], ["otd.prev present", ot["prev_exists"]]]
    if dev.get("skipped"):
        rows.append(["Skipped", dev["skipped"]])
    if dev["error"]:
        rows.append(["Error", dev["error"]])
    L += _table(["Item", "Value"], rows)
    sf = dev["status"]
    L += ["", "**STATUS**: " + (f"length {sf['length']}" if sf["ok"] else (f"error: {sf['error']}" if sf["error"] else f"not read ({sf.get('skipped', 'n/a')})"))]
    if sf["ok"]:
        keys = ("state_text", "timebase", "slope", "waveforms_per_s", "records_total", "sample_period_ns", "blind_us", "dead_permille", "rate_x100", "history_count", "settings_writes")
        L += [""] + _table(["Field", "Value"], [[k, sf["fields"].get(k)] for k in keys if k in sf["fields"]])
    L += [""]
    for title, key in (("Processes", "processes"), ("/own listing", "own_listing"), ("sys.inf", "sys_inf"), ("settings.cfg", "settings_cfg"), ("keys.cfg", "keys_cfg"),
                       ("Unknown key codes (/tmp/otd.keys)", "unknown_keys"), ("Kernel log (tail)", "kernel_log"), ("df", "df"), ("free", "free"), ("uname", "uname")):
        L += _details(title, dev[key])
    L += _details("Measurement log (tail)", dev["log"]["tail"])
    if dev["log"]["info"]:
        L += [f"Log: {dev['log']['info']}", ""]
    if dev["log"]["error"]:
        L += [f"Log error: {dev['log']['error']}", ""]
    ps = dev["param_sav"]
    L += ["**/param/sav** (names and sizes only): " + (", ".join(f"{f['name']} ({f['size']} B)" for f in ps["files"]) or "none") + (f" - error: {ps['error']}" if ps["error"] else ""), ""]
    aw = dev["analog_writer"]
    L += ["**Analog writer** (status only): " + (", ".join(f"{k}={v}" for k, v in aw.items() if k not in ("ok", "error")) if aw["ok"] else (f"error: {aw['error']}" if aw["error"] else f"not read ({aw.get('skipped', 'n/a')})")), ""]
    L += ["## Registers", ""]
    L += [f"{k} = 0x{v:04x}" for k, v in rg["values"].items()] if rg["values"] else [f"not read ({rg.get('skipped') or rg['error'] or 'n/a'})"]
    if rg["values"]:
        L += ["", f"FPGA version is the verified 0x8103: {rg['fpga_version_known']}"]
    L += ["", "## Variant", ""] + render_variant(r)
    L += ["", "## Features", ""] + render_features(r)
    L += ["", "## Privacy", "", "Redactions applied: " + ", ".join(f"{k} {v}" for k, v in pv["redactions"].items()) + f"; dropped lines: {pv['dropped_lines']}.",
          "Never included: " + ", ".join(pv["never_included"]) + ".", ""]
    return "\n".join(L)
