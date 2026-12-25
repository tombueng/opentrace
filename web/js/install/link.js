// Raw commands of the installer protocol on a link (js/usb.js UsbLink, or the GatedLink of js/pairing.js around it), deliberately NOT through
// the guarded Scope (js/protocol.js): the installer needs shell write commands and the file-upload command (0x50), which protocol.js refuses.
// An otd with the shell lock (docs/host_api.md section 11) serves those only for a paired browser; GatedLink handles that (nothing here knows tokens).
// Every string sent to the device shell is built from fixed templates and the constants of manifest.js (or digits read back from the device's
// `ps`/`pidof`); no free-form user input. Mirrors tools/ownd_client.py, tools/run_on_scope.py and parts of tools/install.py / tools/takeover.py;
// keep them in step by hand.
import { HEAD_NORMAL, HEAD_DEBUG } from '../frame.js';
import { md5hex } from './md5.js';
import { isPairingError, isNotAuthorized } from '../pairing.js';

const CMD_ECHO = 0x00;
const CMD_SHELL = 0x11;
const CMD_WRITE_FILE = 0x50;   // ownd / otd only: 0x00 create <name>.new, 0x01 append a chunk, 0x02 close + 1-byte sum check

const enc = new TextEncoder();
const dec = new TextDecoder('utf-8', { fatal: false });

export class InstallProtocolError extends Error {
  constructor(message, kind = 'other') { super(message); this.name = 'InstallProtocolError'; this.kind = kind; }
}

// Real-world timeouts; web/tests/install_tests.js lowers them for scenarios that drop the connection.
export const TIMEOUTS = { shellMs: 8000, writeMs: 4000, slowShellMs: 5000, syncMs: 1500 };


/** Raw echo probe (HantekDSO.echo / ownctl.connect): true if the device answered with the same bytes. */
export async function echoProbe(link, { kick = false, timeoutMs = 1500, attempts = 1 } = {}) {
  const sent = Uint8Array.from([0, ...enc.encode('x')]);
  const r = await link.request(HEAD_NORMAL, CMD_ECHO, sent, { kick, timeoutMs, attempts });
  return r.length === sent.length && r.every((b, i) => b === sent[i]);
}

/** A shell command on the device (tools/ownd_client.shell / HantekDSO.shell). Always HEAD_DEBUG, both for otd/ownd and the vendor program. */
export async function shell(link, cmd, { kick = true, timeoutMs = TIMEOUTS.shellMs, attempts = 3 } = {}) {
  const r = await link.request(HEAD_DEBUG, CMD_SHELL, enc.encode(cmd), { kick, timeoutMs, attempts });
  return dec.decode(r);
}

export async function md5sum(link, path, opts) {
  const words = (await shell(link, `md5sum ${path} 2>&1`, opts)).trim().split(/\s+/);
  return words[0] && words[0].length === 32 && /^[0-9a-f]+$/.test(words[0]) ? words[0] : null;
}

export async function exists(link, path, opts) {
  return (await shell(link, `[ -e ${path} ] && echo yes || echo no`, opts)).trim() === 'yes';
}

export async function readFile(link, path, opts) {
  return shell(link, `cat ${path} 2>&1`, opts);
}

export async function ps(link, opts) { return shell(link, 'ps', opts); }


export function classifyPs(psText) {
  if (/(^|[\s/])dso\.exe\b/m.test(psText)) return 'hantek';
  if (/\/own\/otd\s+-t\b/.test(psText)) return 'otd';
  if (/\/own\/ownd\b/.test(psText)) return 'ownd';
  return 'unknown';
}

/** Request and reply must be in step (tools/install.py RealDevice._sync): a reply one request late (otd/ownd quirk without kick, docs/INSTALL.md)
 *  must not pass as fresh. Each try sends a different marker and accepts only an exact echo of it. */
async function syncProbe(link, kick, tries = 6) {
  for (let i = 0; i < tries; i++) {
    if (link.flush) await link.flush();     // drain anything still queued from an earlier, differently-synced attempt first
    const marker = `sync${Date.now().toString(36)}x${i}`;
    try {
      if ((await shell(link, `echo ${marker}`, { kick, timeoutMs: TIMEOUTS.syncMs, attempts: 1 })).trim() === marker) return true;
    } catch (e) { if (isPairingError(e)) throw e; /* otherwise try the next marker */ }
  }
  return false;
}

/** Finds out what is running on the scope and which `kick` setting its link needs (true for ownd/otd, false for the vendor program): tries both,
 *  synchronised first (syncProbe). Returns { kind, kick }. Throws InstallProtocolError('no-reply') if neither answers. */
export async function detectKind(link) {
  if (link.flush) await link.flush();
  for (const kick of [false, true]) {
    try {
      if (!(await syncProbe(link, kick))) continue;
      const text = await ps(link, { kick, timeoutMs: 4000, attempts: 3 });
      return { kind: classifyPs(text), kick };
    } catch (e) {
      // an otd with the shell lock refuses the probe command and this browser has no token (and the link may not ask): that refusal is itself the answer
      if (isNotAuthorized(e)) return { kind: 'otd', kick: true, locked: true };
      if (isPairingError(e)) throw e;
      /* otherwise try the other kick setting */
    }
  }
  throw new InstallProtocolError('The scope does not answer (neither as the vendor program nor as ownd/otd).', 'no-reply');
}


const WRITE_CHUNK = 4000;

/** Uploads `data` to `remote` over the fast link (ownd or otd): create, append WRITE_CHUNK pieces, close with a 1-byte sum check, confirm with
 *  the device's `md5sum`. Up to 3 whole rounds. onChunk(sent, total) is called after each chunk. */
export async function writeFileFast(link, remote, data, { onChunk = null, kick = true } = {}) {
  const want = md5hex(data);
  for (let round = 0; round < 3; round++) {
    const t0 = performance.now();
    const createReply = await link.request(HEAD_DEBUG, CMD_WRITE_FILE, Uint8Array.from([0, ...enc.encode(remote)]), { kick, timeoutMs: TIMEOUTS.writeMs });
    if (createReply.length) throw new InstallProtocolError(`creating ${remote} failed on the device`, 'write');
    let total = 0;
    for (let pos = 0; pos < data.length; pos += WRITE_CHUNK) {
      const part = data.subarray(pos, pos + WRITE_CHUNK);
      const r = await link.request(HEAD_DEBUG, CMD_WRITE_FILE, Uint8Array.from([1, ...part]), { kick, timeoutMs: TIMEOUTS.writeMs });
      if (r.length) throw new InstallProtocolError(`writing ${remote} failed on the device`, 'write');
      for (let i = 0; i < part.length; i++) total += part[i];
      total &= 0xffffffff;
      if (onChunk) onChunk(pos + part.length, data.length);
    }
    const closeReply = await link.request(HEAD_DEBUG, CMD_WRITE_FILE, Uint8Array.from([2, total & 255]), { kick, timeoutMs: TIMEOUTS.writeMs });
    if (closeReply.length) continue;                     // checksum did not match on the device: a whole new round
    const ms = performance.now() - t0;
    const gotMd5 = await md5sum(link, remote, { kick });
    if (gotMd5 === want) return { ms, round, md5: want };
  }
  throw new InstallProtocolError(`upload of ${remote} did not succeed after 3 rounds`, 'write');
}


const SLOW_CHUNK = 16;   // bytes per shell command (the command line itself must stay well under ~100 characters)

/**
 * Uploads small files (the bridge: ownd, otdog) while the Hantek program still runs, through its shell: one
 * `printf` with octal escapes per SLOW_CHUNK bytes (about 150 B/s). onChunk(sent, total) for a progress bar.
 */
export async function uploadSlow(link, remote, data, { onChunk = null } = {}) {
  await shell(link, `rm -f ${remote}`, { kick: false, timeoutMs: TIMEOUTS.slowShellMs });
  for (let pos = 0; pos < data.length; pos += SLOW_CHUNK) {
    const part = data.subarray(pos, pos + SLOW_CHUNK);
    const octal = Array.from(part, (b) => `\\${b.toString(8).padStart(3, '0')}`).join('');
    await shell(link, `printf "${octal}">>${remote}`, { kick: false, timeoutMs: TIMEOUTS.slowShellMs });
    if (onChunk) onChunk(pos + part.length, data.length);
  }
  const got = await md5sum(link, remote, { kick: false });
  const want = md5hex(data);
  if (got !== want) throw new InstallProtocolError(`slow upload of ${remote}: device md5 ${got}, expected ${want}`, 'write');
  return { md5: want };
}
