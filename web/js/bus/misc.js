// DMX512, WS2812 / SK6812 and 1-Wire. Ports of tools/analysis/dmx.py, ws2812.py and onewire.py.
import { median, mean, std } from './sigprep.js';
import { decodeStream } from './uart.js';
import { field, bit, makeResult, makePacket, hex2 } from './common.js';

const DMX_BIT_NS = 4000;
export function decodeDmx(prep, { source = 'ch1', differential = false } = {}) {
  const lv = prep.levels, periodNs = prep.periodNs;
  if (!(lv.usable && lv.bimodal) || periodNs > 1300) return null;
  const w = prep.wave, n = prep.n, T = DMX_BIT_NS / periodNs, breaks = [];
  for (const [a, b, lvl] of w.runs()) { if (lvl) continue; if ((b - a) * periodNs / 1e3 >= 40) breaks.push([a, b, a === 0]); }
  const frames = [];
  breaks.forEach(([a, b, cut], i) => {
    const brkUs = (b - a) * periodNs / 1e3;
    if (b >= n) { frames.push({ tBreak: cut ? null : a, a, b, breakUs: brkUs, mabUs: null, startCode: null, slots: [], chars: [], complete: false, errors: 0, breakCut: cut }); return; }
    const k = w.edgeAfter(b + 0.01, false), mabEnd = k >= 0 ? w.t[k] : n, mabUs = (mabEnd - b) * periodNs / 1e3;
    const tNext = i + 1 < breaks.length ? breaks[i + 1][0] : n;
    const { frames: fr } = decodeStream(w, T, n, 8, 'N', 2, b, tNext);
    const ok = fr.filter((f) => f.ok), data = ok.map((f) => f.byte);
    frames.push({ tBreak: cut ? null : a, a, b, breakUs: brkUs, mabUs, startCode: data.length ? data[0] : null, slots: data.slice(1), chars: ok, errors: fr.length - ok.length, complete: i + 1 < breaks.length, breakCut: cut });
  });
  if (!frames.length) {
    const { frames: fr } = decodeStream(w, T, n, 8, 'N', 2), good = fr.filter((f) => f.ok);
    if (good.length >= 3 && good.length / Math.max(fr.length, 1) > 0.9) {
      return makeResult('DMX512', good.length >= 8 ? 0.5 : 0.45, [`${good.length} slots at 250 kBd 8N2 but no break in the record`], { variant: '(slots only)', partial: true, notes: ['record lies inside a frame: no break / start code seen'], source,
        params: { bitNs: DMX_BIT_NS, slots: good.map((f) => f.byte) }, packets: dmxPackets(frames, T, fr), bits: [] });
    }
    return null;
  }
  const full = frames.filter((f) => f.startCode !== null);
  if (!full.length) {
    const f0 = frames[0];
    return makeResult('DMX512', 0.3, [`space of >= ${Math.round(f0.breakUs)} us (DMX break is >= 88 us), no data after it in the record`], { partial: true, notes: ['break seen but the record ends before the start code'], source, params: { bitNs: DMX_BIT_NS, breakUs: f0.breakUs } });
  }
  const f = full[0], okBreak = f.breakUs !== null && f.breakUs >= 88, okMab = f.mabUs !== null && f.mabUs >= 8;
  let conf = 0.55 + (okBreak ? 0.15 : 0) + (okMab ? 0.1 : 0) + (f.errors === 0 ? 0.1 : 0) + (f.slots.length >= 3 ? 0.05 : 0);
  if (!okBreak && !f.breakCut) conf -= 0.3;
  if (f.errors > Math.max(1, Math.floor(f.slots.length / 4))) conf -= 0.3;
  if (f.slots.length < 3) conf = Math.min(conf, 0.35);
  const reasons = [`break ${Math.round(f.breakUs)} us, MAB ${f.mabUs.toFixed(1)} us, start code 0x${hex2(f.startCode)}, ${f.slots.length} slot(s) at 250 kBd 8N2`];
  if (!okBreak) reasons.push('break shorter than 88 us (out of spec)');
  if (!okMab) reasons.push('mark after break shorter than 8 us (out of spec)');
  const partial = !f.complete || f.breakCut, notes = [];
  if (partial) notes.push(`record ends after ${f.slots.length} slot(s): a full universe needs several records (the Universe view collects them)`);
  const packets = dmxPackets(frames, T), bits = [];
  for (const p of packets) for (const c of p.chars || []) { bits.push(bit(c.t, c.t + T, 0, 'start')); c.bits.forEach((v, i) => bits.push(bit(c.t + (1 + i) * T, c.t + (2 + i) * T, v, 'data'))); bits.push(bit(c.t + 9 * T, c.t + 11 * T, 1, 'stop')); }
  return makeResult('DMX512', Math.min(0.98, Math.max(0.05, conf)), reasons, { variant: '250k 8N2', partial, notes, source,
    params: { bitNs: DMX_BIT_NS, breakUs: f.breakUs, mabUs: f.mabUs, startCode: f.startCode, nSlots: f.slots.length, slots: f.slots, baud: 250000, T }, packets, bits,
    text: `SC ${hex2(f.startCode)}: ${f.slots.slice(0, 24).join(' ')}${f.slots.length > 24 ? ' ...' : ''}` });
}
function dmxPackets(frames, T, plain = null) {
  if (plain) {
    const good = plain.filter((f) => f.ok);
    return [makePacket('dmx', good.map((c, i) => field('slot', `Slot${i}`, c.t, c.t + 11 * T, c.byte, String(c.byte))), { bytes: good.map((c) => c.byte), summary: `${good.length} slots (no break)`, partial: true })];
  }
  return frames.filter((f) => f.startCode !== null).map((f) => {
    const fields = [field('brk', 'Break', f.a, f.b, Math.round(f.breakUs), `${Math.round(f.breakUs)} us`, f.breakUs < 88 && !f.breakCut ? { warn: 'shorter than 88 us' } : {}), field('mab', 'MAB', f.b, f.b + (f.mabUs || 0) * 1e3 / DMX_BIT_NS * T, Math.round(f.mabUs), `${f.mabUs.toFixed(1)} us`)];
    f.chars.forEach((c, i) => fields.push(field(i === 0 ? 'sc' : 'slot', i === 0 ? 'SC' : `Slot ${i}`, c.t, c.t + 11 * T, c.byte, i === 0 ? hex2(c.byte) : String(c.byte))));
    const p = makePacket('dmx', fields, { bytes: [f.startCode, ...f.slots], summary: `SC ${hex2(f.startCode)}, ${f.slots.length} slots`, partial: !f.complete, s: f.a });
    p.chars = f.chars; p.slots = f.slots; p.startCode = f.startCode;
    return p;
  });
}

export const LED_ORDERS = ['GRB', 'RGB', 'BRG', 'GBR', 'RBG', 'BGR', 'GRBW', 'RGBW'];
/** Pixels from raw bytes: order GRB.. (3 bytes) or GRBW (4 bytes). Returns [{r,g,b,w}]. */
export function ledPixels(bytes, order = 'GRB') {
  const per = order.length, out = [];
  for (let i = 0; i + per <= bytes.length; i += per) {
    const px = { r: 0, g: 0, b: 0, w: 0 };
    for (let k = 0; k < per; k++) px[order[k].toLowerCase()] = bytes[i + k];
    out.push(px);
  }
  return out;
}
export function decodeWs2812(prep, { source = 'ch1', order = 'GRB' } = {}) {
  const lv = prep.levels, periodNs = prep.periodNs;
  if (!(lv.usable && lv.bimodal && prep.edges.t.length >= 6)) return null;
  let w = prep.wave;
  const lng = w.runs().reduce((m, r) => (r[1] - r[0] > m[1] - m[0] ? r : m));
  if (lng[2]) w = w.inverted();
  const rt = w.risingTimes(), ft = w.fallingTimes();
  if (rt.length < 4) return null;
  const n = prep.n, bitsT = [], highs = [], periods = [];
  for (let i = 0; i < rt.length; i++) {
    const f = ft.find((x) => x > rt[i]);
    if (f === undefined) break;
    const nxt = i + 1 < rt.length ? rt[i + 1] : null;
    if (nxt !== null && nxt < f) continue;
    bitsT.push(rt[i]); highs.push((f - rt[i]) * periodNs); periods.push(nxt !== null ? (nxt - rt[i]) * periodNs : null);
  }
  if (highs.length < 4) return null;
  const inb = periods.filter((p) => p !== null && p < 4000);
  if (inb.length < 3) return null;
  const P = median(inb), in800 = Math.abs(P - 1250) / 1250 < 0.2, in400 = Math.abs(P - 2500) / 2500 < 0.2, thr = 0.48 * P;
  const isOne = highs.map((h) => h > thr), h0 = highs.filter((_, i) => !isOne[i]), h1 = highs.filter((_, i) => isOne[i]);
  let sc = 0; const reasons = [];
  if (in800 || in400) { sc += 0.35; reasons.push(`bit period ${Math.round(P)} ns (${in800 ? '800' : '400'} kHz)`); }
  if (mean(highs.map((h) => (h > 0.2 * P && h < 0.8 * P ? 1 : 0))) > 0.9) sc += 0.2;
  const fine0 = !h0.length || Math.abs(median(h0) - 0.32 * P) < 0.09 * P, fine1 = !h1.length || Math.abs(median(h1) - 0.64 * P) < 0.09 * P;
  if (fine0 && fine1) { sc += 0.2; reasons.push(`high times ${[h0, h1].filter((v) => v.length).map((v) => `${Math.round(median(v))} ns`).join(', ')}`); }
  if (h0.length && h1.length) { const ratio = median(h1) / median(h0); if (ratio >= 1.6 && ratio <= 2.6) { sc += 0.1; reasons.push(`two high-time clusters, ratio ${ratio.toFixed(1)}`); } }
  const gaps = [];
  for (let i = 0; i + 1 < bitsT.length; i++) { const fp = ft.find((x) => x > bitsT[i]); gaps.push((bitsT[i + 1] - fp) * periodNs / 1e3); }
  const cut = []; gaps.forEach((g, i) => { if (g >= 50) cut.push(i); });
  if (cut.length) { sc += 0.1; reasons.push('reset gap >= 50 us seen'); }
  if (sc < 0.4) return null;
  const starts = [0, ...cut.map((c) => c + 1)], ends = [...cut.map((c) => c + 1), bitsT.length];
  const firstGap = bitsT[0] * periodNs / 1e3, lastF = ft.find((x) => x > bitsT[bitsT.length - 1]), lastGap = (lastF !== undefined ? n - lastF : 0) * periodNs / 1e3;
  const frames = [], bitsOut = [];
  starts.forEach((s, si) => {
    const e = ends[si], bs = isOne.slice(s, e).map(Number), aligned = si > 0 || firstGap >= 50, complete = si < starts.length - 1 || lastGap >= 50;
    const nb = Math.floor(bs.length / 8) * 8, bytes = [];
    for (let j = 0; j < nb; j += 8) { let v = 0; for (let k = 0; k < 8; k++) v = (v << 1) | bs[j + k]; bytes.push(v); }
    for (let j = 0; j < bs.length; j++) bitsOut.push(bit(bitsT[s + j], bitsT[s + j] + P / periodNs, bs[j], 'data'));
    frames.push({ t: bitsT[s], tEnd: e < bitsT.length ? bitsT[e - 1] + P / periodNs : bitsT[bitsT.length - 1] + P / periodNs, bits: bs, bytes, aligned, complete, leftover: bs.length % 8, tBits: bitsT.slice(s, e), bitSamples: P / periodNs });
  });
  const proto = in800 ? 'WS2812' : in400 ? 'WS2811 400k' : 'WS2812-like';
  const packets = frames.map((f, i) => ledPacket(f, order, i));
  const npix = packets.reduce((a, p) => a + p.pixels.length, 0), partial = frames.some((f) => !(f.aligned && f.complete) || f.bits.length % (order.length * 8));
  const notes = [];
  if (partial) notes.push('record does not cover a whole frame: pixel list is a window' + (frames.some((f) => !f.aligned) ? ' (start unknown, colour channels may be shifted)' : ''));
  return makeResult('WS2812', Math.min(0.98, sc), reasons, { variant: proto, partial, notes, source, params: { bitNs: P, bitPeriodNs: P, nPixels: npix, order, t0hNs: h0.length ? median(h0) : null, t1hNs: h1.length ? median(h1) : null, frames }, packets, bits: bitsOut,
    text: `${npix} LED(s): ${packets.flatMap((p) => p.pixels.slice(0, 16)).map((p) => `#${hex2(p.r)}${hex2(p.g)}${hex2(p.b)}`).join(' ')}` });
}
export function ledPacket(f, order, idx = 0) {
  const per = order.length, px = ledPixels(f.bytes, order);
  const fields = px.map((p, i) => field('pixel', `LED ${i}`, f.tBits[i * per * 8], f.tBits[Math.min(f.tBits.length - 1, (i + 1) * per * 8 - 1)] + f.bitSamples, (p.r << 16) | (p.g << 8) | p.b, `#${hex2(p.r)}${hex2(p.g)}${hex2(p.b)}${per === 4 ? hex2(p.w) : ''}`, { color: p }));
  const p = makePacket('ws2812', fields.length ? fields : [field('pixel', 'frame', f.t, f.tEnd, 0, `${f.bits.length} bit(s)`)], { bytes: f.bytes, partial: !(f.aligned && f.complete), s: f.t, e: f.tEnd,
    errors: f.bits.length % (per * 8) ? [`${f.bits.length % (per * 8)} stray bit(s)`] : [], summary: `${px.length} LED(s)${f.aligned ? '' : ', start unknown'}` });
  p.pixels = px; p.frameIdx = idx;
  return p;
}

export const OW_CMDS = { 0x33: 'READ ROM', 0x55: 'MATCH ROM', 0xcc: 'SKIP ROM', 0xf0: 'SEARCH ROM', 0xec: 'ALARM SEARCH', 0x44: 'CONVERT T', 0xbe: 'READ SCRATCHPAD', 0x4e: 'WRITE SCRATCHPAD', 0x48: 'COPY SCRATCHPAD', 0xb8: 'RECALL E2', 0xb4: 'READ POWER' };
export const OW_FAMILY = { 0x10: 'DS18S20', 0x22: 'DS1822', 0x28: 'DS18B20', 0x01: 'DS1990A', 0x3b: 'DS1825', 0x26: 'DS2438' };
export function crc8Maxim(bytes) { let crc = 0; for (const b of bytes) { let x = b; for (let i = 0; i < 8; i++) { const mix = (crc ^ x) & 1; crc >>= 1; if (mix) crc ^= 0x8c; x >>= 1; } } return crc; }

export function decodeOneWire(prep, { source = 'ch1' } = {}) {
  const lv = prep.levels, periodNs = prep.periodNs;
  if (!(lv.usable && lv.bimodal && prep.edges.t.length >= 2) || periodNs > 8000) return null;
  const w = prep.wave, n = prep.n, us = (s) => s * periodNs / 1e3;
  const lows = w.runs().filter((r) => !r[2]).map((r) => [r[0], r[1]]);
  let reset = null;
  for (const [a, b] of lows) if (b < n && us(b - a) >= 400 && us(b - a) <= 1100) { reset = [a, b]; break; }
  let presence = null, presenceSpec = false, start = 0;
  if (reset) {
    const rb = reset[1]; start = rb;
    for (const [a, b] of lows) if (a >= rb && us(a - rb) < 100 && us(b - a) >= 15 && us(b - a) <= 300) { presenceSpec = us(a - rb) >= 15 && us(a - rb) <= 60 && us(b - a) >= 60 && us(b - a) <= 240; presence = [a, b]; start = b; break; }
  }
  const slots = lows.filter(([a, b]) => a >= start && b < n && us(b - a) < 200 && us(b - a) >= 0.8);
  if (!reset && slots.length < 8) return null;
  const seq = slots.map(([a, b]) => ({ a, b, v: us(b - a) < 16 ? 1 : 0, d: us(b - a) }));
  if (seq.length < 2 && !reset) return null;
  const bytes = [], byteRange = [];
  for (let i = 0; i + 8 <= seq.length; i += 8) { let v = 0; for (let k = 0; k < 8; k++) v |= seq[i + k].v << k; bytes.push(v); byteRange.push([seq[i].a, seq[i + 7].b + 0]); }
  let clustersOk = false;
  if (seq.length) { const ones = seq.filter((s) => s.v).map((s) => s.d), zeros = seq.filter((s) => !s.v).map((s) => s.d); clustersOk = (!ones.length || Math.max(...ones) < 16) && (!zeros.length || Math.min(...zeros) >= 20); }
  let sc = (reset ? 0.4 : 0) + (presence ? 0.15 : 0) + (clustersOk && seq.length >= 8 ? 0.3 : 0) + (bytes.length ? 0.1 : 0) + (presenceSpec ? 0.1 : 0);
  let gridOk = false;
  if (!reset && slots.length >= 12) {
    const dd = slots.slice(1).map((s, i) => us(s[0] - slots[i][0])), med = median(dd);
    gridOk = med >= 60 && med <= 95 && mean(dd.map((d) => (Math.abs(d - med) < 0.1 * med ? 1 : 0))) >= 0.9;
    if (gridOk && clustersOk && new Set(seq.map((s) => s.v)).size === 2) sc = 0.6 + (bytes.length && OW_CMDS[bytes[0]] ? 0.1 : 0);
  }
  if (seq.length < 8 && !presence) sc = Math.min(sc, 0.45);
  if (bytes.length >= 4 && Math.max(...[...new Set(bytes)].map((v) => bytes.filter((b) => b === v).length)) >= 0.6 * bytes.length) sc = Math.min(sc, 0.3);
  if (bytes.length >= 4 && new Set(bytes).size <= Math.floor(bytes.length / 3)) sc = Math.min(sc, 0.3);
  if (bytes.length >= 2 && new Set(bytes).size === 1) sc = Math.min(sc, 0.3);
  if (!presence && !gridOk) sc = Math.min(sc, 0.5);
  if (!reset && !gridOk) sc = Math.min(sc, 0.3);
  if (sc < 0.25) return null;
  const reasons = [];
  if (reset) reasons.push(`reset pulse ${Math.round(us(reset[1] - reset[0]))} us${presence ? `, presence ${Math.round(us(presence[1] - presence[0]))} us` : ', no presence pulse'}`);
  reasons.push(`${seq.length} time slot(s), ${bytes.length} byte(s)`);
  const packets = [], bits = [];
  if (reset) {
    const fields = [field('reset', 'Reset', reset[0], reset[1], 1, `${Math.round(us(reset[1] - reset[0]))} us`)];
    if (presence) fields.push(field('presence', 'Presence', presence[0], presence[1], 1, `${Math.round(us(presence[1] - presence[0]))} us`));
    packets.push(makePacket('1wire', fields, { summary: presence ? 'reset + presence' : 'reset, no presence', bytes: [], s: reset[0], e: presence ? presence[1] : reset[1], errors: presence ? [] : ['no presence pulse'] }));
  }
  // byte stream: ROM command then data, split into transactions by function
  if (bytes.length) {
    const fields = bytes.map((v, i) => field(i === 0 && OW_CMDS[v] ? 'cmd' : 'data', i === 0 && OW_CMDS[v] ? 'Cmd' : `Byte${i}`, byteRange[i][0], byteRange[i][1], v, i === 0 && OW_CMDS[v] ? `${hex2(v)} ${OW_CMDS[v]}` : hex2(v)));
    const rom = bytes[0] === 0x33 && bytes.length >= 9 ? bytes.slice(1, 9) : null;
    const errors = rom && crc8Maxim(rom.slice(0, 7)) !== rom[7] ? ['ROM CRC-8 mismatch'] : [];
    const p = makePacket('1wire', fields, { bytes, errors, summary: `${bytes.map(hex2).join(' ')}${OW_CMDS[bytes[0]] ? `  (${OW_CMDS[bytes[0]]})` : ''}`, s: byteRange[0][0], e: byteRange[byteRange.length - 1][1], partial: seq.length % 8 !== 0 });
    if (rom) { p.rom = rom; p.family = OW_FAMILY[rom[0]] || `family 0x${hex2(rom[0])}`; p.summary += `  ROM ${rom.map(hex2).join(' ')} ${p.family}`; }
    packets.push(p);
  }
  for (const s of seq) bits.push(bit(s.a, s.b, s.v, 'data'));
  const leftover = seq.length % 8;
  const partial = !!(!reset || leftover || (seq.length && us(n - seq[seq.length - 1].a) < 120));
  return makeResult('1-Wire', Math.min(0.9, sc), reasons, { partial, notes: reset ? [] : ['record does not start with a reset: slot alignment assumed'], source, params: { bitNs: 70e3 / 8, nBytes: bytes.length, bytes, reset: !!reset },
    packets, bits, text: bytes.map(hex2).join(' ') + (OW_CMDS[bytes[0]] ? `  (${OW_CMDS[bytes[0]]})` : '') });
}
export { std };
