// Audio signal processing (pure functions, no DOM, no Web Audio): resampling, bat mode (time expansion, heterodyne), mixing, normalisation, limiter,
// fades and crossfades, loops, sound patterns of bus data, WAV bytes. Tested in tests/media_tests.js.
// Records have dead time between them: chainRecords joins them with a crossfade, so the seams are hidden, not repaired.
import { lowpass, removeMean } from './filters.js';

/** Highest sample value that leaves this module (the limiter never lets a sample pass above it). */
export const AUDIO_LIMIT = 0.9;
/** Peak the normalisation aims for before the master volume (the volume then only turns down). */
export const NORM_PEAK = 0.8;

const finite = (v) => (Number.isFinite(v) ? v : 0);

/** Peak and RMS of x, linear and in dB full scale (-Infinity for silence). */
export function levelStats(x) {
  let pk = 0, s = 0;
  for (let i = 0; i < x.length; i++) { const a = Math.abs(finite(x[i])); if (a > pk) pk = a; s += a * a; }
  const rms = x.length ? Math.sqrt(s / x.length) : 0, db = (v) => (v > 0 ? 20 * Math.log10(v) : -Infinity);
  return { peak: pk, rms, peakDb: db(pk), rmsDb: db(rms) };
}

/** Scales the list of channels by one common factor so that the largest peak is `peak`; the mean of each channel is removed first.
 *  Returns {chans, gain}. Silence (peak 0) stays silence. */
export function normalize(chans, peak = NORM_PEAK) {
  const c = chans.map((x) => (x ? removeMean(x) : null));
  let m = 0;
  for (const x of c) if (x) for (let i = 0; i < x.length; i++) { const a = Math.abs(x[i]); if (a > m) m = a; }
  const g = m > 1e-12 ? peak / m : 0;
  return { chans: c.map((x) => (x ? x.map((v) => v * g) : null)), gain: g };
}

/** Limiter: soft knee (tanh) above `knee` x limit, then a hard clamp. No output sample is ever larger than `limit` in magnitude; NaN and Infinity become 0 (clamped for Infinity). New array. */
export function limiter(x, limit = AUDIO_LIMIT, knee = 0.75) {
  const y = new Float64Array(x.length), k = knee * limit, room = limit - k;
  for (let i = 0; i < x.length; i++) {
    let v = x[i];
    if (Number.isNaN(v)) { y[i] = 0; continue; }
    const a = Math.abs(v);
    if (a > k) { v = Math.sign(v) * (k + room * Math.tanh((a - k) / room)); }
    y[i] = Math.max(-limit, Math.min(limit, v));
  }
  return y;
}

/** Raised-cosine fade in over the first nIn and fade out over the last nOut samples (new array). */
export function fadeEnds(x, nIn, nOut) {
  const y = Float64Array.from(x), n = y.length;
  nIn = Math.min(nIn | 0, n >> 1); nOut = Math.min(nOut | 0, n >> 1);
  for (let i = 0; i < nIn; i++) y[i] *= 0.5 - 0.5 * Math.cos(Math.PI * (i + 0.5) / nIn);
  for (let i = 0; i < nOut; i++) y[n - 1 - i] *= 0.5 - 0.5 * Math.cos(Math.PI * (i + 0.5) / nOut);
  return y;
}

/** Joins records one after another; at each seam the last `nCross` samples of the earlier record are crossfaded into the first `nCross` of the next one
 *  (equal-power: sine / cosine weights). Output length = sum of the lengths - (count - 1) x nCross. */
export function chainRecords(list, nCross) {
  const parts = list.filter((x) => x && x.length);
  if (!parts.length) return new Float64Array(0);
  const c = Math.max(0, Math.min(nCross | 0, ...parts.map((p) => (p.length >> 1))));
  let total = 0; for (const p of parts) total += p.length; total -= (parts.length - 1) * c;
  const out = new Float64Array(total);
  let pos = 0;
  parts.forEach((p, k) => {
    const start = k === 0 ? 0 : c;                                   // the first c samples of a later record are in the crossfade already
    if (k > 0) for (let j = 0; j < c; j++) { const w = (j + 0.5) / c, a = Math.cos(w * Math.PI / 2), b = Math.sin(w * Math.PI / 2); out[pos - c + j] = out[pos - c + j] * a + p[j] * b; }
    out.set(p.subarray ? p.subarray(start) : p.slice(start), pos);
    pos += p.length - start;
  });
  return out;
}

/** A record made loop-ready: the end is crossfaded into the samples that would follow it when it starts again, so that playing it in a loop has no jump.
 *  Output length n - c. */
export function loopable(x, c) {
  const n = x.length; c = Math.max(0, Math.min(c | 0, (n >> 1) - 1));
  if (c === 0) return Float64Array.from(x);
  const L = n - c, y = new Float64Array(L);
  for (let i = 0; i < L - c; i++) y[i] = x[c + i];
  for (let j = 0; j < c; j++) { const w = (j + 0.5) / c; y[L - c + j] = x[n - c + j] * Math.cos(w * Math.PI / 2) + x[j] * Math.sin(w * Math.PI / 2); }
  return y;
}

/** Resamples x by ratio = rateOut / rateIn with windowed sinc interpolation (Hann window, 2 x `half` taps); when the rate goes down, the cut-off follows the
 *  lower rate (anti-aliasing). Output length round(n x ratio). */
export function resample(x, ratio, half = 12) {
  const n = x.length, m = Math.max(1, Math.round(n * ratio)), y = new Float64Array(m), fc = Math.min(1, ratio) * 0.97, inv = 1 / ratio;
  for (let i = 0; i < m; i++) {
    const p = i * inv, span = half / fc;
    let s = 0, wsum = 0;
    for (let j = Math.max(0, Math.ceil(p - span)); j <= Math.min(n - 1, Math.floor(p + span)); j++) {
      const d = (j - p) * fc, w = d === 0 ? 1 : Math.sin(Math.PI * d) / (Math.PI * d), wn = 0.5 + 0.5 * Math.cos(Math.PI * (j - p) / span);
      s += x[j] * w * wn; wsum += w * wn;
    }
    y[i] = wsum !== 0 ? s / wsum : 0;
  }
  return y;
}

/** Heterodyne ("bat detector"): multiplies by a local oscillator of frequency fLo and low-passes at `cut`; a tone of frequency f is heard at |f - fLo|. Duration unchanged. */
export function heterodyne(x, fs, fLo, cut) {
  const y = new Float64Array(x.length), w = 2 * Math.PI * fLo / fs;
  for (let i = 0; i < x.length; i++) y[i] = 2 * x[i] * Math.cos(w * i);
  return lowpass(y, fs, Math.min(cut, fs * 0.45), 4);
}

/** Channels for the two ears from the two scope channels. mode: 'stereo' (CH1 left, CH2 right), 'swap', 'ch1' (both ears), 'ch2', 'mono' (average of both). */
export function mixChannels(a, b, mode = 'stereo') {
  const n = Math.max(a ? a.length : 0, b ? b.length : 0), z = new Float64Array(n), A = a || z, B = b || z;
  if (mode === 'ch1') return { left: A, right: A };
  if (mode === 'ch2') return { left: B, right: B };
  if (mode === 'swap') return { left: B, right: A };
  if (mode === 'mono') { const m = new Float64Array(n); for (let i = 0; i < n; i++) m[i] = 0.5 * ((A[i] || 0) + (B[i] || 0)); return { left: m, right: m }; }
  return { left: A, right: B };
}

/** One buffer for playback. in: {a, b} the two channels (arrays, b may be null), fs: sample rate of the record, ctxRate: rate of the sound card.
 *  opts: mode 'direct' | 'expand' | 'hetero'; playRate (Hz, direct: the samples are played as if recorded at this rate; 0 or null = the real rate fs, so the pitch is right);
 *  speed (1 = as is: playing faster raises the pitch); expand (time expansion factor N, pitch / N, N times as long); lo, cut (heterodyne, Hz); mix; fadeMs.
 *  Returns {left, right, rate, pitchFactor (heard frequency = real frequency x this, for direct and expand), seconds, gain}. The result is normalised and limited
 *  (peak <= AUDIO_LIMIT); the master volume is applied by the player. */
export function prepareAudio({ a, b }, fs, ctxRate, opts = {}) {
  const { mode = 'direct', playRate = 0, speed = 1, expand = 8, lo = 40000, cut = 8000, mix = 'stereo', fadeMs = 5 } = opts;
  let x = a, y = b, rate;                                       // rate: the rate at which the samples are heard
  if (mode === 'hetero') {
    x = a ? heterodyne(a, fs, lo, cut) : null; y = b ? heterodyne(b, fs, lo, cut) : null; rate = fs * speed;
    const dec = Math.max(1, Math.floor(fs / (cut * 4)));        // heterodyne output is band limited: reduce the rate before the sound card (cheaper)
    if (dec > 1) { x = x ? resample(x, 1 / dec) : null; y = y ? resample(y, 1 / dec) : null; rate = fs * speed / dec; }
  } else if (mode === 'expand') rate = fs / Math.max(1, expand) * speed;
  else rate = (playRate > 0 ? playRate : fs) * speed;
  const pitchFactor = rate / fs;
  const m = mixChannels(x, y, mix), ratio = ctxRate / rate;
  const n0 = normalize([m.left, m.right]);
  let L = n0.chans[0], R = n0.chans[1];
  if (ratio !== 1) { L = resample(L, ratio); R = L === n0.chans[0] ? R : resample(R, ratio); }
  const f = Math.round(fadeMs * 1e-3 * ctxRate);
  L = limiter(fadeEnds(L, f, f)); R = limiter(fadeEnds(R, f, f));
  return { left: L, right: R, rate: ctxRate, pitchFactor: mode === 'hetero' ? null : pitchFactor, seconds: L.length / ctxRate, gain: n0.gain };
}

/** Sound pattern of bus data: every value (0 .. maxValue) becomes a short tone, frequency on a logarithmic scale from fLow to fHigh.
 *  Returns Float64Array at `rate`. Attack and release of 8 % of the tone avoid clicks. */
export function tonesOfValues(values, { rate = 44100, fLow = 220, fHigh = 1760, maxValue = 255, noteMs = 70, gapMs = 20 } = {}) {
  const nn = Math.round(noteMs * 1e-3 * rate), ng = Math.round(gapMs * 1e-3 * rate), out = new Float64Array(Math.max(1, values.length) * (nn + ng));
  values.forEach((v, k) => {
    const f = fLow * Math.pow(fHigh / fLow, Math.max(0, Math.min(1, v / maxValue))), at = Math.max(1, Math.round(nn * 0.08));
    for (let i = 0; i < nn; i++) { const env = Math.min(1, i / at, (nn - 1 - i) / at); out[k * (nn + ng) + i] = 0.8 * env * Math.sin(2 * Math.PI * f * i / rate); }
  });
  return out;
}

/** 16 bit PCM WAV of one or two channels (arrays of -1 .. 1; samples beyond are clamped). Returns Uint8Array. */
export function wavFromFloat(chans, rate) {
  const nch = chans.length, frames = chans[0].length, data = new Uint8Array(44 + frames * nch * 2), v = new DataView(data.buffer);
  const tag = (o, t) => { for (let i = 0; i < 4; i++) data[o + i] = t.charCodeAt(i); };
  tag(0, 'RIFF'); v.setUint32(4, 36 + frames * nch * 2, true); tag(8, 'WAVE'); tag(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, nch, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * nch * 2, true); v.setUint16(32, nch * 2, true); v.setUint16(34, 16, true); tag(36, 'data'); v.setUint32(40, frames * nch * 2, true);
  for (let i = 0; i < frames; i++) for (let k = 0; k < nch; k++) v.setInt16(44 + (i * nch + k) * 2, Math.round(Math.max(-1, Math.min(1, finite(chans[k][i]))) * 32767), true);
  return data;
}

/** Master gain of the volume slider (0 .. 1): quadratic, so that the lower half of the slider is gentle. */
export const volumeToGain = (v) => { const t = Math.max(0, Math.min(1, finite(v))); return t * t; };
/** Safe default: 12 % of the slider = 1.4 % of the amplitude (about -37 dB). */
export const DEFAULT_VOLUME = 0.12;
