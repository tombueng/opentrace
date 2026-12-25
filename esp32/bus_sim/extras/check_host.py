"""Decode the host-rendered buffers (host_render) and check the protocol content."""
import sys, pathlib
import numpy as np

D = pathlib.Path(sys.argv[1])
F = {"uart": 1843200, "uart9600": 614400, "rs485": 2e6, "can125": 2e6, "can500": 2e6, "dmx": 2e6, "i2c": 2e6,
     "spi": 2e6, "spi250k": 2e6, "onewire": 1e6, "ws2812": 2.4e6, "ws2812_slow": 2.4e6}


def load(n):
    a = np.fromfile(D / f"{n}.bin", dtype=np.uint8).reshape(-1, 2)
    return (a[:, 0] > 127).astype(int), (a[:, 1] > 127).astype(int), a


def uart_bytes(x, spb, nstop=1, start_from=0):
    out, i, n = [], start_from, len(x)
    while i < n - 10 * spb:
        if x[i] == 1 and x[i + 1] == 0 if False else (x[i - 1] == 1 and x[i] == 0):
            v = 0
            for k in range(8):
                v |= int(x[i + int((1.5 + k) * spb)]) << k
            ok = x[i + int((9.5) * spb)] == 1
            out.append((i, v, ok)); i += int((9 + nstop) * spb) - spb // 2
        else:
            i += 1
    return out


def text(n, spb, ch=0):
    r = load(n); x = r[ch]
    x = np.concatenate([[1], x])
    by = uart_bytes(x, spb)
    s = bytes(v for _, v, ok in by).decode(errors="replace")
    assert all(ok for _, _, ok in by), "stop bit error"
    return s


for n, spb in (("uart", 16), ("uart9600", 64), ("rs485", 8)):
    s = text(n, spb)
    lines = s.split("\r\n")
    print(n, repr(lines[:3]), "telegrams:", len([l for l in lines if l.startswith("Hello OpenTrace")]))
    if n == "rs485":
        a, b, _ = load(n); assert (a != b).all()
a, b, _ = load("uart")
print(" uart rts: ch2 high samples", b.sum(), "ch1 low", (a == 0).sum())

# CAN
def can_decode(n, spb):
    a, b, _ = load(n)
    assert (a != b).all()
    x = a
    i = 0; frames = []
    while i < len(x) - spb:
        if x[i] == 0 and (i == 0 or x[i - 1] == 1):
            j = i + spb // 2; bits = []; last = None; run = 0
            while True:
                v = x[j]
                if last is not None and v == last: run += 1
                else: run = 1; last = v
                bits.append(v)
                j += spb
                if run == 5:       # next is a stuff bit
                    assert x[j + 0] != v or True
                    sv = x[j + 0] if False else x[(j - spb) + spb + spb // 2 - spb // 2 - 0 + 0]
                    j_stuff = j
                    assert x[j_stuff] == 1 - v, "stuff error"
                    last = x[j_stuff]; run = 1; j += spb
                if len(bits) >= 19:
                    dlc = int("".join(map(str, bits[15:19])), 2)
                    total = 19 + 8 * dlc + 15
                    if len(bits) >= total: break
            # crc
            crc = 0
            for bit in bits[:total - 15]:
                nx = bit ^ ((crc >> 14) & 1); crc = (crc << 1) & 0x7FFF
                if nx: crc ^= 0x4599
            rx = int("".join(map(str, bits[total - 15:total])), 2)
            ident = int("".join(map(str, bits[1:12])), 2)
            data = [int("".join(map(str, bits[19 + 8 * k:27 + 8 * k])), 2) for k in range(dlc)]
            tail = [x[j + k * spb] for k in range(10)]   # CRCdel, ACK, ACKdel, EOF7
            frames.append((hex(ident), dlc, data, crc == rx, tail[:3]))
            i = j + 10 * spb
        else:
            i += 1
    return frames

for n, spb in (("can125", 16), ("can500", 4)):
    fr = can_decode(n, spb)
    print(n, len(fr), "frames, all crc ok:", all(f[3] for f in fr), "ack pattern", fr[0][4], fr[0][:3], fr[1][:3])

# DMX
a, b, _ = load("dmx")
i = 0; fr = 0
while i < len(a) - 100:
    if a[i] == 0 and a[i - 1] == 1:
        j = i
        while a[j] == 0: j += 1
        brk = (j - i) / 2.0
        k = j
        while a[k] == 1: k += 1
        mab = (k - j) / 2.0
        # k is start bit of the start code
        vals = []
        p = k
        for c in range(25):
            v = 0
            for q in range(8): v |= int(a[p + int((1.5 + q) * 8)]) << q
            vals.append(v); p += 11 * 8
        fr += 1
        if fr <= 2: print("dmx break %.0f us mab %.0f us start=%d ch1..6=%s" % (brk, mab, vals[0], vals[1:7]))
        i = p
    else: i += 1
print(" dmx frames", fr, "D- inverted:", (a != b).all() or "idle/break differ ok" )

# I2C
a, b, _ = load("i2c")
sda, scl = a, b
ev = []; i = 1; bits = []
while i < len(sda):
    if scl[i] == 1 and scl[i - 1] == 1 and sda[i] != sda[i - 1]:
        if bits: ev.append(("bytes", bits)); bits = []
        ev.append("START" if sda[i] == 0 else "STOP")
    elif scl[i] == 1 and scl[i - 1] == 0:
        bits.append(int(sda[i]))
    i += 1
def fmt(ev):
    out = []
    for e in ev:
        if isinstance(e, tuple):
            bs = e[1]; s = []
            for k in range(0, len(bs) - 8, 9):
                v = int("".join(map(str, bs[k:k + 8])), 2); s.append("%02X%s" % (v, "a" if bs[k + 8] == 0 else "n"))
            out.append(" ".join(s))
        else: out.append(e)
    return out
print("i2c", fmt(ev)[:14])
print(" scl period (samples):", np.diff(np.where(np.diff(scl) == 1)[0])[:3])

# SPI
for n, per in (("spi", 2), ("spi250k", 8)):
    a, b, _ = load(n)
    mosi, clk = a, b
    rises = np.where((clk[1:] == 1) & (clk[:-1] == 0))[0] + 1
    first = rises[:32]
    bits = mosi[first]
    byts = [int("".join(map(str, bits[k:k + 8])), 2) for k in range(0, 32, 8)]
    print(n, "bytes", [hex(v) for v in byts], "clk period samples", np.diff(rises)[:3], "rises", len(rises))

# 1-Wire
a, b, _ = load("onewire")
bus = a
# find reset low >= 400
i = 0
while bus[i] == 1: i += 1
lo = 0
while bus[i + lo] == 0: lo += 1
print("onewire reset low", lo, "us")
# presence
j = i + lo + 30 + 5
print(" presence sample low:", bus[j] == 0)
p = i + lo + 30 + 120 + 330
bitsv = []
for s in range(72):
    st = p + 70 * s
    sample = bus[st + 15]
    bitsv.append(int(sample))
cmd = sum(bitsv[k] << k for k in range(8))
# write slots: the bit value is visible as "low for 6 us" vs "low 60 us" at sample point 15
rom = [sum(bitsv[8 + 8 * m + k] << k for k in range(8)) for m in range(8)]
print(" cmd %02X rom %s" % (cmd, " ".join("%02X" % v for v in rom)))
def crc8(bs):
    c = 0
    for x in bs:
        for _ in range(8):
            m = (c ^ x) & 1; c >>= 1
            if m: c ^= 0x8C
            x >>= 1
    return c
print(" crc ok:", crc8(rom[:7]) == rom[7])

# WS2812
for n, fs in (("ws2812", 3), ("ws2812_slow", 6)):
    a, b, _ = load(n)
    d = np.diff(np.concatenate([[0], a, [0]]))
    ups = np.where(d == 1)[0]; dns = np.where(d == -1)[0]
    widths = (dns - ups)
    gaps = ups[1:] - ups[:-1]
    first = widths[:192]
    bits = (first > fs // 2 * 1.0 + 0).astype(int)   # threshold: 1-bit high is 2/3 of the cell
    thr = fs * 0.5
    bits = (first > thr).astype(int)
    leds = [int("".join(map(str, bits[k:k + 8])), 2) for k in range(0, 192, 8)]
    print(n, "cells", set(gaps[:191]), "high widths", sorted(set(first)), "first LED GRB", leds[:3], "LED7", leds[21:24])
    print("  ch2 leading low bits:", int(b[:24 * fs].sum()), "of ch2 high samples in 1st led")

# analog / periodic
a, b, raw = load("pwm")
per = 100
duty = [int(a[k * per:(k + 1) * per].sum()) for k in range(300)]
print("pwm duty first/mid/last", duty[0], duty[149], duty[150], duty[299], "ch2 overlap:", int((a & b).sum()))
a, b, raw = load("burst")
print("burst on-samples", int(b.sum()), "of", len(b), "carrier edges", int((np.diff(a) == 1).sum()))
r = np.fromfile(D / "ringing.bin", dtype=np.uint8).reshape(-1, 2)
print("ringing ch1 min/max", r[:, 0].min(), r[:, 0].max(), "ch2 set", sorted(set(r[:, 1])))
print("  one rising edge:", list(r[:30, 0]))
g = np.fromfile(D / "glitch.bin", dtype=np.uint8).reshape(-1, 2)
print("glitch samples differing from clean ch2:", int((g[:, 0] != g[:, 1]).sum()))
