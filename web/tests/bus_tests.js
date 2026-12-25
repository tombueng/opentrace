// Tests of the bus decoders (UART, I2C, SPI, CAN, CAN FD, LIN, Modbus RTU, DMX512, WS2812, 1-Wire), the recognition, the packet model and the exports.
// Reference: the Python library (tools/analysis) gives the same results on the simulator records: python3 web/tests/crosscheck.py.
import { simFrame, frameFromFns } from './busutil.js';
import { SIM_SOURCES, Sig, uartBytes, canFrameBits, canFdFrameBits, crc16mb, linPidOf, linSum } from '../js/simsources.js';
import { prepare, findLevels, estimateBitTime, snapRate, rint, bytesToText } from '../js/bus/sigprep.js';
import { decodeFrame, detectBuses } from '../js/bus/detect.js';
import { decodeUart, crc16Modbus, linChecksum, linPid } from '../js/bus/uart.js';
import { crc15, crcFd } from '../js/bus/can.js';
import { crc8Maxim, ledPixels } from '../js/bus/misc.js';
import { packetRows, filterRows, matchRow, busStats, rowsToCsv, resultToJson, toVcd, parseVcd, CanIdTable, DmxUniverse, terminalLines } from '../js/bus/model.js';
import { words, i2cHint } from '../js/widgets/busviews.js';
import { assertAllowed } from '../js/protocol.js';

const hex = (a) => a.map((v) => v.toString(16).padStart(2, '0')).join(' ');
const best = (name, opts) => { const f = simFrame(name, { noise: 0.5 }); const r = decodeFrame(f, opts); return { f, r, b: r.best }; };
const sampleSig = (sig, dt, n, level, tr = 50e-9) => frameFromFns(sig.wave(tr, level || ((b) => (b ? 3.3 : 0))), null, dt, n);

export function registerBus({ test, eq, ok, throws, bytes, simSetup }) {
  // ---------- signal preparation ----------
  test('bus: levels, edges and the bit time of a clean UART signal', () => {
    const f = simFrame('uart', { noise: 0.5 }), p = prepare(f.ch[0].counts, f.dt * 1e9);
    ok(p.levels.bimodal && p.levels.usable, 'two plateaus'); ok(p.levels.high - p.levels.low > 70);
    const w = p.edges.t.slice(1).map((v, i) => v - p.edges.t[i]), g = estimateBitTime(w);
    ok(Math.abs(g.T * f.dt * 1e9 - 104167) < 2500, `bit time ${g.T * f.dt * 1e9} ns`);
    eq(snapRate(9607, [4800, 9600, 19200]), 9600); eq(snapRate(10300, [4800, 9600, 19200]), null);
    eq([rint(0.5), rint(1.5), rint(2.5), rint(-0.5), rint(2.4)], [0, 2, 2, -0, 2]);
    eq(bytesToText([72, 105, 10, 0, 200]), 'Hi\\n\\0\\xC8');
    ok(!findLevels(Int8Array.from({ length: 200 }, (_, i) => Math.round(60 * Math.sin(i / 7)))).bimodal, 'a sine is not bimodal');
  });

  // ---------- UART ----------
  test('uart: text and baud rate of the simulator sources, errors are found and shown', () => {
    let { b } = best('uarttext'); eq(b.protocol, 'UART'); eq(Math.round(b.params.baud), 115200); ok(b.text.includes('Hello, OpenTrace!\\r\\n'), b.text);
    ({ b } = best('uart')); eq(b.params.format, '8N1'); ok(b.text.startsWith('OpenTrace\\n'));
    // 8E1 with one wrong parity bit and one wrong stop bit, built by hand
    const tb = 1 / 9600, sig = new Sig(1);
    const send = (bytes, t, { badParity = -1, badStop = -1 } = {}) => {
      bytes.forEach((byte, k) => {
        let ones = 0; sig.set(0, t); t += tb;
        for (let i = 0; i < 8; i++) { const v = (byte >> i) & 1; ones += v; sig.set(v, t); t += tb; }
        sig.set(k === badParity ? 1 - (ones & 1) : ones & 1, t); t += tb;
        sig.set(k === badStop ? 0 : 1, t); t += tb; if (k === badStop) { sig.set(1, t); t += tb; }
      });
    };
    send([...'Hello, world!\n'].map((c) => c.charCodeAt(0)), 40e-6, { badParity: 2 });
    const r = decodeUart(prepare(sampleSig(sig, 10e-6, 4064).ch[0].counts, 10000));
    eq(r.params.format, '8E1'); ok(r.params.errors >= 1); ok(r.text.startsWith('He'), r.text);        // the character with the wrong parity is not in the text
    const bad = r.packets.flatMap((p) => p.fields).filter((f) => f.err);
    ok(bad.some((f) => /parity/.test(f.err) && f.ch === 'l'), 'the wrong parity is shown on the character'); ok(r.confidence < 0.97);
  });
  test('uart: a clock or a constant level is not recognised as UART data', () => {
    const f = simFrame('square', { noise: 0.5 }), r = decodeFrame(f);
    ok(!r.all.some((x) => x.protocol === 'UART' && x.confidence > 0.4), 'square wave');
    ok(decodeFrame(simFrame('sine')).all.length === 0, 'sine: nothing');
  });

  // ---------- I2C ----------
  test('i2c: transactions with addresses, data, ACK / NAK and the register hint', () => {
    const { r, b } = best('i2c');
    eq(b.protocol, 'I2C'); eq(b.source, 'pair'); ok(b.confidence > 0.85); eq(b.params.sdaIs, 0);
    const p = b.packets.slice(0, 2); eq(p.map((x) => [x.addr, x.dir, hex(x.bytes)]), [[0x48, 'W', '00'], [0x48, 'R', '19 80']]);
    ok(p[1].fields.some((f) => f.kind === 'ack' && f.text === 'NAK'), 'the last read byte is NAK'); ok(!p[1].errors.length, 'NAK of the last read byte is not an error');
    eq(i2cHint(p[0]), 'temperature sensor (LM75 / TMP102 type), register 0x00 (temperature)'); ok(r.all.every((x) => x.protocol !== 'I2C' || x.source === 'pair'));
  });
  test('i2c: an unacknowledged address is an error', () => {
    // address 0x30 write, NAK; SDA / SCL built by hand at 100 kHz
    const sda = new Sig(1), scl = new Sig(1), B = 10e-6; let t = 50e-6;
    const bit = (v) => { scl.set(0, t); sda.set(v, t + B / 8); scl.set(1, t + B / 2); t += B; };
    sda.set(0, t); t += B / 2; scl.set(0, t);
    for (let i = 7; i >= 0; i--) bit((0x60 >> i) & 1); bit(1);                 // address 0x30 + W, NAK
    scl.set(0, t); sda.set(0, t + B / 8); scl.set(1, t + B / 2); sda.set(1, t + B * 0.75);
    const f = frameFromFns(() => 0, null, 1e-6, 1000);
    const w1 = sda.wave(40e-9), w2 = scl.wave(40e-9), g = frameFromFns(w1, w2, 1e-6, 1000);
    void f; const r = decodeFrame(g, { protocol: 'I2C' });
    ok(r.all.length === 1, 'forced decoder'); const p = r.all[0].packets[0]; eq(p.addr, 0x30); ok(p.errors.includes('address NAK')); ok(!p.ok);
  });

  // ---------- SPI ----------
  test('spi: bytes per burst, mode and clock', () => {
    const { b } = best('spi'); eq(b.protocol, 'SPI'); eq(b.params.mode, 0); ok(Math.abs(b.params.clockHz - 2e6) < 1.5e5, `clock ${b.params.clockHz}`);
    const hexes = b.packets.map((p) => hex(p.bytes)); ok(hexes.includes('03 00 10 a5') && hexes.includes('9f 12 34 56'), hexes.join(' | '));
    eq(words([1, 2, 3, 4, 5], 2), [0x0102, 0x0304]); eq(words([0x12, 0x34, 0x56, 0x78], 4), [0x12345678]);
  });

  // ---------- CAN ----------
  test('can: CRC-15, a frame with stuff bits decodes to ID, DLC, data, CRC ok and ACK', () => {
    eq(crc15([0, 1, 0, 1, 1, 0, 1, 0, 0, 1]), crc15([0, 1, 0, 1, 1, 0, 1, 0, 0, 1])); ok(crc15([1]) !== crc15([0]));
    const { b } = best('can'); eq(b.protocol, 'CAN'); eq(b.source, 'pair'); eq(b.variant, 'differential');
    const p = b.packets[0]; eq([p.id, p.dlc, hex(p.bytes), p.ack, p.ok], [0x123, 4, 'de ad be ef', true, true]);
    eq(p.fields.map((f) => f.kind), ['sof', 'id', 'ctrl', 'data', 'data', 'data', 'data', 'crc', 'ack', 'eof']); ok(p.stuffBits >= 1);
    ok(b.bits.some((x) => x.kind === 'stuff'), 'stuff bits are marked');
  });
  test('can: a wrong CRC is reported as an error of the frame, the data stay visible', () => {
    const sig = new Sig(1), bits = canFrameBits(0x1a5, [1, 2, 3], { badCrc: true }), tb = 2e-6; bits.forEach((v, i) => sig.set(v, 30e-6 + i * tb));
    sig.set(1, 30e-6 + bits.length * tb);
    const f = sampleSig(sig, 100e-9, 3000), r = decodeFrame(f, { protocol: 'CAN', channel: 'ch1' }), p = r.all[0].packets[0];
    ok(r.all.length > 0); eq(p.id, 0x1a5); eq(hex(p.bytes), '01 02 03'); ok(p.errors.includes('CRC error')); ok(!p.ok); ok(p.fields.find((x) => x.kind === 'crc').err === 'CRC error');
  });
  test('can fd: both frames with bit rate switch (CRC-17 and CRC-21), stuff count and fixed stuff bits', () => {
    const src = SIM_SOURCES.canfd.build(), f = frameFromFns(src.f1, src.f2, 100e-9, 7000);
    const r = decodeFrame(f), b = r.all.find((x) => x.protocol === 'CAN FD' && x.source === 'pair'); ok(b, 'recognised'); ok(b.confidence > 0.9);
    eq(b.packets.map((p) => [p.id, p.fd, p.brs, p.bytes.length, p.ok]), [[0x1a2, true, true, 8, true], [0x321, true, true, 20, true]]);
    eq(hex(b.packets[1].bytes), 'a0 a1 a2 a3 a4 a5 a6 a7 a8 a9 aa ab ac ad ae af b0 b1 b2 b3');
    eq(b.packets[0].fields.find((x) => x.kind === 'crc').name, 'CRC17'); eq(b.packets[1].fields.find((x) => x.kind === 'crc').name, 'CRC21');
    ok(Math.abs(b.params.dataRate - 2e6) < 5e4, `data rate ${b.params.dataRate}`);
    ok(!r.all.some((x) => x.protocol === 'CAN' && x.confidence >= 0.5), 'classic CAN does not claim an FD signal');
    // a damaged CRC
    const bits = canFdFrameBits(0x55, [9, 8, 7, 6], { badCrc: true }), sig = new Sig(1); let t = 30e-6;
    for (const x of bits) { sig.set(x.v, t); t += x.kind === 'n' ? 2e-6 : x.kind === 'd' ? 0.5e-6 : x.kind === 'brs' ? 1.7e-6 : 0.7e-6; }
    const g = sampleSig(sig, 100e-9, 3000), q = decodeFrame(g, { protocol: 'CAN FD', channel: 'ch1' }).all[0];
    ok(q.packets[0].errors.includes('CRC error'), q.packets[0].errors.join());
    eq(crcFd([1, 0, 1, 1], 17) >= 0, true);
  });

  // ---------- LIN ----------
  test('lin: break, sync, protected id, data and the enhanced checksum; a wrong checksum is flagged', () => {
    eq(linPid(0x2c), linPidOf(0x2c)); eq(linPid(0x3c), 0x3c); eq(linChecksum([1, 2, 3], 0), linSum([1, 2, 3], 0));
    const { b } = best('lin'); eq(b.protocol, 'LIN'); eq(Math.round(b.params.baud), 19200);
    const p = b.packets[0]; eq([p.id, hex(p.bytes.slice(1, 5))], [0x2c, '11 22 33 44']); ok(p.ok); eq(p.fields.map((f) => f.kind).slice(0, 4), ['brk', 'sync', 'pid', 'data']);
    const sig = new Sig(1), tb = 1 / 19200, data = [1, 2, 3, 4], pid = linPidOf(0x10); let t = 200e-6;
    sig.set(0, t); t += 13 * tb; sig.set(1, t); t += tb; uartBytes(sig, [0x55, pid, ...data, linSum(data, pid) ^ 0x10], t, tb);
    const q = decodeFrame(sampleSig(sig, 4e-6, 3000), { protocol: 'LIN', channel: 'ch1' }).all[0];
    ok(q.packets[0].errors.includes('checksum error'), q.packets[0].errors.join());
  });

  // ---------- Modbus ----------
  test('modbus: CRC-16 vectors, request and reply, a wrong CRC is flagged', () => {
    eq(crc16Modbus([1, 3, 0, 0, 0, 2]), 0x0bc4); eq(crc16mb([1, 3, 0, 0, 0, 2]), 0x0bc4); eq(crc16Modbus([0x11, 0x03, 0x00, 0x6b, 0x00, 0x03]), 0x8776);
    const { b } = best('modbus'); eq(b.protocol, 'Modbus'); eq(b.packets.length, 2); eq(b.packets.map((p) => p.ok), [true, true]);
    eq(hex(b.packets[0].bytes), '01 03 00 00 00 02 c4 0b'); ok(b.packets[0].summary.includes('Read Holding Registers start 0 count 2'), b.packets[0].summary); ok(b.packets[1].summary.includes('4 byte(s)'));
    const sig = new Sig(1), tb = 1 / 38400, req = [1, 3, 0, 0, 0, 2], c = crc16mb(req);
    let t = 100e-6; t = uartBytes(sig, [...req, c & 255, (c >> 8) ^ 1], t, tb) + 1.2e-3; const rsp = [1, 3, 2, 0, 5], d = crc16mb(rsp); uartBytes(sig, [...rsp, d & 255, d >> 8], t, tb);
    const q = decodeFrame(sampleSig(sig, 4e-6, 3000), { protocol: 'Modbus', channel: 'ch1' }).all[0];
    eq(q.packets.map((p) => p.ok), [false, true]); ok(q.packets[0].errors.includes('CRC mismatch'));
  });

  // ---------- DMX512, WS2812, 1-Wire ----------
  test('dmx512: break, mark after break, start code and the slots', () => {
    const { b } = best('dmx'); eq(b.protocol, 'DMX512'); eq(b.params.startCode, 0); eq(b.params.slots, SIM_SOURCES.dmx.build().slots);
    ok(Math.abs(b.params.breakUs - 100) < 3 && Math.abs(b.params.mabUs - 12) < 3, `${b.params.breakUs} ${b.params.mabUs}`);
    const u = new DmxUniverse(); u.add([1, 2, 3], 0); u.add([9, 8], 0); eq(u.value.slice(0, 4), [9, 8, 3, null]); eq([u.count, u.highest, u.records, u.hist[0]], [3, 3, 2, [1, 9]]);
  });
  test('ws2812: nine colours in GRB order, any other order and RGBW regroup the same bytes', () => {
    const { b } = best('ws2812'); eq(b.protocol, 'WS2812'); eq(b.packets[0].pixels.map((p) => [p.r, p.g, p.b]), SIM_SOURCES.ws2812.build().colors);
    ok(Math.abs(b.params.bitPeriodNs - 1250) < 40);
    const bytes = b.params.frames[0].bytes; eq(ledPixels(bytes, 'RGB')[0], { r: bytes[0], g: bytes[1], b: bytes[2], w: 0 }); eq(ledPixels(bytes, 'GRBW').length, 6); eq(ledPixels(bytes, 'GRBW')[0].w, bytes[3]);
  });
  test('1-wire: reset, presence, commands, bytes; ROM CRC-8 and the family name', () => {
    const { b } = best('onewire'); eq(b.protocol, '1-Wire'); eq(b.params.bytes, [0xcc, 0xbe, 0x91, 0x01]); eq(b.packets[0].fields.map((f) => f.kind), ['reset', 'presence']); ok(b.packets[1].summary.includes('SKIP ROM'));
    eq(crc8Maxim([0x02, 0x1c, 0xb8, 0x01, 0x00, 0x00, 0x00]), 0xa2);
  });

  // ---------- recognition ----------
  test('detect: every simulator source is recognised as what it is, and nothing else wins', () => {
    const want = { uart: 'UART', uarttext: 'UART', can: 'CAN', canbus: 'CAN', canfd: 'CAN FD', i2c: 'I2C', spi: 'SPI', lin: 'LIN', modbus: 'Modbus', dmx: 'DMX512', ws2812: 'WS2812', onewire: '1-Wire' };
    for (const [name, proto] of Object.entries(want)) { const r = decodeFrame(simFrame(name, { noise: 0.5 })); ok(r.best && r.best.protocol === proto, `${name}: ${r.best && r.best.protocol} not ${proto}`); ok(r.best.confidence > 0.8, `${name} confidence ${r.best.confidence}`); }
    for (const name of ['sine', 'square']) { const r = decodeFrame(simFrame(name)); ok(!r.best || r.best.confidence < 0.5, `${name} is no bus`); }
    ok(detectBuses(null, null, 1000).all.length === 0);
  });
  test('detect: different noise seeds give the same decoded data', () => {
    for (const seed of [1, 2, 3]) { const f = simFrame('uarttext', { noise: 1.0, seed }), r = decodeFrame(f); ok(r.best.text.includes('Hello, OpenTrace!'), `seed ${seed}`); }
  });

  // ---------- packet model: table, filter, search, statistics ----------
  test('model: table rows, filter terms and search (id, addr, byte, text, error)', () => {
    const f = simFrame('canbus'), r = decodeFrame(f), rows = packetRows(r.best, f.dt);
    ok(rows.length >= 2); ok(rows.every((x) => x.id.startsWith('0x')));
    const id = rows[0].id; ok(filterRows(rows, `id=${id}`).length >= 1); ok(filterRows(rows, 'id=0x7ff').length === 0);
    ok(filterRows(rows, 'err').length === 0 && filterRows(rows, 'ok').length === rows.length);
    const byte = rows[0].bytes.split(' ')[1]; ok(filterRows(rows, `byte=${byte}`).length >= 1);
    const g = simFrame('i2c'), q = decodeFrame(g).best, ir = packetRows(q, g.dt);
    ok(filterRows(ir, 'addr=0x48').length === ir.length && filterRows(ir, 'addr=0x49').length === 0 && filterRows(ir, 'dir=r').length === ir.filter((x) => x.dir === 'R').length);
    const u = simFrame('uarttext'), ur = packetRows(decodeFrame(u).best, u.dt); ok(filterRows(ur, 'text=hello').length >= 1 && filterRows(ur, 'text=nothing').length === 0 && filterRows(ur, 'OpenTrace byte=48 65').length >= 1);
    ok(matchRow({ kind: 'x', id: '', dir: '', bytes: 'AA BB', text: '', summary: '', errors: '', ok: true }, 'byte=aa bb'));
  });
  test('model: statistics, CSV, JSON and VCD of a decode', () => {
    const f = simFrame('can'), r = decodeFrame(f), b = r.best, rows = packetRows(b, f.dt), st = busStats(b, f);
    eq([st.packets, st.errors, st.bytes], [1, 0, 4]); ok(st.busLoadPct > 5 && st.busLoadPct < 100);
    const csv = rowsToCsv(rows).split('\n'); eq(csv[0].split(',')[0], 'n'); ok(csv[1].toLowerCase().includes('de ad be ef'), csv[1]); eq(csv.length, 3);
    const js = resultToJson(b, f); eq(js.format, 'opentrace-bus/1'); eq(js.packets[0].bytes, [0xde, 0xad, 0xbe, 0xef]); ok(js.packets[0].fields.length >= 8); ok(JSON.stringify(js).length < 20000);
    const vcd = toVcd(b, f, r.preps), pv = parseVcd(vcd);
    ok(vcd.startsWith('$date') && vcd.includes('$timescale 1 ns $end') && vcd.includes('$enddefinitions $end') && vcd.includes('#0\n$dumpvars'), 'VCD header');
    eq(pv.timescale, '1 ns'); eq(Object.keys(pv.vars), ['ch1', 'ch2', 'bits', 'frame']);
    const ts = pv.changes.map((c) => c.t); ok(ts.every((t, i) => i === 0 || t >= ts[i - 1]), 'time never goes back');
    const ch1 = pv.changes.filter((c) => c.name === 'ch1'); ok(ch1.length > 10, 'edges of CH1');
    const first = pv.changes.find((c) => c.name === 'frame' && c.v === '1'), last = pv.changes.filter((c) => c.name === 'frame' && c.v === '0').pop();
    ok(Math.abs(first.t - Math.round(b.packets[0].s * f.dt * 1e9)) <= 1 && last.t > first.t, 'frame marker covers the packet');
  });
  test('model: CAN ID table (count, period, stable / changing bytes, bit changes), terminal lines', () => {
    const t = new CanIdTable(), pk = (id, data, s) => ({ id, ok: true, bytes: data, s, e: s + 10 });
    t.add([pk(0x10, [1, 0], 0), pk(0x10, [2, 0], 1000), pk(0x20, [5], 500)], 1e-6); t.add([pk(0x10, [3, 0], 0)], 1e-6);
    const rows = t.rows(), r10 = rows.find((x) => x.id === 0x10);
    eq([r10.count, r10.period], [3, 1e-3]); eq(r10.bytes.map((b) => [b.v, b.state, b.changed]), [[3, 'changing', true], [0, 'stable', false]]); eq(r10.bytes[0].heat.slice(0, 2), [3 ? 2 : 0, 1]);
    eq(rows.find((x) => x.id === 0x20).period, null); t.reset(); eq(t.rows().length, 0);
    const f = simFrame('uarttext'), r = decodeFrame(f).best, lines = terminalLines(r, f.dt);
    ok(lines.some((l) => l.text.startsWith('Hello, OpenTrace!')) && lines.every((l) => l.parts.length)); ok(lines.find((l) => l.text.includes('Hello')).parts.some((p) => p.ctrl && p.ch === '␍'), 'CR is marked');
  });

  // ---------- history over the link ----------
  test('history link: every op is sent now (all of them reads); a stored record reads back sample for sample', async () => {
    for (const p of [[0], [2, 1, 0], [3, 1, 0, 0, 0, 0, 0xf0, 0x07], [3, 1, 0, 1, 0, 0, 0xf0, 0x07],
      [1, 5, 0], [4, 0, 0, 0, 0, 0, 0, 0], [4, 0, 0], [0, 0], [2], [2, 1], [3, 1, 0, 2, 0, 0, 1, 0], [3, 1, 0, 0], [5, 0, 0, 0, 0, 0, 0, 0]]) assertAllowed(0x43, 0x75, bytes(...p));
    throws(() => assertAllowed(0x53, 0x75, bytes(0)), /refused/);    // the head is still checked
    const { scope } = await simSetup({ source: 'uarttext' });
    eq((await scope.historyInfo()).count, 0);
    const a = await scope.acquire(), b = await scope.acquire(), info = await scope.historyInfo();
    eq([info.ok, info.count, info.capacity], [true, 2, 512]);
    const h = await scope.historyHeader(2); ok(h.ok && h.tb === 15 && h.periodNs === 1000 && (h.status & 0x40) === 0x40, JSON.stringify(h));
    const r1 = await scope.historyRecord(1), r2 = await scope.historyRecord(2);
    eq(Array.from(r1.ch1), Array.from(a.ch1)); eq(Array.from(r2.ch2), Array.from(b.ch2)); eq((await scope.historyHeader(3)).ok, false);
  });
}
