// Dumps the simulator records and the browser decoder's summary as JSON for crosscheck.py (the Python library is the reference):
//   node web/tests/dump_bus.mjs > out.json
import { simFrame } from './busutil.js';
import { decodeFrame } from '../js/bus/detect.js';
import { SIM_SOURCE_NAMES } from '../js/simsources.js';

export function summarize(r) {
  const P = r.packets, hex = (a) => a.map((v) => v.toString(16).padStart(2, '0')).join('');
  switch (r.protocol) {
    case 'UART': return { text: r.text, baud: Math.round(r.params.baud) };
    case 'CAN': return { frames: P.filter((p) => p.id !== undefined && !p.partial && p.ok).map((p) => [p.id, p.ext ? 1 : 0, p.rtr ? 1 : 0, p.dlc, hex(p.bytes)]) };
    case 'I2C': return { txns: P.map((p) => [p.addr, p.dir, hex(p.bytes)]) };
    case 'SPI': return { bursts: P.map((p) => hex(p.bytes)), mode: r.params.mode };
    case 'DMX512': return { start: r.params.startCode, slots: r.params.slots };
    case 'WS2812': return { pixels: P.flatMap((p) => p.pixels.map((q) => [q.r, q.g, q.b])) };
    case '1-Wire': return { bytes: r.params.bytes };
    default: return null;
  }
}
if (process.argv[1] && process.argv[1].endsWith('dump_bus.mjs')) {
  const out = {};
  for (const name of SIM_SOURCE_NAMES) {
    const f = simFrame(name), r = decodeFrame(f);
    out[name] = { strong: r.all.filter((x) => x.confidence >= 0.8).map((x) => x.protocol), period_ns: Math.round(f.dt * 1e9), ch1: Array.from(f.ch[0].counts), ch2: Array.from(f.ch[1].counts), js: r.all.filter((x) => summarize(x)).map((x) => ({ protocol: x.protocol, source: x.source, confidence: x.confidence, ...summarize(x) })) };
  }
  process.stdout.write(JSON.stringify(out));
}
