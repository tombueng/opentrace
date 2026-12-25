"""The scope screen as a picture (experimental): link command 0x66 returns the composed screen (UI plus traces of the shown record, no cursors/references/persistence),
800 x 480 RGB565, read in pieces of at most 60000 bytes from a frozen copy, optionally run-length coded.  Fetches, decodes and writes PNG (no PIL)."""
from __future__ import annotations

import struct
import zlib

import numpy as np

W, H = 800, 480
RAW_BYTES = W * H * 2
CHUNK = 60000
FLAG_RLE = 1


class ScreenUnavailable(IOError):
    """the scope has no picture of its screen to give (firmware without 0x66 on the device, or no screen)"""


def rle_decode(data, pixels=W * H):
    """PackBits over 16 bit pixels: c < 128: c + 1 literal pixels follow, c >= 128: (c - 127) copies of the pixel that follows -> uint16 array of `pixels`"""
    out = np.empty(pixels, dtype="<u2")
    n = i = 0
    d = memoryview(bytes(data))
    ln = len(d)
    while i < ln and n < pixels:
        c = d[i]
        i += 1
        if c < 128:
            k = c + 1
            if i + 2 * k > ln or n + k > pixels:
                raise ValueError("screen: bad literal run in the compressed stream")
            out[n:n + k] = np.frombuffer(d[i:i + 2 * k], dtype="<u2")
            i += 2 * k
        else:
            k = c - 127
            if i + 2 > ln or n + k > pixels:
                raise ValueError("screen: bad repeat run in the compressed stream")
            out[n:n + k] = d[i] | (d[i + 1] << 8)
            i += 2
        n += k
    if n != pixels or i != ln:
        raise ValueError(f"screen: compressed stream decodes to {n} of {pixels} pixels ({ln - i} bytes left)")
    return out


def rle_encode(px):
    """reference encoder (the firmware's, for tests and for the simulated picture): uint16 array -> bytes"""
    a = np.asarray(px, dtype="<u2").reshape(-1).tolist()
    out = bytearray()
    lit = []

    def emit_lit():
        if lit:
            out.append(len(lit) - 1)
            for v in lit:
                out.extend(struct.pack("<H", v))
            lit.clear()
    i, n = 0, len(a)
    while i < n:
        v, k = a[i], 1
        while i + k < n and a[i + k] == v and k < 128:
            k += 1
        if k >= 2:
            emit_lit()
            out.append(127 + k)
            out.extend(struct.pack("<H", v))
        else:
            lit.append(v)
            if len(lit) == 128:
                emit_lit()
        i += k
    emit_lit()
    return bytes(out)


def rgb565_to_rgb(px):
    """(480, 800) uint16 -> (480, 800, 3) uint8 with the low bits filled up (white stays white)"""
    p = np.asarray(px, dtype=np.uint32)
    r, g, b = (p >> 11) & 31, (p >> 5) & 63, p & 31
    return np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)], -1).astype(np.uint8)


def png_bytes(rgb):
    """RGB array (h, w, 3) uint8 -> PNG file bytes"""
    rgb = np.ascontiguousarray(rgb, dtype=np.uint8)
    h, w, _ = rgb.shape
    raw = b"".join(b"\0" + rgb[y].tobytes() for y in range(h))

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


class Screen:
    """one picture of the scope's screen: rgb565 (480, 800) uint16, plus how it was fetched"""

    def __init__(self, rgb565, info=None):
        self.rgb565 = np.asarray(rgb565, dtype="<u2").reshape(H, W)
        self.info = dict(info or {})

    @property
    def rgb(self):
        return rgb565_to_rgb(self.rgb565)

    def png(self):
        return png_bytes(self.rgb)

    def save(self, path):
        with open(path, "wb") as f:
            f.write(self.png())
        return path

    def __repr__(self):
        return f"Screen({W}x{H}, {self.info})"


def fetch(request, rle=True, retries=2):
    """Read one picture through request(payload) -> reply payload of link command 0x66; snapshot at offset 0, then pieces of that copy. Reply code 3 (frozen copy gone) restarts."""
    last = None
    for _ in range(retries + 1):
        flags = (FLAG_RLE if rle else 0) | 2            # bit 1: also on the host build take the composed picture (the device does it always)
        data, off, total, n_req = bytearray(), 0, None, 0
        while total is None or off < total:
            r = request(struct.pack("<IHB", off, CHUNK, flags))
            n_req += 1
            if not r:
                raise ScreenUnavailable("the scope gave no answer to the screen command (firmware too old: update otd)")
            if r[0] == 1:
                raise ScreenUnavailable("this firmware cannot give a picture of the screen (an older otd answers only in the simulation: update otd)")
            if r[0] != 0 or len(r) < 5:
                last = f"result {r[0]}"
                break
            total = struct.unpack_from("<I", r, 1)[0]
            if off == 0 and total == 0:
                raise IOError("screen: empty picture")
            if len(r) == 5 and off < total:
                raise IOError("screen: the scope sent no data")
            data += r[5:]
            off += len(r) - 5
        else:
            if len(data) != total:
                raise IOError("screen: length mismatch")
            if rle:
                px = rle_decode(data)
            else:
                if total != RAW_BYTES:
                    raise IOError(f"screen: {total} bytes, expected {RAW_BYTES}")
                px = np.frombuffer(bytes(data), dtype="<u2")
            return Screen(px, {"transfer_bytes": int(total), "requests": n_req, "rle": bool(rle), "raw_bytes": RAW_BYTES})
    raise IOError(f"screen: the frozen copy was lost again and again ({last}); try again")


def render_sim(rec_a=None, rec_b=None, title="simulated screen"):
    """Plain test picture for the simulator (no firmware screen): 10 x 8 division grid plus the last record. -> uint16 (480, 800)"""
    px = np.full((H, W), 0x0842, dtype="<u2")
    gx, gy, gw, gh = 14, 36, 640, 400
    px[gy:gy + gh, gx:gx + gw] = 0x0000
    for i in range(11):
        px[gy:gy + gh, gx + min(i * gw // 10, gw - 1)] = 0x4208
    for j in range(9):
        px[gy + min(j * gh // 8, gh - 1), gx:gx + gw] = 0x4208
    for rec, col in ((rec_b, 0x07FF), (rec_a, 0xFFE0)):
        if rec is None:
            continue
        r = np.asarray(rec, dtype=np.int32)
        idx = np.linspace(0, len(r) - 1, gw).astype(int)
        y = np.clip(gy + gh // 2 - r[idx] * 2, gy, gy + gh - 1)
        px[y, gx + np.arange(gw)] = col
    return px
