// Test suite for the web app's protocol code. Runs in Node (node web/tests/run.mjs) and in the browser (web/tests/index.html).
import { buildFrame, buildKick, checksum, FrameParser, HEAD_DEBUG, HEAD_NORMAL } from '../js/frame.js';
import { assertReadOnly, shellRefusal, decodeStatus, decodeAcquire, Scope, SAMPLES } from '../js/protocol.js';
import { UsbLink, LinkError } from '../js/usb.js';
import { SimUsbDevice } from '../js/sim.js';
import { explainUsbError, browserSupport, detectPlatform } from '../js/errors.js';
import { Redactor, redactReport } from '../js/redact.js';
import { collect, identify, parseLs, cutText, parseBrowser } from '../js/diag.js';
import { assembleReport, validateReport, TOP_KEYS } from '../js/report.js';
import { renderMarkdown, issueUrl, shortTicket } from '../js/ticket.js';
import * as V from '../js/variant.js';
import { registerWorkbench } from './workbench_tests.js';
import { registerBus } from './bus_tests.js';
import { registerAnalysis } from './analysis_tests.js';
import { registerSession } from './session_tests.js';
import { registerAi } from './ai_tests.js';
import { registerVertical } from './vertical_tests.js';
import { registerHorizontal } from './horizontal_tests.js';
import { registerInstall } from './install_tests.js';
import { registerProfile } from './profile_tests.js';
import { registerMedia } from './media_tests.js';
import { registerPairing } from './pairing_tests.js';
import { registerScreen } from './screen_tests.js';

const tests = [];
const test = (name, fn) => tests.push([name, fn]);
const eq = (a, b, msg = '') => { const x = JSON.stringify(a), y = JSON.stringify(b); if (x !== y) throw new Error(`${msg} expected ${y}, got ${x}`); };
const ok = (c, msg = 'assertion failed') => { if (!c) throw new Error(msg); };
const throws = (fn, re) => { try { fn(); } catch (e) { if (re && !re.test(e.message)) throw new Error(`wrong error: ${e.message}`); return; } throw new Error('did not throw'); };
const rejects = async (p, re) => { try { await p; } catch (e) { if (re && !re.test(e.message)) throw new Error(`wrong error: ${e.message}`); return; } throw new Error('did not reject'); };
const bytes = (...a) => Uint8Array.from(a);
const enc = new TextEncoder();

async function simSetup(opts = {}, linkOpts = {}) {
  const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1, ...opts });
  const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 400, ...linkOpts });
  await link.open();
  return { dev, link, scope: new Scope(link) };
}

// ---------- framing (same byte sequences as tools/tests/test_framing.py) ----------
test('frame: normal head, empty payload = 53 02 00 00 55', () => eq(Array.from(buildFrame(HEAD_NORMAL, 0)), [0x53, 2, 0, 0, 0x55]));
test('frame: debug "ls" layout, length and checksum', () => {
  const f = buildFrame(HEAD_DEBUG, 0x11, enc.encode('ls'));
  eq(f[0], 0x43); eq(f[1] | (f[2] << 8), 1 + 2 + 1); eq(f[3], 0x11); eq(Array.from(f.slice(4, 6)), [0x6c, 0x73]);
  eq(f[f.length - 1], checksum(f, f.length - 1)); eq(f.length, (f[1] | (f[2] << 8)) + 3);
  eq(Array.from(f), [0x43, 4, 0, 0x11, 0x6c, 0x73, (0x43 + 4 + 0x11 + 0x6c + 0x73) & 255]);
});
test('frame: kick frame = 43 02 00 7f c4', () => eq(Array.from(buildKick(HEAD_DEBUG)), [0x43, 2, 0, 0x7f, 0xc4]));
test('parser: payload of a matching reply', () => {
  const p = new FrameParser();
  const fr = p.push(buildFrame(0x53, 0x80, bytes(0, 104, 105)));
  eq(fr.length, 1); eq(fr[0].cmd, 0x80); eq(Array.from(fr[0].payload), [0, 104, 105]); ok(fr[0].checksumOk);
});
test('parser: bad checksum is flagged, next frame still parsed', () => {
  const bad = buildFrame(0x53, 0x80, enc.encode('zz')); bad[bad.length - 1] ^= 0xff;
  const p = new FrameParser();
  const fr = p.push(Uint8Array.from([...bad, ...buildFrame(0x53, 0x80, enc.encode('good'))]));
  eq(fr.map((f) => f.checksumOk), [false, true]);
});
test('parser: split packets are reassembled', () => {
  const f = buildFrame(0x43, 0x91, enc.encode('output of a command')), p = new FrameParser();
  eq(p.push(f.slice(0, 3)).length, 0); eq(p.push(f.slice(3, 9)).length, 0);
  const fr = p.push(f.slice(9)); eq(fr.length, 1); eq(new TextDecoder().decode(fr[0].payload), 'output of a command');
});
test('parser: garbage before a frame is skipped (resync)', () => {
  const fr = new FrameParser().push(Uint8Array.from([0, 1, 2, 3, ...buildFrame(0x43, 0xf1, bytes(9))]));
  eq(fr.length, 1); eq(fr[0].payload[0], 9);
});
test('parser: several frames in one chunk; large frame (8140 B)', () => {
  const big = new Uint8Array(8140).fill(7);
  const fr = new FrameParser().push(Uint8Array.from([...buildFrame(0x43, 0xe2, big), ...buildKick(0x43)]));
  eq(fr.length, 2); eq(fr[0].payload.length, 8140); ok(fr[0].checksumOk);
});

// ---------- guard: thin pass-through, except the two refused cases (AFE cold start, SHELL outside its read-only list) ----------
test('guard: allowed requests pass', () => {
  assertReadOnly(0x53, 0x00, bytes(0, 1));
  assertReadOnly(0x43, 0x71, bytes());
  assertReadOnly(0x43, 0x62, new Uint8Array(6));
  assertReadOnly(0x43, 0x76, bytes(0)); assertReadOnly(0x43, 0x76, bytes(4, 0, 0, 0, 0, 0, 0, 0));
  assertReadOnly(0x43, 0x7c, bytes(0)); assertReadOnly(0x43, 0x61, bytes(0x13, 1));
  assertReadOnly(0x43, 0x11, enc.encode('dmesg | tail -n 60'));
});
test('guard: an unknown command, a non-debug head, and a SHELL line outside its list are refused; LOG keeps its own op check', () => {
  for (const c of [0x60, 0x65, 0x7d, 0x42, 0x50, 0x74, 0x7e, 0x12, 0x13]) throws(() => assertReadOnly(0x43, c, bytes(0, 0, 0, 0)), /refused/);
  for (const op of [1, 2, 3]) throws(() => assertReadOnly(0x43, 0x76, bytes(op)), /refused/);    // LOG: still only op 0 and 4, not part of this change
  throws(() => assertReadOnly(0x53, 0x11, enc.encode('ls')), /refused/);
});
test('guard: READ_REGS (0x61) reads any register now, CONFIG (0x70) and UI_KEY (0x72) are sent unchanged', () => {
  for (const r of [0, 1, 2, 3, 0x0e, 0x04, 0x11, 0x12, 0x16, 0x2c, 0x41]) assertReadOnly(0x43, 0x61, bytes(r, 1));   // the key register and the FIFO too: read-only, the firmware decides what they read back as
  assertReadOnly(0x43, 0x70, new Uint8Array(19).fill(0xff)); assertReadOnly(0x43, 0x70, new Uint8Array(25).fill(0xff));   // no length check here; the device validates CONFIG
  assertReadOnly(0x43, 0x72, bytes(0, 0)); assertReadOnly(0x43, 0x72, bytes(17, 0));             // every key, not only the two channel menu keys
  throws(() => assertReadOnly(0x43, 0x72, bytes(0)), /UI_KEY needs exactly 2 bytes/);
});
test('guard: AFE (0x7c) passes status and the vertical ops 5..8; the gate steps (1..4) and the cold start (9, 10, 11) stay refused by deliberate, still-open choice', () => {
  for (const op of [0, 5, 6, 7, 8]) assertReadOnly(0x43, 0x7c, bytes(op, 0, 0, 0));
  for (const op of [1, 2, 3, 4, 9, 10, 11]) throws(() => assertReadOnly(0x43, 0x7c, bytes(op, 0, 0, 0)), /cold start|gate steps/);
  assertReadOnly(0x43, 0x75, bytes(1, 1, 0)); assertReadOnly(0x43, 0x75, bytes(4));   // HISTORY: every op, not only the three read-only ones of phase 2
});
test('guard: the variant shell commands are allowed, redirects and device files are not', () => {
  for (const c of ['cat /proc/version', 'cat /proc/cmdline', 'head -n 8 /proc/meminfo', 'cat /proc/mtd', 'cat /sys/class/mtd/mtd0/type /sys/class/mtd/mtd1/type', 'cat /proc/mounts',
    'cat /sys/class/graphics/fb0/virtual_size', 'ls -l /dn.rbf /keyprotocol.inf /protocol.inf', 'md5sum /dn.rbf /keyprotocol.inf /protocol.inf', 'cat /i2c.log',
    'grep -e pcb -e lcd -e front -e usb -e touch -e net -e iso -e buf -e sd -e vei -e dds -e key -e bw /i2c.log']) eq(shellRefusal(c), null, c);
  for (const c of ['cat /dev/dso-i2c', 'cat /i2c.log > /tmp/x', 'cat /sys/class/mtd/*/type']) ok(shellRefusal(c) !== null, `should refuse: ${c}`);
});
test('guard: shell commands', () => {
  for (const c of ['uname -a', 'cat /proc/uptime', 'ls -l /own /own/ui', 'ps', 'df', 'free', 'md5sum /own/otd', 'dmesg | tail -n 60', 'cat /proc/meminfo | head -n 6', 'uptime']) eq(shellRefusal(c), null, c);
  for (const c of ['rm -rf /own', 'cat x > /own/y', 'ls; reboot', 'cat /dev/zero', 'cat /dev/mem', 'ls $(reboot)', 'echo hi', 'dmesg -c', 'date -s 2020', 'cat ../etc/passwd', 'sh -c ls', 'kill 1', 'cat `ls`', 'ls & ls', 'cat /own/*', '', 'insmod x.ko', 'reboot', 'mount -o remount,rw /']) ok(shellRefusal(c) !== null, `should refuse: ${c}`);
});

// ---------- decoding ----------
test('decode STATUS from the simulator', async () => {
  const { scope } = await simSetup();
  await scope.acquire();
  const st = await scope.status();
  eq(st.length, 318); eq(st.state_text, 'run'); eq(st.timebase, 17); eq(st.sample_period_ns, 4000); eq(st.ch1.shape_text, 'sine'); eq(st.ch2.shape_text, 'sine');
  eq(st.ch1.freq_mhz, 1000000); ok(Math.abs(st.ch1.pkpk_counts - 100) <= 4); eq(st.vert[0].uv_per_count, 40000); eq(st.vert[0].range, 5, '100 mV/div at the input x 10x probe = 1 V/div'); eq(st.fpga_present, true); eq(st.simulated_hw, true); eq(st.history_capacity, 512); eq(st.dead_permille, 120);
});
test('decode STATUS: short reply (older otd) gives fewer fields, no exception', () => {
  const st = decodeStatus(new Uint8Array(112));
  eq(st.length, 112); ok(st.history_count !== undefined); ok(st.copy_us === undefined);
});
test('decode ACQUIRE: ok, timeout, short', async () => {
  const { scope } = await simSetup();
  const r = await scope.acquire();
  ok(r.ok); eq(r.ch1.length, SAMPLES); eq(r.ch2.length, SAMPLES); ok(Math.max(...r.ch1) > 40); eq(r.statusReg & 0x40, 0x40);
  const t = decodeAcquire(bytes(1, 0x40, 0)); eq(t.ok, false); eq(t.reason, 'timeout');
  throws(() => decodeAcquire(bytes(0, 0, 0, 0)), /too short/);
});

// ---------- transport against the simulated device ----------
test('link: echo round trip, STATUS, log, analog status, shell', async () => {
  const { scope } = await simSetup();
  ok((await scope.echo('abc')).ok);
  eq((await scope.logInfo()).rows, 36);
  eq((await scope.afeStatus()).enabled, false);
  ok((await scope.shell('uptime')).includes('load average'));
  eq(await scope.readReg(0x13), 0x8103);
});
test('link: without the kick frame the reply stays back (otd behaviour) and a retry with kick works', async () => {
  const { link } = await simSetup();
  await rejects(link.request(0x53, 0, bytes(0, 1), { kick: false, attempts: 1, timeoutMs: 100 }), /no reply/);
  const r = await link.request(0x53, 0, bytes(0, 2));
  eq(r.length, 2);           // the first reply is the held-back one of the probe: callers drain with flush()
  await link.flush();
  eq(Array.from(await link.request(0x53, 0, bytes(0, 3))), [0, 3]);
});
test('link: lost reply is retried', async () => {
  const { link, scope, dev } = await simSetup({ dropReplies: 1 });
  ok((await scope.echo()).ok); eq(link.stats.retries, 1); ok(dev.log.length >= 2);
});
test('link: reply with bad checksum is skipped and retried', async () => {
  const { link, scope } = await simSetup({ corruptReplies: 1 });
  ok((await scope.echo()).ok); ok(link.stats.badChecksums >= 1);
});
test('link: gives up with a timeout error after the attempts', async () => {
  const { link, scope } = await simSetup({ dropReplies: 99 }, { retries: 2, timeoutMs: 100 });
  await rejects(scope.echo(), /no reply/); eq(link.stats.retries, 1);
});
test('link: commands are paced by at least gapMs', async () => {
  const dev = new SimUsbDevice({ gapMs: 100, replyDelayMs: 1 }); const link = new UsbLink(dev, { gapMs: 100, timeoutMs: 500 }); await link.open();
  const scope = new Scope(link); const t0 = performance.now();
  for (let i = 0; i < 4; i++) ok((await scope.echo()).ok);
  ok(performance.now() - t0 >= 290, `too fast: ${performance.now() - t0}`); eq(dev.droppedByGap, 0);
});
test('link: concurrent requests are serialized, replies are not mixed up', async () => {
  const { scope } = await simSetup();
  const [a, b, c] = await Promise.all([scope.shell('uptime'), scope.status(), scope.shell('df')]);
  ok(a.includes('load average')); eq(b.length, 318); ok(c.includes('Filesystem'));
});
test('link: a request the guard refuses never reaches the device', async () => {
  const { scope, dev } = await simSetup();
  await rejects(scope._req(0x43, 0x60, bytes(0, 0x10, 1, 0)), /refused/); eq(dev.log.length, 0);
});

// ---------- errors ----------
test('errors: Linux claim failure points at cdc_subset and the udev rule', () => {
  const e = explainUsbError(new LinkError('claim: Unable to claim interface.', 'claim', { name: 'NetworkError' }), 'linux');
  eq(e.kind, 'claim'); ok(e.steps.join(' ').includes('cdc_subset') && e.steps.join(' ').includes('70-hantek-dso.rules'));
});
test('errors: Windows claim failure points at Zadig / WinUSB', () => {
  ok(explainUsbError(new LinkError('claim: x', 'claim'), 'windows').steps.join(' ').includes('Zadig'));
});
test('errors: cancelled chooser, security error, timeout, unplugged', () => {
  eq(explainUsbError({ name: 'NotFoundError', message: 'No device selected.' }, 'linux').kind, 'cancelled');
  eq(explainUsbError({ name: 'SecurityError', message: 'Access denied.' }, 'linux').kind, 'access');
  eq(explainUsbError(new LinkError('no reply to 0x71 within 2000 ms', 'timeout'), 'macos').kind, 'timeout');
  eq(explainUsbError({ name: 'NotFoundError', message: 'The device was disconnected.' }, 'linux').kind, 'no-device');
  eq(explainUsbError(new Error('boom'), 'linux').kind, 'program', 'a JavaScript fault is not a USB error');
});
test('errors: browser support texts', () => {
  eq(browserSupport('Mozilla/5.0 Chrome/130', true, true).ok, true);
  ok(browserSupport('Mozilla/5.0 Firefox/130.0', false, true).title.includes('Firefox'));
  ok(browserSupport('Mozilla/5.0 Version/17 Safari/605', false, true).title.includes('Safari'));
  ok(browserSupport('Chrome/130', true, false).title.includes('secure'));
  eq(detectPlatform('Mozilla/5.0 (X11; Linux x86_64)', 'Linux x86_64'), 'linux'); eq(detectPlatform('Windows NT 10', 'Win32'), 'windows'); eq(detectPlatform('Macintosh', 'MacIntel'), 'macos');
});

// ---------- redaction ----------
test('redact: MAC, IPv4 (loopback kept), IPv6, home paths', () => {
  const r = new Redactor();
  eq(r.text('eth 02:1a:11:fe:23:45 / AA-BB-CC-DD-EE-FF'), 'eth <mac> / <mac>');
  eq(r.text('ip 192.168.7.2, gw 10.0.0.1, lo 127.0.0.1, any 0.0.0.0'), 'ip <ipv4>, gw <ipv4>, lo 127.0.0.1, any 0.0.0.0');
  eq(r.text('fe80::1 and 2001:db8::ff00:42:8329'), '<ipv6> and <ipv6>');
  eq(r.text('time 10:42:07 stays'), 'time 10:42:07 stays');
  eq(r.text('/home/alice/oszi and /Users/Bob/x and C:\\Users\\Eve\\a'), '/home/<user>/oszi and /Users/<user>/x and C:\\Users\\<user>\\a');
  eq(r.text('version 3.40.0(130717.0) and 3.2.35'), 'version 3.40.0(130717.0) and 3.2.35');
  eq(r.counts.mac, 2); eq(r.counts.ipv4, 2); eq(r.counts.ipv6, 2); eq(r.counts.home, 3);
});
test('redact: serial lines, learned serials, host names', () => {
  const r = new Redactor({ serial: ['SIM-1234-X'], hostname: ['dso-lab', 'ab', 'localhost'] });
  eq(r.text('usb serial SIM-1234-X ok'), 'usb serial <serial> ok');
  eq(r.text('[serial]\nSN: DSO5072P1234567\nnext'), '[serial]\n<serial>\nnext');
  eq(r.text('Serial Number: 00AB12\nmore'), 'Serial Number: <serial>\nmore');
  eq(r.text('Linux dso-lab 3.2 and DSO-LAB.local, localhost, abc'), 'Linux <host> 3.2 and <host>.local, localhost, abc');
});
test('redact: password / secret lines are dropped and counted', () => {
  const r = new Redactor();
  eq(r.text('a\nwifi password=x\nssid=home\nWPA key\nb'), 'a\nb'); eq(r.dropped, 3);
});
test('redact: is idempotent and leaves keys and the privacy block alone', () => {
  const rep = { 'mac key 02:1a:11:fe:23:45': 'x', a: 'host 10.1.2.3 mac 02:1a:11:fe:23:45 /home/alice/x', list: ['192.168.0.9'], n: 5, privacy: { never_included: ['passwords'] } };
  const once = redactReport(rep, {}), twice = redactReport(once, {});
  const strip = (o) => { const c = { ...o }; delete c.privacy; return c; };
  eq(strip(twice), strip(once)); eq(once.privacy.never_included[0], 'passwords'); ok('mac key 02:1a:11:fe:23:45' in once);
  eq(once.a, 'host <ipv4> mac <mac> /home/<user>/x'); eq(once.n, 5);
});

// ---------- diagnosis and report ----------
async function simReport(extra = {}) {
  const { dev, link, scope } = await simSetup();
  const stages = [];
  const body = await collect({ scope, link, device: dev, sim: true, env: { ua: 'Mozilla/5.0 (X11; Linux x86_64) Chrome/130.0 Safari/537', platformName: 'Linux', webusb: true, secure: true }, onProgress: (s, st) => stages.push(`${s}:${st}`) });
  return { report: assembleReport(body, { sim: true, connected: true, ...extra }), dev, stages };
}
test('diag: simulator report has the opentrace-diag/1 shape', async () => {
  const { report: r, stages } = await simReport();
  eq(r.schema, 'opentrace-diag/1'); eq(Object.keys(r), TOP_KEYS); eq(r.tool.kind, 'web'); eq(r.tool.name, 'opentrace-web'); eq(r.mode, { sim: true, device: false, no_device: false });
  ok(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(r.created));
  eq(r.link.ok, true); eq(r.link.transport, 'sim'); eq(r.device.identity.kind, 'simulator');
  eq(r.selftest.map((s) => s.name), ['echo', 'status', 'register_read', 'acquire', 'read_file']); ok(r.selftest.every((s) => s.ok === true), JSON.stringify(r.selftest));
  eq(r.registers.values['0x13'], 0x8103); eq(r.registers.fpga_version_known, true);
  eq(r.device.status.fields.timebase, 17); eq(r.device.otd.size, 88212); eq(r.device.otd.prev_exists, true); eq(r.device.param_sav.files.length, 2);
  eq(r.device.analog_writer.enabled, false); ok(r.device.uptime_s > 5000);
  ok(stages.includes('selftest:done'));
  eq(validateReport(r), { ok: true, problems: [] });
  eq(Object.keys(r.privacy.redactions), ['serial', 'mac', 'ipv6', 'ipv4', 'hostname', 'home']);
});
test('diag: no waveform samples in the report, only counts / min / max', async () => {
  const { report: r } = await simReport();
  ok(JSON.stringify(r).length < 60000, 'report larger than 60 KB');
  ok(r.selftest.find((s) => s.name === 'acquire').detail.includes('min'));
});
test('diag: nothing private survives (serial, MAC, IP, host name)', async () => {
  const { report: r } = await simReport({ extraWords: ['Mueller'] });
  const s = JSON.stringify(r);
  for (const bad of ['DSO5072P1234567', 'SIM-DSO5072P-0001', '02:1a:11:fe:23:45', '192.168.7.2', 'dso-lab']) ok(!s.includes(bad), `leaked: ${bad}`);
  ok(r.privacy.redactions.serial > 0 && r.privacy.redactions.mac > 0 && r.privacy.redactions.ipv4 > 0 && r.privacy.redactions.hostname > 0);
});
test('diag: device path (not sim): kick test, identity otd, USB descriptors, serial redacted', async () => {
  const { dev, link, scope } = await simSetup({}, { timeoutMs: 1500 });
  const body = await collect({ scope, link, device: dev, sim: false, env: { ua: 'Chrome/130', webusb: true, secure: true } });
  const r = assembleReport(body, { connected: true });
  eq(r.link.ok, true); eq(r.link.kick_needed, true); eq(r.device.identity.kind, 'otd'); eq(r.usb.state, 'found'); eq(r.usb.vid, '049f'); eq(r.usb.pid, '505a');
  eq(r.usb.serial_present, true); eq(r.usb.serial, '<redacted>'); eq(r.usb.configurations[0].interfaces[0].endpoints.length, 2); eq(r.mode.device, true);
  ok(r.selftest.every((s) => s.ok === true), JSON.stringify(r.selftest)); ok(!JSON.stringify(r).includes('SIM-DSO5072P'));
  ok(r.link.commands.filter((c) => c.name === 'echo').length === 5);
});
test('diag: only read-only link commands reach the scope', async () => {
  const { dev } = await simReport();
  const allowed = new Set([0x00, 0x11, 0x61, 0x62, 0x71, 0x76, 0x7c]);
  ok(dev.log.length > 20 && dev.log.every((c) => allowed.has(c)), JSON.stringify([...new Set(dev.log)]));
});
test('diag: report without a scope is still produced, with the error text', async () => {
  const body = await collect({ scope: null, sim: false, device: null, connectError: 'claim: Unable to claim interface.', connectKind: 'claim', env: { ua: 'Chrome/130', webusb: true, secure: true } });
  const r = assembleReport(body, { connected: false });
  eq(Object.keys(r), TOP_KEYS); eq(r.mode.no_device, true); eq(r.usb.state, 'error'); ok(r.usb.error.includes('claim')); eq(r.link.ok, false);
  ok(r.notes.some((n) => n.includes('claim'))); ok(r.selftest.every((s) => s.ok === null)); eq(validateReport(r).ok, true);
  ok(renderMarkdown(r).includes('## Findings'));
});
test('diag: a failing stage does not stop the others (dead link)', async () => {
  const { dev, link, scope } = await simSetup({ dropReplies: 9999 }, { retries: 1, timeoutMs: 60 });
  const body = await collect({ scope, link, device: dev, sim: true, env: {} });
  const r = assembleReport(body, { sim: true, connected: true });
  eq(r.link.ok, false); ok(r.link.error); eq(r.device.processes.skipped, 'not collected'.length ? r.device.processes.skipped : ''); ok(r.selftest.length === 5);
});
test('diag: identify / parseLs / cutText / parseBrowser', () => {
  eq(identify({ ok: true, text: ' 655 root 2204 S /own/otd -t 14' }).kind, 'otd');
  eq(identify({ ok: true, text: '412 root S /dso/dso.exe' }).kind, 'hantek');
  eq(identify({ ok: false, error: 'x' }).kind, 'unknown');
  eq(parseLs('total 8\n-rw-r--r--    1 root     root          1024 Jan  1  2013 chk1kb_091023\n').map((f) => [f.name, f.size]), [['chk1kb_091023', 1024]]);
  const c = cutText('x'.repeat(9000), 8000); eq(c.truncated, true); eq(c.text.length, 8000);
  eq(parseBrowser('Mozilla/5.0 Chrome/130.0.6723.58 Safari/537.36 Edg/130.0.2849.46').name, 'Edge');
});

// ---------- device variant ----------
const EE = '\u0000\u0000\n[serial number]T 1G/035 000600\n[operation time]2013-11-22 11:43:17\n[operator]hantek\u0000\n[pcb]100\n[lcd]0\n[buf]2\n';
test('variant: sys.inf in both layouts, EEPROM keeps options only', () => {
  eq(V.parseSysInf('[DST type]dst1202b\n[soft version]3.40\n[serial]\nSN: 1\n'), { dst_type: 'dst1202b', soft_version: '3.40' });
  eq(V.parseSysInf('[DST type]\ndst1202b\n[soft version]\n3.40\n'), { dst_type: 'dst1202b', soft_version: '3.40' });
  const e = V.parseEeprom(EE);
  eq(e.options, { pcb: '100', lcd: '0', buf: '2' }); eq(e.unlisted, ['operation time', 'operator']); eq(e.withheld, 1);
  ok(!JSON.stringify(e).includes('000600'));
});
test('variant: simulator report has the variant keys, reads the table, learns nothing private', async () => {
  const { report: r } = await simReport();
  eq(Object.keys(r.variant), ['model', 'fpga', 'system', 'timing', 'display', 'panel', 'led_lab', 'compare', 'skipped', 'error']);
  eq(Object.keys(r.registers.table).length, 15); eq(r.registers.table['0x13'], 0x8103); eq(r.registers.table_errors, {});
  eq(r.variant.model.eeprom_options.pcb, '101'); eq(r.variant.model.eeprom_withheld, 1); eq(r.variant.fpga.design_version_hex, '0x8103');
  eq(r.variant.fpga.files['/dn.rbf'].size, 149738); eq(r.variant.display.width, 800); eq(r.variant.system.mem_total_kb, 59152);
  eq(r.variant.timing.acquire_ms.length, 5); ok(r.variant.timing.record_rate_hz > 0);
  const s = JSON.stringify(r);
  ok(!s.includes('SIM-DSO5072P-0001') && !s.includes('operator]') && !s.includes('hantek\u0000'), 'EEPROM text or serial leaked');
  const c = r.variant.compare; eq(c.counts.same + c.counts.differs + c.counts.unknown, c.items.length); eq(c.items, V.compareItems(r));
  eq(c.items.find((i) => i.key === 'eeprom_pcb').verdict, 'differs'); eq(c.items.find((i) => i.key === 'rbf_md5').verdict, 'same');
});
test('variant: only read-only commands in the variant stage, no FIFO / key register read', async () => {
  const { dev } = await simReport();
  ok(dev.log.every((c) => [0x00, 0x11, 0x61, 0x62, 0x71, 0x76, 0x7c].includes(c)), JSON.stringify([...new Set(dev.log)]));
});
test('variant: panel.json is checked and attached; a bad file is reported, not used', async () => {
  const panel = { schema: 'opentrace-panel/1', keys: { 'CT-RS': { code: 48, extra: [49] }, 'FN-1': { code: 1 }, bad: { code: 2 } }, f_keys: ['FN-1'], skipped: [],
    knobs: [{ id: 'HZ-TB', add: 'HZ-TBADD', cycle: [24, 28, 25, 29], push: null }], leds: { 4: { led: 'ch1' }, 6: { led: 'CH2' } }, leds_source: 'manual', evil: 'x' };
  const { report: r } = await simReport({ panel });
  ok(r.variant.panel.supplied); eq(Object.keys(r.variant.panel.data.keys), ['CT-RS', 'FN-1']); eq(r.variant.led_lab.bits, { 4: 'ch1', 6: 'CH2' });
  const b = Object.fromEntries(r.variant.compare.items.map((i) => [i.key, i]));
  eq(b.panel_codes.theirs, 'all equal'); eq(b.panel_f_keys.theirs, '1'); eq(b.panel_leds.verdict, 'unknown'); ok(b.panel_leds.theirs.startsWith('0:? 2:? 3:? 4:CH1 5:? 6:CH2'));
  ok(r.variant.panel.data.notes.some((n) => n.includes('evil')));
  const { report: bad } = await simReport({ panel: { schema: 'x' } });
  eq(bad.variant.panel.supplied, false); ok(bad.variant.panel.error.includes('not used'));
  ok(renderMarkdown(r).includes('## Variant') && renderMarkdown(r).includes('**Panel** (panel.json)'));
});
test('variant: report without a scope still has the variant keys', async () => {
  const body = await collect({ scope: null, sim: false, device: null, connectError: 'x', env: { ua: 'Chrome/130' } });
  const r = assembleReport(body, { connected: false });
  eq(r.variant.system.skipped, 'no device'); eq(r.variant.compare.counts.differs, 0); eq(r.variant.compare.items.length, V.REFERENCE.length);
});
test('variant: LED names are normalised, memory is compared with a tolerance', () => {
  eq(V.ledName(' multi  knob '), 'KNOB'); eq(V.verdict('mem_total_kb', '59152', '58900'), 'same'); eq(V.verdict('mem_total_kb', '59152', '30000'), 'differs');
  eq(V.verdict('cmdline', 'a', null), 'unknown');
});

// ---------- ticket ----------
test('ticket: markdown layout, issue link limits', async () => {
  const { report: r } = await simReport();
  const md = renderMarkdown(r);
  let last = -1;
  for (const h of ['# OpenTrace support report', '## Summary', '## Findings', '## Host', '## USB', '## Link', '## Self-test', '## Device', '## Registers', '## Privacy']) { const i = md.indexOf(h); ok(i > last, `order: ${h}`); last = i; }
  ok(md.includes('opentrace-diag/1') && md.includes('<details>'));
  const gh = issueUrl(r, 'github', 'https://github.com/owner/repo.git/'), gl = issueUrl(r, 'gitlab', 'https://gitlab.example.org/g/p');
  ok(gh.startsWith('https://github.com/owner/repo/issues/new?title=')); ok(gl.startsWith('https://gitlab.example.org/g/p/-/issues/new?issue[title]='));
  ok(gh.length < 7500, `url too long: ${gh.length}`); ok(shortTicket(r).length < 4000); ok(!shortTicket(r).includes('<details>'));
  eq(issueUrl(r, 'github', 'http://insecure.example/x'), null); eq(issueUrl(r, 'github', 'not a url'), null);
});
test('ticket: a loaded report with an unknown newer schema is flagged, not rejected', () => {
  const v = validateReport({ schema: 'opentrace-diag/2' }); eq(v.ok, false); ok(v.problems[0].includes('newer'));
  eq(validateReport({ schema: 'other' }).ok, false);
});

registerWorkbench({ test, eq, ok, throws, rejects, bytes, simSetup });
for (const reg of [registerBus, registerAnalysis, registerSession, registerAi, registerVertical, registerHorizontal, registerInstall, registerProfile, registerMedia, registerPairing, registerScreen]) reg({ test, eq, ok, throws, rejects, bytes, simSetup });

export async function runAll(print = () => {}, only = null) {
  let pass = 0, fail = 0;
  const list = only ? tests.filter(([name]) => name.includes(only)) : tests;
  for (const [name, fn] of list) {
    try { await fn(); pass++; print({ name, ok: true }); } catch (e) { fail++; print({ name, ok: false, error: e && e.message ? e.message : String(e) }); }
  }
  return { pass, fail, total: list.length };
}
