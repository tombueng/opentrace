// Signal sources of the built-in simulator: periodic waveforms in volts as a function of the time u inside one period of the source.
// Both channels of a source share the same clock (one period, one time axis), as the two channels of the scope share one sample clock.
// Pure functions (no DOM, no link); sim.js samples them with the time base, trigger level and slope of the simulated scope.

import { MEDIA_SOURCES } from './media/mediasources.js';

const lerp = (a, b, t) => a + (b - a) * t;

/** CAN CRC-15 (polynomial 0x4599) over a bit list. */
export function crc15(bits) {
  let crc = 0;
  for (const b of bits) { const top = ((crc >> 14) & 1) ^ b; crc = (crc << 1) & 0x7fff; if (top) crc ^= 0x4599; }
  return crc;
}

const toBits = (v, n) => Array.from({ length: n }, (_, i) => (v >> (n - 1 - i)) & 1);

/** Bits (0 dominant, 1 recessive) of one CAN 2.0A data frame with stuffing, ACK slot answered, EOF and intermission. */
export function canFrameBits(id, data, { badCrc = false } = {}) {
  const raw = [0, ...toBits(id, 11), 0, 0, 0, ...toBits(data.length, 4)];
  for (const d of data) raw.push(...toBits(d, 8));
  raw.push(...toBits(crc15(raw) ^ (badCrc ? 0x0101 : 0), 15));
  const out = [];
  let run = 0, last = -1;
  for (const b of raw) {
    out.push(b);
    run = b === last ? run + 1 : 1; last = b;
    if (run === 5) { out.push(1 - b); last = 1 - b; run = 1; }
  }
  out.push(1, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1);   // CRC delimiter, ACK slot (dominant), ACK delimiter, EOF (7), intermission (3)
  return out;
}

/** UART 8N1 bits of a text starting at bit `start` of an idle (1) line of length n. */
export function uartBits(text, start, n) {
  const b = new Array(n).fill(1);
  let p = start;
  for (const ch of text) { b[p++] = 0; for (let i = 0; i < 8; i++) b[p++] = (ch.charCodeAt(0) >> i) & 1; b[p++] = 1; }
  return b;
}

// a bit stream as a waveform: value of level(bit) with linear ramps of length tr after each change
function bitWave(bits, tb, tr, level) {
  const n = bits.length;
  return (u) => {
    const j = Math.floor(u / tb) % n, k = (j + n - 1) % n, f = u - Math.floor(u / tb) * tb;
    const cur = level(bits[j]);
    return bits[j] !== bits[k] && f < tr ? lerp(level(bits[k]), cur, f / tr) : cur;
  };
}
function bitEdges(bits, tb, tr) {
  const n = bits.length, e = [];
  for (let j = 0; j < n; j++) { const k = (j + n - 1) % n; if (bits[j] !== bits[k]) e.push({ a: j * tb, b: j * tb + tr, rising: bits[j] > bits[k] }); }
  return e;
}

export class Sig {
  constructor(idle = 1) { this.idle = idle; this.v = idle; this.ch = []; }
  set(v, t) { if (v !== this.v) { this.ch.push([t, v]); this.v = v; } return this; }
  get last() { return this.ch.length ? this.ch[this.ch.length - 1][0] : 0; }
  wave(tr, level = (b) => (b ? 3.3 : 0)) {
    const ch = this.ch, times = ch.map((c) => c[0]), idle = this.idle;
    return (u) => {
      let lo = 0, hi = times.length;
      while (lo < hi) { const m = (lo + hi) >> 1; if (times[m] <= u) lo = m + 1; else hi = m; }
      const i = lo - 1, cur = i >= 0 ? ch[i][1] : idle, prev = i >= 1 ? ch[i - 1][1] : idle;
      return i >= 0 && cur !== prev && u - times[i] < tr ? lerp(level(prev), level(cur), (u - times[i]) / tr) : level(cur);
    };
  }
  edges(tr, pick = () => true) { return this.ch.map(([t, v], i) => ({ a: t, b: t + tr, rising: v > (i ? this.ch[i - 1][1] : this.idle), i })).filter((e) => pick(e)); }
}
const lvl33 = (b) => (b ? 3.3 : 0);

/** UART bytes on a Sig starting at t (seconds); returns the end time. LSB first, start bit 0, stop bit 1 (parity 'N' | 'E' | 'O'). */
export function uartBytes(sig, bytes, t, tb, { parity = 'N', stop = 1 } = {}) {
  for (const b of bytes) {
    sig.set(0, t); t += tb;
    let ones = 0;
    for (let i = 0; i < 8; i++) { const v = (b >> i) & 1; ones += v; sig.set(v, t); t += tb; }
    if (parity !== 'N') { sig.set(parity === 'E' ? ones & 1 : 1 - (ones & 1), t); t += tb; }
    sig.set(1, t); t += stop * tb;
  }
  return t;
}
export const crc16mb = (bytes) => { let c = 0xffff; for (const b of bytes) { c ^= b; for (let k = 0; k < 8; k++) c = c & 1 ? (c >>> 1) ^ 0xa001 : c >>> 1; } return c; };
export const linPidOf = (id) => { const p0 = (id ^ (id >> 1) ^ (id >> 2) ^ (id >> 4)) & 1, p1 = ((id >> 1) ^ (id >> 3) ^ (id >> 4) ^ (id >> 5)) & 1 ? 0 : 1; return (id & 63) | (p0 << 6) | (p1 << 7); };
export const linSum = (data, init = 0) => { let s = init; for (const d of data) { s += d; if (s > 255) s -= 255; } return ~s & 255; };

/** Bits of one CAN FD frame (base format, BRS): [{v, kind: 'n' | 'brs' | 'd' | 'crcd'}] with dynamic stuffing up to the last data bit, fixed stuff bits in the CRC field, CRC-17 / CRC-21. */
export function canFdFrameBits(id, data, { brs = true, badCrc = false } = {}) {
  const FDL = [0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64], dlc = FDL.indexOf(data.length);
  if (dlc < 0) throw new Error(`CAN FD cannot carry ${data.length} bytes`);
  const raw = [0, ...toBits(id, 11), 0, 0, 1, 0, brs ? 1 : 0, 0, ...toBits(dlc, 4)];
  const nHead = raw.length;
  for (const d of data) raw.push(...toBits(d, 8));
  const out = [];
  let run = 0, last = -1, nstuff = 0;
  raw.forEach((b, i) => {
    const kind = i < 16 ? 'n' : i === 16 ? (brs ? 'brs' : 'n') : brs ? 'd' : 'n';
    out.push({ v: b, kind: i === 16 ? kind : i < 16 ? 'n' : kind });
    run = b === last ? run + 1 : 1; last = b;
    if (run === 5 && i < raw.length - 1) { out.push({ v: 1 - b, kind: out[out.length - 1].kind, stuff: true }); last = 1 - b; run = 1; nstuff++; }
  });
  void nHead;
  const len = data.length > 16 ? 21 : 17;
  let crc = 0;
  { const poly = len === 17 ? 0x1685b : 0x102899, top = 2 ** (len - 1); crc = top; for (const o of out) { const fb = (crc >= top ? 1 : 0) ^ o.v; crc = (crc * 2) % (2 ** len); if (fb) crc = (crc ^ poly) >>> 0; } }
  if (badCrc) crc ^= 0x11;
  const cnt = nstuff & 7, gray = cnt ^ (cnt >> 1), par = ((gray >> 2) ^ (gray >> 1) ^ gray) & 1;
  const tail = [...toBits((gray << 1) | par, 4), ...toBits(crc, len)], dk = brs ? 'd' : 'n';
  tail.forEach((b, i) => { if (i % 4 === 0) out.push({ v: 1 - out[out.length - 1].v, kind: dk, stuff: true }); out.push({ v: b, kind: dk }); });
  out.push({ v: 1, kind: brs ? 'crcd' : 'n' }, { v: 0, kind: 'n' }, { v: 1, kind: 'n' });
  for (let i = 0; i < 10; i++) out.push({ v: 1, kind: 'n' });
  return out;
}

function lineCollect(bits, tn, td) {          // [{v, kind}] -> change list of a line; times in s
  const s = new Sig(1); let t = 0;
  for (const b of bits) { s.set(b.v, t); t += b.kind === 'n' ? tn : b.kind === 'd' ? td : b.kind === 'brs' ? 0.8 * tn + 0.2 * td : 0.8 * td + 0.2 * tn; }
  return { sig: s, end: t };
}

/** Catalogue: name -> {label, hint, tb (suggested time base), vdiv: [V/div CH1, CH2], build()}. build() returns
 *  {period, f1(u), f2(u), edges (ramps of CH1 for the trigger, optional), nominal: {freq: [Hz, Hz], shape: [0 signal, 1 sine, 2 square] x2}}. */
export const SIM_SOURCES = {
  sine: {
    label: 'Sine 1 kHz (CH2 phase shifted)', hint: 'CH1 1 kHz sine with 0.5 % 2nd and 1 % 3rd harmonic, CH2 the same sine lagging by 45 degrees at 60 % amplitude', tb: 17, vdiv: [1, 1], level: 0, slope: 0,
    build() {
      const T = 1e-3, w = 2 * Math.PI / T;
      return { period: T, nominal: { freq: [1000, 1000], shape: [1, 1] },
        f1: (u) => 2 * (Math.sin(w * u) + 0.005 * Math.sin(2 * w * u) + 0.01 * Math.sin(3 * w * u)),
        f2: (u) => 1.2 * Math.sin(w * u - Math.PI / 4) };
    },
  },
  square: {
    label: 'Square 1 kHz (CH2 triangle)', hint: 'CH1 0 .. 3.3 V square, 40 % duty, 200 ns edges; CH2 the integrated signal (triangle) of the same clock', tb: 17, vdiv: [1, 1], level: 1.65, slope: 0,
    build() {
      const T = 1e-3, d = 0.4, tr = 200e-9, Th = d * T, lo = 0, hi = 3.3;
      return { period: T, nominal: { freq: [1000, 1000], shape: [2, 0] },
        edges: [{ a: 0, b: tr, rising: true }, { a: Th, b: Th + tr, rising: false }],
        f1: (u) => (u < tr ? lerp(lo, hi, u / tr) : u < Th ? hi : u < Th + tr ? lerp(hi, lo, (u - Th) / tr) : lo),
        f2: (u) => 1.65 + 0.9 * (u < Th ? -1 + 2 * u / Th : 1 - 2 * (u - Th) / (T - Th)) };
    },
  },
  uart: {
    label: 'UART 9600 8N1 (CH2 reply)', hint: 'CH1 TX sends the text "OpenTrace" every 20 ms, CH2 RX answers "ACK" 1.2 ms later; same baud rate, 0 / 3.3 V', tb: 18, vdiv: [1, 1], level: 1.65, slope: 1,
    build() {
      const baud = 9600, tb = 1 / baud, nbit = 192, T = nbit * tb, tr = 100e-9;
      const tx = uartBits('OpenTrace\n', 1, nbit), rx = uartBits('ACK', 112, nbit);
      const lv = (b) => (b ? 3.3 : 0);
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges: bitEdges(tx, tb, tr), f1: bitWave(tx, tb, tr, lv), f2: bitWave(rx, tb, tr, lv), baud, text: 'OpenTrace\n' };
    },
  },
  can: {
    label: 'CAN 500 kbit/s (H on CH1, L on CH2)', hint: 'CAN_H on CH1 and CAN_L on CH2: id 0x123, four data bytes DE AD BE EF, stuffing, CRC-15 and ACK slot, a frame every 1 ms', tb: 12, vdiv: [1, 1], level: 3, slope: 0,
    build() {
      const tb = 2e-6, nbit = 500, T = nbit * tb, tr = 40e-9;
      const frame = canFrameBits(0x123, [0xde, 0xad, 0xbe, 0xef]);
      const bits = new Array(nbit).fill(1);
      frame.forEach((b, i) => { bits[4 + i] = b; });
      const H = (b) => (b ? 2.5 : 3.5), L = (b) => (b ? 2.5 : 1.5);
      // the dominant level is a rising edge on CAN_H; a falling edge on CAN_L: the edges of CH1 are the inverse of the bit transitions
      const e = bitEdges(bits, tb, tr).map((x) => ({ ...x, rising: !x.rising }));
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges: e, f1: bitWave(bits, tb, tr, H), f2: bitWave(bits, tb, tr, L), bitrate: 500000 };
    },
  },
  canbus: {
    label: 'CAN bus traffic 1 Mbit/s (H on CH1, L on CH2)', hint: 'CAN_H on CH1, CAN_L on CH2: five IDs (0x100 with a counter, 0x200 changing, 0x321 constant, 0x4A0 with a flag bit, 0x5FF with a slow value); the trigger catches a different frame in every record, so the ID table fills up', tb: 12, vdiv: [1, 1], level: 3, slope: 0,
    build() {
      const tb = 1e-6, tr = 20e-9, T = 1e-3, H = (b) => (b ? 2.5 : 3.5), L = (b) => (b ? 2.5 : 1.5);
      const st = { n: 0, sig: null, edges: [] };
      const rebuild = () => {
        const n = st.n, sig = new Sig(1), starts = [];
        const msgs = [[0x100, [n & 255, 0x00, 0x2a, 0x10]], [0x200, [(n * 37 + 11) & 255, (n * 91) & 255, 0x00, 0x7f]], [0x321, [0xde, 0xad, 0xbe, 0xef]], [0x4a0, [n & 1 ? 0x81 : 0x80, 0x00, 0x00, 0x03]], [0x5ff, [(n >> 3) & 255, 0x20, 0x00, 0x00]]];
        let t = 10e-6;
        for (const [id, d] of msgs) {
          const bits = canFrameBits(id, d); starts.push(t);
          bits.forEach((b, i) => sig.set(b, t + i * tb));
          t += bits.length * tb + 8e-6; sig.set(1, t - 8e-6 + 1e-9);
        }
        st.sig = sig; st.f1 = sig.wave(tr, H); st.f2 = sig.wave(tr, L);
        st.edges = starts.map((s0) => sig.ch.findIndex((c) => Math.abs(c[0] - s0) < 1e-12)).map((i) => ({ a: sig.ch[i][0], b: sig.ch[i][0] + tr, rising: true, i }));
      };
      rebuild();
      const src = { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, pick: 'random', bitrate: 1000000,
        f1: (u) => st.f1(u), f2: (u) => st.f2(u), nextRecord() { st.n++; rebuild(); src.edges = st.edges; } };
      src.edges = st.edges;
      return src;
    },
  },
  uarttext: {
    label: 'UART 115200 8N1 text (same on both)', hint: 'Both channels carry the line "Hello, OpenTrace!" at 115200 baud, repeated every 2.5 ms, 0 / 3.3 V', tb: 15, vdiv: [1, 1], level: 1.65, slope: 1,
    build() {
      const tb = 1 / 115200, T = 2.5e-3, tr = 50e-9, text = 'Hello, OpenTrace!\r\n', sig = new Sig(1);
      uartBytes(sig, [...text].map((c) => c.charCodeAt(0)), 20e-6, tb);
      const f = sig.wave(tr), edges = sig.edges(tr, (e) => !e.rising && e.i === 0);
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges, f1: f, f2: f, baud: 115200, text };
    },
  },
  i2c: {
    label: 'I2C 100 kHz (CH1 SDA, CH2 SCL)', hint: 'Temperature sensor 0x48: write pointer 0x00, repeated start, read 0x19 0x80 (NAK on the last byte); SDA on CH1, SCL on CH2, a transaction every 1.5 ms', tb: 15, vdiv: [1, 1], level: 1.65, slope: 1,
    build() {
      const T = 1.5e-3, tr = 40e-9, B = 10e-6, sda = new Sig(1), scl = new Sig(1);
      let t = 50e-6;
      const bit = (v) => { scl.set(0, t); sda.set(v, t + B * 0.125); scl.set(1, t + B / 2); t += B; };
      const byte = (b, ackv) => { for (let i = 7; i >= 0; i--) bit((b >> i) & 1); bit(ackv); };
      sda.set(0, t); t += B / 2; scl.set(0, t);
      byte(0x90, 0); byte(0x00, 0);
      scl.set(0, t); sda.set(1, t + B * 0.125); scl.set(1, t + B / 2); sda.set(0, t + B * 0.75); t += B; scl.set(0, t);
      byte(0x91, 0); byte(0x19, 0); byte(0x80, 1);
      scl.set(0, t); sda.set(0, t + B * 0.125); scl.set(1, t + B / 2); sda.set(1, t + B * 0.75);
      const f1 = sda.wave(tr), f2 = scl.wave(tr), edges = sda.edges(tr, (e) => !e.rising && e.i === 0);
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges, f1, f2, sclHz: 100000, addr: 0x48 };
    },
  },
  spi: {
    label: 'SPI mode 0, 2 MHz (CH1 CLK, CH2 data)', hint: 'Clock on CH1 (idle low), data on CH2, MSB first: 03 00 10 A5, then 9F 12 34 56 in the next burst; one burst every 30 us', tb: 11, vdiv: [1, 1], level: 1.65, slope: 0,
    build() {
      const T = 60e-6, tr = 10e-9, B = 0.5e-6, clk = new Sig(0), dat = new Sig(0), bursts = [[0x03, 0x00, 0x10, 0xa5], [0x9f, 0x12, 0x34, 0x56]];
      bursts.forEach((bytes, k) => {
        let t = 3e-6 + k * 30e-6;
        for (const b of bytes) for (let i = 7; i >= 0; i--) { dat.set((b >> i) & 1, t); clk.set(1, t + 0.125e-6); clk.set(0, t + 0.375e-6); t += B; }
        dat.set(0, t);
      });
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges: clk.edges(tr, (e) => e.rising && e.i === 0), f1: clk.wave(tr), f2: dat.wave(tr), bursts };
    },
  },
  canfd: {
    label: 'CAN FD 500 kbit/s / 2 Mbit/s (H on CH1, L on CH2)', hint: 'CAN_H on CH1, CAN_L on CH2: ID 0x1A2 with 8 data bytes and bit rate switch (CRC-17, fixed stuff bits), then ID 0x321 with 20 bytes (CRC-21)', tb: 12, vdiv: [1, 1], level: 3, slope: 0,
    build() {
      const tn = 2e-6, td = 0.5e-6, tr = 20e-9, T = 1e-3, H = (b) => (b ? 2.5 : 3.5), L = (b) => (b ? 2.5 : 1.5);
      const d1 = [0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88], d2 = Array.from({ length: 20 }, (_, i) => 0xa0 + i);
      const sig = new Sig(1);
      let t = 20e-6;
      for (const [id, d] of [[0x1a2, d1], [0x321, d2]]) {
        const bits = canFdFrameBits(id, d, { brs: true }), c = lineCollect(bits, tn, td);
        for (const [tt, v] of c.sig.ch) sig.set(v, t + tt);
        t += c.end; sig.set(1, t); t += 30e-6;
      }
      // the dominant level is a rising edge on CAN_H: the edges of CH1 are the inverse of the bit transitions
      const edges = sig.edges(tr, (e) => e.i === 0).map((e) => ({ ...e, rising: !e.rising }));
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges, f1: sig.wave(tr, H), f2: sig.wave(tr, L), bitrate: 500000, dataRate: 2000000, frames: [[0x1a2, d1], [0x321, d2]] };
    },
  },
  lin: {
    label: 'LIN 19200 bit/s (same on both)', hint: 'Master frame: break, sync 0x55, protected id 0x2C, data 11 22 33 44, enhanced checksum; every 12 ms; the same line on both channels', tb: 17, vdiv: [1, 1], level: 1.65, slope: 1,
    build() {
      const tb = 1 / 19200, T = 12e-3, tr = 100e-9, sig = new Sig(1), data = [0x11, 0x22, 0x33, 0x44], pid = linPidOf(0x2c);
      let t = 200e-6;
      sig.set(0, t); t += 13 * tb; sig.set(1, t); t += tb;
      const bytes = [0x55, pid, ...data, linSum([...data], pid)];
      uartBytes(sig, bytes, t, tb);
      const f = sig.wave(tr);
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges: sig.edges(tr, (e) => !e.rising && e.i === 0), f1: f, f2: f, baud: 19200, bytes, pid };
    },
  },
  modbus: {
    label: 'Modbus RTU 38400 8N1 (same on both)', hint: 'Request 01 03 00 00 00 02 + CRC, reply 01 03 04 00 0A 00 14 + CRC after 1.2 ms; every 20 ms; the same line on both channels', tb: 17, vdiv: [1, 1], level: 1.65, slope: 1,
    build() {
      const tb = 1 / 38400, T = 20e-3, tr = 100e-9, sig = new Sig(1);
      const req = [0x01, 0x03, 0x00, 0x00, 0x00, 0x02], rsp = [0x01, 0x03, 0x04, 0x00, 0x0a, 0x00, 0x14];
      const withCrc = (b) => { const c = crc16mb(b); return [...b, c & 255, c >> 8]; };
      let t = 100e-6;
      t = uartBytes(sig, withCrc(req), t, tb) + 1.2e-3;
      uartBytes(sig, withCrc(rsp), t, tb);
      const f = sig.wave(tr);
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges: sig.edges(tr, (e) => !e.rising && e.i === 0), f1: f, f2: f, baud: 38400, request: withCrc(req), response: withCrc(rsp) };
    },
  },
  dmx: {
    label: 'DMX512 (same on both)', hint: 'Break 100 us, mark 12 us, start code 0 and 40 slots (a ramp, every eighth lamp at full) at 250 kbit/s 8N2; the same line on both channels', tb: 15, vdiv: [1, 1], level: 1.65, slope: 1,
    build() {
      const tb = 4e-6, T = 4.1e-3, tr = 20e-9, sig = new Sig(1), slots = Array.from({ length: 40 }, (_, i) => (i % 8 === 0 ? 255 : (i * 6) & 255));
      let t = 50e-6;
      sig.set(0, t); t += 100e-6; sig.set(1, t); t += 12e-6;
      uartBytes(sig, [0, ...slots], t, tb, { stop: 2 });
      const f = sig.wave(tr);
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges: sig.edges(tr, (e) => !e.rising && e.i === 0), f1: f, f2: f, slots };
    },
  },
  ws2812: {
    label: 'WS2812 800 kHz, 9 LEDs (same on both)', hint: 'Nine LEDs in colour order GRB: red, orange, yellow, green, cyan, blue, violet, magenta, white; the record starts 55 us before the frame; the same line on both channels', tb: 12, vdiv: [1, 1], level: 1.65, slope: 0,
    build() {
      const T = 420e-6, tr = 10e-9, sig = new Sig(0), colors = [[255, 0, 0], [255, 100, 0], [255, 220, 0], [0, 255, 0], [0, 220, 220], [0, 0, 255], [140, 0, 255], [255, 0, 160], [160, 160, 160]];
      let t = 60e-6; const rising = [];
      for (const [r, g, b] of colors) for (const byte of [g, r, b]) for (let i = 7; i >= 0; i--) {
        const one = (byte >> i) & 1; rising.push(t); sig.set(1, t); sig.set(0, t + (one ? 0.8e-6 : 0.4e-6)); t += 1.25e-6;
      }
      // the trigger edge sits 147 us into the frame, so that the record starts about 55 us before the frame
      const trig = rising[117], f = sig.wave(tr);
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges: sig.edges(tr, (e) => e.rising && Math.abs(e.a - trig) < 1e-9), f1: f, f2: f, colors, order: 'GRB' };
    },
  },
  onewire: {
    label: '1-Wire (same on both)', hint: 'Reset and presence, SKIP ROM (CC), READ SCRATCHPAD (BE), two bytes 91 01 (25.06 C) of a DS18B20; every 7.6 ms; the same line on both channels', tb: 16, vdiv: [1, 1], level: 1.65, slope: 1,
    build() {
      const T = 7.6e-3, tr = 100e-9, sig = new Sig(1), us = 1e-6;
      let t = 100 * us;
      sig.set(0, t); t += 480 * us; sig.set(1, t);
      sig.set(0, t + 40 * us); sig.set(1, t + 160 * us);                            // presence pulse of the slave
      t += 480 * us;
      const w = (v) => { sig.set(0, t); sig.set(1, t + (v ? 6 : 62) * us); t += 75 * us; };
      const r = (v) => { sig.set(0, t); sig.set(1, t + (v ? 6 : 45) * us); t += 75 * us; };
      for (const b of [0xcc, 0xbe]) for (let i = 0; i < 8; i++) w((b >> i) & 1);
      for (const b of [0x91, 0x01]) for (let i = 0; i < 8; i++) r((b >> i) & 1);
      const f = sig.wave(tr);
      return { period: T, nominal: { freq: [0, 0], shape: [0, 0] }, edges: sig.edges(tr, (e) => !e.rising && e.i === 0), f1: f, f2: f, bytes: [0xcc, 0xbe, 0x91, 0x01] };
    },
  },
  glitch: {
    label: 'Square 1 kHz with faults (same on both)', hint: '1 kHz square 0 / 3.3 V with one 5 us glitch, one 60 us runt pulse (1.2 V) and one ringing edge (35 % overshoot) in every 5 ms; the same signal on both channels', tb: 17, vdiv: [1, 1], level: 1.65, slope: 0,
    build() {
      const T = 5e-3, P = 1e-3, tr = 200e-9, hi = 3.3;
      const f = (u) => {
        const c = Math.floor(u / P), p = u - c * P;
        let v = p < tr ? lerp(0, hi, p / tr) : p < 0.5e-3 ? hi : p < 0.5e-3 + tr ? lerp(hi, 0, (p - 0.5e-3) / tr) : 0;
        if (c === 1 && p >= 0.7e-3 && p < 0.705e-3) v = 3.0;
        if (c === 2 && p >= 0.7e-3 && p < 0.76e-3) v = 1.2;
        if (c === 3 && p >= tr && p < 0.15e-3) v += hi * 0.35 * Math.exp(-(p - tr) / 25e-6) * Math.cos(2 * Math.PI * (p - tr) / 30e-6);
        return v;
      };
      return { period: T, nominal: { freq: [1000, 1000], shape: [2, 2] }, edges: [{ a: 0, b: tr, rising: true }], f1: f, f2: f };
    },
  },
};

Object.assign(SIM_SOURCES, MEDIA_SOURCES);          // AM / FM / PM, audible signals, PAL and NTSC pictures (js/media)
export const SIM_SOURCE_NAMES = Object.keys(SIM_SOURCES);

/** Source time u (in [0, period)) at which CH1 crosses `level` (volts) in the given direction; null if it never does.
 *  Uses the ramp list of the source when it has one, else a fine scan with bisection. */
export function findCrossing(src, rising, level, rnd = null) {
  const T = src.period, g = (u) => src.f1(((u % T) + T) % T) - level;
  const hit = (a, b) => {
    const ga = g(a), gb = g(b);
    if (!(rising ? ga < 0 && gb >= 0 : ga > 0 && gb <= 0)) return null;
    let lo = a, hi = b;
    for (let i = 0; i < 40; i++) { const m = (lo + hi) / 2, gm = g(m); if (rising ? gm < 0 : gm > 0) lo = m; else hi = m; }
    return (lo + hi) / 2;
  };
  if (src.edges) {
    const found = [];
    for (const e of src.edges) if (e.rising === rising) { const r = hit(e.a - 1e-12, e.b + 1e-12); if (r !== null) { if (!(src.pick === 'random' && rnd)) return ((r % T) + T) % T; found.push(r); } }
    return found.length ? ((found[Math.floor(rnd() * found.length)] % T) + T) % T : null;       // a source with traffic: any of its frames can be the one the trigger catches
  }
  const N = 1024;
  for (let k = 0; k < N; k++) { const r = hit((k + 0.5137) * T / N, (k + 1.5137) * T / N); if (r !== null) return ((r % T) + T) % T; }
  return null;
}
