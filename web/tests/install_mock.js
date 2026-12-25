// Test double for the installer protocol: a fake WebUSB device with a tiny virtual filesystem and process
// state ('hantek' | 'ownd' | 'otd' | 'unknown'), driven by the exact shell command templates js/install/link.js
// and js/install/stateMachine.js produce (the allow list is closed and small by design, see link.js's header
// comment, so a template-matching interpreter is complete and exact here - no general shell is needed or wanted).
// The lower transport (open/claim/transferIn/transferOut, framing, the kick frame) is the same shape as
// js/sim.js's SimUsbDevice so the real UsbLink (js/usb.js) runs against it unmodified.
import { FrameParser, buildFrame, HEAD_DEBUG, HEAD_NORMAL, CMD_KICK } from '../js/frame.js';
import { md5hex } from '../js/install/md5.js';
import { SimPairing } from '../js/simpair.js';
import { DETECT_COMMANDS } from '../js/install/profile.js';
import { PROFILE_CASES } from './profile_cases.js';

const enc = new TextEncoder();
const dec = new TextDecoder();

function wordsEqual(a, b) { return a.length === b.length && a.every((v, i) => v === b[i]); }

export class InstallMockDevice {
  /**
   * opts:
   *  state: 'hantek' | 'ownd' | 'otd' | 'unknown' (initial process on the device)
   *  files: { '/own/otd': { data: Uint8Array } , ... } pre-existing files (md5 is computed from data)
   *  otdogExecutable: boolean (default true once state is not 'hantek'; for 'hantek' defaults to false unless given)
   *  weirdPs: a ps() text to answer instead of the normal one (unexpected / unparseable firmware state)
   *  claimFails: boolean - claimInterface() throws (simulates "Unable to claim interface", cdc_subset)
   *  neverAnswer: boolean - every request times out (no reply at all)
   *  failShellAfter: number - the n-th SHELL request (1-based) throws instead of answering (connection drop)
   *  failWriteAfter: number - the n-th WRITE_FILE (0x50) sub-request throws (connection drop mid transfer)
   *  corruptWriteOnce: boolean - the first successful file close silently stores one flipped byte (md5 mismatch;
   *                    self-heals on the next of the 3 upload rounds, like the real ownd_client.write_file)
   *  corruptAlways: boolean - every file close silently stores one flipped byte (an unrecoverable, permanent
   *                 md5 mismatch, so the upload exhausts its 3 rounds and fails outright)
   *  brokenHandover: boolean - the "start ownd" / "start otd" background commands never actually change the
   *                  process state (simulates ownd or otd crashing right after it was started)
   *  pairing: false (default: every command open) | true | { decision, decideAfterMs, fault, now, ... } (js/simpair.js): while the state is 'otd' the shell, file and quit
   *           commands are locked like on the scope (docs/host_api.md section 11) and PAIR / AUTH work. The vendor program and the bridge are never locked.
   *           this.pair is that gate: press(true | false) is the key at the scope, revokeAll() the entry of the System page.
   *  model: what the read-only identification commands of js/install/profile.js answer (the scope's own sys.inf, kernel, EEPROM options ...): undefined = our DSO5072P,
   *         an object { key: text | null } = those keys replaced (null: the command answers with nothing), 'unreadable' = every command answers with an error text.
   *         The shared cases are in profile_cases.js. this.identifyLog lists the identification commands asked.
   *  replyDelayMs: per-reply latency (default 2; raise to simulate the slow vendor shell visibly in a test)
   */
  constructor(opts = {}) {
    this.state = opts.state ?? 'otd';
    this.files = new Map();
    for (const [path, f] of Object.entries(opts.files ?? {})) this.files.set(path, new Uint8Array(f.data));
    this.otdogExecutable = opts.otdogExecutable;   // undefined = derive from whether /own/otdog is actually present
    this.weirdPs = opts.weirdPs ?? null;
    this.claimFails = !!opts.claimFails;
    this.neverAnswer = !!opts.neverAnswer;
    this.failShellAfter = opts.failShellAfter ?? 0;
    this.failWriteAfter = opts.failWriteAfter ?? 0;
    this.corruptWriteOnce = !!opts.corruptWriteOnce;
    this.corruptAlways = !!opts.corruptAlways;
    this.brokenHandover = !!opts.brokenHandover;
    this.replyDelayMs = opts.replyDelayMs ?? 2;
    this.modelTexts = opts.model === 'unreadable' ? Object.fromEntries(DETECT_COMMANDS.map(([k]) => [k, `sh: cannot open (${k})\n`])) : { ...PROFILE_CASES.base, ...(opts.model ?? {}) };
    this.identifyLog = [];
    this.pair = opts.pairing ? new SimPairing({ decideAfterMs: 20, gapMs: 0, ...(opts.pairing === true ? {} : opts.pairing) }) : null;
    this.shellCount = 0;
    this.writeCount = 0;
    this.writeTmp = new Map();       // path -> {chunks:[Uint8Array], checksum:number}
    this.log = [];                   // every shell line / write op, for assertions
    this.pendingHandover = null;     // set by the "wdg -> otdog" / "start ownd" shell lines, applied after a short delay

    this.vendorId = 0x049f; this.productId = 0x505a;
    this.usbVersionMajor = 2; this.usbVersionMinor = 0; this.deviceVersionMajor = 1; this.deviceVersionMinor = 0;
    this.deviceClass = 2; this.manufacturerName = 'Hantek'; this.productName = 'DSO5072P (mock)'; this.serialNumber = 'MOCK-0001';
    this.opened = false; this.configuration = null;
    this.parser = new FrameParser();
    this.held = []; this.ready = []; this.waiter = null;
    this._cfg = { configurationValue: 1, interfaces: [{ interfaceNumber: 0, claimed: false, alternates: [{ interfaceClass: 2, interfaceSubclass: 6, interfaceProtocol: 0,
      endpoints: [{ endpointNumber: 1, direction: 'in', type: 'bulk', packetSize: 512 }, { endpointNumber: 2, direction: 'out', type: 'bulk', packetSize: 512 }] }] }] };
  }

  // ---------- virtual filesystem helpers (for tests to set up / assert state) ----------
  setFile(path, data) { this.files.set(path, new Uint8Array(data)); }
  getFile(path) { return this.files.get(path) ?? null; }
  md5Of(path) { const f = this.files.get(path); return f ? md5hex(f) : null; }
  hasFinalFile(path) { return this.files.has(path); }
  hasTmpFile(path) { return this.files.has(`${path}.new`) || this.writeTmp.has(`${path}.new`); }

  // ---------- USBDevice-shaped transport (mirrors js/sim.js) ----------
  async open() { this.opened = true; }
  async close() { this.opened = false; }
  async selectConfiguration() { this.configuration = this._cfg; }
  async claimInterface(n) { if (this.claimFails) { const e = new Error('Unable to claim interface.'); e.name = 'NetworkError'; throw e; } this._cfg.interfaces[n].claimed = true; }
  async releaseInterface(n) { this._cfg.interfaces[n].claimed = false; }
  async clearHalt() {}

  async transferOut(ep, data) {
    if (ep !== 2) return { status: 'stall', bytesWritten: 0 };
    const bytes = new Uint8Array(data.buffer ? data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength) : data);
    for (const f of this.parser.push(bytes)) this._frame(f);
    return { status: 'ok', bytesWritten: bytes.length };
  }

  _frame(f) {
    if (!f.checksumOk) return;
    // the "reply held back until the next packet" quirk (docs/INSTALL.md troubleshooting: "replies come one
    // request late") only exists while otd/ownd's debug-head gadget driver is running; the vendor program has
    // no such quirk, so a kick:false request gets an immediate reply exactly as tools/hantek.py expects.
    const holdForKick = this.state === 'ownd' || this.state === 'otd';
    // The kick frame's own purpose here is only to push the held reply out (released below); it answers with
    // nothing of its own (none of this module's code ever reads a kick-ack). This matters for the detection probe
    // (js/install/link.js syncProbe): a kick-ack frame queued ahead of a reply that only now becomes available
    // after an earlier, differently-kicked probe would otherwise leave a one-reply lag that never catches up,
    // since every further request would add another such frame. Real otd/ownd is a single-slot "last reply"
    // buffer, not a growing queue; this keeps the mock's observable behaviour the same without that artifact.
    if (f.cmd === CMD_KICK) { this._release(); return; }
    this._release();
    if (this.neverAnswer) return;                 // the device never replies: every request times out
    let out, rcmd = f.cmd;
    try {
      if (this.pair && this.state === 'otd') ({ cmd: rcmd, out } = this.pair.handleFrame(f.head, f.cmd, f.payload, (h, c, p) => this._handle(h, c, p)));
      else out = this._handle(f.head, f.cmd, f.payload);
    } catch (e) { return; }   // a "connection drop" during handling: no reply, like a lost USB link
    if (out === null) return;
    const frame = buildFrame(f.head, rcmd | 0x80, out);
    if (holdForKick) this.held.push(frame); else this._deliver(frame);
  }

  _release() { const h = this.held; this.held = []; for (const fr of h) this._deliver(fr); }
  _deliver(frame) { setTimeout(() => { for (let o = 0; o < frame.length; o += 512) this.ready.push(frame.slice(o, o + 512)); this._wake(); }, this.replyDelayMs); }
  _wake() { if (this.waiter && this.ready.length) { const w = this.waiter; this.waiter = null; const c = this.ready.shift(); w({ status: 'ok', data: new DataView(c.buffer, c.byteOffset, c.byteLength) }); } }
  transferIn(ep) {
    if (ep !== 1) return Promise.resolve({ status: 'stall' });
    return new Promise((resolve) => { if (this.ready.length) { const c = this.ready.shift(); resolve({ status: 'ok', data: new DataView(c.buffer, c.byteOffset, c.byteLength) }); } else this.waiter = resolve; });
  }

  // ---------- command handling ----------
  _handle(head, cmd, p) {
    if (head === HEAD_NORMAL && cmd === 0x00) return p;                 // echo, any state
    if (head !== HEAD_DEBUG) return new Uint8Array(0);
    if (cmd === 0x11) return this._shell(dec.decode(p));                // SHELL
    if (cmd === 0x50) return this._writeFile(p);                        // WRITE_FILE
    return new Uint8Array(0);
  }

  _shell(line) {
    this.shellCount++;
    this.log.push(line);
    if (this.failShellAfter && this.shellCount >= this.failShellAfter) throw new Error('simulated connection drop');
    return enc.encode(this._runShell(line));
  }

  _runShell(line) {
    let m;
    for (const [key, cmd] of DETECT_COMMANDS) {            // the read-only identification commands (js/install/profile.js): canned answers of the model, never a write
      if (line === cmd) { this.identifyLog.push(key); return this.modelTexts[key] ?? ''; }
    }
    if (line === 'ps') return this.weirdPs ?? this._psText();
    if ((m = /^echo (\S+)$/.exec(line))) return `${m[1]}\n`;             // the request/reply sync marker (js/install/link.js syncProbe)
    if ((m = /^md5sum (\S+) 2>&1$/.exec(line))) { const h = this.md5Of(m[1]); return h ? `${h}  ${m[1]}\n` : `md5sum: ${m[1]}: No such file or directory\n`; }
    if ((m = /^\[ -e (\S+) \] && echo yes \|\| echo no$/.exec(line))) return this.files.has(m[1]) ? 'yes\n' : 'no\n';
    if ((m = /^\[ -x (\S+) \] && echo yes$/.exec(line))) {
      const present = this.otdogExecutable !== undefined ? this.otdogExecutable : this.files.has(m[1]);
      return present ? 'yes\n' : '';
    }
    if ((m = /^cat (\S+) 2>&1$/.exec(line))) { const f = this.files.get(m[1]); return f ? dec.decode(f) : `cat: can't open '${m[1]}': No such file or directory\n`; }
    if ((m = /^rm -f (\S+)$/.exec(line))) { this.files.delete(m[1]); this.writeTmp.delete(m[1]); return ''; }
    if ((m = /^mkdir -p (.+)$/.exec(line))) return '';
    if ((m = /^chmod (\d+) (\S+); mv (\S+) (\S+); sync$/.exec(line))) {
      const data = this.files.get(m[2]) ?? (this.writeTmp.get(m[2]) && this._finishedChunks(m[2]));
      if (data) this.files.set(m[4], data);
      this.files.delete(m[2]);
      return '';
    }
    if ((m = /^cp (\S+) (\S+); chmod \d+ \S+; sync$/.exec(line))) { const f = this.files.get(m[1]); if (f) this.files.set(m[2], f); return ''; }
    if ((m = /^rm -rf (\S+); rm -f (.+)$/.exec(line))) {
      for (const k of [...this.files.keys()]) if (k.startsWith(`${m[1]}/`)) this.files.delete(k);
      for (const p of m[2].split(' ')) this.files.delete(p);
      return '';
    }
    if ((m = /^printf "([^"]*)">>(\S+)$/.exec(line))) {
      const bytes = (m[1].match(/\\(\d{3})/g) || []).map((o) => parseInt(o.slice(1), 8));
      const cur = this.files.get(m[2]) ?? new Uint8Array(0);
      const next = new Uint8Array(cur.length + bytes.length);
      next.set(cur, 0); next.set(bytes, cur.length);
      this.files.set(m[2], next);
      return '';
    }
    if (/^sh -c '.*\/own\/otdog .*&'$/.test(line) || /^sh -c '.*&'$/.test(line)) return this._runBackground(line);
    return '';
  }

  _finishedChunks(tmp) { const t = this.writeTmp.get(tmp); if (!t) return null; const out = new Uint8Array(t.chunks.reduce((n, c) => n + c.length, 0)); let o = 0; for (const c of t.chunks) { out.set(c, o); o += c.length; } return out; }

  /** The handover / start_otd one-liners: applied after a short delay, like the real device booting a new program. */
  _runBackground(line) {
    const apply = () => {
      if (this.brokenHandover) return;      // simulates ownd / otd crashing right after it was started: state never changes
      if (line.includes('/own/otdog')) { /* wdg -> otdog: no visible process-state change here, watchdog only */ }
      else if (line.includes('/own/ownd')) this.state = 'ownd';
      else if (line.includes('/own/otd ')) this.state = 'otd';
    };
    setTimeout(apply, Math.max(5, this.replyDelayMs));
    return '';
  }

  _psText() {
    if (this.state === 'hantek') return '  PID USER       VSZ STAT COMMAND\n    1 root      1296 S    init\n  412 root     14120 S    /dso/dso.exe\n  413 root      2000 S    dsod\n  414 root       600 S    wdg\n';
    if (this.state === 'ownd') return '  PID USER       VSZ STAT COMMAND\n    1 root      1296 S    init\n  656 root       412 S    /own/ownd\n  657 root       400 S    /own/otdog\n';
    if (this.state === 'otd') return '  PID USER       VSZ STAT COMMAND\n    1 root      1296 S    init\n  655 root      2204 S    /own/otd -t 14\n  658 root       400 S    /own/otdog\n';
    return '  PID USER       VSZ STAT COMMAND\n    1 root      1296 S    init\n';
  }

  _writeFile(p) {
    this.writeCount++;
    if (this.failWriteAfter && this.writeCount >= this.failWriteAfter) throw new Error('simulated connection drop during transfer');
    const op = p[0];
    if (op === 0) { const remote = dec.decode(p.subarray(1)); this.writeTmp.set(remote, { chunks: [], checksum: 0, remote }); this.log.push(`WRITE create ${remote}`); return new Uint8Array(0); }
    if (op === 1) {
      const remote = [...this.writeTmp.keys()].pop();           // ownd_client protocol has one upload in flight at a time
      const t = this.writeTmp.get(remote);
      const part = p.subarray(1);
      t.chunks.push(Uint8Array.from(part));
      for (const b of part) t.checksum = (t.checksum + b) & 0xff;
      return new Uint8Array(0);
    }
    if (op === 2) {
      const remote = [...this.writeTmp.keys()].pop();
      const t = this.writeTmp.get(remote);
      const sentSum = p[1];
      if ((t.checksum & 0xff) !== sentSum) return Uint8Array.from([1]);     // the real device also refuses on a bad running sum
      let data = this._finishedChunks(remote);
      if (this.corruptAlways || this.corruptWriteOnce) { data = data.slice(); if (data.length) data[0] ^= 0xff; this.corruptWriteOnce = false; }
      this.files.set(remote, data);
      this.writeTmp.delete(remote);
      this.log.push(`WRITE close ${remote} (${data.length} B)`);
      return new Uint8Array(0);
    }
    return Uint8Array.from([1]);
  }
}
