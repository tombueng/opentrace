// The picture of the scope's screen (Experimental): link command 0x66 of otd (target/otd/link.c do_screenshot; Python twin tools/opentrace/screen.py).
// The firmware composes it from the back buffer of ui.c like SAVE TO USB (no cursors, references or persistence layers). 800 x 480 RGB565, frozen once
// at offset 0 and read in pieces of at most 60000 bytes; flag bit 0 asks for the run-length coded form (PackBits over 16 bit pixels, about 8 times smaller).
// This module: the codec, the fetch, and ScreenFeed, the controller the front panel widget uses (rate, only while visible, pause, one request at a time).

export const SCREEN_W = 800, SCREEN_H = 480, SCREEN_PIXELS = SCREEN_W * SCREEN_H, SCREEN_RAW_BYTES = SCREEN_PIXELS * 2, SCREEN_CHUNK = 60000;
export const SCREEN_FLAG_RLE = 1, SCREEN_FLAG_COMPOSED = 2;

/** the scope has no picture to give (an older otd answers 1 only in the simulation, or does not know the command at all) */
export class ScreenUnavailable extends Error {
  constructor(message) { super(message); this.name = 'ScreenUnavailable'; }
}
export const OLD_FIRMWARE_TEXT = 'This firmware cannot give a picture of the screen yet (the command exists only in newer versions of otd). Update otd on the scope (Install) to see the screen here.';

/** PackBits over 16 bit pixels: c < 128: c + 1 literal pixels follow; c >= 128: (c - 127) copies of the pixel that follows -> Uint16Array(pixels) */
export function rleDecode(data, pixels = SCREEN_PIXELS) {
  const out = new Uint16Array(pixels);
  let i = 0, n = 0;
  const len = data.length;
  while (i < len && n < pixels) {
    const c = data[i++];
    if (c < 128) {
      const k = c + 1;
      if (i + 2 * k > len || n + k > pixels) throw new Error('screen: bad literal run in the compressed picture');
      for (let j = 0; j < k; j++, i += 2) out[n++] = data[i] | (data[i + 1] << 8);
    } else {
      const k = c - 127;
      if (i + 2 > len || n + k > pixels) throw new Error('screen: bad repeat run in the compressed picture');
      const v = data[i] | (data[i + 1] << 8); i += 2;
      out.fill(v, n, n + k); n += k;
    }
  }
  if (n !== pixels || i !== len) throw new Error(`screen: the compressed picture has ${n} of ${pixels} pixels (${len - i} bytes left over)`);
  return out;
}

/** the encoder of the firmware (for the simulator and the tests): Uint16Array -> Uint8Array */
export function rleEncode(px) {
  const out = new Uint8Array(px.length * 2 + Math.ceil(px.length / 128) + 8);
  let o = 0, i = 0, litStart = -1, litN = 0;
  const flushLit = () => {
    if (!litN) return;
    out[o++] = litN - 1;
    for (let j = 0; j < litN; j++) { const v = px[litStart + j]; out[o++] = v & 255; out[o++] = v >> 8; }
    litN = 0;
  };
  const n = px.length;
  while (i < n) {
    const v = px[i]; let k = 1;
    while (i + k < n && px[i + k] === v && k < 128) k++;
    if (k >= 2) { flushLit(); out[o++] = 127 + k; out[o++] = v & 255; out[o++] = v >> 8; }
    else { if (!litN) litStart = i; litN++; if (litN === 128) flushLit(); }
    i += k;
  }
  flushLit();
  return out.slice(0, o);
}

/** RGB565 pixels -> RGBA bytes (low bits filled up, white stays white); out is a Uint8ClampedArray of 4 * pixels (a new one when not given) */
export function rgb565ToRgba(px, out = new Uint8ClampedArray(px.length * 4)) {
  for (let i = 0, o = 0; i < px.length; i++, o += 4) {
    const p = px[i], r = (p >> 11) & 31, g = (p >> 5) & 63, b = p & 31;
    out[o] = (r << 3) | (r >> 2); out[o + 1] = (g << 2) | (g >> 4); out[o + 2] = (b << 3) | (b >> 2); out[o + 3] = 255;
  }
  return out;
}

/** RGBA bytes -> RGB565 (the simulator's picture) */
export function rgbaToRgb565(rgba, out = new Uint16Array(rgba.length / 4)) {
  for (let i = 0, o = 0; i < out.length; i++, o += 4) out[i] = ((rgba[o] >> 3) << 11) | ((rgba[o + 1] >> 2) << 5) | (rgba[o + 2] >> 3);
  return out;
}

export function buildScreenRequest(offset, count, flags) {
  const p = new Uint8Array(7), v = new DataView(p.buffer);
  v.setUint32(0, offset, true); v.setUint16(4, count, true); p[6] = flags;
  return p;
}

/**
 * Reads one picture. request(payload) -> Promise<Uint8Array> (the reply payload of 0x66). Resolves { rgb565: Uint16Array(384000), info: { bytes, requests, rle } }.
 * Reply code 1 or no payload: ScreenUnavailable. Code 3 (the frozen copy is gone, e.g. after 20 s) starts the picture again, at most twice.
 */
export async function fetchScreen(request, { rle = true, retries = 2 } = {}) {
  const flags = (rle ? SCREEN_FLAG_RLE : 0) | SCREEN_FLAG_COMPOSED;
  let lost = null;
  for (let attempt = 0; attempt <= retries; attempt++) {
    const parts = []; let off = 0, total = null, requests = 0, again = false;
    while (total === null || off < total) {
      const r = await request(buildScreenRequest(off, SCREEN_CHUNK, flags));
      requests++;
      if (!r.length) throw new ScreenUnavailable(OLD_FIRMWARE_TEXT);
      if (r[0] === 1) throw new ScreenUnavailable(OLD_FIRMWARE_TEXT);
      if (r[0] !== 0 || r.length < 5) { lost = r[0]; again = true; break; }
      total = new DataView(r.buffer, r.byteOffset, r.byteLength).getUint32(1, true);
      if (!total || total > SCREEN_RAW_BYTES * 1.02) throw new Error(`screen: the scope reports ${total} bytes`);
      if (r.length === 5 && off < total) throw new Error('screen: the scope sent no data');
      parts.push(r.subarray(5)); off += r.length - 5;
    }
    if (again) continue;
    const data = new Uint8Array(off); let p = 0;
    for (const x of parts) { data.set(x, p); p += x.length; }
    let rgb565;
    if (rle) rgb565 = rleDecode(data);
    else {
      if (data.length !== SCREEN_RAW_BYTES) throw new Error(`screen: ${data.length} bytes, expected ${SCREEN_RAW_BYTES}`);
      rgb565 = new Uint16Array(SCREEN_PIXELS);
      for (let i = 0; i < SCREEN_PIXELS; i++) rgb565[i] = data[2 * i] | (data[2 * i + 1] << 8);
    }
    return { rgb565, info: { bytes: data.length, requests, rle } };
  }
  throw new Error(`screen: the frozen picture on the scope was lost again and again (result ${lost}); try again`);
}

/**
 * The live picture of the front panel widget. It asks for a picture only while it is running, not paused and visible() is true, one request chain at a time, at most
 * `rate` pictures per second (the time of a fetch counts). An old firmware ends it in state 'unsupported' (no endless asking); other errors slow it down.
 * fetch() -> Promise<{rgb565, info}>; onFrame(frame); onState(state, detail); states: 'idle' (not started), 'running', 'paused', 'hidden', 'unsupported', 'error'.
 */
export class ScreenFeed {
  constructor({ fetch, onFrame = () => {}, onState = () => {}, visible = () => true, rate = 1, now = () => Date.now(), setTimer = setTimeout, clearTimer = clearTimeout }) {
    Object.assign(this, { _fetch: fetch, onFrame, onState, visible, now });
    this._st = (f, ms) => setTimer(f, ms); this._ct = (h) => clearTimer(h);       // called without this: setTimeout of a window refuses another receiver
    this.rate = rate; this.paused = false; this.started = false; this.state = 'idle'; this.timer = null; this.busy = false; this.errors = 0; this.frames = 0; this.last = null; this.generation = 0;
  }
  _set(s, detail) { if (s !== this.state || detail !== undefined) { this.state = s; this.onState(s, detail); } }
  start() { if (this.started) return; this.started = true; this.errors = 0; this._plan(0); }
  stop() { this.started = false; this.generation++; if (this.timer) this._ct(this.timer); this.timer = null; this._set('idle'); }
  setPaused(v) { this.paused = !!v; if (this.started) { if (this.paused) { this._set('paused'); } else { this._plan(0); } } }
  setRate(r) { this.rate = Math.max(0.1, Math.min(4, +r || 1)); }
  /** after a key press: the next picture soon (not faster than every 250 ms, and not when paused or stopped) */
  nudge(ms = 250) { if (this.started && !this.paused && this.timer && this.state !== 'unsupported' && !this.busy) this._plan(ms); }
  retry() { if (this.state === 'unsupported' || this.state === 'error') { this.errors = 0; this._set('idle'); this._plan(0); } }
  _plan(ms) { if (this.timer) this._ct(this.timer); this.timer = this._st(() => { this.timer = null; this._tick(); }, ms); }
  async _tick() {
    if (!this.started || this.state === 'unsupported') return;
    if (this.paused) { this._set('paused'); return; }                   // resumed by setPaused(false)
    if (!this.visible()) { this._set('hidden'); this._plan(500); return; }
    if (this.busy) { this._plan(100); return; }
    this.busy = true; const t0 = this.now(), gen = this.generation;
    let wait = 1000 / this.rate;
    try {
      const f = await this._fetch();
      if (gen !== this.generation) return;
      this.frames++; this.errors = 0; this.last = f; this._set('running'); this.onFrame(f);
    } catch (e) {
      if (gen !== this.generation) return;
      if (e instanceof ScreenUnavailable) { this._set('unsupported', e.message); this.busy = false; return; }
      this.errors++; this._set('error', e && e.message ? e.message : String(e)); wait = Math.min(10000, 1000 * 2 ** Math.min(this.errors, 4));
    } finally { this.busy = false; }
    if (this.started && !this.paused) this._plan(Math.max(0, wait - (this.now() - t0)));
  }
}
