// CAN 2.0A/B and CAN FD (bit rate switch, CRC-17 / CRC-21, fixed stuff bits, stuff count). The bit reader follows target/otd/busdec.c; the rate
// and polarity search follows tools/analysis/can.py. Times in samples.
import { estimateBitTime, snapRate, fmtRate } from './sigprep.js';
import { field, bit, makeResult, makePacket, hex2, hexN } from './common.js';

export const STD_RATES = [10000, 20000, 50000, 83333, 100000, 125000, 250000, 500000, 800000, 1000000];
export const FD_LEN = [0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64];
const MAXR = 760;

export function crc15(bits) {
  let crc = 0;
  for (const b of bits) { const nxt = b ^ ((crc >> 14) & 1); crc = (crc << 1) & 0x7fff; if (nxt) crc ^= 0x4599; }
  return crc;
}
/** CRC-17 / CRC-21 of CAN FD over the raw bits (stuff bits included), as the shift register starts with the MSB set. */
export function crcFd(rawBits, len) {
  const poly = len === 17 ? 0x1685b : 0x102899, top = 2 ** (len - 1), mask = 2 ** len - 1;
  let crc = top;
  for (const b of rawBits) {
    const fb = (crc >= top ? 1 : 0) ^ b;
    crc = (crc * 2) % (mask + 1);
    if (fb) crc = (crc ^ poly) >>> 0;
  }
  return crc;
}

function canBit(w, rec, T, st, RB, n) {
  const samp = st.tb + T * 0.7;
  if (samp >= n) return null;
  const v = (w.level(samp) ? 1 : 0) === rec ? 1 : 0;
  const ne = w.edgeAfter(samp);
  let tn = st.tb + T;
  if (ne >= 0 && w.t[ne] < st.tb + T * 1.4) tn = w.t[ne];
  const r = { s: st.tb, e: tn, c0: samp, v, stuff: false, d: -1 };
  st.tb = tn; RB.push(r);
  return r;
}

/** Reads one CAN or CAN FD frame starting at the SOF edge. Td = data phase bit time (samples) or 0 for classic only. */
function readFrame(w, rec, Tn, Td, tsof, n) {
  const RB = [], DB = [], DM = [], st = { tb: tsof }, f = { fd: false, brs: false, esi: false, ext: false, rtr: false, dlc: 0, nbytes: 0, hdr: 0, dend: -1, total: -1, status: 0, ack: false, crcOk: false, scOk: true, ntail: 0, crc: 0, crcLen: 0, crcR0: 0, RB, DB, DM, tEnd: 0 };
  let T = Tn, runv = -1, runlen = 0, nd = 0, nstuff = 0;
  const wantFd = Td > 0;
  for (;;) {
    if (RB.length >= MAXR - 40) { f.status = 3; break; }
    const r = canBit(w, rec, T, st, RB, n);
    if (!r) { f.status = 1; break; }
    const v = r.v, stuff = runlen === 5;
    if (stuff) {
      r.stuff = true;
      if (v === runv) { f.status = 2; break; }
      runv = v; runlen = 1; nstuff++;
    } else {
      DB.push(v); DM.push(RB.length - 1); r.d = nd; nd++;
      if (v === runv) runlen++; else { runv = v; runlen = 1; }
    }
    if (wantFd && stuff) continue;
    if (!stuff && nd === 14) f.ext = !!DB[13];
    if (wantFd) {
      if (nd === (f.ext ? 34 : 15) && nd >= 14) {
        if (!DB[f.ext ? 33 : 14]) { f.fd = false; f.status = 5; break; }
        f.fd = true;
      }
      if (f.fd && !stuff && nd === (f.ext ? 36 : 17)) {                                   // BRS is in: the rate switches at its sample point
        f.brs = !!DB[f.ext ? 35 : 16];
        if (f.brs) { const tb0 = RB[RB.length - 1].s, eb = tb0 + Tn * 0.8 + Td * 0.2; st.tb = fdSnap(w, eb, Td); T = Td; RB[RB.length - 1].e = st.tb; }
      }
      if (f.fd && nd === (f.ext ? 41 : 22)) {
        const h = f.ext ? 41 : 22; let dlc = 0;
        for (let i = 0; i < 4; i++) dlc = (dlc << 1) | DB[h - 4 + i];
        f.dlc = dlc; f.esi = !!DB[f.ext ? 36 : 17]; f.hdr = h; f.nbytes = FD_LEN[dlc]; f.dend = h + 8 * f.nbytes;
      }
      if (f.fd && f.dend >= 0 && nd === f.dend) break;
    } else {
      if (!stuff && nd === (f.ext ? 34 : 15) && nd >= 14 && DB[f.ext ? 33 : 14]) { f.fd = true; f.status = 4; break; }
      const hdr = f.ext ? 39 : 19;
      if (!stuff && nd === hdr) {
        let dlc = 0;
        for (let i = 0; i < 4; i++) dlc = (dlc << 1) | DB[hdr - 4 + i];
        f.dlc = dlc; f.rtr = !!DB[f.ext ? 32 : 12]; f.hdr = hdr; f.nbytes = f.rtr ? 0 : Math.min(dlc, 8);
        f.total = hdr + 8 * f.nbytes + 15; f.dend = f.total - 15;
      }
      if (f.total > 0 && nd === f.total && (stuff || runlen < 5)) break;
    }
  }
  f.nd = nd; f.nraw = RB.length; DM.push(RB.length);
  if (f.status) { f.tEnd = st.tb; return f; }
  if (wantFd) {
    if (f.dend < 0) { f.status = 1; f.tEnd = st.tb; return f; }
    f.crcLen = f.nbytes > 16 ? 21 : 17; f.crcR0 = RB.length;
    const rnIn = RB.length;
    let prev = RB[RB.length - 1].v, sc = 0, crc = 0;
    for (let i = 0; i < 4 + f.crcLen; i++) {
      if (i % 4 === 0) {
        const r = canBit(w, rec, T, st, RB, n);
        if (!r) { f.status = 1; f.tEnd = st.tb; f.nraw = RB.length; return f; }
        r.stuff = true; if (r.v === prev) f.status = 2; prev = r.v;
      }
      const r = canBit(w, rec, T, st, RB, n);
      if (!r) { f.status = 1; f.tEnd = st.tb; f.nraw = RB.length; return f; }
      DB.push(r.v); DM.splice(DB.length - 1, DM.length - (DB.length - 1), RB.length - 1); r.d = DB.length - 1; prev = r.v;
      if (i < 4) sc = (sc << 1) | r.v; else crc = crc * 2 + r.v;
    }
    DM.length = DB.length; DM.push(RB.length);
    f.nd = DB.length; f.total = DB.length; f.nraw = RB.length; f.crc = crc;
    f.crcOk = crcFd(RB.slice(0, rnIn).map((r) => r.v), f.crcLen) === crc;
    const cnt = nstuff & 7, gray = cnt ^ (cnt >> 1), par = ((gray >> 2) ^ (gray >> 1) ^ gray) & 1;
    f.scOk = sc === ((gray << 1) | par); f.stuffCount = sc;
    if (f.status) { f.tEnd = st.tb; return f; }
  } else if (f.total > 0 && nd === f.total) {
    let crc = 0; for (let i = 0; i < 15; i++) crc = (crc << 1) | DB[f.total - 15 + i];
    f.crc = crc; f.crcOk = crc15(DB.slice(0, f.total - 15)) === crc;
  }
  for (let i = 0; i < 10; i++) {                                                // CRC delimiter, ACK slot, ACK delimiter, 7 x EOF: no stuffing
    const r = canBit(w, rec, T, st, RB, n);
    if (!r) { f.status = f.ntail >= 3 ? 0 : 1; break; }
    if (i === 0 && wantFd) { const tdd = f.brs ? Td : Tn, eb = r.s + tdd * 0.8 + Tn * 0.2; st.tb = fdSnap(w, eb, tdd); T = Tn; r.e = st.tb; }
    if (i === 1) f.ack = !r.v;
    f.ntail++;
  }
  f.nraw = RB.length; f.tEnd = st.tb;
  return f;
}
function fdSnap(w, eb, Td) {
  const k = w.edgeAfter(eb - Td * 0.4);
  return k >= 0 && w.t[k] <= eb + Td * 0.4 ? w.t[k] : eb;
}

function scan(w, rec, Tn, Td, n) {
  const frames = [], after = (k) => (w.init !== !!((k + 1) & 1) ? 1 : 0);
  let from = 0, errpos = -1, kstart = 0, good = 0, bad = 0;
  for (let guard = 0; guard < 64; guard++) {
    let sof = -1;
    for (let k = kstart; k < w.t.length; k++) {
      if (after(k) === rec || w.t[k] < from) continue;
      const run = k > 0 ? w.t[k] - w.t[k - 1] : w.t[0];
      if (run >= (k > 0 ? 6 : 4) * Tn && w.t[k] > errpos) { sof = k; break; }
    }
    if (sof < 0) break;
    let f = Td ? readFrame(w, rec, Tn, Td, w.t[sof], n) : readFrame(w, rec, Tn, 0, w.t[sof], n);
    if (Td && f.status === 5) f = readFrame(w, rec, Tn, 0, w.t[sof], n);
    if (f.status === 1 && f.nraw < 40) break;
    const ok = f.status === 0 && f.nd === f.total && f.crcOk && (!f.fd || f.scOk);
    f.good = ok; frames.push(f);
    if (f.status === 1 && f.nd !== f.total) { if (!ok) bad++; break; }
    if (ok) good++; else bad++;
    if (f.status === 2 || f.status === 3 || f.status === 4 || f.nd !== f.total || !ok) { errpos = f.tEnd; from = f.tEnd; } else from = f.tEnd - Tn;
    kstart = w.edgeAfter(from - 1e-6); if (kstart < 0) break; if (kstart > 0) kstart--;
  }
  return { frames, good, bad };
}

const idOf = (f) => {
  let id = 0; const DB = f.DB;
  for (let i = 1; i <= 11; i++) id = id * 2 + DB[i];
  if (f.ext) for (let i = 14; i < 32; i++) id = id * 2 + DB[i];
  return id;
};
const val = (DB, a, b) => { let v = 0; for (let i = a; i < b; i++) v = v * 2 + DB[i]; return v; };

function bitKind(f, d, stuff) {
  if (stuff) return 'stuff';
  if (d === 0) return 'start';
  if (d >= f.hdr && f.hdr) {
    if (d < f.dend) return 'data';
    return 'crc';
  }
  if (!f.ext) return d <= 11 ? 'id' : 'ctrl';
  return d <= 11 || (d >= 14 && d <= 31) ? 'id' : 'ctrl';
}

/** Packet and bits of one frame. */
export function canPacket(f, rec, periodNs) {
  const RB = f.RB, DB = f.DB, DM = f.DM, errors = [];
  const bits = RB.map((r) => { const kind = r.stuff ? 'stuff' : r.d >= 0 ? bitKind(f, r.d, false) : 'tail'; return bit(r.s, r.e, r.v, kind); });
  const complete = f.status === 0 && f.nd === f.total;
  const cut = f.status === 1;                       // the record ends inside the frame: a partial frame, not a bus error
  if (f.status === 2) errors.push('stuff error');
  if (f.status === 3) errors.push('frame too long');
  if (f.status === 4) errors.push('CAN FD frame (FDF=1): data phase not decoded here');
  if (!complete) {
    const e = RB.length ? RB[RB.length - 1].e : f.tEnd, warnOnly = cut && !errors.length;
    const id = f.DB.length > 11 ? idOf({ ...f, ext: false }) : null;
    return { packet: makePacket(f.fd ? 'canfd' : 'can', [field('id', 'ID', RB[0].s, e, id, id === null ? '?' : `0x${hexN(id, 3)}`, warnOnly ? { warn: 'the record ends inside this frame' } : { err: errors[0] || 'incomplete frame' })], { errors: warnOnly ? [] : errors.slice(1), summary: `incomplete frame${id !== null ? ` ID 0x${hexN(id, 3)}` : ''}`, s: RB[0].s, e, fd: f.fd, partial: f.status === 1 }), bits };
  }
  const t0 = (d) => RB[DM[d]].s, hdr = f.hdr, id = idOf(f), idDigits = f.ext ? 8 : 3;
  const fields = [];
  fields.push(field('sof', 'SOF', t0(0), t0(1), 0, 'SOF'));
  fields.push(field('id', 'ID', t0(1), t0(f.ext ? 32 : 12), id, `0x${hexN(id, idDigits)}${f.ext ? ' ext' : ''}`));
  const cEnd = t0(hdr);
  const flags = [];
  if (f.fd) { flags.push('FD'); if (f.brs) flags.push('BRS'); if (f.esi) flags.push('ESI'); } else if (f.rtr) flags.push('RTR');
  const dlcTxt = f.fd ? `${f.nbytes} B` : String(f.dlc);
  fields.push(field('ctrl', 'Ctrl', t0(f.ext ? 32 : 12), cEnd, f.dlc, `${flags.length ? `${flags.join(' ')} ` : ''}DLC ${dlcTxt}`, f.dlc > 8 && !f.fd ? { warn: 'DLC above 8 is read as 8' } : {}));
  const data = [];
  for (let i = 0; i < f.nbytes; i++) {
    const d0 = hdr + 8 * i, v = val(DB, d0, d0 + 8); data.push(v);
    const eIdx = d0 + 8 >= f.dend && f.fd ? f.crcR0 : DM[d0 + 8];
    fields.push(field('data', `Data${i}`, t0(d0), RB[eIdx] ? RB[eIdx].s : RB[eIdx - 1].e, v, hex2(v)));
  }
  const c0 = f.nd - (f.fd ? f.crcLen + 4 : 15), crcStart = f.fd ? RB[f.crcR0].s : t0(c0);
  const tail = f.nraw - f.ntail, crcEnd = f.ntail >= 1 ? RB[tail].e : RB[tail - 1].e;
  const crcErr = !f.crcOk ? 'CRC error' : f.fd && !f.scOk ? 'stuff count error' : undefined;
  fields.push(field('crc', f.fd ? `CRC${f.crcLen}` : 'CRC', crcStart, crcEnd, f.crc, `${hexN(f.crc, f.fd ? 6 : 4)}${crcErr ? '' : ' ok'}`, crcErr ? { err: crcErr } : {}));
  if (f.ntail >= 3) fields.push(field('ack', 'ACK', RB[tail + 1].s, RB[tail + 2].e, f.ack ? 1 : 0, f.ack ? 'ACK' : 'no ACK', f.ack ? {} : { warn: 'nobody acknowledged the frame' }));
  if (f.ntail > 3) fields.push(field('eof', 'EOF', RB[tail + 3].s, RB[f.nraw - 1].e, f.ntail - 3, f.ntail < 10 ? `${f.ntail - 3} of 7 bits` : 'EOF', f.ntail < 10 ? { warn: 'record ends inside the end of frame' } : {}));
  for (let i = tail; i < f.nraw; i++) bits[i].kind = i === tail ? 'delim' : i === tail + 1 ? 'ack' : i === tail + 2 ? 'delim' : 'eof';
  const summary = `ID 0x${hexN(id, idDigits)}${f.ext ? 'x' : ''}${f.rtr ? ' RTR' : ''} [${f.fd ? f.nbytes : f.dlc}]${data.length ? ` ${data.map(hex2).join(' ')}` : ''}${f.fd ? ' FD' : ''}`;
  const packet = makePacket(f.fd ? 'canfd' : 'can', fields, { bytes: data, id, ext: f.ext, rtr: f.rtr, fd: f.fd, brs: f.brs, dlc: f.dlc, ack: f.ack, stuffBits: RB.filter((r) => r.stuff).length, summary, s: RB[0].s, e: RB[f.nraw - 1].e, partial: f.ntail < 10 });
  void rec; void periodNs;
  return { packet, bits };
}

function candidates(prep, { rate = null, rate2 = null, fd = false } = {}) {
  const widths = prep.edges.t.slice(1).map((v, i) => v - prep.edges.t[i]);
  const grid = widths.length ? estimateBitTime(widths) : null;
  const pn = prep.periodNs;
  const out = [];
  if (rate) { if (fd && rate2 && rate2 > rate) out.push([1e9 / rate / pn, 1e9 / rate2 / pn]); else out.push([1e9 / rate / pn, 0]); return { cands: out, grid }; }
  if (!grid) return { cands: out, grid };
  const est = grid.T * pn;
  if (!fd) {
    const Ts = STD_RATES.filter((r) => Math.abs(1e9 / r - est) / est < 0.1).map((r) => 1e9 / r / pn).sort((a, b) => Math.abs(a - grid.T) - Math.abs(b - grid.T));
    for (const T of Ts) out.push([T, 0]);
    out.push([grid.T, 0]);
  } else {
    for (const r of STD_RATES) for (const k of [2, 3, 4, 5, 8, 10]) if (Math.abs(1e9 / r / k - est) / est < 0.12) out.push([1e9 / r / pn, 1e9 / r / k / pn]);
    for (const r of STD_RATES) if (Math.abs(1e9 / r - est) / est < 0.1) out.push([1e9 / r / pn, 0]);
  }
  return { cands: out, grid };
}

/** CAN (fd false) or CAN FD (fd true) decode of one logic channel (recessive = idle). Returns a Result or null. */
export function decodeCan(prep, { source = 'ch1', differential = false, fd = false, rate = null, rate2 = null } = {}) {
  const lv = prep.levels;
  if (!(lv.usable && lv.bimodal && prep.edges.t.length >= 3)) return null;
  const n = prep.n, { cands, grid } = candidates(prep, { rate, rate2, fd });
  let best = null;
  for (const [Tn, Td] of cands) {
    if (Tn < 3 || (Td && Td < 2)) continue;
    for (const rec of [1, 0]) {
      const wave = prep.wave;
      const w = rec === 1 ? wave : wave.inverted();                       // `rec` is the recessive (idle) level of the line: rec 0 = the line idles low, handled by inverting
      const s = scan(w, 1, Tn, Td, n);
      const nfd = s.frames.filter((f) => f.fd && f.nd === f.total).length;       // FD frames whose structure is complete count even if the CRC is wrong
      const key = [s.good, s.frames.filter((f) => f.hdr > 0 && !f.fd).length - s.bad * 0.01, rec === 1 ? 1 : 0];
      if (fd && !nfd) continue;
      if (best === null || key[0] > best.key[0] || (key[0] === best.key[0] && (key[1] > best.key[1] || (key[1] === best.key[1] && key[2] > best.key[2])))) best = { key, Tn, Td, rec, frames: s.frames, good: s.good, bad: s.bad, nfd };
    }
  }
  if (!best || !best.frames.length) return null;
  const { Tn, Td, frames } = best, pn = prep.periodNs;
  if (!fd && best.good === 0 && !frames.some((f) => f.DB.length >= 20)) return null;
  const bitrate = 1e9 / (Tn * pn), snapped = snapRate(bitrate, STD_RATES, 0.03), nOk = best.good;
  const packets = [], bits = [];
  for (const f of frames) { const r = canPacket(f, 1, pn); r.packet.frameIdx = packets.length; packets.push(r.packet); bits.push(...r.bits); }
  const complete = frames.filter((f) => f.status === 0 && f.nd === f.total);
  let conf;
  if (nOk >= 1) { conf = 0.9 + (frames.some((f) => f.good && f.ack) ? 0.03 : 0) + (snapped ? 0.04 : 0); conf -= 0.1 * (complete.length - nOk) / Math.max(complete.length, 1); }
  else if (complete.length) conf = 0.35; else conf = 0.3;
  if (!fd && frames.some((f) => f.fd) && nOk === 0) conf = Math.min(conf, 0.35);
  const rateS = fmtRate(snapped || bitrate), last = frames[frames.length - 1];
  const reasons = [nOk ? `CRC ok at ${rateS}${Td ? ` (data phase ${fmtRate(1e9 / (Td * pn))})` : ''} (${nOk} of ${frames.length} frame(s))` : `frame structure found at ${rateS} but CRC not verified`];
  const stuffN = frames.reduce((a, f) => a + f.RB.filter((r) => r.stuff).length, 0);
  if (stuffN) reasons.push(`bit stuffing observed (${stuffN} stuff bit(s))`);
  if (grid && snapped && !Td) reasons.push(`bit time ${Math.round(grid.T * pn)} ns, grid residual ${Math.round(grid.residual * 100)} %`);
  const partial = !!(last.status !== 0 || last.ntail < 10 || frames[0].RB[0].s < 2 * Tn);
  const notes = [];
  if (partial) notes.push('record ends or starts inside a frame: that frame is only partly decoded');
  for (const p of packets) for (const e of p.errors) notes.push(`frame at ${Math.round(p.s)}: ${e}`);
  return makeResult(fd ? 'CAN FD' : 'CAN', Math.min(0.99, Math.max(0.05, conf)), reasons, { variant: differential ? 'differential' : '', partial, notes, source,
    params: { bitrate: snapped || bitrate, dataRate: Td ? 1e9 / (Td * pn) : null, bitNs: Tn * pn, Tn, Td, nOk, ids: [...new Set(packets.filter((p) => p.id !== undefined).map((p) => p.id))].sort((a, b) => a - b), sample: 0.7, idleLow: best.rec === 0 },
    packets, bits, text: packets.map((p) => p.summary).join('; ') });
}
