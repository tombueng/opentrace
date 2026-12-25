// Simulated scope for testing without hardware: a fake WebUSB device that speaks the otd link protocol, implementing the parts of the USBDevice API
// that usb.js uses. Behaviour of the link: answers are held back until the next packet (kick), commands closer than 100 ms are dropped,
// replies carry the framing checksum.

import { FrameParser, buildFrame, HEAD_DEBUG, CMD_KICK } from './frame.js';
import { SAMPLES } from './protocol.js';
import { SIM_SOURCES, findCrossing } from './simsources.js';
import { VB_VOLTS, TRIG_INDEX, samplePeriodNs } from './frames.js';
import { SimFront } from './simfront.js';
import { SimPairing } from './simpair.js';
import { renderSimScreen } from './simscreen.js';
import { rleEncode, SCREEN_PIXELS } from './screenshot.js';
import { plan as hzPlan, limitsOf, startOf, spanOf, rescale as hzRescale, stepOf as hzStep, HOLD_MIN, HOLD_MAX, HOLD_DEFAULT } from './horizontal.js';

export const SIM_PROBE = 10;  // the probe 'attached' to the simulated inputs (signals are defined at its tip); the scope assumes 10x too

const enc = new TextEncoder();

export const SIM_SHELL = {
  'uname -a': 'Linux dso-lab 3.2.35 #2 PREEMPT Tue Mar 5 10:11:12 CET 2013 armv5tejl GNU/Linux\n',
  'uptime': ' 10:42:07 up 1:23, load average: 0.31, 0.22, 0.18\n',
  'cat /proc/loadavg': '0.31 0.22 0.18 2/58 1042\n',
  'free': '             total       used       free     shared    buffers\nMem:         62108      41224      20884          0       2316\n',
  'df': 'Filesystem           1K-blocks      Used Available Use% Mounted on\n/dev/mtdblock3           65536     21340     44196  33% /dso\n/dev/mtdblock4           16384      2210     14174  14% /own\ntmpfs                    31052       112     30940   1% /tmp\n',
  'ps': '  PID USER       VSZ STAT COMMAND\n    1 root      1296 S    init\n  412 root     14120 S    /dso/dso.exe\n  655 root      2204 S    /own/otd -t 14\n  656 root       412 S    /own/otdog\n',
  'dmesg | tail -n 60': '<6>usb 1-1: new high-speed USB device number 2 using ehci-hcd\n<6>usb0: register \'cdc_subset\' at usb-1-1, Simple CDC Ethernet, 02:1a:11:fe:23:45\n<6>eth0: link up, IP 192.168.7.2, host dso-lab\n',
  'ls -l /own /own/ui': 'drwxr-xr-x    2 root     root          4096 Dec  2 09:10 log\n-rwxr-xr-x    1 root     root         88212 Dec  2 09:00 otd\n-rwxr-xr-x    1 root     root          6120 Dec  2 09:00 otdog\ndrwxr-xr-x    2 root     root          4096 Dec  2 09:00 ui\n',
  'cat /sys.inf': '[DST type]\ndst1202b\n[soft version]\n3.40.0(130717.0)\n[fpga version]\n0x8103\n[serial]\nSN: DSO5072P1234567\n',
  'cat /proc/mtd': 'dev:    size   erasesize  name\nmtd0: 00100000 00020000 "boot"\nmtd3: 04000000 00020000 "dso"\n',
  'cat /proc/uptime': '5012.33 4800.10\n',
  'cat /own/count': '0\n',
  'cat /own/ui/settings.cfg': 'timebase=14\nbacklight=80\n',
  'cat /own/ui/keys.cfg': 'cat: can\'t open \'/own/ui/keys.cfg\': No such file or directory\n',
  'cat /tmp/otd.keys': '',
  'cat /proc/version': 'Linux version 3.2.35 (build@host) (gcc 4.4.1) #2 PREEMPT Tue Mar 5 10:11:12 CET 2013\n',
  'ls -l /own/otd /own/otd.prev': '-rwxr-xr-x    1 root     root         88212 Dec  2 09:00 /own/otd\n-rwxr-xr-x    1 root     root         86100 Nov 30 18:00 /own/otd.prev\n',
  'md5sum /own/otd': '0123456789abcdef0123456789abcdef  /own/otd\n',
  'ls -l /param/sav': 'total 8\n-rw-r--r--    1 root     root          1024 Jan  1  2013 chk1kb_091023\n-rw-r--r--    1 root     root           256 Jan  1  2013 setting.sav\n',
  'tail -n 20 /own/log/measure.csv': '123456,10000000,6000,2121,3,1000000,4800,2400,0\n',
  'cat /proc/cmdline': 'noinitrd ubi.mtd=3 root=ubi0:rootfs rootfstype=ubifs init=/linuxrc console=ttySAC0 mem=64M\n',
  'cat /proc/cpuinfo': 'Processor\t: ARM926EJ-S rev 5 (v5l)\nBogoMIPS\t: 198.45\nFeatures\t: swp half fastmult edsp java \nCPU architecture: 5TEJ\n\nHardware\t: SMDK2416\nRevision\t: 0000\nSerial\t\t: 0000000000000000\n',
  'head -n 8 /proc/meminfo': 'MemTotal:          59152 kB\nMemFree:           39912 kB\nBuffers:               0 kB\nCached:             3596 kB\n',
  'cat /sys/class/mtd/mtd0/type /sys/class/mtd/mtd1/type /sys/class/mtd/mtd2/type /sys/class/mtd/mtd3/type /sys/class/mtd/mtd4/type /sys/class/mtd/mtd5/type /sys/class/mtd/mtd6/type /sys/class/mtd/mtd7/type': 'nand\nnand\nnand\nnand\nnand\n',
  'cat /proc/partitions': 'major minor  #blocks  name\n  31        0       1024 mtdblock0\n',
  'cat /proc/mounts': 'rootfs / rootfs rw 0 0\nubi0:rootfs / ubifs rw,relatime 0 0\ntmpfs /tmp tmpfs rw,relatime 0 0\n',
  'cat /proc/modules': 'fpga_ctl 1029 1 - Live 0xbf00c000 (O)\n',
  'cat /sys/class/graphics/fb0/bits_per_pixel': '16\n',
  'cat /sys/class/graphics/fb0/virtual_size': '800,480\n',
  'cat /sys/class/graphics/fb0/stride': '1600\n',
  'cat /sys/class/graphics/fb0/name': 'dso-lcd\n',
  'cat /sys/class/graphics/fb0/modes': 'U:800x480p-0\n',
  'ls -l /dn.rbf /keyprotocol.inf /protocol.inf': '-rw-r--r--    1 root     root        149738 Mar  7  2013 /dn.rbf\n-rw-r--r--    1 root     root           939 Mar  7  2013 /keyprotocol.inf\n-rw-r--r--    1 root     root          3598 Mar  7  2013 /protocol.inf\n',
  'md5sum /dn.rbf /keyprotocol.inf /protocol.inf': 'd8529f881035df716a76a92a2b723c7a  /dn.rbf\n5267feef9cbab948591fcb509294b9da  /keyprotocol.inf\n8b362d82ee0e4282e55c256a37bcaa89  /protocol.inf\n',
  'cat /i2c.log': '\u0000\u0000\u0000\n[serial number]SIM-DSO5072P-0001\n[operation time]2013-11-22 11:43:17\n[operator]hantek\u0000\u0000\n[pcb]101\n[lcd]3\n[front]3\n[usb]0\n[touch]0\n[net]0\n[iso]0\n[buf]1\n[sd]0\n[vei]0\n[dds]0\n[key]0\n[bw]200\n',
};

const HIST_CAP = 512;
function wr(len) { const b = new Uint8Array(len); return [b, new DataView(b.buffer)]; }

export class SimScope {
  /** opts: source (name in SIM_SOURCES, default 'sine'), timebase, noise (counts, default 0.7), dropAcquire,
   *  pairing: false (default: every command open) | true | { decision, decideAfterMs, fault, ... } (js/simpair.js): the shell, file and quit commands are
   *  locked like on the scope, and PAIR / AUTH work. this.pair is that gate (press(true | false) is the key at the scope). */
  constructor(opts = {}) {
    this.pair = opts.pairing ? new SimPairing({ now: opts.now, ...(opts.pairing === true ? {} : opts.pairing) }) : null;
    this.t0 = performance.now();
    this.records = 1000;
    this.noAnswer = false;
    this.dropAcquire = opts.dropAcquire ?? false;
    this.noise = opts.noise ?? 0.7;
    this.drift = opts.drift ?? 0;
    this.seed = (opts.seed ?? 12345) >>> 0;
    this.cfg = { tb: 15, slope: 0, level: 0, sens: 0x39c0, auto: 1, mode: 0, ttype: 0, pneg: 0, pwhen: 2, pns: 1000, hold: HOLD_DEFAULT };
    this.hz = { position: 0, zoom: 0 };                        // horizontal position (samples) and zoom index of the display window (js/horizontal.js): a display setting
    this.front = new SimFront({ mode: opts.gate ?? 'open', now: opts.now ?? (() => performance.now()) });   // the vertical stage: ranges, coupling, relay quota, gate
    this.singleDone = false; this.frozen = null; this.lastTriggered = true;
    this.stats = [{ pp: 0, rms: 0 }, { pp: 0, rms: 0 }];
    this.configs = [];
    this.ring = [];                                             // the device history: the newest records (oldest first), at most HIST_CAP
    this.histTotal = 0;
    this.setSource(opts.source ?? 'sine', true);
    if (opts.timebase !== undefined) this.cfg.tb = opts.timebase;
  }

  /** Simulator control (not a link command): change the signal source; with applySetup also its suggested time base and V/div. */
  setSource(name, applySetup = false) {
    const def = SIM_SOURCES[name];
    if (!def) throw new Error(`unknown simulator source ${name}`);
    this.sourceName = name; this.def = def; this.src = def.build(); this.frozen = null; this.singleDone = false;
    if (applySetup) {
      this.cfg.tb = def.tb; this.cfg.slope = def.slope; this.cfg.mode = 0; this.cfg.auto = 1;
      const f = this.front;                                   // the range the source suggests: V/div as shown = range at the input x the attached probe
      f.vb = def.vdiv.map((v) => Math.max(0, VB_VOLTS.findIndex((x) => Math.abs(x * SIM_PROBE - v) < 1e-9)));
      f.pos = [0, 0]; f.couple = [0, 0]; f.bw = [0, 0]; f.inv = [0, 0]; f.on = [1, 1]; f.probe = [1, 1];
      this.cfg.level = Math.round(def.level / this.vpc(0));
    }
  }

  get samplePeriodNs() { return samplePeriodNs(this.cfg.tb); }
  get vert() { const f = this.front; return f.vb.map((vb, k) => ({ vb, probe: f.probe[k] })); }
  vpc(k) { return this.front.uvPerCount(k) * 1e-6; }                      // volts per count as the scope shows it (range x the probe factor it assumes)
  vpcPhys(k) { return this.front.inputVpc(k) * SIM_PROBE; }               // volts per count of the signal as it really is at the probe tip
  get stateCode() { return this.cfg.mode === 0 ? 0 : this.cfg.mode === 1 ? 1 : this.singleDone ? 3 : 2; }
  rnd() { this.seed = (Math.imul(this.seed, 1664525) + 1013904223) >>> 0; return this.seed / 4294967296; }
  gauss() { return (this.rnd() + this.rnd() + this.rnd() + this.rnd() - 2) * 1.7; }

  /** CONFIG as the firmware validates it (config.c cfg_apply_payload): 0 ok, 1 a value is refused and nothing changes. */
  config(p) {
    if (p.length < 8) return 1;
    const v = new DataView(p.buffer, p.byteOffset, p.byteLength);
    const c = this.cfg;
    const tb = p[0] === 0xff ? c.tb : p[0], slope = p[1] === 0xff ? c.slope : p[1];
    const lv = v.getInt16(2, true), levelValid = lv !== 0x7fff;
    const auto = p[6] === 0xff ? c.auto : p[6], mode = p[7] === 0xff ? c.mode : p[7];
    const ttype = p.length >= 13 && p[12] !== 0xff ? p[12] : c.ttype, pneg = p.length >= 14 && p[13] !== 0xff ? p[13] : c.pneg, pwhen = p.length >= 15 && p[14] !== 0xff ? p[14] : c.pwhen;
    let pns = p.length >= 19 ? v.getUint32(15, true) : 0xffffffff; if (pns === 0xffffffff) pns = c.pns;
    let hold = p.length >= 41 ? v.getUint32(37, true) : 0xffffffff; if (hold === 0xffffffff) hold = c.hold;
    if (hold < HOLD_MIN || hold > HOLD_MAX) return 1;
    if (tb < 9 || tb > 31 || slope > 1 || auto > 1 || mode > 2) return 1;
    if ((ttype !== 0 && ttype !== 1 && ttype !== 4) || pneg > 1 || pwhen > 3 || pns < 20 || pns > 4000000000) return 1;
    if (levelValid && (lv < -1000 || lv > 1000)) return 1;
    const levelOnly = p[7] === 0xff && tb === c.tb && slope === c.slope && auto === c.auto && ttype === c.ttype && pneg === c.pneg && pwhen === c.pwhen && pns === c.pns && hold === c.hold;
    const changed = tb !== c.tb || slope !== c.slope || levelValid || auto !== c.auto || ttype !== c.ttype || pneg !== c.pneg || pwhen !== c.pwhen || pns !== c.pns || hold !== c.hold;
    const keepDone = levelOnly && this.singleDone;
    if (tb !== c.tb) this.hz.position = hzRescale(this.hz.position, c.tb, tb, this.hz.zoom);          // the position is kept in time
    Object.assign(c, { tb, slope, auto, mode, ttype, pneg, pwhen, pns, hold });
    if (levelValid) c.level = lv;
    if (changed || p[7] !== 0xff) { this.frozen = null; this.singleDone = false; }
    if (keepDone) this.singleDone = true;
    this.configs.push(Uint8Array.from(p));
    return 0;
  }

  status() {
    const [b, v] = wr(318), c = this.cfg;
    b[0] = this.stateCode; b[1] = (this.lastTriggered ? 1 : 0) | 8 | 4;
    b[312] = 0; b[313] = 1;                                                                // device profile block (offset 312): state 0, reason 1 = simulator (no device to protect)
    b[2] = c.tb; b[3] = c.slope; v.setInt16(4, c.level, true); v.setUint16(6, c.sens, true); b[8] = c.auto; b[9] = c.mode;
    v.setUint32(10, 0, true); v.setUint32(14, 3, true); b[18] = 80;
    v.setUint32(19, 48, true); v.setUint32(23, this.records, true); v.setUint32(27, this.samplePeriodNs, true);
    v.setUint16(31, 0x0040, true); v.setUint16(33, 0x5500, true);
    for (let k = 0; k < 2; k++) {
      const a = 35 + 13 * k, f = this.src.nominal.freq[k], sh = this.src.nominal.shape[k];
      const mhz = this.lastTriggered ? Math.round(f * 1000) : 0;
      v.setUint32(a, mhz >>> 0, true); v.setUint32(a + 4, Math.floor(mhz / 4294967296), true);
      v.setInt16(a + 8, this.stats[k].pp, true); v.setUint16(a + 10, Math.round(this.stats[k].rms * 100), true); b[a + 12] = sh;
      const q = 61 + 10 * k;
      v.setUint32(q, 80, true); v.setUint16(q + 4, 12, true); b[q + 6] = 10; b[q + 7] = 4; v.setUint16(q + 8, 0, true);
    }
    b[87] = 80;
    b[99] = c.ttype; b[100] = c.pneg; b[101] = c.pwhen; v.setUint32(102, c.pns, true);
    v.setUint16(110, 12, true); v.setUint16(112, 512, true);
    v.setUint32(130, 2100, true); v.setUint32(134, 2100, true); v.setUint32(142, 20800, true);
    v.setUint32(154, 4800, true); v.setUint16(158, 120, true);
    v.setUint32(160, 2100, true); v.setUint32(164, 2000, true); v.setUint32(168, 2600, true);
    this.front.fillStatus(b, v);
    v.setInt16(301, this.hz.position, true); b[303] = this.hz.zoom; v.setUint16(304, spanOf(this.hz.zoom), true); v.setUint16(306, startOf(this.hz.position, this.hz.zoom), true); v.setUint32(308, c.hold, true);
    return b;
  }

  /** UI_KEY: the horizontal position knob (HZ-PSUB 37, HZ-PADD 38, press HZ-PZERO 39) moves and resets the display window like the firmware does when no stored record is shown; every other key is the front end's. */
  key(idx) {
    if (idx === 37 || idx === 38) { const r = hzPlan(this.hz, { position: Math.max(limitsOf(this.hz.zoom).min, Math.min(limitsOf(this.hz.zoom).max, this.hz.position + (idx === 38 ? 1 : -1) * hzStep(this.hz.zoom))) }); this.hz.position = r.position; return 0; }
    if (idx === 39) { this.hz.position = 0; return 0; }
    return this.front.key(idx);
  }

  /** CURSOR (0x77) ops 5 get, 6 set [6, position i16, zoom u8], 7 position 0: the horizontal position of the display, as the firmware answers it (result first, 28 bytes; 1 = out of range). */
  horizontal(p) {
    const op = p[0];
    if (op === 6) {
      if (p.length < 4) return Uint8Array.of(1);
      const pv = new DataView(p.buffer, p.byteOffset, p.byteLength), pos = pv.getInt16(1, true);
      const r = hzPlan(this.hz, { position: pos === 0x7fff ? undefined : pos, zoom: p[3] === 0xff ? undefined : p[3] });
      if (!r.ok) return Uint8Array.of(1);
      this.hz.position = r.position; this.hz.zoom = r.zoom;
    } else if (op === 7) this.hz.position = 0;
    else if (op !== 5) return Uint8Array.of(3);
    const [b, v] = wr(28), { min, max } = limitsOf(this.hz.zoom), per = this.samplePeriodNs;
    v.setInt16(1, this.hz.position, true); b[3] = this.hz.zoom; v.setUint16(4, spanOf(this.hz.zoom), true); v.setUint16(6, startOf(this.hz.position, this.hz.zoom), true);
    v.setInt16(8, min, true); v.setInt16(10, max, true); v.setUint32(12, per, true); v.setBigInt64(16, BigInt(this.hz.position * per), true); v.setUint32(24, this.cfg.hold, true);
    return b;
  }

  /** One ACQUIRE reply: a new record, the held record (STOP, single done), or a timeout reply (normal mode and nothing to trigger on). */
  acquire() {
    const n = SAMPLES, c = this.cfg;
    if (this.frozen && (c.mode === 1 || (c.mode === 2 && this.singleDone))) return this.frozen;
    const dt = this.samplePeriodNs * 1e-9, T = this.src.period, rising = c.slope === 0;
    const f = this.front;
    if (this.src.nextRecord) this.src.nextRecord(dt);
    // the trigger compares the counts of CH1 as the front end delivers them: level in counts minus the position, times the volts per count at the tip;
    // invert turns the slope, AC coupling adds the mean of the signal back (the source is defined with its DC part)
    let lv = (c.level - f.pos[0]) * this.vpcPhys(0) * (f.inv[0] ? -1 : 1);
    if (f.couple[0] === 1) { let m = 0; for (let i = 0; i < 64; i++) m += this.src.f1(i / 64 * this.src.period); lv += m / 64; }
    let uc = findCrossing(this.src, f.inv[0] ? !rising : rising, lv, () => this.rnd());
    const triggered = uc !== null;
    if (!triggered) {
      if (!c.auto) { const [t, tv] = wr(3); t[0] = 1; tv.setUint16(1, 0x0000, true); this.lastTriggered = false; return t; }
      uc = this.rnd() * T;
    }
    const e = triggered ? this.rnd() * dt : 0;
    const [b, v] = wr(12 + 2 * n);
    b[0] = 0; v.setUint16(1, triggered ? 0x0040 : 0x0000, true); v.setUint16(3, n, true); v.setUint16(5, 0, true); b[7] = 0; v.setUint32(8, this.records++, true);
    const fn = [this.src.f1, this.src.f2];
    const gain = this.drift ? 1 + this.drift * Math.sin((performance.now() - this.t0) / 1000 * 2 * Math.PI / 24) : 1;   // optional slow amplitude drift (a demo for the trend view)
    const mm = [[127, -128, 0, 0], [127, -128, 0, 0]];
    for (let k = 0; k < 2; k++) {
      const m = mm[k], volts = new Float64Array(n);
      for (let i = 0; i < n; i++) volts[i] = fn[k](((((uc + (i - TRIG_INDEX) * dt + e) % T) + T) % T)) * gain;
      const x = f.transform(k, volts, SIM_PROBE, this.samplePeriodNs);          // gain of the range, coupling, invert, bandwidth limit, position
      for (let i = 0; i < n; i++) {
        const q = Math.max(-128, Math.min(127, Math.round(x[i] + (this.noise ? this.noise * this.gauss() : 0))));       // the ADC clips at -128 / +127
        b[12 + k * n + i] = q & 255;
        if (q < m[0]) m[0] = q; if (q > m[1]) m[1] = q; m[2] += q; m[3] += q * q;
      }
      const mean = m[2] / n;
      this.stats[k] = { pp: m[1] - m[0], rms: Math.sqrt(Math.max(0, m[3] / n - mean * mean)) };
    }
    this.lastTriggered = triggered;
    this.remember(b, triggered);
    if (c.mode === 2) this.singleDone = true;
    if (c.mode !== 0) this.frozen = b;
    return b;
  }

  remember(b, triggered) {
    this.ring.push({ b, seq: this.records - 1, t: Math.round(performance.now() - this.t0), tb: this.cfg.tb, slope: this.cfg.slope, level: this.cfg.level, triggered, period: this.samplePeriodNs });
    if (this.ring.length > HIST_CAP) this.ring.shift();
    this.histTotal++;
  }
  /** HISTORY (0x75) as the device service answers it; only the read operations (the web app never sends the others). */
  history(p) {
    const n = this.ring.length;
    if (p[0] === 0) {
      const [b, v] = wr(29);
      v.setUint16(1, n, true); v.setUint16(3, HIST_CAP, true); v.setUint32(5, n ? this.ring[n - 1].seq : 0, true); v.setUint32(9, this.histTotal, true); b[15] = 1;
      return b;
    }
    const pv = new DataView(p.buffer, p.byteOffset, p.byteLength), pos = pv.getUint16(1, true);
    if (!n) return Uint8Array.from([2]);
    if (pos < 1 || pos > n) return Uint8Array.from([1]);
    const e = this.ring[pos - 1];
    if (p[0] === 2) {
      const [b, v] = wr(61);
      v.setUint16(1, pos, true); v.setUint32(3, e.seq, true); v.setUint32(7, e.seq, true); v.setUint32(11, e.t, true); v.setUint32(15, Math.max(0, Math.round(performance.now() - this.t0) - e.t), true);
      v.setUint16(19, e.triggered ? 0x40 : 0, true); v.setUint16(21, SAMPLES, true); b[30] = e.tb; b[31] = e.slope; v.setInt16(32, e.level, true); v.setUint32(44, e.period, true);
      return b;
    }
    if (p[0] === 3) {
      const ch = p[3], off = pv.getUint16(4, true), cnt = pv.getUint16(6, true);
      if (off + cnt > SAMPLES) return Uint8Array.from([3]);
      const out = new Uint8Array(8 + cnt); out.set(e.b.subarray(12 + ch * SAMPLES + off, 12 + ch * SAMPLES + off + cnt), 8);
      return out;
    }
    return Uint8Array.from([3]);
  }

  logInfo() {
    const [b, v] = wr(44);
    b[1] = 1; v.setUint32(2, 1000, true); v.setUint32(6, 10000, true); v.setUint32(10, 1048576, true); v.setUint32(14, 1742, true);
    v.setUint32(22, 36, true); v.setUint32(26, 3, true); v.setUint32(40, 5000000, true);
    return b;
  }

  /** SCREEN (0x66) as the firmware answers it (target/otd/link.c do_screenshot): [offset u32][count u16][flags u8]; offset 0 freezes a picture (here: the plain simulated one, js/simscreen.js),
   *  the next requests read pieces of it. Reply [0][total u32][bytes]; 2 offset beyond the picture, 3 no frozen picture of this kind. */
  screen(p) {
    const v = new DataView(p.buffer, p.byteOffset, p.byteLength);
    const off = p.length >= 4 ? v.getUint32(0, true) : 0, flags = p.length >= 7 ? p[6] : 0;
    let cnt = p.length >= 6 ? v.getUint16(4, true) : 60000;
    if (this.noScreen) return Uint8Array.of(1);                                         // a firmware that cannot (tests of the old answer)
    if (cnt > 60000) cnt = 60000;
    if (off === 0) {
      const px = renderSimScreen(this), le = new Uint8Array(SCREEN_PIXELS * 2);
      for (let i = 0; i < SCREEN_PIXELS; i++) { le[2 * i] = px[i] & 255; le[2 * i + 1] = px[i] >> 8; }
      this.shot = { rle: flags & 1, data: flags & 1 ? rleEncode(px) : le, t: performance.now() };
      this.screens = (this.screens || 0) + 1;
    } else if (!this.shot || this.shot.rle !== (flags & 1)) return Uint8Array.of(3);
    const d = this.shot.data;
    if (off > d.length) return Uint8Array.of(2);
    cnt = Math.min(cnt, d.length - off);
    const [b, bv] = wr(5 + cnt);
    bv.setUint32(1, d.length, true); b.set(d.subarray(off, off + cnt), 5);
    return b;
  }

  /** One frame: { cmd, out } with the command number the reply carries (that of the request inside an AUTH frame) and the reply payload (null: no answer). */
  handleFrame(head, cmd, p) {
    if (!this.pair) return { cmd, out: this.handle(head, cmd, p) };
    return this.pair.handleFrame(head, cmd, p, (h, c, q) => this.handle(h, c, q));
  }

  /** Reply payload for a request, or null for "no answer". */
  handle(head, cmd, p) {
    if (head === 0x53 && cmd === 0x00) return p;
    if (head !== HEAD_DEBUG) return new Uint8Array(0);
    switch (cmd) {
      case 0x70: return Uint8Array.from([this.config(p)]);
      case 0x71: return this.status();
      case 0x61: { const v = p[0] === 0x13 ? 0x8103 : 0x0040; return Uint8Array.from([v & 255, v >> 8]); }
      case 0x62:
        if (this.dropAcquire) return null;
        return this.acquire();
      case 0x76: {
        if (p[0] === 0) return this.logInfo();
        const row = enc.encode('t_ms,f1_mhz,pp1_mv,rms1_mv,mean1_mv,f2_mhz,pp2_mv,rms2_mv,mean2_mv\n');
        const out = new Uint8Array(9 + row.length); new DataView(out.buffer).setUint32(1, row.length, true); out.set(row, 9); return out;
      }
      case 0x75: return this.history(p);
      case 0x77: return this.horizontal(p);
      case 0x7c: return this.front.afe(p);
      case 0x66: return this.screen(p);
      case 0x72: return Uint8Array.of(this.key(p.length >= 2 ? p[0] | (p[1] << 8) : -1));
      case 0x11: {
        const line = new TextDecoder().decode(p);
        return enc.encode(SIM_SHELL[line] ?? `sh: ${line.split(' ')[0]}: not found\n`);
      }
      default: return new Uint8Array(0);
    }
  }
}

/** Fake USBDevice. opts: gapMs (drop commands closer than this, 100; 0 = off), needKick (hold replies back), dropReplies (n replies to lose). */
export class SimUsbDevice {
  constructor(opts = {}) {
    this.scope = opts.scope ?? new SimScope(opts);
    this.gapMs = opts.gapMs ?? 100;
    this.needKick = opts.needKick ?? true;
    this.dropReplies = opts.dropReplies ?? 0;
    this.corruptReplies = opts.corruptReplies ?? 0;
    this.replyDelayMs = opts.replyDelayMs ?? 5;
    this.vendorId = 0x049f; this.productId = 0x505a;
    this.usbVersionMajor = 2; this.usbVersionMinor = 0; this.deviceVersionMajor = 1; this.deviceVersionMinor = 0;
    this.deviceClass = 2; this.manufacturerName = 'Hantek'; this.productName = 'DSO5072P (simulated)';
    this.serialNumber = 'SIM-DSO5072P-0001';
    this.opened = false; this.configuration = null;
    this.parser = new FrameParser();
    this.held = [];
    this.ready = [];
    this.waiter = null;
    this.lastCmdAt = -1e9;
    this.log = [];           // every request the simulated scope received (cmd numbers), for tests
    this.droppedByGap = 0;
    this._cfg = { configurationValue: 1, interfaces: [{ interfaceNumber: 0, claimed: false, alternates: [{ interfaceClass: 2, interfaceSubclass: 6, interfaceProtocol: 0,
      endpoints: [{ endpointNumber: 1, direction: 'in', type: 'bulk', packetSize: 512 }, { endpointNumber: 2, direction: 'out', type: 'bulk', packetSize: 512 }] }] }] };
  }

  async open() { this.opened = true; }
  async close() { this.opened = false; }
  async selectConfiguration() { this.configuration = this._cfg; }
  async claimInterface(n) { this._cfg.interfaces[n].claimed = true; }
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
    const now = performance.now();
    if (f.cmd === CMD_KICK) {
      this._release();
      this._deliver(buildFrame(f.head, CMD_KICK | 0x80));
      return;
    }
    this._release();
    if (this.gapMs && now - this.lastCmdAt < this.gapMs) { this.droppedByGap++; this.lastCmdAt = now; return; }
    this.lastCmdAt = now;
    this.log.push(f.cmd);
    const { cmd: rcmd, out } = this.scope.handleFrame(f.head, f.cmd, f.payload);
    if (out === null) return;
    if (this.dropReplies > 0) { this.dropReplies--; return; }
    let frame = buildFrame(f.head, rcmd | 0x80, out);
    if (this.corruptReplies > 0) { this.corruptReplies--; frame = frame.slice(); frame[frame.length - 1] ^= 0xff; }
    if (this.needKick) this.held.push(frame); else this._deliver(frame);
  }

  _release() { const h = this.held; this.held = []; for (const fr of h) this._deliver(fr); }

  _deliver(frame) {
    // split into 512-byte USB packets like the real endpoint; the host reads them as it likes
    setTimeout(() => {
      for (let o = 0; o < frame.length; o += 512) this.ready.push(frame.slice(o, o + 512));
      this._wake();
    }, this.replyDelayMs);
  }

  _wake() {
    if (this.waiter && this.ready.length) {
      const w = this.waiter; this.waiter = null;
      const c = this.ready.shift();
      w({ status: 'ok', data: new DataView(c.buffer, c.byteOffset, c.byteLength) });
    }
  }

  transferIn(ep) {
    if (ep !== 1) return Promise.resolve({ status: 'stall' });
    return new Promise((resolve) => {
      if (this.ready.length) {
        const c = this.ready.shift();
        resolve({ status: 'ok', data: new DataView(c.buffer, c.byteOffset, c.byteLength) });
      } else this.waiter = resolve;
    });
  }
}
