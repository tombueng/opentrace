// Demodulator of AM, FM and PM from one captured record (4064 samples): analytic signal (Hilbert transform by FFT), envelope, instantaneous
// frequency and phase, carrier, depth, deviation, modulation frequency and an SNR estimate. Pure functions (no DOM); tested in tests/media_tests.js.
// Not a receiver: records have dead time between them, so a continuous signal cannot be followed; the Audio widget can loop or chain the result.
import { fft } from '../dsp.js';
import { lowpass, mean } from './filters.js';

const pow2 = (n) => { let p = 8; while (p < n) p <<= 1; return p; };
const pct = (sorted, p) => { const i = (sorted.length - 1) * p, a = Math.floor(i), b = Math.min(sorted.length - 1, a + 1); return sorted[a] + (sorted[b] - sorted[a]) * (i - a); };
const sortedCopy = (x) => Float64Array.from(x).sort();

/** Analytic signal x + j H(x) of a real signal (one-sided spectrum, FFT of the next power of two with zero padding). Returns {re, im} of the same length as x.
 *  The ends of the record (a few carrier periods) are not reliable because the record is cut. */
export function analytic(x) {
  const n = x.length, N = pow2(n), re = new Float64Array(N), im = new Float64Array(N);
  re.set(x);
  fft(re, im);
  for (let k = 1; k < N / 2; k++) { re[k] *= 2; im[k] *= 2; }
  for (let k = N / 2 + 1; k < N; k++) { re[k] = 0; im[k] = 0; }
  for (let k = 0; k < N; k++) im[k] = -im[k];
  fft(re, im);
  for (let k = 0; k < N; k++) { re[k] /= N; im[k] = -im[k] / N; }
  return { re: re.slice(0, n), im: im.slice(0, n) };
}

/** Frequency of the largest peak of the amplitude spectrum of x (Hann window, zero padded to 4 x the length, parabolic interpolation on the log magnitude).
 *  minHz / maxHz limit the search. Returns {hz, amp (peak amplitude of the sine), snr (peak to median of the spectrum, linear)} or null. */
export function spectralPeak(x, fs, { minHz = 0, maxHz = fs / 2, pad = 4 } = {}) {
  const n = x.length, N = pow2(n * pad), m = mean(x), re = new Float64Array(N), im = new Float64Array(N);
  let sw = 0;
  for (let i = 0; i < n; i++) { const w = 0.5 - 0.5 * Math.cos(2 * Math.PI * (i + 0.5) / n); re[i] = (x[i] - m) * w; sw += w; }
  fft(re, im);
  const half = N / 2, mag = new Float64Array(half + 1), df = fs / N;
  for (let k = 0; k <= half; k++) mag[k] = Math.hypot(re[k], im[k]);
  const k0 = Math.max(2, Math.ceil(minHz / df)), k1 = Math.min(half - 2, Math.floor(maxHz / df));
  let best = -1, kb = -1;
  for (let k = k0; k <= k1; k++) if (mag[k] > best) { best = mag[k]; kb = k; }
  if (kb < 0 || !(best > 0)) return null;
  const a = Math.log(mag[kb - 1] + 1e-300), b = Math.log(mag[kb] + 1e-300), c = Math.log(mag[kb + 1] + 1e-300), den = a - 2 * b + c, d = den !== 0 ? 0.5 * (a - c) / den : 0;
  const med = pct(sortedCopy(mag.subarray(k0, k1 + 1)), 0.5);
  return { hz: (kb + Math.max(-0.5, Math.min(0.5, d))) * df, amp: 2 * best / sw, snr: med > 0 ? best / med : Infinity };
}

/** Least squares fit of a cosine of frequency f (and a constant) to y sampled at fs: {amp, phase, offset, resid (rms of the rest)}. */
export function toneFit(y, fs, f) {
  const n = y.length, w = 2 * Math.PI * f / fs;
  let sc = 0, ss = 0, scc = 0, sss = 0, scs = 0, sy = 0, syc = 0, sys = 0;
  for (let i = 0; i < n; i++) { const c = Math.cos(w * i), s = Math.sin(w * i), v = y[i]; sc += c; ss += s; scc += c * c; sss += s * s; scs += c * s; sy += v; syc += v * c; sys += v * s; }
  // normal equations of [1, c, s]
  const M = [[n, sc, ss], [sc, scc, scs], [ss, scs, sss]], r = [sy, syc, sys];
  const det = (a) => a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0]) + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]);
  const D = det(M);
  if (!Number.isFinite(D) || Math.abs(D) < 1e-12) return { amp: 0, phase: 0, offset: mean(y), resid: 0 };
  const sol = [0, 1, 2].map((k) => det(M.map((row, i) => row.map((v, j) => (j === k ? r[i] : v)))) / D);
  let e = 0;
  for (let i = 0; i < n; i++) { const d = y[i] - (sol[0] + sol[1] * Math.cos(w * i) + sol[2] * Math.sin(w * i)); e += d * d; }
  return { amp: Math.hypot(sol[1], sol[2]), phase: Math.atan2(-sol[2], sol[1]), offset: sol[0], resid: Math.sqrt(e / n) };
}

/** Signal to noise ratio of the record in dB: the noise floor is the median of the power spectrum (corrected for the chi-square distribution),
 *  assumed white; signal = total power minus the noise power. About +-1.5 dB for a carrier with sidebands that fills less than a quarter of the band.
 *  Quantisation noise counts as noise. Returns NaN when no signal is found. */
export function snrEstimate(x, fs) {
  const n = x.length, N = pow2(n), m = mean(x), re = new Float64Array(N), im = new Float64Array(N);
  for (let i = 0; i < n; i++) re[i] = (x[i] - m) * (0.5 - 0.5 * Math.cos(2 * Math.PI * (i + 0.5) / n));
  fft(re, im);
  const half = N / 2, P = new Float64Array(half - 3);
  let tot = 0;
  for (let k = 2; k < half - 1; k++) { P[k - 2] = re[k] * re[k] + im[k] * im[k]; tot += P[k - 2]; }
  const noiseBin = pct(sortedCopy(P), 0.5) / Math.LN2, noise = noiseBin * P.length, sig = tot - noise;
  void fs;
  return sig > 0 && noise > 0 ? 10 * Math.log10(sig / noise) : NaN;
}

/** Demodulates one record.
 *  x: samples (any unit: volts or counts), fs: sample rate in Hz.
 *  opts: preLp (Hz, 0 = off: low pass on the RF signal before the demodulation), postLp (Hz | 'auto' | 0: low pass on the demodulated curve; auto = 8 x the modulation frequency),
 *        trim (fraction of the record cut away at each end, default 0.05: the ends of a cut record are not reliable), carrier (Hz: use this carrier, else it is estimated).
 *  Returns {fs, n, edge, t0 (s, start of the trimmed curves in the record), carrier {hz, peakHz, meanHz, amp}, mod {hz, reliable, cycles}, snrDb, kind,
 *           am {env, depth, rangeDepth, toneDepth, carrierAmp, over (the envelope touches zero: 100 % or more; the depth cannot be told beyond that)}, fm {inst, devHz, rangeDevHz, toneDevHz, index}, pm {phase, devRad, rangeDevRad, toneDevRad}, postLp, preLp, cleanedPre}.
 *  The curves env, inst, phase are trimmed by `edge` samples at each end. */
export function demodulate(x, fs, opts = {}) {
  const n = x.length, trim = opts.trim ?? 0.05, edge = Math.max(4, Math.round(n * trim));
  const base = new Float64Array(n), m0 = mean(x);
  for (let i = 0; i < n; i++) base[i] = x[i] - m0;
  const snrDb = snrEstimate(base, fs);
  const rf = opts.preLp > 0 ? lowpass(base, fs, Math.min(opts.preLp, fs * 0.45), 4) : base;
  const z = analytic(rf);
  const a = edge, b = n - edge, len = b - a;
  // phase steps and instantaneous frequency
  const d = new Float64Array(n - 1);
  for (let i = 0; i < n - 1; i++) d[i] = Math.atan2(z.im[i + 1] * z.re[i] - z.re[i + 1] * z.im[i], z.re[i + 1] * z.re[i] + z.im[i + 1] * z.im[i]);
  const finst = new Float64Array(n);
  for (let i = 0; i < n; i++) finst[i] = fs / (2 * Math.PI) * ((i > 0 ? d[i - 1] : d[0]) + (i < n - 1 ? d[i] : d[n - 2])) / 2;
  const ph = new Float64Array(n);
  for (let i = 1; i < n; i++) ph[i] = ph[i - 1] + d[i - 1];
  // carrier: slope of the unwrapped phase (exact for a modulation with zero mean) and the spectral peak
  let st = 0, sp = 0, stt = 0, stp = 0;
  for (let i = a; i < b; i++) { const t = i - a; st += t; sp += ph[i]; stt += t * t; stp += t * ph[i]; }
  const slope = (len * stp - st * sp) / (len * stt - st * st), icpt = (sp - slope * st) / len;
  const meanHz = slope * fs / (2 * Math.PI);
  const pk = spectralPeak(rf, fs, { minHz: fs * 0.002 });
  const peakHz = pk ? pk.hz : NaN;
  // carrier: the slope of the phase is exact for a frequency or phase modulated carrier (the spectral peak can be a sideband), but breaks down when the envelope
  // dips towards zero (deep AM, the phase jumps there); then the spectral peak, which is the carrier itself, is better
  let ea = 1e300, eb = -1e300; for (let i = a; i < b; i++) { const v = Math.hypot(z.re[i], z.im[i]); if (v < ea) ea = v; if (v > eb) eb = v; }
  const flatEnv = eb > 0 && ea / eb > 0.5;
  let carrierHz = opts.carrier > 0 ? opts.carrier : (Number.isFinite(meanHz) && meanHz > 0 && (flatEnv || !Number.isFinite(peakHz)) ? meanHz : peakHz);
  if (!Number.isFinite(carrierHz)) carrierHz = Number.isFinite(meanHz) ? meanHz : 0;
  // raw curves, trimmed
  const envRaw = new Float64Array(n), phRes = new Float64Array(n);
  for (let i = 0; i < n; i++) { envRaw[i] = Math.hypot(z.re[i], z.im[i]); phRes[i] = ph[i] - (icpt + slope * (i - a)); }
  const cut = (arr) => arr.slice(a, b);
  // modulation frequency: from the strongest of the three curves (relative to its own noise), else from the envelope
  const modOf = (y) => (len > 16 ? spectralPeak(y, fs, { minHz: 1.5 * fs / len }) : null);
  const lp = (arr, c) => (c > 0 ? lowpass(arr, fs, Math.min(c, fs * 0.45), 4) : arr);
  let post = opts.postLp;
  let cEnv = cut(envRaw), cInst = cut(finst), cPh = cut(phRes);
  let mAm = modOf(cEnv), mFm = modOf(cInst);
  // a first low pass at a generous cut-off (carrier / 4 .. fs / 10) takes the worst of the noise away before the tone search
  const pre1 = Math.min(fs * 0.1, Math.max(carrierHz / 4, fs * 0.01));
  if (post === 'auto' || post === undefined) {
    const e1 = lp(envRaw, pre1), i1 = lp(finst, pre1);
    mAm = modOf(cut(e1)); mFm = modOf(cut(i1));
    const fmGuess = [mAm, mFm].filter(Boolean).sort((p, q) => q.snr - p.snr)[0];
    post = fmGuess ? Math.min(Math.max(8 * fmGuess.hz, fs / 400), fs * 0.1) : fs / 20;
  }
  const env = cut(lp(envRaw, post)), inst = cut(lp(finst, post)), phase = cut(lp(phRes, post));
  mAm = modOf(env); mFm = modOf(inst);
  // AM
  const sEnv = sortedCopy(env), e01 = pct(sEnv, 0.01), e99 = pct(sEnv, 0.99), carrierAmp = mean(env);
  const depth = e99 + e01 > 0 ? (e99 - e01) / (e99 + e01) : 0;
  const best = [mAm, mFm].filter(Boolean).sort((p, q) => q.snr - p.snr)[0] || null;
  const amTone = mAm ? toneFit(env, fs, mAm.hz) : null;
  const toneDepth = amTone && amTone.offset > 0 ? amTone.amp / amTone.offset : 0;
  // FM
  const sInst = sortedCopy(inst), f01 = pct(sInst, 0.01), f99 = pct(sInst, 0.99), devHz = (f99 - f01) / 2;
  const fmTone = mFm ? toneFit(inst, fs, mFm.hz) : null, toneDevHz = fmTone ? fmTone.amp : 0;
  // PM
  const sPh = sortedCopy(phase), p01 = pct(sPh, 0.01), p99 = pct(sPh, 0.99), devRad = (p99 - p01) / 2;
  const pmTone = mFm ? toneFit(phase, fs, mFm.hz) : null, toneDevRad = pmTone ? pmTone.amp : 0;
  // what is modulated: the angle modulation is seen when the frequency curve has a tone well above the noise of the curve
  const amSig = amTone && amTone.resid > 0 ? amTone.amp / amTone.resid : (toneDepth > 0 ? Infinity : 0), fmSig = fmTone && fmTone.resid > 0 ? fmTone.amp / fmTone.resid : (toneDevHz > 0 ? Infinity : 0);
  // headline values: the fitted tone when the modulation is sine-like (tone well above the rest), else the 1 % .. 99 % range of the curve (speech, other waveforms)
  const sineLike = (t) => !!t && t.resid > 0 && t.amp / t.resid > 5;
  const depthOut = sineLike(amTone) && toneDepth > 0 ? toneDepth : depth, devOut = sineLike(fmTone) ? toneDevHz : devHz, devRadOut = sineLike(pmTone) ? toneDevRad : devRad;
  const amFound = (amSig > 4 && toneDepth > 0.02) || depth > 0.12;
  const kind = amFound ? (fmSig > 4 && toneDevHz > 0.002 * carrierHz ? 'am+angle' : 'am') : fmSig > 4 && toneDevHz > 0.002 * carrierHz ? 'angle' : 'none';
  const modHz = kind === 'am' ? (mAm ? mAm.hz : 0) : (mFm ? mFm.hz : mAm ? mAm.hz : 0), cycles = modHz > 0 ? modHz * len / fs : 0;
  return { fs, n, edge, t0: edge / fs, preLp: opts.preLp || 0, postLp: post,
    carrier: { hz: carrierHz, peakHz, meanHz, amp: pk ? pk.amp : NaN },
    mod: { hz: modHz, cycles, reliable: cycles >= 2.5, snr: best ? best.snr : 0 },
    snrDb, kind,
    am: { env, depth: depthOut, rangeDepth: depth, toneDepth, carrierAmp, over: depthOut > 0.97 },
    fm: { inst, devHz: devOut, rangeDevHz: devHz, toneDevHz, index: modHz > 0 ? devOut / modHz : 0 },
    pm: { phase, devRad: devRadOut, rangeDevRad: devRad, toneDevRad } };
}

/** The curve of a mode as audio-ready data: mean removed. mode 'am' | 'fm' | 'pm'. Returns {data, unit, label}. */
export function curveOf(res, mode) {
  const src = mode === 'fm' ? res.fm.inst : mode === 'pm' ? res.pm.phase : res.am.env, m = mean(src), data = new Float64Array(src.length);
  for (let i = 0; i < src.length; i++) data[i] = src[i] - m;
  return { data, unit: mode === 'fm' ? 'Hz' : mode === 'pm' ? 'rad' : 'V', label: mode === 'fm' ? 'FM (instantaneous frequency)' : mode === 'pm' ? 'PM (phase)' : 'AM (envelope)' };
}
