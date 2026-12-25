"""Text recognition for the scope picture that knows nothing about how otd draws: it only has the font atlas (the same bitmaps the screen is made of)
and the pixels. A region is turned into an "ink" map (distance from the background colour), every glyph of every font is correlated against it, and a
dynamic programme chooses the chain of glyphs (with their advance widths) that explains most of the ink. Used to verify numbers and words on the screen
instead of trusting the strings the firmware says it drew."""
import struct
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

FONT_NAMES = ["xs", "s", "sb", "l", "m", "xl", "xxl"]
ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_FONT = ROOT / "ui_build" / "font.bin"


@dataclass
class Glyph:
    cp: int
    w: int
    h: int
    xo: int
    yo: int
    adv: int
    alpha: np.ndarray | None          # float32 0..1, h x w; None for a space


@dataclass
class Font:
    name: str
    cap: int
    glyphs: dict = field(default_factory=dict)

    def space_adv(self):
        g = self.glyphs.get(32)
        return g.adv if g else 4


def load_fonts(path=DEFAULT_FONT):
    blob = Path(path).read_bytes()
    nf = struct.unpack_from("<H", blob, 0)[0]
    p, fonts = 4, []
    for i in range(nf):
        n, cap, _asc = struct.unpack_from("<HBB", blob, p)
        f = Font(FONT_NAMES[i] if i < len(FONT_NAMES) else f"f{i}", cap)
        for k in range(n):
            cp, w, h, xo, yo, adv, _pad, off = struct.unpack_from("<HBBbbBBI", blob, p + 4 + 12 * k)
            a = None
            if off and w and h:
                a = np.frombuffer(blob, np.uint8, w * h, off).reshape(h, w).astype(np.float32) / 255.0
            f.glyphs[cp] = Glyph(cp, w, h, xo, yo, adv, a)
        p += 4 + 12 * n
        fonts.append(f)
    return fonts


_FONTS = None


def fonts():
    global _FONTS
    if _FONTS is None:
        _FONTS = load_fonts()
    return _FONTS


def ink_map(rgb, local=False):
    """distance of every pixel from the background colour (the most frequent colour of the region), scaled to 0..1 of the strongest ink; also the
    background colour and the colour of the strongest ink. local=True: the background is the local median (a 15 x 15 window), so text on chips and pills
    of any fill colour is seen, and the chip itself is not"""
    if local and min(rgb.shape[:2]) >= 5:
        med = cv2.medianBlur(np.ascontiguousarray(rgb), 15 if min(rgb.shape[:2]) >= 15 else 5)
        d = np.sqrt(((rgb.astype(np.float32) - med.astype(np.float32)) ** 2).sum(-1))
        m = float(d.max())
        if m < 24:
            return np.zeros(d.shape, np.float32), np.zeros(3, int), np.zeros(3, int)
        return (d / m).astype(np.float32), med[0, 0].astype(int), rgb.reshape(-1, 3)[int(d.argmax())]
    px = rgb.reshape(-1, 3).astype(np.int32)
    keys = px[:, 0] * 65536 + px[:, 1] * 256 + px[:, 2]
    vals, counts = np.unique(keys, return_counts=True)
    bgk = int(vals[counts.argmax()])
    bg = np.array([bgk >> 16, (bgk >> 8) & 255, bgk & 255])
    d = np.sqrt(((rgb.astype(np.float32) - bg) ** 2).sum(-1))
    m = float(d.max())
    if m < 24:
        return np.zeros(d.shape, np.float32), bg, bg
    fg = rgb.reshape(-1, 3)[int(d.argmax())]
    return (d / m).astype(np.float32), bg, fg


@dataclass
class Read:
    text: str
    font: str
    coverage: float                    # share of the ink energy that the recognised glyphs explain (1.0 = everything)
    ink: bool                          # anything there at all
    chars: list = field(default_factory=list)   # (char, x, y, ncc) in region coordinates
    bg: tuple = (0, 0, 0)
    fg: tuple = (0, 0, 0)
    bbox: tuple = (0, 0, 0, 0)         # ink bounding box x0, y0, x1, y1 (region coordinates, x1/y1 exclusive)
    baseline: int = 0
    x_end: int = 0                     # right end of the last glyph (region coordinates)
    footprint: object = None           # bool map (region coordinates) of the pixels the recognised glyphs cover
    box: tuple = (0, 0, 0, 0)          # bounding box of the recognised glyphs
    touching: int = 0                  # of those, the pixels within one pixel of a glyph: text running into text
    excess: int = 0                    # pixels of clear ink inside that box that no recognised glyph explains: other text or graphics in the way
    leftover: float = 1.0              # share of the region's ink the whole reading explains (read_lines)

    def __str__(self):
        return self.text


PAD = 10
_BANK = {}


def _bank(allowed):
    """all glyph templates of the fonts in `allowed` as a flat list: (font, glyph, bitmap, energy)"""
    key = tuple(allowed) if allowed else None
    if key not in _BANK:
        out = []
        for f in fonts():
            if allowed and f.name not in allowed:
                continue
            for cp, g in f.glyphs.items():
                if g.alpha is not None:
                    out.append((f, g, g.alpha, float((g.alpha ** 2).sum())))
        _BANK[key] = out
    return _BANK[key]


def _baselines(obs):
    """candidate baseline rows (padded coordinates): rows where the ink of a line stops abruptly, plus the last ink row"""
    rs = obs.sum(1)
    mx = rs.max()
    cands = []
    for r in range(len(rs) - 1):
        if rs[r] > 0.3 * mx and rs[r + 1] < 0.45 * rs[r]:
            cands.append(r + 1)
    last = int(np.flatnonzero(rs > 0.02 * mx)[-1]) + 1
    if last not in cands:
        cands.append(last)
    return sorted({c + PAD for c in cands} | {c + PAD + 1 for c in cands} | {c + PAD - 1 for c in cands})


def _decode(obs, thr, allowed, charset):
    h0, w0 = obs.shape
    P = np.zeros((h0 + 2 * PAD, w0 + 2 * PAD), np.float32)
    P[PAD:PAD + h0, PAD:PAD + w0] = obs
    P2 = P * P
    bank = _bank(allowed)
    sqc = {}
    hits = []                                  # per glyph: (ty array, tx array, gain array, ncc map)
    for (f, g, a, na) in bank:
        if charset is not None and g.cp not in charset:
            hits.append(None)
            continue
        if a.shape[0] > P.shape[0] or a.shape[1] > P.shape[1]:
            hits.append(None)
            continue
        cc = cv2.matchTemplate(P, a, cv2.TM_CCORR)
        key = a.shape
        if key not in sqc:
            b = cv2.boxFilter(P2, -1, (a.shape[1], a.shape[0]), normalize=False, borderType=cv2.BORDER_CONSTANT)
            ay, ax = a.shape[0] // 2, a.shape[1] // 2          # valid part: anchor at the centre
            sqc[key] = b[ay:ay + cc.shape[0], ax:ax + cc.shape[1]]
        sq = sqc[key]
        ncc = cc / (np.sqrt(np.maximum(na * sq, 1e-9)) + 1e-6)
        gain = np.where((ncc >= thr) & (cc > 0), cc * cc / na * ncc ** 6, 0.0)
        ty, tx = np.nonzero(gain)
        hits.append((ty, tx, gain[ty, tx], ncc))
    Wp = P.shape[1]
    best = None
    by_py = {}                                 # every baseline that has at least one glyph hit: py -> {pen: [(glyph, gain)]}
    for k, (f, g, a, na) in enumerate(bank):
        h = hits[k]
        if h is None:
            continue
        ty, tx, gv, _ = h
        for i in range(len(ty)):
            by_py.setdefault(int(ty[i]) - g.yo, {}).setdefault(int(tx[i]) - g.xo, []).append((k, float(gv[i])))
    for py, cand in by_py.items():
        score = np.zeros(Wp + 64)
        back = [None] * (Wp + 64)
        for p in range(Wp):
            if score[p + 1] < score[p]:
                score[p + 1], back[p + 1] = score[p], (p, None)
            for k, gv in cand.get(p, ()):
                q = p + bank[k][1].adv
                if q < len(score) and score[p] + gv > score[q]:
                    score[q], back[q] = score[p] + gv, (p, k)
        end = int(np.argmax(score))
        tot = float(score[end])
        if best is None or tot > best[0]:
            best = (tot, py, end, back)
    if best is None:
        return None
    tot, py, end, back = best
    seq, q = [], end
    while q > 0 and back[q] is not None:
        p, k = back[q]
        if k is not None:
            seq.append((p, k))
        q = p
    seq.reverse()
    return tot, py, seq, bank, hits, P


def _make_read(obs, bg, fg, r, bbox, max_gap=None):
    tot, py, seq, bank, hits, P = r
    if max_gap is not None and seq:
        keep, pe = [seq[0]], seq[0][0] + bank[seq[0][1]][1].adv
        for p, k in seq[1:]:
            if p - pe > max_gap:
                break
            keep.append((p, k))
            pe = p + bank[k][1].adv
        seq = keep
    pred = np.zeros_like(P)
    chars, text, pen_end = [], "", None
    fnames = []
    for p, k in seq:
        f, g, a, na = bank[k]
        ty, tx = py + g.yo, p + g.xo
        reg = P[ty:ty + g.h, tx:tx + g.w]
        if reg.shape == a.shape:
            sc = float((reg * a).sum() / na)
            pred[ty:ty + g.h, tx:tx + g.w] = np.maximum(pred[ty:ty + g.h, tx:tx + g.w], a * sc)
        sp = max(1, f.space_adv())
        if pen_end is not None and p - pen_end >= sp * 0.6:
            text += " " * max(1, int(round((p - pen_end) / sp)))
        text += chr(g.cp)
        chars.append((chr(g.cp), tx - PAD, ty - PAD, float(hits[k][3][ty, tx])))
        if f.name not in fnames:
            fnames.append(f.name)
        pen_end = p + g.adv
    tot_e = float((P * P).sum())
    res = float(((P - pred) ** 2).sum())
    cov = 1.0 - res / tot_e if tot_e > 0 else 1.0
    rd = Read(text, "+".join(fnames), max(0.0, cov), True, chars, tuple(bg), tuple(fg), bbox)
    rd.footprint = pred[PAD:-PAD, PAD:-PAD] > 0.03
    rd.baseline = py - PAD
    if seq:
        bx0 = min(p + bank[k][1].xo for p, k in seq)
        bx1 = max(p + bank[k][1].xo + bank[k][1].w for p, k in seq)
        by0 = min(py + bank[k][1].yo for p, k in seq)
        by1 = max(py + bank[k][1].yo + bank[k][1].h for p, k in seq)
        rd.box = (bx0 - PAD, by0 - PAD, bx1 - PAD, by1 - PAD)
        sub, pr = P[by0:by1, bx0:bx1], pred[by0:by1, bx0:bx1]
        exc = (sub > 0.35) & (pr < 0.12)
        rd.excess = int(exc.sum())
        near = cv2.dilate((pr >= 0.12).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        rd.touching = int((exc & near).sum())              # foreign ink right against a glyph of this text (within one pixel)
    rd.x_end = max([c[1] + 0 for c in chars] + [0]) if not seq else max(p + bank[k][1].xo + bank[k][1].w for p, k in seq) - PAD
    return rd, pred[PAD:-PAD, PAD:-PAD], tot


def _bbox(obs):
    ys, xs = np.nonzero(obs > 0.2)
    return (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1) if len(xs) else (0, 0, 0, 0)


def _allowed(obs, allowed):
    if allowed is None:
        bb = _bbox(obs)
        allowed = tuple(f.name for f in fonts() if f.cap <= bb[3] - bb[1] + 1)
    return allowed


def read_text(rgb, thr=0.8, allowed=None, charset=None, local=False):
    """read one text line from an RGB region (several fonts on one baseline are fine) -> Read"""
    obs, bg, fg = ink_map(rgb, local)
    if obs.max() <= 0:
        return Read("", "", 1.0, False, bg=tuple(bg), fg=tuple(fg))
    bbox = _bbox(obs)
    r = _decode(obs, thr, _allowed(obs, allowed), charset)
    if r is None:
        return Read("", "", 0.0, True, bg=tuple(bg), fg=tuple(fg), bbox=bbox)
    return _make_read(obs, bg, fg, r, bbox)[0]


def read_lines(rgb, thr=0.8, allowed=None, charset=None, max_lines=6, min_gain=0.03, first_charset=None, max_gap=None, local=False):
    """read a region that holds several lines, also stacked ones that overlap in x, by peeling: read the best chain of glyphs, take its ink out,
    read again. -> list of Read (each with .baseline), top line first; what remains unexplained afterwards is `leftover` of the last element"""
    obs, bg, fg = ink_map(rgb, local)
    if obs.max() <= 0:
        return []
    e0 = float((obs * obs).sum())
    out, work = [], obs.copy()
    for it in range(max_lines):
        if float((work * work).sum()) < 0.02 * e0 or work.max() < 0.3:
            break
        r = _decode(work, thr, _allowed(work, allowed), first_charset if (it == 0 and first_charset) else charset)
        if r is None or not r[2]:
            break
        rd, pred, tot = _make_read(work, bg, fg, r, _bbox(work), max_gap)
        if tot < min_gain * e0 or len(rd.chars) < 1:
            break
        out.append(rd)
        dil = cv2.dilate((pred > 0.12).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        work = np.where(dil, 0.0, work).astype(np.float32)
    left = 1.0 - float((work * work).sum()) / e0
    for rd in out:
        rd.leftover = left
    out.sort(key=lambda r: (r.baseline, r.chars[0][1] if r.chars else 0))
    return out


def split_blocks(rgb, gap=9, line_gap=2, columns_first=False, local=False):
    """cut a region into lines (blank rows) and blocks (blank columns of at least `gap`): [(x0, y0, x1, y1)] in reading order"""
    obs, _, _ = ink_map(rgb, local)
    ink = obs > 0.12
    if columns_first:
        cols = ink.any(0)
        out, x, W = [], 0, len(cols)
        while x < W:
            if not cols[x]:
                x += 1
                continue
            x1, last = x, x
            while x1 < W and x1 - last <= gap:
                if cols[x1]:
                    last = x1
                x1 += 1
            band = ink[:, x:last + 1].any(1)
            y = 0
            while y < len(band):
                if band[y]:
                    y1 = y
                    while y1 < len(band) and band[y1]:
                        y1 += 1
                    xs = np.flatnonzero(ink[y:y1, x:last + 1].any(0))
                    out.append((x + int(xs[0]), y, x + int(xs[-1]) + 1, y1))
                    y = y1
                else:
                    y += 1
            x = last + 1
        return sorted(out, key=lambda b: (b[1] // 8, b[0]))
    rows = ink.any(1)
    out, y = [], 0
    H = len(rows)
    while y < H:
        if not rows[y]:
            y += 1
            continue
        y1 = y
        while y1 < H and (rows[y1] or (y1 + line_gap < H and rows[y1:y1 + line_gap + 1].any() and not rows[y1:y1 + 1].all() and False)):
            y1 += 1
        cols = ink[y:y1].any(0)
        x, W = 0, len(cols)
        while x < W:
            if not cols[x]:
                x += 1
                continue
            x1, last = x, x
            while x1 < W and x1 - last <= gap:
                if cols[x1]:
                    last = x1
                x1 += 1
            out.append((x, y, last + 1, y1))
            x = last + 1
        y = y1
    return out


def norm(s):
    """collapse blanks for comparison"""
    return " ".join(s.split())


VALUE_CHARS = set(map(ord, "0123456789.+-\u2212 VHzsAWSa/%\u00b5mkMGnp")) | {0xB5}


def render(fontname, string):
    """alpha image of a string in one font (pen at the left, baseline at the returned row): (image float32, baseline row)"""
    f = next(x for x in fonts() if x.name == fontname)
    gl = [f.glyphs.get(ord(c)) for c in string]
    if any(g is None for g in gl):
        raise KeyError(f"glyph missing in font {fontname}: {string!r}")
    top = min((g.yo for g in gl if g.alpha is not None), default=0)
    bot = max((g.yo + g.h for g in gl if g.alpha is not None), default=1)
    wid = sum(g.adv for g in gl) + 4
    img = np.zeros((bot - top, wid), np.float32)
    pen = 0
    for g in gl:
        if g.alpha is not None:
            x0 = pen + g.xo + 2 - min(0, 0)
            y0 = g.yo - top
            if x0 >= 0:
                img[y0:y0 + g.h, x0:x0 + g.w] = np.maximum(img[y0:y0 + g.h, x0:x0 + g.w], g.alpha)
        pen += g.adv
    return img


def find_text(rgb, string, fonts_try=None, local=False):
    """does this exact string stand in the region? Slides the rendered string over the ink map and returns the best (score 0..1, x, y, font); other ink
    next to it lowers the score a little but does not hide the string"""
    obs, _, _ = ink_map(rgb, local)
    best = (0.0, 0, 0, "")
    if obs.max() <= 0:
        return best
    P = np.pad(obs, 12)
    for f in fonts():
        if fonts_try and f.name not in fonts_try:
            continue
        try:
            t = render(f.name, string)
        except KeyError:
            continue
        if t.shape[0] > P.shape[0] or t.shape[1] > P.shape[1]:
            continue
        cc = cv2.matchTemplate(P, t, cv2.TM_CCORR)
        na = float((t * t).sum())
        # share of the template's ink that is present, and share of the ink under the window that the template explains
        win = cv2.boxFilter(P * P, -1, (t.shape[1], t.shape[0]), normalize=False, borderType=cv2.BORDER_CONSTANT)
        ay, ax = t.shape[0] // 2, t.shape[1] // 2
        win = win[ay:ay + cc.shape[0], ax:ax + cc.shape[1]]
        ncc = cc / (np.sqrt(na * np.maximum(win, 1e-9)))
        iy, ix = np.unravel_index(int(np.argmax(ncc)), ncc.shape)
        if ncc[iy, ix] > best[0]:
            best = (float(ncc[iy, ix]), int(ix) - 12, int(iy) - 12, f.name)
    return best


def best_of(rgb, candidates, fonts_try=None, local=False):
    """which of several strings is on the screen: [(score, string)] best first"""
    return sorted(((find_text(rgb, c, fonts_try, local)[0], c) for c in candidates), reverse=True)


HEX = "0123456789ABCDEF"


def mutations(token):
    """the token with one hex digit (or letter) swapped for another: the likeliest wrong readings"""
    out = set()
    for i, ch in enumerate(token):
        pool = HEX if ch in HEX else ("RWNSP" if ch in "RWNSP" else "")
        for o in pool:
            if o != ch:
                out.add(token[:i] + o + token[i + 1:])
    return sorted(out)


def _ncc(P, t):
    cc = cv2.matchTemplate(P, t, cv2.TM_CCORR)
    na = float((t * t).sum())
    win = cv2.boxFilter(P * P, -1, (t.shape[1], t.shape[0]), normalize=False, borderType=cv2.BORDER_CONSTANT)
    ay, ax = t.shape[0] // 2, t.shape[1] // 2
    win = win[ay:ay + cc.shape[0], ax:ax + cc.shape[1]]
    return cc / (np.sqrt(na * np.maximum(win, 1e-9)))


def confirm(rgb, token, local=False, fonts_try=None):
    """is exactly this token on the screen, and not a one-character variation of it in the same place? -> (score of the token, best variation score at
    that place, that variation, x of the token)"""
    sc, x, y, f = find_text(rgb, token, fonts_try, local)
    if not f:
        return 0.0, 0.0, "", 0
    obs, _, _ = ink_map(rgb, local)
    P = np.pad(obs, 12)
    best = (0.0, "")
    for a in mutations(token):
        try:
            t = render(f, a)
        except KeyError:
            continue
        if t.shape[0] > P.shape[0] or t.shape[1] > P.shape[1]:
            continue
        m = _ncc(P, t)
        iy, ix = y + 12, x + 12
        win = m[max(0, iy - 2):iy + 3, max(0, ix - 2):ix + 3]
        if win.size and float(win.max()) > best[0]:
            best = (float(win.max()), a)
    return sc, best[0], best[1], x
