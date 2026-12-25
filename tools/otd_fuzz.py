#!/usr/bin/env python3
"""Fuzzer of the otd link (target/otd).

Starts the sanitizer build otd_host_asan (make -C target/otd host-asan) on a Unix socket and sends random and mutated frames:
valid frames of all known commands with random payloads and lengths, bad checksums, truncated frames, length fields 0 / 1 / 65535,
huge random byte blocks, long sequences of CONFIG / UI_KEY / panel keys / CARD / DETECT / source changes (0x69) and so on.
After every block of frames it checks that the process is alive, that no ASAN / UBSAN message appeared, that every reply is a
well formed frame and that the device still answers an echo (0x00) with the token that was sent. It also checks that the register
shadow (0x68) never shows a write to a register outside the positive list and that the backlight stays in 1..109.

Second part (--detect): random records through detect.c in the sanitizer build (fuzz_detect_asan).

    tools/otd_fuzz.py [--seconds 120] [--frames 100000] [--seed N] [--workdir DIR] [--no-detect] [--detect-records 400]
                      [--mode link|mix|both] [--small] [--fsize BYTES]

--mode mix (round 2 of the review): interaction scenarios with pauses instead of blocks of frames: DETECT, search, software trigger, measurement log,
autoset, standby with a running log, fast changes of the source (0x69), all 49 keys, random mixtures of all commands 0x70..0x7b (REF, MASK, SPEC, TREND; math / filter / spectrum / trend settings in the tail of CONFIG: stores, transfers,
mask tests with all actions while the source changes, the pages of MENU-SR), quit (0x7e) and restart
(the log must end with complete rows), and sabotage of the file system under the log and settings (directory removed, a directory in place of the
file, no permission, a cut file). Besides the sanitizer reports it fails when the main loop needs more than 12 s to answer (the watchdog bites after
30 s) or does not end 15 s after a quit. --small: the shortest intervals of the log and the settings (20 ms, 256 byte limit), so those paths run all the
time; --fsize: file size limit of the device process (disk full: writes fail with EFBIG).

Exit code 0 = clean, 1 = a finding. The work directory (default: fuzz_work/ in the project) holds the socket, the shell output, the files
that 0x50 writes and, after a failure, last_block.bin (the bytes of the block that was running). Safety: the device program runs with an
empty PATH (the shell commands 0x11 only find builtins), frames for 0x10 / 0x50 / 0x11 are built from fixed safe templates.
"""
import argparse
import os
import random
import resource
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OTD_DIR = ROOT / "target" / "otd"
ASSETS = ROOT / "ui_build"
NSAMP = 4064
FB_BYTES = 800 * 480 * 2
ALLOWED = set(range(0x16)) | {0x18, 0x19, 0x1A, 0x1B, 0x22, 0x23, 0x2B, 0x2C, 0x2D, 0x2E}
SAN_MARKERS = (b"AddressSanitizer", b"runtime error", b"UndefinedBehaviorSanitizer", b"SUMMARY:", b"LeakSanitizer")
FLUSH = bytes(65600)                         # zero bytes: no frame head, the device skips them and a pending long frame ends in them


class Finding(Exception):
    pass


class Gone(Exception):
    """the device ended by itself with exit code 0: a stray quit frame (0x7e) inside random bytes; the sum byte 0x66 is accepted for
    any frame (the link protocol), so one noise block in a few hundred contains one. Not a finding: restart and go on."""


def frame(head, cmd, payload=b""):
    body = bytes([head]) + struct.pack("<H", (len(payload) + 2) & 0xFFFF) + bytes([cmd]) + payload
    return body + bytes([sum(body) & 255])


# frame generators
SRC_NAMES = ["sine", "square", "pwm", "uart", "dc", "noise", "ringing", "gauss", "flicker", "pwmramp", "glitch", "can", "i2c", "i2cclk", "spiky"]
SAFE_READ = [b"fz_a", b"fz_b", b"/dev/null", b"/etc/hostname", b"nonexistent", b".", b"", b"/proc/self/stat", b"a" * 1023, b"a" * 1024, b"a" * 3000]
SAFE_WRITE = [b"fz_a", b"fz_b", b"fz_dir/x", b"", b"a" * 200, b"a" * 1023, b"a" * 1024, b"a" * 2000, b"/dev/null"]
SAFE_SHELL = [b"echo hi", b":", b"true", b"echo " + b"x" * 5000, b"exit 3", b"echo $((1+1))", b"cd .; echo ok", b"", b"X=" + b"y" * 3000]


class Gen:
    def __init__(self, rng):
        self.r = rng

    def rb(self, n):
        return bytes(self.r.getrandbits(8) for _ in range(n)) if n < 64 else self.r.randbytes(n)

    def u16(self):
        return self.r.choice([0, 1, 2, 0xFF, 0x100, 0x7FFF, 0x8000, 0xFFFE, 0xFFFF, self.r.randrange(65536)])

    def u32(self):
        return self.r.choice([0, 1, 0xFF, 0xFFFF, 0x10000, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 0xFFFFFFF0, self.r.getrandbits(32)])

    def smallpay(self):
        return self.rb(self.r.choice([0, 1, 2, 3, 4, 5, 8, 12, 19, 33, 100]))

    def key(self):
        # 11 MENU-SR (reference and mask pages), 15 MENU-CURSOR (cursor / history / search pages), 12 MENU-MEASURE (measure / log pages), 19 CT-RS, 37 / 38 HZ-PSUB / HZ-PADD (cursor move or history)
        # and 43 / 44 TG-PSUB / TG-PADD browse the history, FN-0..7 press the soft keys of the open page
        # 23 VT-MATH-MENU: the pages Math -> Filter -> Spectrum -> Trend
        return self.r.choice([self.r.randrange(49), self.r.randrange(49), self.r.randrange(256), self.u16(), 15, 15, 12, 12, 11, 11, 37, 38, 43, 44, 8, 9, 19, 23, 23, self.r.randrange(8), self.r.randrange(8)])

    def history(self):
        """0x75 HISTORY: valid and broken payloads of all operations (positions around 0, 1, count, 512, 0xFFFF)"""
        r = self.r
        pos = r.choice([0, 1, 2, 10, 100, 511, 512, 513, 0xFFFF, 0xFFFE, r.randrange(65536)])
        op = r.choice([0, 1, 1, 2, 3, 3, 4, 4, 4, 5, 6, 6, 6, 7, 7, 7, 8, 8, 8, 255])
        if op == 0:
            return b"\0" + self.rb(r.choice([0, 0, 2]))
        if op in (1, 2):
            return bytes([op]) + struct.pack("<H", pos)[:r.choice([2, 2, 2, 1, 0])]
        if op == 3:
            return bytes([3]) + struct.pack("<HBHH", pos, r.choice([0, 1, 2, 255]), r.choice([0, 1, 4000, 4063, 4064, 4065, 65535]),
                                            r.choice([0, 1, 64, 2032, 4064, 4065, 65535]))[:r.choice([8, 8, 8, 7, 3])]
        if op == 4:
            sub = r.choice([0, 0, 1, 1, 2, 3, 4, 5, 255])
            if sub == 0:
                return bytes([4, 0, r.choice([0, 1, 2, 3, 4, 5, 6, 7, 255]), r.choice([0, 1, 2]), *struct.pack("<I", r.choice([0, 1, 5, 20, 70, 100, 5000, 50000, 4000000000, 4000000001, 0xFFFFFFFF, 0xFFFFFF9C, r.getrandbits(32)])), r.choice([0, 1])][:r.choice([9, 9, 9, 8, 3, 2])])
            if sub == 1:
                return bytes([4, 1]) + struct.pack("<H", r.choice([0, 1, 8, 64, 512, 513, 65535]))[:r.choice([2, 2, 1, 0])]
            if sub == 2:
                return bytes([4, 2]) + struct.pack("<HH", r.choice([0, 1, 100, 511, 600, 65535]), r.choice([0, 1, 50, 200, 201, 65535]))[:r.choice([4, 4, 3, 0])]
            return bytes([4, sub]) + self.rb(r.choice([0, 1, 1, 2]))
        if op == 6:                                             # live mode set: mode, type, channel, threshold, min n
            return bytes([6, r.choice([0, 1, 1, 2, 2, 3, 255]), r.choice([0, 1, 2, 3, 4, 5, 6, 7, 255]), r.choice([0, 1, 2]),
                          *struct.pack("<I", r.choice([0, 1, 5, 20, 70, 100, 5000, 50000, 4000000000, 0xFFFFFFFF, 0xFFFFFF9C, r.getrandbits(32)])),
                          r.choice([0, 1, 2, 4, 64, 65, 255])][:r.choice([9, 9, 9, 8, 7, 3, 2])])
        if op == 7:                                             # live data: info, hit header, hit samples, clear
            sub = r.choice([0, 0, 1, 1, 2, 2, 3, 4, 255])
            k = r.choice([0, 1, 2, 31, 32, 33, 0xFFFF])
            if sub == 1:
                return bytes([7, 1]) + struct.pack("<H", k)[:r.choice([2, 2, 1, 0])]
            if sub == 2:
                return bytes([7, 2]) + struct.pack("<HBHH", k, r.choice([0, 1, 2, 255]), r.choice([0, 4000, 4064, 4065, 65535]), r.choice([0, 1, 2032, 4064, 4065, 65535]))[:r.choice([7, 7, 7, 6, 2])]
            return bytes([7, sub]) + self.rb(r.choice([0, 0, 1]))
        if op == 8:                                             # pins and filter: info, pin, unpin, unpin all, auto flags, filter, navigate, list, state
            sub = r.choice([0, 1, 1, 2, 2, 3, 4, 5, 5, 6, 6, 7, 8, 9, 255])
            if sub in (1, 2, 8):
                return bytes([8, sub]) + struct.pack("<H", pos)[:r.choice([2, 2, 2, 1, 0])]
            if sub == 7:
                return bytes([8, 7]) + struct.pack("<HH", r.choice([0, 1, 31, 32, 0xFFFF]), r.choice([0, 1, 32, 33, 0xFFFF]))[:r.choice([4, 4, 3, 0])]
            if sub in (4, 5, 6):
                return bytes([8, sub, r.choice([0, 1, 2, 3, 4, 255])][:r.choice([3, 3, 3, 2])])
            return bytes([8, sub]) + self.rb(r.choice([0, 0, 1, 3]))
        return bytes([op]) + self.rb(r.choice([0, 1, 2, 5]))

    def config(self):
        r = self.r
        tb = r.choice([0xFF, 0xFF, r.randrange(9, 23), r.randrange(9, 23), r.randrange(9, 23), r.randrange(256), 23, 31]) if r.random() > 0.02 else r.choice([23, 28, 31])
        p = bytes([tb, r.choice([0xFF, 0, 1, 2]), 0, 0])
        lv = r.choice([0x7FFF, 0, 5, -5, 100, -100, 1000, -1000, 1001, -32768, 32767, r.randrange(-300, 300)])
        p = p[:2] + struct.pack("<h", lv)
        sens = r.choice([0xFFFF, 0, 0x5500, 0x4000, 0x39C0, r.randrange(65536)])
        p += struct.pack("<H", sens) + bytes([r.choice([0xFF, 0, 1, 2]), r.choice([0xFF, 0, 0, 1, 2, 3])])
        n = r.choice([8, 8, 12, 13, 14, 15, 19, 19, 25, 0, 3, 7, 19, 19, 37, 37, 30, 24, 36])
        sleep = r.choice([0xFFFFFFFF, 0xFFFFFFFF, 3600, 0, 1, 60, 0x7FFFFFFF])
        ext = struct.pack("<I", sleep) + bytes([r.choice([0xFF, 0, 1, 4, 2, 255, 5]), r.choice([0xFF, 0, 1, 2]), r.choice([0xFF, 0, 1, 2, 3, 4])])
        ext += struct.pack("<I", r.choice([0xFFFFFFFF, 20, 19, 1000, 1000000, 4000000000, 4000000001, 0, r.getrandbits(32) % 100000]))
        base = p + ext + self.rb(8)
        return base[:n] if n <= 19 else base[:19] + self.cfg_tail()[:n - 19]

    def cfg_tail(self):
        """the tail of CONFIG from offset 19: math (on, op, scale, cards, detect), filters (type, n u16), spectrum (window, source, peak table, trend popup),
        trend (channel, measurement), spectrum popup; valid values most of the time, the limits and beyond otherwise"""
        r = self.r
        k = lambda *v: r.choice(list(v) + [0xFF, 0xFF])
        bad = r.random() < 0.15
        t = bytes([k(0, 1), k(0, 1, 2, 3, 4, 5, 6, 7) if not bad else r.choice([8, 9, 255]), k(0, 1, 5, 9) if not bad else r.choice([10, 200]), k(0, 1), k(0, 1)])
        t += bytes([k(0, 1, 2, 3)]) + struct.pack("<H", r.choice([0xFFFF, 2, 8, 64, 256, 3, 17] + ([0, 1, 257, 1000] if bad else [])))
        t += bytes([k(0, 1, 2, 3)]) + struct.pack("<H", r.choice([0xFFFF, 2, 8, 64, 256, 128] + ([0, 1, 257, 1000] if bad else [])))
        t += bytes([k(0, 1), k(0, 1, 2), k(0, 1), k(0, 1), k(0, 1, 2), k(0, 1, 5, 13), k(0, 1)])
        return t

    def spec(self):
        r = self.r
        k = r.random()
        if k < 0.1:
            return self.rb(r.randrange(0, 120))
        name = r.choice(SRC_NAMES + ["bogus", ""])
        parts = [name]
        for _ in range(r.choice([0, 1, 2, 3, 4])):
            parts.append(r.choice(["0", "1", "-1", "nan", "inf", "-inf", "1e30", "1e9", "1e300", "abc", "", "50", "75.5", "-3", str(r.randrange(1, 2000000)), "9" * 40]))
        return ":".join(parts).encode()

    def payload(self, cmd):
        r = self.r
        if cmd == 0x00:
            return self.rb(r.choice([0, 1, 7, 100, 1000, 1000, 8000, 65533 if r.random() < 0.02 else 17]))
        if cmd == 0x10:
            return b"\x00" + r.choice(SAFE_READ)
        if cmd == 0x11:
            return r.choice(SAFE_SHELL)
        if cmd == 0x51:                                                   # PAIR: request (valid and broken), status, list, revoke, unknown ops; the host test ops 0xF0.. only with harmless values
            op = r.choice([0, 0, 0, 1, 1, 2, 3, 4, 255, 0xF3, 0xF5, 0xF1, 0xF2])
            if op == 0:
                lab = bytes(r.choice(range(32, 127)) for _ in range(r.choice([0, 1, 5, 24, 24, 25, 60])))
                if r.random() < 0.2:
                    lab = lab[:3] + bytes([r.choice([0, 7, 10, 127, 200, 255])]) + lab[3:]
                return bytes([0]) + self.rb(r.choice([16, 16, 16, 15, 17, 0, 40])) + lab
            if op == 0xF1 or op == 0xF2:
                return bytes([op, 0])
            if op == 0xF3:
                return bytes([op]) + self.rb(r.choice([0, 0, 0]))
            return bytes([op]) + self.rb(r.choice([0, 1, 16, 16, 17, 64]))
        if cmd == 0x52:                                                   # AUTH: random token, an inner command that is never shell, file or quit (the switch above would serve it)
            inner = r.choice([0x00, 0x61, 0x67, 0x68, 0x71, 0x72, 0x73, 0x74, 0x75, 0x77, 0x51, 0x52, 0x7f, 0x55])
            pl = self.rb(r.choice([0, 1, 2, 8])) if inner in (0x52, 0x7f, 0x55) else self.payload(inner)
            return self.rb(r.choice([16, 16, 16, 15, 17, 0, 40])) + bytes([inner]) + pl
        if cmd == 0x50:
            sub = r.choice([0, 1, 1, 1, 2, 2, 3, 255])
            if sub == 0:
                return b"\x00" + r.choice(SAFE_WRITE)
            if sub == 1:
                return b"\x01" + self.rb(r.choice([0, 1, 100, 5000]))
            return bytes([sub]) + self.rb(r.choice([0, 1, 1, 2]))
        if cmd == 0x60:
            out = b""
            for _ in range(r.choice([0, 1, 2, 5, 20, 100])):
                op = r.choice([0, 0, 0, 0, 1, 2, 255])
                reg = r.choice([r.randrange(0x16), 0x16, 0x17, 0x18, 0x1C, 0x21, 0x24, 0x25, 0x40, 0x44, r.randrange(256), 0x2D, 0x2E])
                val = r.choice([0, 1, 5, 100, r.randrange(65536)]) if op == 0 else r.choice([0, 1, 5, 20, 20, 100])
                out += struct.pack("<BBH", op, reg, val)
            return out + self.rb(r.choice([0, 0, 0, 1, 2, 3]))
        if cmd == 0x61:
            return self.rb(r.choice([0, 1, 2, 2, 2, 3])) if r.random() < 0.3 else bytes([r.choice([0, 3, 4, 0x0D, 0x0E, 0x13, 0x4F, 0x50, 255, r.randrange(256)]), r.choice([0, 1, 5, 100, 101, 200, 255, r.randrange(256)])])
        if cmd == 0x62:
            if r.random() < 0.001:
                return struct.pack("<IH", self.u32(), self.u16())
            return struct.pack("<IH", r.choice([0, 0, 100, 5000]), r.choice([0, 1, 50, 300]))
        if cmd == 0x63:
            return struct.pack("<H", r.choice([0, 1, 2, 3, 3] + ([200, 65535] if r.random() < 0.01 else [])))
        if cmd == 0x64:
            return struct.pack("<HH", r.choice([0, 1, 2, 3] + ([100, 2000] if r.random() < 0.02 else [])), r.choice([0, 1, 100, 8128, 8129, 65535, r.randrange(65536)]))
        if cmd == 0x65:
            n = r.choice([0, 1, 10, 100, 2000])
            off = r.choice([0, 100, FB_BYTES - 10, FB_BYTES - 1, FB_BYTES, FB_BYTES + 1, 0xFFFFFFF0, 0xFFFFFFFF, 0x80000000, self.u32(), r.randrange(FB_BYTES)])
            return struct.pack("<I", off) + self.rb(n) if r.random() > 0.05 else self.rb(r.randrange(4))
        if cmd == 0x66:
            return struct.pack("<IHB", r.choice([0, 0, FB_BYTES - 5, FB_BYTES, FB_BYTES + 1, 0xFFFFFFFF, r.randrange(FB_BYTES), r.randrange(100000)]), r.choice([0, 1, 100, 60000, 60001, 65535]), r.choice([0, 1, 2, 3, 255])) if r.random() > 0.2 else struct.pack("<IH", r.choice([0, FB_BYTES - 5, FB_BYTES, FB_BYTES + 1, 0xFFFFFFFF, r.randrange(FB_BYTES)]), r.choice([0, 1, 100, 60000, 60001, 65535]))
        if cmd == 0x67:
            return struct.pack("<H", self.key() if r.random() > 0.2 else r.randrange(65536))
        if cmd == 0x68:
            return b""
        if cmd == 0x69:
            return bytes([r.choice([0, 1, 0, 1, 2, 255])]) + self.spec()
        if cmd == 0x70:
            return self.config()
        if cmd == 0x71:
            return self.smallpay()
        if cmd == 0x72:
            return struct.pack("<H", self.key())
        if cmd == 0x73:
            strs = b"\0".join(r.choice([b"", b"Title", b"x" * 100, "\xc3\xa4\xc3\xb6\xc3\xbc".encode() * 40, self.rb(r.randrange(60)).replace(b"\0", b"A")]) for _ in range(r.choice([0, 1, 2, 3, 3, 4])))
            return bytes([r.choice([0, 1, 6, 30, 255]), r.choice([0, 1, 2, 3, 4, 255])]) + strs
        if cmd == 0x74:
            return bytes([r.choice([0, 1, 1, 2, 3, 4, 5, 255])]) + self.rb(r.choice([0, 0, 0, 3]))
        if cmd == 0x75:
            return self.history()
        if cmd == 0x76:
            return self.logcmd()
        if cmd == 0x77:
            return self.cursorcmd()
        if cmd == 0x78:
            return self.refcmd()
        if cmd == 0x79:
            return self.maskcmd()
        if cmd == 0x7a:
            return self.speccmd()
        if cmd == 0x7b:
            return self.trendcmd()
        return self.rb(r.randrange(0, 40))

    def logcmd(self):
        """0x76 LOG: info / start / stop / clear and reads with offsets and lengths around the file end and the limits"""
        r = self.r
        op = r.choice([0, 0, 1, 1, 2, 3, 4, 4, 4, 4, 5, 255])
        if op == 4:
            return bytes([4, r.choice([0, 0, 1, 2, 255])]) + struct.pack("<IH", r.choice([0, 0, 1, 100, 4095, 4096, 4097, 0xFFFFFFFF, self.u32()]),
                                                                           r.choice([0, 1, 100, 2000, 2001, 65535]))[:r.choice([6, 6, 6, 5, 2, 0])]
        return bytes([op]) + self.rb(r.choice([0, 0, 0, 2]))

    def cursorcmd(self):
        """0x77 CURSOR: get, set (in range, at the limits, beyond), measurement table, card selection"""
        r = self.r
        op = r.choice([0, 0, 1, 1, 1, 2, 2, 3, 3, 4, 255])
        if op == 1:
            v = lambda: r.choice([0, 1, -1, -99, 99, -100, 100, -1600, 1599, -1601, 1600, 0x7FFF, -32768, r.randrange(-300, 300)]) & 0xFFFF
            return bytes([1, r.choice([0, 1, 1, 0xFF, 2]), r.choice([0, 1, 2, 3, 0xFF, 4])]) + struct.pack("<HHHH", v(), v(), v(), v())[:r.choice([8, 8, 8, 7, 0])]
        if op == 3:
            return bytes([3, r.choice([0, 1, 2]), r.choice([0, 1, 2, 3]), r.choice([0, 3, 7, 13, 14, 255])])[:r.choice([4, 4, 4, 3, 1])]
        return bytes([op]) + self.rb(r.choice([0, 0, 0, 2]))

    def refcmd(self):
        """0x78 REF: info, store (slots and sources around the limits), show / hide / clear, read and write chunks"""
        r = self.r
        slot = r.choice([0, 1, 2, 3, 3, 4, 5, 255, r.randrange(256)])
        op = r.choice([0, 1, 1, 1, 2, 3, 4, 5, 5, 6, 6, 6, 7, 255])
        if op == 1:
            return (bytes([1, slot]) + struct.pack("<H", r.choice([0, 0, 1, 2, 100, 511, 512, 513, 0xFFFF, 0xFFFE, r.randrange(65536)])))[:r.choice([4, 4, 4, 3, 2, 1])]
        if op in (2, 3, 4):
            return bytes([op, slot])[:r.choice([2, 2, 2, 1])]
        if op == 5:
            return (bytes([5, slot, r.choice([0, 1, 2, 255])]) + struct.pack("<HH", r.choice([0, 1, 4000, 4063, 4064, 4065, 65535]),
                                                                             r.choice([0, 1, 64, 2032, 4064, 4065, 65535])))[:r.choice([7, 7, 7, 6, 3])]
        if op == 6:
            n = r.choice([0, 1, 4, 100, 2000, 4064, 4065])
            body = bytes([6, slot, r.choice([0, 1, 2, 3, 255]), r.choice([8, 9, 14, 14, 20, 31, 32, 255]), r.choice([0, 1, 2, 255])])
            body += struct.pack("<HH", r.choice([0, 0, 1, 2000, 4000, 4064, 4065, 65535]), n if r.random() < 0.85 else r.choice([0, 1, 65535]))
            return (body + self.rb(n))[:r.choice([len(body) + n] * 8 + [9, 5, 2])]
        return bytes([op]) + self.rb(r.choice([0, 0, 1, 2]))

    def maskcmd(self):
        """0x79 MASK: set (valid, at the limits and beyond), clear, info, status, reads of the file"""
        r = self.r
        op = r.choice([0, 0, 0, 1, 2, 2, 3, 3, 4, 4, 5, 255])
        if op == 0:
            return (bytes([0, r.choice([0, 0, 1, 2, 3, 4, 255]), r.choice([1, 2, 3, 3, 0, 4, 255]), r.choice([0, 1, 4, 127, 128, 255])])
                    + struct.pack("<H", r.choice([0, 1, 4, 200, 201, 65535])) + bytes([r.choice([0, 0, 1, 2, 3, 255]), r.choice([0, 1, 8, 64, 65, 255]), r.choice([0, 1, 4, 4, 32, 255])]))[:r.choice([9, 9, 9, 8, 7, 6, 2, 1])]
        if op == 4:
            return bytes([4]) + struct.pack("<IH", r.choice([0, 0, 1, 100, 4095, 4096, 0xFFFFFFFF, self.u32()]), r.choice([0, 1, 100, 2000, 2001, 65535]))[:r.choice([6, 6, 6, 5, 0])]
        if op == 3:
            return bytes([3]) + self.rb(r.choice([0, 0, 1]))
        return bytes([op]) + self.rb(r.choice([0, 0, 0, 2]))

    def speccmd(self):
        """0x7a SPEC: peaks and raw bins (sources, windows, ranges around the 256 bins and beyond)"""
        r = self.r
        op = r.choice([0, 0, 0, 1, 1, 2, 255])
        if op == 0:
            return bytes([0, r.choice([0, 1, 2, 2, 3, 255]), r.choice([0, 1, 1, 0xFF, 2, 255])])[:r.choice([3, 3, 3, 2, 1])]
        if op == 1:
            return (bytes([1, r.choice([0, 1, 2, 3]), r.choice([0, 1, 0xFF, 2])]) + struct.pack("<HH", r.choice([0, 0, 1, 100, 255, 256, 257, 65535]),
                                                                                              r.choice([0, 1, 20, 255, 256, 257, 65535])))[:r.choice([7, 7, 7, 6, 3])]
        return bytes([op]) + self.rb(r.choice([0, 0, 1, 2]))

    def trendcmd(self):
        """0x7b TREND: info, read (offsets and counts around the ring size), select (valid and wrong channel / measurement), clear"""
        r = self.r
        op = r.choice([0, 0, 1, 1, 1, 2, 2, 3, 4, 255])
        if op == 1:
            return (bytes([1]) + struct.pack("<HH", r.choice([0, 0, 1, 100, 599, 600, 601, 65535]), r.choice([0, 1, 50, 199, 200, 201, 65535])))[:r.choice([5, 5, 5, 4, 1])]
        if op == 2:
            return bytes([2, r.choice([0, 1, 2, 3, 0xFF]), r.choice([0, 1, 5, 11, 13, 14, 0xFF])])[:r.choice([3, 3, 3, 2, 1])]
        return bytes([op]) + self.rb(r.choice([0, 0, 1, 2]))

    CMDS = [0x00, 0x10, 0x11, 0x50, 0x60, 0x61, 0x62, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69, 0x70, 0x71, 0x72, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7a, 0x7b, 0x51, 0x52]
    # weights: cheap commands often, those that cost time (acquire, bench, stream, screenshot, shell) rarely
    WEIGHTS = [4, 1, 0.3, 3, 6, 5, 0.3, 0.1, 0.2, 4, 0.3, 6, 2, 2, 12, 3, 24, 6, 8, 12, 6, 6, 8, 8, 6, 6, 4, 6]
    CHEAP = (0x00, 0x61, 0x67, 0x68, 0x71, 0x72, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7a, 0x7b)         # may be repeated in a burst

    def head_for(self, cmd):
        h = 0x53 if cmd in (0x00, 0x10) else 0x43
        return h if self.r.random() > 0.04 else self.r.choice([0x53, 0x43])

    def known_frame(self):
        cmd = self.r.choices(self.CMDS, self.WEIGHTS)[0]
        return frame(self.head_for(cmd), cmd, self.payload(cmd))

    def odd_frame(self):
        """frames that are wrong in some way"""
        r = self.r
        k = r.randrange(9)
        cmd = r.choice([c for c in range(256) if c not in (0x7E, 0x11, 0x50, 0x10, 0x52)])
        if k == 0:                                                        # bad checksum
            f = bytearray(frame(r.choice([0x53, 0x43]), cmd, self.rb(r.randrange(30))))
            f[-1] = (f[-1] + r.randrange(1, 256)) & 255
            if f[-1] == 0x66:
                f[-1] = 0x67
            return bytes(f)
        if k == 1:                                                        # truncated frame
            f = self.known_frame()
            return f[:r.randrange(len(f))]
        if k == 2:                                                        # length field 0 / 1 / 65535 / wrong
            f = bytearray(frame(r.choice([0x53, 0x43]), cmd, self.rb(r.randrange(20))))
            f[1:3] = struct.pack("<H", r.choice([0, 1, 2, 3, 65535, 65534, len(f), r.randrange(65536)]))
            return bytes(f)
        if k == 3:                                                        # raw noise
            return self.rb(r.choice([1, 2, 3, 4, 5, 10, 100, 1000, 20000, 70000 if r.random() < 0.05 else 300]))
        if k == 4:                                                        # mutation of a valid frame
            f = bytearray(self.known_frame())
            for _ in range(r.randrange(1, 4)):
                m = r.randrange(3)
                i = r.randrange(len(f))
                if m == 0:
                    f[i] ^= 1 << r.randrange(8)
                elif m == 1:
                    f[i:i] = self.rb(r.randrange(1, 4))
                elif len(f) > 1:
                    del f[i]
            f[0:1] = f[0:1] if f else b"\x53"
            return self.guard(bytes(f))
        if k == 5:                                                        # a head byte inside the noise
            return self.rb(r.randrange(8)) + bytes([r.choice([0x53, 0x43])]) + self.rb(r.randrange(6))
        if k == 6:                                                        # unknown commands
            return frame(r.choice([0x53, 0x43]), cmd, self.rb(r.randrange(0, 50)))
        if k == 7:                                                        # sum byte 0x66 accepted
            f = bytearray(frame(self.r.choice([0x53, 0x43]), cmd, self.rb(r.randrange(10))))
            f[-1] = 0x66
            return bytes(f)
        return frame(r.choice([0x00, 0x01, 0xFF, 0x54]), cmd, self.rb(r.randrange(10)))   # wrong head

    @staticmethod
    def guard(f):
        """a mutated frame must not become a shell, file or quit command: those commands only come from the safe templates"""
        if len(f) >= 4 and f[3] in (0x7E, 0x11, 0x50, 0x10):
            b = bytearray(f)
            b[3] = 0x77
            return bytes(b)
        if len(f) >= 21 and f[3] == 0x52 and f[4 + 16] in (0x7E, 0x11, 0x50, 0x10):      # AUTH around a dangerous command
            b = bytearray(f)
            b[4 + 16] = 0x77
            return bytes(b)
        return f

    def item(self):
        r = self.r
        x = r.random()
        if x < 0.62:
            return self.known_frame()
        if x < 0.70:                                                      # burst: the same frame many times (ticker, keys)
            cmd = r.choice(self.CHEAP)
            return frame(self.head_for(cmd), cmd, self.payload(cmd)) * r.choice([2, 10, 100, 500])
        return self.odd_frame()


# session
def connect_unix(sock, path):
    """connect(2) of a Unix socket; paths of 108 bytes and more (deep CI work directories) go through the directory descriptor"""
    path = Path(path)
    if len(os.fsencode(str(path))) < 100:
        sock.connect(str(path))
        return
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        sock.connect(f"/proc/self/fd/{fd}/{path.name}")
    finally:
        os.close(fd)


class Dev:
    """otd_host_asan on a Unix socket; the replies are drained all the time and checked for well-formedness"""

    def __init__(self, binary, workdir, args=(), data_sub=None, small=False, fsize=None):
        self.workdir = Path(workdir).resolve()
        self.data_dir = self.workdir / data_sub if data_sub else self.workdir     # OTD_TMP: settings.cfg, the log, key log
        self.small = small
        self.fsize = fsize
        self.binary = Path(binary).resolve()
        self.args = list(args)
        self.errlog = self.workdir / "otd_stderr.txt"
        self.proc = None
        self.s = None
        self.rx = b""
        self.tx = b""
        self.echo_seen = None
        self.capture = None
        self.restarts = 0
        self.replies = 0

    def start(self):
        for stale in ("otd.sock",):
            try:
                (self.workdir / stale).unlink()
            except FileNotFoundError:
                pass
        self.data_dir.mkdir(exist_ok=True)
        env = {"PATH": "", "OTD_TMP": str(self.data_dir), "OTD_HINT_MS": "100",
               "OTD_AUTH_DISABLE": "1",                                                                                       # host hook: the shell templates below run without a pairing token (the AUTH / PAIR frames below are fuzzed with the same switch)
               "OTD_LOG_INTERVAL_MS": "50", "OTD_LOG_FLUSH_MS": "200", "OTD_LOG_MAX": "4096", "OTD_SETTINGS_MS": "100",
               "OTD_MASK_FLUSH_MS": "100", "OTD_MASK_MAX": "8192",                                                           # the mask log hits its limit, too
               # the log rotates and settings.cfg is written during the run
               "ASAN_OPTIONS": "exitcode=77:detect_leaks=0:abort_on_error=0:handle_abort=0",
               "UBSAN_OPTIONS": "exitcode=78:print_stacktrace=1"}
        if self.small:                                                    # intervals as short as the program allows: the log and settings paths run all the time
            env.update({"OTD_LOG_INTERVAL_MS": "20", "OTD_LOG_FLUSH_MS": "20", "OTD_LOG_MAX": "256", "OTD_SETTINGS_MS": "10", "OTD_HINT_MS": "100", "OTD_MASK_FLUSH_MS": "20", "OTD_MASK_MAX": "256"})
        self.err = open(self.errlog, "wb" if self.fsize else "ab")           # file size limit: the stderr file must not hit it (the exit codes 77 / 78 still tell)
        pre = None
        if self.fsize:                                                    # "disk full": writes beyond the limit fail with EFBIG (SIGXFSZ ignored)
            def pre(n=self.fsize):
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                resource.setrlimit(resource.RLIMIT_FSIZE, (n, n))
        self.proc = subprocess.Popen([str(self.binary), "-a", str(ASSETS), "-l", "otd.sock", "-t", "14"] + self.args, cwd=self.workdir, env=env,
                                     stdout=subprocess.DEVNULL, stderr=self.err, preexec_fn=pre)
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        for _ in range(200):
            if self.proc.poll() is not None:
                raise Finding(f"otd_host_asan did not start (exit {self.proc.returncode}): " + self.stderr_tail())
            try:
                connect_unix(self.s, self.workdir / "otd.sock")
                break
            except OSError:
                time.sleep(0.05)
        else:
            state = "still running" if self.proc.poll() is None else f"exit {self.proc.returncode}"
            raise Finding(f"otd_host_asan did not open its socket within 10 s ({state}); stderr:\n" + (self.stderr_tail() or "(empty)")
                          + "\n(if this is 'AddressSanitizer: DEADLYSIGNAL' or empty: sudo sysctl -w vm.mmap_rnd_bits=28)")
        self.s.setblocking(False)
        self.rx = self.tx = b""

    def stderr_tail(self, n=3000):
        try:
            return (self.workdir / "otd_stderr.txt").read_bytes()[-n:].decode("latin-1")
        except OSError:
            return ""

    def check_alive(self):
        err = b""
        try:
            err = self.errlog.read_bytes()
        except OSError:
            pass
        for m in SAN_MARKERS:
            if m in err:
                raise Finding("sanitizer report:\n" + err[-4000:].decode("latin-1"))
        rc = self.proc.poll()
        if rc is not None:
            if rc == 0:
                return False                                              # the program ended by itself (a stray 0x7e): restart
            raise Finding(f"otd_host_asan ended with code {rc}\n" + err[-3000:].decode("latin-1"))
        return True

    def restart(self):
        self.restarts += 1
        try:
            self.s.close()
        except OSError:
            pass
        self.err.close()
        self.start()

    def queue(self, data):
        self.tx += data

    def pump(self, timeout=0.05):
        """send what is queued, read and check what comes back"""
        rl, wl, _ = select.select([self.s], [self.s] if self.tx else [], [], timeout)
        if wl:
            try:
                n = self.s.send(self.tx[:262144])
                self.tx = self.tx[n:]
            except (BlockingIOError, InterruptedError):
                pass
            except (ConnectionResetError, BrokenPipeError):
                self.link_lost("link closed while sending")
        if rl:
            try:
                d = self.s.recv(1 << 20)
            except (BlockingIOError, InterruptedError):
                d = None
            except ConnectionResetError:
                self.link_lost("link reset")
            if d == b"":
                self.link_lost("link closed by the device")
            if d:
                self.rx += d
                self.parse()

    def link_lost(self, why):
        try:
            self.proc.wait(3)
        except subprocess.TimeoutExpired:
            pass
        if self.proc.poll() == 0:
            raise Gone()
        raise Finding(why + (f" (exit code {self.proc.poll()})" if self.proc.poll() is not None else ""))

    def parse(self):
        while len(self.rx) >= 3:
            h = self.rx[0]
            ln = self.rx[1] | (self.rx[2] << 8)
            if h not in (0x53, 0x43) or ln < 2:
                raise Finding(f"malformed reply header {self.rx[:8].hex()}")
            total = ln + 3
            if len(self.rx) < total:
                return
            f = self.rx[:total]
            self.rx = self.rx[total:]
            if (sum(f[:-1]) & 255) != f[-1]:
                raise Finding(f"reply with a wrong checksum: {f[:16].hex()}")
            self.replies += 1
            if self.capture is not None:
                self.capture.append((f[0], f[3], f[4:-1]))
            if f[0] == 0x53 and f[3] == 0x80:
                self.echo_seen = f[4:-1]

    def drain(self, timeout):
        t0 = time.time()
        while self.tx and time.time() - t0 < timeout:
            self.pump(0.02)

    def echo_check(self, token, timeout=40):
        self.echo_seen = None
        self.queue(FLUSH + frame(0x53, 0x00, token))
        t0 = time.time()
        while time.time() - t0 < timeout:
            self.pump(0.02)
            if self.echo_seen == token:
                return
            if self.proc.poll() is not None:
                return
        raise Finding(f"the device does not answer echo {timeout} s after a block (hang or lost link)")

    def close(self):
        try:
            self.queue(frame(0x43, 0x7E))
            self.pump(0.2)
        except Exception:
            pass
        try:
            self.s.close()
        except OSError:
            pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.err.close()
        return self.proc.returncode


def reply_of(dev, head, cmd, payload, timeout=15):
    """synchronous request: the payload of the reply (the replies to earlier frames are skipped)"""
    dev.drain(timeout)
    dev.capture = []
    try:
        dev.queue(FLUSH + frame(head, cmd, payload))
        t0 = time.time()
        while time.time() - t0 < timeout:
            dev.pump(0.02)
            for h, c, p in dev.capture:
                if h == head and c == (cmd | 0x80):
                    return p
            if dev.proc.poll() is not None:
                break
    finally:
        dev.capture = None
    raise Finding(f"no reply to command 0x{cmd:02x}")


def sanity(dev):
    """register shadow outside the positive list, backlight range, STATUS length"""
    sh = reply_of(dev, 0x43, 0x68, b"")
    if len(sh) != 0x50 * 2:
        raise Finding(f"shadow reply of {len(sh)} bytes")
    regs = struct.unpack("<80H", sh)
    for reg in range(0x50):
        if reg not in ALLOWED and regs[reg] != 0:
            raise Finding(f"register 0x{reg:02x} was written (0x{regs[reg]:04x}), it is not on the positive list")
    st = reply_of(dev, 0x43, 0x71, b"")
    if len(st) < 272:
        raise Finding(f"STATUS of {len(st)} bytes")
    if not 1 <= st[18] <= 109:
        raise Finding(f"backlight {st[18]} out of 1..109")


def reset_state(dev, g):
    """back to a calm state: edge trigger, timebase 14, run, hint off, no card, a known source (the next block must not live with slow timebases)"""
    for f in (frame(0x43, 0x74, bytes([2])), frame(0x43, 0x74, bytes([4])),
              frame(0x43, 0x70, struct.pack("<BBhHBBI", 14, 0, 0, 0x5500, 1, 0, 3600) + bytes([0, 0, 2]) + struct.pack("<I", 1000)),
              frame(0x43, 0x73, bytes([0, 0])), frame(0x43, 0x72, struct.pack("<H", 44)), frame(0x43, 0x67, struct.pack("<H", 0xFF)),
              frame(0x43, 0x72, struct.pack("<H", 47)), frame(0x43, 0x69, b"\x00sine:10000:75"), frame(0x43, 0x69, b"\x01square:1000:60")):
        dev.queue(f)


def run_link(binary, workdir, seconds, frames, seed, log=print, quiet=False):
    rng = random.Random(seed)
    g = Gen(rng)
    dev = Dev(binary, workdir)
    stats = {"frames": 0, "blocks": 0, "bytes": 0, "restarts": 0}
    t_end = time.time() + seconds
    dev.start()
    last_block = b""
    try:
        while time.time() < t_end or stats["frames"] < frames:
            if time.time() > t_end + 600:                                 # the frame goal does not extend the run for ever
                break
            if time.time() >= t_end and frames <= 0:
                break
            if not dev.check_alive():
                dev.restart()
                stats["restarts"] += 1
            nitems = rng.choice([2, 20, 100, 300, 600])
            block = bytearray()
            for _ in range(nitems):
                f = g.item()
                block += f
                stats["frames"] += 1
            last_block = bytes(block)
            dev.queue(last_block)
            stats["bytes"] += len(block)
            token = rng.randbytes(16)
            try:
                dev.echo_check(token)
            except Gone:
                dev.restart()
                stats["restarts"] += 1
                continue
            except Finding:
                (Path(workdir) / "last_block.bin").write_bytes(last_block)
                raise
            if rng.random() < 0.2:
                reset_state(dev, g)
            stats["blocks"] += 1
            if stats["blocks"] % 20 == 0:
                if not dev.check_alive():
                    dev.restart()
                    stats["restarts"] += 1
                    continue
                try:
                    reset_state(dev, g)
                    dev.echo_check(rng.randbytes(16))
                    sanity(dev)
                except Gone:
                    dev.restart()
                    stats["restarts"] += 1
            if not quiet and stats["blocks"] % 200 == 0:
                log(f"  {stats['frames']} frames, {stats['blocks']} blocks, {stats['bytes'] // 1024} KiB, {stats['restarts']} restarts")
        if dev.check_alive():
            try:
                reset_state(dev, g)
                dev.echo_check(rng.randbytes(16))
                sanity(dev)
            except Gone:
                dev.restart()
    except Finding:
        (Path(workdir) / "last_block.bin").write_bytes(last_block)
        try:
            dev.proc.wait(3)
        except subprocess.TimeoutExpired:
            dev.proc.kill()
        dev.check_alive()                                                 # a sanitizer message is the more precise finding
        raise
    rc = dev.close()
    err = (Path(workdir) / "otd_stderr.txt").read_bytes()
    for m in SAN_MARKERS:
        if m in err:
            raise Finding("sanitizer report at exit:\n" + err[-4000:].decode("latin-1"))
    if rc not in (0, None):
        raise Finding(f"otd_host_asan exit code {rc}")
    stats["restarts"] = dev.restarts
    stats["replies"] = dev.replies
    return stats


# interaction scenarios (--mode mix)
class Mix(Gen):
    """Steps of a session as a person (or a script on the link) would drive it, with pauses in between, so that the state machines of the
    main loop (DETECT, search, software trigger, measurement log, autoset, settings, sleep mode) really run side by side:
    every step is a list of (frame, pause in s). The frames are valid and in range most of the time; the rest comes from Gen."""

    KINDS = ["keys", "keys", "menu", "src", "src", "detect", "detect", "search", "search", "live", "live", "log", "log", "cursor", "config", "config",
             "autoset", "hist", "sleep", "noise", "noise", "fs", "quit", "force", "ref", "ref", "mask", "mask", "mask", "math", "math", "dsp", "dsp", "trend"]

    def key_frame(self, k=None):
        r = self.r
        k = r.randrange(49) if k is None else k
        return frame(0x43, 0x72, struct.pack("<H", k)) if r.random() < 0.8 else frame(0x43, 0x67, struct.pack("<H", k if r.random() < 0.7 else r.randrange(256)))

    def good_spec(self):
        r = self.r
        name = r.choice(SRC_NAMES[:12])
        return f"{name}:{10 ** r.uniform(0, 7):.1f}:{r.uniform(5, 100):.0f}".encode() if r.random() < 0.9 else self.spec()

    def good_thr(self, typ):
        r = self.r
        if typ in (0, 1, 2):
            return r.choice([20, 100, 1000, 5000, 50000, 1000000, 100000000, 4000000000, r.randrange(20, 5000000)])
        return {3: r.randrange(10, 100), 4: r.randrange(1, 4001), 5: r.randrange(-127, 128) & 0xFFFFFFFF, 6: r.randrange(1, 255)}[typ]

    def step(self):
        r = self.r
        kind = r.choice(self.KINDS)
        fr = []                                                       # (frame, pause)
        P = lambda lo=0.0, hi=0.05: r.uniform(lo, hi)
        if kind == "keys":
            for _ in range(r.randrange(1, 13)):
                fr.append((self.key_frame(r.choice([None, None, 11, 12, 13, 14, 15, 16, 17, 18, 19, 36, 37, 38, 42, 43, 44, 47, r.randrange(8)])), P()))
        elif kind == "menu":                                          # open a page, then press its soft keys
            fr.append((self.key_frame(r.choice([11, 12, 13, 14, 15, 16, 36, 42])), P()))
            for _ in range(r.randrange(1, 9)):
                fr.append((self.key_frame(r.randrange(8) if r.random() < 0.8 else r.choice([11, 12, 15, 42])), P()))
        elif kind == "src":                                           # fast changes of the source while records arrive
            for _ in range(r.randrange(2, 12)):
                fr.append((frame(0x43, 0x69, bytes([r.choice([0, 1, 0, 1, 2])]) + self.good_spec()), P(0, 0.04)))
        elif kind == "detect":
            fr.append((frame(0x43, 0x74, bytes([0])), P(0, 0.2)))
            for _ in range(r.randrange(1, 8)):
                c = r.random()
                if c < 0.2: fr.append((frame(0x43, 0x74, bytes([r.choice([1, 1, 2, 3, 4, 0])])), P(0, 0.25)))
                elif c < 0.4: fr.append((self.key_frame(r.choice([13, 14, 15, 17, 18, 19, 37, 38, 43, 44, 47, 40, 41])), P(0, 0.25)))
                elif c < 0.6: fr.append((frame(0x43, 0x70, self.config()), P(0, 0.3)))
                elif c < 0.8: fr.append((frame(0x43, 0x75, self.history()), P(0, 0.3)))
                else: fr.append((frame(0x43, 0x69, bytes([r.choice([0, 1])]) + self.good_spec()), P(0, 0.5)))
            fr.append((frame(0x43, 0x74, bytes([1])), P(0.3, 1.2)))
        elif kind == "search":
            typ = r.randrange(7)
            fr.append((frame(0x43, 0x75, bytes([4, 0, typ, r.randrange(2)]) + struct.pack("<I", self.good_thr(typ)) + bytes([r.randrange(2)])), P(0, 0.2)))
            for _ in range(r.randrange(1, 8)):
                c = r.random()
                if c < 0.3: fr.append((frame(0x43, 0x75, bytes([4, 1]) + struct.pack("<H", r.choice([0, 1, 16, 64, 512]))), P(0, 0.2)))
                elif c < 0.5: fr.append((frame(0x43, 0x75, bytes([4, 3, r.randrange(2)])), P(0, 0.1)))
                elif c < 0.6: fr.append((frame(0x43, 0x75, bytes([4, 2]) + struct.pack("<HH", r.choice([0, 1, 100]), r.choice([1, 50, 200]))), P()))
                elif c < 0.7: fr.append((frame(0x43, 0x75, bytes([4, 4])), P()))
                elif c < 0.85: fr.append((frame(0x43, 0x75, self.history()), P()))
                else: fr.append((self.key_frame(r.choice([15, 15, 15, 12, 43, 44, 37, 38, 0, 1, 2, 3, 4, 5, 6, 19])), P()))
        elif kind == "live":
            typ = r.randrange(7)
            fr.append((frame(0x43, 0x75, bytes([6, r.choice([0, 1, 2, 2, 1]), typ, r.randrange(2)]) + struct.pack("<I", self.good_thr(typ)) + bytes([r.choice([0, 1, 4, 64])])), P(0, 0.3)))
            for _ in range(r.randrange(1, 8)):
                c = r.random()
                if c < 0.3: fr.append((frame(0x43, 0x75, bytes([7, r.choice([0, 1, 2, 3])]) + struct.pack("<H", r.randrange(1, 34)) + (b"\0" + struct.pack("<HH", 0, r.choice([1, 64, 4064])) if r.random() < 0.5 else b"")), P(0, 0.3)))
                elif c < 0.5: fr.append((self.key_frame(r.choice([19, 18, 15, 15, 15, 0, 1, 2, 3, 4, 5, 6, 17, 47])), P(0, 0.25)))
                elif c < 0.7: fr.append((frame(0x43, 0x70, self.config()), P(0, 0.25)))
                elif c < 0.8: fr.append((frame(0x43, 0x74, bytes([0])), P(0, 0.25)))
                else: fr.append((frame(0x43, 0x75, self.history()), P(0, 0.3)))
        elif kind == "log":
            for _ in range(r.randrange(1, 7)):
                op = r.choice([1, 1, 4, 4, 4, 0, 2, 3])
                if op == 4:
                    fr.append((frame(0x43, 0x76, bytes([4, r.randrange(2)]) + struct.pack("<IH", r.choice([0, 0, 100, 1000, 4000, 4096, 5000, r.randrange(20000)]), r.choice([1, 100, 2000]))), P(0, 0.2)))
                else:
                    fr.append((frame(0x43, 0x76, bytes([op])), P(0, 0.5)))
            fr.append((frame(0x43, 0x76, bytes([0])), P(0.1, 0.8)))
        elif kind == "cursor":
            for _ in range(r.randrange(1, 6)):
                fr.append((frame(0x43, 0x77, self.cursorcmd()), P()))
            fr.append((frame(0x43, 0x77, bytes([2])), P()))
        elif kind == "config":
            for _ in range(r.randrange(1, 5)):
                fr.append((frame(0x43, 0x70, self.config()), P(0, 0.2)))
        elif kind == "autoset":
            fr.append((self.key_frame(17), P(0, 0.5)))
            for _ in range(r.randrange(0, 5)):
                fr.append((r.choice([frame(0x43, 0x70, self.config()), self.key_frame(r.choice([19, 18, 15, 17, 0, 1, 2, 3, 4, 5, 6, 7, 43, 44])), frame(0x43, 0x74, bytes([0])),
                                     frame(0x43, 0x69, bytes([r.choice([0, 1])]) + self.good_spec())]), P(0, 0.5)))
            fr.append((frame(0x43, 0x71), P(0.2, 1.0)))
        elif kind == "hist":
            for _ in range(r.randrange(1, 8)):
                fr.append((frame(0x43, 0x75, self.history()) if r.random() < 0.7 else self.key_frame(r.choice([37, 38, 43, 44, 8, 9, 19, 18, 15])), P()))
        elif kind == "sleep":                                         # standby: sleep after 1 s of silence (STATUS does not count as activity), the log goes on
            fr.append((frame(0x43, 0x70, struct.pack("<BBhHBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 1)), P(0, 0.1)))
            fr.append((frame(0x43, 0x76, bytes([1])), P(0, 0.1)))
            for _ in range(r.randrange(5, 9)):
                fr.append((frame(0x43, 0x71), 0.25))
            fr.append((self.key_frame(r.randrange(49)), P(0, 0.2)))
            fr.append((frame(0x43, 0x70, struct.pack("<BBhHBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 3600)), P(0, 0.1)))
        elif kind == "noise":
            for _ in range(r.randrange(1, 40)):
                f = self.known_frame() if r.random() < 0.85 else self.odd_frame()
                fr.append((f, P(0, 0.01)))
        elif kind == "ref":                                           # references: store (live, history, shown), show / hide, transfers, pages and keys, a source change
            fr.append((frame(0x43, 0x78, bytes([1, r.randrange(4)]) + struct.pack("<H", r.choice([0, 0xFFFF, 1, 5, 100, 512]))), P(0, 0.1)))
            for _ in range(r.randrange(1, 9)):
                c = r.random()
                if c < 0.2: fr.append((frame(0x43, 0x78, self.refcmd()), P(0, 0.1)))
                elif c < 0.35: fr.append((frame(0x43, 0x78, bytes([r.choice([2, 3, 3, 4]), r.randrange(4)])), P(0, 0.1)))
                elif c < 0.5:                                         # a transfer: begin, chunks, commit
                    s_, tb_ = r.randrange(4), r.choice([9, 14, 14, 16, 22, 31])
                    fr.append((frame(0x43, 0x78, bytes([6, s_, 1, tb_, 0]) + struct.pack("<HH", 0, 0)), P()))
                    for ch in (0, 1):
                        for off in range(0, NSAMP, 2000):
                            n_ = min(2000, NSAMP - off)
                            last = ch == 1 and off + 2000 >= NSAMP
                            fr.append((frame(0x43, 0x78, bytes([6, s_, 2 if last else 0, tb_, ch]) + struct.pack("<HH", off, n_) + self.rb(n_)), P()))
                elif c < 0.6: fr.append((frame(0x43, 0x78, bytes([5, r.randrange(4), r.randrange(2)]) + struct.pack("<HH", r.choice([0, 100]), r.choice([1, 2032, 4064]))), P()))
                elif c < 0.75: fr.append((self.key_frame(r.choice([11, 11, 0, 1, 2, 3, 4, 5, 6, 12, 15, 19, 37, 38, 43, 44])), P()))
                elif c < 0.85: fr.append((frame(0x43, 0x69, bytes([r.choice([0, 1])]) + self.good_spec()), P(0, 0.1)))
                else: fr.append((frame(0x43, 0x70, self.config()), P(0, 0.2)))
            fr.append((frame(0x43, 0x78, bytes([0])), P()))
        elif kind == "mask":                                          # mask test against a reference with all actions, source changes and runs in between
            fr.append((frame(0x43, 0x78, bytes([1, r.randrange(2)]) + struct.pack("<H", r.choice([0, 0xFFFF, 1, 50]))), P(0, 0.1)))
            fr.append((frame(0x43, 0x79, bytes([0, r.randrange(2), r.choice([1, 2, 3]), r.choice([0, 2, 4, 20, 127]), *struct.pack("<H", r.choice([0, 4, 30, 200])),
                                              r.choice([0, 1, 2, 2]), r.choice([0, 1, 4, 64]), r.choice([0, 1, 4, 32, 255])])), P(0, 0.2)))
            for _ in range(r.randrange(2, 10)):
                c = r.random()
                if c < 0.3: fr.append((frame(0x43, 0x69, bytes([r.choice([0, 1])]) + self.good_spec()), P(0, 0.25)))
                elif c < 0.45: fr.append((frame(0x43, 0x79, self.maskcmd()), P(0, 0.2)))
                elif c < 0.55: fr.append((frame(0x43, 0x79, bytes([3, r.randrange(2)])), P(0, 0.2)))
                elif c < 0.7: fr.append((self.key_frame(r.choice([19, 19, 11, 11, 0, 1, 2, 3, 4, 5, 6, 12, 15, 37, 38, 43, 44])), P(0, 0.25)))
                elif c < 0.8: fr.append((frame(0x43, 0x70, self.config()), P(0, 0.3)))
                elif c < 0.9: fr.append((frame(0x43, 0x79, bytes([4]) + struct.pack("<IH", r.choice([0, 0, 100, 1000, r.randrange(20000)]), r.choice([1, 100, 2000]))), P(0, 0.1)))
                else: fr.append((frame(0x43, 0x78, self.refcmd()), P(0, 0.1)))
            fr.append((frame(0x43, 0x79, bytes([3])), P(0.1, 0.5)))
            if r.random() < 0.4: fr.append((frame(0x43, 0x79, bytes([1])), P()))
        elif kind == "math":                                          # the Math / Filter / Spectrum / Trend pages with their soft keys, math and filters through CONFIG, a source change
            fr.append((self.key_frame(23), P(0, 0.1)))
            for _ in range(r.randrange(2, 14)):
                c = r.random()
                if c < 0.35: fr.append((self.key_frame(r.choice([0, 1, 2, 3, 4, 5, 6, 0, 1, 2, 3])), P(0, 0.1)))
                elif c < 0.5: fr.append((self.key_frame(r.choice([23, 23, 23, 10, 12, 15, 19])), P(0, 0.1)))
                elif c < 0.7: fr.append((frame(0x43, 0x70, struct.pack("<BBhHBBIBBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 0xFFFFFFFF, 0xFF, 0xFF, 0xFF, 0xFFFFFFFF) + self.cfg_tail()), P(0, 0.2)))
                elif c < 0.8: fr.append((frame(0x43, 0x69, bytes([r.choice([0, 1])]) + self.good_spec()), P(0, 0.2)))
                elif c < 0.9: fr.append((frame(0x43, 0x77, bytes([r.choice([2, 4, 4, 3])]) + bytes([2, r.randrange(3), r.randrange(14)])[:r.choice([3, 3, 1])]), P()))
                else: fr.append((frame(0x43, 0x74, bytes([r.choice([0, 1, 2])])), P(0, 0.3)))     # DETECT, also on M
            fr.append((frame(0x43, 0x77, bytes([4])), P()))
        elif kind == "dsp":                                           # spectrum peaks and raw bins while the view, the window and the source change
            for _ in range(r.randrange(2, 12)):
                c = r.random()
                if c < 0.4: fr.append((frame(0x43, 0x7a, self.speccmd()), P(0, 0.1)))
                elif c < 0.6: fr.append((frame(0x43, 0x7a, bytes([0, r.randrange(3), r.randrange(2)])), P(0, 0.1)))
                elif c < 0.75: fr.append((frame(0x43, 0x70, struct.pack("<BBhHBBIBBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 0xFFFFFFFF, 0xFF, 0xFF, 0xFF, 0xFFFFFFFF) + self.cfg_tail()), P(0, 0.2)))
                elif c < 0.9: fr.append((frame(0x43, 0x69, bytes([r.choice([0, 1])]) + self.good_spec()), P(0, 0.2)))
                else: fr.append((self.key_frame(r.choice([23, 23, 0, 1, 2, 3, 4, 17, 19])), P(0, 0.1)))
            fr.append((frame(0x43, 0x7a, bytes([0, r.randrange(3), 0xFF])), P(0, 0.2)))
        elif kind == "trend":                                         # trend selections and reads while the values come in
            for _ in range(r.randrange(2, 12)):
                c = r.random()
                if c < 0.4: fr.append((frame(0x43, 0x7b, self.trendcmd()), P(0, 0.2)))
                elif c < 0.55: fr.append((frame(0x43, 0x7b, bytes([2, r.randrange(3), r.randrange(14)])), P(0, 0.3)))
                elif c < 0.7: fr.append((frame(0x43, 0x7b, bytes([1]) + struct.pack("<HH", r.choice([0, 0, 10, 100]), r.choice([1, 50, 200]))), P(0, 0.3)))
                elif c < 0.8: fr.append((frame(0x43, 0x70, struct.pack("<BBhHBBIBBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 0xFFFFFFFF, 0xFF, 0xFF, 0xFF, 0xFFFFFFFF) + self.cfg_tail()), P(0, 0.2)))
                elif c < 0.9: fr.append((frame(0x43, 0x69, bytes([r.choice([0, 1])]) + self.good_spec()), P(0, 0.3)))
                else: fr.append((self.key_frame(r.choice([23, 23, 23, 23, 0, 1, 2, 3, 4, 5])), P(0, 0.2)))
            fr.append((frame(0x43, 0x7b, bytes([0])), P(0.1, 0.5)))
        elif kind == "force":                                         # all keys, a few times each
            ks = list(range(49))
            r.shuffle(ks)
            for k in ks[:r.randrange(10, 49)]:
                fr.append((self.key_frame(k), P(0, 0.02)))
        return kind, fr


def log_check(path):
    """a clean quit leaves the log with complete rows only: every line has nine fields and the file ends with a newline"""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return
    if not data:
        return
    if not data.endswith(b"\n"):
        raise Finding(f"{path}: the log does not end with a newline after a clean quit: ...{data[-60:]!r}")
    for ln in data.split(b"\n")[:-1]:
        if ln.startswith(b"t_ms"):
            continue
        if ln.count(b",") != 8 or not ln.replace(b",", b"").replace(b"-", b"").isdigit():
            raise Finding(f"{path}: damaged log row {ln[:80]!r}")


def sabotage(rng, dev, state):
    """take the file system away from the log and settings: directory gone, a directory in place of the file, no permission, a partial file"""
    d = dev.data_dir
    c = rng.randrange(11)
    log = d / "measure.csv"
    old = d / "measure.1.csv"
    try:
        if c == 0:
            shutil.rmtree(d, ignore_errors=True)
        elif c == 1:
            d.mkdir(exist_ok=True)
        elif c == 2:
            for f in (log, old):
                if f.is_file():
                    f.unlink()
            log.mkdir(exist_ok=True)
        elif c == 3:
            if log.is_dir():
                log.rmdir()
        elif c == 4:
            if log.is_file():
                log.chmod(0o000)
        elif c == 5:
            if log.is_file():
                log.chmod(0o644)
                with open(log, "r+b") as f:
                    f.truncate(rng.randrange(0, 300))                  # cut in the middle of a row
        elif c == 6:
            (d / "settings.cfg").unlink(missing_ok=True)
            if rng.random() < 0.5:
                (d / "settings.cfg").write_bytes(rng.randbytes(rng.choice([0, 1, 100, 600, 3000])))
        elif c == 7:                                                    # the reference directory: a file in its place / removed
            shutil.rmtree(d / "ref", ignore_errors=True)
            if rng.random() < 0.5:
                (d / "ref").write_bytes(b"x")
        elif c == 8:                                                    # damaged reference files (read at the next start), a temp file left behind
            (d / "ref").mkdir(exist_ok=True)
            for k in range(1, 5):
                f = d / "ref" / f"r{k}.ref"
                if rng.random() < 0.5:
                    f.write_bytes(rng.randbytes(rng.choice([0, 5, 32, 4000, 8160, 8192])))
            (d / "ref" / "r1.tmp").write_bytes(b"left over")
        elif c == 9:                                                    # no permission on the reference files; mask.csv a directory
            for f in (d / "ref").glob("*"):
                f.chmod(0o000)
            (d / "mask.csv").unlink(missing_ok=True)
            (d / "mask.csv").mkdir(exist_ok=True)
        else:
            if (d / "mask.csv").is_dir():
                (d / "mask.csv").rmdir()
            if (d / "mask.csv").is_file():
                with open(d / "mask.csv", "r+b") as f:
                    f.truncate(rng.randrange(0, 100))
            for f in (d / "ref").glob("*"):
                f.chmod(0o644)
    except OSError:
        pass
    state["fs_dirty"] = True


def run_mix(binary, workdir, seconds, seed, small=True, fsize=None, log=print, quiet=False, max_latency=12.0):
    """interaction run: steps of Mix with pauses, a sanity check every few steps, quit and restart in between. Returns statistics."""
    rng = random.Random(seed)
    g = Mix(rng)
    dev = Dev(binary, workdir, data_sub="data", small=small, fsize=fsize)
    st = {"steps": 0, "frames": 0, "restarts": 0, "quits": 0, "fs": 0, "max_latency_s": 0.0}
    state = {"fs_dirty": False}
    t_end = time.time() + seconds
    dev.start()
    last_frames = b""

    def spin(sec):
        t0 = time.time()
        while time.time() - t0 < sec:
            dev.pump(0.01)

    def check_echo():
        token = rng.randbytes(16)
        t0 = time.time()
        dev.echo_check(token, timeout=max_latency + 8)
        lat = time.time() - t0
        st["max_latency_s"] = max(st["max_latency_s"], lat)
        if lat > max_latency:
            raise Finding(f"the main loop answered only after {lat:.1f} s (the watchdog bites after 30 s): the last frames\n{last_frames[-300:].hex()}")

    try:
        while time.time() < t_end:
            if not dev.check_alive():
                dev.restart()
                st["restarts"] += 1
            kind, fr = g.step()
            st["steps"] += 1
            try:
                if kind == "quit":
                    if rng.random() < 0.5:                               # sometimes while the log is busy
                        dev.queue(frame(0x43, 0x76, bytes([1])))
                        spin(rng.uniform(0, 0.3))
                    dev.queue(FLUSH + frame(0x43, 0x7E))                   # the zero bytes end a half frame that an earlier odd frame left, it would swallow the quit
                    t0 = time.time()
                    while dev.proc.poll() is None and time.time() - t0 < 15:
                        try:
                            dev.pump(0.02)
                        except Gone:
                            break
                    if dev.proc.poll() is None:
                        raise Finding("no clean end 15 s after the quit frame (hang while leaving: settings or log write)")
                    if dev.proc.poll() != 0:
                        dev.check_alive()
                        raise Finding(f"exit code {dev.proc.poll()} after the quit frame")
                    st["quits"] += 1
                    if not state["fs_dirty"] and not fsize:
                        log_check(dev.data_dir / "measure.csv")
                        log_check(dev.data_dir / "measure.1.csv")
                    state["fs_dirty"] = False
                    dev.restart()
                    st["restarts"] += 1
                    continue
                if kind == "fs":
                    sabotage(rng, dev, state)
                    st["fs"] += 1
                    spin(rng.uniform(0.05, 0.5))
                    continue
                for f, pause in fr:
                    last_frames = (last_frames + f)[-2000:]
                    dev.queue(f)
                    st["frames"] += 1
                    spin(pause)
            except Gone:
                st["restarts"] += 1
                dev.restart()
                continue
            if st["steps"] % 6 == 0:
                try:
                    check_echo()
                    if st["steps"] % 18 == 0:
                        sanity(dev)
                        if rng.random() < 0.3:
                            reset_state(dev, g)
                except Gone:
                    st["restarts"] += 1
                    dev.restart()
            if not quiet and st["steps"] % 100 == 0:
                log(f"  mix: {st['steps']} steps, {st['frames']} frames, {st['quits']} quits, {st['fs']} fs, latency max {st['max_latency_s']:.2f} s")
        if dev.check_alive():
            try:
                check_echo()
                sanity(dev)
            except Gone:
                dev.restart()
    except Finding:
        (Path(workdir) / "last_mix.bin").write_bytes(last_frames)
        try:
            dev.proc.wait(3)
        except subprocess.TimeoutExpired:
            dev.proc.kill()
        dev.check_alive()
        raise
    rc = dev.close()
    err = (Path(workdir) / "otd_stderr.txt").read_bytes()
    for m in SAN_MARKERS:
        if m in err:
            raise Finding("sanitizer report at exit:\n" + err[-4000:].decode("latin-1"))
    if rc not in (0, None):
        raise Finding(f"otd_host_asan exit code {rc}")
    return st


# recognition (detect.c)
def corpus():
    """real records of the test corpus (tools/tests/data/*.npz): [(period_ns, ch1, ch2)]"""
    import numpy as np
    out = []
    for f in sorted((ROOT / "tools" / "tests" / "data").glob("*.npz")):
        z = np.load(f)
        for k in range(z["ch1"].shape[0]):
            out.append((int(z["period_ns"]), z["ch1"][k].astype(np.int8), z["ch2"][k].astype(np.int8)))
    return out


def mutate(r, a):
    """damage a real record: noise, flipped samples, shifts, scaling, inversion, cut-outs, saturation"""
    import numpy as np
    a = a.astype(int)
    for _ in range(int(r.integers(1, 4))):
        m = int(r.integers(0, 8))
        if m == 0:
            a = a + r.integers(-int(r.integers(1, 30)), int(r.integers(2, 30)), a.size)
        elif m == 1:
            idx = r.integers(0, a.size, int(r.integers(1, 400)))
            a[idx] = r.integers(-128, 128, idx.size)
        elif m == 2:
            a = np.roll(a, int(r.integers(-2000, 2000)))
        elif m == 3:
            a = (a * r.uniform(0.1, 3)).astype(int)
        elif m == 4:
            a = -a
        elif m == 5:
            s0 = int(r.integers(0, a.size - 10))
            a[s0:s0 + int(r.integers(1, 2000))] = int(r.integers(-128, 128))
        elif m == 6:
            a = np.clip(a * 4, -128, 127)
        else:
            a = a[::int(r.integers(1, 4))].repeat(4)[:a.size] if r.random() < 0.5 else np.sort(a) if r.random() < 0.2 else a[::-1]
        a = np.clip(a, -128, 127)
        if a.size < 4064:
            a = np.pad(a, (0, 4064 - a.size))
    return np.clip(a[:4064], -128, 127).astype(np.int8)


def detect_records(count, seed):
    import numpy as np
    r = np.random.default_rng(seed)
    real = corpus()
    out = bytearray()
    for i in range(count):
        if real and i % 2:                                                # every second record: a damaged real one (decoders get far enough to be tested)
            period, a0, b0 = real[int(r.integers(0, len(real)))]
            a, b = (mutate(r, a0) if r.random() < 0.9 else a0), (mutate(r, b0) if r.random() < 0.6 else b0)
            if r.random() < 0.15:
                period = int(r.choice([period * 2, max(period // 2, 1), 10, 400, 200000000, 1000000000, 1000000001, 0]))
            out += struct.pack("<IB", period, int(r.random() < 0.9)) + a.tobytes() + b.tobytes()
            continue
        kind = (i // 2) % 12 if real else i % 12
        n = 4064
        t = np.arange(n)
        if kind == 0:
            a, b = r.integers(-128, 128, n), r.integers(-128, 128, n)
        elif kind == 1:                                                   # random walk
            a, b = np.cumsum(r.integers(-6, 7, n)) % 255 - 127, np.cumsum(r.integers(-3, 4, n)) % 255 - 127
        elif kind == 2:                                                   # square with noise
            per = r.uniform(2, 900)
            a = np.where((t / per) % 1 < r.uniform(0.05, 0.95), r.integers(20, 120), -r.integers(20, 120)) + r.integers(-4, 5, n)
            b = np.where((t / (per * 2.3)) % 1 < 0.5, 50, -50)
        elif kind == 3:                                                   # sine
            a = 100 * np.sin(2 * np.pi * t / r.uniform(2, 2000)) + r.normal(0, r.uniform(0, 20), n)
            b = 60 * np.sin(2 * np.pi * t / r.uniform(2, 500) + 1)
        elif kind == 4:                                                   # saturated levels
            a = np.where(r.random(n) < 0.5, -128, 127)
            b = np.full(n, r.choice([-128, 127, 0]))
        elif kind == 5:                                                   # bit patterns at a random bit time (UART / CAN / SPI like)
            bt = int(r.integers(2, 80))
            bits = r.integers(0, 2, n // bt + 2)
            a = np.repeat(np.where(bits, 40, -40), bt)[:n]
            b = np.repeat(np.where(r.integers(0, 2, n // (bt * 3) + 2), 40, -40), bt * 3)[:n]
        elif kind == 6:                                                   # impulses
            a = np.zeros(n)
            a[r.integers(0, n, int(r.integers(1, 200)))] = r.choice([-128, 127])
            b = np.zeros(n)
        elif kind == 7:                                                   # sawtooth / ramp
            a = ((t * r.uniform(0.1, 20)) % 256) - 128
            b = -a
        elif kind == 8:                                                   # alternating samples: the maximal number of edges
            a = np.where(t % 2, 100, -100)
            b = np.where((t // 2) % 2, 100, -100)
        elif kind == 9:                                                   # I2C like: two bit streams, slow clock
            bt = int(r.integers(4, 40))
            sda = np.repeat(np.where(r.integers(0, 2, n // bt + 2), 40, -40), bt)[:n]
            scl = np.where((t // max(bt // 2, 1)) % 2, 40, -40)
            a, b = sda, scl
        elif kind == 10:                                                  # constants
            a = np.full(n, int(r.integers(-128, 128)))
            b = np.full(n, int(r.integers(-128, 128)))
        else:                                                             # short bursts of a square wave
            a = np.zeros(n)
            s0 = int(r.integers(0, n - 100))
            a[s0:s0 + 100] = np.where((t[:100] // int(r.integers(1, 10))) % 2, 80, -80)
            b = a[::-1].copy()
        a = np.clip(np.rint(a), -128, 127).astype(np.int8)
        b = np.clip(np.rint(b), -128, 127).astype(np.int8)
        period = int(r.choice([0, 1, 10, 20, 40, 100, 400, 1000, 4000, 40000, 400000, 4000000, 40000000, 4000000000, 0xFFFFFFFF, int(r.integers(10, 10000000))]))
        out += struct.pack("<IB", period, int(r.random() < 0.8)) + a.tobytes() + b.tobytes()
    return bytes(out)


def run_detect(binary, workdir, count, seed, timeout=600):
    path = Path(workdir) / "records.bin"
    path.write_bytes(detect_records(count, seed))
    env = {"ASAN_OPTIONS": "exitcode=77:detect_leaks=0", "UBSAN_OPTIONS": "exitcode=78:print_stacktrace=1"}
    p = subprocess.run([str(binary), str(path)], capture_output=True, text=True, timeout=timeout, env=env)
    if p.returncode != 0 or any(m.decode() in p.stderr for m in SAN_MARKERS):
        raise Finding(f"detect.c in the sanitizer build, exit {p.returncode}:\n{p.stderr[-4000:]}")
    return {"records": int(p.stdout.split()[0])}


def build():
    r = subprocess.run(["make", "-C", str(OTD_DIR), "host-asan"], capture_output=True, text=True)
    if r.returncode != 0:
        raise Finding("make host-asan failed:\n" + r.stdout[-2000:] + r.stderr[-2000:])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seconds", type=float, default=120, help="run time of the link fuzzing (default 120)")
    ap.add_argument("--frames", type=int, default=100000, help="at least this many frames (the run continues past --seconds up to 10 minutes more)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--workdir", default=str(ROOT / "fuzz_work"))
    ap.add_argument("--detect-records", type=int, default=600, help="records for detect.c (0 = skip)")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--mode", choices=["link", "mix", "both"], default="link",
                    help="link: random frames (default); mix: interaction scenarios with pauses (DETECT, search, software trigger, log, sleep, quit / restart, "
                         "file system sabotage); both: first link, then mix, both for --seconds")
    ap.add_argument("--small", action="store_true", help="mix: shortest intervals of log / settings (20 ms, 256 byte log limit, 10 ms): the file paths run all the time")
    ap.add_argument("--fsize", type=int, default=0, help="mix: file size limit of the device process in bytes (disk full: writes fail with EFBIG)")
    a = ap.parse_args(argv)
    seed = a.seed if a.seed is not None else int(time.time())
    wd = Path(a.workdir)
    wd.mkdir(parents=True, exist_ok=True)
    (wd / "otd_stderr.txt").write_bytes(b"")
    print(f"seed {seed}, work directory {wd}")
    try:
        if not a.no_build:
            build()
        t0 = time.time()
        if a.detect_records:
            d = run_detect(OTD_DIR / "fuzz_detect_asan", wd, a.detect_records, seed)
            print(f"detect.c: {d['records']} records clean ({time.time() - t0:.0f} s)")
        if a.mode in ("link", "both"):
            st = run_link(OTD_DIR / "otd_host_asan", wd, a.seconds, a.frames, seed)
            print(f"link: {st['frames']} frames in {st['blocks']} blocks, {st['bytes'] // 1024} KiB, {st['replies']} replies, {st['restarts']} restarts: clean")
        if a.mode in ("mix", "both"):
            mst = run_mix(OTD_DIR / "otd_host_asan", wd, a.seconds, seed, small=a.small, fsize=a.fsize or None)
            print(f"mix: {mst['steps']} steps, {mst['frames']} frames, {mst['quits']} quits, {mst['fs']} file system sabotages, {mst['restarts']} restarts, "
                  f"longest answer {mst['max_latency_s']:.2f} s: clean")
    except Finding as e:
        print(f"FINDING (seed {seed}): {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
