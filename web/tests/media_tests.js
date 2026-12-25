// Tests of the media modules: audio signal processing, demodulation (AM / FM / PM) against synthetic signals, composite video (sync, line frequency, field sync,
// line numbering, slow scan picture) against the simulator's test pictures, and the simulator sources of the media widgets.
// Tolerances (the same as in the manual, chapter 23): carrier +-1 %, AM depth +-2 percentage points, FM deviation +-5 %, line frequency +-0.5 %.
import { simFrame } from './busutil.js';
import { SimScope } from '../js/sim.js';
import { decodeAcquire } from '../js/protocol.js';
import { makeFrame } from '../js/frames.js';
import * as AD from '../js/media/audio_dsp.js';
import * as F from '../js/media/filters.js';
import * as DM from '../js/media/demod.js';
import * as VS from '../js/media/videosim.js';
import * as VD from '../js/media/video.js';
import { SIM_SOURCES } from '../js/simsources.js';
import { spectrum, findPeaks } from '../js/dsp.js';

const near = (a, b, tol, msg = '') => { if (!(Math.abs(a - b) <= tol)) throw new Error(`${msg} expected ${b} +-${tol}, got ${a}`); };
const rel = (a, b, tol, msg = '') => near(a / b, 1, tol, msg);
// seeded noise: reproducible tests
function rng(seed) { let s = seed >>> 0; const u = () => { s = (Math.imul(s, 1664525) + 1013904223) >>> 0; return s / 4294967296; }; return { u, g: () => (u() + u() + u() + u() - 2) * 1.7 }; }
const maxStep = (x) => { let m = 0; for (let i = 1; i < x.length; i++) m = Math.max(m, Math.abs(x[i] - x[i - 1])); return m; };
const zeroCross = (y, a = 0, b = y.length) => { let z = 0; for (let i = a + 1; i < b; i++) if (y[i - 1] < 0 && y[i] >= 0) z++; return z; };
const sine = (n, f, fs, ph = 0, a = 1) => Float64Array.from({ length: n }, (_, i) => a * Math.sin(2 * Math.PI * f * i / fs + ph));

export function registerMedia({ test, eq, ok }) {
  // ================= audio =================
  test('audio: the limiter never lets a sample above the limit pass (random, extreme, NaN, Infinity)', () => {
    const r = rng(1);
    for (const scale of [0.1, 1, 5, 100, 1e6]) {
      const x = Float64Array.from({ length: 4000 }, () => scale * (r.u() * 2 - 1)); x[7] = NaN; x[8] = Infinity; x[9] = -Infinity; x[10] = 1e300;
      const y = AD.limiter(x); let m = 0; for (const v of y) { ok(Number.isFinite(v), 'finite'); m = Math.max(m, Math.abs(v)); }
      ok(m <= AD.AUDIO_LIMIT, `scale ${scale}: peak ${m}`);
    }
    const small = Float64Array.from([0.1, -0.2, 0.3]); eq(Array.from(AD.limiter(small)), Array.from(small), 'below the knee nothing changes');
    const a = AD.limiter(Float64Array.from([0.5, 0.7, 0.9, 1.5, 3])); ok(a[1] < a[2] && a[2] < a[3] + 1e-12 && a[3] <= a[4], 'monotonic');
  });
  test('audio: whatever the record, prepared audio stays below the limit and the volume curve is gentle', () => {
    const r = rng(2), a = Float64Array.from({ length: 4064 }, () => 127 * (r.u() * 2 - 1)), b = Float64Array.from({ length: 4064 }, () => -128 * r.u());
    for (const opts of [{ mode: 'direct' }, { mode: 'expand', expand: 10 }, { mode: 'hetero', lo: 40000, cut: 8000 }, { mode: 'direct', speed: 4, mix: 'mono' }]) {
      const p = AD.prepareAudio({ a, b }, 200000, 48000, opts);
      ok(Math.max(AD.levelStats(p.left).peak, AD.levelStats(p.right).peak) <= AD.AUDIO_LIMIT, `${opts.mode} peak`);
    }
    eq(AD.volumeToGain(1), 1); eq(AD.volumeToGain(0), 0); ok(AD.volumeToGain(2) <= 1 && AD.volumeToGain(-1) === 0 && AD.volumeToGain(NaN) === 0);
    ok(20 * Math.log10(AD.volumeToGain(AD.DEFAULT_VOLUME)) < -30, 'the default volume is quiet (below -30 dB)');
    ok(AD.volumeToGain(0.5) < 0.3, 'half the slider is a quarter of the amplitude');
    let prev = -1; for (let v = 0; v <= 1.0001; v += 0.05) { const g = AD.volumeToGain(v); ok(g >= prev); prev = g; }
  });
  test('audio: crossfade at the seams of chained records has no jump, the length follows the formula', () => {
    const fs = 48000, a = sine(2000, 440, fs, 0), b = sine(2000, 440, fs, Math.PI);                 // the second record starts at another phase: a hard jump of about 0.9
    const hard = new Float64Array(4000); hard.set(a); hard.set(b, 2000); ok(maxStep(hard) > 0.5, 'a hard join jumps');
    const c = AD.chainRecords([a, b], 200);
    eq(c.length, 4000 - 200); ok(maxStep(c) < 0.2, `crossfaded step ${maxStep(c)}`);
    const three = AD.chainRecords([a, b, a], 100); eq(three.length, 6000 - 200); ok(maxStep(three) < 0.2);
    eq(AD.chainRecords([a], 100).length, 2000); eq(AD.chainRecords([], 100).length, 0);
    // equal power: two identical signals do not get louder, an uncorrelated pair does not drop to zero in the middle
    const x = AD.chainRecords([a, a], 200); ok(Math.max(...x) < 1.25, 'no level bump with equal signals');
  });
  test('audio: a looped record has no jump at the wrap, the length is n - c', () => {
    const x = sine(3000, 437, 48000, 0.3);                                                      // not a whole number of periods: a jump of about 0.6 at the wrap
    const wrapJump = (y) => Math.abs(y[0] - y[y.length - 1]);
    ok(wrapJump(x) > 0.1, 'the raw record jumps at the wrap');
    const l = AD.loopable(x, 300); eq(l.length, 2700);
    ok(Math.max(wrapJump(l), maxStep(l)) < 0.2, `loop step ${Math.max(wrapJump(l), maxStep(l))}`);
    eq(AD.loopable(x, 0).length, 3000);
  });
  test('audio: resampling keeps the frequency and the amplitude; the new length follows the factor', () => {
    const fs = 48000, x = sine(4000, 1000, fs), y = AD.resample(x, 44100 / fs);
    near(y.length, 4000 * 44100 / fs, 1);
    near(zeroCross(y, 100, y.length - 100) / ((y.length - 200) / 44100), 1000, 6, 'frequency in Hz after resampling');           // +-0.6 %
    const pk = Math.max(...y.slice(100, -100)); near(pk, 1, 0.03, 'amplitude');
    // down by 1/10 from 500 kHz: 1 kHz stays, 30 kHz (above the new Nyquist of 25 kHz) is removed (anti-alias)
    const z = AD.resample(sine(8000, 1000, 500000), 0.1); near(z.length, 800, 1); near(Math.max(...z.slice(40, -40)), 1, 0.05);
    const h = AD.resample(sine(8000, 30000, 500000), 0.1); ok(Math.max(...h.slice(40, -40)) < 0.06, `alias suppressed: ${Math.max(...h.slice(40, -40))}`);
    // up: 8 kHz to 48 kHz
    const u = AD.resample(sine(800, 440, 8000), 6); eq(u.length, 4800); near(zeroCross(u, 100, 4700) / (4600 / 48000), 440, 12);
  });
  test('audio: bat mode (time expansion factor, heterodyne shift) and direct mode: pitch and duration', () => {
    const fs = 50000, n = 4064, tone = sine(n, 4000, fs, 0, 100);
    const d = AD.prepareAudio({ a: tone, b: null }, fs, 48000, { mode: 'direct' });
    near(d.seconds, n / fs, 0.002, 'direct at the record rate: real duration'); eq(d.pitchFactor, 1);
    near(zeroCross(d.left, 200, d.left.length - 200) / ((d.left.length - 400) / 48000), 4000, 40, 'direct: true pitch');
    const e = AD.prepareAudio({ a: tone, b: null }, fs, 48000, { mode: 'expand', expand: 10 });
    near(e.seconds, 10 * n / fs, 0.01, 'time expansion: 10 times longer'); near(e.pitchFactor, 0.1, 1e-9);
    near(zeroCross(e.left, 200, e.left.length - 200) / ((e.left.length - 400) / 48000), 400, 8, 'time expansion: 4 kHz is heard at 400 Hz');
    const sp = AD.prepareAudio({ a: tone, b: null }, fs, 48000, { mode: 'direct', speed: 2 }); near(sp.seconds, n / fs / 2, 0.002); eq(sp.pitchFactor, 2);
    const pr = AD.prepareAudio({ a: tone, b: null }, fs, 48000, { mode: 'direct', playRate: 25000 }); near(pr.seconds, n / 25000, 0.003); near(pr.pitchFactor, 0.5, 1e-9);
    // heterodyne: 41 kHz with a local oscillator of 40 kHz is heard at 1 kHz, the duration stays
    const fs2 = 200000, ultra = sine(8000, 41000, fs2, 0, 100);
    const h = AD.prepareAudio({ a: ultra, b: null }, fs2, 48000, { mode: 'hetero', lo: 40000, cut: 8000 });
    near(h.seconds, 8000 / fs2, 0.004, 'heterodyne keeps the duration');
    const mid = h.left.slice(Math.round(0.2 * h.left.length), Math.round(0.8 * h.left.length));
    near(zeroCross(mid) / (mid.length / 48000), 1000, 30, 'heterodyne: 41 kHz - 40 kHz = 1 kHz');
  });
  test('audio: channels, normalisation, bus tones and WAV bytes', () => {
    const a = Float64Array.from([1, 2, 3]), b = Float64Array.from([10, 20, 30]);
    eq(Array.from(AD.mixChannels(a, b, 'stereo').right), [10, 20, 30]); eq(Array.from(AD.mixChannels(a, b, 'swap').left), [10, 20, 30]); eq(Array.from(AD.mixChannels(a, b, 'ch1').right), [1, 2, 3]);
    eq(Array.from(AD.mixChannels(a, b, 'mono').left), [5.5, 11, 16.5]); eq(AD.mixChannels(a, null, 'stereo').right.length, 3);
    const n = AD.normalize([Float64Array.from([5, 7, 9]), Float64Array.from([-1, 0, 1])]); near(Math.max(...n.chans[0].map(Math.abs)), AD.NORM_PEAK, 1e-12); near(n.chans[0][0] + n.chans[0][2], 0, 1e-12, 'mean removed');
    eq(Array.from(AD.normalize([new Float64Array(5)]).chans[0]), [0, 0, 0, 0, 0], 'silence stays silence');
    const t = AD.tonesOfValues([0, 255], { rate: 48000, noteMs: 100, gapMs: 0 });
    near(zeroCross(t, 100, 4700) / (4600 / 48000), 220, 12, 'byte 0 = 220 Hz'); near(zeroCross(t, 4900, 9500) / (4600 / 48000), 1760, 60, 'byte 255 = 1760 Hz'); ok(Math.abs(t[0]) < 0.05 && Math.abs(t[4799]) < 0.1, 'attack and release');
    const w = AD.wavFromFloat([Float64Array.from([0, 0.5, -0.5, 2, -2, NaN])], 44100), v = new DataView(w.buffer);
    eq(String.fromCharCode(...w.slice(0, 4)), 'RIFF'); eq(String.fromCharCode(...w.slice(8, 16)), 'WAVEfmt '); eq(v.getUint32(24, true), 44100); eq(w.length, 44 + 12);
    eq(v.getInt16(44 + 2, true), 16384); eq(v.getInt16(44 + 6, true), 32767); eq(v.getInt16(44 + 8, true), -32767); eq(v.getInt16(44 + 10, true), 0, 'NaN becomes silence');
  });
  test('filters: Butterworth zero phase low pass and high pass', () => {
    const fs = 1e6, lp = (f, fc) => { const y = F.lowpass(sine(4000, f, fs), fs, fc, 4); return Math.max(...y.slice(500, -500)); };
    near(lp(500, 5000), 1, 0.01, 'passband'); near(lp(5000, 5000), 0.5, 0.03, '-6 dB at the cut-off (zero phase: squared)'); ok(lp(50000, 5000) < 0.002, 'stopband');
    const rms = (y) => Math.sqrt(y.slice(500, -500).reduce((s, v) => s + v * v, 0) / (y.length - 1000)) * Math.SQRT2;
    const hp = (f, fc) => rms(F.highpass(sine(4000, f, fs), fs, fc, 4));
    ok(hp(500, 50000) < 0.01); near(hp(300000, 50000), 1, 0.02);
    eq(Array.from(F.lowpass(Float64Array.from([1, 2, 3]), fs, 0)), [1, 2, 3], 'cut-off 0 = off');
  });

  // ================= demodulation =================
  const fsd = 1e6, nd = 4064;
  function modulated(kind, { fc = 100e3, fm = 1e3, m = 0.5, dev = 5e3, pm = 1, A = 1, snr = 30, seed = 5, quant = 0, fs = fsd, n = nd } = {}) {
    const r = rng(seed), x = new Float64Array(n);
    let pw = A * A / 2 * (kind === 'am' ? 1 + m * m / 2 : 1); const sig = Math.sqrt(pw / 10 ** (snr / 10));
    for (let i = 0; i < n; i++) {
      const t = i / fs, c = 2 * Math.PI * fc * t + 0.3, mm = 2 * Math.PI * fm * t;
      let v = kind === 'am' ? A * (1 + m * Math.cos(mm)) * Math.cos(c) : kind === 'fm' ? A * Math.cos(c + dev / fm * Math.sin(mm)) : A * Math.cos(c + pm * Math.sin(mm));
      v += sig * r.g(); if (quant) v = Math.round(v * quant) / quant; x[i] = v;
    }
    return x;
  }
  test('demod: AM depth within 2 percentage points, carrier within 1 %, modulation frequency within 1 % (30 dB signal to noise)', () => {
    for (const m of [0.1, 0.3, 0.5, 0.8, 1.0]) for (const seed of [1, 2, 3]) {
      const r = DM.demodulate(modulated('am', { m, seed }), fsd);
      near(r.am.depth, m, 0.02, `depth ${m}`); rel(r.carrier.hz, 100e3, 0.01, 'carrier'); rel(r.mod.hz, 1e3, 0.01, 'modulation frequency'); eq(r.kind, 'am'); ok(r.mod.reliable);
    }
    const o = DM.demodulate(modulated('am', { m: 1.3 }), fsd); ok(o.am.over, 'over-modulation is flagged (the envelope touches zero)'); ok(o.am.depth > 0.97, 'reported as 100 % or more'); eq(DM.demodulate(modulated('am', { m: 0.5 }), fsd).am.over, false);
  });
  test('demod: FM deviation within 5 %, PM deviation within 5 %, carrier within 1 % (30 dB)', () => {
    for (const dev of [1e3, 2e3, 5e3, 10e3, 20e3]) for (const seed of [1, 2]) {
      const r = DM.demodulate(modulated('fm', { dev, seed }), fsd);
      rel(r.fm.devHz, dev, 0.05, `deviation ${dev}`); rel(r.carrier.hz, 100e3, 0.01, `carrier at deviation ${dev}`); rel(r.mod.hz, 1e3, 0.01, 'modulation frequency'); eq(r.kind, 'angle'); rel(r.fm.index, dev / 1e3, 0.06, 'index');
    }
    for (const pm of [0.3, 1, 2, 3]) { const r = DM.demodulate(modulated('pm', { pm }), fsd); rel(r.pm.devRad, pm, 0.05, `phase deviation ${pm}`); rel(r.carrier.hz, 100e3, 0.01); }
  });
  test('demod: other carriers, modulation frequencies and sample rates (1 %, 2 pp, 5 %)', () => {
    for (const [fc, fm, fs] of [[25e3, 2e3, 250e3], [300e3, 5e3, 2e6], [10e3, 1e3, 100e3], [1e6, 20e3, 10e6]]) {
      const am = DM.demodulate(modulated('am', { fc, fm, fs, m: 0.6, snr: 35 }), fs); near(am.am.depth, 0.6, 0.02, `AM ${fc}`); rel(am.carrier.hz, fc, 0.01); rel(am.mod.hz, fm, 0.01, `fm ${fm}`);
      const fmr = DM.demodulate(modulated('fm', { fc, fm, fs, dev: fm * 3, snr: 35 }), fs); rel(fmr.fm.devHz, fm * 3, 0.05, `FM ${fc}`); rel(fmr.carrier.hz, fc, 0.01);
    }
  });
  test('demod: noise tolerance (AM depth, FM deviation, SNR estimate) and the 8 bit quantisation of the scope', () => {
    for (const snr of [40, 30, 25]) {
      near(DM.demodulate(modulated('am', { m: 0.5, snr, seed: 9 }), fsd).am.depth, 0.5, 0.02, `AM at ${snr} dB`);
      rel(DM.demodulate(modulated('fm', { dev: 5e3, snr, seed: 9 }), fsd).fm.devHz, 5e3, 0.05, `FM at ${snr} dB`);
    }
    near(DM.demodulate(modulated('am', { m: 0.5, snr: 15, seed: 4 }), fsd).am.depth, 0.5, 0.05, 'AM at 15 dB: within 5 pp');
    for (const snr of [15, 20, 30, 40]) near(DM.demodulate(modulated('am', { m: 0.5, snr, seed: 3 }), fsd).snrDb, snr, 2, `SNR estimate at ${snr} dB`);
    const q = DM.demodulate(modulated('am', { m: 0.5, snr: 60, quant: 40, A: 1.0, seed: 6 }), fsd); near(q.am.depth, 0.5, 0.02, 'quantised to 8 bit'); near(q.snrDb, 10 * Math.log10((0.5 * 1.125) / ((1 / 40) ** 2 / 12)), 3, 'SNR of the quantisation noise');
  });
  test('demod: filters before and after, selection of a part of the record, curves for the audio widget', () => {
    const x = modulated('am', { m: 0.5, snr: 20, seed: 8 });
    const raw = DM.demodulate(x, fsd, { postLp: 0 }), lp = DM.demodulate(x, fsd, { postLp: 3000 });
    const noisy = (a) => { let s = 0, m = 0; for (const v of a) m += v; m /= a.length; for (const v of a) s += (v - m) ** 2; return Math.sqrt(s / a.length); };
    ok(noisy(lp.am.env) < noisy(raw.am.env), 'the post filter calms the curve'); near(lp.am.depth, 0.5, 0.02, 'depth with the post filter');
    const pre = DM.demodulate(x, fsd, { preLp: 300e3, postLp: 'auto' }); near(pre.am.depth, 0.5, 0.02, 'pre low pass 300 kHz'); eq(pre.preLp, 300e3);
    const part = DM.demodulate(x.slice(500, 3500), fsd); near(part.am.depth, 0.5, 0.03, 'part of the record'); eq(part.n, 3000);
    const c = DM.curveOf(lp, 'am'); near(c.data.reduce((s, v) => s + v, 0) / c.data.length, 0, 1e-9, 'mean removed'); eq(c.unit, 'V');
    eq(DM.curveOf(lp, 'fm').unit, 'Hz'); eq(DM.curveOf(lp, 'pm').unit, 'rad');
    near(DM.analytic(sine(1000, 50, 1000)).im[500], -Math.cos(2 * Math.PI * 50 * 500 / 1000), 0.02, 'Hilbert transform of a sine is -cosine');
    const none = DM.demodulate(modulated('am', { m: 0, snr: 30 }), fsd); eq(none.kind, 'none'); near(none.am.depth, 0, 0.03);
  });
  test('demod: records of the simulator (8 bit, its noise) AM 50 %, FM 5 kHz, PM 1 rad, and the adjustable depth', () => {
    const am = simFrame('am'), a = DM.demodulate(Float64Array.from(am.ch[0].counts), 1 / am.dt); near(a.am.depth, 0.5, 0.02); rel(a.carrier.hz, 100e3, 0.01); rel(a.mod.hz, 1e3, 0.01);
    const fm = simFrame('fm'), f = DM.demodulate(Float64Array.from(fm.ch[0].counts), 1 / fm.dt); rel(f.fm.devHz, 5e3, 0.05); rel(f.carrier.hz, 100e3, 0.01);
    const pm = simFrame('pm'), p = DM.demodulate(Float64Array.from(pm.ch[0].counts), 1 / pm.dt); rel(p.pm.devRad, 1, 0.05);
    for (const depth of [0.2, 0.8]) {
      const sc = new SimScope({ source: 'am', seed: 4 }); sc.setSource('am', true); sc.src.set({ depth, fm: 2000 });
      const r = decodeAcquire(sc.acquire()), c = Float64Array.from(r.ch1), d = DM.demodulate(c, 1e6);
      near(d.am.depth, depth, 0.02, `simulated depth ${depth}`); rel(d.mod.hz, 2000, 0.01, 'simulated modulation 2 kHz');
    }
    eq(SIM_SOURCES.am.build().set({ fc: 1234, fm: 777 }).fc, 1250, 'frequencies are multiples of 250 Hz (exactly periodic source)');
    // CH2 of every carrier is the modulating signal on the same clock
    const ch2 = Float64Array.from(am.ch[1].counts), pk = DM.spectralPeak(ch2, 1 / am.dt); rel(pk.hz, 1e3, 0.01);
  });
  test('sim: the audible chord has its three frequencies, the speech-like AM is AM and moves on with every record', () => {
    const f = simFrame('audible'), x = Float64Array.from(f.ch[0].counts, (c) => c * f.ch[0].vpc), fs = 1 / f.dt;
    near(fs, 50000, 1); const sp = spectrum(x, fs, { window: 'hann', size: 4096 }), pk = findPeaks(sp.mag, sp.df, { count: 3, spread: 3, floorDb: 60 }).map((p) => p.freq).sort((a, b) => a - b);
    near(pk[0], 440, 8); near(pk[1], 550, 8); near(pk[2], 660, 8);
    const sc = new SimScope({ source: 'speechAM', seed: 2 }); sc.setSource('speechAM', true);
    const r1 = decodeAcquire(sc.acquire()), r2 = decodeAcquire(sc.acquire()), d1 = DM.demodulate(Float64Array.from(r1.ch1), 250e3), d2 = DM.demodulate(Float64Array.from(r2.ch1), 250e3);
    eq(d1.kind, 'am'); rel(d1.carrier.hz, 25e3, 0.01); near(d1.am.depth, d2.am.depth, 1, 'depth of the voice'); ok(Math.abs(d1.am.env[500] - d2.am.env[500]) + Math.abs(d1.am.env[900] - d2.am.env[900]) > 0.01, 'the vowel changes between records');
  });

  // ================= video =================
  /** A record of the source as the scope takes it: the trigger point (sample 2022) on sync pulse p, noise sigma in counts, 8 bit, 125 counts per volt. */
  function recordAt(src, p, dt, { sigma = 0.7, seed = 1, shift = 0.4, vch = 1 } = {}) {
    const r = rng(seed), u0 = p.a + 0.1e-6 - 2022 * dt + shift * dt, v = VS.sampleVideo(src, u0, dt, 4064, vch), x = new Float64Array(v.length);
    for (let i = 0; i < v.length; i++) x[i] = Math.max(-128, Math.min(127, Math.round((vch === 1 ? v[i] * 125 : v[i] * 25) + sigma * r.g())));
    return { x, u0 };
  }
  const truthOf = (src, tu) => { const T = src.period; let best = null, bd = 1e9; for (const p of src.pulses) { if (p.kind !== 1) continue; const d = Math.abs((((tu - p.a) % T) + 1.5 * T) % T - T / 2); if (d < bd) { bd = d; best = p; } } return best; };
  test('videosim: frame timing of both norms (lines, field and line frequency, pulse counts, interlace half line)', () => {
    for (const nm of ['pal', 'ntsc']) {
      const s = VS.buildVideoSource({ norm: nm }), N = VS.NORMS[nm];
      rel(s.period, N.lines / N.lineHz, 1e-6, `${nm} frame period`); eq(s.pulses.filter((p) => p.kind === 1).length, nm === 'pal' ? 610 : 507);
      eq(s.pulses.filter((p) => p.kind === 3).length, 2 * N.nPulse); eq(s.pulses.filter((p) => p.kind === 2).length, 4 * N.nPulse);
      const nl = s.pulses.filter((p) => p.kind === 1 && p.field === 0), nb = s.pulses.filter((p) => p.kind === 1 && p.field === 1);
      eq([nl.length, nb.length], [N.A.lines, N.B.lines]);
      near(s.f1(nl[10].a + 1e-6) , N.syncV, 0.002, 'sync tip level'); near(s.f1(nl[10].a + 20e-6) , s.f1(nl[10].a - 5e-6) + 0, 1.1, 'inside the picture range');
    }
    ok(VS.NORMS.pal.A.first % 2 === 1 && VS.NORMS.pal.B.first % 2 === 1, 'one line grid');
  });
  test('video: norm and line frequency from the simulator records (PAL 15625 Hz, NTSC 15734 Hz) at several time bases, within 0.5 %', () => {
    for (const nm of ['pal', 'ntsc']) for (const dt of [100e-9, 200e-9, 400e-9, 1e-6]) {
      const src = VS.buildVideoSource({ norm: nm, moving: false, seed: 3 }), N = VS.NORMS[nm]; let good = 0;
      for (let k = 0; k < 24; k++) {
        const p = src.pulses[(k * 97) % src.pulses.length], { x } = recordAt(src, p, dt, { seed: k + 1, shift: (k % 5) / 5 }), an = VD.analyzeRecord(x, dt);
        ok(an.ok, `${nm} ${dt}: ${an.reason}`); rel(an.grid.lineHz, N.lineHz, 0.005, `${nm} line frequency`); eq(an.norm.key, nm, `${nm} norm`); good++;
      }
      eq(good, 24);
    }
    ok(/too long/.test(VD.analyzeRecord(new Float64Array(4064), 2e-6).reason), 'a sample period above 1.25 us is refused with a reason');
    const w = VD.normFromLineHz(15625), n = VD.normFromLineHz(15734.27); eq([w.key, w.sure, n.key, n.sure], ['pal', true, 'ntsc', true]); eq(VD.normFromLineHz(15680).sure, false, 'halfway between: not sure');
  });
  test('video: sync tip, blanking, sync amplitude in percent / IRE, white level and colour burst of a line', () => {
    for (const [nm, dt] of [['pal', 100e-9], ['pal', 200e-9], ['ntsc', 100e-9], ['ntsc', 200e-9]]) {
      const src = VS.buildVideoSource({ norm: nm, moving: false }), N = VS.NORMS[nm], p = src.pulses.find((q) => q.kind === 1 && q.field === 0 && q.line === N.activeFirst + 20);   // staircase rows: white at the left
      const { x } = recordAt(src, p, dt), an = VD.analyzeRecord(x, dt), L = an.lines.find((l) => Math.abs(l.pulse.t - 2022 * dt) < 3e-6);
      ok(L, 'the triggered line'); const m = L.m, ire = (v) => VD.toIre(v, m.blank, m.syncAmp, N);
      near(ire(m.tip), N.syncIre, 2.5, `${nm} sync tip in ${N.unit}`); near(ire(m.blank), 0, 1.5, 'blank'); near(ire(m.white), 100, 4, `${nm} white level`);
      ok(m.burstResolvable && m.burstPresent, `${nm} burst present at ${dt}`); near(m.burstPp / 125, 2 * N.burstAmpV, 0.12, `${nm} burst amplitude (about)`);
      const mono = buildNoBurst(nm), q2 = mono.pulses.find((q) => q.kind === 1 && q.field === 0 && q.line === N.activeFirst + 20), r2 = VD.analyzeRecord(recordAt(mono, q2, dt).x, dt), L2 = r2.lines.find((l) => Math.abs(l.pulse.t - 2022 * dt) < 3e-6);
      ok(L2.m.burstResolvable && !L2.m.burstPresent, `${nm} burst absent without a burst`);
    }
    const src = VS.buildVideoSource({ norm: 'pal', moving: false }), p = src.pulses.find((q) => q.kind === 1 && q.line === 100), an = VD.analyzeRecord(recordAt(src, p, 1e-6).x, 1e-6);
    ok(an.ok && !an.lines.find((l) => Math.abs(l.pulse.t - 2022e-6) < 3e-6).m.burstResolvable, 'at 1 us per sample the burst cannot be resolved and is not claimed');
    function buildNoBurst(nm) { return VS.buildVideoSource({ norm: nm, moving: false, burst: false }); }
  });
  test('video: field sync (broad pulses, equalising pulses), field A / B and line counting inside a field, for every trigger position', () => {
    for (const nm of ['pal', 'ntsc']) for (const dt of [200e-9, 400e-9, 1e-6]) {
      const src = VS.buildVideoSource({ norm: nm, moving: false, seed: 11 }); let rec = 0, withSync = 0, numbered = 0, wrong = 0, fieldsSeen = new Set();
      for (let k = 0; k < src.pulses.length; k += 3) {
        const p = src.pulses[k], { x, u0 } = recordAt(src, p, dt, { seed: k + 5, shift: (k % 7) / 7 }), an = VD.analyzeRecord(x, dt, { width: 64 });
        rec++; ok(an.ok, an.reason);
        if (an.vsync.found && an.vsync.complete) { withSync++; fieldsSeen.add(an.vsync.field); }
        for (const L of an.lines) { if (L.k === null) continue; numbered++; const t = truthOf(src, u0 + L.pulse.t); if (!((t.field === 0 ? 'A' : 'B') === L.field && t.line === L.k)) wrong++; }
      }
      eq(wrong, 0, `${nm} ${dt}: wrong line numbers`); ok(numbered > 0, 'some lines are numbered'); eq([...fieldsSeen].sort().join(''), 'AB', `${nm}: both fields recognised`);
      ok(withSync / rec < 0.5, 'the field sync is in a minority of the records (that is why a line trigger is needed)');
    }
    // a record with the whole vertical interval, norm told by the number of broad pulses
    const src = VS.buildVideoSource({ norm: 'ntsc', moving: false }), bp = src.pulses.filter((q) => q.kind === 3)[2], { x } = recordAt(src, bp, 1e-6), an = VD.analyzeRecord(x, 1e-6);
    ok(an.vsync.complete && an.vsync.nBroad === 6 && an.vsync.normBroad === 'ntsc', JSON.stringify(an.vsync));
    const sp = VS.buildVideoSource({ norm: 'pal', moving: false }), bp2 = sp.pulses.filter((q) => q.kind === 3)[2], a2 = VD.analyzeRecord(recordAt(sp, bp2, 1e-6).x, 1e-6); ok(a2.vsync.nBroad === 5 && a2.vsync.normBroad === 'pal');
  });
  test('video: a line trigger hint (field, line) numbers the whole record, a wrong hint far away numbers nothing', () => {
    const src = VS.buildVideoSource({ norm: 'pal', moving: false }), dt = 400e-9, p = src.pulses.find((q) => q.kind === 1 && q.field === 1 && q.line === 150), { x, u0 } = recordAt(src, p, dt);
    const an = VD.analyzeRecord(x, dt, { hint: { field: 'B', k: 150, t: 2022 * dt, tol: 3e-6 } });
    ok(an.numbered > 20, `numbered ${an.numbered}`); for (const L of an.lines) if (L.k !== null) { const t = truthOf(src, u0 + L.pulse.t); eq([L.field, L.k], [t.field ? 'B' : 'A', t.line]); }
    eq(VD.analyzeRecord(x, dt, { hint: { field: 'B', k: 150, t: 0.5 * 4064 * dt, tol: 0.2e-6 } }).numbered, 0, 'no sync pulse at the hinted time');
  });
  test('video: slow scan picture from a simulated line trigger is the test picture (both norms); coverage and counts are reported honestly', () => {
    for (const nm of ['pal', 'ntsc']) {
      const src = VS.buildVideoSource({ norm: nm, moving: false, scan: 'sweep', seed: 5 }), N = VS.NORMS[nm], dt = 200e-9, W = 320, sb = new VD.ScanBuffer(nm, W), H = sb.height;
      let t = 0, firstCov = null;
      for (let r = 0; r < 140; r++) {
        src.nextRecord(dt); const h = src.lastHint, p = src.pulses.find((q) => q.kind === 1 && q.s === h.slot), { x } = recordAt(src, p, dt, { seed: r + 1, shift: (r % 9) / 9 });
        const an = VD.analyzeRecord(x, dt, { width: W, hint: { field: h.field, k: h.k, t: 2022 * dt, tol: 3e-6 } }); sb.add(an, t += 100);
        if (r === 9) firstCov = sb.stats(t).coverage;
      }
      const st = sb.stats(t); eq(st.total, N.lines); eq(st.pictureTotal, 2 * N.activeLines); near(st.coverage, st.picture / st.pictureTotal, 1e-12);
      ok(firstCov > 0.05 && firstCov < 0.5, `after 10 records the coverage is partial and reported: ${firstCov}`); near(st.coverage, 1, 0.0001, 'all picture lines after 140 records');
      ok(st.captured <= st.total && st.captured >= 2 * N.activeLines, `captured ${st.captured}`);
      let err = 0, cnt = 0, bad = 0;
      for (const [key, v] of sb.lines) {
        const field = key < 1024 ? 'A' : 'B', k = key % 1024, row = sb.rowOf(field, k); if (row < 0) continue;
        for (let j = 0; j < W; j++) { const e = Math.abs(v.luma[j] - VS.patternLuma(row, (j + 0.5) / W, H, 0.3)); err += e; cnt++; if (e > 0.12) bad++; }
      }
      ok(err / cnt < 0.02, `${nm}: mean luma error ${err / cnt}`); ok(bad / cnt < 0.03, `${nm}: ${bad} of ${cnt} pixels off by more than 12 % (edges only)`);
      const im = sb.render(t, { ageMs: 1e9 }), px = (row, j) => im.data[(row * W + j) * 4];
      near(px(10, 10) / 255, VS.patternLuma(10, 10.5 / W, H), 0.06, 'rendered pixel of the white bar'); near(px(Math.round(H * 0.52), 300) / 255, 300.5 / W, 0.06, 'gradient');
    }
  });
  test('video: free-running records number only a few lines near the field sync; the coverage says so (about 3 % of the lines live)', () => {
    const src = VS.buildVideoSource({ norm: 'pal', moving: false, seed: 9 }), dt = 400e-9, sb = new VD.ScanBuffer('pal', 160); let nrec = 0;
    for (let r = 0; r < 150; r++) {
      src.nextRecord(dt); const e = src.edges[0], p = src.pulses.find((q) => Math.abs(q.a - e.a - 1e-9) < 1e-12), { x } = recordAt(src, p, dt, { seed: r + 1 });
      sb.add(VD.analyzeRecord(x, dt, { width: 160 }), r * 10); nrec++;
    }
    const st = sb.stats(1500); ok(st.coverage < 0.3, `coverage ${st.coverage}`); ok(st.numberedRecords / st.records < 0.35, `${st.numberedRecords} of ${st.records} records had numbers`);
    ok(st.captured < 0.5 * st.total, 'fewer than half of the lines');
    // lines captured near the field sync are the top and bottom of the field (k small or k near the end), none in the middle of the picture
    let mid = 0; for (const key of sb.lines.keys()) { const k = key % 1024; if (k > 40 && k < 265) mid++; } eq(mid, 0, 'nothing in the middle of the field without a line trigger');
  });
  test('video: age of the lines (older lines paler), reset, width change, empty picture', () => {
    const sb = new VD.ScanBuffer('pal', 8), line = (v) => ({ lines: [{ k: 20, field: 'A', luma: new Float32Array(8).fill(v), m: {}, wave: null }] });
    sb.add(line(1), 1000); const row = sb.rowOf('A', 20); ok(row >= 0);
    const fresh = sb.render(1000, { ageMs: 10000 }), old = sb.render(11000, { ageMs: 10000 }), mid = sb.render(6000, { ageMs: 10000 });
    eq(fresh.data[row * 8 * 4], 255); near(old.data[row * 8 * 4], 26 + (255 - 26) * 0.25, 1.5, 'after the fade time: 25 %'); ok(mid.data[row * 8 * 4] < 255 && mid.data[row * 8 * 4] > old.data[row * 8 * 4], 'in between');
    eq(sb.render(1000, { empty: [9, 9, 9], fields: 'B' }).data[row * 8 * 4], 9, 'the field that is not shown stays empty');
    eq(sb.stats(2000).newestMs, 1000); eq(sb.stats(0).captured, 1); sb.reset(); eq(sb.stats(0).captured, 0); eq(sb.stats(0).coverage, 0); eq(sb.stats(0).newestMs, null);
    sb.setNorm('ntsc', 16); eq([sb.width, sb.N.key, sb.height], [16, 'ntsc', 480]);
  });
  test('video: noise tolerance of sync detection, norm and line frequency (sigma 0.7, 3 and 5 counts on a 37 count sync)', () => {
    for (const sigma of [0.7, 3, 5]) for (const nm of ['pal', 'ntsc']) {
      const src = VS.buildVideoSource({ norm: nm, moving: false }), N = VS.NORMS[nm]; let ok2 = 0;
      for (let k = 0; k < 20; k++) {
        const p = src.pulses[(k * 61) % src.pulses.length], { x } = recordAt(src, p, 200e-9, { sigma, seed: k + 3 }), an = VD.analyzeRecord(x, 200e-9);
        if (an.ok && an.norm.key === nm && Math.abs(an.grid.lineHz / N.lineHz - 1) < 0.005) ok2++;
      }
      ok(ok2 >= (sigma > 4 ? 17 : 19), `${nm} sigma ${sigma}: ${ok2} of 20 records recognised`);
    }
    eq(VD.analyzeRecord(new Float64Array(4064).map((_, i) => Math.sin(i / 7) * 40), 1e-7).ok, false, 'a sine is no video'); eq(VD.analyzeRecord(new Float64Array(4064), 1e-7).ok, false, 'flat line');
    const rr = rng(4); eq(VD.analyzeRecord(Float64Array.from({ length: 4064 }, () => 30 * rr.g()), 1e-7).ok, false, 'noise is no video');
  });
  test('sim: the video sources keep one clock on both channels (CH2 = composite sync), trigger on a sync pulse, and the sweep source steps through the lines', () => {
    for (const nm of ['pal', 'ntsc', 'pal_scan', 'ntsc_scan']) {
      const f = simFrame(nm), dt = f.dt; ok(f.triggered); eq(f.ch[0].counts.length, 4064);
      const a = VD.analyzeRecord(Float64Array.from(f.ch[0].counts, (c) => c * f.ch[0].vpc), dt), b = VD.estimateLevels(Float64Array.from(f.ch[1].counts), dt);
      ok(a.ok, `${nm}: ${a.reason}`); ok(b === null || b.blank !== undefined);
      const c2 = Float64Array.from(f.ch[1].counts), pulses2 = []; for (let i = 1; i < c2.length; i++) if (c2[i - 1] < 40 && c2[i] >= 40) pulses2.push(i * dt);
      const p1 = a.pulses.map((p) => p.t); let match = 0; for (const t of p1) if (pulses2.some((u) => Math.abs(u - t) < 0.6e-6)) match++;
      ok(match >= p1.length - 1, `${nm}: ${match} of ${p1.length} sync pulses of CH1 are on CH2 at the same time`);
      eq(f.status.timebase, SIM_SOURCES[nm].tb);
    }
    const sc = new SimScope({ source: 'pal_scan', seed: 1 }); sc.setSource('pal_scan', true); const seen = new Set();
    for (let r = 0; r < 40; r++) { sc.acquire(); const h = sc.src.lastHint; ok(h && h.k >= 0 && h.k < 305); seen.add(`${h.field}${h.k}`); }
    ok(seen.size === 40, 'every record starts on another line'); eq(SIM_SOURCES.pal_scan.tb, 13); eq(sc.samplePeriodNs, 200);
  });
}
