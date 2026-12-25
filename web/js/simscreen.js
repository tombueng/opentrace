// The simulator's answer to the screen command 0x66: a plain picture, not the firmware's drawing (the real one comes from the back buffer of target/otd/ui.c; the host build
// of otd draws it too). Grid at the place of the real grid (14, 36, 640 x 400), the last record of both channels, a bar with the settings and two cards. Text only where the
// page has a canvas for it (in the browser); the pixels are the same in Node, so the tests can look at them. Always marked as simulated in the picture.
import { SCREEN_W, SCREEN_H, rgbaToRgb565, rgb565ToRgba } from './screenshot.js';
import { SAMPLES, VB_VOLTS, tbLabel, formatSI } from './frames.js';
import { startOf, spanOf } from './horizontal.js';
import { PROBE_X } from './simfront.js';

const GX = 14, GY = 36, GW = 640, GH = 400;
const C = (r, g, b) => ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3);
export const COL = { bg: C(12, 17, 23), bar: C(24, 32, 42), grid: C(52, 64, 78), axis: C(90, 104, 120), black: 0, ch1: C(255, 192, 0), ch2: C(102, 178, 255), card: C(20, 27, 36), edge: C(60, 74, 90) };

function rect(px, x, y, w, h, c) { for (let j = Math.max(0, y); j < Math.min(SCREEN_H, y + h); j++) px.fill(c, j * SCREEN_W + Math.max(0, x), j * SCREEN_W + Math.min(SCREEN_W, x + w)); }

/** -> { rgb565: Uint16Array(800 x 480), texts: [[x, y, text, colour]] } (texts are drawn by drawTexts when a canvas exists) */
export function renderSimScreenPixels(sim) {
  const px = new Uint16Array(SCREEN_W * SCREEN_H).fill(COL.bg);
  rect(px, 0, 0, SCREEN_W, 30, COL.bar);
  rect(px, GX, GY, GW, GH, COL.black);
  for (let i = 0; i <= 10; i++) { const x = GX + Math.min(GW - 1, i * GW / 10); for (let y = GY; y < GY + GH; y += i === 5 ? 1 : 5) px[y * SCREEN_W + x] = i === 5 ? COL.axis : COL.grid; }
  for (let j = 0; j <= 8; j++) { const y = GY + Math.min(GH - 1, j * GH / 8); for (let x = GX; x < GX + GW; x += j === 4 ? 1 : 5) px[y * SCREEN_W + x] = j === 4 ? COL.axis : COL.grid; }
  const rec = sim.ring.length ? sim.ring[sim.ring.length - 1].b : null, n = SAMPLES;
  if (rec) {
    const start = startOf(sim.hz.position, sim.hz.zoom), span = spanOf(sim.hz.zoom);
    for (let k = 1; k >= 0; k--) {
      if (!sim.front.on[k]) continue;
      let prev = null;
      for (let x = 0; x < GW; x++) {
        const a = Math.max(0, Math.min(n - 1, start + Math.floor(x * span / GW))), b = Math.max(a + 1, Math.min(n, start + Math.floor((x + 1) * span / GW)));
        let lo = 127, hi = -128;
        for (let i = a; i < b; i++) { const v = (rec[12 + k * n + i] << 24) >> 24; if (v < lo) lo = v; if (v > hi) hi = v; }
        let y0 = GY + GH / 2 - hi * 2, y1 = GY + GH / 2 - lo * 2 + 1;
        if (prev !== null) { y0 = Math.min(y0, prev); y1 = Math.max(y1, prev); }
        prev = GY + GH / 2 - ((rec[12 + k * n + b - 1] << 24) >> 24) * 2;
        y0 = Math.max(GY, Math.min(GY + GH - 1, Math.round(y0))); y1 = Math.max(y0, Math.min(GY + GH - 1, Math.round(y1)));
        for (let y = y0; y <= y1; y++) px[y * SCREEN_W + GX + x] = k ? COL.ch2 : COL.ch1;
      }
    }
  }
  const texts = [[GX + 4, 21, `SIMULATOR   ${tbLabel(sim.cfg.tb)}   trigger ${sim.cfg.level} counts ${sim.cfg.slope ? 'falling' : 'rising'}   ${['RUN', 'STOP', 'SINGLE'][sim.cfg.mode] || ''}`, '#c8d2de']];
  for (let k = 0; k < 2; k++) {
    const y = GY + k * 110, col = k ? COL.ch2 : COL.ch1;
    rect(px, 664, y, 132, 100, COL.edge); rect(px, 665, y + 1, 130, 98, COL.card); rect(px, 665, y + 1, 6, 98, col);
    const f = sim.front, vdiv = formatSI(VB_VOLTS[f.vb[k]] * PROBE_X[f.probe[k]], 'V', 2);
    texts.push([678, y + 24, `CH${k + 1}${f.on[k] ? '' : ' off'}`, k ? '#66b2ff' : '#ffc000'], [678, y + 48, `${vdiv}/div`, '#c8d2de'], [678, y + 70, `${['DC', 'AC', 'GND'][f.couple[k]] || 'DC'}`, '#8a96a6']);
  }
  texts.push([GX + 4, 462, 'Simulated picture: grid and the last record. The scope itself shows its own drawing here (menus, cards, overlays).', '#8a96a6']);
  return { rgb565: px, texts };
}

/** Text on top of the pixels where a canvas exists (browser); otherwise the pixels stay as they are. */
export function drawTexts(rgb565, texts) {
  if (typeof OffscreenCanvas === 'undefined' || !texts.length) return rgb565;
  try {
    const cv = new OffscreenCanvas(SCREEN_W, SCREEN_H), g = cv.getContext('2d');
    const img = g.createImageData(SCREEN_W, SCREEN_H); rgb565ToRgba(rgb565, img.data); g.putImageData(img, 0, 0);
    g.font = '15px system-ui, sans-serif';
    for (const [x, y, t, c] of texts) { g.fillStyle = c; g.fillText(t, x, y); }
    return rgbaToRgb565(g.getImageData(0, 0, SCREEN_W, SCREEN_H).data, rgb565);
  } catch (_) { return rgb565; }
}

export function renderSimScreen(sim) { const r = renderSimScreenPixels(sim); return drawTexts(r.rgb565, r.texts); }
