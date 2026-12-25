// Model check of the web installer (experimental): which scope is this, may OpenTrace write to it? Pure functions, no I/O.
// Port of tools/opentrace/profile.py (web/tests/profile_tests.js and tools/tests/test_profile.py run the same cases, tools/tests/data/profile_cases.json).
// The profiles are in profiles_data.js, generated from profiles/*.json (tools/gen_profiles_js.py; a test fails when it is out of date).
import { parseSysInf, parseEeprom, parseCpuinfo, parseProcVersion, parseMd5Lines, parseFbVirtual, firstInt } from '../variant.js';
import { md5hex } from './md5.js';

export const SCHEMA = 'opentrace-profile/1';
export const REPORT_HINT = 'Run `python3 -m opentrace dump-system` (in the tools folder; it only reads) and send the result together with the report template ' +
  '(`python3 -m opentrace profile --report`), see docs/CONTRIBUTING-DEVICES.md.';

// Read-only commands, each short enough for the slow shell of the original program (< 90 characters). No command reads the serial number.
export const DETECT_COMMANDS = [
  ['sys_inf', 'cat /sys.inf 2>&1'],
  ['dst_files', 'ls -d /dst* 2>&1'],
  ['proc_version', 'cat /proc/version 2>&1'],
  ['cpu', 'grep -E "^(Processor|Hardware)" /proc/cpuinfo 2>&1'],
  ['eeprom', 'grep -E "^.(pcb|lcd|front|buf)" /i2c.log 2>&1'],
  ['rbf_size', 'wc -c /dn.rbf 2>&1'],
  ['rbf_md5', 'md5sum /dn.rbf 2>&1'],
  ['cal_size', 'wc -c /param/sav/chk1kb_091023 2>&1'],
  ['fb', 'cat /sys/class/graphics/fb0/virtual_size /sys/class/graphics/fb0/bits_per_pixel 2>&1'],
];
export const DETECT_KEYS = DETECT_COMMANDS.map(([k]) => k);

// [label, key in detected, path in a profile's match]
const MATCH_FIELDS = [
  ['DST type', 'dst_type', ['dst_type']], ['software version', 'soft_version', ['soft_version']], ['FPGA design', 'fpga_design', ['fpga_design']],
  ['EEPROM option pcb', 'eeprom_pcb', ['eeprom', 'pcb']], ['EEPROM option lcd', 'eeprom_lcd', ['eeprom', 'lcd']],
  ['EEPROM option front', 'eeprom_front', ['eeprom', 'front']], ['EEPROM option buf', 'eeprom_buf', ['eeprom', 'buf']],
  ['FPGA file size', 'rbf_size', ['rbf', 'size']], ['FPGA file md5', 'rbf_md5', ['rbf', 'md5']], ['calibration file size', 'cal_size', ['calibration_size']],
  ['display width', 'fb_width', ['display', 'width']], ['display height', 'fb_height', ['display', 'height']],
  ['display bits per pixel', 'fb_bpp', ['display', 'bits_per_pixel']],
];
const DETECTED_KEYS = ['dst_type', 'dst_file', 'soft_version', 'fpga_design', 'cpu_hardware', 'cpu_processor', 'kernel_release', 'eeprom_pcb', 'eeprom_lcd', 'eeprom_front',
  'eeprom_buf', 'rbf_size', 'rbf_md5', 'cal_size', 'fb_width', 'fb_height', 'fb_bpp'];

const firstLine = (t) => (String(t ?? '').split('\n').map((l) => l.trim()).find((l) => l) || '');
const sizeOf = (text) => { const m = /^\s*(\d+)\s+\S+\s*$/.exec(firstLine(text)); return m ? parseInt(m[1], 10) : null; };
const get = (obj, path) => { for (const p of path) { if (obj === null || typeof obj !== 'object') return null; obj = obj[p]; if (obj === undefined) return null; } return obj; };
const norm = (v) => (v === null || v === undefined ? null : String(v).trim());

/** texts: {key of DETECT_COMMANDS: reply or null} -> flat detected object, null where nothing could be read. */
export function detect(texts) {
  const t = Object.fromEntries(DETECT_KEYS.map((k) => [k, (texts || {})[k] ?? null]));
  const d = Object.fromEntries(DETECTED_KEYS.map((k) => [k, null]));
  const si = t.sys_inf ? parseSysInf(t.sys_inf) : {};
  d.dst_type = si.dst_type && /^dst[0-9]{4}b$/.test(si.dst_type) ? si.dst_type : null;
  d.soft_version = si.soft_version || null;
  if (si.fpga_version) { const n = parseInt(si.fpga_version, 16); if (Number.isFinite(n) && /^(0x)?[0-9a-fA-F]+$/.test(si.fpga_version)) d.fpga_design = `0x${(n & 0xffff).toString(16).padStart(4, '0')}`; }
  for (const w of String(t.dst_files ?? '').split(/\s+/)) if (/^\/dst[134][0-9]{3}b$/.test(w)) d.dst_file = w.slice(1);
  if (t.cpu) { const c = parseCpuinfo(t.cpu); d.cpu_hardware = c.hardware ?? null; d.cpu_processor = c.processor ?? null; }
  if (t.proc_version) d.kernel_release = parseProcVersion(t.proc_version).release;
  if (t.eeprom) { const o = parseEeprom(t.eeprom).options; for (const k of ['pcb', 'lcd', 'front', 'buf']) d[`eeprom_${k}`] = o[k] ?? null; }
  d.rbf_size = sizeOf(t.rbf_size);
  d.rbf_md5 = parseMd5Lines(t.rbf_md5 ?? '')['/dn.rbf'] ?? null;
  d.cal_size = sizeOf(t.cal_size);
  if (t.fb) {
    const lines = t.fb.split('\n').map((l) => l.trim()).filter((l) => l);
    [d.fb_width, d.fb_height] = lines.length ? parseFbVirtual(lines[0]) : [null, null];
    d.fb_bpp = lines.length > 1 ? firstInt(lines[1]) : null;
  }
  return d;
}

export function fingerprint(detected) {
  const s = Object.keys(detected).sort().map((k) => `${k}=${detected[k] === null || detected[k] === undefined ? 'None' : detected[k]}`).join('|');
  return md5hex(new TextEncoder().encode(s)).slice(0, 8);
}

export function platformOk(detected, profile) {
  const pl = profile.platform;
  if (!pl) return { ok: false, diffs: [['platform', null, 'not described']] };
  const diffs = [];
  if (norm(detected.cpu_hardware) !== norm(pl.cpu_hardware)) diffs.push(['CPU board', detected.cpu_hardware, pl.cpu_hardware]);
  if (pl.cpu_processor_prefix && !String(detected.cpu_processor ?? '').startsWith(pl.cpu_processor_prefix)) diffs.push(['CPU', detected.cpu_processor, `${pl.cpu_processor_prefix}...`]);
  const kp = pl.kernel_release_prefix || '';
  if (!detected.kernel_release || !String(detected.kernel_release).startsWith(kp)) diffs.push(['kernel', detected.kernel_release, `${kp}...`]);
  if (detected.dst_type === null || detected.dst_type === undefined) diffs.push(['vendor program (DST type)', null, 'a dstNNNNb type']);
  return { ok: diffs.length === 0, diffs };
}

export function compare(detected, profile) {
  const rows = [];
  for (const [label, key, path] of MATCH_FIELDS) {
    const want = get(profile.match || {}, path);
    if (want === null) continue;
    const have = detected[key] ?? null;
    rows.push([label, have, want, have !== null && norm(have) === norm(want)]);
  }
  const f = detected.dst_file, w = detected.dst_type;
  if (f && w && f !== w) rows.push(['type file in the root directory', f, w, false]);
  return rows;
}

const show = (v) => (v === null || v === undefined ? 'not readable' : String(v));

/** The decision: { verdict: 'match'|'variant'|'platform', allowed, force_ok, profile, name, support?, differs: [[label, ours, theirs]], unreadable: [label], message, fingerprint } */
export function classify(detected, profiles) {
  const fp = fingerprint(detected);
  const base = { fingerprint: fp, profile: null, name: null, differs: [], unreadable: [] };
  const active = profiles.filter((p) => (p.support === 'supported' || p.support === 'experimental') && p.platform);
  const plat = active.filter((p) => platformOk(detected, p).ok);
  const hints = profiles.filter((p) => p.support === 'unknown' && detected.dst_type && get(p.match || {}, ['dst_type']) === detected.dst_type);
  if (!plat.length) {
    const why = active.flatMap((p) => platformOk(detected, p).diffs).slice(0, 3);
    const reason = why.map(([lab, o, t]) => `${lab}: ${show(o)} (expected ${t})`).join('; ') || 'no profile describes this platform';
    const names = [...new Set(hints.map((p) => p.name))].sort().join(', ');
    const extra = names ? ` The type name ${detected.dst_type} is listed for ${names}, but nothing is known about that model.` : '';
    return { ...base, verdict: 'platform', allowed: false, force_ok: false, message: `This is not a device OpenTrace knows (${reason}).${extra} Nothing was changed on the scope. ${REPORT_HINT}` };
  }
  let best = null, bestDiffs = null;
  for (const p of plat) {
    const diffs = compare(detected, p).filter((r) => !r[3]);
    if (best === null || diffs.length < bestDiffs.length) { best = p; bestDiffs = diffs; }
  }
  if (!bestDiffs.length) {
    return { ...base, verdict: 'match', allowed: true, force_ok: false, profile: best.id, name: best.name, support: best.support,
      message: `Recognised: ${best.name} (${best.support}); every checked value matches the profile ${best.id}.` };
  }
  const unreadable = bestDiffs.filter((r) => r[1] === null).map((r) => r[0]);
  const differs = bestDiffs.filter((r) => r[1] !== null).map((r) => [r[0], r[1], r[2]]);
  const parts = [...differs.map(([lab, o, t]) => `${lab}: ${o} (profile: ${t})`), ...unreadable.map((lab) => `${lab}: not readable`)];
  const names = [...new Set(hints.filter((h) => h.id !== best.id).map((h) => h.name))].sort().join(', ');
  if (names) parts.push(`the type name ${detected.dst_type} is listed for ${names}, a model nothing is known about`);
  return { ...base, verdict: 'variant', allowed: false, force_ok: true, profile: best.id, name: best.name, differs, unreadable,
    message: `The board is a known one, but this unit differs from the profile ${best.name}: ${parts.join('; ')}. Nothing was changed on the scope. ` +
      `OpenTrace only writes to units that match a profile. ${REPORT_HINT} \`--force\` installs anyway; the firmware then starts read-only (it writes nothing to the hardware).` };
}

export function summaryLines(d) {
  const v = show;
  return [`type ${v(d.dst_type)}, software ${v(d.soft_version)}, FPGA design ${v(d.fpga_design)}`,
    `board ${v(d.cpu_hardware)}, kernel ${v(d.kernel_release)}`,
    `EEPROM options pcb ${v(d.eeprom_pcb)}, lcd ${v(d.eeprom_lcd)}, front ${v(d.eeprom_front)}, buf ${v(d.eeprom_buf)}`,
    `FPGA file ${v(d.rbf_size)} bytes md5 ${v(d.rbf_md5)}, calibration file ${v(d.cal_size)} bytes`,
    `display ${v(d.fb_width)}x${v(d.fb_height)}, ${v(d.fb_bpp)} bit; fingerprint ${fingerprint(d)}`];
}

export const REPORT_TEMPLATE = `# OpenTrace device report (experimental)

Thank you for helping. Fill in the gaps by hand, attach the file written by \`python3 -m opentrace dump-system\` (level \`info\` is enough
for a first look) and send both as described in docs/CONTRIBUTING-DEVICES.md. Nothing in this report is a serial number; do not add one.

## The unit
* Model on the front panel / the box:
* Bought (year, shop), new or used:
* Software shown by the original program (menu System / About):
* Anything changed by you (firmware update, hardware modification):

## What OpenTrace read (copy of \`opentrace profile\`)
{summary}

* Installer verdict: {verdict}{profile}
* Fingerprint: {fingerprint}

## What happened
* Did the original program start normally?        yes / no
* Did you run the installer? Its last message:
* Did OpenTrace start on the unit (screen, link)?  yes / no / not tried
* What the firmware said about the profile (the status line or \`opentrace profile\`):

## Permission
* [ ] I agree that this report and the attached archive may be used to make a profile for this model and may be published without my name.
`;

export function reportText(detected, result) {
  return REPORT_TEMPLATE.replace('{summary}', summaryLines(detected).map((s) => `* ${s}`).join('\n')).replace('{verdict}', result.verdict)
    .replace('{profile}', result.profile ? ` (${result.profile})` : '').replace('{fingerprint}', result.fingerprint);
}
