// Simulator sources of the media widgets: AM, FM and PM carriers, audible test signals, and PAL / NTSC test pictures (see videosim.js).
// Same catalogue format as simsources.js: name -> {label, hint, tb, vdiv, level, slope, build()}. Both channels always share one clock.
import { buildVideoSource } from './videosim.js';

const TWO_PI = 2 * Math.PI;
const q250 = (v) => Math.max(250, Math.round(v / 250) * 250);

/** Carrier with AM, FM or PM. Period 4 ms (every frequency a multiple of 250 Hz, so that the source is exactly periodic): carrier 100 kHz, modulation 1 kHz by default.
 *  src.set({fc, fm, depth, dev, pm, amp}) changes the parameters at run time (fc and fm are rounded to multiples of 250 Hz). CH2 carries the modulating signal. */
function carrierSource(kind, init = {}) {
  const p = { fc: 100000, fm: 1000, depth: 0.5, dev: 5000, pm: 1, amp: 1, ...init };
  const f1 = (u) => {
    const c = TWO_PI * p.fc * u, m = TWO_PI * p.fm * u;
    if (kind === 'am') return p.amp * (1 + p.depth * Math.cos(m)) * Math.cos(c);
    if (kind === 'fm') return p.amp * Math.cos(c + (p.dev / p.fm) * Math.sin(m));
    return p.amp * Math.cos(c + p.pm * Math.sin(m));
  };
  const src = { period: 4e-3, kind: 'mod', mod: kind, params: p, nominal: { freq: [p.fc, p.fm], shape: [1, 1] }, f1, f2: (u) => Math.cos(TWO_PI * p.fm * u),
    set(q) { Object.assign(p, q); p.fc = q250(p.fc); p.fm = q250(p.fm); p.depth = Math.max(0, Math.min(1.5, p.depth)); src.nominal.freq = [p.fc, p.fm]; return { ...p }; } };
  return src;
}

/** Chord A major (440, 550, 660 Hz) on CH1, the octave of the root (880 Hz) on CH2: audible when the record is played at its own sample rate (50 kHz). */
function chordSource() {
  const f1 = (u) => 0.9 * (Math.sin(TWO_PI * 440 * u) + 0.8 * Math.sin(TWO_PI * 550 * u + 0.4) + 0.6 * Math.sin(TWO_PI * 660 * u + 1.1));
  return { period: 1 / 110, kind: 'audio', nominal: { freq: [440, 880], shape: [0, 1] }, f1, f2: (u) => 0.8 * Math.sin(TWO_PI * 880 * u) };
}

const VOWELS = [[700, 1200], [500, 1800], [300, 2300], [500, 900], [350, 800]];     // F1, F2 of a e i o u
/** Speech-like AM: a 25 kHz carrier, amplitude modulated (depth 60 %) with a voiced sound (pitch 125 Hz, two formants) whose vowel moves on with every record.
 *  CH2 carries the voice signal itself (what a perfect AM demodulator would return). */
function speechSource() {
  const f0 = 125, T = 1 / f0, fc = 25000, st = { n: 0, a: new Float64Array(24), ph: new Float64Array(24), peak: 1, gain: 1 };
  for (let h = 0; h < 24; h++) st.ph[h] = 0.7 * h * h % TWO_PI;
  const setVowel = () => {
    const pos = (st.n * 0.09) % VOWELS.length, i = Math.floor(pos), t = pos - i, A = VOWELS[i], B = VOWELS[(i + 1) % VOWELS.length];
    const F1 = A[0] + (B[0] - A[0]) * t, F2 = A[1] + (B[1] - A[1]) * t;
    for (let h = 0; h < 24; h++) { const f = (h + 1) * f0; st.a[h] = (1 / (h + 1) ** 0.6) * (1 / (1 + ((f - F1) / 110) ** 2) + 0.6 / (1 + ((f - F2) / 160) ** 2)); }
    let pk = 1e-9;
    for (let k = 0; k < 256; k++) { let s = 0; for (let h = 0; h < 24; h++) s += st.a[h] * Math.cos(TWO_PI * (h + 1) * f0 * (k / 256) * T + st.ph[h]); pk = Math.max(pk, Math.abs(s)); }
    st.peak = pk; st.gain = 0.55 + 0.45 * Math.sin(TWO_PI * st.n / 14);
  };
  setVowel();
  const voice = (u) => { let s = 0; for (let h = 0; h < 24; h++) s += st.a[h] * Math.cos(TWO_PI * (h + 1) * f0 * u + st.ph[h]); return st.gain * s / st.peak; };
  return { period: T, kind: 'speech', state: st, nominal: { freq: [fc, f0], shape: [1, 0] }, f1: (u) => (1 + 0.6 * voice(u)) * Math.cos(TWO_PI * fc * u), f2: voice, nextRecord() { st.n++; setVowel(); } };
}

const VIDEO_COMMON = { vdiv: [0.2, 1], level: -0.145, slope: 1 };

export const MEDIA_SOURCES = {
  am: { label: 'AM 100 kHz carrier, 1 kHz, 50 % (CH2 modulation)', hint: 'CH1 amplitude modulated carrier 100 kHz, modulation 1 kHz, depth 50 %; CH2 the modulating 1 kHz sine. Use the Demodulator widget; depth and frequencies can be changed there', tb: 15, vdiv: [0.5, 1], level: 0, slope: 0, build: () => carrierSource('am') },
  fm: { label: 'FM 100 kHz carrier, 1 kHz, deviation 5 kHz (CH2 modulation)', hint: 'CH1 frequency modulated carrier 100 kHz, modulation 1 kHz, deviation 5 kHz (index 5); CH2 the modulating sine', tb: 15, vdiv: [0.5, 1], level: 0, slope: 0, build: () => carrierSource('fm') },
  pm: { label: 'PM 100 kHz carrier, 1 kHz, 1 rad (CH2 modulation)', hint: 'CH1 phase modulated carrier 100 kHz, modulation 1 kHz, phase deviation 1 rad; CH2 the modulating sine', tb: 15, vdiv: [0.5, 1], level: 0, slope: 0, build: () => carrierSource('pm') },
  audible: { label: 'Audible chord 440 / 550 / 660 Hz (CH2 880 Hz)', hint: 'A major chord on CH1 and the octave on CH2, sampled at 50 kHz: the Audio widget plays it at its real pitch (direct mode, record rate)', tb: 19, vdiv: [0.5, 0.5], level: 0, slope: 0, build: chordSource },
  speechAM: { label: 'Speech-like AM 25 kHz carrier (CH2 voice)', hint: 'A voiced sound with two formants, amplitude modulated onto a 25 kHz carrier; the vowel changes from record to record. Demodulate (AM) and send it to the Audio widget', tb: 17, vdiv: [0.5, 0.5], level: 0, slope: 0, build: speechSource },
  pal: { label: 'PAL test picture 625 lines (CH2 sync)', hint: 'Composite video, PAL: sync 4.7 us, burst 4.43 MHz, field sync with equalising pulses, interlace; grey staircase, gradient and a moving block. The trigger catches any sync pulse, like an edge trigger of a real scope: the line numbers come from the field sync inside the record, which is rare. CH2 the composite sync', tb: 12, ...VIDEO_COMMON, build: () => buildVideoSource({ norm: 'pal', scan: 'free' }) },
  ntsc: { label: 'NTSC test picture 525 lines (CH2 sync)', hint: 'Composite video, NTSC: sync 4.7 us, burst 3.58 MHz, 6 + 6 + 6 field sync pulses, 7.5 IRE setup, interlace; same test picture. Edge trigger on any sync pulse', tb: 12, ...VIDEO_COMMON, build: () => buildVideoSource({ norm: 'ntsc', scan: 'free' }) },
  pal_scan: { label: 'PAL test picture, simulated line trigger (slow scan)', hint: 'PAL as above, but every record starts on a different line, like a scope with a video line trigger whose line number is stepped. The Video widget then fills the whole picture (slow scan, a few dozen records)', tb: 13, ...VIDEO_COMMON, build: () => buildVideoSource({ norm: 'pal', scan: 'sweep' }) },
  ntsc_scan: { label: 'NTSC test picture, simulated line trigger (slow scan)', hint: 'NTSC as above with a simulated line trigger that walks through all lines', tb: 13, ...VIDEO_COMMON, build: () => buildVideoSource({ norm: 'ntsc', scan: 'sweep' }) },
};

export { carrierSource, chordSource, speechSource };
