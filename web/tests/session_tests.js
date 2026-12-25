// Tests of phase 2: record / replay, export builders, setups.
import { simFrame } from './busutil.js';
import * as S from '../js/session.js';
import * as X from '../js/export.js';
import * as U from '../js/setups.js';
import { SimUsbDevice } from '../js/sim.js';
import { UsbLink } from '../js/usb.js';
import { Hub } from '../js/hub.js';
import { SAMPLES, TRIG_INDEX } from '../js/frames.js';

const tick = () => new Promise((r) => setTimeout(r, 0));
function fakeClock() {
  const q = []; let id = 0;
  return { q, setTimeout: (fn, ms) => { q.push({ id: ++id, fn, ms }); return id; }, clearTimeout: (h) => { const i = q.findIndex((x) => x.id === h); if (i >= 0) q.splice(i, 1); },
    async fire() { const t = q.shift(); if (t) { t.fn(); await tick(); await tick(); } return t ? t.ms : null; } };
}
function fakeSink() {
  const s = { shown: [], began: 0, ended: 0, async beginReplay() { s.began++; }, endReplay() { s.ended++; }, pushFrame(f, o) { s.shown.push({ f, o }); } };
  return s;
}
function fakeStorage() { const m = {}; return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); } }; }
const fr = (src, t, seq) => { const f = simFrame(src); f.time = t; f.seq = seq; return f; };

export function registerSession({ test, eq, ok, throws, rejects, bytes, simSetup }) {
  void [throws, bytes, simSetup];
  // ---------- session format ----------
  test('session: base64 of Int8 samples round trips every value', () => {
    const a = new Int8Array(256); for (let i = 0; i < 256; i++) a[i] = i - 128;
    eq(Array.from(S.fromB64(S.toB64(a))), Array.from(a));
  });
  test('session: records -> JSON -> load gives identical samples, status and measurements', () => {
    const frames = [fr('sine', 1000, 1), fr('square', 1500, 2), fr('uart', 2600, 3)];
    const recs = frames.map((f) => S.frameToRecord(f, 1000));
    const text = JSON.stringify(S.buildSession(recs, { source: 'simulator', sim: true, notes: 'n', version: '0.1.0' }));
    const r = S.parseSession(text);
    ok(r.ok, r.problems.join()); eq(r.session.records.length, 3); eq(r.session.records.map((x) => x.t), [0, 500, 1600]);
    r.session.records.forEach((rec, i) => {
      const f = S.recordToFrame(rec), o = frames[i];
      eq(Array.from(f.ch[0].counts), Array.from(o.ch[0].counts)); eq(Array.from(f.ch[1].counts), Array.from(o.ch[1].counts));
      eq(f.dt, o.dt); eq(f.ch[0].vpc, o.ch[0].vpc); eq(f.triggered, o.triggered); eq(f.n, SAMPLES);
    });
    eq(r.session.source, 'simulator'); eq(r.session.notes, 'n'); eq(r.session.count, 3);
  });
  test('session: damaged files are refused, damaged records are dropped and reported', () => {
    ok(!S.parseSession('{nope').ok); ok(!S.parseSession('[]').ok); ok(!S.parseSession({ format: 'other/1', records: [] }).ok);
    ok(!S.parseSession({ format: S.SESSION_FORMAT }).ok); ok(!S.parseSession({ format: S.SESSION_FORMAT, records: [] }).ok);
    const good = S.frameToRecord(fr('sine', 0, 1), 0);
    const r = S.parseSession({ format: S.SESSION_FORMAT, records: [good, { ...good, ch1: 'AAAA' }, null, { ...good, ch2: 5 }, good] });
    ok(r.ok); eq(r.session.records.length, 2); eq(r.dropped, 3); ok(r.problems.some((p) => p.includes('dropped')));
  });
  test('session: a newer format is flagged but read, huge input and too many records are capped', () => {
    const good = S.frameToRecord(fr('sine', 0, 1), 0);
    const r = S.parseSession({ format: 'opentrace-session/2', records: [good] }); ok(r.ok); ok(r.problems[0].includes('newer'));
    const many = S.parseSession({ format: S.SESSION_FORMAT, records: new Array(S.MAX_RECORDS + 5).fill(good) }); eq(many.session.records.length, S.MAX_RECORDS); ok(many.problems.some((p) => p.includes('rest is ignored')));
    const big = S.parseSession(' '.repeat(S.MAX_FILE_BYTES + 1)); ok(!big.ok); ok(big.problems[0].includes('larger'));
  });
  test('session: the recorder takes live records only and stops at its limits', () => {
    const hub = new Hub(), done = [];
    const rec = new S.Recorder(hub, { maxRecords: 3, onChange: () => done.push(1) });
    hub.pushFrame(fr('sine', 100, 1)); eq(rec.records.length, 0, 'not recording yet');
    rec.start(); hub.pushFrame(fr('sine', 1000, 2)); hub.pushFrame(fr('sine', 1200, 3), { replay: true }); hub.showFrame(fr('sine', 1300, 4));
    eq(rec.records.length, 1, 'replayed and shown frames are ignored');
    hub.pushFrame(fr('sine', 1500, 5)); hub.pushFrame(fr('sine', 1900, 6));
    eq(rec.records.length, 3); ok(!rec.active, 'stops at the record limit'); ok(rec.stoppedBy.includes('limit')); eq(rec.records.map((x) => x.t), [0, 500, 900]);
    hub.pushFrame(fr('sine', 2000, 7)); eq(rec.records.length, 3);
    const t = new S.Recorder(hub, { maxMs: 1000 }); t.start(); hub.pushFrame(fr('sine', 5000, 8)); hub.pushFrame(fr('sine', 6500, 9)); ok(!t.active); ok(t.stoppedBy.includes('time'));
  });
  test('session: the player steps, seeks and keeps the recorded timing at the chosen speed', async () => {
    const recs = [0, 100, 300, 1300].map((t, i) => S.frameToRecord(fr('sine', t, i + 1), 0)), sink = fakeSink(), clock = fakeClock();
    const p = new S.Player(sink, recs, { timer: clock });
    await p.seek(1); eq(sink.began, 1); eq(p.index, 1); ok(sink.shown[0].o.replay === true); ok(sink.shown[0].f.seq === 2);
    await p.step(1); eq(p.index, 2); await p.step(-1); eq(p.index, 1); await p.seek(99); eq(p.index, 3); await p.step(1); eq(p.index, 3, 'clamped at the end');
    await p.seek(0); p.setSpeed(2); await p.play(); ok(p.playing);
    eq(clock.q[0].ms, 50, 'gap of 100 ms at 2x'); await clock.fire(); eq(p.index, 1); eq(clock.q[0].ms, 100); await clock.fire(); eq(p.index, 2); eq(clock.q[0].ms, 500); await clock.fire(); eq(p.index, 3);
    ok(!p.playing, 'stops at the end without loop'); eq(clock.q.length, 0);
    p.setLoop(true); await p.play(); eq(p.index, 0, 'play at the end starts again'); await clock.fire(); await clock.fire(); await clock.fire(); eq(p.index, 3); await clock.fire(); eq(p.index, 0, 'loop'); ok(p.playing);
    p.pause(); eq(clock.q.length, 0); p.setSpeed(100); eq(p.speed, 8); p.setSpeed(0.01); eq(p.speed, 0.25);
    p.stop(); eq(sink.ended, 1); eq(p.index, -1);
  });
  test('session: replayed records reach the views as record and frame events through the hub', async () => {
    const hub = new Hub(), got = [], recs = [S.frameToRecord(fr('sine', 0, 1), 0), S.frameToRecord(fr('square', 400, 2), 0)];
    hub.on('frame', (f) => got.push(['frame', f.replay])); hub.on('record', (f) => got.push(['record', f.replay]));
    const p = new S.Player(hub, recs); await p.seek(0); await p.step(1);
    eq(got, [['record', true], ['frame', true], ['record', true], ['frame', true]]); eq(hub.mode, 'replay'); p.stop(); eq(hub.mode, 'live');
  });

  // ---------- export builders ----------
  test('export: CSV of the samples has the header, one row per sample and the time relative to the trigger', () => {
    const f = simFrame('sine'), lines = X.samplesCsv(f).trim().split('\n');
    eq(lines[0], 'index,t_s,ch1_counts,ch1_V,ch2_counts,ch2_V'); eq(lines.length, SAMPLES + 1);
    const c = lines[TRIG_INDEX + 1].split(','); eq(+c[0], TRIG_INDEX); eq(+c[1], 0); eq(+c[2], f.ch[0].counts[TRIG_INDEX]); ok(Math.abs(+c[3] - f.ch[0].counts[TRIG_INDEX] * f.ch[0].vpc) < 1e-4);
    ok(lines[1].split(',')[1].startsWith('-')); const g = simFrame('sine'); g.ch[1].vpc = null; eq(X.samplesCsv(g).split('\n')[1].split(',')[5], '');
  });
  test('export: JSON of a record has settings, channels and measurements; counts only on request', () => {
    const f = simFrame('square'), j = X.frameJson(f);
    eq(j.format, 'opentrace-record/1'); eq(j.samples, SAMPLES); eq(j.channels.length, 2); ok(j.measurements[0].freq > 900 && j.measurements[0].freq < 1100); ok(!('counts' in j.channels[0]));
    eq(X.frameJson(f, { samples: true }).channels[1].counts.length, SAMPLES); JSON.stringify(j);
  });
  test('export: WAV is 16 bit PCM with a correct header, resampled and normalised', () => {
    const f = simFrame('sine'), w = X.wavBytes(f, { ch: 0, rate: 48000, mode: 'real' }), v = new DataView(w.buffer), tag = (o) => String.fromCharCode(...w.slice(o, o + 4));
    eq([tag(0), tag(8), tag(12), tag(36)], ['RIFF', 'WAVE', 'fmt ', 'data']); eq(v.getUint16(20, true), 1); eq(v.getUint16(22, true), 1); eq(v.getUint32(24, true), 48000); eq(v.getUint16(34, true), 16);
    const n = v.getUint32(40, true) / 2; eq(w.length, 44 + n * 2); eq(v.getUint32(4, true), w.length - 8); eq(n, Math.floor(SAMPLES * 48000 * f.dt));
    let peak = 0; for (let i = 0; i < n; i++) peak = Math.max(peak, Math.abs(v.getInt16(44 + 2 * i, true))); ok(peak > 0.85 * 32767 && peak <= 0.9 * 32767 + 1, `peak ${peak}`);
    const st = X.wavBytes(f, { ch: 'both', rate: 44100, mode: 'stretch' }), sv = new DataView(st.buffer); eq(sv.getUint16(22, true), 2); eq(sv.getUint32(28, true), 44100 * 4); eq(st.length, 44 + SAMPLES * 4);
    eq(X.resample(Float64Array.from([0, 1, 2, 3]), 4, 2).length, 2); eq(Array.from(X.resample(Float64Array.from([2, 4, 6, 8]), 4, 2)), [3, 7]);
  });
  test('export: report page is self-contained, lists settings and measurements, escapes text', () => {
    const f = simFrame('sine'), html = X.reportHtml({ title: 'T <1>', frame: f, shots: [{ title: 'Scope', dataUrl: 'data:image/png;base64,AAAA' }], notes: 'a <b> & c', device: 'simulator', date: new Date('2026-01-02T03:04:05Z') });
    ok(html.startsWith('<!doctype html>')); ok(html.includes('T &lt;1&gt;')); ok(html.includes('2026-01-02 03:04:05')); ok(html.includes('<h2>Measurements</h2>') && html.includes('Frequency') && html.includes('Pk-Pk'));
    ok(html.includes('src="data:image/png;base64,AAAA"')); ok(html.includes('a &lt;b&gt; &amp; c')); ok(!/<script|https?:\/\//.test(html), 'no scripts, no external references');
    ok(!X.reportHtml({}).includes('<h2>Measurements</h2>'));
  });

  // ---------- setups ----------
  const base = { tb: 15, slope: 1, level: -20, auto: 0, trigType: 1, pulseNeg: 1, pulseWhen: 3, pulseNs: 5000 };
  test('setups: validation uses the ranges of the CONFIG guard', () => {
    ok(U.validateSetup(base).ok); ok(U.validateSetup({ tb: 9, slope: 0, level: 1000, auto: 1 }).ok);
    for (const bad of [{ ...base, tb: 8 }, { ...base, tb: 32 }, { ...base, slope: 2 }, { ...base, level: 1001 }, { ...base, auto: 3 }, { ...base, trigType: 2 }, { ...base, pulseWhen: 4 }, { ...base, pulseNs: 10 }, { ...base, pulseNs: 5e9 }, { ...base, tb: 1.5 }, { ...base, tb: '15' }, { slope: 0, level: 0, auto: 1 }, null, [], 5]) ok(!U.validateSetup(bad).ok, JSON.stringify(bad));
    eq(U.validateSetup({ ...base, mode: 1, junk: 7 }).setup, base, 'unknown keys and RUN / STOP are not kept');
    eq(U.setupFromStatus({ timebase: 15, slope: 0, level: 3, auto: 1, trigger_type: 0, pulse_neg: 0, pulse_when: 2, pulse_time_ns: 1000 }), { tb: 15, slope: 0, level: 3, auto: 1, trigType: 0, pulseNeg: 0, pulseWhen: 2, pulseNs: 1000 }); eq(U.setupFromStatus(null), null); eq(U.setupFromStatus({ timebase: 15 }), null);
  });
  test('setups: store saves, renames, deletes, exports and imports (invalid entries are skipped)', () => {
    const st = new U.SetupStore(fakeStorage());
    ok(st.save('  My   setup ', base).ok); eq(st.names(), ['My setup']); ok(!st.save('', base).ok); ok(!st.save('x', { ...base, tb: 99 }).ok);
    ok(st.rename('My setup', 'B').ok); eq(st.names(), ['B']); ok(st.save('A', { tb: 10, slope: 0, level: 0, auto: 1 }).ok); ok(!st.rename('A', 'B').ok); ok(!st.rename('zz', 'Q').ok);
    const ex = JSON.parse(JSON.stringify(st.exportJson())); eq(ex.format, 'opentrace-setups/1');
    const other = new U.SetupStore(fakeStorage()); ex.setups.bad = { ...base, level: 5000 };
    const r = other.importJson(JSON.stringify(ex)); eq(r.imported, 2); ok(r.problems.some((p) => p.includes('bad'))); eq(other.names(), ['A', 'B']); eq(other.get('B').pulseNs, 5000);
    ok(!other.importJson('nope').ok); ok(!other.importJson({ format: 'x', setups: {} }).ok);
    ok(st.remove('A')); ok(!st.remove('A')); eq(st.names(), ['B']);
    const full = new U.SetupStore(fakeStorage()); for (let i = 0; i < U.MAX_SETUPS; i++) full.save(`s${i}`, base); ok(!full.save('one more', base).ok); ok(full.save('s3', base).ok, 'overwriting is fine');
  });
  test('setups: applying goes through the guarded CONFIG command into the simulator and nothing else is sent', async () => {
    const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1 }), link = new UsbLink(dev, { gapMs: 0, timeoutMs: 400 }); await link.open();
    const hub = new Hub(); hub.attach(link, { sim: true, simScope: dev.scope, name: 'sim' }); await hub.cycle();
    const n0 = dev.log.length, r = await applySetupNow(hub, { tb: 18, slope: 1, level: 10, auto: 0, trigType: 1, pulseNeg: 1, pulseWhen: 3, pulseNs: 5000 });
    ok(r.ok); await hub.busy; eq(hub.status.timebase, 18); eq(hub.status.slope, 1); eq(hub.status.level, 10); eq(hub.status.auto, 0); eq(hub.status.trigger_type, 1); eq(hub.status.pulse_time_ns, 5000);
    const sent = dev.log.slice(n0).filter((c) => c !== 0x71 && c !== 0x62); eq(sent, [0x70], 'one CONFIG, no other write');
    eq(dev.scope.configs.length, 1); eq(dev.scope.configs[0][7], 0xff, 'RUN / STOP stays "keep"'); eq(dev.scope.vert, [{ vb: 5, probe: 1 }, { vb: 5, probe: 1 }], 'vertical stage untouched');
    await rejects(U.applySetup(hub, { tb: 99, slope: 0, level: 0, auto: 1 }), /not valid/);
    hub.setControlEnabled(false); await rejects(U.applySetup(hub, base), /not enabled/);
    const back = U.setupFromStatus(hub.status); eq(back.tb, 18);
  });
  const applySetupNow = (hub, s) => U.applySetup(hub, s);
}
