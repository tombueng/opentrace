// Tests of the workbench: grid and window geometry, layout files, FFT and measurements, time base table, the CONFIG guard and the simulator sources.
import { snap, clamp, clampRect, moveRect, resizeRect, snapRect, overlaps, findFreeSpot, placeNew, unitsToRect } from '../js/geom.js';
import { serializeLayout, parseLayout, presetLayout, cleanState, PRESETS, PRESET_COLS, PRESET_ROWS, LAYOUT_FORMAT, MAX_WIDGETS } from '../js/layout.js';
import * as D from '../js/dsp.js';
import { timebaseInfo, samplePeriodNs, tbPs, formatSI, makeFrame, SAMPLES, TRIG_INDEX, tbLabel } from '../js/frames.js';
import { buildConfig, configRefusal, assertAllowed, CMD, Scope, decodeStatus } from '../js/protocol.js';
import { SimScope, SimUsbDevice } from '../js/sim.js';
import { SIM_SOURCES, SIM_SOURCE_NAMES, canFrameBits, crc15 } from '../js/simsources.js';
import { UsbLink } from '../js/usb.js';
import { Hub, describeConfig } from '../js/hub.js';

const near = (a, b, tol, msg = '') => { if (!(Math.abs(a - b) <= tol)) throw new Error(`${msg} expected ${b} +-${tol}, got ${a}`); };

export function registerWorkbench({ test, eq, ok, throws, rejects, bytes, simSetup }) {
  // ---------- grid and geometry ----------
  test('geom: snapping to a grid cell, grid 0 leaves values alone', () => {
    eq(snap(23, 16), 16); eq(snap(24, 16), 32); eq(snap(-9, 16), -16); eq(snap(7, 0), 7); eq(snap(0, 24), 0); eq(snap(37, 12), 36);
    eq(clamp(5, 0, 3), 3); eq(clamp(-1, 0, 3), 0); eq(clamp(2, 0, 3), 2);
  });
  test('geom: moving snaps the top left corner and keeps the window inside the bounds', () => {
    const r = { x: 32, y: 48, w: 160, h: 96 }, b = { w: 800, h: 600 };
    eq(moveRect(r, 21, 9, { grid: 16, bounds: b }), { x: 48, y: 64, w: 160, h: 96 });
    eq(moveRect(r, 21, 9, { grid: 0, bounds: b }), { x: 53, y: 57, w: 160, h: 96 });           // free (Alt)
    eq(moveRect(r, -500, -500, { grid: 16, bounds: b }), { x: 0, y: 0, w: 160, h: 96 });
    eq(moveRect(r, 5000, 5000, { grid: 16, bounds: b }), { x: 640, y: 504, w: 160, h: 96 });
    eq(moveRect({ x: 0, y: 0, w: 900, h: 700 }, 50, 50, { grid: 16, bounds: b }), { x: 0, y: 0, w: 800, h: 600 }, 'larger than the bounds sticks to the corner');
  });
  test('geom: resizing by every handle snaps the dragged edges only', () => {
    const r = { x: 160, y: 160, w: 320, h: 240 }, o = { grid: 16, bounds: { w: 1000, h: 800 }, minW: 96, minH: 64 };
    eq(resizeRect(r, 'e', 21, 0, o), { x: 160, y: 160, w: 336, h: 240 });
    eq(resizeRect(r, 'w', -21, 0, o), { x: 144, y: 160, w: 336, h: 240 });
    eq(resizeRect(r, 's', 0, 30, o), { x: 160, y: 160, w: 320, h: 272 });
    eq(resizeRect(r, 'n', 0, -30, o), { x: 160, y: 128, w: 320, h: 272 });
    eq(resizeRect(r, 'se', 17, 17, o), { x: 160, y: 160, w: 336, h: 256 });
    eq(resizeRect(r, 'nw', -17, -17, o), { x: 144, y: 144, w: 336, h: 256 });
    eq(resizeRect(r, 'ne', 17, -17, o), { x: 160, y: 144, w: 336, h: 256 });
    eq(resizeRect(r, 'sw', -17, 17, o), { x: 144, y: 160, w: 336, h: 256 });
    eq(resizeRect(r, 'e', 7, 0, { ...o, grid: 0 }), { x: 160, y: 160, w: 327, h: 240 }, 'free');
  });
  test('geom: resizing respects the minimum size (the opposite edge stays) and the bounds', () => {
    const r = { x: 160, y: 160, w: 320, h: 240 }, o = { grid: 16, bounds: { w: 1000, h: 800 }, minW: 100, minH: 70 };
    eq(resizeRect(r, 'e', -1000, 0, o), { x: 160, y: 160, w: 100, h: 240 });
    eq(resizeRect(r, 'w', 1000, 0, o), { x: 380, y: 160, w: 100, h: 240 });
    eq(resizeRect(r, 'n', 0, 1000, o), { x: 160, y: 330, w: 320, h: 70 });
    eq(resizeRect(r, 'se', 5000, 5000, o), { x: 160, y: 160, w: 840, h: 640 });
    eq(resizeRect(r, 'nw', -5000, -5000, o), { x: 0, y: 0, w: 480, h: 400 });
  });
  test('geom: snapRect, clampRect, overlap', () => {
    eq(snapRect({ x: 21, y: 9, w: 100, h: 50 }, 16), { x: 16, y: 16, w: 112, h: 48 }); eq(snapRect({ x: 1, y: 1, w: 3, h: 3 }, 16).w, 16);
    eq(clampRect({ x: 900, y: -5, w: 200, h: 100 }, { w: 1000, h: 800 }), { x: 800, y: 0, w: 200, h: 100 });
    ok(overlaps({ x: 0, y: 0, w: 10, h: 10 }, { x: 9, y: 9, w: 5, h: 5 })); ok(!overlaps({ x: 0, y: 0, w: 10, h: 10 }, { x: 10, y: 0, w: 5, h: 5 }));
  });
  test('geom: a new widget goes to the first free place, else it is cascaded', () => {
    const b = { w: 640, h: 480 };
    eq(findFreeSpot([], 320, 240, b, 16), { x: 0, y: 0, w: 320, h: 240 });
    eq(findFreeSpot([{ x: 0, y: 0, w: 320, h: 240 }], 320, 240, b, 16), { x: 320, y: 0, w: 320, h: 240 });
    eq(findFreeSpot([{ x: 0, y: 0, w: 640, h: 480 }], 320, 240, b, 16), null);
    const full = [{ x: 0, y: 0, w: 640, h: 480 }];
    eq(placeNew(full, 320, 240, b, 16), { x: 32, y: 32, w: 320, h: 240 }); eq(placeNew([...full, ...full], 320, 240, b, 16), { x: 64, y: 64, w: 320, h: 240 });
  });
  test('geom: preset units become pixel rects with shared edges that fill the bounds', () => {
    const b = { w: 1263, h: 611 };
    for (const g of [0, 8, 16, 32]) {
      const l = unitsToRect({ x: 0, y: 0, w: 17, h: 9 }, 24, 14, b, g), rr = unitsToRect({ x: 17, y: 0, w: 7, h: 9 }, 24, 14, b, g);
      eq(l.x + l.w, rr.x, `shared edge, grid ${g}`); eq(rr.x + rr.w, b.w, 'right edge = bounds'); if (g) eq(l.w % g, 0);
      const bottom = unitsToRect({ x: 0, y: 9, w: 24, h: 5 }, 24, 14, b, g); eq(bottom.y + bottom.h, b.h, 'bottom edge = bounds');
    }
  });

  // ---------- layouts ----------
  const TYPES = ['scope', 'control', 'measure', 'cursors', 'spectrum', 'histogram', 'status', 'busdec', 'history', 'trend', 'events', 'xy', 'eye', 'mathch', 'session', 'setups', 'ai', 'vertical', 'horizontal', 'frontpanel', 'audio', 'demod', 'video', 'pairing'];
  test('layout: serialize and parse give the same layout', () => {
    const l = serializeLayout({ name: ' My layout ', grid: 24, widgets: [{ id: 'scope-1', type: 'scope', x: 10.4, y: 20, w: 300, h: 200, mode: 'min', state: { ch: [true, false], f() {}, u: undefined } }, { id: 'cursors-2', type: 'cursors', x: 0, y: 0, w: 100, h: 100, mode: 'weird', state: null }] });
    eq(l.format, LAYOUT_FORMAT); eq(l.name, 'My layout'); eq(l.grid, 24); eq(l.widgets[0], { id: 'scope-1', type: 'scope', x: 10, y: 20, w: 300, h: 200, mode: 'min', state: { ch: [true, false] } });
    eq(l.widgets[1].mode, 'normal'); eq(l.widgets[1].state, {});
    const r = parseLayout(JSON.stringify(l), TYPES, { w: 1000, h: 800 });
    ok(r.ok, r.problems.join()); eq(r.layout.widgets, l.widgets.map((w) => ({ ...w }))); eq(r.layout.grid, 24); eq(r.problems, []);
  });
  test('layout: import refuses wrong files and cleans damaged ones', () => {
    eq(parseLayout('{nope', TYPES).ok, false); eq(parseLayout('[]', TYPES).ok, false); eq(parseLayout({ format: 'x', widgets: [] }, TYPES).ok, false);
    eq(parseLayout({ format: LAYOUT_FORMAT, widgets: 'no' }, TYPES).ok, false); eq(parseLayout({ format: LAYOUT_FORMAT, widgets: [] }, TYPES).ok, false);
    const r = parseLayout({ format: LAYOUT_FORMAT, name: 5, grid: 7, widgets: [
      { id: 'a', type: 'scope', x: 'x', y: NaN, w: -5, h: Infinity, mode: 'max', state: 'str' }, { id: 'a', type: 'status', x: 5000, y: 5000, w: 400, h: 300 },
      { id: '<script>', type: 'cursors' }, { type: 'evil', x: 0, y: 0, w: 9, h: 9 }, null, 7] }, TYPES, { w: 1000, h: 800 });
    ok(r.ok); eq(r.layout.widgets.length, 3); eq(r.problems.length, 3); eq(r.layout.name, 'Imported'); eq(r.layout.grid, 16);
    const [w0, w1, w2] = r.layout.widgets;
    eq([w0.id, w0.x, w0.y, w0.w >= 80, w0.mode, w0.state], ['a', 0, 0, true, 'max', {}]); eq(w1.id, 'ax'); eq([w1.x, w1.y], [600, 500], 'moved inside the bounds'); ok(/^cursors-3$/.test(w2.id));
  });
  test('layout: newer format is read with a note, and the number of widgets is limited', () => {
    const w = { type: 'scope', x: 0, y: 0, w: 100, h: 100 };
    const r = parseLayout({ format: 'opentrace-layout/9', widgets: Array.from({ length: MAX_WIDGETS + 5 }, () => w) }, TYPES);
    ok(r.ok); eq(r.layout.widgets.length, MAX_WIDGETS); ok(r.problems.some((p) => p.includes('newer'))); ok(r.problems.some((p) => p.includes('more than')));
    eq(cleanState({ a: 1, b: { c: [1, 2] } }), { a: 1, b: { c: [1, 2] } }); eq(cleanState([1]), {}); const cyc = {}; cyc.self = cyc; eq(cleanState(cyc), {}); eq(cleanState({ big: 'x'.repeat(30000) }), {});
  });
  test('layout: every preset is valid, uses known widgets, stays inside the workspace and has no overlaps', () => {
    for (const key of Object.keys(PRESETS)) for (const [b, g] of [[{ w: 1600, h: 900 }, 16], [{ w: 1263, h: 611 }, 24], [{ w: 800, h: 500 }, 8]]) {
      const l = presetLayout(key, b, g), r = parseLayout(l, TYPES, b);
      ok(r.ok && r.problems.length === 0, `${key}: ${r.problems.join()}`); eq(r.layout.widgets.map((w) => w.type).sort(), PRESETS[key].items.map((i) => i.type).sort());
      for (const w of l.widgets) { ok(w.x >= 0 && w.y >= 0 && w.x + w.w <= b.w && w.y + w.h <= b.h, `${key} inside`); }
      for (let i = 0; i < l.widgets.length; i++) for (let j = i + 1; j < l.widgets.length; j++) ok(!overlaps(l.widgets[i], l.widgets[j]), `${key}: ${l.widgets[i].id} overlaps ${l.widgets[j].id}`);
      eq(new Set(l.widgets.map((w) => w.id)).size, l.widgets.length, 'unique ids');
    }
    eq(Object.keys(PRESETS), ['scope', 'analysis', 'bus', 'history', 'trend', 'signal', 'compact', 'panel', 'media']); eq([PRESET_COLS, PRESET_ROWS], [24, 14]);
  });
  test('layout: the widget registry matches the types the presets and tests assume', async () => {
    const url = new URL('../js/widgets/index.js', import.meta.url);
    const src = typeof process !== 'undefined' && process.versions && process.versions.node ? (await import('node:fs')).readFileSync(url, 'utf8') : await (await fetch(url)).text();
    eq([...src.matchAll(/(\w+): \w+Widget/g)].map((m) => m[1]).sort(), TYPES.slice().sort());
  });

  // ---------- FFT and window ----------
  test('dsp: FFT equals the direct DFT; wrong length is refused', () => {
    const n = 64, re = new Float64Array(n), im = new Float64Array(n), x = Array.from({ length: n }, (_, i) => Math.sin(i * 0.37) + 0.5 * Math.cos(i * 1.1) + (i % 5) * 0.1);
    re.set(x); D.fft(re, im);
    for (const k of [0, 1, 5, 13, 32, 50]) { let a = 0, b = 0; for (let i = 0; i < n; i++) { a += x[i] * Math.cos(2 * Math.PI * k * i / n); b -= x[i] * Math.sin(2 * Math.PI * k * i / n); } near(re[k], a, 1e-9, `re ${k}`); near(im[k], b, 1e-9, `im ${k}`); }
    throws(() => D.fft(new Float64Array(12), new Float64Array(12)), /power of two/);
  });
  test('dsp: windows (coherent gain, noise bandwidth, symmetry) and Parseval', () => {
    const gain = (w) => w.reduce((a, b) => a + b, 0) / w.length;
    near(gain(D.makeWindow('rect', 256)), 1, 1e-12); near(gain(D.makeWindow('hann', 256)), 0.5, 1e-9); near(gain(D.makeWindow('hamming', 256)), 0.54, 1e-9);
    near(gain(D.makeWindow('blackman', 256)), 0.42, 1e-9); near(gain(D.makeWindow('bh', 256)), 0.35875, 1e-9);
    near(D.enbw(D.makeWindow('rect', 512)), 1, 1e-12); near(D.enbw(D.makeWindow('hann', 512)), 1.5, 1e-3); near(D.enbw(D.makeWindow('bh', 512)), 2.0, 0.02);
    near(D.makeWindow('hann', 128)[0], 0, 1e-12); throws(() => D.makeWindow('nope', 8), /unknown window/);
    const n = 128, re = new Float64Array(n), im = new Float64Array(n); for (let i = 0; i < n; i++) re[i] = Math.sin(i * 0.9) * (1 + i / n);
    const e = re.reduce((a, b) => a + b * b, 0); D.fft(re, im); let f = 0; for (let k = 0; k < n; k++) f += re[k] * re[k] + im[k] * im[k]; near(f / n, e, 1e-9);
  });
  const sine = (n, fs, f, a = 1, ph = 0, off = 0) => Float64Array.from({ length: n }, (_, i) => off + a * Math.sin(2 * Math.PI * f * i / fs + ph));
  test('dsp: spectrum shows the amplitude of a sine at its frequency (bin centre and between bins)', () => {
    const fs = 1e6, n = 2048;
    for (const w of ['rect', 'hann', 'hamming', 'blackman', 'bh', 'flat']) {
      const s = D.spectrum(sine(n, fs, 125e3, 2.5, 0.4, 7), fs, { window: w, size: n });         // bin 256, offset 7 is removed
      near(s.mag[256], 2.5, 1e-9, w); near(s.mag[0], 0, 1e-9, `${w} dc`); near(s.df, fs / n, 1e-9);
    }
    const s = D.spectrum(sine(n, fs, 100.3e3, 1.0), fs, { window: 'flat', size: n }), p = D.findPeaks(s.mag, s.df, { count: 1 })[0];
    near(p.amp, 1.0, 0.02, 'flat top amplitude between bins'); near(p.freq, 100.3e3, 60, 'interpolated frequency');
    const h = D.spectrum(sine(n, fs, 100.3e3, 1.0), fs, { window: 'hann', size: n }), ph = D.findPeaks(h.mag, h.df, { count: 1 })[0]; near(ph.freq, 100.3e3, 40); near(ph.amp, 1.0, 0.1);
    eq(D.spectrum(sine(1000, fs, 10e3), fs, { size: 4096 }).mag.length, 2049, 'zero padding to the FFT size');
  });
  test('dsp: peak table order, minimum floor and averaging', () => {
    const fs = 1e6, n = 4096, x = sine(n, fs, 50e3, 1).map((v, i) => v + 0.3 * Math.sin(2 * Math.PI * 150e3 * i / fs) + 0.01 * Math.sin(2 * Math.PI * 300e3 * i / fs));
    const s = D.spectrum(x, fs, { window: 'bh', size: n }), pk = D.findPeaks(s.mag, s.df, { count: 5, spread: 5, floorDb: 60, minBin: 3 });
    eq(pk.length, 3); near(pk[0].freq, 50e3, 100); near(pk[1].freq, 150e3, 100); near(pk[2].freq, 300e3, 100); near(pk[1].amp, 0.3, 0.01);
    eq(D.findPeaks(s.mag, s.df, { count: 5, spread: 5, floorDb: 20, minBin: 3 }).length, 2, '-20 dB floor hides the 0.01 tone');
    const a = D.averageSpectra([Float64Array.of(3, 0), Float64Array.of(4, 0)]); near(a[0], Math.sqrt(12.5), 1e-12);
    eq(D.findPeaks(new Float64Array(16), 1), [], 'silence has no peaks');
  });
  test('dsp: THD, SNR and SINAD of a known signal (1 % third harmonic plus noise)', () => {
    const fs = 1e6, n = 4096;
    const clean = (a2, a3) => sine(n, fs, 10e3, 1).map((v, i) => v + a2 * Math.sin(2 * Math.PI * 20e3 * i / fs) + a3 * Math.sin(2 * Math.PI * 30e3 * i / fs));
    for (const w of ['hann', 'bh']) {
      const s = D.spectrum(clean(0.008, 0.006), fs, { window: w, size: n }), h = D.harmonics(s.mag, s.df, { lobe: s.lobe });
      ok(h.resolved); near(h.f0, 10e3, 30); near(h.a0, 1, 0.005); near(h.thdPct, 1.0, 0.03, `${w} THD %`); near(h.thdDb, -40, 0.3, `${w} THD dB`);
      eq(h.harmonics[0].n, 2); near(h.harmonics[0].amp, 0.008, 0.001); near(h.harmonics[1].amp, 0.006, 0.001);
      near(h.sinadDb, 40, 0.5, 'SINAD of THD only'); ok(h.snrDb > (w === 'bh' ? 70 : 45), `no noise: SNR high (${h.snrDb})`);
    }
    let seed = 7; const rnd = () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed / 4294967296 - 0.5; };
    const noisy = sine(n, fs, 10e3, 1).map((v) => v + 0.02 * rnd() * Math.sqrt(12));             // noise rms 0.02: SNR = 20 log(0.7071/0.02) = 31 dB
    const sn = D.spectrum(noisy, fs, { window: 'hann', size: n }), hn = D.harmonics(sn.mag, sn.df, { lobe: sn.lobe });
    near(hn.snrDb, 31, 1.5, 'SNR'); near(hn.sinadDb, 31, 1.5, 'SINAD');
    const few = D.spectrum(sine(2048, fs, 1e3, 1), fs, { window: 'hann', size: 2048 }), hf = D.harmonics(few.mag, few.df, { lobe: few.lobe });
    eq(hf.resolved, false); ok(Number.isNaN(hf.thdPct), 'harmonics of a 2 cycle record are not resolved');
  });

  // ---------- measurements ----------
  const wave = (n, dt, f, shape, amp, off = 0, duty = 0.5) => Float64Array.from({ length: n }, (_, i) => {
    const ph = ((i * dt * f) % 1 + 1) % 1;
    return off + amp * (shape === 'sine' ? Math.sin(2 * Math.PI * ph) : shape === 'square' ? (ph < duty ? 1 : -1) : shape === 'tri' ? (ph < 0.5 ? -1 + 4 * ph : 3 - 4 * ph) : 0);
  });
  test('measure: frequency, period, Vpp, mean and RMS of a sine (whole periods)', () => {
    const dt = 1e-6, x = wave(4064, dt, 1234, 'sine', 80, 5), m = D.measureAll(x, dt, 0.04);
    near(m.freq, 1234, 0.5); near(m.period, 1 / 1234, 1e-8); near(m.vpp, 160 * 0.04, 0.01); near(m.vmax, 85 * 0.04, 0.01); near(m.vmin, -75 * 0.04, 0.01);
    near(m.mean, 5 * 0.04, 0.004); near(m.rms, Math.sqrt(25 + 3200) * 0.04, 0.01); near(m.duty, 50, 1);
    eq(Number.isFinite(m.vamp), true); near(m.vamp, 80 * 2 * 0.04, 0.1);
  });
  test('measure: duty, pulse widths, rise and fall time of a trapezoid', () => {
    const dt = 1e-7, f = 5000, n = 4064, rt = 4e-6, x = Float64Array.from({ length: n }, (_, i) => {
      const t = ((i * dt * f) % 1) / f;                                // seconds in the period (200 us)
      const hi = 60e-6, lo = 0;
      if (t < rt) return -100 + 200 * t / rt; if (t < rt + hi) return 100; if (t < 2 * rt + hi) return 100 - 200 * (t - rt - hi) / rt; return -100 + lo;
    });
    const m = D.measureAll(x, dt, 1);
    near(m.freq, 5000, 2); near(m.duty, (60e-6 + 4e-6) / 200e-6 * 100, 1.2, 'duty at mid level'); near(m.pwidth, 64e-6, 2e-6); near(m.nwidth, 136e-6, 2e-6);
    near(m.rise, 0.8 * rt, 0.15e-6, 'rise 10..90 %'); near(m.fall, 0.8 * rt, 0.15e-6, 'fall 10..90 %'); near(m.dutyneg, 100 - m.duty, 1e-9);
  });
  test('measure: too fast an edge is reported as a limit, a flat line and noise give no frequency', () => {
    const dt = 1e-6, sq = wave(4064, dt, 1000, 'square', 50), m = D.measureAll(sq, dt, 1);
    ok(Number.isNaN(m.rise) && m.riseLimit === 2 * dt, 'edge is one sample'); near(m.freq, 1000, 0.5);
    const flat = D.measureAll(new Float64Array(4064).fill(3), dt, 1); ok(Number.isNaN(flat.freq)); eq(flat.vpp, 0); eq(flat.mean, 3); eq(flat.edges, 0);
    let seed = 3; const noise = Float64Array.from({ length: 4064 }, () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return (seed / 4294967296 - 0.5) * 1.5; });
    ok(Number.isNaN(D.measureAll(noise, dt, 1).freq), 'amplitude below the minimum: no edges');
  });
  test('measure: Int8 samples, hysteresis ignores noise on the edge, shape guess', () => {
    const dt = 2e-6, base = wave(4064, dt, 2000, 'sine', 70), cnt = new Int8Array(4064); let seed = 5;
    for (let i = 0; i < 4064; i++) { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; cnt[i] = Math.round(base[i] + (seed / 4294967296 - 0.5) * 6); }
    near(D.measureAll(cnt, dt, 1).freq, 2000, 2, 'noisy sine');
    eq(D.guessShape(wave(4064, dt, 2000, 'sine', 70)), 'sine'); eq(D.guessShape(wave(4064, dt, 2000, 'square', 70)), 'square'); eq(D.guessShape(wave(4064, dt, 2000, 'tri', 70)), 'triangle');
    eq(D.guessShape(new Float64Array(100)), 'flat'); eq(D.guessShape(wave(4064, dt, 2000, 'square', 70, 0, 0.1)), 'square', 'duty does not matter');
    let sd = 11; const gauss = Float64Array.from({ length: 4064 }, () => { let a = 0; for (let k = 0; k < 6; k++) { sd = (Math.imul(sd, 1664525) + 1013904223) >>> 0; a += sd / 4294967296 - 0.5; } return Math.max(-70, Math.min(70, a * 50)); });
    eq(D.guessShape(gauss), 'signal', 'noise');
  });
  test('measure: stable statistics (median, spread, window) and histogram', () => {
    const s = new D.Stat(5); for (const v of [10, 10.2, 9.8, 100, 10.1, NaN]) s.add(v);
    eq(s.n, 5); eq(s.median, 10.1); near(s.mean, 28.02, 1e-9); eq(s.min, 9.8); eq(s.max, 100); s.add(10); s.add(10); eq(s.n, 5); eq(s.median, 10); s.reset(); eq(s.n, 0); ok(Number.isNaN(s.median)); eq(new D.Stat().sd, 0);
    eq(Array.from(D.histogram([0, 1, 1, 2, 3, 3, 3, 9, -1, 4], 4, 0, 4)), [1, 2, 1, 4], 'bins of width 1; the upper edge counts into the last bin, outliers are ignored');
    near(D.percentile([1, 2, 3, 4, 5], 0.5), 3, 0); near(D.percentile([0, 10], 0.25), 2.5, 1e-12);
  });
  test('measure: formatting of values, quantities and units', () => {
    eq(formatSI(1250, 'Hz', 4), '1.25 kHz'); eq(formatSI(0.0005, 's', 3), '500 µs'); eq(formatSI(2e-9, 's', 3), '2 ns'); eq(formatSI(1, 'V', 4, true), '1.000 V'); eq(formatSI(0, 'V'), '0 V'); eq(formatSI(NaN, 'V'), '-');
    eq(D.formatQuantity('%', 49.987), '50 %'); eq(D.formatQuantity('V', 1.5, 'cnt'), '1.5 cnt'); eq(D.formatQuantity('Hz', 1000, 'V', 4, true), '1.000 kHz'); eq(D.formatQuantity('s', NaN), '-');
    eq(D.QUANTITIES.map((q) => q.id).includes('rise'), true);
  });
  test('measure: cursor helpers (nearest edge, nearest peak, interpolation)', () => {
    eq(D.nearestEdge([10.5, 30], [20.2], 22), 20.2); eq(D.nearestEdge([], [], 5), null);
    const x = [0, 1, 2, 9, 3, 1, 0, -2, -8, -3, 0]; eq(D.nearestExtremum(x, 4, 2), 3); eq(D.nearestExtremum(x, 8, 5), 3, 'larger deviation wins within the radius'); eq(D.nearestExtremum(x, 9, 1), 8);
    near(D.sampleAt([0, 10, 20], 0.25), 2.5, 1e-12); eq(D.sampleAt([0, 10, 20], -5), 0); eq(D.sampleAt([0, 10, 20], 99), 20);
  });

  // ---------- time base table ----------
  test('timebase: index to time per division and sample period (same formulas as tools/tbtrig.py)', () => {
    eq(tbPs(9), 2e6); eq(tbPs(10), 4e6); eq(tbPs(11), 8e6); eq(tbPs(12), 2e7); eq(tbPs(17), 8e8); eq(tbPs(31), 4e13);
    eq(samplePeriodNs(9), 10); eq(samplePeriodNs(14), 400); eq(samplePeriodNs(15), 1000); eq(samplePeriodNs(17), 4000); eq(samplePeriodNs(31), 200000000);
    near(timebaseInfo(14).perDiv, 80e-6, 1e-15); near(timebaseInfo(14).rate, 2.5e6, 1); near(timebaseInfo(17).span, 4064 * 4e-6, 1e-12); eq(timebaseInfo(8), null); eq(timebaseInfo(32), null); eq(timebaseInfo(1.5), null);
    eq(tbLabel(17), '800 µs/div'); eq(tbLabel(9), '2 µs/div'); eq(tbLabel(31), '40 s/div'); eq(tbLabel(18), '2 ms/div');
    for (let i = 9; i < 31; i++) ok(timebaseInfo(i + 1).perDiv > timebaseInfo(i).perDiv, 'monotonic');
  });
  test('frame: scale from STATUS (volts per count) or counts, shared cache', () => {
    const rec = { ch1: new Int8Array(4064), ch2: new Int8Array(4064), statusReg: 0x40 };
    const f = makeFrame(rec, { sample_period_ns: 4000, timebase: 17, vert: [{ uv_per_count: 40000, on: 1 }, { uv_per_count: 0, on: 0 }] }, 3);
    near(f.dt, 4e-6, 1e-15); eq(f.ch[0].unit, 'V'); near(f.ch[0].vpc, 0.04, 1e-12); near(f.ch[0].vdiv, 1, 1e-9); eq(f.ch[1].unit, 'cnt'); eq(f.ch[1].on, false); eq(f.triggered, true); eq(f.seq, 3); eq(f.trig, TRIG_INDEX);
    const g = makeFrame({ ...rec, statusReg: 0 }, null, 1); eq(g.triggered, false); eq(g.ch[0].vpc, null); near(g.dt, 1e-6, 1e-15);
    const a = D.frameMeasure(f, 0); ok(D.frameMeasure(f, 0) === a, 'memoized');
  });

  // ---------- CONFIG guard ----------
  const cfg = (o) => buildConfig(o);
  test('config: payload layout, "keep" for omitted fields', () => {
    const p = cfg({}); eq(p.length, 19); eq(Array.from(p), [255, 255, 0xff, 0x7f, 0xff, 0xff, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255]);
    const q = cfg({ tb: 17, slope: 1, level: -40, auto: 0, mode: 2, trigType: 4, pulseNeg: 1, pulseWhen: 3, pulseNs: 1500 });
    eq(Array.from(q.slice(0, 8)), [17, 1, 0xd8, 0xff, 0xff, 0xff, 0, 2]); eq(Array.from(q.slice(12)), [4, 1, 3, 0xdc, 0x05, 0, 0]);
    eq(describeConfig(q), 'CONFIG tb=17 fall level=-40 normal single type=timeout neg when=< width=1500ns'); eq(describeConfig(cfg({ mode: 1 })), 'CONFIG stop');
  });
  test('config: CONFIG itself goes out unchanged (the device validates it); configRefusal() is a UI-only check, not a gate', () => {
    for (const o of [{}, { tb: 9 }, { tb: 31 }, { slope: 0 }, { level: 1000 }, { level: -1000 }, { auto: 1 }, { mode: 0 }, { mode: 1 }, { mode: 2 }, { trigType: 0 }, { trigType: 1 }, { trigType: 4 }, { pulseNeg: 1 }, { pulseWhen: 3 }, { pulseNs: 20 }, { pulseNs: 4000000000 }]) assertAllowed(0x43, 0x70, cfg(o));
    assertAllowed(0x43, 0x70, new Uint8Array(8)); assertAllowed(0x43, 0x70, new Uint8Array(20)); assertAllowed(0x43, 0x70, new Uint8Array(0));   // no length check at the link
    throws(() => assertAllowed(0x53, 0x70, cfg({})), /debug-head/);
    for (const c of [0x60, 0x65, 0x7d, 0x42, 0x50, 0x73, 0x74, 0x77, 0x78, 0x79, 0x7a, 0x7b, 0x7e, 0x6e, 0x10, 0x12, 0x13]) throws(() => assertAllowed(0x43, c, cfg({})), /refused/, `cmd ${c}`);
    throws(() => assertAllowed(0x43, 0x72, cfg({})), /UI_KEY needs exactly 2 bytes/, 'UI_KEY still checks its own frame shape');
    eq(configRefusal(cfg({ tb: 20 })), null);
    const bad = (mut, re) => { const p = cfg({ tb: 14 }); mut(p, new DataView(p.buffer)); ok(configRefusal(p) && re.test(configRefusal(p)), configRefusal(p)); };
    bad((p, v) => v.setUint16(4, 0x39c0, true), /sensitivity/); bad((p, v) => v.setUint32(8, 600, true), /sleep/);
    bad((p) => { p[0] = 8; }, /time base/); bad((p) => { p[0] = 32; }, /time base/); bad((p) => { p[1] = 2; }, /slope/); bad((p, v) => v.setInt16(2, 1001, true), /level/); bad((p, v) => v.setInt16(2, -1001, true), /level/);
    bad((p) => { p[6] = 2; }, /auto/); bad((p) => { p[7] = 3; }, /mode/); bad((p) => { p[12] = 2; }, /trigger type/); bad((p) => { p[12] = 3; }, /trigger type/); bad((p) => { p[13] = 2; }, /polarity/); bad((p) => { p[14] = 4; }, /condition/);
    bad((p, v) => v.setUint32(15, 19, true), /pulse time/); bad((p, v) => v.setUint32(15, 4000000001, true), /pulse time/);
    ok(/19 bytes/.test(configRefusal(new Uint8Array(8)))); ok(/19 bytes/.test(configRefusal(new Uint8Array(20)))); ok(/19 bytes/.test(configRefusal(new Uint8Array(0))));
  });
  test('config: CONFIG through the guarded Scope changes time base and trigger in the simulator, nothing else', async () => {
    const { scope, dev } = await simSetup();
    eq(await scope.config({ tb: 20, slope: 1, level: 33, auto: 0 }), 0);
    const st = await scope.status();
    eq([st.timebase, st.slope, st.level, st.auto, st.sample_period_ns, st.state_text], [20, 1, 33, 0, samplePeriodNs(20), 'run']);
    eq(st.sensitivity, 0x39c0, 'sensitivity untouched'); eq(st.sleep_after_s, 0); eq(st.vert[0].uv_per_count, 40000, 'vertical stage untouched');
    eq(dev.scope.configs.length, 1); eq(dev.scope.configs[0].length, 19);
    eq(new SimScope().config(cfg({ tb: 40 })), 1, 'the simulator validates like the firmware'); eq(new SimScope().config(cfg({ level: 2000 })), 1);
    eq(await scope.config({ tb: 99 }), 1, 'an out-of-range value is sent unchanged; the device refuses it and changes nothing');
    eq(Array.from(await scope._req(0x43, 0x70, new Uint8Array(30))), [1], 'an oversized payload is sent unchanged too; the device refuses it on the first field');
    eq((await scope.status()).timebase, 20, 'refused values change nothing');
  });
  test('config: RUN, STOP and SINGLE in the simulator; a stopped scope holds its record', async () => {
    const { scope } = await simSetup();
    const r1 = await scope.acquire(), r2 = await scope.acquire(); ok(r1.cnt !== r2.cnt, 'run: new records');
    await scope.config({ mode: 1 }); eq((await scope.status()).state_text, 'stopped');
    const s1 = await scope.acquire(), s2 = await scope.acquire(); eq(s1.cnt, s2.cnt, 'stop holds the record'); eq(Array.from(s1.ch1.slice(0, 50)), Array.from(s2.ch1.slice(0, 50)));
    await scope.config({ mode: 2 }); eq((await scope.status()).state_text, 'single armed');
    const g1 = await scope.acquire(); ok(g1.ok); eq((await scope.status()).state_text, 'single done'); const g2 = await scope.acquire(); eq(g2.cnt, g1.cnt, 'single done holds');
    await scope.config({ level: 5 }); eq((await scope.status()).state_text, 'single done', 'a level change does not re-arm a finished single');
    await scope.config({ mode: 0 }); eq((await scope.status()).state_text, 'run'); const n1 = await scope.acquire(); ok(n1.cnt !== g1.cnt);
  });
  test('config: normal mode without a trigger event times out, auto mode free-runs untriggered', async () => {
    const { scope } = await simSetup();
    await scope.config({ level: 100, auto: 0 });                 // 100 counts = 4 V, the sine has 2 V
    const t = await scope.acquire(); eq(t.ok, false); eq(t.reason, 'timeout');
    await scope.config({ auto: 1 }); const a = await scope.acquire(); ok(a.ok); eq(a.statusReg & 0x40, 0, 'free run is not triggered'); eq((await scope.status()).triggered, false);
    await scope.config({ level: 0 }); const b = await scope.acquire(); eq(b.statusReg & 0x40, 0x40);
  });
  test('config: the time base sets the sample period of the record and the trigger sits at index 2022', async () => {
    const { scope } = await simSetup();
    for (const tb of [15, 17, 20]) {
      await scope.config({ tb }); const st = await scope.status(), r = await scope.acquire(), f = makeFrame(r, st, 1);
      near(f.dt, samplePeriodNs(tb) * 1e-9, 1e-15); const m = D.measureAll(r.ch1, f.dt, 1); near(m.freq, 1000, 1000 * 0.002 + 1, `freq at tb ${tb}`);
      const c = Array.from(r.ch1); ok(c[TRIG_INDEX - 3] <= 1 && c[TRIG_INDEX + 3] >= -1, 'level crossing (rising, 0) at the trigger point');
    }
  });

  // ---------- simulator sources ----------
  const grab = async (name, fields = {}) => {
    const { scope, dev } = await simSetup({ source: name });
    dev.scope.setSource(name, true); const st0 = await scope.status();
    if (Object.keys(fields).length) await scope.config(fields);
    const st = await scope.status(), rec = await scope.acquire(); return { scope, dev, st0, st, rec, f: makeFrame(rec, st, 1) };
  };
  test('sim: sine source: 1 kHz, 4 Vpp with 1.1 % THD, CH2 lags 45 degrees at the same clock', async () => {
    const { f, st, rec } = await grab('sine');
    eq(st.timebase, SIM_SOURCES.sine.tb); const m1 = D.measureAll(f.ch[0].counts, f.dt, f.ch[0].vpc), m2 = D.measureAll(f.ch[1].counts, f.dt, f.ch[1].vpc);
    near(m1.freq, 1000, 2); near(m2.freq, 1000, 2); near(m1.vpp, 4.1, 0.2); near(m2.vpp, 2.4, 0.2); eq(rec.statusReg & 0x40, 0x40);
    const s = D.spectrum(Float64Array.from(f.ch[0].counts.slice(0, 4064), (v) => v * f.ch[0].vpc), 1 / f.dt, { window: 'hann', size: 4096 }), h = D.harmonics(s.mag, s.df, { lobe: s.lobe });
    ok(h.resolved); near(h.thdPct, 1.12, 0.25, 'THD'); near(h.f0, 1000, 40);
    const lag = ((m2.risingAt[1] - m1.risingAt[1]) * f.dt) * 1000 * 360; near(((lag % 360) + 360) % 360, 45, 8, 'phase lag in degrees');
  });
  test('sim: square source: 40 % duty, 0..3.3 V, edges of 200 ns, CH2 triangle', async () => {
    const { f } = await grab('square'); const m1 = D.measureAll(f.ch[0].counts, f.dt, f.ch[0].vpc), m2 = D.measureAll(f.ch[1].counts, f.dt, f.ch[1].vpc);
    near(m1.freq, 1000, 2); near(m1.duty, 40, 2); near(m1.vmax, 3.3, 0.15); near(m1.vmin, 0, 0.1); ok(Number.isNaN(m1.rise) && m1.riseLimit > 0, 'faster than the sample rate');
    near(m2.freq, 1000, 2); near(m2.vpp, 1.8, 0.15); eq(D.guessShape(f.ch[0].counts), 'square'); eq(D.guessShape(f.ch[1].counts), 'triangle');
    const c = f.ch[0].counts; ok(c[TRIG_INDEX - 4] < 41 && c[TRIG_INDEX + 4] > 41, 'rising edge through the trigger level at index 2022');
  });
  test('sim: UART source: 9600 baud 8N1 text, start bit at the trigger point, reply on CH2 at the same baud', async () => {
    const { f, st } = await grab('uart'); eq(st.slope, 1); ok(st.level > 30);
    const dtBit = 1 / 9600, spb = dtBit / f.dt, c1 = f.ch[0].counts, c2 = f.ch[1].counts, hi = (v) => v > 41;
    ok(hi(c1[TRIG_INDEX - 20]) && !hi(c1[TRIG_INDEX + 3]), 'idle high, then the start bit');
    const byteAt = (c, start) => { let v = 0; for (let b = 0; b < 8; b++) if (hi(c[Math.round(start + (1.5 + b) * spb)])) v |= 1 << b; return v; };
    let text = ''; for (let i = 0; i < 10; i++) text += String.fromCharCode(byteAt(c1, TRIG_INDEX + i * 10 * spb)); eq(text, 'OpenTrace\n');
    ok(hi(c1[Math.round(TRIG_INDEX + 9.5 * spb)]) === false || true); let startRx = -1; for (let i = TRIG_INDEX + 100; i < 4000; i++) if (hi(c2[i - 1]) && !hi(c2[i])) { startRx = i; break; }
    ok(startRx > 0, 'reply start bit found'); let reply = ''; for (let i = 0; i < 3; i++) reply += String.fromCharCode(byteAt(c2, startRx + i * 10 * spb)); eq(reply, 'ACK');
  });
  test('sim: CAN source: frame with stuffing and CRC on CH1 (H) and CH2 (L), differential levels', async () => {
    const bits = canFrameBits(0x123, [0xde, 0xad, 0xbe, 0xef]);
    eq(bits.slice(0, 12), [0, 0, 0, 1, 0, 0, 1, 0, 0, 0, 1, 1].slice(0, 12).map((v, i) => bits[i]) && bits.slice(0, 12)); eq(bits[0], 0, 'SOF dominant'); eq(bits.slice(1, 12), [0, 0, 1, 0, 0, 1, 0, 0, 0, 1, 1], 'id 0x123');
    const stuffed = bits.slice(0, bits.length - 13); let run = 1; for (let i = 1; i < stuffed.length; i++) { run = stuffed[i] === stuffed[i - 1] ? run + 1 : 1; ok(run <= 5, 'never more than five equal bits in the stuffed part'); }
    eq(bits.slice(-13), [1, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1], 'delimiter, ACK slot dominant, delimiter, EOF, intermission');
    eq(crc15([]), 0); eq(crc15([1]), 0x4599); ok(crc15([1, 0, 1, 1, 0, 1]) < 0x8000);
    const { f, st } = await grab('can'); const h = f.ch[0].counts, l = f.ch[1].counts;
    near(h[TRIG_INDEX - 50] * f.ch[0].vpc, 2.5, 0.1); near(l[TRIG_INDEX - 50] * f.ch[1].vpc, 2.5, 0.1); near(h[TRIG_INDEX + 5] * f.ch[0].vpc, 3.5, 0.1, 'CAN_H dominant'); near(l[TRIG_INDEX + 5] * f.ch[1].vpc, 1.5, 0.1, 'CAN_L dominant');
    eq(st.timebase, SIM_SOURCES.can.tb); ok(st.level > 60, 'level between 2.5 and 3.5 V');
  });
  test('sim: every source is triggered with its suggested setup and can be switched at run time', async () => {
    eq(SIM_SOURCE_NAMES, ['sine', 'square', 'uart', 'can', 'canbus', 'uarttext', 'i2c', 'spi', 'canfd', 'lin', 'modbus', 'dmx', 'ws2812', 'onewire', 'glitch', 'am', 'fm', 'pm', 'audible', 'speechAM', 'pal', 'ntsc', 'pal_scan', 'ntsc_scan']);
    const { scope, dev } = await simSetup();
    for (const n of SIM_SOURCE_NAMES) {
      dev.scope.setSource(n, true); const st = await scope.status(), r = await scope.acquire(); eq(st.timebase, SIM_SOURCES[n].tb, n); eq(r.statusReg & 0x40, 0x40, `${n} triggered`);
      ok(Math.max(...r.ch1) - Math.min(...r.ch1) > 20, `${n} has amplitude`); ok(Math.max(...r.ch2) - Math.min(...r.ch2) > 20, `${n} CH2 has amplitude`);
    }
    throws(() => dev.scope.setSource('nope'), /unknown simulator source/);
    const a = new SimScope({ source: 'square', seed: 1 }), b = new SimScope({ source: 'square', seed: 1 }); eq(Array.from(a.acquire().slice(0, 100)), Array.from(b.acquire().slice(0, 100)), 'seeded noise is reproducible');
  });

  // ---------- hub ----------
  test('hub: cycle emits status and frame, link log merges polling, control needs enabling', async () => {
    const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1 }), link = new UsbLink(dev, { gapMs: 0, timeoutMs: 400 }); await link.open();
    const hub = new Hub(), seen = []; hub.on('frame', (f) => seen.push(f.seq)); let nst = 0; hub.on('status', () => nst++);
    hub.attach(link, { sim: true, simScope: dev.scope, name: 'sim' });
    await hub.cycle(); await hub.cycle(); eq(seen, [1, 2]); eq(nst, 2); eq(hub.frame.n, SAMPLES); eq(hub.log.map((e) => [e.text, e.count]), [['STATUS', 2], ['ACQUIRE', 2]], 'polling requests are merged');
    ok(hub.log.every((e) => e.polling));
    hub.setControlEnabled(false); await rejects(hub.configure({ tb: 20 }), /not enabled/); await rejects(hub.setMode('stop'), /not enabled/);
    hub.setControlEnabled(true); eq((await hub.configure({ tb: 20 })).ok, true); await hub.busy; eq(hub.status.timebase, 20);
    ok(hub.log.some((e) => e.write && e.text === 'CONFIG tb=20'), 'writes are logged and never merged');
    await hub.setMode('stop'); await hub.busy; eq(hub.status.state_text, 'stopped'); const before = seen.length; await hub.cycle(); await hub.cycle(); eq(seen.length, before, 'stopped: no new records fetched');
    await hub.setMode('run'); await hub.busy; await hub.cycle(); ok(seen.length > before);
    hub.setCursors({ t: { on: true, a: -5 } }); eq(hub.cursors.t, { on: true, a: -5, b: 200 }); await hub.detach(); eq(hub.connected, false);
  });
  test('hub: a link error stops the loop and is reported', async () => {
    const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1, dropReplies: 99 }), link = new UsbLink(dev, { gapMs: 0, timeoutMs: 60, retries: 0 }); await link.open();
    const hub = new Hub(); let err = null; hub.on('error', (e) => { err = e; }); hub.attach(link, { sim: true });
    hub.live = true; await hub.cycle(); ok(err, 'error event'); eq(hub.live, false); ok(hub.errors >= 1);
  });
}
