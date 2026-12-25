// Diagnosis collector: runs the read-only stages of docs/diag_report.md and returns the report body (before redaction).
// Every stage catches its own errors; a report is produced even without a scope.

import { describeDevice } from './usb.js';
import { HEAD_NORMAL } from './frame.js';
import { decodeStatus, READ_REGS_ALLOWED } from './protocol.js';
import * as V from './variant.js';
import { isNotAuthorized } from './pairing.js';

export const WEB_VERSION = '0.1.0';
const LIMIT = { default: 8000, log_tail: 2000, kernel_log: 6000,
  variant_proc_version: 600, variant_cmdline: 800, variant_cpuinfo: 2000, variant_meminfo: 800, variant_mtd: 1500, variant_flash_types: 300, variant_partitions: 1500,
  variant_mounts: 3000, variant_modules: 3000, variant_fb_bpp: 100, variant_fb_virtual: 100, variant_fb_stride: 100, variant_fb_name: 100, variant_fb_modes: 300,
  variant_file_sizes: 800, variant_file_md5: 600, variant_eeprom: 4000 };
// variant stage: [key, command, also on the original program]; same list as VARIANT_SHELL in tools/opentrace/diag.py
const VARIANT_SHELL = [
  ['proc_version', 'cat /proc/version', true], ['cmdline', 'cat /proc/cmdline', true], ['cpuinfo', 'cat /proc/cpuinfo', true], ['meminfo', 'head -n 8 /proc/meminfo', true],
  ['mtd', 'cat /proc/mtd', true], ['flash_types', 'cat ' + V.MTD_TYPE_DEVICES.map((n) => `/sys/class/mtd/mtd${n}/type`).join(' '), false],
  ['partitions', 'cat /proc/partitions', false], ['mounts', 'cat /proc/mounts', false], ['modules', 'cat /proc/modules', false],
  ['fb_bpp', 'cat /sys/class/graphics/fb0/bits_per_pixel', true], ['fb_virtual', 'cat /sys/class/graphics/fb0/virtual_size', true],
  ['fb_stride', 'cat /sys/class/graphics/fb0/stride', true], ['fb_name', 'cat /sys/class/graphics/fb0/name', true], ['fb_modes', 'cat /sys/class/graphics/fb0/modes', false],
  ['file_sizes', 'ls -l ' + V.FILES_HASHED.join(' '), true], ['file_md5', 'md5sum ' + V.FILES_HASHED.join(' '), true],
];
const EEPROM_CMD = 'cat /i2c.log';       // only the option lines are kept (variant.parseEeprom); the text is never stored
const EEPROM_CMD_SLOW = 'grep -e pcb -e lcd -e front -e usb -e touch -e net -e iso -e buf -e sd -e vei -e dds -e key -e bw /i2c.log';
const TIMING_RECORDS = 5;
const errText = (e) => String((e && e.message) || e);

export function cutText(text, limit) {
  const bytes = new TextEncoder().encode(text);
  if (bytes.length <= limit) return { text, truncated: false };
  return { text: new TextDecoder().decode(bytes.subarray(0, limit)).replace(/�+$/, ''), truncated: true };
}

export function parseBrowser(ua = '') {
  let m;
  if ((m = ua.match(/Edg\/([\d.]+)/))) return { name: 'Edge', version: m[1] };
  if ((m = ua.match(/OPR\/([\d.]+)/))) return { name: 'Opera', version: m[1] };
  if ((m = ua.match(/Firefox\/([\d.]+)/))) return { name: 'Firefox', version: m[1] };
  if ((m = ua.match(/Chrome\/([\d.]+)/))) return { name: 'Chrome', version: m[1] };
  if ((m = ua.match(/Version\/([\d.]+).*Safari/))) return { name: 'Safari', version: m[1] };
  return { name: 'unknown', version: 'unknown' };
}

const SHELL_ITEMS = [
  ['uptime', 'cat /proc/uptime'], ['boot_count', 'cat /own/count'], ['processes', 'ps'],
  ['own_listing', 'ls -l /own /own/ui'], ['sys_inf', 'cat /sys.inf'], ['settings_cfg', 'cat /own/ui/settings.cfg'],
  ['keys_cfg', 'cat /own/ui/keys.cfg'], ['unknown_keys', 'cat /tmp/otd.keys'], ['kernel_log', 'dmesg | tail -n 60'],
  ['df', 'df'], ['free', 'free'], ['uname', 'uname -a'],
];
const SLOW_ONLY = new Set(['uptime', 'processes', 'uname', 'own_listing', 'sys_inf']);

const skippedItem = (why) => ({ ok: false, text: '', error: null, truncated: false, skipped: why });
/** What a field says when the shell of the scope is locked (otd with the pairing lock, docs/host_api.md section 11) and this browser is not paired. */
export const SHELL_LOCKED_TEXT = 'shell is locked: pair for the full report';

/**
 * ctx: { scope, link, device (USBDevice or null), sim, env, onProgress(stageName, state, detail) }
 * Returns the report body: { host, usb, link, device, registers, selftest, notes, literals } (literals: learned strings for redaction).
 */
export async function collect(ctx) {
  const { scope, sim = false, env = {} } = ctx;
  const progress = ctx.onProgress || (() => {});
  const notes = [];
  const literals = { serial: [], hostname: [] };
  const commands = [];
  const lock = { shell: false };  // set at the first shell refusal: the other shell fields are skipped (nothing is asked at the scope)
  const run = async (name, cmd, fn) => {
    const t0 = performance.now();
    try {
      const v = await fn();
      commands.push({ name, cmd, ok: true, ms: Math.round(performance.now() - t0), bytes: v && v.bytes !== undefined ? v.bytes : null, error: null });
      return { ok: true, value: v };
    } catch (e) {
      const locked = cmd === '0x11' && isNotAuthorized(e);
      if (locked) lock.shell = true;
      commands.push({ name, cmd, ok: false, ms: Math.round(performance.now() - t0), bytes: null, error: locked ? SHELL_LOCKED_TEXT : errText(e) });
      return { ok: false, error: locked ? SHELL_LOCKED_TEXT : errText(e), locked };
    }
  };

  progress('host', 'running');
  const host = collectHost(env);
  progress('host', 'done');

  progress('usb', 'running');
  const usb = collectUsb(ctx, literals, notes);
  progress('usb', usb.state === 'error' ? 'error' : 'done', usb.error);

  progress('link', 'running');
  const link = { ok: false, transport: sim ? 'sim' : 'device', kick_needed: null, echo_ms: null, echo_attempts: 0, commands, error: null };
  const device = emptyDevice();
  const registers = { ok: false, values: {}, fpga_version_known: false, table: {}, table_errors: {}, error: null };
  const variant = V.emptyVariant();
  const selftest = [];
  if (!scope) {
    link.error = ctx.connectError || 'no scope connected';
    for (const s of ['echo', 'status', 'acquire', 'read_file', 'register_read']) selftest.push({ name: s, ok: null, ms: 0, detail: null, error: 'no scope connected' });
    registers.error = 'no scope connected';
    progress('link', 'skipped'); progress('device', 'skipped'); progress('registers', 'skipped'); progress('selftest', 'skipped');
    variant.model.skipped = variant.fpga.skipped = variant.system.skipped = variant.timing.skipped = variant.display.skipped = 'no device';
    variant.model.usb_product = usb.product;
    return { host, usb, link, device, registers, selftest, notes, literals, variant };
  }
  try {
    // kick test: does the scope answer without the kick frame? (otd and ownd need it)
    let kickless = false;
    if (ctx.link && !sim) {
      const t = await run('echo (no kick)', '0x00', () => ctx.link.request(HEAD_NORMAL, 0x00, Uint8Array.from([0, 115, 121, 110, 99]), { kick: false, attempts: 1, timeoutMs: 1200 }));
      kickless = t.ok;
      commands.pop();                       // not a separate entry: summarised in kick_needed
      if (!kickless) {                      // the held-back reply of the probe is pushed out by the next frame; drain it
        await ctx.link.request(HEAD_NORMAL, 0x00, Uint8Array.from([0, 115, 121, 110, 99]), { attempts: 1, timeoutMs: 1200 }).catch(() => {});
        await ctx.link.flush();
      }
    }
    const times = [];
    let firstOk = 0;
    for (let i = 0; i < 5; i++) {
      const r = await run('echo', '0x00', async () => scope.echo('sync'));
      if (r.ok && r.value.ok) { times.push(r.value.ms); if (!firstOk) firstOk = i + 1; }
      else if (!firstOk && !link.error) link.error = r.ok ? 'echo returned other bytes' : r.error;
    }
    link.ok = times.length > 0;
    link.echo_attempts = firstOk;
    if (link.ok) { link.error = null; times.sort((a, b) => a - b); link.echo_ms = Math.round(times[times.length >> 1] * 10) / 10; link.kick_needed = ctx.link && !sim ? !kickless : null; }
    selftest.push({ name: 'echo', ok: link.ok, ms: link.echo_ms === null ? 0 : Math.round(link.echo_ms), detail: link.ok ? `${times.length}/5 echoes returned the payload` : null, error: link.ok ? null : link.error });
    if (link.kick_needed === true) notes.push('The link answers only when a kick frame follows the command (otd / ownd behaviour); the web app always sends it.');
  } catch (e) { link.error = errText(e); }
  progress('link', link.ok ? 'done' : 'error', link.error);

  progress('device', 'running');
  const shell = async (key, line, extra = {}) => {
    const limit = LIMIT[key] ?? LIMIT.default;
    if (lock.shell) return skippedItem(SHELL_LOCKED_TEXT);
    const r = await run(`shell:${key}`, '0x11', async () => { const t = await scope.shell(line); return { t, bytes: t.length }; });
    if (r.locked) return skippedItem(SHELL_LOCKED_TEXT);
    if (!r.ok) return { ok: false, text: '', error: r.error, truncated: false, ...extra };
    const c = cutText(r.value.t, limit);
    return { ok: true, text: c.text, error: null, truncated: c.truncated };
  };
  if (sim) device.identity = { kind: 'simulator', evidence: 'built-in JavaScript simulator', error: null };
  if (link.ok) {
    const procs = await shell('processes', 'ps');
    device.processes = procs;
    if (lock.shell) {
      // only our firmware locks its shell: the refusal itself tells what runs. Everything that needs no shell (STATUS, registers, one record, the log info) still runs below.
      if (!sim) device.identity = { kind: 'otd', evidence: 'the shell refused: not authorized (pairing lock of otd)', error: null };
      notes.push('The shell of the scope is locked and this browser is not paired, so the fields that need it (processes, file list, settings, kernel log, system and variant reads) are left out: ' + SHELL_LOCKED_TEXT + '. Pairing takes one press of the blinking MATH key at the scope (Diagnosis tab or Install tab, section Pairing).');
    } else if (!sim) device.identity = identify(procs);
    if (device.identity.kind === 'hantek') notes.push('The vendor program answers, not OpenTrace (otd): most reads are skipped because its shell is slow.');
    const slow = device.identity.kind === 'hantek';
    for (const [key, line] of SHELL_ITEMS) {
      if (key === 'processes') continue;
      if (lock.shell) { device[key] = skippedItem(SHELL_LOCKED_TEXT); continue; }
      if (slow && !SLOW_ONLY.has(key)) { device[key] = skippedItem('vendor program: slow shell'); continue; }
      device[key] = await shell(key, line);
      if (slow) device[key] = { ...device[key], ...cutText(device[key].text, 2000) };
    }
    const up = /^\s*([\d.]+)/.exec(device.uptime.text || '');
    device.uptime_s = up ? parseFloat(up[1]) : null;
    if (!slow) {
      const ls = await shell('otd_ls', 'ls -l /own/otd /own/otd.prev');
      const md5 = await shell('otd_md5', 'md5sum /own/otd');
      const sz = parseLs(ls.text).find((f) => f.name === '/own/otd');
      device.otd = { size: sz ? sz.size : null, md5: (/^([0-9a-f]{32})/.exec(md5.text || '') || [])[1] ?? null,
        prev_exists: /\/own\/otd\.prev/.test(ls.text || ''), error: ls.error || md5.error };
      const sav = await shell('param_sav', 'ls -l /param/sav');
      device.param_sav = { files: parseLs(sav.text), error: sav.error };
      const st = await run('status', '0x71', async () => { const raw = await scope.statusRaw(); return { raw, bytes: raw.length }; });
      if (st.ok) {
        const f = decodeStatus(st.value.raw);
        device.status = { ok: true, length: st.value.raw.length, fields: f, error: null };
        selftest.push({ name: 'status', ok: st.value.raw.length >= 110, ms: lastMs(commands, 'status'), detail: `reply length ${st.value.raw.length}`, error: null });
      } else {
        device.status.error = st.error;
        selftest.push({ name: 'status', ok: false, ms: lastMs(commands, 'status'), detail: null, error: st.error });
      }
      const li = await run('log_info', '0x76', async () => scope.logInfo());
      if (li.ok && li.value.ok) {
        const v = li.value;
        device.log.info = { ok: true, running: v.running, interval_ms: v.intervalMs, size: v.size, rows: v.rows, file_writes: v.fileWrites, dropped: v.rowsDropped, device_ms: v.deviceMs, error: null };
      } else device.log.info.error = li.ok ? 'bad reply' : li.error;
      const af = await run('afe_status', '0x7c', async () => scope.afeStatus());
      if (af.ok && af.value.ok) {
        const v = af.value;
        device.analog_writer = { ok: true, enabled: v.enabled, initialised: v.initialised, fault: v.fault, writes: v.writes, refused: v.refused, last_reason: v.lastReason,
          cold_pos1: v.coldPos[0], cold_pos2: v.coldPos[1], last_code1: v.lastCode[0], last_code2: v.lastCode[1], error: null };
      } else device.analog_writer.error = af.ok ? 'short reply' : af.error;
    } else {
      selftest.push({ name: 'status', ok: null, ms: 0, detail: null, error: 'vendor program: no STATUS command' });
    }
  } else {
    for (const [key] of SHELL_ITEMS) device[key] = skippedItem('link not working');
    selftest.push({ name: 'status', ok: null, ms: 0, detail: null, error: 'link not working' });
  }
  progress('device', link.ok ? 'done' : 'skipped');

  progress('registers', 'running');
  if (link.ok && device.identity.kind !== 'hantek') {
    const r13 = await run('read_regs', '0x61', async () => scope.readReg(0x13));
    const r0d = await run('read_regs', '0x61', async () => scope.readReg(0x0d));
    registers.ok = r13.ok && r0d.ok;
    if (r13.ok) registers.values['0x13'] = r13.value;
    if (r0d.ok) registers.values['0x0d'] = r0d.value;
    registers.fpga_version_known = r13.ok && r13.value === 0x8103;
    registers.error = registers.ok ? null : (r13.error || r0d.error);
    if (r13.ok && !registers.fpga_version_known) notes.push(`FPGA version 0x${r13.value.toString(16)} differs from 0x8103, the version the register map was verified against.`);
    selftest.push({ name: 'register_read', ok: registers.ok, ms: lastMs(commands, 'read_regs'), detail: registers.ok ? 'registers 0x13 and 0x0d read' : null, error: registers.error });
    // read-back table: the other registers of READ_REGS_ALLOWED, one read each; stop at the first failure
    for (const reg of READ_REGS_ALLOWED) {
      const key = `0x${reg.toString(16).padStart(2, '0')}`;
      if (key in registers.values) { registers.table[key] = registers.values[key]; continue; }
      const t = await run('read_regs', '0x61', async () => scope.readReg(reg));
      if (t.ok) registers.table[key] = t.value; else { registers.table_errors[key] = t.error; break; }
    }
  } else {
    registers.error = 'link not working or vendor program';
    selftest.push({ name: 'register_read', ok: null, ms: 0, detail: null, error: registers.error });
  }
  progress('registers', 'done');

  progress('selftest', 'running');
  if (link.ok && device.identity.kind !== 'hantek') {
    const a = await run('acquire', '0x62', async () => { const rec = await scope.acquire({ delayUs: 0, timeoutMs: 1500 }); return { rec, bytes: rec.ok ? 8140 : 3 }; });
    if (a.ok && a.value.rec.ok) {
      const { ch1, ch2 } = a.value.rec;
      const mm = (c) => ({ min: Math.min(...c), max: Math.max(...c) });
      const m1 = mm(ch1), m2 = mm(ch2);
      selftest.push({ name: 'acquire', ok: ch1.length === 4064 && ch2.length === 4064, ms: lastMs(commands, 'acquire'),
        detail: `samples ${ch1.length}/${ch2.length}; ch1 min ${m1.min} max ${m1.max}; ch2 min ${m2.min} max ${m2.max}; triggered ${!!(a.value.rec.statusReg & 0x40)}`, error: null });
    } else {
      selftest.push({ name: 'acquire', ok: a.ok ? false : false, ms: lastMs(commands, 'acquire'), detail: a.ok ? `no record: ${a.value.rec.reason}` : null, error: a.ok ? null : a.error });
    }
  } else selftest.push({ name: 'acquire', ok: null, ms: 0, detail: null, error: 'link not working or vendor program' });
  if (link.ok) {
    const f = await shell('read_file', 'cat /proc/version');
    if (lock.shell) selftest.push({ name: 'read_file', ok: null, ms: 0, detail: null, error: SHELL_LOCKED_TEXT });       // not applicable: the lock is not a fault
    else selftest.push({ name: 'read_file', ok: f.ok && f.text.trim().length > 0, ms: lastMs(commands, 'shell:read_file'), detail: f.ok ? 'cat /proc/version' : null, error: f.error });
  } else selftest.push({ name: 'read_file', ok: null, ms: 0, detail: null, error: 'link not working' });
  progress('selftest', 'done');

  // log tail needs the link; read the last bytes of the log file
  if (link.ok && device.identity.kind === 'otd' && device.log.info.ok && device.log.info.size > 0 && !lock.shell) {
    const t = await shell('log_tail', 'tail -n 20 /own/log/measure.csv');
    device.log.tail = t;
  }
  progress('variant', 'running');
  await collectVariant({ variant, device, registers, link, usb, scope, shell, run, commands, literals, sim, lock });
  progress('variant', 'done');
  // learn literals for redaction
  for (const v of Object.values(device)) if (v && typeof v.text === 'string') {
    const u = /^Linux\s+(\S+)\s+\d/m.exec(v.text);
    if (u) literals.hostname.push(u[1]);
  }
  return { host, usb, link, device, registers, selftest, notes, literals, variant, shellLocked: lock.shell };
}

const lastMs = (commands, name) => { for (let i = commands.length - 1; i >= 0; i--) if (commands[i].name === name) return commands[i].ms; return 0; };

function emptyDevice() {
  const sk = () => skippedItem('not collected');
  return {
    identity: { kind: 'unknown', evidence: null, error: null },
    status: { ok: false, length: 0, fields: null, error: null },
    uptime: sk(), uptime_s: null, boot_count: sk(), processes: sk(), otd: { size: null, md5: null, prev_exists: null, error: null },
    own_listing: sk(), sys_inf: sk(), settings_cfg: sk(), keys_cfg: sk(), unknown_keys: sk(),
    log: { info: { ok: false, error: null }, tail: sk() },
    kernel_log: sk(), df: sk(), free: sk(), uname: sk(), param_sav: { files: [], error: null },
    analog_writer: { ok: false, error: null },
  };
}

export function identify(processes) {
  const t = (processes && processes.text) || '';
  if (!processes || !processes.ok) return { kind: 'unknown', evidence: null, error: processes ? processes.error : 'no process list' };
  if (/\/own\/otd\b/.test(t)) return { kind: 'otd', evidence: 'process /own/otd', error: null };
  if (/\/own\/ownd\b|\bownd\b/.test(t)) return { kind: 'ownd', evidence: 'process ownd', error: null };
  if (/dso\.exe/.test(t)) return { kind: 'hantek', evidence: 'process dso.exe', error: null };
  return { kind: 'unknown', evidence: 'no known process in ps', error: null };
}

export function parseLs(text) {
  const files = [];
  for (const line of (text || '').split('\n')) {
    const m = /^[-dlcbps][-rwxsStT]{9}\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\S+\s+\S+\s+\S+\s+(.+)$/.exec(line.trim());
    if (m) files.push({ name: m[2], size: parseInt(m[1], 10) });
  }
  return files;
}

function collectHost(env) {
  const ua = env.ua || '';
  const b = parseBrowser(ua);
  const plat = env.platformName || '';
  const os = /win/i.test(plat + ua) ? 'Windows' : /mac/i.test(plat + ua) ? 'Darwin' : /linux|x11|cros/i.test(plat + ua) ? 'Linux' : (plat || 'unknown');
  return {
    os, os_release: null, distro: null, arch: env.arch || 'unknown', python: null, libusb: null, numpy: null, udev: null,
    browser: { name: b.name, version: b.version, webusb: !!env.webusb, secure_context: !!env.secure },
    webusb: { granted_devices: env.grantedDevices ?? 0, last_error: env.lastError ?? null },
    error: null,
  };
}

function collectUsb(ctx, literals, notes) {
  const u = { state: 'skipped', vid: null, pid: null, manufacturer: null, product: null, serial_present: null, serial: null, bcd_device: null, bcd_usb: null,
    speed: null, device_class: null, configurations: [], kernel_drivers: {}, cdc_subset_bound: null, sysfs_path: null, error: null };
  if (ctx.sim) return u;
  if (ctx.connectError) {
    u.state = 'error'; u.error = ctx.connectError;
    if (ctx.connectKind === 'claim') notes.push('The browser could not claim the USB interface: on Linux the kernel driver cdc_subset (or missing permissions), on Windows a missing WinUSB driver. See web/README.md.');
  }
  const d = ctx.device;
  if (!d) { if (!ctx.connectError) u.state = 'not_found'; return u; }
  try {
    const info = describeDevice(d);
    const hex4 = (n) => n.toString(16).padStart(4, '0');
    u.state = ctx.connectError ? 'error' : 'found';
    u.vid = hex4(info.vendorId); u.pid = hex4(info.productId);
    u.manufacturer = info.manufacturerName; u.product = info.productName;
    u.serial_present = !!info.serialNumber; u.serial = info.serialNumber ? '<redacted>' : null;
    if (info.serialNumber) literals.serial.push(info.serialNumber);
    u.bcd_usb = bcd(info.usbVersion); u.bcd_device = bcd(info.deviceVersion);
    u.device_class = info.deviceClass;
    u.configurations = [{ value: d.configuration ? d.configuration.configurationValue : 1, interfaces: info.interfaces.map((i) => ({
      number: i.number, alt: 0, class: i.classCode, subclass: i.subclass, protocol: i.protocol,
      endpoints: i.endpoints.map((e) => ({ address: e.direction === 'in' ? 0x80 | e.number : e.number, direction: e.direction, type: e.type, max_packet: e.packetSize })) })) }];
  } catch (e) { u.state = 'error'; u.error = errText(e); }
  return u;
}
const bcd = (v) => { const [a, b] = String(v).split('.'); return `${String(a).padStart(2, '0')}${String(b).padStart(2, '0')}`; };


async function collectVariant(c) {
  const { variant: v, device, registers, link, usb, scope, run, commands, literals, lock } = c;
  const m = v.model;
  if (device.sys_inf.ok) {
    const si = V.parseSysInf(device.sys_inf.text);
    m.sys_inf = si; m.dst_type = si.dst_type ?? null; m.soft_version = si.soft_version ?? null; m.fpga_version_text = si.fpga_version ?? null;
  }
  m.usb_product = usb.product;
  const r13 = registers.values['0x13'];
  if (r13 !== undefined) Object.assign(v.fpga, { design_version: r13, design_version_hex: `0x${r13.toString(16).padStart(4, '0')}`, known: r13 === 0x8103 });
  if (!link.ok) { v.model.skipped = v.fpga.skipped = v.system.skipped = v.timing.skipped = v.display.skipped = 'link is down'; return; }
  const vendor = device.identity.kind === 'hantek';
  const it = {};
  const shell = async (key, line, limit) => {
    if (lock.shell) return skippedItem(SHELL_LOCKED_TEXT);
    const r = await run(`shell:variant_${key}`, '0x11', async () => { const t = await scope.shell(line); return { t, bytes: t.length }; });
    if (r.locked) return skippedItem(SHELL_LOCKED_TEXT);
    if (!r.ok) return { ok: false, text: '', error: r.error, truncated: false };
    const cut = cutText(r.value.t, limit);
    return { ok: true, text: cut.text, error: null, truncated: cut.truncated };
  };
  for (const [key, line, vendorOk] of VARIANT_SHELL) {
    it[key] = vendor && !vendorOk ? skippedItem('vendor program: slow shell') : await shell(key, line, LIMIT[`variant_${key}`]);
  }
  // EEPROM text: holds the serial number; keep only the option lines, learn the serial value for redaction, drop the text
  const ee = await shell('eeprom', vendor ? EEPROM_CMD_SLOW : EEPROM_CMD, vendor ? 2000 : LIMIT.variant_eeprom);
  if (!ee.ok) { m.eeprom_ok = false; m.error = ee.error || ee.skipped || null; } else {
    for (const mm of ee.text.matchAll(/\[serial[^\]]*\][ \t]*([^\r\n\x00]+)/gi)) literals.serial.push(mm[1].trim());
    const p = V.parseEeprom(ee.text);
    m.eeprom_options = p.options; m.eeprom_unlisted_keys = p.unlisted; m.eeprom_withheld = p.withheld; m.eeprom_ok = Object.keys(p.options).length > 0;
  }
  const s = v.system, ok = (k) => (it[k].ok ? it[k].text : '');
  Object.assign(s, { kernel: it.proc_version, cmdline: it.cmdline, cpuinfo: it.cpuinfo, meminfo: it.meminfo, mtd: it.mtd, flash_types_item: it.flash_types,
    partitions: it.partitions, mounts: it.mounts, modules: it.modules });
  s.kernel_info = V.parseProcVersion(ok('proc_version')); s.cpu = V.parseCpuinfo(ok('cpuinfo')); s.mem_total_kb = V.parseMeminfoTotal(ok('meminfo'));
  s.mtd_partitions = V.parseMtd(ok('mtd'));
  s.flash_types = [...new Set([...ok('flash_types').matchAll(/^(nand|nor|dataflash|ubi|ram|rom|absent)\s*$/gm)].map((x) => x[1]))].sort();
  const d = v.display;
  d.bits_per_pixel = V.firstInt(ok('fb_bpp')); d.stride = V.firstInt(ok('fb_stride'));
  [d.width, d.height] = V.parseFbVirtual(ok('fb_virtual'));
  d.virtual_size = ok('fb_virtual').trim() || null; d.name = V.clean(ok('fb_name'), 32) || null; d.modes = it.fb_modes;
  const sizes = Object.fromEntries(V.parseLsFiles(ok('file_sizes')).map((x) => [x.name, x.size]));
  const md5 = V.parseMd5Lines(ok('file_md5'));
  v.fpga.files = Object.fromEntries(V.FILES_HASHED.filter((n) => n in sizes || n in md5).map((n) => [n, { size: sizes[n] ?? null, md5: md5[n] ?? null }]));
  // timing: a few records back to back (the same call every capture makes); counts and times only
  const t = v.timing;
  t.echo_ms = link.echo_ms; t.usb_speed = usb.speed;
  const f = device.status.ok ? device.status.fields : {};
  for (const k of ['waveforms_per_s', 'rate_x100', 'sample_period_ns', 'dead_permille', 'copy_us', 'read_us', 'interval_us', 'blind_us', 'last_read_us', 'min_read_us', 'max_read_us']) if (k in f) t.device[k] = f[k];
  if (vendor) { t.skipped = 'vendor program: no records'; return; }
  try {
    for (let i = 0; i < TIMING_RECORDS; i++) {
      const t0 = performance.now();
      const rec = await scope.acquire({ delayUs: 0, timeoutMs: 1500 });
      const ms = performance.now() - t0;
      if (!rec.ok) throw new Error(`record timeout (status ${rec.status})`);
      t.acquire_ms.push(Math.round(ms * 100) / 100);
    }
    const sorted = [...t.acquire_ms].sort((a, b) => a - b), n = sorted.length;
    const med = n % 2 ? sorted[n >> 1] : (sorted[n / 2 - 1] + sorted[n / 2]) / 2;
    t.acquire_median_ms = Math.round(med * 100) / 100;
    t.record_rate_hz = med > 0 ? Math.round(10000 / med) / 10 : null;
    t.usb_bulk_kib_s = med > 0 ? Math.round((8140 / 1024) / (med / 1000) * 10) / 10 : null;
  } catch (e) { t.error = errText(e); }
}
