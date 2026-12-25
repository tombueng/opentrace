"""Compact representations of 8-bit records.

lossless   delta + zigzag + variable-length integers, zero deltas run-length coded.  Two packings are tried
           (7-bit varint groups in bytes, 3-bit groups in nibbles); the smaller one is kept.
minmax     lossy: keep minimum and maximum of every block of K samples (and their order).  Peaks survive,
           the fine shape does not.  Ratio ~ K/2.
edges      lossy: only the threshold crossings (sample index with sub-sample position, direction) plus the
           two levels.  For logic-like signals (UART, SPI, PWM, ...) ratios of 50..500.
"""
from __future__ import annotations

import struct

import numpy as np


def _varint_bytes(values):
    out = bytearray()
    for v in values:
        v = int(v)
        while v >= 0x80:
            out.append((v & 0x7F) | 0x80)
            v >>= 7
        out.append(v)
    return bytes(out)


def _read_varint_bytes(buf, pos):
    v, sh = 0, 0
    while True:
        b = buf[pos]
        pos += 1
        v |= (b & 0x7F) << sh
        if not b & 0x80:
            return v, pos
        sh += 7


def _nibbles(values):
    """3-bit groups, low group first; bit 3 of the nibble = 'more groups follow'."""
    nib = []
    for v in values:
        v = int(v)
        while v >= 8:
            nib.append(0x8 | (v & 7))
            v >>= 3
        nib.append(v)
    if len(nib) % 2:
        nib.append(0)
    a = np.array(nib, dtype=np.uint8)
    return bytes((a[0::2] | (a[1::2] << 4)).tolist())


def _unnibbles(buf):
    a = np.frombuffer(buf, dtype=np.uint8)
    nib = np.empty(2 * len(a), dtype=np.uint8)
    nib[0::2], nib[1::2] = a & 15, a >> 4
    return nib.tolist()


def _zigzag(d):
    d = d.astype(np.int64)
    return (d << 1) ^ (d >> 63)


def _unzigzag(z):
    return (z >> 1) ^ -(z & 1)


def _rle_tokens(z):
    """Zigzag deltas -> token list; a zero is followed by (run length - 1)."""
    out, i, n = [], 0, len(z)
    while i < n:
        v = int(z[i])
        out.append(v)
        if v == 0:
            j = i + 1
            while j < n and z[j] == 0:
                j += 1
            out.append(j - i - 1)
            i = j
        else:
            i += 1
    return out


def compress_lossless(x):
    """int8 array -> bytes.  Header: format byte (1 = byte varint, 2 = nibble varint), n (varint), first sample."""
    x = np.asarray(x, dtype=np.int8)
    n = len(x)
    if n == 0:
        return b"\x01\x00\x00"
    z = _zigzag(np.diff(x.astype(np.int16)))
    tokens = _rle_tokens(z)
    b1, b2 = _varint_bytes(tokens), _nibbles(tokens)
    fmt, body = (1, b1) if len(b1) <= len(b2) else (2, b2)
    return bytes([fmt]) + _varint_bytes([n]) + struct.pack("<b", int(x[0])) + body


def decompress_lossless(buf):
    buf = bytes(buf)
    fmt = buf[0]
    n, pos = _read_varint_bytes(buf, 1)
    if n == 0:
        return np.zeros(0, dtype=np.int8)
    first = struct.unpack_from("<b", buf, pos)[0]
    pos += 1
    z = []
    if fmt == 1:
        while len(z) < n - 1:
            v, pos = _read_varint_bytes(buf, pos)
            z.append(v)
            if v == 0:
                run, pos = _read_varint_bytes(buf, pos)
                z.extend([0] * run)
    elif fmt == 2:
        nib, k = _unnibbles(buf[pos:]), 0

        def get():
            nonlocal k
            v, sh = 0, 0
            while True:
                q = nib[k]
                k += 1
                v |= (q & 7) << sh
                if not q & 8:
                    return v
                sh += 3
        while len(z) < n - 1:
            v = get()
            z.append(v)
            if v == 0:
                z.extend([0] * get())
    else:
        raise ValueError(f"unknown format byte {fmt}")
    d = _unzigzag(np.array(z[:n - 1], dtype=np.int64))
    return np.concatenate([[first], first + np.cumsum(d)]).astype(np.int8)


def decimate_minmax(x, k):
    """-> (mins, maxs) per block of k samples (last block may be shorter)."""
    x = np.asarray(x)
    nb = -(-len(x) // k)
    pad = nb * k - len(x)
    xp = np.concatenate([x, np.repeat(x[-1:], pad)]) if pad else x
    b = xp.reshape(nb, k)
    return b.min(axis=1), b.max(axis=1)


def compress_minmax(x, k=16):
    """Lossy bytes: header, then lossless-coded mins, maxs and a bit per block 'min comes first'."""
    x = np.asarray(x, dtype=np.int8)
    nb = -(-len(x) // k)
    pad = nb * k - len(x)
    xp = np.concatenate([x, np.repeat(x[-1:], pad)]) if pad else x
    b = xp.reshape(nb, k)
    mn, mx = b.min(axis=1).astype(np.int8), b.max(axis=1).astype(np.int8)
    first_min = (b.argmin(axis=1) <= b.argmax(axis=1))
    parts = [compress_lossless(mn), compress_lossless(mx), np.packbits(first_min).tobytes()]
    head = struct.pack("<BIH", 3, len(x), k)
    return head + b"".join(_varint_bytes([len(p)]) + p for p in parts)


def decompress_minmax(buf):
    """Rebuild a record of the original length: every block gets its min and max back in the right order,
    other samples are linearly interpolated between them."""
    buf = bytes(buf)
    fmt, n, k = struct.unpack_from("<BIH", buf, 0)
    if fmt != 3:
        raise ValueError("not a minmax stream")
    pos = struct.calcsize("<BIH")
    parts = []
    for _ in range(3):
        ln, pos = _read_varint_bytes(buf, pos)
        parts.append(buf[pos:pos + ln])
        pos += ln
    mn, mx = decompress_lossless(parts[0]), decompress_lossless(parts[1])
    nb = len(mn)
    first_min = np.unpackbits(np.frombuffer(parts[2], dtype=np.uint8))[:nb].astype(bool)
    pts_t, pts_v = [], []
    for i in range(nb):
        c = i * k
        L = min(k, n - c)                                   # the last block may be shorter
        t1, t2 = c + L * 0.25, c + L * 0.75
        a, b = (mn[i], mx[i]) if first_min[i] else (mx[i], mn[i])
        pts_t += [t1, t2]
        pts_v += [a, b]
    y = np.interp(np.arange(n), pts_t, pts_v)
    y = np.clip(y, np.repeat(mn, k)[:n], np.repeat(mx, k)[:n])         # stay inside every block's range
    return np.rint(y).astype(np.int8)


def median3(x):
    """Median of three: removes single-sample outliers, keeps edges."""
    x = np.asarray(x, dtype=float)
    if len(x) < 3:
        return x.copy()
    a, b, c = x[:-2], x[1:-1], x[2:]
    y = x.copy()
    y[1:-1] = np.maximum(np.minimum(a, b), np.minimum(np.maximum(a, b), c))
    return y


def levels(x):
    """Low and high level of a two-level signal (5th / 95th percentile of the samples)."""
    x = median3(x)
    return float(np.percentile(x, 0.5)), float(np.percentile(x, 99.5))


def edge_list(x, low=None, high=None, hyst=0.2):
    """Threshold crossings of a (mostly) two-level signal with hysteresis.
    -> {"low", "high", "start" (0/1), "n", "edges": [[position (samples, sub-sample), +1 rising | -1 falling]]}"""
    x = median3(x)
    lo, hi = (low, high) if low is not None and high is not None else levels(x)
    mid = (lo + hi) / 2
    if hi - lo < 12:                          # flat line plus noise: no edges
        return {"low": round(lo, 1), "high": round(hi, 1), "start": int(x[0] > mid), "n": len(x), "edges": []}
    h = hyst * (hi - lo) / 2
    state = 1 if x[0] > mid else 0
    start = state
    edges = []
    for i in range(1, len(x)):
        if state == 0 and x[i] > mid + h:
            j = i
            while j > 0 and x[j - 1] > mid:        # walk back to the crossing of the mid level
                j -= 1
            pos = j - 1 + (mid - x[j - 1]) / max(x[j] - x[j - 1], 1e-9) if j > 0 else 0.0
            edges.append([round(float(pos), 2), 1])
            state = 1
        elif state == 1 and x[i] < mid - h:
            j = i
            while j > 0 and x[j - 1] < mid:
                j -= 1
            pos = j - 1 + (x[j - 1] - mid) / max(x[j - 1] - x[j], 1e-9) if j > 0 else 0.0
            edges.append([round(float(pos), 2), -1])
            state = 0
    return {"low": round(lo, 1), "high": round(hi, 1), "start": start, "n": len(x), "edges": edges}


def compress_edges(x, **kw):
    """Edge list as bytes: header + varint (delta position in 1/16 sample); direction alternates."""
    e = edge_list(x, **kw)
    pos = [int(round(p * 16)) for p, _ in e["edges"]]
    deltas = np.diff([0] + pos).tolist() if pos else []
    head = struct.pack("<BHbbB", 4, e["n"], int(round(e["low"])), int(round(e["high"])), e["start"])
    return head + _varint_bytes([len(deltas)] + deltas)


def decompress_edges(buf, rise_samples=1.0):
    """Ideal two-level waveform with linear edges of ``rise_samples`` (lossy)."""
    buf = bytes(buf)
    fmt, n, lo, hi, start = struct.unpack_from("<BHbbB", buf, 0)
    if fmt != 4:
        raise ValueError("not an edge stream")
    pos = struct.calcsize("<BHbbB")
    cnt, pos = _read_varint_bytes(buf, pos)
    t, ps = 0, []
    for _ in range(cnt):
        d, pos = _read_varint_bytes(buf, pos)
        t += d
        ps.append(t / 16.0)
    xs, ys, lvl = [-1.0], [start], start
    for p in ps:
        xs += [p - rise_samples / 2, p + rise_samples / 2]
        ys += [lvl, 1 - lvl]
        lvl = 1 - lvl
    xs.append(n + 1.0)
    ys.append(lvl)
    y = np.interp(np.arange(n), xs, ys)
    return np.rint(lo + (hi - lo) * y).astype(np.int8)


def compress(x, mode="lossless", **kw):
    """mode: lossless | minmax (k=16) | edges.  Returns bytes."""
    if mode == "lossless":
        return compress_lossless(x)
    if mode == "minmax":
        return compress_minmax(x, **kw)
    if mode == "edges":
        return compress_edges(x, **kw)
    raise ValueError(f"unknown mode {mode!r}")


def decompress(buf):
    """Inverse of compress; detects the stream type from its first byte."""
    kind = bytes(buf)[0]
    if kind in (1, 2):
        return decompress_lossless(buf)
    if kind == 3:
        return decompress_minmax(buf)
    if kind == 4:
        return decompress_edges(buf)
    raise ValueError(f"unknown stream type {kind}")


def ratio(x, buf):
    return np.asarray(x).nbytes / max(len(buf), 1)
