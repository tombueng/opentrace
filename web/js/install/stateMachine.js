// Port of the state machine of tools/install.py (install, check, check_way_back, install_boot, uninstall) and tools/takeover.py (switch_to_ownd)
// onto the WebUSB link. No DOM: every function takes a UsbLink-like object (js/usb.js) and a StepLog (js/install/steps.js); tested against
// web/tests/install_mock.js.
// Safety invariants, as in tools/install.py:
//   - every file goes to "<remote>.new" first, is md5-checked, then renamed onto the final name (chmod + mv + sync in one shell call), so a
//     broken transfer never leaves a half-written file at the final name.
//   - /dso/run.sh is only written after /dso/run.sh.orig has been copied AND read back identical.
//   - /own/disable is never written by this module.
//   - before anything is written the scope is identified (read-only) and compared with profiles/: an unknown model is not touched
//     (kind 'unknown-model'); force releases only "known board, unknown variant". putVerified() and installBoot() refuse without it.
//   - a running otd is never killed (only start_otd(), which stops the bridge ownd, does); it keeps running until the next power cycle.
import { isPairingError } from '../pairing.js';
import { shell, md5sum, exists, readFile, ps, classifyPs, detectKind, echoProbe, writeFileFast, uploadSlow, InstallProtocolError } from './link.js';
import { REMOTE_OWN, REMOTE_UI, REMOTE_RUN, REMOTE_RUN_ORIG, REMOTE_BOOT, REMOTE_PROFILE, VENDOR_RUN_MD5, OTD_ARGS, FILE_BY_SLOT, BRIDGE_SLOTS, FAST_SLOTS } from './manifest.js';
import { DETECT_COMMANDS, detect, classify, summaryLines } from './profile.js';
import { PROFILES, PROFILE_TEXT } from './profiles_data.js';
import { md5hex } from './md5.js';

export class InstallError extends Error {
  constructor(message, kind = 'other') { super(message); this.name = 'InstallError'; this.kind = kind; }
}


const IDENTITY = new WeakMap();      // link -> result of identify(): every writing function asks for it

/** The profile file that goes to /own/profile.json, as an upload item (the exact bytes of profiles/<id>.json). */
export function profileItem(res) {
  const text = PROFILE_TEXT[res.profile];
  if (!text) throw new InstallError(`no profile file for ${res.profile}`, 'missing');
  const data = new TextEncoder().encode(text);
  return { slot: 'profile', label: 'profile', hint: `profiles/${res.profile}.json`, remote: REMOTE_PROFILE, mode: '644', name: `${res.profile}.json`, size: data.length, md5: md5hex(data), data };
}

/** Reads what the scope says (fixed read-only commands), compares it with the profiles and remembers the result for this link.
 * Resolves with the result also when the scope is not known (check `allowedEffective`); it never writes. force releases only the verdict 'variant'. */
export async function identify(link, kick, log, { force = false, profiles = PROFILES } = {}) {
  const texts = {};
  for (const [key, cmd] of DETECT_COMMANDS) {
    texts[key] = await log.run(`identify ${key}`, cmd, () => shell(link, cmd, { kick }));      // a lost connection throws: it must not look like an unknown scope
  }
  const detected = detect(texts);
  const res = classify(detected, profiles);
  res.detected = detected;
  res.summary = summaryLines(detected);
  res.forced = !!(force && res.force_ok);
  res.allowedEffective = !!(res.allowed || res.forced);
  IDENTITY.set(link, res);
  return res;
}

export function identityOf(link) { return IDENTITY.get(link) || null; }

/** Every function that writes to the scope calls this first. */
export function requireIdentity(link) {
  const r = IDENTITY.get(link);
  if (!r || !r.allowedEffective) throw new InstallError('the scope was not identified as a model with a profile: nothing is written', 'unknown-model');
}

/** The refusal as an InstallError (kind 'unknown-model') with the message of the profile check; err.forceOk says whether force could release it. */
export function refusal(res, deviceKind) {
  const e = new InstallError(res.message + (deviceKind === 'hantek' ? ' The original program keeps running.' : '') + (res.force_ok ? '' : ' This cannot be forced.'), 'unknown-model');
  e.forceOk = !!res.force_ok; e.verdict = res.verdict; e.result = res;
  return e;
}


/** { kind: 'hantek'|'ownd'|'otd'|'unknown', kick } - throws InstallProtocolError('no-reply') if nothing answers. */
export async function detectState(link, log) {
  return log.run('detect', 'echo + ps', () => detectKind(link));
}

/** The rollback chain (tools/install.py check_way_back()): run.sh -> boot.sh -> run.sh.orig, and what boots next. */
export async function checkWayBack(link, kick, log) {
  return log.run('way back', `cat ${REMOTE_RUN}`, async () => {
    const run = await readFile(link, REMOTE_RUN, { kick });
    const chain = run.includes(REMOTE_BOOT);
    const runOrigOk = chain ? await exists(link, REMOTE_RUN_ORIG, { kick }) : null;
    const bootOk = chain ? await exists(link, REMOTE_BOOT, { kick }) : null;
    const disabled = await exists(link, '/own/disable', { kick });
    const problems = [];
    if (chain && !runOrigOk) problems.push(`${REMOTE_RUN_ORIG} missing: no vendor start script to fall back to`);
    if (chain && !bootOk) problems.push(`${REMOTE_BOOT} missing although run.sh calls it`);
    return { chain, runOrigOk, bootOk, disabled, problems };
  });
}

/** Health / boot counter, if readable (tools/ownctl.py status; not every otd version writes it). Never throws: unreadable just means null. */
export async function readHealthCounter(link, kick, log) {
  return log.run('health counter', `cat ${REMOTE_OWN}/count`, async () => {
    try {
      const text = (await readFile(link, `${REMOTE_OWN}/count`, { kick })).trim();
      const n = Number(text);
      return Number.isFinite(n) ? n : null;
    } catch (e) { if (isPairingError(e)) throw e; return null; }
  });
}

/** Read-only comparison of the picked files against the device (tools/install.py check()). `items`: array from manifest slots with .data/.md5. */
export async function checkFiles(link, kick, items, log) {
  const rows = [];
  for (const item of items) {
    const row = await log.run(`check ${item.remote}`, `md5sum ${item.remote}`, async () => {
      const have = await md5sum(link, item.remote, { kick });
      const state = have === item.md5 ? 'ok' : have === null ? 'missing' : 'different';
      return { slot: item.slot, remote: item.remote, state, have, want: item.md5 };
    });
    rows.push(row);
  }
  return rows;
}


/** Uploads one item to <remote>.new, md5-checks it, then moves it into place. Skips a file that already matches. */
export async function putVerified(link, kind, kick, item, log, onChunk) {
  requireIdentity(link);
  return log.run(`upload ${item.remote}`, `-> ${item.remote} (${item.size} B)`, async () => {
    const have = await md5sum(link, item.remote, { kick });
    if (have === item.md5) return { changed: false, reason: 'already current' };
    const tmp = `${item.remote}.new`;
    await shell(link, `rm -f ${tmp}`, { kick });
    if (kind === 'ownd' || kind === 'otd') await writeFileFast(link, tmp, item.data, { kick, onChunk });
    else if (kind === 'hantek') await uploadSlow(link, tmp, item.data, { onChunk });
    else throw new InstallError(`cannot upload while the device is in state ${kind}`, 'state');
    // belt and suspenders, exactly like tools/install.py: re-check the temp file's md5 before the rename.
    const got = await md5sum(link, tmp, { kick });
    if (got !== item.md5) {
      await shell(link, `rm -f ${tmp}`, { kick });
      throw new InstallError(`md5 mismatch for ${item.remote}: device ${got}, expected ${item.md5}`, 'md5');
    }
    await shell(link, `chmod ${item.mode} ${tmp}; mv ${tmp} ${item.remote}; sync`, { kick });
    return { changed: true };
  });
}


function pidsEndingWith(psText, name) {
  const out = [];
  for (const line of psText.split('\n')) {
    const t = line.trimEnd();
    if (t.endsWith(name) || t.endsWith(`./${name}`) || t.endsWith(`/${name}`)) {
      const first = t.trim().split(/\s+/)[0];
      if (/^\d+$/.test(first)) out.push(first);
    }
  }
  return out;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Real-world timing (tools/takeover.py); tests override it (3rd / 4th argument of handover() / startOtd()) with small numbers.
export const REAL_TIMING = { handoverWaitMs: 9000, watchdogWaitMs: 2000, pollIntervalMs: 2000, pollAttempts: 10, startOtdWaitMs: 4000 };

/** Hantek program -> ownd, RAM only (tools/takeover.py switch_to_ownd). Throws InstallError if ownd already runs
 * or /own/otdog is missing (it must be uploaded first: see the bridge step of runInstall()). */
export async function handover(link, log, timing = REAL_TIMING) {
  if (link.flush) await log.run('flush', 'drain stale replies', () => link.flush());
  const psText = await log.run('ps (before handover)', 'ps', () => ps(link, { kick: false }));
  if (psText.includes('/own/ownd')) throw new InstallError('ownd is already running: nothing to hand over', 'state');
  const pids = { dsod: pidsEndingWith(psText, 'dsod'), 'dso.exe': pidsEndingWith(psText, 'dso.exe'), wdg: pidsEndingWith(psText, 'wdg'), otdog: pidsEndingWith(psText, 'otdog') };
  if (!pids.otdog.length) {
    const have = await log.run('check /own/otdog', `[ -x ${REMOTE_OWN}/otdog ]`, () => shell(link, `[ -x ${REMOTE_OWN}/otdog ] && echo yes`, { kick: false }));
    if (!have.includes('yes')) throw new InstallError(`${REMOTE_OWN}/otdog is missing: without it the hardware watchdog would not be fed. Upload the bridge files first.`, 'missing');
    const kill = pids.wdg.length ? `kill ${pids.wdg.join(' ')}; ` : '';
    // one shell command, no gap: the hardware watchdog resets the scope if nobody feeds it for ~15 s
    await log.run('wdg -> otdog', `${kill}/own/otdog &`, () => shell(link, `sh -c '${kill}${REMOTE_OWN}/otdog </dev/null >/dev/null 2>&1 &'`, { kick: false }));
    await sleep(timing.watchdogWaitMs);
  }
  const vend = [...pids.dsod, ...pids['dso.exe']];
  if (vend.length) {
    await log.run('stop vendor program, start ownd', 'kill dsod/dso.exe; /own/ownd &', () =>
      shell(link, `sh -c '(kill -9 ${pids.dsod.join(' ')}; sleep 1; kill -9 ${pids['dso.exe'].join(' ')}; sleep 2; ${REMOTE_OWN}/ownd) </dev/null >/dev/null 2>&1 &'`, { kick: false }));
  } else {
    await log.run('start ownd', `${REMOTE_OWN}/ownd &`, () => shell(link, `sh -c '${REMOTE_OWN}/ownd </dev/null >/dev/null 2>&1 &'`, { kick: false }));
  }
  await sleep(timing.handoverWaitMs);
  await log.run('ownd online?', 'echo (kick) + ps', async () => {
    if (link.flush) await link.flush();
    for (let i = 0; i < timing.pollAttempts; i++) {
      try {
        if (await echoProbe(link, { kick: true, timeoutMs: 2000, attempts: 2 })) {
          const text = await ps(link, { kick: true, timeoutMs: 3000 });
          if (classifyPs(text) === 'ownd') return;
        }
      } catch (e) { if (isPairingError(e)) throw e; /* keep polling */ }
      await sleep(timing.pollIntervalMs);
    }
    throw new InstallError('ownd did not come up within the wait: power-cycle the scope and run "Check" again.', 'timeout');
  });
}

/** ownd -> otd (tools/install.py RealDevice.start_otd): one command, then wait for otd to answer. */
export async function startOtd(link, log, timing = REAL_TIMING) {
  await log.run('stop ownd, start otd', `kill ownd; /own/otd ${OTD_ARGS} &`, () =>
    shell(link, `sh -c '(kill -9 $(pidof ownd); sleep 1; ${REMOTE_OWN}/otd ${OTD_ARGS} </dev/null >/tmp/otd.out 2>&1) </dev/null >/dev/null 2>&1 &'`, { kick: true }));
  await sleep(timing.startOtdWaitMs);
  await log.run('otd online?', 'ps', async () => {
    for (let i = 0; i < timing.pollAttempts; i++) {
      try {
        if (!(await echoProbe(link, { kick: true, timeoutMs: 2000, attempts: 2 }))) { await sleep(timing.pollIntervalMs); continue; }
        const text = await ps(link, { kick: true, timeoutMs: 3000 });
        if (classifyPs(text) === 'otd') return;
      } catch (e) { if (isPairingError(e)) throw e; /* keep polling */ }
      await sleep(timing.pollIntervalMs);
    }
    throw new InstallError('otd did not come up: power-cycle the scope (the boot chain or the vendor program returns) and run the installer again.', 'timeout');
  });
}


export async function installBoot(link, kick, runItem, log, { force = false } = {}) {
  requireIdentity(link);
  const run = await log.run('read run.sh', `cat ${REMOTE_RUN}`, () => readFile(link, REMOTE_RUN, { kick }));
  if (run.includes(REMOTE_BOOT)) {
    if (!(await exists(link, REMOTE_RUN_ORIG, { kick }))) {
      throw new InstallError(`${REMOTE_RUN_ORIG} is missing but run.sh was already replaced: restore it by hand first.`, 'inconsistent');
    }
    return { changed: false, reason: 'already calls /own/boot.sh' };
  }
  if (!(await exists(link, REMOTE_RUN_ORIG, { kick }))) {
    const current = await log.run('check run.sh is the vendor script', `md5sum ${REMOTE_RUN}`, () => md5sum(link, REMOTE_RUN, { kick }));
    if (current !== VENDOR_RUN_MD5 && !force) {
      throw new InstallError(`${REMOTE_RUN} is not the vendor script this project knows (md5 ${current}, expected ${VENDOR_RUN_MD5}). Refusing to use it as the fallback; use "force" only if you checked it yourself.`, 'unknown-vendor');
    }
    await log.run('save run.sh.orig', `cp ${REMOTE_RUN} ${REMOTE_RUN_ORIG}`, () => shell(link, `cp ${REMOTE_RUN} ${REMOTE_RUN_ORIG}; chmod 755 ${REMOTE_RUN_ORIG}; sync`, { kick }));
    const savedMd5 = await md5sum(link, REMOTE_RUN_ORIG, { kick });
    if (savedMd5 !== current) throw new InstallError('copy of the vendor start script failed: run.sh.orig does not match run.sh.', 'copy-failed');
  }
  await putVerified(link, kick === true ? 'otd' : 'ownd', kick, runItem, log);
  return { changed: true };
}


export async function uninstall(link, kick, log, { purge = false } = {}) {
  const done = [];
  if (await exists(link, REMOTE_RUN_ORIG, { kick })) {
    const run = await readFile(link, REMOTE_RUN, { kick });
    if (run.includes(REMOTE_BOOT)) {
      await log.run('restore run.sh', `cp ${REMOTE_RUN_ORIG} ${REMOTE_RUN}`, () => shell(link, `cp ${REMOTE_RUN_ORIG} ${REMOTE_RUN}; chmod 755 ${REMOTE_RUN}; sync`, { kick }));
      const a = await md5sum(link, REMOTE_RUN, { kick }), b = await md5sum(link, REMOTE_RUN_ORIG, { kick });
      if (a !== b) throw new InstallError('restoring /dso/run.sh failed: it does not match run.sh.orig afterwards.', 'restore-failed');
      done.push('run.sh');
    }
  } else {
    const run = await readFile(link, REMOTE_RUN, { kick });
    if (run.includes(REMOTE_BOOT)) throw new InstallError(`${REMOTE_RUN_ORIG} is missing but run.sh calls /own/boot.sh: refusing to continue. Restore it by hand (serial console, see docs/INSTALL.md section 6).`, 'inconsistent');
  }
  if (purge) {
    // Narrower than tools/install.py's --purge: this installer never creates /own/disable or touches rcS, so purge only removes files this module wrote.
    await log.run('purge /own', 'rm our files in /own', () =>
      shell(link, `rm -rf ${REMOTE_UI}; rm -f ${REMOTE_OWN}/otd ${REMOTE_OWN}/otd.prev ${REMOTE_OWN}/otdog ${REMOTE_OWN}/boot.sh ${REMOTE_OWN}/count`, { kick }));
    done.push('purge');
  }
  return done;
}


/** Install or update: bridge + handover if the vendor program runs, then every fast file, then start otd if ownd is the bridge. */
export async function runInstall(link, state, items, log, onChunk, timing = REAL_TIMING, { force = false } = {}) {
  let { kind, kick } = state;
  if (!['hantek', 'ownd', 'otd'].includes(kind)) {
    throw new InstallError(`cannot tell what runs on the scope (state ${kind}); power-cycle it and run "Check" again.`, 'state');
  }
  // identify before the first write; an unknown model stops here with nothing changed
  const ident = await identify(link, kick, log, { force });
  if (!ident.allowedEffective) throw refusal(ident, kind);
  items = { profile: profileItem(ident), ...items };                // the profile first: a new otd must never find the old or no profile
  if (kind === 'hantek') {
    await log.run('mkdir /own', `mkdir -p ${REMOTE_OWN}`, () => shell(link, `mkdir -p ${REMOTE_OWN}`, { kick: false }));
    for (const slot of BRIDGE_SLOTS) { if (items[slot]) await putVerified(link, 'hantek', false, items[slot], log, onChunk); }
    await handover(link, log, timing);
    kind = 'ownd'; kick = true;
  }
  if (!['ownd', 'otd'].includes(kind)) throw new InstallError('the scope is not talking to ownd or otd; cannot continue.', 'state');
  await log.run('mkdir /own /own/ui', `mkdir -p ${REMOTE_OWN} ${REMOTE_UI}`, () => shell(link, `mkdir -p ${REMOTE_OWN} ${REMOTE_UI}`, { kick }));
  let otdChanged = false;
  for (const slot of ['profile', ...FAST_SLOTS]) {
    const item = items[slot];
    if (!item) continue;
    const r = await putVerified(link, kind, kick, item, log, onChunk);
    if (slot === 'otd') otdChanged = r.changed;
  }
  const result = { steps: [], otdChanged, finalKind: kind, identity: ident };
  if (kind === 'ownd') { await startOtd(link, log, timing); result.steps.push('start_otd'); result.finalKind = 'otd'; }
  else if (otdChanged) result.steps.push('otd_changed');
  await checkWayBack(link, result.finalKind === 'otd' ? true : kick, log);
  return result;
}
