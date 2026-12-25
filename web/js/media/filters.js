// Digital filters for the media modules (audio, demodulator, video). Pure functions (no DOM), tested in tests/media_tests.js.
// Butterworth low pass and high pass as cascades of biquads (RBJ cookbook), also as zero phase filters (forward and backward, odd extension at the ends).

/** Biquad sections of a Butterworth filter of even order `order` (2, 4, 6, 8); type 'lp' or 'hp'; fc in Hz, fs in Hz (fc is clamped below 0.49 fs). */
export function butterSections(type, fc, fs, order = 4) {
  const n = Math.max(2, Math.round(order / 2) * 2), f = Math.min(Math.max(fc, fs * 1e-5), fs * 0.49), w0 = 2 * Math.PI * f / fs, cs = Math.cos(w0), sn = Math.sin(w0), out = [];
  for (let k = 1; k <= n / 2; k++) {
    const q = 1 / (2 * Math.cos(Math.PI * (2 * k - 1) / (2 * n))), al = sn / (2 * q), a0 = 1 + al;
    const b = type === 'hp' ? [(1 + cs) / 2, -(1 + cs), (1 + cs) / 2] : [(1 - cs) / 2, 1 - cs, (1 - cs) / 2];
    out.push({ b0: b[0] / a0, b1: b[1] / a0, b2: b[2] / a0, a1: -2 * cs / a0, a2: (1 - al) / a0 });
  }
  return out;
}

/** Runs the sections over x (new array); the state starts at the steady state of the first sample (no step at the start). */
export function runSections(sections, x) {
  let y = Float64Array.from(x);
  for (const s of sections) {
    const o = new Float64Array(y.length);
    // steady state for a constant input y[0]: DC gain of the section
    const dc = (s.b0 + s.b1 + s.b2) / (1 + s.a1 + s.a2), x0 = y[0] || 0, y0 = dc * x0;
    let x1 = x0, x2 = x0, y1 = y0, y2 = y0;
    for (let i = 0; i < y.length; i++) {
      const xi = y[i], yi = s.b0 * xi + s.b1 * x1 + s.b2 * x2 - s.a1 * y1 - s.a2 * y2;
      o[i] = yi; x2 = x1; x1 = xi; y2 = y1; y1 = yi;
    }
    y = o;
  }
  return y;
}

function oddPad(x, p) {
  const n = x.length, out = new Float64Array(n + 2 * p);
  for (let i = 0; i < p; i++) { out[p - 1 - i] = 2 * x[0] - x[Math.min(n - 1, i + 1)]; out[p + n + i] = 2 * x[n - 1] - x[Math.max(0, n - 2 - i)]; }
  out.set(x, p);
  return out;
}

/** Zero phase filter (amplitude response squared: twice the order of the Butterworth filter, -6 dB at fc). */
export function zeroPhase(type, x, fs, fc, order = 4) {
  if (!(fc > 0) || x.length < 8) return Float64Array.from(x);
  const sec = butterSections(type, fc, fs, order), p = Math.min(x.length - 1, Math.max(32, Math.ceil(3 * fs / Math.max(fc, 1e-9))));
  let y = runSections(sec, oddPad(x, p));
  y.reverse(); y = runSections(sec, y); y.reverse();
  return y.slice(p, p + x.length);
}
export const lowpass = (x, fs, fc, order = 4) => zeroPhase('lp', x, fs, fc, order);
export const highpass = (x, fs, fc, order = 4) => zeroPhase('hp', x, fs, fc, order);

/** Mean of x (number). */
export function mean(x, a = 0, b = x.length) { let s = 0; for (let i = a; i < b; i++) s += x[i]; return b > a ? s / (b - a) : 0; }
/** Copy of x without its mean. */
export function removeMean(x) { const m = mean(x), y = new Float64Array(x.length); for (let i = 0; i < x.length; i++) y[i] = x[i] - m; return y; }
