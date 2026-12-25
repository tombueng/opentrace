// I2C and SPI (two channels). Ports of tools/analysis/i2c.py and spi.py: same event model, same scoring.
import { prepare, median, pct, mean, std } from './sigprep.js';
import { field, bit, makeResult, makePacket, hex2 } from './common.js';

function i2cEvents(sda, scl) {
  const ws = sda.wave, wc = scl.wave, ev = [];
  ws.t.forEach((t, k) => { if (wc.level(t)) ev.push([t, ws.edgeRising(k) ? 'P' : 'S', 0]); });
  const rt = wc.risingTimes(), ft = wc.fallingTimes(), hi = [];
  for (const r of rt) { const f = ft.find((x) => x > r); if (f !== undefined) hi.push(f - r); }
  const hhalf = hi.length ? 0.5 * median(hi) : 1.0;
  for (const r of rt) ev.push([r, 'B', ws.level(r + hhalf * 0.5) ? 1 : 0]);
  const ord = { S: 0, P: 0, B: 1 };
  ev.sort((a, b) => a[0] - b[0] || ord[a[1]] - ord[b[1]]);
  return { ev, rt, hi: hi.length ? median(hi) : 1.0 };
}

function i2cDecode(sda, scl) {
  const { ev, rt, hi } = i2cEvents(sda, scl), txns = [];
  let cur = null, bits = [], orphan = 0;
  const q = hi * 0.5;
  for (const [t, kind, v] of ev) {
    if (kind === 'S') {
      if (cur) { if (bits.length === 1) bits = []; cur.leftover = bits.length; txns.push(cur); }
      cur = { t, restart: !!cur, addr: null, rw: null, addrAck: null, bytes: [], stop: false, leftover: 0, tStop: null, tenBit: false, bt: [] };
      bits = [];
    } else if (kind === 'P') {
      if (!cur) continue;
      if (bits.length === 1 && cur.addr !== null) bits = [];
      cur.leftover = bits.length; cur.stop = true; cur.tStop = t; txns.push(cur); cur = null; bits = [];
    } else {
      if (!cur) { orphan++; continue; }
      bits.push(v); cur.bt.push(t);
      if (bits.length === 9) {
        let val = 0; for (let i = 0; i < 8; i++) val = (val << 1) | bits[i];
        const ack = bits[8] === 0, tb = cur.bt.slice(-9);
        const rec = { val, ack, t0: tb[0] - q, t8: tb[8], t1: tb[8] + hi, bits: bits.slice(), tb };
        if (cur.addr === null) { cur.addr = val >> 1; cur.rw = val & 1; cur.addrAck = ack; cur.tenBit = (val >> 3) === 0b11110; cur.addrRec = rec; } else cur.bytes.push(rec);
        bits = [];
      }
    }
  }
  if (cur) { cur.leftover = bits.length; txns.push(cur); }
  const nSp = ev.filter((e) => e[1] === 'S' || e[1] === 'P').length, nB = ev.filter((e) => e[1] === 'B').length;
  let f = null;
  if (rt.length >= 3) {
    const d = rt.slice(1).map((v, i) => v - rt[i]), mn = pct(d, 25), inb = d.filter((v) => v < 1.5 * mn);
    if (inb.length) f = 1e9 / (median(inb) * sda.periodNs);
  }
  return { txns, orphan, f, nSp, nB, hi };
}

export function i2cPackets(txns, hi, periodNs) {
  const packets = [], bits = [];
  for (const t of txns) {
    if (t.addr === null) continue;
    const fields = [], q = hi * 0.5;
    fields.push(field(t.restart ? 'start' : 'start', t.restart ? 'Sr' : 'S', t.t - 0.0, t.addrRec.t0, 0, t.restart ? 'Sr' : 'S'));
    const a = t.addrRec;
    const cell = (i) => [a.tb[i] - q, a.tb[i] + 3 * q];
    fields.push(field('addr', 'Addr', cell(0)[0], cell(7)[0], t.addr, `0x${hex2(t.addr)}`));
    fields.push(field('rw', 'R/W', cell(7)[0], cell(8)[0], t.rw, t.rw ? 'R' : 'W'));
    fields.push(field('ack', 'ACK', cell(8)[0], a.t1, t.addrAck ? 0 : 1, t.addrAck ? 'ACK' : 'NAK', t.addrAck ? {} : { warn: 'address not acknowledged' }));
    for (let i = 0; i < 9; i++) bits.push(bit(cell(i)[0], cell(i)[1], a.bits[i], i === 8 ? (t.addrAck ? 'ack' : 'nack') : i === 7 ? 'rw' : 'addr'));
    t.bytes.forEach((b, k) => {
      const c = (i) => [b.tb[i] - q, b.tb[i] + 3 * q];
      fields.push(field('data', `Data${k}`, c(0)[0], c(8)[0], b.val, hex2(b.val)));
      fields.push(field('ack', 'ACK', c(8)[0], b.t1, b.ack ? 0 : 1, b.ack ? 'ACK' : 'NAK', b.ack || (t.rw && k === t.bytes.length - 1) ? {} : { warn: 'byte not acknowledged' }));
      for (let i = 0; i < 9; i++) bits.push(bit(c(i)[0], c(i)[1], b.bits[i], i === 8 ? (b.ack ? 'ack' : 'nack') : 'data'));
    });
    const endT = t.stop ? t.tStop : (t.bytes.length ? t.bytes[t.bytes.length - 1].t1 : a.t1);
    if (t.stop) fields.push(field('stop', 'P', t.tStop, t.tStop + q, 1, 'P'));
    const errors = [];
    if (!t.addrAck) errors.push('address NAK');
    if (t.leftover && t.stop) errors.push(`${t.leftover} stray clock(s)`);
    const dataTxt = t.bytes.map((b) => `${hex2(b.val)}${b.ack || (t.rw && b === t.bytes[t.bytes.length - 1]) ? '' : '!'}`).join(' ');
    packets.push(makePacket('i2c', fields, { addr: t.addr, dir: t.rw ? 'R' : 'W', bytes: t.bytes.map((b) => b.val), errors, ok: errors.length === 0, partial: !t.stop,
      summary: `${t.rw ? 'R' : 'W'} 0x${hex2(t.addr)}${t.addrAck ? '' : ' (NAK)'}${dataTxt ? `: ${dataTxt}` : ''}`, s: t.t, e: endT }));
  }
  void periodNs;
  return { packets, bits };
}

export function decodeI2c(pa, pb) {
  for (const p of [pa, pb]) if (!(p.levels.usable && p.levels.bimodal && p.edges.t.length >= 2)) return null;
  let best = null;
  for (const [sda, scl, order] of [[pa, pb, 'ch1=SDA ch2=SCL'], [pb, pa, 'ch1=SCL ch2=SDA']]) {
    const longest = (p) => p.wave.runs().reduce((m, r) => (r[1] - r[0] > m[1] - m[0] ? r : m))[2];
    const idle = [sda, scl].map(longest);
    const r = i2cDecode(sda, scl), withAddr = r.txns.filter((t) => t.addr !== null);
    if (!withAddr.length) continue;
    const acked = withAddr.filter((t) => t.addrAck).length, stops = withAddr.filter((t) => t.stop).length;
    let sc = 0.35 + 0.25 * (acked / withAddr.length) + 0.1 * (stops > 0 ? 1 : 0) + 0.1 * (idle.every(Boolean) ? 1 : 0);
    const f = r.f;
    if (f && [10e3, 50e3, 100e3, 400e3, 1e6].some((s) => Math.abs(f - s) / s < 0.2)) sc += 0.1;
    sc -= 0.15 * withAddr.filter((t) => t.leftover && t.stop).length;
    if (r.nSp > 0.3 * r.nB + 2) sc = Math.min(sc, 0.3);
    if (acked === 0) sc = Math.min(sc, 0.45);
    if (withAddr.every((t) => t.addr <= 0x07 || t.addr >= 0x78)) sc = Math.min(sc, 0.45);
    if (!(f && [10e3, 50e3, 100e3, 400e3, 1e6, 3.4e6].some((s) => Math.abs(f - s) / s < 0.25))) sc = Math.min(sc, 0.5);
    if (best === null || sc > best.sc) best = { sc, r, order, sda, scl };
  }
  if (!best) return null;
  const { sc, r, order, sda, scl } = best, withAddr = r.txns.filter((t) => t.addr !== null);
  const reasons = [`${withAddr.length} transaction(s), ${order}`];
  if (r.f) reasons.push(`SCL ~ ${Math.round(r.f / 1e3)} kHz`);
  reasons.push(`${withAddr.filter((t) => t.addrAck).length} of ${withAddr.length} address byte(s) acknowledged`);
  const partial = !!(r.orphan || r.txns.some((t) => !(t.addr !== null && t.stop && t.leftover === 0)) || !r.txns[r.txns.length - 1].stop);
  const notes = [];
  if (partial) notes.push('record starts or ends inside a transaction');
  if (withAddr.some((t) => t.tenBit)) notes.push('10-bit address prefix seen: second address byte is shown as data');
  const { packets, bits } = i2cPackets(r.txns, r.hi, sda.periodNs);
  return makeResult('I2C', Math.min(0.97, Math.max(0.05, sc)), reasons, { variant: order, partial, notes, source: 'pair',
    params: { sclHz: r.f, bitNs: r.f ? 1e9 / r.f : null, addresses: [...new Set(withAddr.map((t) => t.addr))].sort((a, b) => a - b), order, sdaIs: sda === pa ? 0 : 1, sclIs: scl === pa ? 0 : 1 },
    packets, bits, text: packets.map((p) => p.summary).join('; ') });
}

function clockPeriod(tr, tf) {
  let best = null;
  for (const tt of [tr, tf]) {
    if (tt.length < 5) continue;
    const d = tt.slice(1).map((v, i) => v - tt[i]), mn = pct(d, 20), inb = d.filter((v) => v < 1.5 * mn);
    if (inb.length < 4) continue;
    const P = median(inb), reg = inb.filter((v) => Math.abs(v - P) < 0.15 * P).length / inb.length;
    if (best === null || inb.length > best[2] || (inb.length === best[2] && reg > best[1])) best = [P, reg, inb.length, tt];
  }
  return best;
}

function spiTry(clk0, dat0) {
  if (clk0.edges.t.length < 10) return null;
  let cp = clockPeriod(clk0.wave.risingTimes(), clk0.wave.fallingTimes());
  if (!cp) return null;
  const clk = clk0.cleaned(Math.max(1.0, 0.12 * cp[0])), dat = dat0.cleaned(Math.max(1.0, 0.12 * cp[0]));
  const wc = clk.wave, wd = dat.wave;
  if (wc.t.length < 10) return null;
  const tr = wc.risingTimes(), tf = wc.fallingTimes();
  cp = clockPeriod(tr, tf);
  if (!cp) return null;
  const [P, reg, , refT] = cp, h = P / 2, n = clk.n, G = 2.2 * P;
  const d = refT.slice(1).map((v, i) => v - refT[i]), cut = []; d.forEach((v, i) => { if (v > G) cut.push(i); });
  const starts = [0, ...cut.map((c) => c + 1)], ends = [...cut, refT.length - 1];
  const lng = wc.runs().reduce((m, r) => (r[1] - r[0] > m[1] - m[0] ? r : m)), cpol = lng[2] ? 1 : 0;
  let phA = 0, phB = 0;
  for (const te of wd.t) {
    let j = -1; { let lo = 0, hi = tr.length; while (lo < hi) { const m = (lo + hi) >> 1; if (tr[m] <= te) lo = m + 1; else hi = m; } j = lo - 1; }
    if (j < 0 || j >= tr.length - 1 || tr[j + 1] - tr[j] > G || te - tr[j] > 1.2 * P) continue;
    const ph = (te - tr[j]) / (tr[j + 1] - tr[j]);
    if (ph >= 0.2 && ph < 0.95) phB++; else phA++;
  }
  const tot = phA + phB;
  let sampleRising, maj;
  if (tot) { sampleRising = phB >= phA; maj = Math.max(phA, phB) / tot; } else { sampleRising = cpol === 0; maj = 0; }
  const leadingRising = cpol === 0, cpha = sampleRising === leadingRising ? 0 : 1, mode = cpol * 2 + cpha;
  const sampT = sampleRising ? tr : tf, bursts = [];
  starts.forEach((s0, bi) => {
    const e0 = ends[bi];
    if (e0 - s0 + 1 < 4) return;
    const lo = refT[s0] - 0.9 * P, hi = refT[e0] + 0.9 * P, ts = sampT.filter((x) => x >= lo && x <= hi);
    const bits = ts.map((x) => (wd.level(x) ? 1 : 0)), nb = Math.floor(bits.length / 8) * 8, data = [];
    for (let i = 0; i < nb; i += 8) { let v = 0; for (let k = 0; k < 8; k++) v = (v << 1) | bits[i + k]; data.push(v); }
    const first = refT[s0], last = refT[e0];
    bursts.push({ t: first, tEnd: last, bits, ts, data, complete: first > 2 * P && last < n - 2 * P && bits.length % 8 === 0 });
  });
  if (!bursts.length) return null;
  let near = 0;
  for (const x of sampT) { let m = Infinity; for (const t of wd.t) m = Math.min(m, Math.abs(t - x)); if (wd.t.length && m < 0.12 * P) near++; }
  const setupOk = 1 - near / Math.max(sampT.length, 1);
  const all = bursts.flatMap((b) => b.data), cnst = all.length >= 2 && new Set(all).size === 1;
  return { setupOk, cnst, h, reg, cpol, cpha, mode, maj, bursts, tot, P };
}

export function decodeSpi(pa, pb) {
  for (const p of [pa, pb]) if (!(p.levels.usable && p.levels.bimodal && p.edges.t.length >= 2)) return null;
  let best = null;
  for (const [clk, dat, order] of [[pa, pb, 'ch1=CLK ch2=DATA'], [pb, pa, 'ch1=DATA ch2=CLK']]) {
    const r = spiTry(clk, dat);
    if (!r) continue;
    const mult8 = mean(r.bursts.map((b) => (b.bits.length % 8 === 0 ? 1 : 0)));
    let sc = 0.25 + 0.2 * r.reg + 0.2 * (r.tot >= 4 ? r.maj : Math.min(0.3, r.maj)) + 0.2 * mult8 + 0.05 * Math.min(r.bursts.length, 2);
    if (r.setupOk < 0.7) sc = Math.min(sc, 0.3);
    if (r.cnst) sc = Math.min(sc, 0.3);
    if (r.bursts.reduce((a, b) => a + b.data.length, 0) < 2) sc = Math.min(sc, 0.35);
    if (best === null || sc > best.sc) best = { sc, r, order, clk };
  }
  if (!best) return null;
  const { sc, r, order, clk } = best, f = 1e9 / (2 * r.h * clk.periodNs);
  const reasons = [`mode ${r.mode} (CPOL ${r.cpol}, CPHA ${r.cpha}), clock ~ ${+(f / 1e6).toPrecision(3)} MHz, ${order}`, `${r.bursts.length} burst(s), ${r.bursts.reduce((a, b) => a + b.data.length, 0)} byte(s)`,
    `data changes follow one clock edge type in ${Math.round(r.maj * 100)} % of ${r.tot} cases`];
  const partial = r.bursts.some((b) => !b.complete), notes = [];
  if (partial) notes.push('first or last burst touches the record border, or its bit count is not a multiple of 8');
  if (r.tot < 8) notes.push('few data transitions: SPI mode is uncertain');
  const packets = [], bits = [], hh = r.h;
  r.bursts.forEach((b) => {
    const fields = [];
    b.data.forEach((v, i) => {
      fields.push(field('data', `Byte${i}`, b.ts[8 * i] - hh, b.ts[8 * i + 7] + hh, v, hex2(v)));
    });
    b.bits.forEach((v, i) => { if (b.ts[i] !== undefined) bits.push(bit(b.ts[i] - hh, b.ts[i] + hh, v, 'data')); });
    const errors = b.bits.length % 8 ? [`${b.bits.length % 8} stray bit(s)`] : [];
    if (!fields.length) fields.push(field('data', 'Bits', b.t - hh, b.tEnd + hh, 0, `${b.bits.length} bit(s)`));
    packets.push(makePacket('spi', fields, { bytes: b.data, errors, partial: !b.complete, summary: b.data.map(hex2).join(' '), s: b.t - hh, e: b.tEnd + hh }));
  });
  return makeResult('SPI', Math.min(0.95, Math.max(0.05, sc)), reasons, { variant: `mode ${r.mode}`, partial, notes, source: 'pair',
    params: { clockHz: f, mode: r.mode, cpol: r.cpol, cpha: r.cpha, order, bitNs: 2 * r.h * clk.periodNs, clkIs: clk === pa ? 0 : 1 }, packets, bits, text: r.bursts.map((b) => b.data.map(hex2).join(' ')).join(' | ') });
}
export { prepare, std };
