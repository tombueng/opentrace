// Tests of the AI panel logic (explain.js), the agent port (agent.js) and the spectrum helpers (analysis/specutil.js).
import { explainState, SessionStats } from '../js/explain.js';
import { AgentPort, installAgent } from '../js/agent.js';
import { Hub } from '../js/hub.js';
import { UsbLink } from '../js/usb.js';
import { SimUsbDevice } from '../js/sim.js';
import { makeFrame, SAMPLES } from '../js/frames.js';
import { SpectrumAverager, WaterfallBuffer, colorMap, buildLut, harmonicRows, spectrumCsv, levelFraction } from '../js/analysis/specutil.js';
import { spectrum, harmonics } from '../js/dsp.js';

const status = (o = {}) => ({ state: 0, state_text: 'run', triggered: true, timebase: 17, slope: 0, level: 0, auto: 1, trigger_type: 0, pulse_neg: 0, pulse_when: 2, pulse_time_ns: 1000, sample_period_ns: 4000,
  vert: [{ on: 1, uv_per_count: 40000 }, { on: 1, uv_per_count: 40000 }], ...o });
const rec = (fn, o = {}) => { const a = new Int8Array(SAMPLES), b = new Int8Array(SAMPLES); for (let i = 0; i < SAMPLES; i++) { a[i] = fn(i); b[i] = 0; } return { ok: true, ch1: a, ch2: b, statusReg: o.trig === false ? 0 : 0x40 }; };
const sine = (amp, per) => (i) => Math.round(amp * Math.sin(2 * Math.PI * i / per));
const text = (r) => r.lines.map((l) => l.text).join(' ');

async function simHub() {
  const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1 }), link = new UsbLink(dev, { gapMs: 0, timeoutMs: 400 }); await link.open();
  const hub = new Hub(); hub.attach(link, { sim: true, simScope: dev.scope, name: 'sim' });
  await hub.cycle();
  return { hub, dev };
}

export function registerAi({ test, eq, ok, rejects }) {
  test('explain: no data says so and asks for a connection', () => {
    const r = explainState({});
    eq(r.lines.length, 1); ok(/No scope is connected/.test(r.summary)); eq(r.lines[0].severity, 'warn');
  });
  test('explain: a clean sine - time base, trigger in words, frequency, shape, no cautions', () => {
    const f = makeFrame(rec(sine(80, 100)), status(), 1), r = explainState({ status: status(), frame: f, connected: true, sim: false });
    const t = text(r);
    ok(t.includes('real scope') && t.includes('Time base 17') && t.includes('rising edge on CH1'), t);
    ok(t.includes('Mode auto') && /CH1: .* peak to peak/.test(t) && t.includes('looks like a sine'), t);
    ok(/CH1: .*2\.5 kHz/.test(t), 'frequency of CH1');
    eq(r.cautions.filter((c) => /clipped|forced/.test(c)), []);
    ok(r.numbers.trigger.levelV === 0 && r.numbers.last.ch[0].shape === 'sine');
  });
  test('explain: a clipped channel is called out as untrustworthy', () => {
    const f = makeFrame(rec((i) => Math.max(-128, Math.min(127, Math.round(400 * Math.sin(i / 20))))), status(), 1), r = explainState({ status: status(), frame: f, connected: true });
    ok(r.cautions.some((c) => /CH1 reaches the ADC limit/.test(c)), r.cautions.join('|'));
    ok(r.lines.some((l) => l.severity === 'bad'));
  });
  test('explain: a record forced by the auto trigger is flagged', () => {
    const f = makeFrame(rec(sine(60, 80), { trig: false }), status({ triggered: false }), 3), r = explainState({ status: status({ triggered: false }), frame: f, connected: true });
    ok(r.cautions.some((c) => /forced by the auto trigger/.test(c))); ok(/forced by the auto trigger/.test(text(r)));
  });
  test('explain: stopped state, normal mode, pulse trigger, held record and session statistics', () => {
    const st = status({ state: 1, state_text: 'stopped', auto: 0, trigger_type: 1, pulse_neg: 1, pulse_when: 3, pulse_time_ns: 5000 }), f = { ...makeFrame(rec(sine(60, 80)), st, 2), shown: true };
    const stats = new SessionStats(); stats.addFrame({ triggered: true }); stats.addFrame({ triggered: false }); stats.addTimeout();
    const t = text(explainState({ status: st, frame: f, connected: true, stats, held: true }));
    ok(t.includes('stopped') && t.includes('Mode normal') && t.includes('low pulse') && t.includes('shorter than') && t.includes('stored record is shown'), t);
    ok(t.includes('Session: 2 records, 1 forced, 1 timeouts'), t);
  });
  test('explain: a flat line and an unknown V/div are described', () => {
    const st = status({ vert: undefined }), f = makeFrame(rec(() => 0), st, 1), r = explainState({ status: st, frame: f, connected: true });
    ok(/no signal \(flat line\)/.test(text(r)) && /ADC counts/.test(text(r)));
  });

  test('agent: reads always work and are logged with origin agent; writes are refused without permission', async () => {
    const { hub, dev } = await simHub(), port = new AgentPort(hub);
    const ex = port.explainState(); ok(ex.lines.length > 3 && /simulator/.test(ex.summary));
    ok(port.getStatus().timebase === dev.scope.cfg.tb);
    const m = port.measure('both'); ok(m.ch1 && m.ch2 && Number.isFinite(m.ch1.vpp));
    const cap = await port.capture(); ok(cap.seq >= 2 && cap.measure.ch1);
    ok(hub.log.some((e) => e.origin === 'agent' && e.text === 'ACQUIRE'), 'the capture is marked agent in the link log');
    const before = dev.scope.configs.length;
    await rejects(port.setTimebase(20), /not allowed/); await rejects(port.setMode('stop'), /not allowed/); await rejects(port.setTrigger({ level: 5 }), /not allowed/);
    eq(dev.scope.configs.length, before, 'nothing reached the simulator');
    ok(hub.log.some((e) => e.origin === 'agent' && !e.ok && /refused/.test(e.text)), 'a refused call is logged');
    ok(port.calls.some((c) => !c.ok && c.name === 'setTimebase'));
  });
  test('agent: with permission and enabled control the changes pass through the guarded link, marked agent', async () => {
    const { hub, dev } = await simHub(), port = new AgentPort(hub);
    port.setAllowControl(true);
    hub.setControlEnabled(false); await rejects(port.setTimebase(20), /not enabled/); hub.setControlEnabled(true);
    const r = await port.setTimebase(20); ok(r.ok); await hub.busy; eq(dev.scope.cfg.tb, 20);
    await port.setMode('stop'); eq(dev.scope.cfg.mode, 1); await port.setMode('run'); await port.setTrigger({ trigType: 'edge', level: 7 }); eq(dev.scope.cfg.level, 7);
    await rejects(port.setMode('explode'), /run, stop or single/);
    const w = hub.log.filter((e) => e.write); ok(w.length >= 4 && w.every((e) => e.origin === 'agent'), 'all writes carry the agent origin');
    await hub.configure({ tb: 17 }); ok(hub.log.filter((e) => e.write).pop().origin === 'app', 'the user keeps the app origin');
    ok((await port.setTimebase(5)).ok, 'an index out of range is clamped before it is sent'); await hub.busy; eq(dev.scope.cfg.tb, 9);
  });
  test('agent: installAgent exposes a frozen API object and never anything beyond the listed methods', async () => {
    const { hub } = await simHub(), win = {}, port = installAgent(hub, win);
    eq(Object.keys(win.opentraceAgent).sort(), [...port.api, 'allowed', 'describe'].sort()); ok(Object.isFrozen(win.opentraceAgent));
    eq(win.opentraceAgent.allowed(), false); ok(win.opentraceAgent.explainState().lines.length > 0);
    await rejects(win.opentraceAgent.setTimebase(15), /not allowed/);
  });

  test('specutil: averaging modes (power, exponential, max hold, envelope)', () => {
    const a = new SpectrumAverager('power', 2); a.add(Float64Array.of(3, 0)); let r = a.add(Float64Array.of(4, 0));
    ok(Math.abs(r.mag[0] - Math.sqrt(12.5)) < 1e-12 && r.n === 2);
    r = a.add(Float64Array.of(4, 0)); ok(Math.abs(r.mag[0] - 4) < 1e-12, 'only the last two count');
    const e = new SpectrumAverager('exp', 4); e.add(Float64Array.of(2)); r = e.add(Float64Array.of(4)); ok(r.mag[0] > 2 && r.mag[0] < 4);
    const m = new SpectrumAverager('max', 3); m.add(Float64Array.of(1, 5)); r = m.add(Float64Array.of(2, 3)); eq(Array.from(r.mag), [2, 5]);
    const mm = new SpectrumAverager('minmax', 3); mm.add(Float64Array.of(1, 5)); r = mm.add(Float64Array.of(2, 3)); eq([Array.from(r.min), Array.from(r.max)], [[1, 3], [2, 5]]);
    a.configure('power', 8); eq(a.count, 0, 'a changed setting restarts');
  });
  test('specutil: waterfall buffer keeps the last N rows, colour maps run from dark to bright', () => {
    const w = new WaterfallBuffer(3); for (let i = 0; i < 5; i++) w.push(Float64Array.of(i), i);
    eq(w.length, 3); eq(w.fromNewest(0).t, 4); eq(w.fromNewest(2).t, 2); eq(w.fromNewest(3), null); w.setCapacity(2); eq(w.length, 2);
    for (const n of ['heat', 'viridis', 'grey']) { const lo = colorMap(n, 0), hi = colorMap(n, 1); ok(lo.every((v) => v >= 0 && v <= 255) && hi[0] + hi[1] + hi[2] > 0, n); }
    eq(colorMap('grey', 0.5), [128, 128, 128]); eq(colorMap('grey', 7), [255, 255, 255]); eq(buildLut('heat').length, 256);
    eq(levelFraction(1, 0, 100), 1); eq(levelFraction(1e-9, 0, 100), 0); ok(Math.abs(levelFraction(1e-3, 0, 100) - 0.4) < 1e-9);
  });
  test('specutil: harmonic rows and CSV of a real spectrum', () => {
    const N = 2048, x = new Float64Array(N); for (let i = 0; i < N; i++) x[i] = Math.sin(2 * Math.PI * 64 * i / N) + 0.1 * Math.sin(2 * Math.PI * 192 * i / N);
    const sp = spectrum(x, 1e6, { window: 'hann', size: N }), h = harmonics(sp.mag, sp.df, { lobe: sp.lobe, maxHarm: 4, minBin: sp.lobe + 1 }), rows = harmonicRows(h);
    eq(rows.map((r) => r.n), [1, 2, 3, 4]); ok(Math.abs(rows[2].relDb + 20) < 0.5, `3rd harmonic -20 dBc, got ${rows[2].relDb}`); eq(rows[0].relDb, 0);
    const csv = spectrumCsv(sp.mag, sp.df, 'V', 10000).split('\n'); ok(csv[0].startsWith('frequency_hz,amplitude_v_peak') && csv.length > 5 && csv.length < 400);
    eq(harmonicRows(null), []);
  });
}
