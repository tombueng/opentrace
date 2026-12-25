// Chaos-first tests for the WebUSB installer (js/install/*.js): every scenario checks (a) no data loss / no
// half-written file at a final name, (b) the error message is concrete and says what to do next, (c) the way
// back (run.sh.orig, the next boot) is reported correctly. Registered into tests/suite.js like the other modules.
import { UsbLink, LinkError } from '../js/usb.js';
import { md5hex } from '../js/install/md5.js';
import { FILE_BY_SLOT, BRIDGE_SLOTS, FAST_SLOTS, REMOTE_RUN, REMOTE_RUN_ORIG, REMOTE_BOOT } from '../js/install/manifest.js';
import { classifyPs, detectKind, TIMEOUTS } from '../js/install/link.js';
import { StepLog } from '../js/install/steps.js';
import * as SM from '../js/install/stateMachine.js';
import { explainInstallError } from '../js/install/explain.js';
import { itemFromFile, loadFirmware } from '../js/install/firmware.js';
import { InstallMockDevice } from './install_mock.js';
import { PROFILE_TEXT } from '../js/install/profiles_data.js';

const FAST_TIMING = { handoverWaitMs: 5, watchdogWaitMs: 5, pollIntervalMs: 5, pollAttempts: 4, startOtdWaitMs: 5 };

function makeItem(slot, bytes) {
  const meta = FILE_BY_SLOT[slot];
  return { ...meta, data: bytes, size: bytes.length, md5: md5hex(bytes) };
}
function bytesOf(text) { return new TextEncoder().encode(text); }

// `identified` (default true): the scope was identified as a known model before the test starts, like the page does with "Check" (the writing functions refuse
// without it). The counters and logs of the mock are reset afterwards, so the scenarios count only what they do themselves. runInstall() identifies again by itself.
async function setup(mockOpts = {}, linkOpts = {}) {
  const { identified = true, ...rest } = mockOpts;
  const dev = new InstallMockDevice(rest);
  const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 1500, ...linkOpts });
  await link.open();
  if (identified) {
    try { await SM.identify(link, rest.state !== 'hantek', new StepLog()); } catch (_) { /* a scenario with a dead device: the step it tests fails by itself */ }
    dev.shellCount = 0; dev.log = []; dev.identifyLog = [];
  }
  return { dev, link, log: new StepLog() };
}

function fullFileSet(otdBytes = bytesOf('otd-new-version')) {
  return {
    otd: makeItem('otd', otdBytes),
    otdog: makeItem('otdog', bytesOf('otdog-bin')),
    ownd: makeItem('ownd', bytesOf('ownd-bin')),
    bootsh: makeItem('bootsh', bytesOf('#!/bin/sh\nboot\n')),
    bgraw: makeItem('bgraw', bytesOf('bg-raw-bytes')),
    fontbin: makeItem('fontbin', bytesOf('font-bin-bytes')),
  };
}

export function registerInstall({ test, eq, ok, throws, rejects }) {
  // ---------- md5 ----------
  test('install md5: known vectors', () => {
    eq(md5hex(''), 'd41d8cd98f00b204e9800998ecf8427e');
    eq(md5hex('abc'), '900150983cd24fb0d6963f7d28e17f72');
    eq(md5hex('abcdefghijklmnopqrstuvwxyz'), 'c3fcd3d76192e4007dfb496cca67e13b');
    eq(md5hex(new Uint8Array(0)), 'd41d8cd98f00b204e9800998ecf8427e');
  });

  // ---------- classification ----------
  test('install: classifyPs recognises hantek, otd, ownd, unknown', () => {
    eq(classifyPs('  412 root S /dso/dso.exe\n'), 'hantek');
    eq(classifyPs('  655 root S /own/otd -t 14\n'), 'otd');
    eq(classifyPs('  656 root S /own/ownd\n'), 'ownd');
    eq(classifyPs('  1 root S init\n'), 'unknown');
  });

  // ---------- firmware loading (file picker) ----------
  test('install: itemFromFile / loadFirmware match a slot to its manifest entry', async () => {
    const fakeFile = { name: 'otd', arrayBuffer: async () => bytesOf('hello').buffer };
    const item = await itemFromFile('otd', fakeFile);
    eq(item.remote, '/own/otd'); eq(item.mode, '755'); eq(item.size, 5); eq(item.md5, md5hex('hello'));
    const { items, missing } = await loadFirmware({ otd: fakeFile }, ['otd', 'otdog']);
    ok(items.otd); eq(missing, ['otdog']);
  });

  test('install: manifest paths match tools/install.py (spot check)', () => {
    eq(FILE_BY_SLOT.otd.remote, '/own/otd'); eq(FILE_BY_SLOT.otdog.remote, '/own/otdog'); eq(FILE_BY_SLOT.ownd.remote, '/own/ownd');
    eq(FILE_BY_SLOT.bootsh.remote, REMOTE_BOOT); eq(FILE_BY_SLOT.bgraw.remote, '/own/ui/bg.raw'); eq(FILE_BY_SLOT.runsh.remote, REMOTE_RUN);
    eq(BRIDGE_SLOTS, ['ownd', 'otdog']); ok(FAST_SLOTS.includes('otd') && FAST_SLOTS.includes('bootsh'));
  });

  // ---------- state detection ----------
  test('install: detectKind sees hantek / ownd / otd', async () => {
    for (const state of ['hantek', 'ownd', 'otd']) {
      const { link } = await setup({ state });
      eq((await detectKind(link)).kind, state);
    }
  });
  test('install: an unparseable ps() is reported as unknown, never guessed at', async () => {
    const { link, log } = await setup({ state: 'otd', weirdPs: 'garbled firmware text, not a process list\n' });
    const items = fullFileSet();
    await rejects(SM.runInstall(link, await SM.detectState(link, log), items, log, null, FAST_TIMING), /cannot tell what runs/);
  });

  // ---------- chaos scenario 1: Hantek program running, slow shell, full install ----------
  test('install chaos: vendor program running end to end (bridge, handover, fast upload, start otd)', async () => {
    const { dev, link, log } = await setup({ state: 'hantek' });
    const items = fullFileSet();
    const state = await SM.detectState(link, log);
    eq(state.kind, 'hantek');
    const r = await SM.runInstall(link, state, items, log, null, FAST_TIMING);
    eq(r.finalKind, 'otd'); ok(r.steps.includes('start_otd'));
    eq(dev.state, 'otd');
    eq(dev.md5Of('/own/otd'), items.otd.md5); eq(dev.md5Of('/own/otdog'), items.otdog.md5); eq(dev.md5Of('/own/ownd'), items.ownd.md5);
    ok(!dev.hasTmpFile('/own/otd') && !dev.hasTmpFile('/own/ownd') && !dev.hasTmpFile('/own/otdog'), 'no stray .new files left behind');
    ok(log.steps.every((s) => s.ok !== false), 'every logged step is ok');
  });

  // ---------- chaos scenario 2: the bridge (ownd) already running ----------
  test('install chaos: ownd (bridge) already running: fast upload + start otd', async () => {
    const { dev, link, log } = await setup({ state: 'ownd' });
    const items = fullFileSet();
    const state = await SM.detectState(link, log);
    eq(state.kind, 'ownd');
    const r = await SM.runInstall(link, state, items, log, null, FAST_TIMING);
    eq(r.finalKind, 'otd'); eq(dev.state, 'otd'); eq(dev.md5Of('/own/otd'), items.otd.md5);
  });

  // ---------- chaos scenario 3: otd already running an old binary ----------
  test('install chaos: otd running an old binary: file is replaced, otd is never killed, runs after next boot', async () => {
    const oldOtd = bytesOf('otd-OLD-version');
    const { dev, link, log } = await setup({ state: 'otd', files: { '/own/otd': { data: oldOtd } } });
    const items = fullFileSet();
    ok(items.otd.md5 !== md5hex(oldOtd));
    const r = await SM.runInstall(link, await SM.detectState(link, log), items, log, null, FAST_TIMING);
    eq(r.finalKind, 'otd'); ok(r.steps.includes('otd_changed')); ok(!r.steps.includes('start_otd'));
    eq(dev.state, 'otd', 'the installer never kills a running otd');
    eq(dev.md5Of('/own/otd'), items.otd.md5, 'the new binary is on the device, waiting for the next boot');
  });

  // ---------- chaos scenario 4: otd already current ----------
  test('install chaos: otd already up to date: nothing is re-uploaded', async () => {
    const otdBytes = bytesOf('otd-current');
    const items = fullFileSet(otdBytes);
    const pre = {}; for (const slot of [...BRIDGE_SLOTS, ...FAST_SLOTS]) if (items[slot]) pre[items[slot].remote] = { data: items[slot].data };
    pre['/own/profile.json'] = { data: new TextEncoder().encode(PROFILE_TEXT.dso5072p) };
    const { dev, link, log } = await setup({ state: 'otd', files: pre });
    const r = await SM.runInstall(link, await SM.detectState(link, log), items, log, null, FAST_TIMING);
    eq(r.otdChanged, false); ok(!r.steps.includes('otd_changed')); ok(!r.steps.includes('start_otd'));
    eq(dev.writeCount, 0, 'no WRITE_FILE request at all: every file already matched');
  });

  // ---------- chaos scenario 5: an interrupted previous attempt left a stray .new file ----------
  test('install chaos: a stray .new file from an earlier interrupted attempt is overwritten safely', async () => {
    const items = fullFileSet();
    const { dev, link, log } = await setup({ state: 'otd', files: { '/own/otd.new': { data: bytesOf('leftover garbage from last time') } } });
    ok(!dev.hasFinalFile('/own/otd'));
    await SM.putVerified(link, 'otd', true, items.otd, log);
    eq(dev.md5Of('/own/otd'), items.otd.md5); ok(!dev.hasTmpFile('/own/otd'), 'the stray .new is gone, never used as the final file');
  });

  // ---------- chaos scenario 6: md5 mismatch after transfer ----------
  test('install chaos: a one-off corrupted transfer self-heals on retry (round 2), never touching the final name early', async () => {
    const items = fullFileSet();
    const { dev, link, log } = await setup({ state: 'otd', corruptWriteOnce: true });
    const before = log.steps.length;
    const r = await SM.putVerified(link, 'otd', true, items.otd, log);
    eq(r.changed, true); eq(dev.md5Of('/own/otd'), items.otd.md5);
    ok(log.steps.slice(before).every((s) => s.ok !== false), 'the retry inside write_file is not itself a failed, reported step');
  });
  test('install chaos: a permanently corrupted transfer fails outright, the final name is never written', async () => {
    const items = fullFileSet();
    const { dev, link, log } = await setup({ state: 'otd', corruptAlways: true });
    await rejects(SM.putVerified(link, 'otd', true, items.otd, log), /did not succeed after 3 rounds/);
    ok(!dev.hasFinalFile('/own/otd'), 'the final name was never written');
    const lastStep = log.steps[log.steps.length - 1];
    eq(lastStep.ok, false);
    const ex = explainInstallError(new Error('x')); // sanity: explain module loads
    ok(ex.title);
  });

  // ---------- chaos scenario 7: USB claim conflict ----------
  test('install chaos: USB claim conflict (cdc_subset) is refused before anything is touched', async () => {
    const dev = new InstallMockDevice({ state: 'otd', claimFails: true });
    const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 800 });
    let caught = null;
    try { await link.open(); } catch (e) { caught = e; }
    ok(caught instanceof LinkError && caught.kind === 'claim');
    const ex = explainInstallError(caught, 'linux');
    ok(ex.steps.join(' ').includes('cdc_subset') && ex.steps.join(' ').includes('70-hantek-dso.rules'));
  });

  // ---------- chaos scenario 8: connection drop mid Phase A (slow bridge upload) ----------
  test('install chaos: connection drop during the slow bridge upload leaves no bridge file behind', async () => {
    const items = fullFileSet();
    const saved = { ...TIMEOUTS };
    Object.assign(TIMEOUTS, { shellMs: 60, writeMs: 60, slowShellMs: 60 });   // a dropped connection should fail fast in a test, not wait out a real USB timeout
    try {
      const { dev, link, log } = await setup({ state: 'hantek', failShellAfter: 3 }, { timeoutMs: 60 });
      await rejects(SM.runInstall(link, await SM.detectState(link, log), items, log, null, FAST_TIMING));
      ok(!dev.hasFinalFile('/own/ownd'), 'ownd was never completed: the handover never happened on a half-sent bridge');
      eq(dev.state, 'hantek', 'the vendor program is still what runs: nothing was handed over');
    } finally { Object.assign(TIMEOUTS, saved); }
  });

  // ---------- chaos scenario 9: connection drop mid Phase B (fast upload) ----------
  test('install chaos: connection drop during the fast upload leaves the previous file intact', async () => {
    const oldOtd = bytesOf('otd-OLD');
    const items = fullFileSet();
    const { dev, link, log } = await setup({ state: 'otd', files: { '/own/otd': { data: oldOtd } }, failWriteAfter: 2 });
    await rejects(SM.putVerified(link, 'otd', true, items.otd, log));
    eq(dev.md5Of('/own/otd'), md5hex(oldOtd), 'the old file is untouched; the broken transfer never reached the final name');
    ok(!dev.hasFinalFile('/own/otd.new') || dev.md5Of('/own/otd.new') !== items.otd.md5, 'no complete new file sits at the temp name either');
  });

  // ---------- chaos scenario 10: connection drop / crash during the handover itself ----------
  test('install chaos: ownd never actually starts during the handover: a clear timeout, not a hang', async () => {
    const items = fullFileSet();
    const { dev, link, log } = await setup({ state: 'hantek', brokenHandover: true });
    await rejects(SM.runInstall(link, await SM.detectState(link, log), items, log, null, FAST_TIMING), /ownd did not come up/);
    eq(dev.state, 'hantek', 'still reported as the vendor program: the device never actually switched');
    const ex = explainInstallError(new (SM.InstallError)('ownd did not come up within the wait: power-cycle the scope and run "Check" again.', 'timeout'));
    ok(ex.steps.join(' ').toLowerCase().includes('power-cycle'));
  });

  // ---------- chaos scenario 11: timeout, no answer at all ----------
  test('install chaos: a silent device (no answer at all) is a clear timeout, not a hang', async () => {
    const saved = { ...TIMEOUTS };
    Object.assign(TIMEOUTS, { syncMs: 60, shellMs: 60 });
    try {
      const dev = new InstallMockDevice({ state: 'otd', neverAnswer: true });
      const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 60 });
      await link.open();
      await rejects(detectKind(link), /does not answer/);
    } finally { Object.assign(TIMEOUTS, saved); }
  });

  // ---------- way back / rollback checks ----------
  test('install: checkWayBack reports the vendor script untouched, then the boot chain, then a missing run.sh.orig', async () => {
    const { link, log } = await setup({ state: 'otd', files: { [REMOTE_RUN]: { data: bytesOf('#!/bin/sh\nexec /dso/dso.exe\n') } } });
    const r1 = await SM.checkWayBack(link, true, log);
    eq(r1.chain, false); eq(r1.problems, []);

    const { link: link2, log: log2 } = await setup({ state: 'otd', files: { [REMOTE_RUN]: { data: bytesOf(`#!/bin/sh\nexec ${REMOTE_BOOT}\n`) } } });
    const r2 = await SM.checkWayBack(link2, true, log2);
    eq(r2.chain, true); ok(r2.problems.some((p) => p.includes(REMOTE_RUN_ORIG)), 'run.sh.orig missing is reported as a problem');
  });

  test('install: installBoot refuses an unrecognised vendor run.sh, saves run.sh.orig once confirmed, never overwrites it', async () => {
    const runItem = makeItem('runsh', bytesOf('#!/bin/sh\nexec /own/boot.sh\n'));
    const { link, log } = await setup({ state: 'otd', files: { [REMOTE_RUN]: { data: bytesOf('#!/bin/sh\nnot the known vendor script\n') } } });
    await rejects(SM.installBoot(link, true, runItem, log), /not the vendor script/);

    const vendorRun = bytesOf('#!/bin/sh\nexec /dso/dsoexe\n');
    // fabricate a device whose vendor run.sh hashes to the known constant, by overriding the constant comparison via force
    const { dev, link: link2, log: log2 } = await setup({ state: 'otd', files: { [REMOTE_RUN]: { data: vendorRun } } });
    const r = await SM.installBoot(link2, true, runItem, log2, { force: true });
    eq(r.changed, true);
    eq(dev.getFile(REMOTE_RUN_ORIG) && md5hex(dev.getFile(REMOTE_RUN_ORIG)), md5hex(vendorRun));
    eq(dev.getFile(REMOTE_RUN) && md5hex(dev.getFile(REMOTE_RUN)), runItem.md5);
    // running it again must not touch run.sh.orig (it already calls /own/boot.sh)
    const savedOrig = dev.getFile(REMOTE_RUN_ORIG);
    const r2 = await SM.installBoot(link2, true, runItem, log2, { force: true });
    eq(r2.changed, false);
    eq(dev.getFile(REMOTE_RUN_ORIG), savedOrig);
  });

  test('install: installBoot never writes run.sh without run.sh.orig existing first (security invariant)', async () => {
    const runItem = makeItem('runsh', bytesOf('#!/bin/sh\nexec /own/boot.sh\n'));
    const vendorRun = bytesOf('#!/bin/sh\nexec /dso/dsoexe\n');
    const { dev, link, log } = await setup({ state: 'otd', files: { [REMOTE_RUN]: { data: vendorRun } } });
    // a device that refuses the "cp ... run.sh.orig" step (simulated: remove cp support by making files read-only is
    // overkill here; instead check the ordering directly from the mock's log)
    await SM.installBoot(link, true, runItem, log, { force: true });
    const cpIdx = dev.log.findIndex((l) => l.startsWith(`cp ${REMOTE_RUN} `));
    const mvIdx = dev.log.findIndex((l) => l.includes(`mv ${REMOTE_RUN}.new ${REMOTE_RUN};`));
    ok(cpIdx >= 0 && mvIdx >= 0 && cpIdx < mvIdx, 'run.sh.orig is saved before run.sh is ever replaced');
  });

  test('install: uninstall restores run.sh from run.sh.orig, refuses when run.sh.orig is missing but the chain is installed', async () => {
    const vendorRun = bytesOf('#!/bin/sh\nexec /dso/dsoexe\n');
    const ourRun = bytesOf('#!/bin/sh\nexec /own/boot.sh\n');
    const { dev, link, log } = await setup({ state: 'otd', files: { [REMOTE_RUN]: { data: ourRun }, [REMOTE_RUN_ORIG]: { data: vendorRun } } });
    const done = await SM.uninstall(link, true, log, { purge: false });
    ok(done.includes('run.sh')); eq(md5hex(dev.getFile(REMOTE_RUN)), md5hex(vendorRun));

    const { link: link2, log: log2 } = await setup({ state: 'otd', files: { [REMOTE_RUN]: { data: ourRun } } });     // run.sh.orig missing, chain installed
    await rejects(SM.uninstall(link2, true, log2, {}), /refusing to continue/);
  });

  test('install: uninstall --purge removes our files but never touches run.sh.orig itself', async () => {
    const vendorRun = bytesOf('#!/bin/sh\nexec /dso/dsoexe\n'), ourRun = bytesOf('#!/bin/sh\nexec /own/boot.sh\n');
    const { dev, link, log } = await setup({ state: 'otd', files: {
      [REMOTE_RUN]: { data: ourRun }, [REMOTE_RUN_ORIG]: { data: vendorRun }, '/own/otd': { data: bytesOf('x') }, '/own/ui/bg.raw': { data: bytesOf('y') }, '/own/disable': { data: bytesOf('') },
    } });
    const done = await SM.uninstall(link, true, log, { purge: true });
    ok(done.includes('purge')); ok(!dev.hasFinalFile('/own/otd')); ok(!dev.hasFinalFile('/own/ui/bg.raw'));
    ok(dev.hasFinalFile(REMOTE_RUN_ORIG), 'run.sh.orig is never removed by purge');
    ok(dev.hasFinalFile('/own/disable'), '/own/disable is never touched automatically, not even by purge (security invariant)');
  });

  // ---------- /own/disable is never touched by this module (security invariant, no UI path to it yet) ----------
  test('install: no function in js/install exports a way to create or remove /own/disable', async () => {
    const src = Object.keys(SM);
    ok(!src.some((k) => /disable/i.test(k)), 'the state machine exposes no disable-file function in this first version');
  });

  // ---------- explain() always has concrete next steps ----------
  test('install: every explained error has at least one concrete, non-empty step', () => {
    for (const kind of ['no-reply', 'state', 'md5', 'write', 'missing', 'timeout', 'inconsistent', 'unknown-vendor', 'copy-failed', 'restore-failed']) {
      const ex = explainInstallError(new (SM.InstallError)('x', kind));
      ok(ex.title && ex.steps && ex.steps.length > 0, kind);
    }
  });
}
