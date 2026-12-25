"""Helpers of the integrity tests: the parser of link command 0x6e op 40 (docs/host_api.md) and the names of the quantities."""
import struct

Q = ["rise", "fall", "slew", "over", "under", "ring", "settle", "noise", "snr", "jitter", "duty", "high", "low", "droop", "glitch", "clip", "xtalk", "hum", "dc"]
FD = ["ring", "over", "slow", "noise", "jitter", "clip", "droop", "glitch", "xtalk", "hum", "duty"]
GRADE = {0: "na", 1: "good", 2: "ok", 3: "poor"}
UNRES, EST, SINGLE, UNDER, NS, NEVER = 1, 2, 4, 8, 16, 32


def parse_dump(r):
    """r: the reply of [40, 0] (first byte 0 = ok). Returns [ch0, ch1], each a dict with the header fields, 'gl' (list of (delay_ps, width_ps, amp)) and 'q' (name -> dict)"""
    assert r[0] == 0 and r[1] == 2, r[:4]
    o = 2
    out = []
    for _ in range(2):
        valid, cls, grade, digital, flat = r[o:o + 5]
        o += 5
        pn0, pn1 = struct.unpack_from("<HH", r, o)
        o += 4
        recs, with_ = struct.unpack_from("<II", r, o)
        o += 8
        ng = r[o]
        o += 1
        gl = []
        for _i in range(ng):
            d, w, a = struct.unpack_from("<qqi", r, o)
            o += 20
            gl.append((d, w, a))
        q = {}
        for name in Q:
            have, g, fl = r[o:o + 3]
            o += 3
            v, v2, unc, aux, aux2 = struct.unpack_from("<qqIii", r, o)
            o += 28
            q[name] = dict(have=have, grade=g, flags=fl, v=v, v2=v2, unc=unc, aux=aux, aux2=aux2)
        out.append(dict(valid=valid, cls=cls, grade=grade, digital=digital, flat=flat, prof=(pn0, pn1), recs=recs, with_=with_, gl=gl, q=q))
    return out
