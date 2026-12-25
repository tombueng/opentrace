"""Device profiles (experimental): which scope is this, and may OpenTrace write to it?

Pure functions, no I/O except ``load_profiles``.  The installer (``tools/install.py``), the command ``opentrace profile`` and the tests use
the same code; ``web/js/install/profile.js`` is the JavaScript port (``tools/tests/data/profile_cases.json`` is checked by both).

Idea: a profile (``profiles/*.json``) lists what a known model looks like.  What the scope reports is read with a fixed list of read-only
commands (``DETECT_COMMANDS``) and compared field by field.  Result of ``classify``:

  ``match``     a profile with support "supported" or "experimental" fits every field: installing is allowed
  ``variant``   the board is a known one (CPU, kernel, vendor program) but this variant differs from every profile, or a field could not be
                read: nothing is installed; ``--force`` may release this case, the firmware then starts in its read-only mode
  ``platform``  the board is not known (or cannot be read): nothing is installed, never released by ``--force``

A value that cannot be read is never guessed: it counts as a difference.  The serial number is never read (no command asks for it).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import variant as V

SCHEMA = "opentrace-profile/1"
SUPPORT_LEVELS = ("supported", "experimental", "unknown")
VERDICTS = ("match", "variant", "platform")
PROFILE_DIR = Path(__file__).resolve().parent.parent.parent / "profiles"
REPORT_HINT = ("Run `python3 -m opentrace dump-system` (in the tools folder; it only reads) and send the result together with the report template "
               "(`python3 -m opentrace profile --report`), see docs/CONTRIBUTING-DEVICES.md.")
DST_FILE = re.compile(r"^/dst[134][0-9]{3}b$")

# Read-only commands, each short enough for the slow shell of the original program (< 90 characters), every answer a few hundred bytes at most.
# (key, command).  No command reads the serial number: the EEPROM text is filtered by the shell to four option lines.
DETECT_COMMANDS = (
    ("sys_inf", "cat /sys.inf 2>&1"),
    ("dst_files", "ls -d /dst* 2>&1"),
    ("proc_version", "cat /proc/version 2>&1"),
    ("cpu", 'grep -E "^(Processor|Hardware)" /proc/cpuinfo 2>&1'),
    ("eeprom", 'grep -E "^.(pcb|lcd|front|buf)" /i2c.log 2>&1'),
    ("rbf_size", "wc -c /dn.rbf 2>&1"),
    ("rbf_md5", "md5sum /dn.rbf 2>&1"),
    ("cal_size", "wc -c /param/sav/chk1kb_091023 2>&1"),
    ("fb", "cat /sys/class/graphics/fb0/virtual_size /sys/class/graphics/fb0/bits_per_pixel 2>&1"),
)
DETECT_KEYS = tuple(k for k, _ in DETECT_COMMANDS)

# (label, key in ``detected``, path in a profile's ``match``)
MATCH_FIELDS = (
    ("DST type", "dst_type", ("dst_type",)),
    ("software version", "soft_version", ("soft_version",)),
    ("FPGA design", "fpga_design", ("fpga_design",)),
    ("EEPROM option pcb", "eeprom_pcb", ("eeprom", "pcb")),
    ("EEPROM option lcd", "eeprom_lcd", ("eeprom", "lcd")),
    ("EEPROM option front", "eeprom_front", ("eeprom", "front")),
    ("EEPROM option buf", "eeprom_buf", ("eeprom", "buf")),
    ("FPGA file size", "rbf_size", ("rbf", "size")),
    ("FPGA file md5", "rbf_md5", ("rbf", "md5")),
    ("calibration file size", "cal_size", ("calibration_size",)),
    ("display width", "fb_width", ("display", "width")),
    ("display height", "fb_height", ("display", "height")),
    ("display bits per pixel", "fb_bpp", ("display", "bits_per_pixel")),
)
PLATFORM_FIELDS = (("CPU board", "cpu_hardware"), ("CPU", "cpu_processor"), ("kernel", "kernel_release"))


class ProfileError(Exception):
    pass


def validate(p):
    """List of problems of one profile (empty = fine).  Unknown keys are allowed (forward compatible)."""
    if not isinstance(p, dict):
        return ["not a JSON object"]
    out = []
    if p.get("schema") != SCHEMA:
        out.append(f"schema must be {SCHEMA}")
    if not isinstance(p.get("id"), str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", p.get("id") or ""):
        out.append("id: lower case letters, digits, - and _ (1..32)")
    if not isinstance(p.get("name"), str) or not p.get("name"):
        out.append("name missing")
    if p.get("support") not in SUPPORT_LEVELS:
        out.append("support must be one of " + ", ".join(SUPPORT_LEVELS))
    m = p.get("match")
    if not isinstance(m, dict) or not m:
        out.append("match: an object with at least one field is required")
    pl = p.get("platform")
    if pl is not None and not (isinstance(pl, dict) and isinstance(pl.get("cpu_hardware"), str) and isinstance(pl.get("kernel_release_prefix"), str)):
        out.append("platform: null or an object with cpu_hardware and kernel_release_prefix")
    if p.get("support") in ("supported", "experimental") and pl is None:
        out.append("a profile with support supported/experimental needs a platform")
    if p.get("support") == "unknown" and p.get("analog_writes", "never") != "never":
        out.append("support unknown means analog_writes never")
    if p.get("analog_writes", "never") not in ("never", "gated"):
        out.append("analog_writes must be never or gated")
    return out


def load_profiles(directory=None):
    """All profiles of a folder (``*.json`` without ``*.schema.json``), sorted by id.  A broken file raises ``ProfileError`` (never skipped silently)."""
    d = Path(directory) if directory else PROFILE_DIR
    out = []
    for f in sorted(d.glob("*.json")):
        if f.name.endswith(".schema.json"):
            continue
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ProfileError(f"{f.name}: {e}") from None
        bad = validate(p)
        if bad:
            raise ProfileError(f"{f.name}: " + "; ".join(bad))
        if p["id"] != f.stem:
            raise ProfileError(f"{f.name}: id {p['id']!r} differs from the file name")
        out.append(p)
    if not out:
        raise ProfileError(f"no profiles in {d}")
    return out


def _first_line(t):
    for ln in (t or "").splitlines():
        if ln.strip():
            return ln.strip()
    return ""


def _size_of(text):
    """``wc -c`` output ``149738 /dn.rbf``; None for an error text."""
    m = re.match(r"^\s*(\d+)\s+\S+\s*$", _first_line(text))
    return int(m.group(1)) if m else None


def detect(texts):
    """``texts``: {key of DETECT_COMMANDS: reply text or None}.  -> flat ``detected`` dict; every value is None when it could not be read."""
    t = {k: (texts or {}).get(k) for k in DETECT_KEYS}
    d = dict.fromkeys(("dst_type", "dst_file", "soft_version", "fpga_design", "cpu_hardware", "cpu_processor", "kernel_release",
                       "eeprom_pcb", "eeprom_lcd", "eeprom_front", "eeprom_buf", "rbf_size", "rbf_md5", "cal_size", "fb_width", "fb_height", "fb_bpp"))
    si = V.parse_sys_inf(t["sys_inf"]) if t["sys_inf"] else {}
    dt = si.get("dst_type")
    d["dst_type"] = dt if dt and re.fullmatch(r"dst[0-9]{4}b", dt) else None
    d["soft_version"] = si.get("soft_version") or None
    fv = si.get("fpga_version")
    if fv:
        try:
            d["fpga_design"] = f"0x{int(fv, 16) & 0xFFFF:04x}"
        except ValueError:
            pass
    for ln in (t["dst_files"] or "").split():
        if DST_FILE.match(ln):
            d["dst_file"] = ln[1:]
    if t["cpu"]:
        cpu = V.parse_cpuinfo(t["cpu"])
        d["cpu_hardware"], d["cpu_processor"] = cpu.get("hardware"), cpu.get("processor")
    if t["proc_version"]:
        d["kernel_release"] = V.parse_proc_version(t["proc_version"]).get("release")
    if t["eeprom"]:
        opts = V.parse_eeprom(t["eeprom"])[0]
        for k in ("pcb", "lcd", "front", "buf"):
            d[f"eeprom_{k}"] = opts.get(k)
    d["rbf_size"] = _size_of(t["rbf_size"])
    md5 = V.parse_md5_lines(t["rbf_md5"] or "")
    d["rbf_md5"] = md5.get("/dn.rbf")
    d["cal_size"] = _size_of(t["cal_size"])
    if t["fb"]:
        lines = [ln.strip() for ln in t["fb"].splitlines() if ln.strip()]
        d["fb_width"], d["fb_height"] = V.parse_fb_virtual(lines[0]) if lines else (None, None)
        d["fb_bpp"] = V.first_int(lines[1]) if len(lines) > 1 else None
    return d


def fingerprint(detected):
    """8 hex characters over the detected values (no serial number is in there): the short name of a device variant in messages and reports."""
    import hashlib
    s = "|".join(f"{k}={detected.get(k)}" for k in sorted(detected))
    return hashlib.md5(s.encode()).hexdigest()[:8]            # md5 only because the JavaScript port has it; this is a name, not a security feature


def _get(obj, path):
    for p in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(p)
    return obj


def _norm(v):
    return None if v is None else str(v).strip()


def platform_ok(detected, profile):
    """(ok, [(label, ours, theirs)]) for the ``platform`` block of a profile.  A value that is not readable is a difference."""
    pl = profile.get("platform")
    if not pl:
        return False, [("platform", None, "not described")]
    diffs = []
    if _norm(detected.get("cpu_hardware")) != _norm(pl.get("cpu_hardware")):
        diffs.append(("CPU board", detected.get("cpu_hardware"), pl.get("cpu_hardware")))
    pre = pl.get("cpu_processor_prefix")
    if pre and not str(detected.get("cpu_processor") or "").startswith(pre):
        diffs.append(("CPU", detected.get("cpu_processor"), pre + "..."))
    kp = pl.get("kernel_release_prefix") or ""
    if not str(detected.get("kernel_release") or "").startswith(kp) or not detected.get("kernel_release"):
        diffs.append(("kernel", detected.get("kernel_release"), kp + "..."))
    if detected.get("dst_type") is None:
        diffs.append(("vendor program (DST type)", None, "a dstNNNNb type"))
    return not diffs, diffs


def compare(detected, profile):
    """[(label, ours (detected), theirs (profile), same bool)] for every field the profile lists in ``match``.  ``ours`` None = not readable."""
    rows = []
    for label, key, path in MATCH_FIELDS:
        want = _get(profile.get("match") or {}, path)
        if want is None:
            continue
        have = detected.get(key)
        rows.append((label, have, want, _norm(have) == _norm(want) and have is not None))
    f, w = detected.get("dst_file"), detected.get("dst_type")
    if f and w and f != w:                      # the type file in the root and the text in sys.inf must tell the same
        rows.append(("type file in the root directory", f, w, False))
    return rows


def classify(detected, profiles):
    """The decision.  -> dict(verdict, allowed, force_ok, profile (id or None), name, differs [(label, ours, theirs)], unreadable [label], message, fingerprint)."""
    fp = fingerprint(detected)
    base = {"fingerprint": fp, "profile": None, "name": None, "differs": [], "unreadable": []}
    active = [p for p in profiles if p.get("support") in ("supported", "experimental") and p.get("platform")]
    plat = [p for p in active if platform_ok(detected, p)[0]]
    hints = [p for p in profiles if p.get("support") == "unknown" and detected.get("dst_type") and _get(p.get("match") or {}, ("dst_type",)) == detected["dst_type"]]
    if not plat:
        why = [d for p in active for d in platform_ok(detected, p)[1]][:3]
        reason = "; ".join(f"{lab}: {o if o is not None else 'not readable'} (expected {t})" for lab, o, t in why) or "no profile describes this platform"
        names = ", ".join(sorted({p["name"] for p in hints}))
        extra = (f" The type name {detected['dst_type']} is listed for {names}, but nothing is known about that model." if names else "")
        return {**base, "verdict": "platform", "allowed": False, "force_ok": False,
                "message": f"This is not a device OpenTrace knows ({reason}).{extra} Nothing was changed on the scope. {REPORT_HINT}"}
    best, best_diffs = None, None
    for p in plat:
        rows = compare(detected, p)
        diffs = [r for r in rows if not r[3]]
        if best is None or len(diffs) < len(best_diffs):
            best, best_diffs = p, diffs
    if not best_diffs:
        return {**base, "verdict": "match", "allowed": True, "force_ok": False, "profile": best["id"], "name": best["name"],
                "support": best["support"],
                "message": f"Recognised: {best['name']} ({best['support']}); every checked value matches the profile {best['id']}."}
    unreadable = [r[0] for r in best_diffs if r[1] is None]
    differs = [(r[0], r[1], r[2]) for r in best_diffs if r[1] is not None]
    parts = [f"{lab}: {o} (profile: {t})" for lab, o, t in differs] + [f"{lab}: not readable" for lab in unreadable]
    names = ", ".join(sorted({h["name"] for h in hints if h["id"] != best["id"]}))
    if names:
        parts.append(f"the type name {detected['dst_type']} is listed for {names}, a model nothing is known about")
    return {**base, "verdict": "variant", "allowed": False, "force_ok": True, "profile": best["id"], "name": best["name"], "differs": differs, "unreadable": unreadable,
            "message": (f"The board is a known one, but this unit differs from the profile {best['name']}: " + "; ".join(parts) + ". "
                        "Nothing was changed on the scope. OpenTrace only writes to units that match a profile. "
                        + REPORT_HINT + " `--force` installs anyway; the firmware then starts read-only (it writes nothing to the hardware).")}


def read_detect_texts(sh, slow_limit=90):
    """Runs the fixed read-only commands through ``sh(cmd) -> str``.  A command the scope answers with an error text gives that text (parsed as "not readable")."""
    out = {}
    for key, cmd in DETECT_COMMANDS:
        if len(cmd) > slow_limit:
            raise ProfileError(f"detect command too long for the original program's shell: {cmd}")
        out[key] = sh(cmd)                    # a lost connection raises: it must not look like an unknown scope
    return out


def summary_lines(detected):
    """Human readable lines of what was read (no serial number is ever in ``detected``)."""
    def v(x):
        return "not readable" if x is None else str(x)
    return [f"type {v(detected.get('dst_type'))}, software {v(detected.get('soft_version'))}, FPGA design {v(detected.get('fpga_design'))}",
            f"board {v(detected.get('cpu_hardware'))}, kernel {v(detected.get('kernel_release'))}",
            f"EEPROM options pcb {v(detected.get('eeprom_pcb'))}, lcd {v(detected.get('eeprom_lcd'))}, front {v(detected.get('eeprom_front'))}, buf {v(detected.get('eeprom_buf'))}",
            f"FPGA file {v(detected.get('rbf_size'))} bytes md5 {v(detected.get('rbf_md5'))}, calibration file {v(detected.get('cal_size'))} bytes",
            ("display " + (f"{detected['fb_width']}x{detected['fb_height']}, {v(detected.get('fb_bpp'))} bit" if detected.get("fb_width") is not None else "not readable"))
            + f"; fingerprint {fingerprint(detected)}"]


REPORT_TEMPLATE = """\
# OpenTrace device report (experimental)

Thank you for helping. Fill in the gaps by hand, attach the file written by `python3 -m opentrace dump-system` (level `info` is enough
for a first look) and send both as described in docs/CONTRIBUTING-DEVICES.md. Nothing in this report is a serial number; do not add one.

## The unit
* Model on the front panel / the box:
* Bought (year, shop), new or used:
* Software shown by the original program (menu System / About):
* Anything changed by you (firmware update, hardware modification):

## What OpenTrace read (copy of `opentrace profile`)
{summary}

* Installer verdict: {verdict}{profile}
* Fingerprint: {fingerprint}

## What happened
* Did the original program start normally?        yes / no
* Did you run the installer? Its last message:
* Did OpenTrace start on the unit (screen, link)?  yes / no / not tried
* What the firmware said about the profile (the status line or `opentrace profile`):

## Permission
* [ ] I agree that this report and the attached archive may be used to make a profile for this model and may be published without my name.
"""


def report_text(detected, result):
    """The report template with the detected values filled in."""
    return REPORT_TEMPLATE.format(summary="\n".join("* " + s for s in summary_lines(detected)), verdict=result["verdict"],
                                  profile=(f" ({result['profile']})" if result.get("profile") else ""), fingerprint=result["fingerprint"])


STATE_NAMES = {0: "supported", 1: "readonly", 2: "unknown", 3: "unchecked"}
REASON_NAMES = {0: "all checked values match the profile", 1: "simulator: there is no device to protect", 2: "no profile file on the scope (run the installer again)",
                3: "the profile file on the scope is not usable", 4: "the profile says: no support for this model", 5: "the board is not the one of the profile",
                6: "this variant differs from the profile", 7: "the FPGA design differs from the profile (or was not read)"}
STATE_TEXT = {"supported": "the unit matches its profile: normal operation (experimental)",
              "readonly": "the board is known but this unit differs from its profile: read only, nothing is written to the hardware",
              "unknown": "not a device OpenTrace knows: it does not touch the hardware, only the link answers",
              "unchecked": "the firmware did not report a profile state (older firmware)"}
STATUS_PROFILE_OFFSET = 312


def status_profile(payload):
    """The profile block of a STATUS reply -> {state, reason, fingerprint}, or None for firmware without it (older than the profile check)."""
    import struct
    if payload is None or len(payload) < STATUS_PROFILE_OFFSET + 6:
        return None
    st, reason, fp = struct.unpack_from("<BBI", payload, STATUS_PROFILE_OFFSET)
    return {"state": STATE_NAMES.get(st, f"unknown({st})"), "reason": REASON_NAMES.get(reason, f"reason {reason}"), "reason_code": reason, "fingerprint": f"{fp:08x}"}


def parse_info(payload):
    """The reply of 0x6e op 41 -> dict (state, reason, fingerprint, analog_writes_allowed, display_ok, profile id and name, why, what was read)."""
    import struct
    if not payload or payload[0] != 0 or len(payload) < 9:
        return None
    parts = [x.decode("latin-1") for x in bytes(payload[9:]).split(b"\0")[:4]]
    parts += [""] * (4 - len(parts))
    return {"state": STATE_NAMES.get(payload[1], f"unknown({payload[1]})"), "reason_code": payload[2], "reason": REASON_NAMES.get(payload[2], ""),
            "fingerprint": f"{struct.unpack_from('<I', payload, 3)[0]:08x}", "analog_writes_allowed": bool(payload[7]), "display_ok": bool(payload[8]),
            "profile": parts[0], "name": parts[1], "why": parts[2], "read": parts[3]}
