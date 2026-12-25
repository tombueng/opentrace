// Model check of the web installer (js/install/profile.js, stateMachine.js identify / runInstall): an unknown scope is never written to, in every state of
// the device. The same cases run in tools/tests/test_profile.py against the Python version (tools/tests/data/profile_cases.json).
import { UsbLink } from '../js/usb.js';
import { StepLog } from '../js/install/steps.js';
import * as SM from '../js/install/stateMachine.js';
import { TIMEOUTS } from '../js/install/link.js';
import { DETECT_COMMANDS, detect, classify, reportText, REPORT_HINT } from '../js/install/profile.js';
import { PROFILES, PROFILE_TEXT } from '../js/install/profiles_data.js';
import { explainInstallError } from '../js/install/explain.js';
import { md5hex } from '../js/install/md5.js';
import { decodeStatus } from '../js/protocol.js';
import { FILE_BY_SLOT } from '../js/install/manifest.js';
import { InstallMockDevice } from './install_mock.js';
import { PROFILE_CASES } from './profile_cases.js';

const FAST = { handoverWaitMs: 5, watchdogWaitMs: 5, pollIntervalMs: 5, pollAttempts: 4, startOtdWaitMs: 5 };
const bytesOf = (t) => new TextEncoder().encode(t);
const mk = (slot, t) => { const data = bytesOf(t); return { ...FILE_BY_SLOT[slot], data, size: data.length, md5: md5hex(data) }; };
const files = () => ({ otd: mk('otd', 'otd-bin'), otdog: mk('otdog', 'otdog-bin'), ownd: mk('ownd', 'ownd-bin'), bootsh: mk('bootsh', '#!/bin/sh\n'), bgraw: mk('bgraw', 'bg'), fontbin: mk('fontbin', 'font') });
const CMDS = new Set(DETECT_COMMANDS.map(([, c]) => c));
const caseTexts = (c) => ({ ...PROFILE_CASES.base, ...c.patch });
const byName = (n) => PROFILE_CASES.cases.find((c) => c.name === n);

async function setup(opts) {
  const dev = new InstallMockDevice(opts);
  const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 1500 });
  await link.open();
  return { dev, link, log: new StepLog() };
}

export function registerProfile({ test, eq, ok, rejects }) {
  test('profile: the files of profiles/ are valid and only the DSO5072P is experimental', () => {
    eq(PROFILES.length >= 3, true);
    for (const p of PROFILES) { eq(p.schema, 'opentrace-profile/1'); ok(['supported', 'experimental', 'unknown'].includes(p.support)); ok(p.match && Object.keys(p.match).length > 0); }
    eq(PROFILES.filter((p) => p.support !== 'unknown').map((p) => p.id), ['dso5072p']);
    eq(PROFILES.find((p) => p.id === 'dso5072p').support, 'experimental');
    ok(PROFILES.filter((p) => p.support === 'unknown').every((p) => p.platform === null && p.analog_writes === 'never'));
  });

  for (const c of PROFILE_CASES.cases) {
    test(`profile case (shared with Python): ${c.name} -> ${c.verdict}`, () => {
      const r = classify(detect(caseTexts(c)), PROFILES);
      eq(r.verdict, c.verdict);
      eq(r.differs.map((d) => d[0]).sort(), [...c.differs].sort());
      eq([...r.unreadable].sort(), [...c.unreadable].sort());
      eq(r.allowed, c.verdict === 'match'); eq(r.force_ok, c.verdict === 'variant');
      if (c.verdict !== 'match') ok(r.message.includes('dump-system') && r.message.includes('CONTRIBUTING-DEVICES'), 'the message says what to do next');
    });
  }

  test('profile: the serial number is never asked for and never kept', () => {
    for (const [, c] of DETECT_COMMANDS) { ok(c.length <= 90 && !c.includes("'") && !/serial/i.test(c), c); }
    const d = detect({ ...PROFILE_CASES.base, sys_inf: `${PROFILE_CASES.base.sys_inf}[serial number]SN123456789\n`, eeprom: `${PROFILE_CASES.base.eeprom}[serial number]SN123456789\n` });
    ok(!JSON.stringify(d).includes('SN123456789'));
  });

  // every state of the device, every case that is not a match: nothing is written
  for (const state of ['hantek', 'ownd', 'otd']) {
    test(`profile install: an unknown scope is never written to (device state ${state})`, async () => {
      // the original program (the first install, the critical state) runs every case; the bridge and otd a spread of them
      const all = PROFILE_CASES.cases.filter((x) => x.verdict !== 'match');
      for (const c of state === 'hantek' ? all : all.filter((_, i) => i % 4 === 0)) {
        const { dev, link, log } = await setup({ state, model: c.patch });
        const kind = state;
        let err = null;
        try { await SM.runInstall(link, { kind, kick: state !== 'hantek' }, files(), log, null, FAST); } catch (e) { err = e; }
        ok(err && err.kind === 'unknown-model', `${c.name}: refused (${err && err.message})`);
        eq(dev.writeCount, 0, `${c.name}: no file transfer`); eq(dev.state, state, `${c.name}: no handover, no program change`);
        ok(dev.log.every((l) => CMDS.has(l)), `${c.name}: only identification commands were sent: ${dev.log.filter((l) => !CMDS.has(l)).join(' | ')}`);
        eq(dev.files.size, 0, `${c.name}: no file was created`);
        eq(err.forceOk, c.verdict === 'variant');
      }
    });
  }

  test('profile install: force releases a known board with an unknown variant, never an unknown board', async () => {
    const v = byName('FPGA design 0x8108');
    const a = await setup({ state: 'otd', model: v.patch });
    const r = await SM.runInstall(a.link, { kind: 'otd', kick: true }, files(), a.log, null, FAST, { force: true });
    eq(r.identity.forced, true); eq(r.identity.verdict, 'variant');
    ok(a.dev.getFile('/own/profile.json') && a.dev.getFile('/own/otd'));
    eq(JSON.parse(new TextDecoder().decode(a.dev.getFile('/own/profile.json'))).id, 'dso5072p');
    for (const c of PROFILE_CASES.cases.filter((x) => x.verdict === 'platform')) {
      const b = await setup({ state: 'hantek', model: c.patch });
      await rejects(SM.runInstall(b.link, { kind: 'hantek', kick: false }, files(), b.log, null, FAST, { force: true }), /cannot be forced/, c.name);
      eq(b.dev.writeCount, 0); eq(b.dev.files.size, 0);
    }
  });

  test('profile install: a scope that answers every identification command with an error is unknown, nothing is written', async () => {
    const { dev, link, log } = await setup({ state: 'hantek', model: 'unreadable' });
    await rejects(SM.runInstall(link, { kind: 'hantek', kick: false }, files(), log, null, FAST), /not a device OpenTrace knows/);
    eq(dev.files.size, 0); eq(dev.state, 'hantek');
  });

  test('profile install: a lost connection during the identification is a link error, not a verdict', async () => {
    const { dev, link, log } = await setup({ state: 'otd', failShellAfter: 3 });
    const saved = { ...TIMEOUTS };
    Object.assign(TIMEOUTS, { shellMs: 60 });                       // a dropped connection should fail fast in a test
    let err = null;
    try { await SM.runInstall(link, { kind: 'otd', kick: true }, files(), log, null, FAST); } catch (e) { err = e; } finally { Object.assign(TIMEOUTS, saved); }
    ok(err && !(err.cause && err.cause.kind === 'unknown-model') && err.kind !== 'unknown-model', 'no "unknown device" claim for a dropped link');
    eq(dev.writeCount, 0); eq(dev.files.size, 0);
  });

  test('profile install: the known unit is identified first, then the profile goes up before otd', async () => {
    const { dev, link, log } = await setup({ state: 'otd' });
    const r = await SM.runInstall(link, { kind: 'otd', kick: true }, files(), log, null, FAST);
    eq(r.identity.verdict, 'match'); eq(r.identity.profile, 'dso5072p');
    eq(dev.identifyLog, DETECT_COMMANDS.map(([k]) => k));
    const firstOther = dev.log.findIndex((l) => !CMDS.has(l));
    eq(dev.log.slice(0, firstOther).length, DETECT_COMMANDS.length, 'all identification commands come before the first other command');
    const creates = dev.log.filter((l) => l.startsWith('WRITE create'));
    eq(creates[0], 'WRITE create /own/profile.json.new');
    ok(creates.indexOf('WRITE create /own/profile.json.new') < creates.indexOf('WRITE create /own/otd.new'));
    eq(md5hex(dev.getFile('/own/profile.json')), md5hex(bytesOf(PROFILE_TEXT.dso5072p)), 'the exact bytes of profiles/dso5072p.json');
  });

  test('profile install: the writing functions refuse without a successful identification', async () => {
    const { link, log, dev } = await setup({ state: 'otd' });
    const item = mk('otd', 'x');
    await rejects(SM.putVerified(link, 'otd', true, item, log), /not identified/);
    await rejects(SM.installBoot(link, true, mk('runsh', '#!/bin/sh\n'), log), /not identified/);
    eq(dev.writeCount, 0);
    const bad = await setup({ state: 'otd', model: byName('lcd 1').patch });
    const res = await SM.identify(bad.link, true, bad.log);
    eq(res.allowedEffective, false);
    await rejects(SM.putVerified(bad.link, 'otd', true, item, bad.log), /not identified/);
    await rejects(SM.installBoot(bad.link, true, mk('runsh', '#!/bin/sh\n'), bad.log, { force: true }), /not identified/, 'the force of installBoot is another thing and does not release the model check');
  });

  test('profile install: the explanation says what to do next and whether force is possible', () => {
    const v = SM.refusal(classify(detect(caseTexts(byName('lcd 1'))), PROFILES), 'hantek');
    const exv = explainInstallError(v);
    ok(/read-only/.test(exv.steps.join(' ')) && exv.steps.join(' ').includes('dump-system') && v.forceOk);
    ok(v.message.includes('The original program keeps running.'));
    const p = SM.refusal(classify(detect(caseTexts(byName('other board'))), PROFILES), 'otd');
    ok(!p.forceOk && p.message.includes('cannot be forced') && !p.message.includes('original program keeps'));
    ok(explainInstallError(p).steps.join(' ').includes('never released'));
  });

  test('profile report: the template is filled with what was read and has no serial number', () => {
    const d = detect(PROFILE_CASES.base);
    const t = reportText(d, classify(d, PROFILES));
    ok(t.includes('dst1202b') && t.includes('FPGA design 0x8103') && t.includes('Installer verdict: match (dso5072p)'));
    ok(!/serial number\]/i.test(t));
    ok(REPORT_HINT.includes('profile --report'));
  });

  test('profile status: STATUS offset 312 carries the profile state, reason and fingerprint; an older firmware has none', () => {
    const b = new Uint8Array(318);
    b[312] = 1; b[313] = 6; new DataView(b.buffer).setUint32(314, 0x0a1b2c3d, true);
    const st = decodeStatus(b);
    eq(st.profile.state, 'readonly'); eq(st.profile.reason_code, 6); eq(st.profile.fingerprint, '0a1b2c3d'); eq(st.profile.locked, true); ok(/read only/.test(st.profile.text));
    b[312] = 0; b[313] = 0; eq(decodeStatus(b).profile.locked, false);
    b[312] = 2; eq(decodeStatus(b).profile.state, 'unknown');
    b[312] = 0; b[313] = 1; eq(decodeStatus(b).profile.simulator, true);
    eq(decodeStatus(new Uint8Array(312)).profile, undefined, 'older firmware: no block');
  });
}
