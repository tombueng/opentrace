// The picture of the scope's screen (js/screenshot.js, js/simscreen.js, SCREEN 0x66): codec, fetch against the simulator, the answers of an old firmware, and the live feed
// (rate, visibility, pause, one request at a time) with fake timers.
import { rleEncode, rleDecode, rgb565ToRgba, rgbaToRgb565, fetchScreen, buildScreenRequest, ScreenFeed, ScreenUnavailable, OLD_FIRMWARE_TEXT, SCREEN_PIXELS, SCREEN_RAW_BYTES } from '../js/screenshot.js';
import { assertAllowed, CMD, Scope } from '../js/protocol.js';
import { HEAD_DEBUG } from '../js/frame.js';
import { SimUsbDevice } from '../js/sim.js';
import { UsbLink } from '../js/usb.js';
import { COL } from '../js/simscreen.js';

export function registerScreen({ test, eq, ok, throws, rejects }) {
  async function setup(opts = {}) {
    const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1, ...opts });
    const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 800 }); await link.open();
    return { dev, sim: dev.scope, scope: new Scope(link) };
  }
  const inGrid = (px, c) => { let n = 0; for (let y = 36; y < 436; y++) for (let x = 14; x < 654; x++) if (px[y * 800 + x] === c) n++; return n; };
  const lcg = (seed) => () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0);

  test('screen codec: RLE round trip, never longer than 1.01 times the raw picture, bad streams are refused', () => {
    const r = lcg(7), noisy = new Uint16Array(SCREEN_PIXELS).map(() => r() >>> 16), flat = new Uint16Array(SCREEN_PIXELS).fill(0x1234);
    const mixed = new Uint16Array(SCREEN_PIXELS).map((_, i) => ((i >> 3) % 5 === 0 ? i & 0xffff : 7));
    for (const px of [noisy, flat, mixed]) { const z = rleEncode(px); eq(Array.from(rleDecode(z).subarray(0, 5000)), Array.from(px.subarray(0, 5000))); ok(rleDecode(z).every((v, i) => v === px[i])); ok(z.length <= SCREEN_RAW_BYTES * 1.01, `${z.length}`); }
    ok(rleEncode(flat).length <= 9000, 'a flat picture is tiny (3 bytes per 128 pixels)');
    throws(() => rleDecode(Uint8Array.of(0x7f, 0, 0), 10), /bad literal run/); throws(() => rleDecode(Uint8Array.of(0xff, 1, 2), 10), /bad repeat run/);
    throws(() => rleDecode(Uint8Array.of(0x80, 1, 2), 10), /1 of 10 pixels/);
    eq(Array.from(rleEncode(Uint16Array.of(5, 5, 6, 7, 7, 7))), [0x81, 5, 0, 0x00, 6, 0, 0x82, 7, 0]);       // the same bytes the firmware makes: run, one literal, run
  });
  test('screen codec: RGB565 to RGBA keeps black and white, and back', () => {
    const rgba = rgb565ToRgba(Uint16Array.of(0, 0xffff, 0xf800, 0x07e0, 0x001f));
    eq(Array.from(rgba), [0, 0, 0, 255, 255, 255, 255, 255, 255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 255]);
    eq(Array.from(rgbaToRgb565(rgba)), [0, 0xffff, 0xf800, 0x07e0, 0x001f]);
  });
  test('screen guard: SCREEN needs the 7 byte request and nothing else', () => {
    assertAllowed(HEAD_DEBUG, CMD.SCREEN, buildScreenRequest(0, 60000, 3));
    for (const n of [0, 4, 6, 8]) throws(() => assertAllowed(HEAD_DEBUG, CMD.SCREEN, new Uint8Array(n)), /SCREEN needs/);
  });
  test('screen fetch: the simulator hands out the whole picture in pieces, raw and run-length coded, with the same pixels', async () => {
    const { sim, scope } = await setup();
    await scope.acquire();
    const a = await scope.screen({ rle: true }), b = await scope.screen({ rle: false });
    eq(a.rgb565.length, SCREEN_PIXELS); ok(a.rgb565.every((v, i) => v === b.rgb565[i]));
    eq([a.info.rle, b.info.rle, b.info.bytes, b.info.requests], [true, false, SCREEN_RAW_BYTES, 13]); ok(a.info.bytes < SCREEN_RAW_BYTES / 4 && a.info.requests <= 2, `${a.info.bytes}`);
    eq(sim.screens, 2);
    const px = (x, y) => a.rgb565[y * 800 + x];
    eq(px(5, 5), COL.bar); eq(px(700, 60), COL.card);       // the bar, a card
    ok(inGrid(a.rgb565, COL.axis) > 500 && inGrid(a.rgb565, COL.grid) > 500, 'the grid');
    ok(inGrid(a.rgb565, COL.ch1) > 600, `the trace of CH1 is drawn (${inGrid(a.rgb565, COL.ch1)} pixels)`);
  });
  test('screen fetch: a picture without a record has the grid but no trace; a channel that is off has none', async () => {
    const { sim, scope } = await setup();
    const a = await scope.screen(); eq([inGrid(a.rgb565, COL.ch1), inGrid(a.rgb565, COL.ch2)], [0, 0]);
    await scope.acquire(); sim.front.on[0] = 0; const b = await scope.screen(); eq(inGrid(b.rgb565, COL.ch1), 0); ok(inGrid(b.rgb565, COL.ch2) > 0);
  });
  test('screen fetch: the picture is frozen at offset 0, another picture only starts at the next offset 0', async () => {
    const { sim, scope } = await setup();
    await scope.acquire();
    const req = (o, c, f) => scope._req(HEAD_DEBUG, CMD.SCREEN, buildScreenRequest(o, c, f));
    const first = await req(0, 100, 3), again = await req(0, 100, 3);
    eq(first[0], 0); eq(Array.from(first.subarray(1, 5)), Array.from(again.subarray(1, 5)));
    const p1 = await req(100, 100, 3); await scope.acquire(); sim.front.on[1] = 0; const p2 = await req(100, 100, 3); eq(Array.from(p1), Array.from(p2));     // the piece does not change with the screen
    eq((await req(100, 10, 2))[0], 3, 'frozen coded, asked raw: start again at offset 0');
    eq((await req(0x7fffffff, 10, 3))[0], 2);
  });
  test('screen fetch: an old firmware is explained in plain words, once, without a retry storm', async () => {
    const { sim, scope } = await setup(); sim.noScreen = true;
    const e = await scope.screen().then(() => null, (x) => x);
    ok(e instanceof ScreenUnavailable && e.message === OLD_FIRMWARE_TEXT && /Update otd/.test(e.message)); eq(sim.screens || 0, 0);
    let calls = 0; await rejects(fetchScreen(async () => { calls++; return new Uint8Array(0); }), /Update otd/); eq(calls, 1);
  });
  test('screen fetch: a lost frozen copy (code 3) starts the picture again, at most twice', async () => {
    const enc = rleEncode(new Uint16Array(SCREEN_PIXELS).fill(9)), half = enc.length >> 1, offs = [];
    const piece = (o) => { const part = o === 0 ? enc.subarray(0, half) : enc.subarray(o); const out = new Uint8Array(5 + part.length); new DataView(out.buffer).setUint32(1, enc.length, true); out.set(part, 5); return out; };
    const r = await fetchScreen(async (p) => { const o = new DataView(p.buffer).getUint32(0, true); offs.push(o); if (o && offs.length === 2) return Uint8Array.of(3); return piece(o); }, { rle: true });
    ok(r.rgb565.every((v) => v === 9)); eq(offs, [0, half, 0, half]);
    let n = 0; await rejects(fetchScreen(async (p) => { n++; return new DataView(p.buffer).getUint32(0, true) ? Uint8Array.of(3) : piece(0); }), /lost again and again/); eq(n, 6);
  });

  // ---------- the live feed ----------
  function clock() {
    const c = { t: 0, timers: [], now: () => c.t };
    c.setTimer = (fn, ms) => { const h = { fn, at: c.t + ms }; c.timers.push(h); return h; };
    c.clearTimer = (h) => { c.timers = c.timers.filter((x) => x !== h); };
    c.advance = async (ms) => { const end = c.t + ms; for (;;) { c.timers.sort((a, b) => a.at - b.at); const h = c.timers[0]; if (!h || h.at > end) break; c.timers.shift(); c.t = Math.max(c.t, h.at); h.fn(); for (let i = 0; i < 5; i++) await Promise.resolve(); } c.t = end; };
    return c;
  }
  const mkFeed = (c, opts = {}) => { const log = { frames: 0, states: [], fetches: 0 }; const feed = new ScreenFeed({ fetch: async () => { log.fetches++; if (opts.fail) throw opts.fail(); c.t += opts.cost || 0; return { rgb565: new Uint16Array(1), info: {} }; }, onFrame: () => { log.frames++; }, onState: (s) => log.states.push(s), visible: opts.visible || (() => true), rate: opts.rate ?? 1, ...c }); return { feed, log }; };
  test('screen feed: at most the chosen rate, the time of a fetch counts, nothing while paused', async () => {
    const c = clock(), { feed, log } = mkFeed(c, { rate: 2, cost: 100 });
    feed.start(); await c.advance(4000); ok(log.frames >= 7 && log.frames <= 9, `${log.frames} pictures in 4 s at 2 / s`);
    feed.setPaused(true); const n = log.frames; await c.advance(5000); eq(log.frames, n); eq(feed.state, 'paused');
    feed.setPaused(false); await c.advance(600); ok(log.frames > n); feed.setRate(0.5); const m = log.frames; await c.advance(4100); ok(log.frames - m <= 3, `${log.frames - m}`);
    feed.stop(); const k = log.fetches; await c.advance(5000); eq(log.fetches, k); eq(feed.state, 'idle');
  });
  test('screen feed: nothing is requested while the window is not visible', async () => {
    const c = clock(); let vis = false; const { feed, log } = mkFeed(c, { visible: () => vis });
    feed.start(); await c.advance(5000); eq(log.fetches, 0); eq(feed.state, 'hidden'); vis = true; await c.advance(1000); ok(log.fetches >= 1); eq(feed.state, 'running');
  });
  test('screen feed: an old firmware stops it for good, other errors slow it down, retry() starts again', async () => {
    let c = clock(), r = mkFeed(c, { fail: () => new ScreenUnavailable('old') });
    r.feed.start(); await c.advance(20000); eq(r.log.fetches, 1); eq(r.feed.state, 'unsupported'); r.feed.retry(); await c.advance(100); eq(r.log.fetches, 2);
    c = clock(); r = mkFeed(c, { fail: () => new Error('boom') }); r.feed.start(); await c.advance(60000); ok(r.log.fetches >= 5 && r.log.fetches <= 12, `${r.log.fetches} tries in 60 s`); eq(r.feed.state, 'error');
  });
  test('screen feed: one request at a time and nudge() brings the next picture soon', async () => {
    const c = clock(); let inflight = 0, max = 0; const feed = new ScreenFeed({ fetch: async () => { inflight++; max = Math.max(max, inflight); await new Promise((res) => c.setTimer(res, 300)); inflight--; return { rgb565: new Uint16Array(1), info: {} }; }, ...c, rate: 4 });
    feed.start(); await c.advance(3000); eq(max, 1);
    const c2 = clock(), { feed: f2, log } = mkFeed(c2, { rate: 0.5 }); f2.start(); await c2.advance(100); const n = log.frames; f2.nudge(); await c2.advance(400); eq(log.frames, n + 1);
  });
}
