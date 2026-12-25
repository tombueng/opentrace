// Helpers of the bus tests: a record of a simulated source as the app sees it (a frame), without the link.
import { SimScope } from '../js/sim.js';
import { decodeAcquire } from '../js/protocol.js';
import { makeFrame } from '../js/frames.js';

/** One frame of a simulator source with its suggested setup. noise 0 makes the record reproducible. */
export function simFrame(source, { noise = 0.7, seed = 12345 } = {}) {
  const sc = new SimScope({ source, noise, seed });
  sc.setSource(source, true);
  const st = { sample_period_ns: sc.samplePeriodNs, timebase: sc.cfg.tb, vert: sc.vert.map((v, k) => ({ on: 1, uv_per_count: Math.round(sc.vpc(k) * 1e6) })), state: 0 };
  const rec = decodeAcquire(sc.acquire());
  return makeFrame(rec, st, 1);
}

/** A frame from two waveform functions (volts as a function of time in s): n samples of dt seconds, 25 counts per volt step like the scope's 1 V/div. */
export function frameFromFns(f1, f2, dt, n = 4064) {
  const q = (v) => Math.max(-128, Math.min(127, Math.round(v / 1 * 25)));
  const ch1 = new Int8Array(n), ch2 = new Int8Array(n);
  for (let i = 0; i < n; i++) { ch1[i] = q(f1(i * dt)); ch2[i] = q(f2 ? f2(i * dt) : f1(i * dt)); }
  const st = { sample_period_ns: Math.round(dt * 1e9), timebase: 15, vert: [0, 1].map(() => ({ on: 1, uv_per_count: 40000 })), state: 0 };
  return makeFrame({ ok: true, statusReg: 0x40, ch1, ch2 }, st, 1);
}
