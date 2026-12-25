// Automatic bus recognition: every decoder runs on the available channels and the candidates are ranked (port of tools/analysis/buses.py,
// extended by CAN FD, LIN and Modbus). Pure functions.
import { prepare, diffWave } from './sigprep.js';
import { decodeUart, decodeModbus, decodeLin } from './uart.js';
import { decodeCan } from './can.js';
import { decodeI2c, decodeSpi } from './i2cspi.js';
import { decodeDmx, decodeWs2812, decodeOneWire } from './misc.js';

export const MIN_CONF = 0.15;
export const PROTOCOLS = ['UART', 'I2C', 'SPI', 'CAN', 'CAN FD', 'LIN', 'Modbus', 'DMX512', 'WS2812', '1-Wire'];
const SPECIFIC = new Set(['CAN', 'CAN FD', 'WS2812', 'DMX512', 'I2C', 'SPI', '1-Wire', 'LIN', 'Modbus']);

const safe = (fn) => { try { return fn(); } catch (e) { console.error('decoder failed:', e); return null; } };

function correlation(a, b) {
  const n = a.length; let ma = 0, mb = 0;
  for (let i = 0; i < n; i++) { ma += a[i]; mb += b[i]; }
  ma /= n; mb /= n;
  let sa = 0, sb = 0, sab = 0;
  for (let i = 0; i < n; i++) { const x = a[i] - ma, y = b[i] - mb; sa += x * x; sb += y * y; sab += x * y; }
  if (sa < 1e-9 || sb < 1e-9) return 0;
  return sab / Math.sqrt(sa * sb);
}

function dominance(out) {
  const strong = { ch1: [], ch2: [] };
  for (const [key, list] of Object.entries(out)) for (const r of list) if (SPECIFIC.has(r.protocol) && r.confidence >= 0.8) for (const ch of key === 'pair' ? ['ch1', 'ch2'] : [key]) strong[ch].push(r);
  for (const [key, list] of Object.entries(out)) {
    const chs = key === 'pair' ? ['ch1', 'ch2'] : [key], others = chs.flatMap((c) => strong[c]);
    for (const r of list) {
      if (r.protocol === 'UART' && others.length && !others.includes(r)) { r.confidence *= 0.4; r.notes.push(`derated: ${others[0].protocol} explains this signal better`); }
      if ((r.protocol === 'SPI' || r.protocol === 'I2C') && key === 'pair' && ['CAN', 'CAN FD', 'WS2812', 'DMX512', '1-Wire', 'LIN', 'Modbus'].some((p) => ['ch1', 'ch2'].some((c) => strong[c].some((o) => o.protocol === p)))) {
        r.confidence *= 0.5; r.notes.push('derated: a single-channel bus explains the data');
      }
      if (r.protocol === 'SPI' && others.some((o) => o.protocol === 'I2C')) { r.confidence *= 0.6; r.notes.push('derated: I2C explains this signal better'); }
      if (r.protocol === 'CAN' && others.some((o) => o.protocol === 'CAN FD' && o !== r)) { r.confidence *= 0.3; r.notes.push('derated: CAN FD explains this signal better'); }
    }
  }
}

/** Runs the decoders. counts1 / counts2: Int8Array or null. Returns {ch1: [], ch2: [], pair: []} (Results sorted by confidence) and `all`. */
export function detectBuses(counts1, counts2, periodNs, { minConf = MIN_CONF, only = null, uart = {}, ws = {} } = {}) {
  const out = { ch1: [], ch2: [], pair: [] }, preps = {};
  const want = (p) => !only || only === p;
  for (const [name, x] of [['ch1', counts1], ['ch2', counts2]]) {
    if (!x) continue;
    const p = preps[name] = prepare(x, periodNs);
    const res = [];
    if (want('UART')) res.push(safe(() => decodeUart(p, { source: name, ...uart })));
    if (want('CAN')) res.push(safe(() => decodeCan(p, { source: name })));
    if (want('CAN FD')) res.push(safe(() => decodeCan(p, { source: name, fd: true })));
    if (want('LIN')) res.push(safe(() => decodeLin(p, { source: name })));
    if (want('Modbus')) res.push(safe(() => decodeModbus(p, { source: name })));
    if (want('WS2812')) res.push(safe(() => decodeWs2812(p, { source: name, ...ws })));
    if (want('DMX512')) res.push(safe(() => decodeDmx(p, { source: name })));
    if (want('1-Wire')) res.push(safe(() => decodeOneWire(p, { source: name })));
    out[name] = res.filter((r) => r && r.confidence >= minConf);
  }
  if (counts1 && counts2) {
    const corr = correlation(counts1, counts2), pair = [];
    if (want('I2C')) pair.push(safe(() => decodeI2c(preps.ch1, preps.ch2)));
    if (want('SPI')) pair.push(safe(() => decodeSpi(preps.ch1, preps.ch2)));
    if (corr < -0.6) {
      const d = diffWave(counts2, counts1), dd = diffWave(counts1, counts2);   // CAN_L - CAN_H: recessive high; A - B: mark high
      const pd = prepare(d, periodNs), pdd = prepare(dd, periodNs);
      if (want('CAN')) pair.push(safe(() => decodeCan(pd, { source: 'pair', differential: true })));
      if (want('CAN FD')) pair.push(safe(() => decodeCan(pd, { source: 'pair', differential: true, fd: true })));
      if (want('UART')) pair.push(safe(() => decodeUart(pdd, { source: 'pair', differential: true, ...uart })));
      if (want('DMX512')) pair.push(safe(() => decodeDmx(pdd, { source: 'pair', differential: true })));
      if (want('Modbus')) pair.push(safe(() => decodeModbus(pdd, { source: 'pair' })));
    }
    out.pair = pair.filter((r) => r && r.confidence >= minConf).map((r) => { r.source = 'pair'; return r; });
  }
  // the same signal on both channels (a single-wire bus probed twice): list it once
  out.ch2 = out.ch2.filter((r) => {
    const twin = out.ch1.find((q) => q.protocol === r.protocol && q.text === r.text && q.packets.length === r.packets.length);
    if (twin) twin.notes.push('the same data is on CH2'); return !twin;
  });
  dominance(out);
  const rank = (a, b) => b.confidence - a.confidence || (a.source === 'pair' ? -1 : 0) - (b.source === 'pair' ? -1 : 0);   // equal: the differential reading of a CAN pair wins
  for (const k of Object.keys(out)) out[k].sort(rank);
  const all = Object.values(out).flat().sort(rank);
  return { ...out, all, best: all[0] || null, preps };
}

/** Decode of one frame (the app's record): auto or a forced protocol; channel: 'auto' | 'ch1' | 'ch2'. */
export function decodeFrame(frame, { protocol = 'auto', channel = 'auto', minConf = MIN_CONF, ...rest } = {}) {
  const c1 = channel === 'ch2' ? null : frame.ch[0].counts, c2 = channel === 'ch1' ? null : frame.ch[1].counts;
  const periodNs = frame.dt * 1e9;
  const r = detectBuses(c1, c2, periodNs, { minConf: protocol === 'auto' ? minConf : 0, only: protocol === 'auto' ? null : protocol, ...rest });
  if (channel !== 'auto') for (const x of r.all) x.source = channel;
  return r;
}
