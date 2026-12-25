// Tests of phase 2: the analysis modules (history search, trend buffer, events, eye, math expressions).
import { simFrame } from './busutil.js';
import { findGlitches, findRunts, searchGlitch, searchRunt, searchFreqBelow, searchText, searchItems, parseSi, frameBusText } from '../js/analysis/histsearch.js';
import { TrendBuffer, ThresholdCounter, trendCsv, TREND_SPANS } from '../js/analysis/trendbuf.js';
import { detectEvents, findRinging, eventsCsv } from '../js/analysis/events.js';
import { autoUi, eyeAnalyze, eyeAccumulate } from '../js/analysis/eye.js';
import { parse, evaluate, calc, MathError, tokenize } from '../js/analysis/mathexpr.js';
import { HistoryStore } from '../js/histstore.js';
import { xyPhase } from '../js/widgets/xy.js';

const near = (a, b, tol, msg = '') => { if (!(Math.abs(a - b) <= tol)) throw new Error(`${msg} expected ${b} +-${tol}, got ${a}`); };

export function registerAnalysis({ test, eq, ok }) {
  const env = (n, f = {}) => ({ ch1: Float64Array.from({ length: n }, (_, i) => (f.ch1 ? f.ch1(i) : i)), ch2: new Float64Array(n).fill(f.ch2 ?? 2), t: Float64Array.from({ length: n }, (_, i) => i), ref: null });
  const errOf = (txt) => { try { parse(txt); } catch (e) { return e; } return null; };

  // ---------- history search ----------
  test('histsearch: glitches and runts of the faulty source, none in a clean square', () => {
    const f = simFrame('glitch'), c = f.ch[0].counts;
    eq(findGlitches(c).length, 3); eq(findRunts(c).length, 4);
    eq(searchGlitch(f, 0).length, 3, 'one hit per glitch'); eq(searchRunt(f, 1).length, 4, 'CH2 carries the same signal');
    ok(findRunts(c).every((r) => r.frac > 0.25 && r.frac < 0.75));
    const sq = simFrame('square').ch[0].counts; eq(findGlitches(sq).length, 0); eq(findRunts(sq).length, 0);
    eq(findGlitches(simFrame('sine').ch[0].counts).length, 0, 'a sine has none');
  });
  test('histsearch: a glitch of one sample on a plateau, a runt at the record border and a slow edge are told apart', () => {
    const a = new Int8Array(400).fill(-40); for (let i = 200; i < 400; i++) a[i] = 40;      // one clean edge
    eq(findGlitches(a).length, 0); eq(findRunts(a).length, 0);
    const g = Int8Array.from(a); g[100] = 40; eq(findGlitches(g).length, 1); eq(findGlitches(g)[0].s, 100); eq(findGlitches(g)[0].width, 1);
    const g2 = Int8Array.from(a); g2[100] = 40; g2[101] = 40; eq(findGlitches(g2)[0].width, 2);
    const r = Int8Array.from(a); for (let i = 100; i < 110; i++) r[i] = -40 + 36; eq(findRunts(r).length, 1);          // leaves the plateau by 45 % of the swing
    const ramp = new Int8Array(400); for (let i = 0; i < 400; i++) ramp[i] = i < 100 ? -40 : i < 140 ? -40 + (i - 100) * 2 : 40; eq(findRunts(ramp).length, 0, 'a slow edge that arrives is no runt');
  });
  test('histsearch: frequency below a limit, text in the decoded bus data', () => {
    const f = simFrame('sine');
    eq(searchFreqBelow(f, 0, 2000).length, 1); eq(searchFreqBelow(f, 0, 500).length, 0); eq(searchFreqBelow(simFrame('uart'), 0, 1e9).length >= 0, true);
    const u = simFrame('uart');
    ok(frameBusText(u).includes('OpenTrace')); eq(searchText(u, 0, 'opentrace').length, 1, 'case does not matter'); eq(searchText(u, 0, 'zzz').length, 0); eq(searchText(u, 0, '').length, 0);
    eq(searchText(simFrame('sine'), 0, 'OpenTrace').length, 0);
  });
  test('histsearch: SI values, searching a list marks the hits and can be cancelled', async () => {
    eq(parseSi('1k'), 1000); eq(parseSi('2.5 kHz'), 2500); near(parseSi('20m'), 0.02, 1e-12); eq(parseSi('1e3'), 1000); ok(Number.isNaN(parseSi('abc')));
    const items = [simFrame('sine'), simFrame('glitch'), simFrame('square'), simFrame('glitch')].map((frame, i) => ({ id: i + 1, frame }));
    const hits = await searchItems(items, 'glitch', 0, '', { chunk: 1 });
    eq([...hits.keys()], [2, 4]); eq(hits.get(2).length, 3);
    let n = 0; const cut = await searchItems(items, 'glitch', 0, '', { chunk: 1, cancelled: () => n++ >= 2 }); ok(cut.size < 2);
    const st = new HistoryStore(3), first = st.add({ time: 1 }); st.pin(first.id);
    for (let i = 2; i <= 6; i++) st.add({ time: i });
    eq(st.items.map((x) => x.frame.time), [1, 5, 6], 'the pinned record stays, the oldest unpinned ones go'); eq(st.pinned.length, 1);
    st.setCapacity(10); st.add({ time: 7 }); eq(st.length, 4); st.clear(); eq(st.items.map((x) => x.frame.time), [1], 'clear keeps the pinned record');
  });

  // ---------- trend buffer ----------
  test('trendbuf: min / max / mean survive decimation, the total count is kept', () => {
    const b = new TrendBuffer({ capacity: 100 });
    for (let i = 0; i < 1000; i++) b.add(i, i % 10 === 0 ? 100 : i % 7);
    ok(b.length <= 100, `length ${b.length}`); eq(b.total, 1000);
    const s = b.stats(0, 1000); eq(s.n, 1000); eq(s.max, 100); eq(s.min, 0);
    const mean = Array.from({ length: 1000 }, (_, i) => (i % 10 === 0 ? 100 : i % 7)).reduce((x, y) => x + y, 0) / 1000; near(s.mean, mean, 1e-9);
    ok(b.b.every((x) => x.t0 <= x.t1 && x.min <= x.max)); ok(b.b.some((x) => x.n > 1), 'buckets merged');
  });
  test('trendbuf: retention, ranges, pixel columns, non-finite values, spans', () => {
    const b = new TrendBuffer({ capacity: 1000, retention: 60 });
    for (let t = 0; t < 200; t++) b.add(t, t);
    eq(b.first >= 139, true, 'older than the retention time is dropped'); eq(b.add(300, NaN), false); eq(b.add(NaN, 1), false);
    const c = b.columns(140, 200, 6); eq(c.mean.length, 6); ok(c.min[0] <= c.mean[0] && c.mean[0] <= c.max[0]); ok(Number.isNaN(b.columns(0, 10, 2).mean[0]));
    eq(TREND_SPANS[0][0], 60); eq(TREND_SPANS[TREND_SPANS.length - 1][0], 86400);
    const big = new TrendBuffer({ capacity: 20000, retention: 86400 }); for (let i = 0; i < 30000; i++) big.add(i * 2, Math.sin(i / 50)); ok(big.length <= 20000); near(big.stats(0, 1e9).max, 1, 1e-3);
  });
  test('trendbuf: thresholds are counted, CSV text', () => {
    const th = new ThresholdCounter(); th.hi = 3; th.lo = 1;
    eq([0, 2, 4, 5].map((v) => th.check(v)), ['low', '', 'high', 'high']); eq([th.above, th.below], [2, 1]); th.reset(); eq(th.above, 0);
    const b = new TrendBuffer(); b.add(1700000000, 1.5); b.add(1700000001, 2.5);
    const csv = trendCsv(b.b).split('\n');
    eq(csv[0], 'time_iso,seconds,value,min,max,mean'); eq(csv[1], '2023-11-14T22:13:20.000Z,0.000,1.5,1.5,1.5,1.5'); eq(csv[2].split(',')[1], '1.000'); eq(csv.length, 4); eq(trendCsv([]), 'time_iso,seconds,value,min,max,mean\n');
  });

  // ---------- events ----------
  test('events: glitch, runt and ringing with time stamps, csv', () => {
    const f = simFrame('glitch'), ev = detectEvents(f, { busErrors: false }).filter((e) => e.ch === 0);
    eq(ev.map((e) => e.type), ['runt', 'ringing', 'glitch', 'runt', 'ringing', 'glitch', 'runt', 'ringing', 'glitch', 'runt', 'ringing']);
    ok(ev.every((e, i) => i === 0 || e.s >= ev[i - 1].s), 'sorted by time');
    const only = detectEvents(f, { types: new Set(['glitch']) }); ok(only.every((e) => e.type === 'glitch')); eq(only.length, 6, 'both channels carry it');
    eq(detectEvents(simFrame('square'), { busErrors: false }).length, 0);
    eq(findRinging(f.ch[0].counts, { minPct: 90 }).length, 0, 'the threshold matters');
    const csv = eventsCsv([{ n: 1, type: 'glitch', ch: 0, tRel: 1e-3, tAbs: 0, size: '1 sample, "x"' }]).split('\n');
    eq(csv[0], 'n,type,channel,time_rel_trigger_s,time_iso,detail'); eq(csv[1], '1,glitch,CH1,1.000000e-3,1970-01-01T00:00:00.000Z,"1 sample, ""x"""');
  });
  test('events: bus error frames come from the decoder (a CAN frame with a wrong CRC)', async () => {
    const { canFrameBits } = await import('../js/simsources.js'), { makeFrame } = await import('../js/frames.js');
    const bits = canFrameBits(0x123, [1, 2, 3, 4], { badCrc: true }), n = 4064, T = 20, c = new Int8Array(n), c2 = new Int8Array(n);
    for (let i = 0; i < n; i++) { const k = Math.floor((i - 100) / T), b = k >= 0 && k < bits.length ? bits[k] : 1; c[i] = b ? 20 : 70; c2[i] = b ? 20 : -30; }
    const f = makeFrame({ ch1: c, ch2: c2, statusReg: 0x40 }, { sample_period_ns: 100, timebase: 12 }, 1);
    const ev = detectEvents(f, { types: new Set(['error']) });
    ok(ev.length >= 1 && ev[0].type === 'error' && /CRC/.test(ev[0].size), JSON.stringify(ev));
    eq(detectEvents(f, { types: new Set(['error']), busErrors: false }).length, 0, 'the bus decode runs only on request');
  });

  // ---------- eye ----------
  test('eye: unit interval of a UART at 115200 baud, opening and jitter', () => {
    const f = simFrame('uarttext'), c = f.ch[0].counts, ui = autoUi(c, f.dt * 1e9);
    ok(ui, 'a unit interval is found'); near(ui.T * f.dt * 1e9, 8680, 150, 'UI in ns');
    const r = eyeAnalyze(c, ui.T, f.dt * 1e9);
    ok(r.height > 0.85 * (r.high - r.low), `height ${r.height}`); ok(r.width > 0.6 * r.T, `width ${r.width}`); ok(r.jitterRms < 0.15 * r.T); near(r.mid, (r.high + r.low) / 2, 1, 'crossing level in the middle');
    eq(autoUi(simFrame('sine').ch[0].counts, 1000), null, 'a sine has no unit interval');
    const W = 100, H = 60, g = new Float32Array(W * H); eyeAccumulate(g, W, H, c, ui.T, r.t0, -128, 127);
    ok(g.reduce((a, b) => a + b, 0) > 3000, 'density accumulated');
    // the eye centre (0.25 and 0.75 of the 2 UI width) holds only the two levels, no mid-level samples
    const row = (y) => { let s = 0; for (let x = 0.2 * W; x < 0.3 * W; x++) s += g[y * W + Math.floor(x)]; return s; };
    const midRow = Math.floor(H - 1 - ((r.mid + 128) / 255 * H)); ok(row(midRow) === 0 || row(midRow) < 0.02 * row(Math.floor(H - 1 - ((r.high + 128) / 255 * H))), 'open eye');
  });

  // ---------- math expressions ----------
  test('mathexpr: precedence, associativity, unary minus, SI suffixes, constants', () => {
    const v = (t) => calc(t, env(4), 1)[0];
    eq(v('2 + 3 * 4'), 14); eq(v('(2 + 3) * 4'), 20); eq(v('2 ^ 3 ^ 2'), 512); eq(v('-2 ^ 2'), -4); eq(v('2 ^ -1'), 0.5); eq(v('10 - 4 - 3'), 3); eq(v('8 / 4 / 2'), 1); eq(v('--3'), 3);
    eq(v('1k'), 1000); near(v('20m'), 0.02, 1e-12); near(v('3u'), 3e-6, 1e-15); eq(v('2M'), 2e6); eq(v('1.5e3'), 1500); near(v('pi'), Math.PI, 1e-12); eq(v('2k * 1m'), 2);
    eq(tokenize('1k').length, 2, 'number with suffix is one token');
  });
  test('mathexpr: channels, functions and the vectorized operations', () => {
    const e = env(8), y = (t) => Array.from(calc(t, e, 0.5));
    eq(y('ch1 + ch2'), [2, 3, 4, 5, 6, 7, 8, 9]); eq(y('ch1 * ch2 - 1'), [-1, 1, 3, 5, 7, 9, 11, 13]); eq(y('abs(ch1 - 3)'), [3, 2, 1, 0, 1, 2, 3, 4]); eq(y('min(ch1, 3)'), [0, 1, 2, 3, 3, 3, 3, 3]); eq(y('max(ch1, ch2)'), [2, 2, 2, 3, 4, 5, 6, 7]);
    eq(y('sqrt(16)'), new Array(8).fill(4)); near(y('sin(pi/2)')[0], 1, 1e-12); near(y('cos(0)')[0], 1, 1e-12);
    eq(y('d/dt(ch1)'), new Array(8).fill(2), 'a ramp of slope 1 per sample at 0.5 s per sample'); eq(y('ddt(ch1)'), new Array(8).fill(2));
    eq(y('integral(1)'), [0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5]); near(y('integral(ch1)')[7], 0.5 * 0.5 * 49, 1e-9, 'integral of a ramp (trapezoid)');
    eq(y('avg(ch1, 2)'), [0, 0.5, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5]);
    const step = env(2000, { ch1: (i) => (i < 10 ? 0 : 1) }), lp = Array.from(calc('lowpass(ch1, 10)', step, 1e-3)), hp = Array.from(calc('highpass(ch1, 10)', step, 1e-3));
    near(lp[1999], 1, 1e-3, 'low pass settles'); near(lp[10 + 15], 1 - Math.exp(-2 * Math.PI * 10 * 15e-3), 0.05, 'time constant'); near(hp[1999], 0, 1e-3); ok(hp[10] > 0.8, 'high pass passes the step');
    const withRef = { ...env(4), ref: Float64Array.from([1, 1, 1, 1]) }; eq(Array.from(evaluate(parse('ch1 - ref'), withRef, 1)), [-1, 0, 1, 2]);
    eq(Array.from(evaluate(parse('t * 2'), env(3), 1)), [0, 2, 4]);
  });
  test('mathexpr: errors carry the position, unknown names and code are plain parse errors', () => {
    let e = errOf('2 +'); ok(e instanceof MathError); eq(e.pos, 3);
    e = errOf('2 $ 3'); eq(e.pos, 2); ok(/unexpected character/.test(e.message));
    e = errOf('foo(1)'); eq(e.pos, 0); ok(/unknown function/.test(e.message));
    e = errOf('1 + bar'); eq(e.pos, 4); ok(/unknown name/.test(e.message));
    e = errOf('abs(1, 2)'); ok(/needs 1/.test(e.message)); e = errOf('min(1)'); ok(/needs 2/.test(e.message));
    e = errOf('(1 + 2'); ok(/expected "\)"/.test(e.message)); e = errOf(''); ok(/empty/.test(e.message)); e = errOf('1 2'); eq(e.pos, 2);
    for (const bad of ['(function(){})()', 'constructor', '__proto__', 'ch1.constructor', 'this', 'ch1[0]', 'window', 'alert(1)', "'a'", 'toString', 'hasOwnProperty(1)', 'ch1 = 2', 'import("x")', '`x`', 'ch1; ch2']) { const x = errOf(bad); ok(x instanceof MathError, `${bad} must be a plain parse error`); }
    let err = null; try { calc('ref + 1', env(4), 1); } catch (x) { err = x; } ok(err instanceof MathError && /reference/.test(err.message));
    err = null; try { calc('lowpass(ch1, ch2)', env(4), 1); } catch (x) { err = x; } ok(err instanceof MathError && /constant/.test(err.message));
    err = null; try { calc('lowpass(ch1, 0)', env(4), 1); } catch (x) { err = x; } ok(err instanceof MathError);
    err = null; try { calc('avg(ch1, 99)', env(4), 1); } catch (x) { err = x; } ok(err instanceof MathError);
  });
  test('xy: phase of a delayed copy', () => {
    const n = 4000, T = 200, a = Float64Array.from({ length: n }, (_, i) => Math.sin(2 * Math.PI * i / T)), b = Float64Array.from({ length: n }, (_, i) => Math.sin(2 * Math.PI * (i - 50) / T));
    near(xyPhase(a, b, T), 90, 2); near(xyPhase(a, a, T), 0, 0.5); ok(Number.isNaN(xyPhase(a, b, 2)));
  });
}
