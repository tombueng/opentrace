"""``opentrace dump-system``: copy what is useful about a scope model off the device, so that a profile of that model can be built.

    python3 -m opentrace dump-system                      # level info: identification, hashes of every file, a profile draft
    python3 -m opentrace dump-system --level files        # plus the small files: configuration, scripts, kernel modules, FPGA bitstreams
    python3 -m opentrace dump-system --level full         # plus every file of the root file system (needs the fast link)
    python3 -m opentrace dump-system --dry-run            # the plan with sizes and times; the scope is not opened
    python3 -m opentrace dump-system --manifest-only      # only the small manifest (a few KB) to paste into an issue

Everything is read only: the only things written on the scope are temporary files named ``/tmp/ot.*`` in its RAM (a file list, a
block copy), and no setting changes.  Nothing leaves the PC: this module has no network code; the result is ONE archive
``opentrace-system-<type>-<hash>.tar.gz`` in the output folder that you may send or not.

Library::

    from opentrace import sysdump
    res = sysdump.dump(sysdump.Options(level="files", out="dump"), transport)   # res.archive, res.manifest

Format ``opentrace-system/1`` (manifest.json inside the archive): ``tool``, ``created_utc``, ``level``, ``link``, ``complete``,
``device`` (type, software version, FPGA version, option values, kernel, flash, display), ``fingerprint``, ``files`` (path, size,
md5 and sha256 where they carry no personal data, status), ``privacy`` (what was removed), ``profile`` (a draft whose fields are all
``{"value", "evidence": "device", "verified_on_device": false}``) and ``steps`` (the failures of the run).
"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import math
import os
import re
import shutil
import sys
import tarfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import diag
from . import variant as V
from .transport import (OwndTransport, ShellNotAuthorized, TransportError, check_shell_reply)

SCHEMA = "opentrace-system/1"
STATE_SCHEMA = "opentrace-sysdump-state/1"
LEVELS = ("info", "files", "full")
TMP = "/tmp/ot."                      # the only place on the scope this tool writes to (RAM)
BLOCK = 256 * 1024                    # size of one resumable block of a big file
VENDOR_CMD_MAX = 100                  # the original program's shell loses longer command lines
VENDOR_REPLY_MAX = 3500               # and longer replies
VENDOR_PATH_MAX = 32                  # longest path its file read accepts
FAST_RATE = 200_000                   # B/s, estimate for the plan (the run measures the real rate)
VENDOR_RATE = 150                     # B/s of the original program's shell and file read
FAST_CMD_S, VENDOR_CMD_S = 0.15, 0.4  # seconds per command
HASH_TIMEOUT_S = 900                  # the device computes size and md5 of every file in the background
FILES_CAP = 12 * 1024 * 1024          # stage 2 stays below this many bytes
SMALL_TEXT = 64 * 1024
TYPICAL_FULL_BYTES = 40 * 1024 * 1024  # only for the dry run (the real size is read from the device)
MAX_CONSECUTIVE_FAILURES = 5
RAW_MTD_NAMES = ("bootloader", "logo", "kernel")      # partitions that may be copied raw (no user data in them)
NEVER = ["serial numbers", "operator name", "MAC and IP addresses", "host names and home paths", "passwords and network settings",
         "the EEPROM text", "saved user data (/param, USB sticks)", "the OpenTrace installation of the scope"]


class DumpStopped(Exception):
    """The run ended early on purpose or by a fault; the work folder is kept and ``--resume`` continues.  ``code`` is the exit code."""

    def __init__(self, message, code=8):
        super().__init__(message)
        self.code = code


class StepFailed(IOError):
    pass


class StepTimeout(IOError):
    pass


class LinkLost(IOError):
    pass


class UnsafeCommand(Exception):
    """A command that could write to the scope (a bug in this tool; never raised for the fixed command list)."""


# (reason, ERE).  The expressions are used by Python (re, ignore case) and by the scope's grep -E -i, so they use only ERE syntax.
EXCLUDE_RULES = [
    ("credentials", r"^/etc/(passwd|shadow|gshadow|master\.passwd|securetty)[^/]*$"),
    ("credentials", r"\.(pem|key|p12|pfx|jks|keystore)$"),
    ("credentials", r"(^|/)(id_rsa|id_dsa|id_ecdsa|id_ed25519)[^/]*$"),
    ("credentials", r"(^|/)(authorized_keys|known_hosts|\.netrc|\.pgpass|\.htpasswd)$"),
    ("credentials", r"(^|/)(dropbear|ssh|\.ssh|ssl|openvpn|wireguard)/"),
    ("credentials", r"(^|/)(wpa_supplicant|hostapd|wifi|wlan)[^/]*$"),
    ("credentials", r"(^|/)[^/]*(passw|secret|credential|token|psk|ssid|chap-secrets|pap-secrets)[^/]*$"),
    ("network", r"^/etc/(network|wpa|ppp|dhcp|udhcpc|resolv\.conf|hosts|hostname|networks|interfaces|netconfig)"),
    ("network", r"\.(lease|leases)$"),
    ("personal", r"^/(param|home|root|mnt|media|udisk|sdcard|usb)(/|$)"),
    ("personal", r"(^|/)i2c\.log[^/]*$"),
    ("personal", r"(^|/)\.[^/]*history$"),
    ("volatile", r"^/(proc|sys|dev|tmp|run|var)/"),
    ("own-software", r"^/own(/|$)"),
]
_EXCLUDE_RE = [(r, re.compile(p, re.I)) for r, p in EXCLUDE_RULES]
EXCLUDE_ERE = "|".join("(" + p + ")" for _, p in EXCLUDE_RULES)
PERSONAL_HASH_OMIT = ("/sys.inf",)                  # the original text holds the serial number: no hash of it
CREDENTIAL_CONTENT = re.compile(r"(?im)^[^\n#]{0,40}\b(passw\w*|passphrase|psk|wpa_\w+|ssid|secret)\b\s*[=:]\s*\S")
HIDDEN_NAME = re.compile(r"^/[A-Za-z0-9_./+@%,=~ -]+$")


def exclusion(path):
    """The reason a path is never copied (credentials, network, personal, volatile, own-software) or None."""
    for reason, rx in _EXCLUDE_RE:
        if rx.search(path):
            return reason
    return None


def clean_path(p):
    """A path the tool will use in a command and in the archive; None for anything else (quotes, ``..``, control characters)."""
    if not p.startswith("/") or ".." in p.split("/") or not HIDDEN_NAME.match(p) or len(p) > 240:
        return None
    return p


_READ_WORDS = {"cat", "ls", "ps", "df", "uname", "head", "tail", "md5sum", "wc", "grep", "readlink", "echo", "while", "read", "do", "done",
               "find", "sleep", "dmesg"}
_TMP_WORDS = {"rm", "cp", "ln", "dd"}


def check_readonly(cmd):
    """Raise UnsafeCommand unless ``cmd`` only reads, apart from files named /tmp/ot.* (RAM) and /dev/null."""
    s = re.sub(r'"[^"]*"', '"x"', cmd)                 # quoted text (paths, patterns) is data
    s = re.sub(r"\d?>&\d", " ", s)                      # 2>&1
    s = re.sub(r"<\s*[^\s;&|()]+", " ", s)               # input redirection
    for m in re.finditer(r"\d?>>?\s*([^\s;&|()]+)", s):
        tgt = m.group(1)
        if not (tgt.startswith(TMP) or tgt == "/dev/null"):
            raise UnsafeCommand(f"redirection to {tgt}: {cmd}")
    for part in re.split(r"[;&|()\n]+", s):
        words = part.split()
        if not words:
            continue
        w = words[0]
        if w in ("while", "do"):
            words = words[1:]
            w = words[0] if words else ""
        if w in ("do", "done") or w == "":
            continue
        if w in _READ_WORDS:
            if w == "find" and re.search(r"-(exec|delete|ok|fprint|fls)", part):
                raise UnsafeCommand(f"find with an action: {cmd}")
            continue
        if w in _TMP_WORDS:
            args = [a for a in words[1:] if not a.startswith("-")]
            if w == "dd":
                outs = [a[3:] for a in args if a.startswith("of=")]
                if not outs or not all(o.startswith(TMP) for o in outs):
                    raise UnsafeCommand(f"dd writes outside {TMP}: {cmd}")
            elif w == "rm":
                if not args or not all(a.startswith(TMP) for a in args):
                    raise UnsafeCommand(f"rm outside {TMP}: {cmd}")
            else:                                       # cp / ln: the last argument is the target
                if len(args) < 2 or not args[-1].startswith(TMP):
                    raise UnsafeCommand(f"{w} target outside {TMP}: {cmd}")
            continue
        raise UnsafeCommand(f"command '{w}' is not on the list: {cmd}")


@dataclass
class Options:
    level: str = "info"
    out: str = "opentrace-system"
    resume: bool = False
    manifest_only: bool = False
    log: str | None = None
    shell_token: str | None = None
    step_timeout: float = 60.0
    hash_timeout: float = HASH_TIMEOUT_S
    vendor_budget_s: float = 900.0
    raw_mtd: bool = False
    keep_work: bool = False
    hostnames: list | None = None          # host names to remove (None: this PC's)
    extra_literals: list = field(default_factory=list)   # more strings that must not appear in the archive (tests)
    quiet: bool = False


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _version():
    return diag._version()


class StepLog:
    """One JSON object per line: what was asked of the scope, how long it took and how it ended.  Never file contents."""

    def __init__(self, path, red=None):
        self.path = Path(path) if path else None
        self.red = red
        self.items = []
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.fh = open(self.path, "a", encoding="utf-8")
        else:
            self.fh = None

    def step(self, name, ok, ms=None, nbytes=None, error=None, **extra):
        e = {"t": now_utc(), "step": name, "ok": ok, "ms": None if ms is None else round(ms, 1), "bytes": nbytes, "error": error, **extra}
        if self.red is not None:
            e = self.red.walk(e)
        self.items.append(e)
        if self.fh:
            self.fh.write(json.dumps(e, ensure_ascii=False) + "\n")
            self.fh.flush()
        return e

    def failures(self):
        return [{k: e[k] for k in ("step", "error")} for e in self.items if not e["ok"]]

    def close(self):
        if self.fh:
            self.fh.close()
            self.fh = None


def _atomic_write(path, data):
    path = Path(path)
    part = path.with_name(path.name + ".part")
    mode = "wb" if isinstance(data, (bytes, bytearray)) else "w"
    with open(part, mode, **({} if mode == "wb" else {"encoding": "utf-8"})) as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(part, path)


class Progress:
    def __init__(self, quiet=False, stream=None):
        self.quiet, self.stream = quiet, stream or sys.stderr
        self.last = 0.0
        self.tty = hasattr(self.stream, "isatty") and self.stream.isatty()

    def say(self, text):
        if not self.quiet:
            print(text, file=self.stream, flush=True)

    def tick(self, text, force=False):
        if self.quiet:
            return
        t = time.monotonic()
        if not force and t - self.last < (0.5 if self.tty else 10.0):
            return
        self.last = t
        print(("\r" + text + "   ") if self.tty else text, end="" if self.tty else "\n", file=self.stream, flush=True)

    def end(self):
        if self.tty and not self.quiet:
            print(file=self.stream)


def _guarded(fn, timeout):
    box = {}

    def target():
        try:
            box["r"] = fn()
        except BaseException as e:      # noqa: BLE001 - handed to the caller
            box["e"] = e

    th = threading.Thread(target=target, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        raise StepTimeout(f"no answer within {timeout:g} s")
    if "e" in box:
        raise box["e"]
    return box["r"]


class Link:
    def __init__(self, tr, log, opts, progress):
        self.tr, self.log, self.opts, self.progress = tr, log, opts, progress
        self.fast = False
        self.dead = None
        self.fail_run = 0
        self.bytes_read = 0
        self.read_s = 0.0

    def _step(self, name, fn, timeout=None, **extra):
        if self.dead:
            raise LinkLost(self.dead)
        t0 = time.perf_counter()
        try:
            res = _guarded(fn, timeout or self.opts.step_timeout)
        except ShellNotAuthorized as e:
            self.log.step(name, False, (time.perf_counter() - t0) * 1000, None, "not authorized (pair first)", **extra)
            self.dead = str(e)
            raise
        except StepTimeout as e:
            self.log.step(name, False, (time.perf_counter() - t0) * 1000, None, f"timeout: {e}", **extra)
            self.dead = f"the scope did not answer step '{name}' ({e}); the link is not used any more in this run"
            raise LinkLost(self.dead) from None
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as e:      # noqa: BLE001
            self.fail_run += 1
            self.log.step(name, False, (time.perf_counter() - t0) * 1000, None, f"{type(e).__name__}: {e}", **extra)
            if self.fail_run >= MAX_CONSECUTIVE_FAILURES:
                self.dead = f"{self.fail_run} steps in a row failed (last: {type(e).__name__}: {e})"
                raise LinkLost(self.dead) from None
            raise StepFailed(f"{name}: {type(e).__name__}: {e}") from None
        self.fail_run = 0
        n = len(res) if hasattr(res, "__len__") else None
        self.log.step(name, True, (time.perf_counter() - t0) * 1000, n, None, **extra)
        return res

    def wrap(self, inner):
        if "'" in inner:
            raise UnsafeCommand("a single quote in a command: " + inner)
        check_readonly(inner)
        cmd = f"sh -c '{inner}'"
        if not self.fast and len(cmd) > VENDOR_CMD_MAX:
            raise UnsafeCommand(f"command line too long for the original program's shell ({len(cmd)}): {inner}")
        return cmd

    def sh(self, key, inner, limit=None, timeout=None):
        """Run ``inner`` through ``sh -c``; stderr is included, the reply is cut at ``limit`` bytes."""
        if limit:
            limit = min(limit, VENDOR_REPLY_MAX) if not self.fast else limit
            inner = f"{inner} 2>&1 | head -c {limit}"
        cmd = self.wrap(inner)
        out = self._step("shell:" + key, lambda: check_shell_reply(self.tr.shell(cmd)), timeout)
        return out

    def regs(self, reg):
        return self._step(f"read_regs:{reg:#04x}", lambda: [int(v) for v in self.tr.read_regs(reg, 1)])[0]

    def read(self, key, path, size=0):
        """The content of a file; a long path (original program) goes through a link in /tmp."""
        if not self.fast and len(path.encode()) > VENDOR_PATH_MAX:
            self.sh("rm_link", f"rm -f {TMP}k")
            self.sh("link", f'ln -s "{path}" {TMP}k')
            if self.sh("readlink", f"readlink {TMP}k").strip() != path:
                raise StepFailed("could not create the link for a long path")
            path = TMP + "k"
        rate = FAST_RATE / 4 if self.fast else VENDOR_RATE * 0.6
        t0 = time.perf_counter()
        data = self._step("read_file:" + key, lambda: bytes(self.tr.read_file(path)), 30 + size / rate * 2 if size else None)
        self.bytes_read += len(data)
        self.read_s += time.perf_counter() - t0
        return data

    def rate(self):
        return self.bytes_read / self.read_s if self.read_s > 0.2 and self.bytes_read > 20000 else None

    def cleanup(self):
        try:
            self.dead = None
            _guarded(lambda: self.tr.shell(self.wrap(f"rm -f {TMP}*")), 10)
        except Exception:
            pass


_LS = re.compile(r"^(?P<mode>[-dlcbps])\S*\s+\d+\s+\S+\s+\S+\s+(?P<size>\d+)\s+\S+\s+\S+\s+\S+\s+(?P<name>\S.*)$")
_MD5 = re.compile(r"^(?P<md5>[0-9a-fA-F]{32})\s+\*?(?P<path>/.*)$")
TYPE_FILE = re.compile(r"^dst[0-9]{4}b$")


def parse_ls(text):
    """``ls -ln`` lines -> [(mode char, size, name)]; a symbolic link's ``name -> target`` is cut to the name."""
    out = []
    for ln in (text or "").splitlines():
        m = _LS.match(ln.rstrip())
        if m:
            name = m.group("name").split(" -> ")[0]
            out.append((m.group("mode"), int(m.group("size")), name))
    return out


def parse_listing_md5(text):
    """The output of ``ls -ln F; md5sum F`` pairs -> {path: {size, md5}}; a file whose md5 failed has md5 None."""
    out, cur = {}, None
    for ln in (text or "").splitlines():
        ln = ln.rstrip()
        m = _MD5.match(ln)
        if m:
            p = m.group("path")
            out.setdefault(p, {"size": None, "md5": None})["md5"] = m.group("md5").lower()
            cur = None
            continue
        ls = parse_ls(ln)
        if ls and ls[0][0] == "-" and ls[0][2].startswith("/"):
            cur = ls[0][2]
            out[cur] = {"size": ls[0][1], "md5": None}
    return out


def parse_file_list(text):
    """The output of ``find / -type f`` -> sorted usable paths (others, e.g. with quotes, are dropped) and the number dropped."""
    ok, bad = set(), 0
    for ln in (text or "").splitlines():
        ln = ln.rstrip("\r")
        if not ln:
            continue
        p = clean_path(ln)
        if p:
            ok.add(p)
        else:
            bad += 1
    return sorted(ok), bad


def is_text(data):
    if not data:
        return True
    if b"\x00" in data:
        return False
    sample = data[:8192]
    printable = sum(1 for b in sample if b in (9, 10, 13) or 32 <= b < 127 or b >= 128)
    return printable / len(sample) > 0.97 and sum(1 for b in sample if b >= 128) / len(sample) < 0.3


def drop_personal_sections(text):
    """``[serial number]`` / ``[mac]`` style sections (header line, value line) are removed, also their value line."""
    out, skip = [], False
    for ln in text.split("\n"):
        m = re.match(r"^\s*\[([^\]]{1,40})\]\s*(.*)$", ln)
        if m:
            skip = False
            if re.search(r"serial|mac|passw|ssid|key code|operator|owner|user", m.group(1), re.I):
                skip = not m.group(2).strip()
                continue
        elif skip and ln.strip():
            skip = False
            continue
        out.append(ln)
    return "\n".join(out)


_COMMON_NAMES = {"root", "user", "admin", "pi", "ubuntu", "linux", "home", "test", "guest", "default", "localhost", "debian"}


class Privacy:
    """The redactor of diag.py plus the literals that must not appear in any byte of the archive."""

    def __init__(self, hostnames=None, extra=()):
        self.red = diag.Redactor(hostnames)
        self.literals = set()
        self.withheld_files = 0
        for s in extra:
            self.add(s)
        try:
            import getpass
            u = getpass.getuser()
            if len(u) >= 4 and u.lower() not in _COMMON_NAMES:
                self.literals.add(u)
        except Exception:
            pass
        for h in self.red.hosts:
            if h not in _COMMON_NAMES:
                self.literals.add(h)

    def add(self, serial):
        serial = (serial or "").strip()
        if len(serial) >= 3:
            self.literals.add(serial)
            self.red.add_serial(serial)

    def learn_text(self, text):
        for who in re.findall(r"\[(?:operator|owner|user|company)[^\]]*\][ \t]*([^\r\n\x00]+)", text or "", re.I):
            self.add(who)
        for ser in re.findall(r"\[serial[^\]]*\][ \t]*([^\r\n\x00]+)", text or "", re.I):
            self.add(ser)
        for ser in re.findall(r"\[serial[^\]]*\][ \t]*[\r\n\x00]+[ \t]*([A-Za-z0-9._-]{4,40})", text or "", re.I):
            self.add(ser)
        for ser in re.findall(r"(?im)\bserial[a-z ]*[:=][ \t]*([A-Za-z0-9._-]{4,40})", text or ""):
            self.add(ser)

    def text(self, s):
        return self.red.text(drop_personal_sections(s))

    def walk(self, o):
        return self.red.walk(o)

    def scan_text(self, s):
        """Findings left in a text (should be none after ``text``)."""
        hits = []
        for lit in self.literals:
            if lit and lit in s:
                hits.append("literal")
        if diag._MAC.search(s):
            hits.append("mac")
        if any(m.group(0) not in ("127.0.0.1", "0.0.0.0") for m in diag._IPV4.finditer(s)):
            hits.append("ipv4")
        if any(m.group(0) != "::" for m in diag._IPV6.finditer(s)):
            hits.append("ipv6")
        if diag._HOME.search(s):
            hits.append("home")
        return hits

    def scan_binary(self, data):
        """Personal data a binary may carry: the serial, host and user names, MAC addresses, home paths.  (IP addresses in programs are
        mostly defaults and cannot be told from version numbers; the addresses of this device are in ``literals``.)"""
        hits = []
        for lit in self.literals:
            if lit and lit.encode("latin-1", "replace") in data:
                hits.append("literal")
        view = re.sub(rb"[^\x20-\x7e]+", b"\n", data[: 64 * 1024 * 1024])
        text = view.decode("ascii", "ignore")
        if diag._MAC.search(text):
            hits.append("mac")
        if diag._HOME.search(text):
            hits.append("home")
        return hits


def _basename(p):
    return p.rsplit("/", 1)[-1]


def stage2_priority(path, size, fast=True):
    """0 (first) .. 3 for the files of level ``files``; None if the file is not part of it."""
    b = _basename(path).lower()
    root = path.count("/") == 1
    if path in V.FILES_HASHED or path == "/sys.inf" or (root and TYPE_FILE.match(b)):
        return 0
    if root and size <= SMALL_TEXT:
        return 0 if b.endswith((".inf", ".cfg", ".conf", ".dis", ".ini", ".txt", ".sh")) else 1
    if b.endswith(".rbf") and size <= 4 * 1024 * 1024:
        return 1
    if b.endswith(".ko") and size <= 2 * 1024 * 1024:
        return 1
    if "protocol" in b and size <= 256 * 1024:
        return 1
    if path.startswith("/etc/") and size <= SMALL_TEXT:
        return 2
    if b.endswith(".sh") and size <= SMALL_TEXT:
        return 2
    if b.endswith((".inf", ".cfg", ".conf", ".ini")) and size <= SMALL_TEXT:
        return 3
    return None


def select_files(entries, level, fast, vendor_budget_s=900.0):
    """-> (selected paths in fetch order, skipped {path: reason}).  ``entries``: {path: {size, md5}} without the excluded ones."""
    if level == "info":
        return [], {}
    skipped = {}
    if level == "full" and fast:
        paths = sorted(entries, key=lambda p: (stage2_priority(p, entries[p]["size"] or 0) if stage2_priority(p, entries[p]["size"] or 0) is not None else 9,
                                               entries[p]["size"] or 0, p))
        return paths, skipped
    cand = []
    for p, e in entries.items():
        size = e["size"]
        if size is None:
            continue
        pr = stage2_priority(p, size, fast)
        if pr is not None:
            cand.append((pr, size, p))
    cand.sort()
    out, used, secs = [], 0, 0.0
    for pr, size, p in cand:
        if fast:
            if used + size > FILES_CAP:
                skipped[p] = "stage 2 size limit"
                continue
        else:
            cost = VENDOR_CMD_S * 3 + size / VENDOR_RATE
            if pr > 2 or secs + cost > vendor_budget_s:
                skipped[p] = "original program: too slow for the time budget" if pr <= 2 else "original program: small selection only"
                continue
            secs += cost
        out.append(p)
        used += size
    return out, skipped


def fmt_time(s):
    s = int(round(s))
    if s < 90:
        return f"{s} s"
    if s < 5400:
        return f"{s / 60:.0f} min"
    return f"{s / 3600:.1f} h"


def fmt_size(n):
    for unit, div in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= div:
            return f"{n / div:.1f} {unit}"
    return f"{n} B"


INFO_ITEMS = [
    # key, command, limit (bytes of the reply on the fast link)
    ("root_listing", "ls -ln /", 30000),
    ("sys_inf", "cat /sys.inf", 2000),
    ("uname", "uname -a", 400),
    ("proc_version", "cat /proc/version", 600),
    ("cpuinfo", "cat /proc/cpuinfo", 3000),
    ("meminfo", "head -n 8 /proc/meminfo", 800),
    ("mtd", "cat /proc/mtd", 1500),
    ("df", "df", 3000),
    ("cmdline", "cat /proc/cmdline", 800),
    ("fb_bpp", "cat /sys/class/graphics/fb0/bits_per_pixel", 100),
    ("fb_virtual", "cat /sys/class/graphics/fb0/virtual_size", 100),
    ("fb_stride", "cat /sys/class/graphics/fb0/stride", 100),
    ("fb_name", "cat /sys/class/graphics/fb0/name", 100),
    ("modules", "cat /proc/modules", 3000),
    ("ps", "ps", 8000),
    # hardware presence (what the unit has: SD slot, USB host, Ethernet, touch, battery, fan, external FIFO)
    ("dev_listing", "ls /dev", 4000),
    ("partitions", "cat /proc/partitions", 1500),
    ("devices", "cat /proc/devices", 2000),
    ("mounts", "cat /proc/mounts", 2000),
    ("usb_ids", "grep . /sys/bus/usb/devices/*/id*", 2000),
    ("net_ifaces", "ls /sys/class/net", 300),
    ("mmc_host", "ls /sys/class/mmc_host", 300),
    ("power_supply", "ls /sys/class/power_supply", 300),
    ("thermal_hwmon", "ls /sys/class/hwmon /sys/class/thermal", 600),
    ("dmesg_hw", 'dmesg | grep -i -E "mmc|usb|eth|dm9000|hub|sd[a-z0-9]"', 4000),
]
EEPROM_FAST = "cat /i2c.log"
EEPROM_VENDOR = 'grep -E "^.(' + "|".join(V.EEPROM_OPTIONS) + ')" /i2c.log'
SERIAL_VENDOR = "grep -i serial /i2c.log"
VENDOR_EXTRA = ("/etc/inittab", "/etc/fstab", "/etc/profile", "/etc/init.d/rcS")
EXPECT_BYTES = {"root_listing": 2500, "sys_inf": 300, "cpuinfo": 800, "df": 400, "ps": 1200, "modules": 300, "mtd": 500, "proc_version": 200}


def _opt_on(opts, name):
    v = (opts or {}).get(name)
    if v is None:
        return None
    return v.strip() not in ("0", "")


def _listed(item):
    """Entries of an ``ls`` item: a list, [] for an empty or missing directory, None if the step failed."""
    if not item or not item.get("ok"):
        return None
    t = item.get("text") or ""
    if re.search(r"No such file|can't|cannot|not found", t, re.I):
        return []
    return [x for x in re.split(r"\s+", t.strip()) if x and not x.endswith(":")]


def _verdict(signals):
    """signals: [(bool, evidence)] -> {value: yes|no|unknown, evidence}"""
    if not signals:
        return {"value": "unknown", "evidence": "no readable source"}
    vals = {b for b, _ in signals}
    ev = "; ".join(e for _, e in signals)
    if len(vals) > 1:
        return {"value": "unknown", "evidence": "sources disagree: " + ev}
    return {"value": "yes" if vals.pop() else "no", "evidence": ev}


def hardware_presence(info, entries=None):
    """Which optional hardware the unit has, from the EEPROM option values and the reads of the file system.  Each field is
    {value: yes | no | unknown, evidence: text}; no is only given when something that would be there was looked for and is absent."""
    items = info.get("items", {})
    opts = (info.get("eeprom") or {}).get("options") or {}
    txt = lambda k: (items.get(k) or {}).get("text") or ""      # noqa: E731
    out = {}

    def opt_signal(name):
        on = _opt_on(opts, name)
        return [] if on is None else [(on, f"eeprom option {name}={opts[name]}")]

    sig = opt_signal("sd")
    mmc = _listed(items.get("mmc_host"))
    if mmc is not None:
        sig.append((bool(mmc), "mmc_host in /sys/class: " + (", ".join(mmc[:4]) if mmc else "none")))
    if re.search(r"\bmmc\d", txt("dmesg_hw")):
        sig.append((True, "kernel log mentions mmc"))
    out["sd_slot"] = _verdict(sig)

    sig = opt_signal("usb")
    ids = txt("usb_ids")
    if items.get("usb_ids", {}).get("ok"):
        hub = re.search(r"/usb\d+/idVendor:1d6b", ids)
        sig.append((bool(hub), "root hub in /sys/bus/usb/devices" if hub else "no root hub in /sys/bus/usb/devices"))
    out["usb_host"] = _verdict(sig)
    out["usb_host"]["attached_ids"] = sorted(set(re.findall(r"id(?:Vendor|Product):([0-9a-f]{4})", ids)))[:16]

    sig = opt_signal("net")
    nets = _listed(items.get("net_ifaces"))
    if nets is not None:
        real = [n for n in nets if not re.match(r"(lo|sit|usb|can|dummy|ifb|tun)", n)]
        sig.append((bool(real), "interfaces in /sys/class/net: " + (", ".join(real[:4]) if real else "none besides lo / gadget")))
    if re.search(r"dm9000|\beth\d", txt("dmesg_hw")):
        sig.append((True, "kernel log mentions an Ethernet device"))
    out["ethernet"] = _verdict(sig)

    sig = opt_signal("touch")
    if re.search(r"(^|\s)(ts\d*|touch\w*|tslib)(\s|$)", txt("dev_listing")):
        sig.append((True, "touch device node in /dev"))
    out["touch"] = _verdict(sig)

    ps = _listed(items.get("power_supply"))
    out["battery"] = _verdict([] if ps is None else [(bool(ps), "power_supply in /sys/class: " + (", ".join(ps[:4]) if ps else "none"))])
    th = txt("thermal_hwmon")
    if re.search(r"fan|pwm|cooling", th + " " + txt("dev_listing"), re.I):
        out["fan_control"] = {"value": "yes", "evidence": "fan / pwm / cooling node in /sys/class or /dev"}
    else:
        out["fan_control"] = {"value": "unknown", "evidence": "no fan node visible; a fan on a plain GPIO line cannot be seen from the file system"}
    out["external_fifo"] = _verdict(opt_signal("buf"))
    if out["external_fifo"]["value"] != "unknown":
        out["external_fifo"]["evidence"] += " (the number says the memory configuration; see the profile draft)"
    # drivers of the network and storage hardware that are in the file system (files list with hashes)
    drv = sorted(p for p in (entries or {}) if re.search(r"/(dm9000|[a-z0-9_]*eth[a-z0-9_]*|[a-z0-9_]*mmc[a-z0-9_]*|[a-z0-9_]*(usb|hub|nand|ubi|sd)[a-z0-9_]*)\.ko$", p))
    out["driver_files"] = drv[:40]
    return out


def make_plan(level, fast=None, listing=None, raw_mtd=False):
    """The plan for the dry run: {link: {stage: {...}}} for the fast link and the original program's shell (or one of them)."""
    plan = {}
    for link in (("fast", "vendor") if fast is None else (("fast",) if fast else ("vendor",))):
        f = link == "fast"
        rate, cmd_s = (FAST_RATE, FAST_CMD_S) if f else (VENDOR_RATE, VENDOR_CMD_S)
        n_info = len(INFO_ITEMS) + (3 + len(diag.TABLE_REGS) if f else 4) + (10 if f else 12)
        b_info = sum(EXPECT_BYTES.get(k, 100) for k, _, _ in INFO_ITEMS) + (300_000 if f else 2000)
        t_info = n_info * cmd_s + b_info / rate + (90 if f else 0)
        stages = {"info": {"commands": n_info, "bytes": b_info, "seconds": t_info,
                           "what": "identification, file list with size and md5 (computed on the scope)" if f else
                           "identification and the md5 of the files in the root directory (the original program's shell is slow)"}}
        if level in ("files", "full"):
            if listing:
                sel, _ = select_files(listing, "files", f, 900.0)
                nbytes, nfiles = sum(listing[p]["size"] or 0 for p in sel), len(sel)
            else:
                nbytes, nfiles = (2 * 1024 * 1024, 40) if f else (30 * 1024, 6)
            stages["files"] = {"commands": nfiles, "bytes": nbytes, "seconds": nfiles * cmd_s + nbytes / rate,
                               "what": "configuration, scripts, kernel modules, FPGA bitstreams" + ("" if f else " (a small selection)")}
        if level == "full" and f:
            if listing:
                nbytes = sum(e["size"] or 0 for p, e in listing.items())
                nfiles = len(listing)
            else:
                nbytes, nfiles = TYPICAL_FULL_BYTES, 1500
            nblocks = nfiles + 3 * (nbytes // BLOCK)
            stages["full"] = {"commands": nblocks, "bytes": nbytes, "seconds": nblocks * cmd_s + nbytes / rate,
                              "what": "every file of the root file system, in resumable blocks of 256 KB" +
                              ("" if listing else " (size known only from the scope; 40 MB shown as an example)")}
        plan[link] = stages
    return plan


def plan_text(level, fast=None, listing=None):
    plan = make_plan(level, fast, listing)
    lines = []
    for link, stages in plan.items():
        title = ("fast link (OpenTrace firmware running)" if link == "fast" else
                 "original program's shell (slow, about 150 B/s; level full is not available)")
        lines.append(f"  {title}")
        for name, s in stages.items():
            lines.append(f"    {name:<6} {s['what']}: about {fmt_size(int(s['bytes']))} in {fmt_time(s['seconds'])}")
        lines.append(f"    total  about {fmt_time(sum(s['seconds'] for s in stages.values()))}")
    return "\n".join(lines)


CONSENT = """OpenTrace dump-system: copy the device software of this scope to this PC

What is copied: system information of the scope, the list of its files with size and md5, and (level files / full) the software that
runs on it: configuration files, scripts, kernel modules, FPGA bitstreams, with level full the whole file system. Nothing personal:
the serial number, the operator name, MAC and IP addresses, host names and user names in paths are removed, and files that may hold
passwords or network settings are skipped. Nothing is changed on the scope (only temporary files in its RAM).

Where it goes: everything stays on THIS PC, in the folder {out}. The tool has no network code and sends nothing anywhere.
It makes one archive that you can read first (tar tzf, manifest.json).

Size and time ({level}):
{plan}

Sharing the archive is your decision alone. If you offer it to the maintainers, they use the files privately to build a profile of
your model and do not publish or redistribute the manufacturer's files.
"""


def consent_text(opts):
    return CONSENT.format(out=opts.out, level=opts.level + (" (manifest only)" if opts.manifest_only else ""),
                          plan=plan_text("info" if opts.manifest_only else opts.level))


def confirm(opts, ask=input, say=print):
    """Show the consent text and ask.  True only for an explicit yes."""
    say(consent_text(opts))
    try:
        answer = ask("Copy now? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes", "j", "ja")


@dataclass
class Result:
    archive: Path | None = None
    manifest_file: Path | None = None
    manifest: dict | None = None
    log_file: Path | None = None
    complete: bool = True
    notes: list = field(default_factory=list)


class Dumper:
    def __init__(self, opts, tr):
        self.o, self.tr = opts, tr
        self.out = Path(opts.out)
        self.work = self.out / "sysdump-work"
        self.priv = Privacy(opts.hostnames, opts.extra_literals)
        self.progress = Progress(opts.quiet)
        self.state = None
        self.notes = []

    def load_state(self):
        sp = self.work / "state.json"
        if sp.exists():
            if not self.o.resume:
                raise DumpStopped(
                    f"an interrupted dump is in {self.work}. Continue it with --resume, or delete that folder to start over.", 2)
            try:
                self.state = json.loads(sp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise DumpStopped(f"{sp} is damaged; delete the folder {self.work} and start again.", 2) from None
            if self.state.get("schema") != STATE_SCHEMA:
                raise DumpStopped(f"{sp} is from another version of the tool; delete {self.work} and start again.", 2)
        elif self.o.resume:
            self.progress.say("nothing to resume: starting a new dump")
        if self.state is None:
            self.state = {"schema": STATE_SCHEMA, "created": now_utc(), "level": self.o.level, "info": {}, "listing": None, "stages": {}}

    def save_state(self):
        self.work.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.work / "state.json", json.dumps(self.state, ensure_ascii=False))

    def attempt(self, fn, *a):
        """Run one step; a failed step is logged (by Link) and gives None, so the rest goes on.  Link-level faults propagate."""
        try:
            return fn(*a)
        except StepFailed:
            return None

    def run(self):
        o = self.o
        if o.level not in LEVELS:
            raise ValueError(f"level must be one of {', '.join(LEVELS)}")
        self.out.mkdir(parents=True, exist_ok=True)
        log_path = o.log or (self.out / f"opentrace-sysdump-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}.log")
        self.log = StepLog(log_path, self.priv.red)
        self.link = Link(self.tr, self.log, o, self.progress)
        res = Result(log_file=Path(log_path))
        try:
            self.load_state()
            self.tr.shell_token = o.shell_token
            self.bring_up()
            self.stage_info()
            level = o.level if not o.manifest_only else "info"
            if not self.link.fast and level == "full":
                self.notes.append("original program's shell is too slow for level full: level info plus a small selection of files. "
                                  "For the full dump install OpenTrace first (./install.sh, docs/INSTALL.md) and run this command again.")
                self.progress.say("note: " + self.notes[-1])
            if level != "info":
                self.stage_files(level)
            res.complete = self.finish(res, level)
            res.notes = list(self.notes)
        except KeyboardInterrupt:
            self.link.cleanup()
            self.log.step("run", False, error="interrupted by the user")
            raise DumpStopped("interrupted. Nothing was damaged; continue later with the same command and --resume.", 130) from None
        except ShellNotAuthorized as e:
            self.finalize_stop()
            raise DumpStopped(str(e), 5) from None
        except (LinkLost, StepTimeout) as e:
            self.finalize_stop()
            raise DumpStopped(f"{e}. Check the cable and the scope (power-cycle it if it does not answer), then continue with --resume.", 5) from None
        finally:
            self.progress.end()
            self.log.close()
        return res

    def finalize_stop(self):
        if self.state is not None and self.work.exists():
            try:
                self.save_state()
            except OSError:
                pass
        self.link.cleanup()

    def bring_up(self):
        tr = self.tr
        report = diag.empty_report("cli")
        run = diag._Run(report, tr, self.priv.red)
        t0 = time.perf_counter()
        try:
            diag.collect_link(report, run, isinstance(tr, OwndTransport))
        except ShellNotAuthorized:
            raise
        except Exception as e:      # noqa: BLE001
            if "not authorized" in str(e):
                raise ShellNotAuthorized() from None
            self.log.step("link", False, (time.perf_counter() - t0) * 1000, None, f"{type(e).__name__}: {e}")
            raise DumpStopped(f"no answer from the scope ({type(e).__name__}: {e}). Switch it on, connect the rear USB-B port, "
                              "close other programs that use it (the original PC software, the browser app) and try again. "
                              "`python3 -m opentrace diag` describes the link in detail.", 5) from None
        self.echo_ms = report["link"].get("echo_ms")
        self.log.step("link", True, (time.perf_counter() - t0) * 1000, None, None, echo_ms=self.echo_ms)
        ps = self.attempt(self.link.sh, "ps", "ps", 8000)
        kind, _ = diag.classify_ps(ps or "")
        self.kind = kind
        self.link.fast = kind in ("otd", "ownd")
        if kind == "unknown":
            self.notes.append("could not tell which program runs on the scope: treated like the original program (slow shell)")
        self.progress.say(f"link: {'fast (OpenTrace firmware)' if self.link.fast else 'original program shell (slow, about 150 B/s)'}"
                          + (f", echo {self.echo_ms:.0f} ms" if self.echo_ms else ""))
        self.ps_text = ps or ""

    def stage_info(self):
        st, L = self.state, self.link
        have = st["info"].get("done")
        self.learn_personal()
        if have:
            self.progress.say("stage info: reusing the result of the interrupted run")
            self.info = st["info"]
            for lit in st["info"].get("literals", []):
                self.priv.add(lit)
            return
        self.progress.say("stage info: reading the identification")
        info = {"items": {}, "regs": {}, "reg_errors": {}}
        for key, cmd, limit in INFO_ITEMS:
            if key == "ps":
                text = self.ps_text
            else:
                text = self.attempt(L.sh, key, cmd, limit)
            self.priv.learn_text(text or "")
            info["items"][key] = {"ok": text is not None, "text": self.priv.text(text) if text is not None else None}
        if L.fast:
            for reg in sorted(set(diag.SAFE_REGS) | set(diag.TABLE_REGS)):
                try:
                    info["regs"][f"0x{reg:02x}"] = L.regs(reg)
                except StepFailed as e:
                    info["reg_errors"][f"0x{reg:02x}"] = str(e)
                    break               # a dead register path would only repeat the failure
        else:
            info["reg_errors"]["all"] = "register reads need the OpenTrace firmware"
        info["eeprom"] = self.eeprom
        info["usb_id"] = self.usb_id()
        self.parse_info(info)
        self.listing_stage(info)
        info["literals"] = sorted(self.priv.literals - set(self.priv.red.hosts))
        info["done"] = True
        st["info"] = info
        self.info = info
        self.save_state()

    def usb_id(self):
        try:
            u = diag.usb_from_sysfs()
            if u:
                v = u.pop("_serial_value", None)
                if v:
                    self.priv.add(v)
                return f"{u['vid']}:{u['pid']}"
        except Exception:
            pass
        return None

    def learn_personal(self):
        """The serial number and the other personal strings of this scope, to remove them everywhere.  The EEPROM text is never kept."""
        L = self.link
        opts, unlisted, withheld, ok = {}, [], 0, False
        if L.fast:
            text = self.attempt(L.sh, "eeprom", EEPROM_FAST, 4000)
            self.priv.learn_text(text or "")
            opts, unlisted, withheld = V.parse_eeprom(text or "")
            ok = bool(opts)
        else:
            text = self.attempt(L.sh, "eeprom", EEPROM_VENDOR)
            opts, unlisted, withheld = V.parse_eeprom(text or "")
            ok = bool(opts)
            ser = self.attempt(L.sh, "eeprom_serial", SERIAL_VENDOR, 400)
            self.priv.learn_text(ser or "")
        self.eeprom = {"ok": ok, "options": opts, "unlisted_keys": unlisted, "withheld": withheld}
        self.log.step("eeprom_parsed", ok, None, None, None if ok else "no option lines", options=len(opts))

    def parse_info(self, info):
        it = {k: (v["text"] or "") for k, v in info["items"].items()}
        d = {}
        d["sys_inf"] = V.parse_sys_inf(it.get("sys_inf", ""))
        d["cpu"] = V.parse_cpuinfo(it.get("cpuinfo", ""))
        d["kernel"] = V.parse_proc_version(it.get("proc_version", ""))
        d["mem_total_kb"] = V.parse_meminfo_total(it.get("meminfo", ""))
        d["mtd"] = V.parse_mtd(it.get("mtd", ""))
        d["cmdline"] = V._clean(it.get("cmdline", ""), 300) or None
        w, h = V.parse_fb_virtual(it.get("fb_virtual", ""))
        d["fb0"] = {"width": w, "height": h, "bits_per_pixel": V.first_int(it.get("fb_bpp", "")), "stride": V.first_int(it.get("fb_stride", "")),
                    "name": V._clean(it.get("fb_name", ""), 32) or None}
        root = parse_ls(it.get("root_listing", ""))
        d["type_files"] = sorted(n for m, _, n in root if TYPE_FILE.match(n))
        d["root_files"] = {"/" + n: s for m, s, n in root if m == "-"}
        info["parsed"] = d

    def listing_stage(self, info):
        L = self.link
        entries, excluded, bad = {}, {}, 0
        if L.fast:
            entries, excluded, bad = self.listing_fast()
        else:
            entries, excluded = self.listing_vendor(info)
        for p in list(entries):
            r = exclusion(p)
            if r:
                excluded[p] = r
                del entries[p]
        info["listing"] = {"entries": entries, "excluded": excluded, "unusable_names": bad, "complete": L.fast}
        digest = hashlib.sha256("\n".join(f"{p} {e['size']} {e['md5']}" for p, e in sorted(entries.items()) if p not in PERSONAL_HASH_OMIT).encode()).hexdigest()
        info["listing"]["digest"] = digest

    def listing_fast(self):
        L = self.link
        self.progress.say("stage info: listing the files and computing their md5 on the scope (about a minute)")
        L.sh("clean", f"rm -f {TMP}*")
        L.sh("find", f"(find / -xdev -type f >{TMP}l 2>/dev/null;echo 1 >{TMP}n)&")
        self.poll(f"{TMP}n", "find", min(120.0, self.o.hash_timeout))
        raw_all = L.read("list", TMP + "l")
        all_paths, bad = parse_file_list(raw_all.decode("utf-8", "replace"))
        if not all_paths:
            raise StepFailed("the file list of the scope is empty")
        L.sh("filter", f'grep -v -i -E "{EXCLUDE_ERE.replace("$", chr(92) + "$")}" {TMP}l >{TMP}f')
        L.sh("md5job", f'(while read f;do ls -ln "$f";md5sum "$f";done<{TMP}f >{TMP}m 2>&1;echo 1 >{TMP}d)&')
        n_ok = sum(1 for p in all_paths if not exclusion(p))

        def prog():
            t = self.attempt(L.sh, "md5progress", f"wc -l <{TMP}m", 40)
            m = re.search(r"\d+", t or "")
            return f"hashing: {int(m.group(0)) // 2 if m else '?'} of {n_ok} files"
        self.poll(f"{TMP}d", "md5", self.o.hash_timeout, prog)
        got = parse_listing_md5(L.read("md5", TMP + "m", 600_000).decode("utf-8", "replace"))
        entries = {}
        for p in all_paths:
            if exclusion(p):
                continue
            g = got.get(p)
            entries[p] = {"size": g["size"] if g else None, "md5": g["md5"] if g else None}
        excluded = {p: exclusion(p) for p in all_paths if exclusion(p)}
        L.sh("clean2", f"rm -f {TMP}m {TMP}f {TMP}d {TMP}n {TMP}l")
        return entries, excluded, bad

    def poll(self, marker, name, limit_s, prog=None):
        t0 = time.monotonic()
        while True:
            out = self.link.sh("poll_" + name, f"cat {marker}", 100)
            if out.strip() == "1":
                self.progress.tick(f"{name}: done", True)
                self.progress.end()
                return
            if time.monotonic() - t0 > limit_s:
                raise DumpStopped(f"the scope did not finish '{name}' within {limit_s:g} s. Run again with --resume "
                                  "or raise --hash-timeout; if it never finishes, restart the scope.", 8)
            if prog:
                self.progress.tick(prog())
            time.sleep(min(1.5, max(0.0, limit_s / 20))) if not getattr(self.tr, "instant", False) else None

    def listing_vendor(self, info):
        """The original program's shell: only the root directory and a few fixed files, in batches of short commands."""
        L = self.link
        root = parse_ls(info["items"]["root_listing"]["text"] or "")
        sizes = {"/" + n: s for m, s, n in root if m == "-"}
        paths = [p for p in sizes if not exclusion(p) and clean_path(p)]
        for p in VENDOR_EXTRA:
            r = self.attempt(L.sh, "ls_extra", f"ls -ln {p}", 300)
            ls = parse_ls(r or "")
            if ls and ls[0][0] == "-":
                sizes[p] = ls[0][1]
                paths.append(p)
        entries = {p: {"size": sizes.get(p), "md5": None} for p in paths}
        todo = sorted(paths)
        self.progress.say(f"stage info: md5 of {len(todo)} files, a few per command (slow shell)")
        batch = []
        for p in todo + [None]:
            cand = batch + [p] if p else batch
            line = "md5sum " + " ".join(cand)
            if (p is None or len(line) + 2 + 8 > VENDOR_CMD_MAX) and batch:
                out = self.attempt(L.sh, "md5", "md5sum " + " ".join(batch))
                for q, h in (parse_md5_lines(out or "")).items():
                    if q in entries:
                        entries[q]["md5"] = h
                batch = [p] if p else []
            elif p:
                batch = cand
        return entries, {}

    def stage_files(self, level):
        L, lst = self.link, self.info["listing"]
        entries = lst["entries"]
        sel, skipped = select_files(entries, level, L.fast, self.o.vendor_budget_s)
        sel = [p for p in sel if (entries[p]["size"] or 0) >= 0]
        total = sum(entries[p]["size"] or 0 for p in sel)
        self.selected, self.skipped = sel, skipped
        self.mtd_raw = []
        if level == "full" and L.fast and self.o.raw_mtd:
            for part in self.info["parsed"]["mtd"]:
                if part["name"].lower() in RAW_MTD_NAMES:
                    self.mtd_raw.append(part)
        need = total + sum(int(p["size"], 16) for p in self.mtd_raw)
        free = shutil.disk_usage(self.out).free
        if need * 2.2 > free:
            raise DumpStopped(f"not enough disk space in {self.out}: about {fmt_size(int(need * 2.2))} needed, {fmt_size(free)} free. "
                              "Use --out on a larger disk.", 2)
        rate = L.rate() or (FAST_RATE if L.fast else VENDOR_RATE)
        self.progress.say(f"stage {level}: {len(sel)} files, {fmt_size(total)}, about {fmt_time(total / rate + len(sel) * (FAST_CMD_S if L.fast else VENDOR_CMD_S))}"
                          + ("" if L.fast else " (original program: slow; Ctrl-C stops without damage, --resume continues)"))
        self.failed = {}
        fp = self.work / "failed.json"
        done_bytes, t0, n = 0, time.monotonic(), 0
        for p in sel:
            size = entries[p]["size"] or 0
            target = self.work / "files" / p.lstrip("/")
            n += 1
            if target.exists() and target.stat().st_size == size:
                done_bytes += size
                continue
            try:
                self.fetch_file(p, entries[p])
            except StepFailed as e:
                self.failed[p] = str(e)
                self.log.step("file", False, None, None, f"{p}: {e}")
                try:
                    L.sh("probe", "echo 1")                     # one bad file is noted; a scope that stopped answering ends the run
                except StepFailed:
                    raise LinkLost("the scope stopped answering while a file was copied") from None
            done_bytes += size
            el = max(time.monotonic() - t0, 0.001)
            eta = (total - done_bytes) / max(done_bytes / el, 1) if done_bytes else 0
            self.progress.tick(f"[{n}/{len(sel)} files, {fmt_size(done_bytes)} of {fmt_size(total)}, {100 * done_bytes // max(total, 1)} %, "
                               f"{fmt_size(int(done_bytes / el))}/s, about {fmt_time(eta)} left]")
        for part in self.mtd_raw:
            self.fetch_mtd(part)
        self.progress.end()
        _atomic_write(fp, json.dumps(self.failed))
        self.attempt(L.sh, "clean3", f"rm -f {TMP}*")

    def fetch_file(self, path, e):
        L = self.link
        size, md5 = e["size"] or 0, e["md5"]
        target = self.work / "files" / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        if size == 0:
            part.write_bytes(b"")
            os.replace(part, target)
            return
        if size > BLOCK and L.fast:
            data = self.fetch_blocks(f'"{path}"', size, md5, "f" + hashlib.sha1(path.encode()).hexdigest()[:12])
        else:
            last = None
            for attempt in range(3):
                try:
                    try:
                        data = L.read(path, path, size)
                    except StepFailed:
                        # a running program is not answered directly: read a copy from RAM
                        L.sh("copy", f'cp "{path}" {TMP}c')
                        data = L.read(path + " (copy)", TMP + "c", size)
                        L.sh("copy_rm", f"rm -f {TMP}c")
                    if md5 and hashlib.md5(data).hexdigest() != md5:
                        raise StepFailed("md5 differs from the one the scope computed")
                    break
                except StepFailed as ex:
                    last = ex
            else:
                raise StepFailed(str(last))
        part.write_bytes(data)
        os.replace(part, target)

    def fetch_blocks(self, devpath, size, md5, key, expect_md5=True):
        """A big file or partition in resumable blocks: dd to a RAM file, md5 on the scope, read, compare; finally the whole md5."""
        L = self.link
        bdir = self.work / "blocks" / key
        bdir.mkdir(parents=True, exist_ok=True)
        n = math.ceil(size / BLOCK)
        h = hashlib.md5()
        parts = []
        for i in range(n):
            bf = bdir / f"{i:06d}.blk"
            want = min(BLOCK, size - i * BLOCK)
            if bf.exists() and bf.stat().st_size == want:
                data = bf.read_bytes()
            else:
                for attempt in range(3):
                    try:
                        L.sh("dd", f"dd if={devpath} of={TMP}b bs={BLOCK} skip={i} count=1 2>/dev/null")
                        dev = L.sh("blockmd5", f"md5sum {TMP}b", 200).split()
                        data = L.read(f"block {i}", TMP + "b", want)
                        if dev and len(dev[0]) == 32 and hashlib.md5(data).hexdigest() != dev[0].lower():
                            raise StepFailed(f"block {i}: md5 differs")
                        if len(data) != want:
                            raise StepFailed(f"block {i}: {len(data)} bytes instead of {want}")
                        break
                    except StepFailed as ex:
                        last = ex
                else:
                    raise StepFailed(str(last))
                part = bf.with_name(bf.name + ".part")
                part.write_bytes(data)
                os.replace(part, bf)
            h.update(data)
            parts.append(data)
        whole = h.hexdigest()
        if expect_md5 and md5 and whole != md5:
            raise StepFailed("whole-file md5 differs from the one the scope computed")
        data = b"".join(parts)
        shutil.rmtree(bdir, ignore_errors=True)
        return data

    def fetch_mtd(self, part):
        name, size, num = part["name"], int(part["size"], 16), part["dev"][3:]
        target = self.work / "raw" / f"mtd{num}-{re.sub('[^a-z0-9]+', '_', name.lower())}.bin"
        if target.exists() and target.stat().st_size == size:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = self.fetch_blocks(f"/dev/mtd{num}", size, None, f"m{num}", expect_md5=False)
        except StepFailed as e:
            self.failed[f"mtd:{name}"] = str(e)
            return
        tmp = target.with_name(target.name + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, target)

    def finish(self, res, level):
        from . import sysdump_pack
        return sysdump_pack.pack(self, res, level)


def parse_md5_lines(text):
    out = {}
    for ln in (text or "").splitlines():
        m = _MD5.match(ln.strip())
        if m:
            out[m.group("path")] = m.group("md5").lower()
    return out


def dump(opts, transport=None):
    """Run the dump on ``transport`` (default: the real scope).  Raises DumpStopped when it ends early (the work folder is kept)."""
    tr = transport if transport is not None else OwndTransport()
    try:
        return Dumper(opts, tr).run()
    finally:
        if transport is None:
            try:
                tr.close()
            except Exception:
                pass
