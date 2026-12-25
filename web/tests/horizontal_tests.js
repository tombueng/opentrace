// Tests of the horizontal position, the zoom window and the hold-off: the arithmetic (js/horizontal.js, the same numbers as target/otd/horiz.c and tools/tests/test_otd_horizontal.py),
// the protocol pieces (CURSOR ops 5 .. 7, the hold-off field of CONFIG, the STATUS block), the simulated scope, the hub and the widget registry.
import { assertAllowed, buildConfig, configRefusal, decodeStatus, decodeHorizontal, CMD, CONFIG_LENGTH_HOLDOFF, Scope } from '../js/protocol.js';
import { HEAD_DEBUG } from '../js/frame.js';
import { SimUsbDevice } from '../js/sim.js';
import { UsbLink } from '../js/usb.js';
import { Hub, describeConfig, describeCursor } from '../js/hub.js';
import * as H from '../js/horizontal.js';
import * as FP from '../js/frontpanel.js';
import { REGISTRY } from '../js/widgets/index.js';

const b = (...a) => Uint8Array.from(a);
const i16 = (v) => [v & 255, (v >> 8) & 255];

export function registerHorizontal({ test, eq, ok, throws, rejects }) {
  async function setup(opts = {}) {
    const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1, ...opts }), link = new UsbLink(dev, { gapMs: 0, timeoutMs: 400 }); await link.open();
    const hub = new Hub(); hub.attach(link, { sim: true, simScope: dev.scope, name: 'sim' });
    await hub.cycle();
    return { dev, link, hub, scope: new Scope(link), sim: dev.scope };
  }
  const fresh = async (hub) => { while (hub.busy) await hub.busy; await hub.cycle(); };
  const code = async (fn) => { try { await fn(); } catch (e) { return e; } return null; };

  // ---------- the arithmetic ----------
  test('horizontal: the window of 3200 samples moves inside the record of 4064: -442 .. +422 samples (-2.2 .. +2.1 divisions) at x1', () => {
    eq(H.limitsOf(0), { min: -442, max: 422 }); eq(H.spanOf(0), 3200); eq(H.startOf(0, 0), 422); eq(H.startOf(422, 0), 0); eq(H.startOf(-442, 0), 864);
    eq(H.startOf(10000, 0), 0, 'a position outside the range is clamped for the window'); eq(H.startOf(-10000, 0), 864);
  });
  test('horizontal: zoom x1 .. x32 narrows the window around the centre of the screen and widens the range of the position', () => {
    eq(H.ZOOMS, [1, 2, 4, 8, 16, 32]); eq([0, 1, 2, 3, 4, 5].map(H.spanOf), [3200, 1600, 800, 400, 200, 100]);
    eq(H.limitsOf(2), { min: 2022 - 400 - (4064 - 800), max: 2022 - 400 }); eq(H.startOf(200, 2), 2022 - 400 - 200);
    for (let z = 0; z < 6; z++) { const { min, max } = H.limitsOf(z); eq(H.startOf(max, z), 0); eq(H.startOf(min, z), 4064 - H.spanOf(z)); }
  });
  test('horizontal: one code of the knob is 1/640 of the window = one pixel, at least one sample (a detent = 4 codes = 20 samples at x1)', () => eq([0, 1, 2, 3, 4, 5].map(H.stepOf), [5, 2, 1, 1, 1, 1]));
  test('horizontal: the position is kept in time when the time base changes (samples rescaled, truncated towards zero, clamped)', () => {
    eq(H.rescale(200, 14, 17, 0), 20); eq(H.rescale(-200, 14, 17, 0), -20); eq(H.rescale(-25, 14, 17, 0), -2); eq(H.rescale(20, 17, 14, 0), 200);
    eq(H.rescale(420, 17, 14, 0), 422, 'clamped to the end of the record'); eq(H.rescale(0, 14, 17, 0), 0);
  });
  test('horizontal: plan checks a request like the firmware (position range of the zoom, zoom 0 .. 5, keep)', () => {
    const cur = { position: 100, zoom: 0 };
    eq(H.plan(cur, { position: 50 }), { ok: true, position: 50, zoom: 0 }); eq(H.plan(cur, {}), { ok: true, position: 100, zoom: 0 });
    ok(!H.plan(cur, { position: 423 }).ok && !H.plan(cur, { position: -443 }).ok && !H.plan(cur, { position: 1.5 }).ok && !H.plan(cur, { zoom: 6 }).ok && !H.plan(cur, { zoom: -1 }).ok);
    ok(/outside -442 \.\. 422/.test(H.plan(cur, { position: 500 }).reason));
    eq(H.plan({ position: 400, zoom: 0 }, { zoom: 3 }), { ok: true, position: 400, zoom: 3 }, 'the position stays when it fits the new zoom');
    eq(H.plan({ position: 1500, zoom: 2 }, { zoom: 0 }), { ok: true, position: 422, zoom: 0 }, 'a kept position is clamped to the wider window');
    eq(H.plan({ position: 0, zoom: 0 }, { position: 1500, zoom: 2 }), { ok: true, position: 1500, zoom: 2 }, 'the range of the new zoom counts');
  });
  test('horizontal: readouts', () => {
    eq(H.formatPosition(0), '0 ns'); eq(H.formatPosition(12400), '+12.4 us'); eq(H.formatPosition(-1250000), '-1.25 ms'); eq(H.formatPosition(40), '+40 ns'); eq(H.formatPosition(123456), '+123 us'); eq(H.formatPosition(2e9), '+2.00 s');
    eq(H.formatHoldoff(50), '500 ns'); eq(H.formatHoldoff(100), '1 us'); eq(H.formatHoldoff(250000), '2.5 ms'); eq(H.formatHoldoff(1e9), '10 s'); eq(H.formatHoldoff(10), '100 ns');
    const d = H.describe({ position: 200, zoom: 1 }, 400, 70); eq([d.span, d.start, d.positionNs, d.delayNs, d.divisions, d.holdoffNs], [1600, 2022 - 800 - 200, 80000, -80000, 1, 700]);
  });
  test('horizontal: the hold-off series is 1-2-5 from 100 ns to 10 s, 25 values, with the clamped ends', () => {
    eq(H.HOLDOFF_SERIES.length, 25); eq([H.HOLDOFF_SERIES[0], H.HOLDOFF_SERIES[1], H.HOLDOFF_SERIES[2], H.HOLDOFF_SERIES[3], H.HOLDOFF_SERIES[24]], [10, 20, 50, 100, 1e9]); ok(H.HOLDOFF_SERIES.includes(50), 'the default 500 ns is on it');
    let v = 50; const up = []; for (let i = 0; i < 4; i++) { v = H.holdoffStep(v, 1); up.push(v); } eq(up, [100, 200, 500, 1000]);
    eq(H.holdoffStep(1e9, 1), 1e9); eq(H.holdoffStep(10, -1), 10); eq(H.holdoffStep(70, 1), 100); eq(H.holdoffStep(70, -1), 50); eq(H.holdoffStep(1e9, -1), 5e8);
  });

  // ---------- protocol ----------
  test('protocol horizontal: CURSOR passes only the horizontal ops 5, 6 (4 bytes) and 7; every other op of the cursor command is not sent from the app', () => {
    for (const p of [[5], [7], [6, ...i16(100), 0xff], [6, ...i16(0x7fff), 2]]) assertAllowed(HEAD_DEBUG, CMD.CURSOR, b(...p));
    for (const p of [[0], [1], [2], [3], [4], [8], [], [6], [6, 1, 2], [6, 1, 2, 3, 4]]) throws(() => assertAllowed(HEAD_DEBUG, CMD.CURSOR, b(...p)), /refused/, JSON.stringify(p));
  });
  test('protocol horizontal: CONFIG with a hold-off is 41 bytes (the tail kept), the hold-off at offset 37; without one it stays 19 bytes', () => {
    eq(buildConfig({ tb: 14 }).length, 19); const p = buildConfig({ tb: 14, holdoff: 1000 });
    eq(p.length, CONFIG_LENGTH_HOLDOFF); eq(new DataView(p.buffer).getUint32(37, true), 1000); eq(Array.from(p.subarray(19, 37)), new Array(18).fill(0xff)); eq(p[0], 14);
    eq(configRefusal(p), null); eq(configRefusal(buildConfig({ holdoff: 9 })), 'CONFIG: hold-off outside 100 ns .. 10 s'); ok(/hold-off/.test(configRefusal(buildConfig({ holdoff: 1e9 + 1 }))));
    eq(configRefusal(buildConfig({ holdoff: 1e9 })), null); eq(configRefusal(buildConfig({ holdoff: 10 })), null); ok(/must be 19 bytes/.test(configRefusal(new Uint8Array(25))));
    ok(/holdoff=10000ns/.test(describeConfig(p)));
  });
  test('protocol horizontal: log texts', () => {
    eq(describeCursor(b(5)), 'HORIZONTAL read'); eq(describeCursor(b(7)), 'HORIZONTAL position 0'); eq(describeCursor(b(6, ...i16(-20), 2)), 'HORIZONTAL set position -20 samples, zoom x4'); eq(describeCursor(b(6, ...i16(0x7fff), 1)), 'HORIZONTAL set zoom x2');
  });

  // ---------- the simulated scope ----------
  test('sim horizontal: STATUS carries the block at 301 (318 bytes); the CURSOR ops 5, 6, 7 answer like the firmware', async () => {
    const { scope, sim } = await setup();
    const st = await scope.status(); eq(st.length, 318); eq(st.horizontal, { position: 0, zoom: 0, span: 3200, start: 422, holdoff: 50 });
    const r = await scope.horizontal(); eq([r.ok, r.position, r.zoom, r.span, r.start, r.min, r.max, r.holdoff], [true, 0, 0, 3200, 422, -442, 422, 50]); ok(r.periodNs > 0); eq(r.positionNs, 0);
    const s = await scope.horizontalSet({ position: 200 }); eq([s.position, s.start, s.positionNs], [200, 222, 200 * r.periodNs]); eq(sim.hz.position, 200);
    const z = await scope.horizontalSet({ zoom: 2 }); eq([z.zoom, z.span, z.position, z.start, z.min, z.max], [2, 800, 200, 2022 - 400 - 200, 2022 - 400 - 3264, 2022 - 400]);
    const far = await scope.horizontalSet({ position: 1500 }); eq([far.position, far.start], [1500, 122]);
    const back = await scope.horizontalSet({ zoom: 0 }); eq(back.position, 422);
    eq((await scope.horizontalReset()).position, 0); eq((await scope.status()).horizontal.position, 0);
  });
  test('sim horizontal: a value out of range is refused (result 1) and nothing changes; short and unknown requests too', async () => {
    const { scope, sim } = await setup();
    await scope.horizontalSet({ position: 100 });
    for (const bad of [{ position: 423 }, { position: -443 }, { zoom: 6 }, { zoom: 9 }]) { const r = await scope.horizontalSet(bad); eq([r.ok, r.result], [false, 1], JSON.stringify(bad)); }
    eq(sim.hz, { position: 100, zoom: 0 });
    eq(sim.horizontal(b(6, 1, 2)), b(1)); eq(sim.horizontal(b(8)), b(3));
  });
  test('sim horizontal: the position is kept in time when the time base changes; the hold-off survives it', async () => {
    const { scope, sim } = await setup({ timebase: 14 });
    await scope.horizontalSet({ position: 200 }); eq(await scope.config({ holdoff: 7000 }), 0);
    eq(await scope.config({ tb: 17 }), 0); eq(sim.hz.position, 20); eq((await scope.horizontal()).positionNs, 200 * 400 * 1 * 1);
    eq(await scope.config({ tb: 14 }), 0); eq(sim.hz.position, 200); eq(sim.cfg.hold, 7000);
  });
  test('sim horizontal: the hold-off in CONFIG: range 10 .. 1e9 clocks, out of range refused, nothing else changes', async () => {
    const { scope, sim } = await setup();
    eq(await scope.config({ holdoff: 1000 }), 0); eq(sim.cfg.hold, 1000); eq((await scope.status()).horizontal.holdoff, 1000);
    eq(await scope.config({ holdoff: 9 }), 1); eq(await scope.config({ holdoff: 1e9 + 1 }), 1); eq(sim.cfg.hold, 1000);
    eq(await scope.config({ holdoff: 10 }), 0); eq(await scope.config({ holdoff: 1e9 }), 0); eq(sim.cfg.hold, 1e9); eq(await scope.config({ tb: 15 }), 0); eq(sim.cfg.hold, 1e9, 'a CONFIG without a hold-off keeps it');
  });
  test('sim horizontal: the knob keys HZ-PSUB / HZ-PADD / HZ-PZERO move and reset the window like the firmware without a stored record', async () => {
    const { scope, sim } = await setup(), K = FP.KEYS.indexOf.bind(FP.KEYS);
    for (let i = 0; i < 3; i++) await scope.uiKey(K('HZ-PADD'));
    eq(sim.hz.position, 15); await scope.uiKey(K('HZ-PSUB')); eq(sim.hz.position, 10);
    for (let i = 0; i < 100; i++) await scope.uiKey(K('HZ-PSUB')); eq(sim.hz.position, -442, 'stops at the end of the record');
    await scope.uiKey(K('HZ-PZERO')); eq(sim.hz.position, 0);
    await scope.uiKey(24); eq(sim.front.menuPage, 18, 'the other keys are the front end\'s'); await scope.uiKey(24);
  });

  // ---------- the hub ----------
  test('hub horizontal: the state comes from STATUS and every change is announced with the state before', async () => {
    const { hub, scope } = await setup(), seen = [];
    eq([hub.hstate.position, hub.hstate.zoom, hub.hstate.start, hub.hstate.holdoff], [0, 0, 422, 50]);
    hub.on('horizontal', (e) => seen.push([e.prev && e.prev.position, e.state && e.state.position, e.state && e.state.zoom]));
    await scope.horizontalSet({ position: -100 }); await fresh(hub);
    eq(seen, [[0, -100, 0]], 'a change made behind the hub (the panel of the scope) is seen at the next STATUS');
    await fresh(hub); eq(seen.length, 1, 'no change, no event');
    const st = await hub.horizontalSet({ zoom: 3 }); eq([st.zoom, st.span, st.position], [3, 400, -100]); eq(seen.at(-1), [-100, -100, 3]);
  });
  test('hub horizontal: set, step (one code = one pixel of the window), reset and the limits', async () => {
    const { hub, sim } = await setup();
    await hub.horizontalStep(1); eq(sim.hz.position, 5); await hub.horizontalStep(1, 4); eq(sim.hz.position, 25, 'four codes = one detent = 20 samples'); await hub.horizontalStep(-1, 7); eq(sim.hz.position, -10);
    await hub.horizontalStep(1, 1000); eq(sim.hz.position, 422); await hub.horizontalStep(-1, 1000); eq(sim.hz.position, -442);
    await hub.horizontalSet({ zoom: 4 }); await hub.horizontalStep(1); eq(sim.hz.position, -441, 'a code is one sample at x16');
    await hub.horizontalReset(); eq(sim.hz.position, 0); eq(sim.hz.zoom, 4, 'the press leaves the zoom');
    const e = await code(() => hub.horizontalSet({ position: 5000 })); ok(e && /outside/.test(e.message)); eq(sim.hz.position, 0);
    const e2 = await code(() => hub.horizontalSet({ zoom: 7 })); ok(e2 && /zoom must be/.test(e2.message));
  });
  test('hub horizontal: nothing is sent without "Enable control", nor without a connection or a firmware that reports it', async () => {
    const { hub, dev, sim } = await setup(), n0 = dev.log.length;
    hub.setControlEnabled(false);
    for (const f of [() => hub.horizontalSet({ position: 10 }), () => hub.horizontalStep(1), () => hub.horizontalReset(), () => hub.holdoffSet(100), () => hub.holdoffStep(1)]) { const e = await code(f); ok(e && /not enabled/.test(e.message), String(e && e.message)); }
    eq(dev.log.slice(n0).filter((c) => c === 0x77 || c === 0x70).length, 0); eq(sim.hz.position, 0);
    const bare = new Hub(); const e = await code(() => bare.horizontalSet({ position: 1 })); ok(e && /not connected/.test(e.message));
    hub.setControlEnabled(true); hub.hstate = null; const e2 = await code(() => hub.horizontalSet({ position: 1 })); ok(e2 && /old firmware/.test(e2.message));
  });
  test('hub horizontal: the hold-off through CONFIG (set, 1-2-5 steps, limits)', async () => {
    const { hub, sim } = await setup();
    await hub.holdoffSet(2000); eq(sim.cfg.hold, 2000); await fresh(hub); eq(hub.hstate.holdoff, 2000);
    await hub.holdoffStep(1); eq(sim.cfg.hold, 5000); await hub.holdoffStep(-1); await hub.holdoffStep(-1); eq(sim.cfg.hold, 1000);
    for (let i = 0; i < 40; i++) await hub.holdoffStep(1); eq(sim.cfg.hold, 1e9);
    for (let i = 0; i < 40; i++) await hub.holdoffStep(-1); eq(sim.cfg.hold, 10);
    for (const bad of [9, 1e9 + 1, 1.5, -5]) { const e = await code(() => hub.holdoffSet(bad)); ok(e && /hold-off must be/.test(e.message), String(bad)); }
    eq(sim.cfg.hold, 10);
  });
  test('hub horizontal: the link log shows the new commands as writes (set and reset), the read as a read', async () => {
    const { hub } = await setup();
    await hub.horizontalSet({ position: 40 }); await hub.horizontalReset(); await hub.holdoffSet(300);
    const w = hub.log.filter((l) => l.cmd === CMD.CURSOR); ok(w.length >= 2); ok(w.every((l) => l.write)); ok(w.some((l) => /HORIZONTAL set position 40/.test(l.text))); ok(w.some((l) => /position 0/.test(l.text)));
    ok(hub.log.some((l) => l.cmd === CMD.CONFIG && /holdoff=3000ns/.test(l.text)));
  });

  // ---------- the pieces of the page ----------
  test('horizontal: the Horizontal widget is registered, and the panel notes say what the knob does now', () => {
    ok(REGISTRY.horizontal && REGISTRY.horizontal.label === 'Horizontal' && typeof REGISTRY.horizontal.create === 'function');
    for (const n of ['HZ-PSUB', 'HZ-PADD']) ok(/window|moves/i.test(FP.PANEL_KEY[n].note) && /records/.test(FP.PANEL_KEY[n].note), n);
    ok(/position 0/.test(FP.PANEL_KEY['HZ-PZERO'].note));
    eq(FP.PANEL_KEY['HZ-PZERO'].via, 'key');
  });
  test('horizontal: decodeHorizontal reads the 28 bytes of the reply, a refusal as { ok: false, result }', () => {
    const p = new Uint8Array(28), v = new DataView(p.buffer);
    v.setInt16(1, -120, true); p[3] = 3; v.setUint16(4, 400, true); v.setUint16(6, 2000, true); v.setInt16(8, -1000, true); v.setInt16(10, 900, true); v.setUint32(12, 400, true); v.setBigInt64(16, -48000n, true); v.setUint32(24, 70, true);
    eq(decodeHorizontal(p), { ok: true, position: -120, zoom: 3, span: 400, start: 2000, min: -1000, max: 900, periodNs: 400, positionNs: -48000, holdoff: 70 });
    eq(decodeHorizontal(b(1)), { ok: false, result: 1 }); eq(decodeHorizontal(new Uint8Array(0)), { ok: false, result: -1 }); eq(decodeHorizontal(b(0, 1, 2)).ok, false);
    ok(decodeStatus(new Uint8Array(301)).horizontal === undefined, 'an older scope has no block');
  });
}
