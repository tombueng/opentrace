// Tests of the vertical stage: the AFE writer and the channel keys are a thin pass-through (js/protocol.js), only the AFE cold-start ops are
// refused; js/vertical.js against the simulated front end (state, one change per call, stepping, the relay budget the device reports, snapshot and
// restore, auto range), the simulated signal that follows the range, the front panel (every key sends, through whichever road it has), and the error
// class for faults of the page itself.
import { assertAllowed, afeRefusal, CMD, Scope, UI_KEYS } from '../js/protocol.js';
import { HEAD_DEBUG, HEAD_NORMAL } from '../js/frame.js';
import { SimUsbDevice } from '../js/sim.js';
import { SimFront, VDIV_UV as SIM_VDIV, VPOS_LIMIT as SIM_VPOS, PROBE_X as SIM_PROBE_X, GATE_MODES } from '../js/simfront.js';
import { UsbLink } from '../js/usb.js';
import { Hub, describeAfe, describeKey } from '../js/hub.js';
import { Vertical, VerticalError, VDIV_UV, VPOS_LIMIT, PROBE_X, rangeFor, shownVdivValues, relayCost, relayText, buildState, autorangeChoice, despikeCounts, MAX_AUTORANGE_CHANGES } from '../js/vertical.js';
import * as FP from '../js/frontpanel.js';
import { explainUsbError } from '../js/errors.js';
import { LinkError } from '../js/usb.js';

const b = (...a) => Uint8Array.from(a);
const i16 = (v) => [v & 255, (v >> 8) & 255];

export function registerVertical({ test, eq, ok, throws, rejects }) {
  const refused = (cmd, p, re) => throws(() => assertAllowed(HEAD_DEBUG, cmd, Uint8Array.from(p)), re || /refused:/);

  // simulated time: the sleeps of vertical.js advance a clock that the simulated front end reads (no real waiting, the 100 ms rule and the 10 minute window still work)
  async function vSetup({ gate = 'open', enabled = true, source = 'sine' } = {}) {
    const T = { t: 1000 }, state = { enabled };
    const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1, gate, now: () => T.t, source });
    const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 400 }); await link.open();
    const scope = new Scope(link);
    const v = new Vertical({ scope, canWrite: () => state.enabled, sleep: async (ms) => { T.t += ms; }, clock: () => T.t });
    return { T, dev, link, scope, v, front: dev.scope.front, sim: dev.scope, state };
  }
  const rec = async (scope) => { const r = await scope.acquire(); ok(r.ok); return r; };
  const pp = (c) => { let lo = 127, hi = -128; for (const x of c) { if (x < lo) lo = x; if (x > hi) hi = x; } return hi - lo; };
  const mean = (c) => c.reduce((a, x) => a + x, 0) / c.length;
  const fresh = async (hub) => { while (hub.busy) await hub.busy; await hub.cycle(); };
  const code = async (fn) => { try { await fn(); } catch (e) { return e; } return null; };

  // ---------- thin pass-through, except the two refused cases ----------
  test('guard vertical: AFE passes every op through to the device, with or without a sensible payload', () => {
    for (const p of [[0], [5, 0, 0, 0], [5, 1, 10, 1], [5, 0, 5, 0], [6, 0, 0], [6, 1, 2], [7, 0, 0], [7, 1, 1], [8, 0, ...i16(0)], [8, 1, ...i16(100)], [8, 0, ...i16(-100)],
      [5], [5, 0, 5], [5, 2, 5, 0], [5, 0, 11, 0], [6, 0, 3], [7, 2, 0], [8, 0, ...i16(101)], [8, 2, ...i16(0)]]) {
      eq(afeRefusal(Uint8Array.from(p)), null, JSON.stringify(p)); assertAllowed(HEAD_DEBUG, CMD.AFE, Uint8Array.from(p));
    }
  });
  test('guard vertical: the gate steps (1..4) and the cold-start ops (9, 10, 11) stay refused, by deliberate open choice, not a form check', () => {
    for (const op of [1, 2, 3, 4, 9, 10, 11]) for (const p of [[op], [op, 0], [op, 0, 0], [op, 0, 0, 0], [op, 0, 0, 0, 0, 0]]) { ok(/gate steps|cold start/.test(afeRefusal(Uint8Array.from(p))), JSON.stringify(p)); refused(CMD.AFE, p, /cold start/); }
    for (const op of [12, 16, 100, 255]) assertAllowed(HEAD_DEBUG, CMD.AFE, b(op, 0, 0, 0));    // an unknown op: the firmware answers 0xff and does nothing, nothing to refuse here either
    refused(CMD.AFE, [], /empty payload/);
  });
  test('guard vertical: UI_KEY sends any key, only the frame shape (2 bytes) is checked here', () => {
    for (const k of [0, 2, 3, 4, 17, 24, 30, 48, 599]) assertAllowed(HEAD_DEBUG, CMD.UI_KEY, b(k & 255, k >> 8));
    for (const name of FP.KEYS) { const i = FP.KEYS.indexOf(name); assertAllowed(HEAD_DEBUG, CMD.UI_KEY, b(i, 0)); }
    for (const p of [[], [24], [24, 0, 0]]) refused(CMD.UI_KEY, p, /UI_KEY needs exactly 2 bytes/);
  });
  test('guard vertical: normal head still refuses debug commands; READ_REGS, CONFIG and HISTORY are sent unchanged; SHELL keeps its list', () => {
    throws(() => assertAllowed(HEAD_NORMAL, CMD.AFE, b(5, 0, 5, 0)), /only debug-head/);
    throws(() => assertAllowed(HEAD_NORMAL, CMD.UI_KEY, b(24, 0)), /only debug-head/);
    refused(0x60, [0x41, 1]);                                           // REGS write (0x60): this app has no code path for it at all
    assertAllowed(HEAD_DEBUG, 0x61, b(0x0e, 1)); assertAllowed(HEAD_DEBUG, 0x61, b(0x00, 1));   // READ_REGS: every register, including the key register and the FIFO (read only)
    assertAllowed(HEAD_DEBUG, CMD.HISTORY, b(1, 1, 0));                 // HISTORY: every op, including goto
    refused(CMD.SHELL, Array.from(new TextEncoder().encode('reboot')));
    refused(0x73, [0]); refused(0x7a, [0]);
    assertAllowed(HEAD_DEBUG, CMD.CONFIG, new Array(25).fill(0xff));    // CONFIG: no length check at the link, the device validates it
  });
  test('guard vertical: Scope.uiKey is a thin pass-through now; vertical.js still manages the channel-page sequence itself', async () => {
    const { scope, dev } = await vSetup();
    eq(await scope.uiKey(UI_KEYS.FN_INVERT), 0, 'sent even with no channel page open; the simulator does nothing with it in that state');
    eq(dev.log.filter((c) => c === 0x72).length, 1); eq(dev.scope.front.inv[0], 0, 'no page was open, so the firmware (and the simulator) did not act on it');
    eq(await scope.uiKey(UI_KEYS.CH1_MENU), 0); eq((await scope.status()).menu_page, 18);
    eq(await scope.uiKey(UI_KEYS.FN_INVERT), 0); eq(dev.scope.front.inv[0], 1);
    eq(await scope.uiKey(UI_KEYS.CH1_MENU), 0); eq((await scope.status()).menu_page, -1);
  });

  // ---------- the simulated front end follows the rules of the firmware ----------
  test('simfront: tables equal the library (ranges, position limits, probes) and the gate modes', () => {
    eq(SIM_VDIV, VDIV_UV); eq(SIM_VPOS, VPOS_LIMIT); eq(SIM_PROBE_X, PROBE_X); eq(GATE_MODES, ['open', 'closed', 'locked']);
    eq(shownVdivValues(10), [0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50]); eq(shownVdivValues(1)[0], 0.002); eq(shownVdivValues(1)[10], 5);
  });
  test('simfront: writes in the closed and locked gate modes are refused with the reason codes of the firmware', () => {
    const f = new SimFront({ mode: 'closed', now: () => 0 });
    eq(f.afe(b(5, 0, 6, 0))[0], 2); eq(f.afe(b(6, 0, 1))[0], 2); eq(f.afe(b(7, 0, 1))[0], 2); eq(f.afe(b(8, 0, 5, 0))[0], 2); eq(f.writes, 0);
    eq(f.afe(b(4, 5, 5))[0], 0xff, 'op 4 does not exist any more'); f.setMode('open'); eq(f.afe(b(5, 0, 6, 0))[0], 0);
    f.setMode('locked'); eq(f.afe(b(5, 0, 7, 0))[0], 4);
  });

  // ---------- state ----------
  test('state: both channels, range, probe, coupling, position, relay quota and gate from STATUS and AFE op 0', async () => {
    const { v } = await vSetup();
    const s = await v.state(), c = s.channels[0];
    eq(c.rangeIndex, 5); eq(c.inputVdiv, 0.1); eq(c.probe, 10); eq(c.vdiv, 1); eq(c.coupling, 'dc'); eq(c.bwLimit, false); eq(c.positionCounts, 0); eq(c.enabled, true); eq(c.invert, false);
    eq(s.relay, { used: 0, limit: 40, remaining: 40, windowS: 600, waitS: 0 }); eq(s.gate.writable, true); eq(s.gate.live, true); eq(s.menuPage, -1);
    eq(s.channels.map((x) => x.channel), [1, 2]);
  });
  test('state: reading changes nothing (no write command goes out)', async () => {
    const { v, dev, front } = await vSetup();
    const n = dev.log.length; await v.state(); await v.state();
    eq(dev.log.slice(n).filter((c) => c !== 0x71 && c !== 0x7c), []); eq(front.writes, 0); eq(front.log, []);
  });
  test('state: the gate is reported with its reason for every mode', async () => {
    for (const [mode, kind, re] of [['closed', 'gate_closed', /only on a scope started with -K/], ['locked', 'channel_locked', /Restart otd/], ['open', null, null]]) {
      const { v } = await vSetup({ gate: mode }), s = await v.state();
      eq(s.gate.kind, kind, mode); eq(s.gate.writable, kind === null, mode); if (re) ok(re.test(s.gate.reason), `${mode}: ${s.gate.reason}`);
    }
    const { v } = await vSetup({ gate: 'closed' }); ok(/-K/.test((await v.state()).gate.reason), 'says that the stage is controlled only in the -K boot');
  });
  test('state: a STATUS without the vertical block is "unavailable" (old firmware)', () => {
    const e = (() => { try { buildState({ length: 112 }, null); } catch (x) { return x; } return null; })();
    ok(e instanceof VerticalError && e.kind === 'unavailable' && /too old/.test(e.message));
  });

  // ---------- one change per call ----------
  test('set: V/div walks one range per firmware call, the divider relay counts once, the state is read back', async () => {
    const { v, front } = await vSetup();
    const r = await v.set(1, { vdiv: 10 });                                                       // 100 mV -> 1 V at the input: ranges 6, 7, 8
    eq(front.log.filter((x) => x[0] === 'vb').map((x) => x[2]), [6, 7, 8], 'one range per call'); eq(r.state.channels[0].vdiv, 10); eq(r.state.channels[0].rangeIndex, 8);
    eq(r.change.relayChanges, 1); eq(r.state.relay.used, 1); eq(r.change.firmwareCalls, 3); eq(r.change.changed, true);
    const back = await v.set(1, { vdiv: 1 }); eq(front.log.filter((x) => x[0] === 'vb').map((x) => x[2]), [6, 7, 8, 7, 6, 5]); eq(back.state.relay.used, 2);
    const same = await v.set(1, { vdiv: 1 }); eq(same.change.changed, false);
  });
  test('set: exactly one setting per call, values are checked before anything is sent', async () => {
    const { v, front, dev } = await vSetup();
    const n = dev.log.length;
    for (const [ch, chg, re] of [[1, { vdiv: 1, coupling: 'ac' }, /Exactly one/], [1, {}, /Exactly one/], [3, { vdiv: 1 }, /Channel must be 1 or 2/], [1, { vdiv: 3 }, /not a range/], [1, { vdiv: 'x' }, /number/],
      [1, { coupling: 'xx' }, /Coupling must be/], [1, { bwLimit: 1 }, /true or false/], [1, { position: 4.5 }, /outside/], [1, { positionCounts: -101 }, /outside/], [1, { probe: 5 }, /Probe must be/], [1, { foo: 1 }, /Unknown setting/]]) {
      const e = await code(() => v.set(ch, chg)); ok(e instanceof VerticalError && e.kind === 'value_not_allowed' && re.test(e.message), `${JSON.stringify(chg)}: ${e && e.message}`);
    }
    eq(front.writes, 0); eq(front.log, []); eq(dev.log.slice(n).filter((c) => c === 0x72 || c === 0x70), []);
    const e = await code(() => v.set(1, { vdiv: 3 })); ok(/0\.02, 0\.05, 0\.1/.test(e.hint), 'the hint lists the 1-2-5 ladder');
    eq(rangeFor(0.5, 10), 4); eq(rangeFor(0.002, 1), 0); eq(rangeFor(50, 10), 10);
  });
  test('set: the three most sensitive ranges need the permission', async () => {
    const { v, front } = await vSetup();
    const e = await code(() => v.set(1, { vdiv: 0.1 })); ok(e && e.kind === 'sensitive_range' && /sensitive/.test(e.message)); eq(front.vb[0], 5, 'nothing written');
    const r = await v.set(1, { vdiv: 0.1 }, { allowSensitive: true }); eq(r.state.channels[0].rangeIndex, 2); eq(r.state.channels[0].vdiv, 0.1);
    const r2 = await v.set(1, { vdiv: 0.2 }, { allowSensitive: false }); eq(r2.state.channels[0].rangeIndex, 3, 'the way back needs no permission');
  });
  test('set: coupling goes through AC (DC to GND costs two relay changes), bandwidth limit costs one, position none', async () => {
    const { v, front } = await vSetup();
    let r = await v.set(1, { coupling: 'gnd' }); eq(r.state.channels[0].coupling, 'gnd'); eq(r.change.relayChanges, 2); eq(front.log.filter((x) => x[0] === 'couple').map((x) => x[2]), [1, 2]);
    r = await v.set(1, { coupling: 'dc' }); eq(r.change.relayChanges, 2); eq(r.state.relay.used, 4);
    r = await v.set(2, { bwLimit: true }); eq(r.change.relayChanges, 1); eq(r.state.channels[1].bwLimit, true); eq(r.state.channels[0].bwLimit, false);
    r = await v.set(1, { position: 1.5 }); eq(r.state.channels[0].positionCounts, 38, 'counts are rounded'); eq(r.change.relayChanges, 0); eq(r.state.relay.used, 5);
    r = await v.set(1, { positionCounts: -100 }); eq(r.state.channels[0].positionDiv, -4);
    eq([relayCost('coupling', 'dc', 'ac'), relayCost('coupling', 'gnd', 'dc'), relayCost('range', 6, 7), relayCost('range', 7, 9), relayCost('bwLimit', false, true), relayCost('position', 0, 5)], [1, 2, 1, 0, 1, 0]);
  });
  test('set: channel on / off, probe and invert go through the keys of the channel page, which is closed again', async () => {
    const { v, front, dev } = await vSetup();
    let r = await v.set(2, { invert: true }); eq(r.state.channels[1].invert, true); eq(front.menuPage, -1); eq(r.change.relayChanges, 0);
    r = await v.set(1, { enabled: false }); eq(r.state.channels[0].enabled, false); eq(front.menuPage, -1);
    r = await v.set(1, { probe: 1 }); eq(r.state.channels[0].probe, 1); eq(r.state.channels[0].vdiv, 0.1, 'volts follow the probe factor'); eq(front.probe[0], 0);
    r = await v.set(1, { probe: 100 }); eq(r.state.channels[0].vdiv, 10); eq(front.probe[0], 2);
    const keys = dev.log.filter((c) => c === 0x72).length; ok(keys >= 8, `keys were pressed (${keys})`); eq(front.writes, 0, 'no analog write for software settings');
  });
  test('set: a menu open on the scope refuses the software settings and presses nothing', async () => {
    const { v, front, dev } = await vSetup();
    front.menuPage = 14; const n = dev.log.length;
    const e = await code(() => v.set(1, { invert: true })); ok(e && e.kind === 'menu_busy' && /menu is open/.test(e.message)); eq(dev.log.slice(n).filter((c) => c === 0x72), []);
    const r = await v.set(1, { vdiv: 2 }); eq(r.state.channels[0].vdiv, 2, 'analog settings do not use the menu');
  });
  test('set: control not enabled refuses everything and sends nothing', async () => {
    const { v, front, state, dev } = await vSetup({ enabled: false });
    for (const chg of [{ vdiv: 2 }, { invert: true }, { coupling: 'ac' }, { position: 1 }]) { const e = await code(() => v.set(1, chg)); ok(e && e.kind === 'control_disabled' && /Enable control/.test(e.message), JSON.stringify(chg)); }
    eq(front.writes, 0); eq(dev.log.filter((c) => c === 0x72), []); eq((await v.state()).channels[0].rangeIndex, 5, 'reading is still possible');
    state.enabled = true; ok((await v.set(1, { vdiv: 2 })).change.changed);
  });
  test('set: a closed or locked gate refuses the analog writes with the reason and writes nothing; software settings still work', async () => {
    for (const [mode, kind] of [['closed', 'gate_closed'], ['locked', 'channel_locked']]) {
      const { v, front, dev } = await vSetup({ gate: mode }), n = dev.log.length;
      for (const chg of [{ vdiv: 2 }, { coupling: 'ac' }, { bwLimit: true }, { position: 1 }]) { const e = await code(() => v.set(1, chg)); ok(e && e.kind === kind, `${mode} ${JSON.stringify(chg)}: ${e && e.kind}`); ok(e.state && e.state.gate.kind === kind); }
      eq(front.writes, 0, mode); eq(dev.log.slice(n).filter((c) => c === 0x72), []);
      const r = await v.set(1, { invert: true }); eq(r.state.channels[0].invert, true, `${mode}: software settings need no gate`);
      eq(front.mode, mode, 'the gate mode is unchanged: this code cannot open it');
    }
  });

  // ---------- relay budget: the device counts it and refuses a write, there is no client-side pre-check ----------
  test('relay: once the window is exhausted, the device refuses the next relay bit; this can leave a multi-step change half done', async () => {
    const { v, front, T } = await vSetup();
    front.fillRelays(39);                                            // 1 of 40 left in the window
    const e = await code(() => v.set(1, { coupling: 'gnd' }));       // DC -> AC -> GND needs 2 relay bits
    ok(e && e.kind === 'relay_limit' && /Relay limit reached/.test(e.message), e && e.message);
    eq(front.couple[0], 1, 'DC -> AC used the one relay change that was left; AC -> GND is the one the device refused');
    eq(front.log.filter((x) => x[0] === 'couple').map((x) => x[2]), [1]);
    eq((await v.state()).relay.remaining, 0);
    const e2 = await code(() => v.set(1, { vdiv: 10 }));              // crossing the divider from range 5 needs a relay bit too
    ok(e2 && e2.kind === 'relay_limit', e2 && e2.message); eq(front.vb[0], 6, 'the step that did not need the divider went through first');
    const r = await v.set(1, { vdiv: 0.5 }); eq(r.state.channels[0].rangeIndex, 4, 'a range change without the divider costs nothing and still works');
    T.t += 601000; eq((await v.state()).relay.remaining, 40, 'the window slides');
    const r2 = await v.set(1, { coupling: 'dc' }); eq(r2.state.channels[0].coupling, 'dc', 'back to DC once the window gives the budget back');
  });
  test('relay: text and colour of the quota ("34 of 40 changes left (10 min)")', () => {
    eq(relayText({ remaining: 34, limit: 40, waitS: 0 }), { text: '34 of 40 changes left (10 min)', level: 'ok' });
    eq(relayText({ remaining: 10, limit: 40, waitS: 0 }).level, 'warn'); eq(relayText({ remaining: 0, limit: 40, waitS: 95 }), { text: '0 of 40 changes left (10 min), next in 95 s', level: 'bad' });
  });

  // ---------- snapshot and restore (no session limit) ----------
  test('snapshot: changes can be made one after another without limit; restore goes back to it', async () => {
    const { v } = await vSetup();
    const snap = await v.snapshot();
    await v.set(1, { position: 1 }); await v.set(1, { position: 2 }); await v.set(1, { position: 3 });
    for (let i = 0; i < 25; i++) await v.set(1, { positionCounts: i + 1 });
    const r = await v.restore(snap); eq(r.changed, true); eq(r.state.channels[0].positionCounts, 0);
  });
  test('restore: back to the start state in a safe order, also software settings', async () => {
    const { v, front } = await vSetup();
    const snap = await v.snapshot();
    await v.set(1, { vdiv: 10 }); await v.set(1, { coupling: 'ac' }); await v.set(2, { bwLimit: true }); await v.set(1, { position: 2 }); await v.set(2, { invert: true }); await v.set(2, { probe: 100 });
    const r = await v.restore(snap);
    ok(r.changed); eq(r.restored.length, 6, 'every changed setting once'); const s = await v.state();
    for (const k of [0, 1]) { const c = s.channels[k], w = snap.channels[k]; eq([c.rangeIndex, c.coupling, c.bwLimit, c.positionCounts, c.invert, c.enabled, c.probe], [w.rangeIndex, w.coupling, w.bwLimit, w.positionCounts, w.invert, w.enabled, w.probe], `CH${k + 1}`); }
    eq(r.restored.map((c) => c.param).slice(0, 2), ['probe', 'invert'], 'software settings first');
    eq((await v.restore(snap)).changed, false, 'nothing to do the second time');
    ok(/not a snapshot/.test((await code(() => v.restore({ nope: 1 }))).message));
  });
  test('restore: a setting that needs more relay budget than remains is refused once it gets there; the settings before it in the plan still went through', async () => {
    const { v, front } = await vSetup();
    const snap = await v.snapshot();
    await v.set(1, { vdiv: 10 }); await v.set(1, { coupling: 'gnd' });                            // range 5 -> 8 (1 relay), coupling dc -> gnd (2 relays): 3 used so far
    front.fillRelays(39);                                                                          // 1 of 40 left: the range change back (crossing the divider) still fits, the coupling change does not
    const log0 = front.log.length;
    const e = await code(() => v.restore(snap));
    ok(e && e.kind === 'relay_limit', e && e.message);
    eq(front.vb[0], 5, 'the range change that still fit within the budget went through');
    eq(front.couple[0], 2, 'the coupling change that needed the exhausted budget was refused before it changed anything (GND is unchanged)');
    ok(front.log.length > log0, 'restore is not all-or-nothing any more: the setting that fit was written before the one that did not was refused');
  });

  // ---------- the signal follows the range ----------
  test('sim: amplitude follows the range (counts), clips when the range is too small, volts follow range and probe', async () => {
    const { v, scope, sim } = await vSetup();
    const a = await rec(scope), st0 = await scope.status();
    ok(Math.abs(pp(a.ch1) - 100) <= 6, `4 Vpp at 1 V/div = 100 counts, got ${pp(a.ch1)}`); eq(st0.vert[0].uv_per_count, 40000);
    await v.set(1, { vdiv: 2 }); const b2 = await rec(scope); ok(Math.abs(pp(b2.ch1) - 50) <= 6, `half the counts at 2 V/div, got ${pp(b2.ch1)}`);
    await v.set(1, { vdiv: 0.5 }); const c = await rec(scope); ok(Math.abs(pp(c.ch1) - 200) <= 8, `at 0.5 V/div the signal is 200 counts, got ${pp(c.ch1)}`); ok(Math.max(...c.ch1) < 127 && Math.min(...c.ch1) > -128, 'still inside the ADC range');
    await v.set(1, { vdiv: 0.2 }, { allowSensitive: true }); const d = await rec(scope); eq(Math.max(...d.ch1), 127); eq(Math.min(...d.ch1), -128);
    const st = await scope.status(); eq(st.vert[0].uv_per_count, 8000, '0.2 V/div = 8 mV per count');
    await v.set(1, { vdiv: 1 }); await v.set(1, { probe: 1 }); const st2 = await scope.status(); eq(st2.vert[0].uv_per_count, 4000, 'probe 1x: the same counts read ten times less volts');
    ok(Math.abs(pp((await rec(scope)).ch1) - 100) <= 6, 'the signal itself does not change with the probe setting'); ok(sim.front.probe[0] === 0);
  });
  test('sim: coupling, invert, position and bandwidth limit act on the samples', async () => {
    const { v, scope } = await vSetup({ source: 'square' });
    await v.set(1, { vdiv: 1 }); const dc = mean((await rec(scope)).ch1); ok(dc > 25 && dc < 45, `DC mean of a 0 .. 3.3 V square at 40 % duty is about 33 counts, got ${dc}`);
    await v.set(1, { coupling: 'ac' }); ok(Math.abs(mean((await rec(scope)).ch1)) < 2, 'AC takes the mean out');
    await v.set(1, { coupling: 'gnd' }); const g = (await rec(scope)).ch1; ok(pp(g) <= 8 && Math.abs(mean(g)) < 2, 'GND shows zero (and the noise)');
    await v.set(1, { coupling: 'dc' }); await v.set(1, { invert: true }); ok(mean((await rec(scope)).ch1) < -25, 'invert turns it over');
    await v.set(1, { invert: false }); await v.set(1, { position: 2 }); const sh = mean((await rec(scope)).ch1); ok(sh > dc + 40, `position +2 div shifts by 50 counts (${sh} vs ${dc})`);
    const e = await code(() => v.set(1, { position: 4 })); eq(e, null, 'the grid limit is 100 counts, 4 div is allowed at this range');
  });
  test('sim: the 20 MHz limit is a one-pole low pass; the status carries bandwidth, probe and menu page', async () => {
    const { v, scope, front } = await vSetup();
    const step = new Float64Array(200).fill(0).map((_, i) => (i < 100 ? 0 : 1));
    const full = front.transform(0, step, 10, 10); await v.set(1, { bwLimit: true }); const lim = front.transform(0, step, 10, 10);
    ok(lim[100] < full[100] * 0.8 && lim[103] < full[103] && Math.abs(lim[190] - full[190]) < 1e-6 * full[190] + 1e-9, `a step is rounded: ${lim[100]} vs ${full[100]}`);
    eq((await scope.status()).vert[0].bwlimit, 1); eq((await scope.status()).vert[1].bwlimit, 0);
  });

  // ---------- auto range ----------
  const sineOf = (sim, amp) => { sim.src = { ...sim.src, f1: (u) => amp * Math.sin(2 * Math.PI * u / sim.src.period) }; };
  test('autorange: a signal that is too small converges within the 4 changes; the result lists the steps', async () => {
    const { v, sim } = await vSetup(); sineOf(sim, 2.8);                                         // 5.6 Vpp: 140 counts at 1 V/div
    await v.set(1, { vdiv: 10 }); const r = await v.autorange(1);
    eq(r.status, 'converged'); eq(r.rangeIndex, 5); eq(r.vdiv, 1); ok(r.changes >= 1 && r.changes <= MAX_AUTORANGE_CHANGES); ok(r.fillPct >= 60 && r.fillPct <= 80, `fill ${r.fillPct}`);
    eq(r.steps[0].action, 'measure'); ok(r.steps.some((s) => s.action === 'set_range')); ok(r.relayChanges >= 0 && typeof r.relayRemaining === 'number');
  });
  test('autorange: a clipped signal steps up, an overdriven one gives up cleanly, never more than four changes', async () => {
    const { v, sim } = await vSetup(); sineOf(sim, 2.8);
    await v.set(1, { vdiv: 0.2 }, { allowSensitive: true }); const r = await v.autorange(1);
    eq(r.steps[0].clipped, true); eq(r.status, 'converged'); eq(r.rangeIndex, 5); ok(r.changes <= 4);
    const w = await vSetup(); sineOf(w.sim, 2000);                                                // 4 kV: clipped even at 50 V/div
    const o = await w.v.autorange(1); ok(o.status === 'overdriven' || o.status === 'max_changes', o.status); ok(o.changes <= 4); eq(o.state.channels[0].rangeIndex <= 10, true);
    const e = await code(() => w.v.autorange(1, { maxChanges: 5 })); ok(e && e.kind === 'value_not_allowed' && /0 \.\. 4/.test(e.message));
    const x = await vSetup(); sineOf(x.sim, 200); const lim = await x.v.autorange(1, { maxChanges: 1 }); ok(lim.changes <= 1);
  });
  test('autorange: no signal gives up after two steps; the sensitive ranges need the permission', async () => {
    const { v, sim } = await vSetup(); sineOf(sim, 0.001);
    const r = await v.autorange(1); eq(r.status, 'no_signal'); ok(r.changes <= 2); ok(r.state.channels[0].rangeIndex >= 3, 'stays out of the sensitive ranges');
    const w = await vSetup(); sineOf(w.sim, 0.12);                                                 // 0.24 Vpp: 6 counts at 1 V/div, needs 20 mV/div
    const s = await w.v.autorange(1); ok(s.status === 'best_available' || s.status === 'no_signal', s.status); ok(s.rangeIndex >= 3);
    const y = await vSetup(); sineOf(y.sim, 0.12); const t = await y.v.autorange(1, { allowSensitive: true }); ok(t.rangeIndex <= 3, `range ${t.rangeIndex}`); ok(t.fillPct > 30);
  });
  test('autorange: stops cleanly at the relay limit (the state is a valid one) and is refused with a closed gate without a write', async () => {
    const { v, sim, front } = await vSetup(); sineOf(sim, 2000);                                  // needs the divider
    await v.set(1, { vdiv: 0.5 }); front.fillRelays(40);
    const r = await v.autorange(1); eq(r.status, 'relay_limit'); ok(r.steps.some((s) => s.refused && s.kind === 'relay_limit')); ok(r.state.channels[0].rangeIndex < 7);
    const c = await vSetup({ gate: 'closed' }); const q = await c.v.autorange(1);
    eq(q.status, 'refused'); eq(q.changes, 0); eq(c.front.writes, 0); eq(q.steps[0].kind, 'gate_closed');
    const z = await c.v.autorange(1, { maxChanges: 0 }); ok(z.status !== 'refused', 'with maxChanges 0 it only measures');
  });
  test('autorange choice: pure decisions (clip, small signal, fit, offset)', () => {
    const m = (pp, peak, clipped = false, frac = 0) => ({ vppCounts: pp, peakCounts: peak, clipped, clipFraction: frac });
    eq(autorangeChoice(5, m(100, 50), 3, 0.6, 0.8, 0).why.status, 'best_available', '50 % is as good as the 1-2-5 steps get'); eq(autorangeChoice(8, m(14, 7), 3, 0.6, 0.8, 0).next, 5);
    eq(autorangeChoice(5, m(140, 70), 3, 0.6, 0.8, 0).why.status, 'converged'); eq(autorangeChoice(5, m(140, 70), 3, 0.6, 0.8, 0).next, null);
    eq(autorangeChoice(5, m(250, 127, true, 0.2), 3, 0.6, 0.8, 0).next, 7, '20 % clipped: two ranges up'); eq(autorangeChoice(5, m(250, 127, true, 0.01), 3, 0.6, 0.8, 0).next, 6);
    eq(autorangeChoice(10, m(250, 127, true, 0.2), 3, 0.6, 0.8, 0).why.status, 'overdriven');
    eq(autorangeChoice(5, m(4, 2), 3, 0.6, 0.8, 0).next, 3); eq(autorangeChoice(3, m(4, 2), 3, 0.6, 0.8, 0).why.status, 'no_signal'); eq(autorangeChoice(5, m(4, 2), 3, 0.6, 0.8, 2).why.status, 'no_signal');
    eq(autorangeChoice(5, m(100, 126), 3, 0.6, 0.8, 0).next, 6, 'a peak at the ADC limit asks for a larger range although the swing is small');
    eq(Array.from(despikeCounts([0, 0, 50, 0, 0])), [0, 0, 0, 0, 0]); eq(Array.from(despikeCounts([0, 0, 5, 0, 0])), [0, 0, 5, 0, 0], 'small bumps stay'); eq(Array.from(despikeCounts([0, 40, 80])), [0, 40, 80]);
  });

  // ---------- hub: link log, events, front panel ----------
  async function hubSetup(opts = {}) {
    const T = { t: 1000 };
    const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1, now: () => T.t, ...opts }), link = new UsbLink(dev, { gapMs: 0, timeoutMs: 400 }); await link.open();
    const hub = new Hub(); hub.attach(link, { sim: true, simScope: dev.scope, name: 'sim' });
    hub.vertical.sleep = async (ms) => { T.t += ms; }; hub.vertical.clock = () => T.t;
    hub.watchVertical(); await hub.cycle();
    return { T, dev, link, hub, front: dev.scope.front };
  }
  test('hub vertical: every change is in the link log (the writes and a summary), refusals too; the state event follows', async () => {
    const { hub } = await hubSetup(), events = []; hub.on('vertical', (s) => events.push(s));
    ok(hub.vstate && hub.vbase, 'state and start snapshot after the first status');
    await hub.verticalSet(1, { vdiv: 2 }); await hub.verticalSet(2, { coupling: 'ac' }); await hub.verticalSet(1, { invert: true });
    const wr = hub.log.filter((e) => e.write).map((e) => e.text);
    ok(wr.some((t) => /^AFE range CH1 -> 6 \(/.test(t)), wr.join(' | ')); ok(wr.some((t) => /^AFE coupling CH2 -> AC/.test(t))); ok(wr.some((t) => /^UI_KEY CH1 menu key/.test(t))); ok(wr.some((t) => /^UI_KEY FN-3 \(invert\)/.test(t)));
    ok(wr.some((t) => /^VERTICAL CH1 V\/div: 1 V\/div -> 2 V\/div/.test(t)), 'summary line'); ok(wr.some((t) => /^VERTICAL CH2 coupling: DC -> AC \(1 relay change\)/.test(t)));
    ok(events.length >= 3); eq(hub.vstate.channels[0].vdiv, 2);
    hub.setControlEnabled(false); const e = await code(() => hub.verticalSet(1, { vdiv: 1 })); ok(e && e.kind === 'control_disabled');
    ok(hub.log.some((l) => !l.ok && /VERTICAL CH1 vdiv refused/.test(l.text) && /control_disabled/.test(l.error)), 'refusal in the log');
    ok(hub.log.filter((l) => l.polling).every((l) => !l.write));
  });
  test('hub vertical: Restore goes back to the settings of the start, closed gate and relay quota are visible in the state', async () => {
    const { hub, front } = await hubSetup();
    await hub.verticalSet(1, { vdiv: 10 }); await hub.verticalSet(1, { position: 1 }); await hub.verticalStep(2, +1);
    const r = await hub.verticalRestore(); ok(r.changed); eq(hub.vstate.channels[0].rangeIndex, 5); eq(hub.vstate.channels[1].rangeIndex, 5); eq(hub.vstate.channels[0].positionCounts, 0);
    await hub.setSimGate('closed'); eq(hub.vstate.gate.kind, 'gate_closed'); eq(hub.vstate.gate.writable, false);
    await hub.setSimGate('open', 33); eq(hub.vstate.relay.remaining, 7); eq(relayText(hub.vstate.relay).level, 'warn'); eq(front.mode, 'open');
  });
  test('hub vertical: stepping the V/div knob goes one range per call and reports the ends of the scale', async () => {
    const { hub, front } = await hubSetup();
    await hub.verticalStep(1, +1); eq(front.vb[0], 6); await hub.verticalStep(1, -1); await hub.verticalStep(1, -1); eq(front.vb[0], 4);
    front.vb[0] = 10; const e = await code(() => hub.verticalStep(1, +1)); ok(e && /largest range/.test(e.message));
    front.vb[0] = 3; const e2 = await code(() => hub.verticalStep(1, -1)); eq(e2.kind, 'sensitive_range'); await hub.verticalStep(1, -1, { allowSensitive: true }); eq(front.vb[0], 2);
  });
  test('hub vertical: the simulator panel can set the gate and the relay quota, the app cannot', async () => {
    const { hub, front } = await hubSetup();
    for (const m of ['closed', 'locked', 'open']) { await hub.setSimGate(m); eq(front.mode, m); eq(hub.vstate.gate.writable, m === 'open', m); }
    await hub.setSimGate('closed'); const e = await code(() => hub.verticalSet(1, { vdiv: 2 })); eq(e.kind, 'gate_closed'); eq(front.mode, 'closed');
  });

  // ---------- front panel: every key is clickable and sent, through whichever road it has ----------
  test('front panel: 49 keys in the order of hantek.KEYS; every key has a road and a note', () => {
    eq(FP.KEYS.length, 49); eq(FP.KEYS[24], 'VT-CH1-MENU'); eq(FP.KEYS[30], 'VT-CH2-MENU'); eq(FP.KEYS[19], 'CT-RS'); eq(FP.KEYS[10], 'FN-MZERO'); eq(FP.KEYS[48], 'TG-PROBECHECK'); eq(new Set(FP.KEYS).size, 49);
    eq(FP.PANEL_KEYS.length, 49); for (const k of FP.PANEL_KEYS) { ok(['key', 'config', 'vertical'].includes(k.via), k.name); ok(k.note && k.note.length > 10, `${k.name} has a note`); eq(FP.KEYS[k.index], k.name); }
  });
  test('front panel: nothing is refused any more; every key and knob is sendable', () => {
    eq(FP.POSITIVE_LIST.slice().sort(), FP.KEYS.slice().sort(), 'the "positive list" is every key, kept only for old callers');
    for (const n of FP.KEYS) ok(FP.keyAllowed(n), n);
    for (const n of ['FN-0', 'FN-1', 'FN-5', 'FN-6', 'FN-7', 'FN-MLEFT', 'FN-MRIGHT', 'FN-MZERO', 'CT-AUTOSET', 'CT-HELP', 'CT-DS', 'CT-STU', 'MENU-UTILITY', 'MENU-DISPLAY', 'HZ-MENU', 'TG-MENU', 'TG-FORCE', 'TG-PROBECHECK', 'VT-MATH-MENU', 'HZ-PSUB', 'HZ-PADD', 'HZ-PZERO']) {
      eq(FP.PANEL_KEY[n].via, 'key', n); eq(FP.PANEL_KEY[n].key, FP.PANEL_KEY[n].index, `${n}: a plain UI_KEY press, key number = index in hantek.KEYS`);
    }
    for (const k of FP.PANEL_KEYS.filter((x) => x.via === 'key')) { assertAllowed(HEAD_DEBUG, CMD.UI_KEY, b(k.key, 0)); eq(k.key, k.index, 'the key number is the index in hantek.KEYS'); }
    eq(FP.KNOBS.map((k) => k.id), ['ch1-vb', 'ch1-pos', 'ch2-vb', 'ch2-pos', 'hz-tb', 'hz-pos', 'tg-level', 'v0']);
    for (const k of FP.KNOBS) for (const n of [k.left, k.right, k.press].filter(Boolean)) ok(FP.PANEL_KEY[n], `${k.id}: ${n}`);
    eq(FP.knobKey(FP.KNOBS[0], 1), 'VT-CH1-VBADD'); eq(FP.knobKey(FP.KNOBS[0], -1), 'VT-CH1-VBSUB');
  });
  test('front panel: keys run through their roads; the roads without a nicer form still send a plain key; nothing without "Enable control"', async () => {
    const { hub, dev, front } = await hubSetup(); await hub.cycle();
    const sent = (fn) => { const n = dev.log.length; return fn().then((r) => ({ r, cmds: dev.log.slice(n).filter((c) => c !== 0x71 && c !== 0x62 && c !== 0x7c) })); };
    let o = await sent(() => FP.runKey(hub, 'FN-0')); ok(o.r.ok); eq(o.cmds, [0x72]);
    for (const n of ['CT-DS', 'CT-STU', 'CT-AUTOSET', 'FN-MZERO', 'MENU-UTILITY']) { o = await sent(() => FP.runKey(hub, n)); ok(o.r.ok, n); eq(o.cmds, [0x72], n); }
    o = await sent(() => FP.runKey(hub, 'VT-CH1-MENU')); ok(o.r.ok); eq(o.cmds, [0x72]); eq(front.menuPage, 18); o = await sent(() => FP.runKey(hub, 'VT-CH1-MENU')); eq(front.menuPage, -1);
    o = await sent(() => FP.runKey(hub, 'VT-CH1-VBADD')); ok(o.r.ok); eq(front.vb[0], 6); eq(o.cmds.includes(0x70), false);
    o = await sent(() => FP.runKey(hub, 'VT-CH1-PADD')); eq(front.pos[0], 4); o = await sent(() => FP.runKey(hub, 'VT-CH1-PADD', { steps: 3 })); eq(front.pos[0], 16); o = await sent(() => FP.runKey(hub, 'VT-CH1-PZERO')); eq(front.pos[0], 0);
    const tb0 = hub.status.timebase; o = await sent(() => FP.runKey(hub, 'HZ-TBADD')); eq(o.cmds, [0x70]); await fresh(hub); eq(hub.status.timebase, tb0 + 1);
    o = await sent(() => FP.runKey(hub, 'TG-PADD')); await fresh(hub); eq(hub.status.level, 2); o = await sent(() => FP.runKey(hub, 'TG-PZERO')); await fresh(hub); eq(hub.status.level, 0);
    o = await sent(() => FP.runKey(hub, 'CT-RS')); await fresh(hub); eq(hub.status.state, 1); o = await sent(() => FP.runKey(hub, 'CT-RS')); await fresh(hub); eq(hub.status.state, 0);
    await hub.cycle(); o = await sent(() => FP.runKey(hub, 'TG-PHALF')); ok(o.r.ok);
    hub.setControlEnabled(false); o = await sent(() => FP.runKey(hub, 'VT-CH1-VBADD')); ok(!o.r.ok && /Enable control/.test(o.r.text)); eq(o.cmds, []); eq(front.vb[0], 6);
    const e = await code(() => hub.pressKey(24)); ok(e && /not enabled/.test(e.message));
  });
  test('front panel: LEDs are derived from STATUS (CH1, CH2, RUN, STOP, V0 = a menu is open)', async () => {
    const { hub, front } = await hubSetup(), l = FP.ledStates(hub.status);
    eq([l.ch1, l.ch2, l.run, l.stop, l.v0], [true, true, true, false, false]);
    await hub.verticalSet(1, { enabled: false }); await hub.configure({ mode: 1 }); await hub.pressKey(24); await fresh(hub);
    const m = FP.ledStates(hub.status); eq([m.ch1, m.ch2, m.run, m.stop, m.v0], [false, true, false, true, true]); eq(front.menuPage, 18); eq(FP.ledStates(null), {});
    eq(FP.LEDS.map((x) => x.mask).sort((x, y) => x - y), [0x01, 0x04, 0x08, 0x10, 0x20, 0x40]);
  });
  test('link log text of the new commands', () => {
    eq(describeAfe(b(5, 1, 8, 1)), 'AFE range CH2 -> 8 (1 V/div at the input, sensitive allowed)'); eq(describeAfe(b(6, 0, 2)), 'AFE coupling CH1 -> GND'); eq(describeAfe(b(7, 0, 1)), 'AFE bandwidth limit CH1 -> on');
    eq(describeAfe(b(8, 1, ...i16(-25))), 'AFE position CH2 -> -25 counts'); eq(describeKey(b(30, 0)), 'UI_KEY CH2 menu key'); eq(describeKey(b(3, 0)), 'UI_KEY FN-3 (invert)');
  });

  // ---------- a fault of the page itself is not a USB error ----------
  test('errors: a JavaScript fault is a "Program error in the page" with file and line, a hint to reload and the request to copy the text into a report', () => {
    const err = new TypeError("Cannot read properties of undefined (reading 'x')");
    err.stack = `TypeError: Cannot read properties of undefined (reading 'x')\n    at sync (http://localhost:8765/js/widgets/vertical.js?v=abc123:88:17)\n    at http://localhost:8765/js/hub.js:210:9`;
    const ex = explainUsbError(err, 'linux');
    eq(ex.kind, 'program'); eq(ex.title, 'Program error in the page');
    const t = ex.steps.join('\n'); ok(/Cannot read properties of undefined/.test(t)); ok(/js\/widgets\/vertical\.js:88/.test(t), t); ok(!/localhost:8765|\?v=abc123/.test(t), 'no host and no query in the location');
    ok(/Ctrl\+Shift\+R/.test(t) && /report/i.test(t) && /copy/i.test(t)); ok(!/USB/.test(ex.title));
    for (const e of [new ReferenceError('foo is not defined'), new RangeError('bad'), new SyntaxError('x'), new Error('boom')]) eq(explainUsbError(e, 'linux').kind, 'program', e.name);
    eq(explainUsbError(new LinkError('claim: Unable to claim interface.', 'claim'), 'linux').kind, 'claim', 'a link error stays a link error');
    eq(explainUsbError({ name: 'NotFoundError', message: 'The device was disconnected.' }, 'linux').kind, 'no-device'); eq(explainUsbError({ name: 'SecurityError', message: 'x' }, 'linux').kind, 'access');
    eq(explainUsbError(new LinkError('no reply to 0x71', 'timeout'), 'linux').kind, 'timeout'); eq(explainUsbError({ name: 'WeirdError', message: 'x' }, 'linux').kind, 'other');
    const noStack = new Error('no stack'); noStack.stack = ''; ok(/location unknown/.test(explainUsbError(noStack, 'linux').steps.join(' ')));
    const guard = (() => { try { assertAllowed(HEAD_DEBUG, CMD.AFE, b(11, 8, 8, 8, 0, 0)); } catch (e) { return e; } })(); const g = explainUsbError(guard, 'linux'); eq(g.kind, 'refused'); ok(/does not send/i.test(g.title));
  });
}
