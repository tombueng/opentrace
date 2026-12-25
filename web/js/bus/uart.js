// UART (RS-232 / RS-485 / TTL), Modbus RTU and LIN. UART is a port of tools/analysis/uart.py; Modbus and LIN follow target/otd/busdec.c.
import { prepare, estimateBitTime, snapRate, rint, median, mean, std, fmtRate, bytesToText } from './sigprep.js';
import { field, bit, makeResult, makePacket, hex2, hexN, asc, popcount } from './common.js';

export const STD_BAUDS = [300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 76800, 115200, 230400, 250000, 460800, 500000, 921600, 1000000, 2000000];
const MIN_T = 3.5;
export const FORMATS = [[8, 'N', 1], [8, 'E', 1], [8, 'O', 1], [7, 'E', 1], [7, 'O', 1], [8, 'N', 2], [7, 'N', 1]];
const fmtIndex = (f) => FORMATS.findIndex((g) => g[0] === f[0] && g[1] === f[1] && g[2] === f[2]);

/** UART frames from a wave whose idle level is high. Frame: {t, byte, ok, parityOk, stopOk, bits[], parityBit}. */
export function decodeStream(wave, T, n, nbits = 8, parity = 'N', stop = 1, tFrom = 0, tTo = null, maxFrames = 100000) {
  const frames = [], nfr = 1 + nbits + (parity !== 'N' ? 1 : 0) + stop, end = tTo === null ? n : tTo;
  let t = tFrom, truncated = false;
  const leadCut = !wave.init && tFrom === 0;
  while (frames.length < maxFrames) {
    const k = wave.edgeAfter(t, false);
    if (k < 0) break;
    const ts = wave.t[k];
    if (ts > end) break;
    if (ts + nfr * T > n + 1e-9) { truncated = true; break; }
    if (wave.level(ts + 0.5 * T) !== false) { t = ts + 0.5 * T; continue; }
    let val = 0; const bits = [];
    for (let i = 0; i < nbits; i++) { const b = wave.level(ts + (1 + i + 0.5) * T) ? 1 : 0; bits.push(b); if (b) val |= 1 << i; }
    let pok = null, pos = 1 + nbits, pbit = null;
    if (parity !== 'N') {
      pbit = wave.level(ts + (pos + 0.5) * T) ? 1 : 0;
      const ones = popcount(val) + pbit;
      pok = parity === 'E' ? ones % 2 === 0 : ones % 2 === 1;
      pos++;
    }
    let sok = true;
    for (let j = 0; j < stop; j++) if (!wave.level(ts + (pos + j + 0.5) * T)) sok = false;
    const ok = sok && pok !== false;
    frames.push({ t: ts, byte: val, ok, parityOk: pok, stopOk: sok, bits, parityBit: pbit });
    t = ok ? ts + (nfr - 0.5) * T : ts + 0.9 * T;
  }
  return { frames, truncated, leadCut };
}

function score(frames, leadCut) {
  const fr = leadCut && frames.length && !frames[0].ok ? frames.slice(1) : frames;
  let good = 0; for (const f of fr) if (f.ok) good++;
  const bad = fr.length - good;
  return { sc: good - 3 * bad, good, bad };
}

function rateCandidates(gridT, periodNs) {
  const out = [], est = gridT * periodNs;
  for (const mult of [1.0, 0.5, 2.0]) {
    const ns = est * mult, rate = 1e9 / ns, snapped = snapRate(rate, STD_BAUDS, 0.03);
    if (snapped) out.push([1e9 / snapped / periodNs, snapped, true]);
    else if (mult === 1.0) out.push([ns / periodNs, rate, false]);
  }
  const seen = new Set(), res = [];
  for (const c of out) { const key = c[0].toFixed(3); if (!seen.has(key)) { seen.add(key); res.push(c); } }
  return res;
}

function bestUart(prep, formats = FORMATS, baud = null) {
  const lv = prep.levels;
  if (!(lv.usable && lv.bimodal && prep.edges.t.length >= 2)) return null;
  const n = prep.n, widths = prep.edges.t.slice(1).map((v, i) => v - prep.edges.t[i]);
  const grid = widths.length ? estimateBitTime(widths) : null;
  let cands;
  if (baud) cands = [[1e9 / baud / prep.periodNs, baud, true]];
  else if (grid) cands = rateCandidates(grid.T, prep.periodNs);
  else return null;
  let best = null;
  cands.forEach(([T, rate, snapped], ci) => {
    if (T < MIN_T || (!snapped && rate > 2.1e6)) return;
    const wv = prep.cleaned(0.35 * T).wave;
    for (const inv of [false, true]) {
      const wave = inv ? wv.inverted() : wv;
      for (const fmt of formats) {
        const r = decodeStream(wave, T, n, ...fmt), s = score(r.frames, r.leadCut);
        const key = [s.sc + (ci === 0 ? 3 : 0), -fmtIndex(fmt), inv ? 0 : 1, snapped ? 1 : 0];
        if (best === null || cmpKey(key, best.key) > 0) best = { key, T, rate, snapped, inv, fmt, ...r, good: s.good, bad: s.bad };
      }
    }
  });
  if (best) best.grid = grid;
  return best;
}
const cmpKey = (a, b) => { for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] > b[i] ? 1 : -1; return 0; };

/** Packets of a UART frame list: characters are grouped into messages at idle gaps (idleChars character times) and after a line feed. */
export function uartPackets(frames, T, nbits, par, stop, { idleChars = 2, dir = '' } = {}) {
  const nfr = 1 + nbits + (par !== 'N' ? 1 : 0) + stop, packets = [], bitsOut = [];
  let cur = [];
  const flush = () => {
    if (!cur.length) return;
    const fields = cur.map((f) => field(f.ok ? 'data' : 'data', '', f.t, f.t + nfr * T, f.byte, `${hex2(f.byte)}`, { ch: asc(f.byte), err: !f.ok ? (f.stopOk ? 'parity error' : 'framing error') : undefined }));
    const bytes = cur.map((f) => f.byte), okBytes = cur.filter((f) => f.ok).map((f) => f.byte);
    packets.push(makePacket('uart', fields, { bytes, dir, summary: bytesToText(okBytes), s: cur[0].t, e: cur[cur.length - 1].t + nfr * T }));
    cur = [];
  };
  let prevEnd = null, prevByte = -1;
  for (const f of frames) {
    if (cur.length && (f.t - prevEnd > idleChars * nfr * T || prevByte === 10)) flush();
    cur.push(f); prevEnd = f.t + nfr * T; prevByte = f.byte;
    bitsOut.push(...uartBits(f, T, nbits, par, stop));
  }
  flush();
  return { packets, bits: bitsOut };
}

export function uartBits(f, T, nbits, par, stop) {
  const out = [bit(f.t, f.t + T, 0, 'start')];
  for (let i = 0; i < nbits; i++) out.push(bit(f.t + (1 + i) * T, f.t + (2 + i) * T, f.bits[i], 'data'));
  let p = 1 + nbits;
  if (par !== 'N') { out.push(bit(f.t + p * T, f.t + (p + 1) * T, f.parityBit, 'parity')); p++; }
  for (let j = 0; j < stop; j++) out.push(bit(f.t + (p + j) * T, f.t + (p + j + 1) * T, 1, 'stop'));
  return out;
}

/** UART decode with auto baud rate and frame format. Returns a Result or null. opts: {baud, idleChars}. */
export function decodeUart(prep, { source = 'ch1', differential = false, baud = null, idleChars = 2 } = {}) {
  const lv = prep.levels;
  if (!(lv.usable && lv.bimodal && prep.edges.t.length >= 2)) return null;
  const best = bestUart(prep, FORMATS, baud);
  if (!best) return null;
  let { T, rate, snapped, inv, fmt, frames, truncated, leadCut, good, bad, grid } = best;
  const n = prep.n, periodNs = prep.periodNs;
  let [nbits, par, stop] = fmt;
  const idleLow = inv;
  if (good === 0) {
    const r = makeResult('UART', grid && grid.n >= 2 && snapped ? 0.2 : 0.1, [`${prep.edges.t.length} edges; narrowest pulse suggests ${fmtRate(rate)} (unverified)`],
      { params: { baud: rate, bitNs: T * periodNs, snapped }, partial: true, notes: ['record holds less than one complete character'], source });
    return r;
  }
  let frOk = frames.filter((f) => f.ok);
  if (fmt[0] === 8 && fmt[1] === 'N' && fmt[2] === 1 && frOk.length >= 3) {
    const d = []; for (let i = 1; i < frOk.length; i++) d.push((frOk[i].t - frOk[i - 1].t) / T);
    const b2b = d.filter((v) => v < 11.7);
    if (b2b.filter((v) => v >= 10.7 && v <= 11.3).length >= 2 && !b2b.some((v) => v >= 9.5 && v <= 10.4)) { fmt = [8, 'N', 2]; nbits = 8; par = 'N'; stop = 2; }
  }
  if (fmt[0] === 8 && fmt[1] === 'N' && fmt[2] === 1 && frOk.length >= 5 && frOk.some((f) => f.byte >= 0x80)) {
    for (const pp of ['E', 'O']) {
      if (frOk.every((f) => (popcount(f.byte) % 2 === 0) === (pp === 'E'))) {
        fmt = [7, pp, 1]; nbits = 7; par = pp;
        for (const f of frOk) { f.parityBit = f.bits[7]; f.bits = f.bits.slice(0, 7); f.byte &= 0x7f; f.parityOk = true; }   // the 8th "data bit" was the parity bit
        break;
      }
    }
  }
  const data = frOk.map((f) => f.byte), text = bytesToText(data);
  const printable = data.filter((b) => (b >= 32 && b < 127) || b === 9 || b === 10 || b === 13).length / data.length;
  const errRatio = bad / Math.max(good + bad, 1);
  let conf = 0.35 + 0.1 * Math.min(good, 5) - 0.6 * errRatio + (snapped ? 0.1 : 0) + (printable >= 0.9 ? 0.05 : 0);
  const edgeW = prep.edges.t.slice(1).map((v, i) => v - prep.edges.t[i]);
  if (new Set(data).size === 1 && good >= 4 && prep.edges.t.length >= 8) { if (std(edgeW) < 0.05 * mean(edgeW)) conf = Math.min(conf, 0.3); }
  let noteClock = false;
  if (edgeW.length >= 8) {
    const med = median(edgeW);
    if (edgeW.filter((v) => Math.abs(v - med) < 0.2 * med).length / edgeW.length >= 0.85) { conf = Math.min(conf, 0.3); noteClock = true; }
  }
  const pc = prep.cleaned(0.35 * T), wc = pc.edges.t.slice(1).map((v, i) => v - pc.edges.t[i]);
  if (wc.length >= 6) {
    const q = wc.map((v) => v / T);
    const resid = Math.sqrt(mean(q.map((v) => (v - rint(Math.max(v, 1))) ** 2)));
    if (resid > 0.2) conf = Math.min(conf, 0.25); else if (resid > 0.12) conf *= 0.7;
    if (wc.length >= 8 && q.filter((v) => v < 1.5).length / q.length < 0.1) conf = Math.min(conf, 0.35);
    const rt = pc.edges.t.filter((_, i) => pc.edges.rising[i]);
    if (rt.length >= 6) {
      const dr = rt.slice(1).map((v, i) => v - rt[i]);
      if (std(dr) < 0.03 * mean(dr)) { conf = Math.min(conf, 0.3); noteClock = true; }
    }
  }
  if (fmt[0] === 8 && fmt[1] === 'N' && fmt[2] === 2 && Math.abs(rate - 250000) / 250000 < 0.03 && printable < 0.5) conf = Math.min(conf, 0.55);
  const distinct = new Set(data).size;
  let noteConst = false;
  if ((data.length >= 5 && distinct <= 2 && !(distinct === 2 && printable >= 0.99)) || (data.length >= 3 && distinct === 1 && (data[0] === 0 || data[0] === 0xff))) { conf = Math.min(conf, 0.3); noteConst = true; }
  if (bad >= Math.max(3, good)) conf = Math.min(conf, 0.3);
  conf = Math.min(0.97, Math.max(0.05, conf));
  const swingNeg = lv.low < -20 && lv.high > 20;
  const variant = differential ? 'RS-485' : idleLow && swingNeg ? 'RS-232' : 'TTL';
  const fmtS = `${nbits}${par}${stop}`;
  const reasons = [`${good} valid frame(s), ${bad} framing/parity error(s) at ${Math.round(rate)} Bd ${fmtS}`];
  if (grid && snapped) { const meas = 1e9 / (grid.T * periodNs); reasons.push(`measured ${Math.round(meas)} Bd (${((meas / rate - 1) * 100).toFixed(1)} %), snapped to standard rate`); }
  if (printable >= 0.9) reasons.push('text is printable ASCII');
  if (idleLow) reasons.push('idle level is low (inverted / RS-232 polarity)');
  let partial = !!(truncated || leadCut);
  const nfr = 1 + nbits + (par !== 'N' ? 1 : 0) + stop;
  if (!partial && frames.length) { const tail = n - (frames[frames.length - 1].t + nfr * T); partial = tail < 2 * T; }
  const first = frames.length ? frames[0].t : 0;
  if (first < 2 * T && !leadCut) partial = true;
  const notes = [];
  if (partial) notes.push('record cuts the message: text may be incomplete');
  if (noteClock) notes.push('all pulses have the same width: looks like a clock or square wave, not UART data');
  if (noteConst) notes.push('decoded bytes are (almost) constant: looks like a clock, PWM or idle line, not UART data');
  if (bad) notes.push(`${bad} character(s) failed framing/parity and are not in the text`);
  const { packets, bits } = uartPackets(frames, T, nbits, par, stop, { idleChars });
  const res = makeResult('UART', conf, reasons, { variant: `${variant} ${fmtS}`, partial, notes, source, text,
    params: { baud: rate, bitNs: T * periodNs, format: fmtS, snapped, nFrames: good, errors: bad, idleLow, frameNs: T * periodNs * nfr, T, nbits, parity: par, stop }, packets, bits });
  res.frames = frames;
  return res;
}

export function crc16Modbus(bytes) {
  let crc = 0xffff;
  for (const b of bytes) { crc ^= b; for (let k = 0; k < 8; k++) crc = crc & 1 ? (crc >>> 1) ^ 0xa001 : crc >>> 1; }
  return crc;
}
export const MB_FUNCS = { 1: 'Read Coils', 2: 'Read Discrete Inputs', 3: 'Read Holding Registers', 4: 'Read Input Registers', 5: 'Write Single Coil', 6: 'Write Single Register', 7: 'Read Exception Status', 8: 'Diagnostics',
  11: 'Get Comm Event Counter', 12: 'Get Comm Event Log', 15: 'Write Multiple Coils', 16: 'Write Multiple Registers', 17: 'Report Server ID', 20: 'Read File Record', 21: 'Write File Record', 22: 'Mask Write Register', 23: 'Read/Write Multiple Registers', 24: 'Read FIFO Queue', 43: 'Encapsulated Interface' };
const EXC = { 1: 'illegal function', 2: 'illegal data address', 3: 'illegal data value', 4: 'server failure', 5: 'acknowledge', 6: 'server busy', 8: 'memory parity error', 10: 'gateway path unavailable', 11: 'gateway target failed' };
const mbFnOk = (f) => { const g = f & 0x7f; return (g >= 1 && g <= 8) || g === 11 || g === 12 || g === 15 || g === 16 || g === 17 || (g >= 20 && g <= 24) || g === 43 || (!(f & 0x80) && g >= 65 && g <= 110); };
export const mbFuncName = (f) => (f & 0x80 ? `Exception ${MB_FUNCS[f & 0x7f] || f & 0x7f}` : MB_FUNCS[f] || (f >= 65 && f <= 110 ? 'User function' : `Function ${f}`));

/** Characters of a UART decode become Modbus frames: a gap of two character times ends a frame. */
export function modbusPackets(frames, T, nfr) {
  const packets = [], chars = frames.filter((f) => f.ok), ct = nfr * T;
  let i = 0, plausN = 0, okN = 0;
  while (i < chars.length) {
    let j = i;
    while (j + 1 < chars.length && chars[j + 1].t - (chars[j].t + ct) < 2 * ct * 0.9) j++;
    const grp = chars.slice(i, j + 1), b = grp.map((f) => f.byte), cnt = b.length;
    const plaus = cnt >= 4 && b[0] <= 247 && mbFnOk(b[1]);
    let crcOk = false;
    const fields = [];
    if (plaus) {
      crcOk = crc16Modbus(b.slice(0, cnt - 2)) === (b[cnt - 2] | (b[cnt - 1] << 8));
      plausN++; if (crcOk) okN++;
    }
    grp.forEach((f, k) => {
      const s = f.t, e = f.t + ct;
      if (plaus && k === cnt - 2) fields.push(field('crc', 'CRC', s, grp[k + 1].t + ct, b[cnt - 2] | (b[cnt - 1] << 8), `${hexN(b[cnt - 2] | (b[cnt - 1] << 8), 4)}${crcOk ? ' ok' : ''}`, crcOk ? {} : { err: 'CRC mismatch' }));
      else if (plaus && k === cnt - 1) { /* part of the CRC field */ }
      else fields.push(field(plaus && k === 0 ? 'addr' : plaus && k === 1 ? 'func' : 'data', plaus && k === 0 ? 'Addr' : plaus && k === 1 ? 'Func' : 'Data', s, e, f.byte, hex2(f.byte)));
    });
    if (plaus) {
      const fn = b[1], desc = mbDescribe(b, cnt);
      packets.push(makePacket('modbus', fields, { bytes: b, addr: b[0], id: fn, summary: `addr ${b[0]} ${mbFuncName(fn)}${desc ? ` ${desc}` : ''}`, s: grp[0].t, e: grp[cnt - 1].t + ct }));
    } else packets.push(makePacket('modbus', fields, { bytes: b, summary: `noise ${b.map(hex2).join(' ')}`, errors: ['not a Modbus frame'], s: grp[0].t, e: grp[cnt - 1].t + ct }));
    i = j + 1;
  }
  return { packets, plausible: plausN, ok: okN };
}
function mbDescribe(b, cnt) {
  const fn = b[1], u16 = (o) => (b[o] << 8) | b[o + 1];
  if (fn & 0x80) return b.length >= 5 ? `code ${b[2]} (${EXC[b[2]] || 'exception'})` : '';
  if ([1, 2, 3, 4].includes(fn)) {
    if (cnt === 8) return `start ${u16(2)} count ${u16(4)}`;
    if (cnt >= 5 && b[2] === cnt - 5) return `${b[2]} byte(s): ${b.slice(3, cnt - 2).map(hex2).join(' ')}`;
  }
  if ((fn === 5 || fn === 6) && cnt === 8) return `reg ${u16(2)} = ${fn === 5 ? (u16(4) === 0xff00 ? 'ON' : 'OFF') : u16(4)}`;
  if ((fn === 15 || fn === 16) && cnt === 8) return `start ${u16(2)} count ${u16(4)}`;
  return '';
}

export function decodeModbus(prep, { source = 'ch1' } = {}) {
  const lv = prep.levels;
  if (!(lv.usable && lv.bimodal && prep.edges.t.length >= 6)) return null;
  const best = bestUart(prep, [[8, 'N', 1], [8, 'E', 1], [8, 'O', 1], [8, 'N', 2]]);
  if (!best || best.good < 4) return null;
  const { T, rate, snapped, inv, fmt, frames } = best, nfr = 1 + fmt[0] + (fmt[1] !== 'N' ? 1 : 0) + fmt[2];
  const { packets, plausible, ok } = modbusPackets(frames, T, nfr);
  if (!plausible) return null;
  const n = prep.n, last = frames[frames.length - 1];
  const cut = last && n - (last.t + nfr * T) < 2 * nfr * T;
  const plaus = packets.filter((p) => p.id !== undefined), total = plaus.length, bad = plaus.filter((p) => p.errors.length).length;
  let conf = ok ? 0.8 + 0.1 * Math.min(1, (ok - 1) * 0.5) + (snapped ? 0.05 : 0) : 0.35;
  conf -= 0.15 * bad / Math.max(total, 1);
  const reasons = [`${ok} of ${plausible} frame(s) with valid CRC-16 at ${Math.round(rate)} Bd ${fmt[0]}${fmt[1]}${fmt[2]}`];
  const bits = []; for (const f of frames) bits.push(...uartBits(f, T, fmt[0], fmt[1], fmt[2]));
  const res = makeResult('Modbus', Math.min(0.98, Math.max(0.05, conf)), reasons, { variant: `RTU ${Math.round(rate)} ${fmt[0]}${fmt[1]}${fmt[2]}`, partial: !!cut, source,
    notes: cut ? ['record ends inside a frame'] : [], params: { baud: rate, bitNs: T * prep.periodNs, T, format: `${fmt[0]}${fmt[1]}${fmt[2]}`, idleLow: inv, nOk: ok },
    packets, bits, text: packets.map((p) => p.bytes.map(hex2).join(' ')).join(' | ') });
  return res;
}

const linPidOk = (pid) => { const id = pid & 63, p0 = (id ^ (id >> 1) ^ (id >> 2) ^ (id >> 4)) & 1, p1 = ((id >> 1) ^ (id >> 3) ^ (id >> 4) ^ (id >> 5)) & 1 ? 0 : 1; return ((pid >> 6) & 1) === p0 && ((pid >> 7) & 1) === p1; };
export function linChecksum(data, init = 0) { let s = init; for (const d of data) { s += d; if (s > 255) s -= 255; } return ~s & 255; }
export const linPid = (id) => { const p0 = (id ^ (id >> 1) ^ (id >> 2) ^ (id >> 4)) & 1, p1 = ((id >> 1) ^ (id >> 3) ^ (id >> 4) ^ (id >> 5)) & 1 ? 0 : 1; return (id & 63) | (p0 << 6) | (p1 << 7); };

function linScan(w, n, idle) {
  // w: wave with idle level `idle` (true = high); edge k switches to the level (init ^ (k+1)&1)
  const t = w.t, after = (k) => w.init !== !!((k + 1) & 1);
  const frames = [];
  for (let k = 0; k + 11 < t.length; k++) {
    if (after(k) === idle) continue;                    // the break starts with an edge to the dominant level
    const brk = t[k + 1] - t[k], dl = t[k + 2] - t[k + 1], s = t[k + 2], T = (t[k + 10] - s) / 8;
    if (T < 3 || brk < 10 * T || brk > 40 * T || dl < T / 2 || dl > 8 * T) continue;
    let fit = true;
    for (let i = 0; i < 5 && fit; i++) {
      const a = t[k + 2 + 2 * i] - (s + 2 * i * T), b2 = t[k + 3 + 2 * i] - (s + (2 * i + 1) * T);
      if (Math.abs(a) > 0.3 * T || Math.abs(b2) > 0.3 * T) fit = false;
    }
    if (!fit) continue;
    const chars = [];
    let end = s + 10 * T, kk = w.edgeAfter(s + 9 * T + T / 2);
    while (chars.length < 10) {
      while (kk >= 0 && kk < t.length && after(kk) === idle) kk++;
      if (kk < 0 || kk >= t.length) break;
      const t0 = t[kk];
      if (t0 - end > (chars.length === 0 ? 10 : 8) * T || t0 + 10 * T > n + T / 2) break;
      const f = linChar(w, T, t0, idle);
      chars.push(f); end = t0 + 10 * T; kk = w.edgeAfter(end - T / 2);
      if (kk < 0) break;
    }
    frames.push({ k, tBreak: t[k], tBreakEnd: t[k + 1], tSync: s, T, brk, chars, end });
    while (k + 1 < t.length && t[k + 1] < end) k++;
  }
  return frames;
}
function linChar(w, T, ts, idle) {
  let val = 0, framing = false;
  const lv = (x) => w.level(x) === idle;
  if (lv(ts + T / 2)) framing = true;
  const bits = [];
  for (let i = 0; i < 8; i++) { const b = lv(ts + (1 + i + 0.5) * T) ? 1 : 0; bits.push(b); val |= b << i; }
  if (!lv(ts + 9.5 * T)) framing = true;
  return { t: ts, byte: val, framing, bits };
}

export function decodeLin(prep, { source = 'ch1' } = {}) {
  const lv = prep.levels;
  if (!(lv.usable && lv.bimodal && prep.edges.t.length >= 12)) return null;
  const n = prep.n;
  let best = null;
  for (const inv of [false, true]) {
    const w = inv ? prep.wave.inverted() : prep.wave;
    const fr = linScan(w, n, true);
    if (fr.length && (!best || fr.length > best.fr.length)) best = { fr, inv };
    if (best && !inv) break;
  }
  if (!best) return null;
  const packets = [], bits = []; let okN = 0, rateSum = 0;
  for (const f of best.fr) {
    const T = f.T, ch = f.chars, fields = [], errs = [];
    fields.push(field('brk', 'Break', f.tBreak, f.tSync, Math.round(f.brk / T), `${(f.brk / T).toFixed(1)} bit`));
    fields.push(field('sync', 'Sync', f.tSync, f.tSync + 10 * T, 0x55, '55'));
    bits.push(bit(f.tBreak, f.tBreakEnd, 0, 'start'), bit(f.tBreakEnd, f.tSync, 1, 'stop'));
    for (let i = 0; i < 8; i++) bits.push(bit(f.tSync + (1 + i) * T, f.tSync + (2 + i) * T, (0x55 >> i) & 1, 'sync'));
    const pidOk = ch.length ? linPidOk(ch[0].byte) : false;
    const d = ch.map((c) => c.byte), nd = ch.length - 2;
    let chk = 0;
    if (ch.length >= 3) chk = linChecksum(d.slice(1, 1 + nd), 0) === d[ch.length - 1] ? 1 : linChecksum(d.slice(1, 1 + nd), d[0]) === d[ch.length - 1] ? 2 : 3;
    ch.forEach((c, i) => {
      const kind = i === 0 ? 'pid' : (i === ch.length - 1 && ch.length >= 3) ? 'chk' : 'data';
      let extra = {};
      if (c.framing) extra = { err: 'framing error' };
      if (kind === 'pid' && !pidOk) extra = { err: 'PID parity error' };
      if (kind === 'chk') extra = chk === 3 ? { err: 'checksum error' } : {};
      fields.push(field(kind, kind === 'pid' ? 'PID' : kind === 'chk' ? 'Checksum' : `Data${i - 1}`, c.t, c.t + 10 * T, c.byte, kind === 'pid' ? `${hex2(c.byte)} (id ${c.byte & 63})` : hex2(c.byte), extra));
      bits.push(bit(c.t, c.t + T, 0, 'start'));
      c.bits.forEach((v, j) => bits.push(bit(c.t + (1 + j) * T, c.t + (2 + j) * T, v, 'data')));
      bits.push(bit(c.t + 9 * T, c.t + 10 * T, 1, 'stop'));
    });
    if (ch.length >= 3 && chk !== 3 && pidOk && !ch.some((c) => c.framing)) okN++;
    rateSum += 1e9 / (T * prep.periodNs);
    packets.push(makePacket('lin', fields, { bytes: d, id: ch.length ? ch[0].byte & 63 : null, errors: errs, summary: `id 0x${hex2(ch.length ? ch[0].byte & 63 : 0)}${nd > 0 ? `: ${d.slice(1, 1 + nd).map(hex2).join(' ')}` : ''}${chk === 1 ? ' (classic checksum)' : ''}`, s: f.tBreak, e: f.end }));
  }
  const rate = rateSum / best.fr.length, snapped = snapRate(rate, [2400, 9600, 10417, 19200, 20000], 0.04);
  const conf = 0.45 + 0.4 * (okN / best.fr.length) + (snapped ? 0.1 : 0) + (best.fr.length >= 2 ? 0.05 : 0);
  const lastEnd = best.fr[best.fr.length - 1].end;
  const partial = best.fr.some((f) => f.chars.length < 3) || lastEnd > n - 2;
  return makeResult('LIN', Math.min(0.98, conf), [`${best.fr.length} frame(s) with break, sync 0x55 and protected identifier at ${Math.round(snapped || rate)} bit/s`, `${okN} with valid PID parity and checksum`],
    { variant: `${Math.round(snapped || rate)} bit/s`, partial, notes: partial ? ['record cuts the last frame'] : [], source, params: { baud: snapped || rate, bitNs: 1e9 / (snapped || rate), idleLow: best.inv, nOk: okN }, packets, bits,
      text: packets.map((p) => p.summary).join('; ') });
}
