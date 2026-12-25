"""``opentrace dump-system`` (tools/opentrace/sysdump.py) against a fake scope: levels, dry run, manifest, redaction, resume,
error cases, atomic archive, no network.  No USB is touched."""
import hashlib
import io
import json
import re
import socket
import tarfile
import time

import pytest

from opentrace import cli, sysdump as S
from opentrace.transport import OwndTransport, ShellNotAuthorized, Transport, TransportError, check_shell_reply, shell_payload

SERIAL = "DSO5072P12345678"
MAC = "00:11:22:33:44:55"
IP = "192.168.7.77"
HOME = "/home/alice_user/work"
HOST = "labpc-secret"
OPER = "Operator Smith"

EEPROM = (f"[pcb]100\n[lcd]0\n[front]0\n[usb]0\n[touch]0\n[net]0\n[iso]0\n[buf]2\n[sd]0\n[vei]0\n[dds]0\n[key]0\n"
          f"[serial number]{SERIAL}\n[operator]{OPER}\n[date]2013-07-17\n").encode()
PS_FAST = "  PID USER       VSZ STAT COMMAND\n    1 root      1200 S    init\n  102 root     30000 S    /own/otd -t 14\n"
PS_VENDOR = "  PID USER       VSZ STAT COMMAND\n    1 root      1200 S    init\n  101 root     9000 S    /dso.exe\n"


def blob(n, seed):
    out, h = bytearray(), seed.encode()
    while len(out) < n:
        h = hashlib.sha256(h).digest()
        out += h
    return bytes(out[:n])


def make_fs():
    return {
        "/sys.inf": f"[DST type]\ndst1202b\n[soft version]\n3.40.0(130717.0)\n[fpga version]\n0xffff8103\n[serial number]\n{SERIAL}\n".encode(),
        "/dst1202b": b"",
        "/dn.rbf": blob(5000, "rbf"),
        "/keyprotocol.inf": b"F1 0x10\nF2 0x11\n",
        "/protocol.inf": b"timebase 0 4\nvolts 4 4\n",
        "/i2c.log": EEPROM + b"\xff" * 50,
        "/etc/inittab": b"::sysinit:/etc/init.d/rcS\n",
        "/etc/init.d/rcS": f"#!/bin/sh\ninsmod /lib/modules/fpga.ko\nUSERDIR={HOME}\nping {IP}\necho {MAC}\n".encode(),
        "/etc/wpa_supplicant.conf": b"ssid=home\npsk=hunter2\n",
        "/etc/passwd": b"root:x:0:0:root:/root:/bin/sh\n",
        "/etc/network/interfaces": b"iface eth0 inet static\naddress 10.0.0.2\n",
        "/etc/settings.cfg": f"owner={OPER}\ncontrast=5\n".encode(),
        "/etc/ui.cfg": b"contrast=5\nwifi password=abc\n",
        "/etc/net.conf": f"host={HOST}\nip={IP}\nmac={MAC}\n".encode(),
        "/lib/modules/fpga.ko": blob(3000, "ko"),
        "/lib/modules/dm9000.ko": blob(2000, "dm"),
        "/param/sav/chk1kb_ch1": blob(1024, "cal"),
        "/own/otd": blob(3000, "otd"),
        "/dso.exe": blob(1000, "exe") + SERIAL.encode() + blob(100, "tail"),
        "/usr/bin/app": blob(BLOCK_SIZE := S.BLOCK * 2 + 777, "app"),
        "/usr/bin/tool": blob(9000, "tool") + HOST.encode(),
    }


class FakeScope(Transport):
    name = "fake"
    instant = True

    def __init__(self, fast=True, fs=None, auth=False, hang=None, die_after_reads=None, slow_polls=0, eeprom_options=None,
                 dirs=None, busy=("/usr/bin/app",)):
        self.fast, self.fs = fast, dict(fs or make_fs())
        self.tmp, self.log, self.reads, self.token_seen = {}, [], [], None
        self.auth, self.hang, self.die_after_reads, self.slow_polls = auth, hang, die_after_reads, slow_polls
        self.polls = 0
        self.busy = set(busy) if not fast else set()
        self.too_long = []
        self.dirs = {"/dev": "console null tty0 fb0 mtd0 mtd1 mtdblock3 event0", "/sys/class/net": "lo sit0 usb0", "/sys/class/mmc_host": "",
                     "/sys/class/power_supply": "", "/sys/class/hwmon": "", "/sys/class/thermal": ""}
        self.dirs.update(dirs or {})
        self.usb = "/sys/bus/usb/devices/usb1/idVendor:1d6b\n/sys/bus/usb/devices/usb1/idProduct:0002\n"
        self.dmesg = "usb usb1: New USB device found\nhub 1-0:1.0: USB hub found\n"
        if eeprom_options:
            self.fs["/i2c.log"] = eeprom_options

    # helpers
    def getfile(self, p):
        return self.tmp[p] if p in self.tmp else self.fs.get(p)

    def lsline(self, p):
        d = self.getfile(p)
        return f"-rw-r--r--    1 0        0        {len(d):>8} Dec  1 10:00 {p}\n"

    def shell(self, command):
        self.log.append(command)
        if self.hang and self.hang in command:
            time.sleep(3)
        if self.die_after_reads is not None and len(self.reads) >= self.die_after_reads:
            raise TransportError("USB gone")
        if command == "echo sync":                      # the echo of the link is not a shell command
            return "sync\n"
        if self.auth and not self.shell_token:
            return "not authorized (pair first)\n"
        m = re.fullmatch(r"sh -c '(.*)'", command, re.S)
        if not m:
            return "sh: not found\n"
        if not self.fast and len(command) > 100:
            self.too_long.append(command)
            return ""
        inner = m.group(1)
        limit = None
        mm = re.fullmatch(r"(.*) 2>&1 \| head -c (\d+)", inner, re.S)
        if mm:
            inner, limit = mm.group(1), int(mm.group(2))
        out = self.run(inner)
        return out if limit is None else out[:limit]

    def run(self, c):
        if c == "ps":
            return PS_FAST if self.fast else PS_VENDOR
        if c == "ls -ln /":
            top = sorted({"/" + p.split("/")[1] for p in self.fs})
            lines = []
            for t in top:
                if t in self.fs:
                    lines.append(self.lsline(t).replace(" " + t, " " + t[1:]))
                else:
                    lines.append(f"drwxr-xr-x    2 0        0            1024 Dec  1 10:00 {t[1:]}\n")
            return "".join(lines)
        m = re.fullmatch(r"ls -ln (/\S.*)", c)
        if m:
            return "".join(self.lsline(p) if self.getfile(p) is not None else f"ls: {p}: No such file or directory\n" for p in m.group(1).split())
        m = re.fullmatch(r"ls (/\S+(?: /\S+)*)", c)
        if m:
            ds = m.group(1).split()
            if len(ds) == 1:
                return self.dirs.get(ds[0], "").replace(" ", "\n") + "\n" if self.dirs.get(ds[0]) else (
                    "" if ds[0] in self.dirs else f"ls: {ds[0]}: No such file or directory\n")
            return "".join(f"{d}:\n{self.dirs.get(d, '').replace(' ', chr(10))}\n" for d in ds)
        if c.startswith("grep . /sys/bus/usb"):
            return self.usb
        if c.startswith("dmesg | grep"):
            return self.dmesg
        if c == "uname -a":
            return "Linux dso 3.2.35 #4 PREEMPT Thu Mar 7 13:04:46 CST 2013 armv5tejl GNU/Linux\n"
        if c == "df":
            return "Filesystem 1k-blocks Used\nubi0:rootfs 100000 30000\n"
        if c == "head -n 8 /proc/meminfo":
            return "MemTotal:       59152 kB\nMemFree: 1000 kB\n"
        m = re.fullmatch(r'grep -E "\^\.\(([a-z|]+)\)" /i2c\.log', c)
        if m:
            rx = re.compile(r"^.(" + m.group(1) + ")")
            return "".join(ln + "\n" for ln in self.fs["/i2c.log"].decode("latin-1").splitlines() if rx.match(ln))
        if c == "grep -i serial /i2c.log":
            return "".join(ln + "\n" for ln in self.fs["/i2c.log"].decode("latin-1").splitlines() if "serial" in ln.lower())
        m = re.fullmatch(r"cat (\S+)", c)
        if m:
            p = m.group(1)
            if p == "/proc/version":
                return "Linux version 3.2.35 (build@host) #4 PREEMPT Thu Mar 7 13:04:46 CST 2013\n"
            if p == "/proc/cpuinfo":
                return "Processor : ARM926EJ-S rev 5 (v5l)\nHardware : SMDK2416\nBogoMIPS : 398.13\n"
            if p == "/proc/mtd":
                return 'dev:    size   erasesize  name\nmtd0: 00100000 00020000 "Bootloader"\nmtd1: 00200000 00020000 "LOGO"\nmtd2: 00400000 00020000 "Kernel"\n'
            if p == "/proc/cmdline":
                return "noinitrd root=ubi0:rootfs console=ttySAC0 mem=64M\n"
            if p == "/proc/modules":
                return "fpga_cfg 3000 0 - Live 0xbf000000\n"
            if p == "/proc/partitions":
                return "major minor #blocks name\n 31 0 1024 mtdblock0\n"
            if p == "/proc/devices":
                return "Character devices:\n  1 mem\n"
            if p == "/proc/mounts":
                return "ubi0:rootfs / ubifs rw 0 0\n"
            if p.startswith("/sys/class/graphics/fb0/"):
                return {"bits_per_pixel": "16\n", "virtual_size": "800,480\n", "stride": "1600\n", "name": "fb\n"}[p.rsplit("/", 1)[1]]
            if p.startswith("/tmp/ot."):
                d = self.tmp.get(p)
                if d is None:
                    return f"cat: can't open '{p}'\n"
                return d.decode("latin-1")
            d = self.fs.get(p)
            return d.decode("latin-1") if d is not None else f"cat: can't open '{p}'\n"
        if c.startswith("rm -f "):
            for a in c[6:].split():
                if a.endswith("*"):
                    self.tmp = {k: v for k, v in self.tmp.items() if not k.startswith(a[:-1])}
                else:
                    self.tmp.pop(a, None)
            return ""
        if "find / -xdev -type f" in c:
            self.tmp["/tmp/ot.l"] = ("\n".join(sorted(p for p in self.fs if not p.startswith("/tmp"))) + "\n").encode()
            self.polls = 0
            self.pending = "/tmp/ot.n"
            return ""
        if c.startswith("grep -v -i -E "):
            m = re.fullmatch(r'grep -v -i -E "(.*)" /tmp/ot\.l >/tmp/ot\.f', c, re.S)
            rx = re.compile(m.group(1).replace("\\$", "$"), re.I)
            keep = [p for p in self.tmp["/tmp/ot.l"].decode().splitlines() if not rx.search(p)]
            self.tmp["/tmp/ot.f"] = ("\n".join(keep) + "\n").encode()
            return ""
        if "while read f" in c:
            out = ""
            for p in self.tmp["/tmp/ot.f"].decode().splitlines():
                out += self.lsline(p) + f"{hashlib.md5(self.fs[p]).hexdigest()}  {p}\n"
            self.tmp["/tmp/ot.m"] = out.encode()
            self.pending = "/tmp/ot.d"
            self.polls = 0
            return ""
        m = re.fullmatch(r"cat (/tmp/ot\.[nd])", c)
        m = m or re.fullmatch(r"wc -l </tmp/ot\.m", c)
        if c == "wc -l </tmp/ot.m":
            return f"{len(self.tmp['/tmp/ot.m'].splitlines())}\n"
        m = re.fullmatch(r'cp "(\S+)" (/tmp/ot\.c)', c)
        if m:
            self.tmp[m.group(2)] = self.fs[m.group(1)]
            return ""
        m = re.fullmatch(r'ln -s "(\S.*)" (/tmp/ot\.k)', c)
        if m:
            self.tmp["/tmp/ot.k"] = ("->" + m.group(1)).encode()
            return ""
        if c == "readlink /tmp/ot.k":
            return self.tmp["/tmp/ot.k"][2:].decode() + "\n"
        m = re.fullmatch(r'dd if="(\S+)" of=(/tmp/ot\.b) bs=(\d+) skip=(\d+) count=1 2>/dev/null', c)
        if m:
            bs, sk = int(m.group(3)), int(m.group(4))
            self.tmp[m.group(2)] = self.fs[m.group(1)][sk * bs:(sk + 1) * bs]
            return ""
        m = re.fullmatch(r"md5sum (.+)", c)
        if m:
            return "".join(f"{hashlib.md5(self.getfile(p)).hexdigest()}  {p}\n" for p in m.group(1).split() if self.getfile(p) is not None)
        return f"sh: {c}: not found\n"

    def read_file(self, path):
        if not self.fast and len(path.encode()) > 32:
            raise IOError("path too long for the original program")
        if self.die_after_reads is not None and len(self.reads) >= self.die_after_reads:
            raise TransportError("USB gone")
        if path == "/tmp/ot.k":
            path = self.tmp["/tmp/ot.k"][2:].decode()
        self.reads.append(path)
        if path in self.busy:
            raise IOError("busy")
        d = self.getfile(path)
        if d is None:
            raise IOError("no such file")
        return d

    def read_regs(self, first, count):
        if first in (0, 1, 2, 3, 0x0E):
            raise IOError("refused")
        return [{0x13: 0x8103, 0x0D: 0x40}.get(first, 0)] * count

    def write_regs(self, items):
        raise AssertionError("dump-system must never write registers")

    def acquire(self, delay_us=0, timeout_ms=3000):
        raise AssertionError("no acquisition")


# poll emulation: the markers appear after ``slow_polls`` polls
_orig_run = FakeScope.run


def _run(self, c):
    m = re.fullmatch(r"cat (/tmp/ot\.[nd])", c)
    if m:
        self.polls += 1
        if self.polls > self.slow_polls:
            return "1\n"
        return f"cat: can't open '{m.group(1)}'\n"
    return _orig_run(self, c)


FakeScope.run = _run


def opts(tmp_path, **kw):
    kw.setdefault("hostnames", [HOST])
    kw.setdefault("quiet", True)
    kw.setdefault("extra_literals", [])
    return S.Options(out=str(tmp_path / "out"), **kw)


def members(path):
    out = {}
    with tarfile.open(path, "r:gz") as tf:
        for m in tf.getmembers():
            out[m.name] = tf.extractfile(m).read()
    return out


def base_of(path):
    return path.name[:-len(".tar.gz")]


def manifest_of(path):
    return json.loads(members(path)[f"{base_of(path)}/manifest.json"])


# units
def test_transport_token_and_refusal():
    assert shell_payload("ls", None) == "ls"
    assert shell_payload("ls", "abcdefgh12") == "#abcdefgh12\nls"
    with pytest.raises(TransportError):
        shell_payload("ls", "short")
    with pytest.raises(ShellNotAuthorized) as e:
        check_shell_reply("not authorized (pair first)\n")
    assert "opentrace pair" in str(e.value) and "--shell-token" in str(e.value)
    assert check_shell_reply("a script that says: not authorized (pair first)" + "x" * 300)      # a file, not the refusal


def test_owndtransport_sends_token_and_detects_refusal():
    sent = []

    class OC:
        @staticmethod
        def shell(dso, command):
            sent.append(command)
            return "not authorized (pair first)" if "ls" in command else "ok"

    tr = OwndTransport(dso=object())
    tr._mods = (None, OC, None)
    assert tr.shell("echo 1") == "ok" and sent[-1] == "echo 1"
    tr.shell_token = "tok-12345678"
    tr.shell("echo 2")
    assert sent[-1] == "#tok-12345678\necho 2"
    with pytest.raises(ShellNotAuthorized):
        tr.shell("ls /")


@pytest.mark.parametrize("cmd,ok", [
    ("cat /sys.inf 2>&1 | head -c 100", True),
    ("(find / -xdev -type f >/tmp/ot.l 2>/dev/null;echo 1 >/tmp/ot.n)&", True),
    ('dd if="/dev/mtd1" of=/tmp/ot.b bs=262144 skip=1 count=1 2>/dev/null', True),
    ("rm -f /tmp/ot.*", True),
    ("rm /etc/passwd", False), ("rm -f /tmp/other", False), ("echo x > /etc/y", False), ("cat /a >/dev/mtd0", False),
    ("find / -delete", False), ("dd if=/dev/zero of=/dev/mtd3", False), ("reboot", False), ("cp /a /etc/b", False),
    ("ln -s /a /etc/b", False), ("chmod 777 /a", False), ("kill 1", False), ("mount -o remount,rw /", False),
])
def test_readonly_guard(cmd, ok):
    if ok:
        S.check_readonly(cmd)
    else:
        with pytest.raises(S.UnsafeCommand):
            S.check_readonly(cmd)


FORBIDDEN = {
    "credentials": ["/etc/passwd", "/etc/shadow", "/etc/wpa_supplicant.conf", "/root/.ssh/id_rsa", "/etc/ssl/private/a.pem", "/etc/dropbear/key",
                    "/usr/share/hostapd.conf", "/etc/ppp/chap-secrets", "/etc/my_passwords.txt", "/etc/token.cfg", "/etc/wifi.cfg", "/x/server.key",
                    "/etc/psk.txt", "/etc/ssid.conf", "/home/u/.netrc"],
    "network": ["/etc/network/interfaces", "/etc/resolv.conf", "/etc/hosts", "/etc/hostname", "/var/lib/misc/udhcpc.leases", "/etc/udhcpc/default.script"],
    "personal": ["/param/sav/chk1kb_ch1", "/home/u/file", "/i2c.log", "/mnt/usb/a.txt", "/root/.bash_history"],
    "own-software": ["/own/otd", "/own/ui/settings.cfg"],
    "volatile": ["/tmp/x", "/proc/1/cmdline", "/var/log/messages"],
}


@pytest.mark.parametrize("reason,path", [(r, p) for r, ps in FORBIDDEN.items() for p in ps])
def test_forbidden_files_are_excluded(reason, path):
    got = S.exclusion(path)
    assert got is not None, path
    if reason in ("credentials", "personal"):
        assert got in ("credentials", "personal", "network"), (path, got)


@pytest.mark.parametrize("path", ["/sys.inf", "/dn.rbf", "/keyprotocol.inf", "/etc/inittab", "/lib/modules/fpga.ko", "/etc/init.d/rcS", "/dso.exe"])
def test_normal_files_are_not_excluded(path):
    assert S.exclusion(path) is None


def test_exclude_ere_is_valid_for_grep():
    assert "'" not in S.EXCLUDE_ERE and "\n" not in S.EXCLUDE_ERE and len(S.EXCLUDE_ERE) < 3000
    assert not re.search(r"\\[dwsb]", S.EXCLUDE_ERE)         # no non-ERE classes


def test_parsers():
    assert S.parse_ls("-rw-r--r--    1 0        0           12 Dec  1 10:00 sys.inf\nlrwxrwxrwx 1 0 0 7 Dec 1 10:00 bin -> busybox\n") == [
        ("-", 12, "sys.inf"), ("l", 7, "bin")]
    got = S.parse_listing_md5("-rw-r--r-- 1 0 0 5 Dec 1 10:00 /a b\n" + "a" * 32 + "  /a b\nmd5sum: /x: busy\n-rw-r--r-- 1 0 0 3 Dec 1 10:00 /x\n")
    assert got == {"/a b": {"size": 5, "md5": "a" * 32}, "/x": {"size": 3, "md5": None}}
    assert S.parse_file_list("/a\n/b'c\n../x\n/a/../b\n/d e\n") == (["/a", "/d e"], 3)
    assert S.drop_personal_sections("[DST type]\nx\n[serial number]\nS1\n[mac]\n00\n[ok]\n1\n") == "[DST type]\nx\n[ok]\n1\n"


def test_hardware_presence_rules():
    base = {"items": {"mmc_host": {"ok": True, "text": ""}, "net_ifaces": {"ok": True, "text": "lo\nusb0\n"},
                      "power_supply": {"ok": True, "text": ""}, "usb_ids": {"ok": True, "text": "/sys/bus/usb/devices/usb1/idVendor:1d6b\n"},
                      "dev_listing": {"ok": True, "text": "null\nfb0\n"}, "thermal_hwmon": {"ok": True, "text": ""},
                      "dmesg_hw": {"ok": True, "text": ""}},
            "eeprom": {"options": {"sd": "0", "net": "0", "usb": "0", "touch": "0", "buf": "2"}}}
    hw = S.hardware_presence(base)
    assert hw["sd_slot"]["value"] == "no" and "sd=0" in hw["sd_slot"]["evidence"] and "mmc_host" in hw["sd_slot"]["evidence"]
    assert hw["ethernet"]["value"] == "no" and hw["battery"]["value"] == "no" and hw["touch"]["value"] == "no"
    assert hw["external_fifo"]["value"] == "yes" and "buf=2" in hw["external_fifo"]["evidence"]
    assert hw["fan_control"]["value"] == "unknown"
    assert hw["usb_host"]["value"] == "unknown" and "disagree" in hw["usb_host"]["evidence"]       # option 0, but a root hub exists
    base["items"]["mmc_host"]["text"] = "mmc0\n"
    assert S.hardware_presence(base)["sd_slot"]["value"] == "unknown"                                # option and sysfs disagree
    base["eeprom"]["options"]["sd"] = "1"
    assert S.hardware_presence(base)["sd_slot"]["value"] == "yes"
    base["items"]["mmc_host"] = {"ok": False, "text": None}
    base["eeprom"]["options"] = {}
    assert S.hardware_presence(base)["sd_slot"]["value"] == "unknown"


# levels
def run_dump(tmp_path, level="info", fake=None, **kw):
    fake = fake or FakeScope()
    res = S.dump(opts(tmp_path, level=level, **kw), fake)
    return res, fake


def test_level_info(tmp_path):
    res, fake = run_dump(tmp_path)
    m = manifest_of(res.archive)
    assert re.fullmatch(r"opentrace-system-dst1202b-[0-9a-f]{8}\.tar\.gz", res.archive.name)
    names = set(members(res.archive))
    assert not any("/files/" in n for n in names)
    assert m["schema"] == "opentrace-system/1" and m["level"] == "info" and m["complete"] is True
    assert m["created_utc"].endswith("Z") and m["tool"]["name"] == "opentrace" and m["link"]["kind"] == "fast"
    d = m["device"]
    assert d["type_name"] == "dst1202b" and d["software_version"] == "3.40.0(130717.0)" and d["fpga_register_0x13"] == "0x8103"
    assert d["eeprom"]["options"]["buf"] == "2" and d["eeprom"]["raw_text_included"] is False and "serial number" not in json.dumps(d)
    assert d["kernel"]["release"] == "3.2.35" and d["fb0"]["width"] == 800 and d["mem_total_kb"] == 59152
    assert "0x13" in d["fpga_read_back"] and d["flash_partitions"][0]["name"] == "Bootloader"
    byp = {f["path"]: f for f in m["files"]}
    assert byp["/dn.rbf"]["md5"] == hashlib.md5(fake.fs["/dn.rbf"]).hexdigest() and byp["/dn.rbf"]["size"] == 5000
    assert byp["/dn.rbf"]["status"] == "listed" and byp["/sys.inf"]["md5"] is None
    assert byp["/etc/wpa_supplicant.conf"]["status"] == "excluded: credentials" and byp["/etc/wpa_supplicant.conf"]["md5"] is None
    assert byp["/own/otd"]["status"].startswith("excluded")
    prof = m["profile"]
    assert prof["identity"]["type_name"] == {"value": "dst1202b", "evidence": "device", "verified_on_device": False}
    assert prof["fpga"]["bitstream_md5"]["value"] == byp["/dn.rbf"]["md5"]
    assert all(v["evidence"] == "device" and v["verified_on_device"] is False for g in prof.values() if isinstance(g, dict) and "value" not in g
               for v in g.values())
    hw = m["hardware_presence"]
    assert hw["sd_slot"]["value"] == "no" and hw["ethernet"]["value"] == "no" and hw["external_fifo"]["value"] == "yes"
    assert "dm9000.ko" in " ".join(hw["driver_files"])
    assert "info/cpuinfo.txt" in {n.split("/", 1)[1] for n in names} and "README.txt" in {n.split("/", 1)[1] for n in names}
    assert m["fingerprint"]["short"] in res.archive.name


def test_level_files(tmp_path):
    res, fake = run_dump(tmp_path, "files")
    mem = {n.split("/", 1)[1]: v for n, v in members(res.archive).items()}
    assert mem["files/dn.rbf"] == fake.fs["/dn.rbf"] and mem["files/keyprotocol.inf"] == fake.fs["/keyprotocol.inf"]
    assert "files/lib/modules/fpga.ko" in mem and "files/etc/inittab" in mem
    for bad in ("files/etc/passwd", "files/etc/wpa_supplicant.conf", "files/own/otd", "files/param/sav/chk1kb_ch1", "files/i2c.log",
                "files/etc/network/interfaces", "files/usr/bin/app"):
        assert bad not in mem, bad
    m = json.loads(mem["manifest.json"])
    byp = {f["path"]: f for f in m["files"]}
    assert byp["/dn.rbf"]["status"] == "stored" and byp["/dn.rbf"]["sha256"] == hashlib.sha256(fake.fs["/dn.rbf"]).hexdigest()
    assert byp["/usr/bin/app"]["status"] == "listed"
    assert byp["/etc/passwd"]["status"] == "excluded: credentials"


def test_level_full_blocks_and_hash_only(tmp_path):
    fake = FakeScope()
    res, _ = run_dump(tmp_path, "full", fake=fake)
    mem = {n.split("/", 1)[1]: v for n, v in members(res.archive).items()}
    assert mem["files/usr/bin/app"] == fake.fs["/usr/bin/app"]             # 2.0 blocks, read by dd and reassembled
    assert any("dd if=" in c and "skip=2" in c for c in fake.log)
    m = json.loads(mem["manifest.json"])
    byp = {f["path"]: f for f in m["files"]}
    assert byp["/dso.exe"]["status"] == "hash_only" and "files/dso.exe" not in mem
    assert byp["/dso.exe"]["md5"] == hashlib.md5(fake.fs["/dso.exe"]).hexdigest()
    assert byp["/usr/bin/tool"]["status"] == "hash_only"                     # the PC's host name inside
    assert byp["/etc/settings.cfg"]["redacted"] is True and byp["/etc/settings.cfg"]["md5"] is None
    assert b"contrast=5" in mem["files/etc/settings.cfg"] and OPER.encode() not in mem["files/etc/settings.cfg"]
    assert byp["/etc/ui.cfg"]["status"] == "excluded: credentials" and byp["/etc/ui.cfg"]["md5"] is None and "files/etc/ui.cfg" not in mem
    assert m["complete"] is True and m["files_summary"]["hash_only"] == 2


def test_dry_run_needs_no_usb(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(S, "OwndTransport", lambda *a, **k: pytest.fail("opened the scope in a dry run"))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["dump-system", "--dry-run", "--level", "full", "--out", "o"]) == 0
    out = capsys.readouterr().out
    assert "fast link" in out and "150 B/s" in out and "install.sh" in out and "min" in out
    assert not (tmp_path / "o").exists()


def test_cli_consent_and_run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeScope()
    orig = S.dump
    monkeypatch.setattr(S, "dump", lambda o, transport=None: orig(o, fake))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))                       # not a terminal, no --yes
    assert cli.main(["dump-system", "--out", "o"]) == 2
    assert not (tmp_path / "o").exists()
    monkeypatch.setattr(S, "confirm", lambda o: False)
    monkeypatch.setattr("sys.stdin", type("T", (io.StringIO,), {"isatty": lambda s: True})(""))
    assert cli.main(["dump-system", "--out", "o"]) == 0 and "nothing was done" in capsys.readouterr().out
    assert not (tmp_path / "o").exists()
    assert cli.main(["dump-system", "--out", "o", "--yes", "--level", "files", "--shell-token", "tok-12345678"]) == 0
    assert list((tmp_path / "o").glob("opentrace-system-dst1202b-*.tar.gz")) and list((tmp_path / "o").glob("opentrace-sysdump-*.log"))
    assert fake.shell_token == "tok-12345678"


def test_consent_text_promises():
    t = S.consent_text(S.Options(out="DIR", level="full"))
    for must in ("THIS PC", "no network code", "sends nothing", "your decision alone", "privately", "do not publish or redistribute",
                 "serial number", "Nothing is changed on the scope", "DIR"):
        assert must in t, must
    assert S.confirm(S.Options(), ask=lambda p: "y", say=lambda *_: None) is True
    assert S.confirm(S.Options(), ask=lambda p: "", say=lambda *_: None) is False

    def eof(p):
        raise EOFError
    assert S.confirm(S.Options(), ask=eof, say=lambda *_: None) is False


def test_manifest_only_is_small(tmp_path):
    res, _ = run_dump(tmp_path, "info", manifest_only=True)
    assert res.archive is None and res.manifest_file.name.endswith(".manifest.json")
    text = res.manifest_file.read_text()
    assert len(text) < 16000
    m = json.loads(text)
    assert m["compact"] is True and m["schema"] == "opentrace-system/1" and m["files_total"] >= 10 and "profile" in m and "hardware_presence" in m
    assert any(f["path"] == "/dn.rbf" and f["md5"] for f in m["files"])
    assert SERIAL not in text


# privacy
@pytest.mark.parametrize("level", ["info", "files", "full"])
def test_no_personal_data_in_the_archive(tmp_path, level):
    res, _ = run_dump(tmp_path, level, extra_literals=[])
    forbidden = [SERIAL, MAC, IP, HOME, "alice_user", HOST, OPER, "hunter2", "10.0.0.2", "password=abc"]
    for name, data in members(res.archive).items():
        for f in forbidden:
            assert f.encode() not in data, (name, f)
        assert not re.search(rb"(?i)[0-9a-f]{2}(:[0-9a-f]{2}){5}", data), name
    log = res.log_file.read_text()
    for f in (SERIAL, HOST, OPER, "tomb"):
        assert f not in log
    # the work folder is gone after a complete run
    assert not (tmp_path / "out" / "sysdump-work").exists()


def test_eeprom_text_never_in_archive_or_log(tmp_path):
    res, _ = run_dump(tmp_path, "full")
    for name, data in members(res.archive).items():
        assert b"[operator]" not in data and b"[serial" not in data.lower() and b"2013-07-17" not in data.replace(b"CST 2013", b""), name
    assert b"[serial" not in res.log_file.read_bytes().lower()


def test_serial_in_hostname_pattern_redacted_in_text(tmp_path):
    fs = make_fs()
    fs["/etc/notes.txt"] = f"unit {SERIAL} at {HOME}/x ip {IP}\nserial: ABC12345\n".encode()
    res, _ = run_dump(tmp_path, "full", fake=FakeScope(fs=fs))
    mem = {n.split("/", 1)[1]: v for n, v in members(res.archive).items()}
    t = mem["files/etc/notes.txt"].decode()
    assert "<serial>" in t and "<ipv4>" in t and "<user>" in t and "ABC12345" not in t


def test_final_check_blocks_a_leak(tmp_path, monkeypatch):
    from opentrace import sysdump_pack
    monkeypatch.setattr(sysdump_pack, "decide", lambda priv, p, raw: {"status": "stored", "data": raw + f" {IP} ".encode(), "redacted": False, "text": True})
    with pytest.raises(S.DumpStopped):
        run_dump(tmp_path, "files")
    assert not list((tmp_path / "out").glob("*.tar.gz*"))


# robustness
def test_read_only_commands_only(tmp_path):
    fake = FakeScope()
    run_dump(tmp_path, "full", fake=fake, raw_mtd=True)
    assert len(fake.log) > 40
    for c in fake.log:
        if c == "echo sync":
            continue
        inner = re.fullmatch(r"sh -c '(.*)'", c, re.S).group(1)
        S.check_readonly(inner)


def test_vendor_shell_only_small_selection(tmp_path):
    fake = FakeScope(fast=False)
    res, _ = run_dump(tmp_path, "full", fake=fake)
    assert not fake.too_long
    m = manifest_of(res.archive)
    assert m["link"]["kind"] == "original-program-shell" and m["requested_level"] == "full"
    assert any("./install.sh" in n for n in m["notes"])
    mem = {n.split("/", 1)[1] for n in members(res.archive)}
    assert "files/keyprotocol.inf" in mem and "files/etc/inittab" in mem
    assert not any(n.startswith("files/usr/") or n.startswith("files/lib/") for n in mem)
    assert m["device"]["fpga_read_back"] == {} and "register" in json.dumps(m["device"]["fpga_read_back_errors"])
    assert not any("find / -xdev" in c for c in fake.log)
    byp = {f["path"]: f for f in m["files"]}
    assert byp["/dn.rbf"]["md5"] == hashlib.md5(fake.fs["/dn.rbf"]).hexdigest()
    assert m["hardware_presence"]["sd_slot"]["value"] == "no"


def test_vendor_time_budget_drops_files(tmp_path):
    res, _ = run_dump(tmp_path, "files", fake=FakeScope(fast=False), vendor_budget_s=5)
    m = manifest_of(res.archive)
    assert any("time budget" in f["status"] for f in m["files"])


def test_resume_after_connection_loss(tmp_path):
    fake = FakeScope(die_after_reads=6)
    with pytest.raises(S.DumpStopped) as e:
        run_dump(tmp_path, "full", fake=fake)
    assert e.value.code == 5 and "--resume" in str(e.value)
    out = tmp_path / "out"
    assert not list(out.glob("*.tar.gz*")) and (out / "sysdump-work" / "state.json").exists()
    with pytest.raises(S.DumpStopped) as e2:                      # a second run without --resume must not wipe the work
        run_dump(tmp_path, "full", fake=FakeScope())
    assert "--resume" in str(e2.value) and e2.value.code == 2
    fake2 = FakeScope()
    res, _ = run_dump(tmp_path, "full", fake=fake2, resume=True)
    assert res.archive and res.complete
    clean_dir = tmp_path / "clean"
    clean = S.dump(S.Options(out=str(clean_dir), level="full", hostnames=[HOST], quiet=True), FakeScope())
    a, b = members(res.archive), members(clean.archive)
    key = lambda d: {n.split("/", 1)[1]: v for n, v in d.items() if not n.endswith("manifest.json")}      # noqa: E731
    assert key(a) == key(b)
    assert fake.reads
    assert [c for c in fake2.log if "find / -xdev" in c] == []        # the file list was not made again


def test_resume_reads_less_than_a_fresh_run(tmp_path):
    f1 = FakeScope(die_after_reads=12)
    with pytest.raises(S.DumpStopped):
        run_dump(tmp_path, "full", fake=f1)
    f2 = FakeScope()
    run_dump(tmp_path, "full", fake=f2, resume=True)
    f3 = FakeScope()
    S.dump(S.Options(out=str(tmp_path / "other"), level="full", hostnames=[HOST], quiet=True), f3)
    assert len(f2.reads) < len(f3.reads)


def test_block_resume_inside_a_big_file(tmp_path):
    fake = FakeScope()
    state = {"n": 0}
    orig = fake.read_file

    def dying(path):
        if path == "/tmp/ot.b":
            state["n"] += 1
            if state["n"] == 2:
                fake.die_after_reads = 0          # the link is gone from here on
                raise TransportError("USB gone")
        return orig(path)
    fake.read_file = dying
    with pytest.raises(S.DumpStopped):
        run_dump(tmp_path, "full", fake=fake)
    blocks = list((tmp_path / "out" / "sysdump-work" / "blocks").rglob("*.blk"))
    assert len(blocks) == 1
    f2 = FakeScope()
    res, _ = run_dump(tmp_path, "full", fake=f2, resume=True)
    assert sum(1 for c in f2.log if "dd if=" in c and "usr/bin/app" in c) == 2     # blocks 1 and 2 only
    assert {n.split("/", 1)[1]: v for n, v in members(res.archive).items()}["files/usr/bin/app"] == f2.fs["/usr/bin/app"]


def test_timeout_is_clear_and_resumable(tmp_path):
    fake = FakeScope(hang="/proc/cpuinfo")
    t0 = time.time()
    with pytest.raises(S.DumpStopped) as e:
        run_dump(tmp_path, "info", fake=fake, step_timeout=0.3)
    assert time.time() - t0 < 2.5 and e.value.code == 5
    assert "did not answer" in str(e.value) and "--resume" in str(e.value)
    assert not list((tmp_path / "out").glob("*.tar.gz*"))
    lines = [json.loads(x) for x in next((tmp_path / "out").glob("*.log")).read_text().splitlines()]
    assert any(not x["ok"] and "timeout" in (x["error"] or "") for x in lines)


def test_connection_lost_at_start(tmp_path):
    class Dead(FakeScope):
        def shell(self, command):
            raise TransportError("USB gone")
    with pytest.raises(S.DumpStopped) as e:
        run_dump(tmp_path, "info", fake=Dead())
    assert e.value.code == 5 and "USB-B" in str(e.value)


def test_not_authorized_without_and_with_token(tmp_path):
    with pytest.raises(S.DumpStopped) as e:
        run_dump(tmp_path, "info", fake=FakeScope(auth=True))
    assert e.value.code == 5 and "not authorized (pair first)" in str(e.value) and "opentrace pair" in str(e.value)
    res, fake = run_dump(tmp_path / "t", "info", fake=FakeScope(auth=True), shell_token="tok-12345678")
    assert res.archive and fake.shell_token == "tok-12345678"
    assert "tok-12345678" not in res.log_file.read_text()


def test_single_failed_step_does_not_stop_the_dump(tmp_path):
    fs = make_fs()
    fake = FakeScope(fs=fs)
    orig = fake.run
    fake.run = lambda c: "" if "/proc/meminfo" in c else orig(c)
    res, _ = run_dump(tmp_path, "info", fake=fake)
    assert res.archive and manifest_of(res.archive)["device"]["mem_total_kb"] is None


def test_failed_file_is_listed_and_kept_for_retry(tmp_path):
    fake = FakeScope()
    orig = fake.read_file
    bad = fake.fs["/etc/inittab"]
    fake.read_file = lambda p: (_ for _ in ()).throw(IOError("bad")) if p == "/etc/inittab" or fake.getfile(p) == bad else orig(p)
    res, _ = run_dump(tmp_path, "files", fake=fake)
    m = manifest_of(res.archive)
    f = next(x for x in m["files"] if x["path"] == "/etc/inittab")
    assert f["status"].startswith("failed") and m["complete"] is False and res.complete is False
    assert (tmp_path / "out" / "sysdump-work").exists()


def test_corrupt_transfer_is_detected(tmp_path):
    fake = FakeScope()
    orig = fake.read_file
    fake.read_file = lambda p: orig(p)[:-1] + b"X" if p == "/dn.rbf" else orig(p)
    res, _ = run_dump(tmp_path, "files", fake=fake)
    assert next(x for x in manifest_of(res.archive)["files"] if x["path"] == "/dn.rbf")["status"].startswith("failed")
    assert "files/dn.rbf" not in {n.split("/", 1)[1] for n in members(res.archive)}


def test_archive_is_never_half_written(tmp_path, monkeypatch):
    out = tmp_path / "out"
    orig = tarfile.TarFile.addfile
    count = {"n": 0}

    def failing(self, ti, fo=None):
        count["n"] += 1
        if count["n"] == 4:
            raise OSError("disk full")
        return orig(self, ti, fo)
    monkeypatch.setattr(tarfile.TarFile, "addfile", failing)
    with pytest.raises(S.DumpStopped) as e:
        run_dump(tmp_path, "files")
    assert "nothing was written under its name" in str(e.value)
    assert not list(out.glob("*.tar.gz*"))
    monkeypatch.setattr(tarfile.TarFile, "addfile", orig)
    res, _ = run_dump(tmp_path, "files", resume=True)
    assert res.archive.exists() and not list(out.glob("*.part"))
    tarfile.open(res.archive).getmembers()


def test_interrupt_leaves_no_damage(tmp_path):
    fake = FakeScope()
    orig = fake.read_file
    seen = {"n": 0}

    def intr(p):
        seen["n"] += 1
        if seen["n"] == 5:
            raise KeyboardInterrupt
        return orig(p)
    fake.read_file = intr
    with pytest.raises(S.DumpStopped) as e:
        run_dump(tmp_path, "full", fake=fake)
    assert e.value.code == 130 and not list((tmp_path / "out").glob("*.tar.gz*"))
    assert not fake.tmp and fake.fs == make_fs()          # RAM temp files removed, nothing else touched


def test_nothing_written_on_the_scope_but_ram_temp(tmp_path):
    fake = FakeScope()
    before = dict(fake.fs)
    run_dump(tmp_path, "full", fake=fake, raw_mtd=True)
    assert fake.fs == before
    assert not fake.tmp                                  # the temporary files were removed again


def test_disk_space_check(tmp_path, monkeypatch):
    import shutil
    monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 5, 5))
    with pytest.raises(S.DumpStopped) as e:
        run_dump(tmp_path, "files")
    assert "disk space" in str(e.value)


def test_no_network_access(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network access")
    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    res, _ = run_dump(tmp_path, "full")
    assert res.archive
    src = (S.__file__ and open(S.__file__).read()) + open(S.__file__.replace("sysdump.py", "sysdump_pack.py")).read()
    assert not re.search(r"^\s*(import|from)\s+(socket|urllib|http|requests|ftplib|smtplib|ssl|webbrowser)\b", src, re.M)


def test_log_is_structured_and_next_to_the_archive(tmp_path):
    res, _ = run_dump(tmp_path, "info")
    assert res.log_file.parent == res.archive.parent
    lines = [json.loads(x) for x in res.log_file.read_text().splitlines()]
    assert lines and all({"t", "step", "ok", "ms", "error"} <= set(x) for x in lines)
    assert any(x["step"].startswith("shell:") for x in lines) and any(x["step"] == "link" for x in lines)
    res2, _ = run_dump(tmp_path / "b", "info", log=str(tmp_path / "mylog" / "x.log"))
    assert (tmp_path / "mylog" / "x.log").exists()


def test_poll_waits_for_the_scope(tmp_path):
    res, fake = run_dump(tmp_path, "info", fake=FakeScope(slow_polls=3))
    assert res.archive and sum(1 for c in fake.log if "cat /tmp/ot.n" in c) >= 4


def test_hash_timeout(tmp_path):
    with pytest.raises(S.DumpStopped) as e:
        run_dump(tmp_path, "info", fake=FakeScope(slow_polls=10 ** 6), hash_timeout=0.0)
    assert "did not finish" in str(e.value) and e.value.code == 8
