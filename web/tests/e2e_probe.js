// Body of an async function run in the page by cdpeval.mjs (see tools/tests/test_e2e_web.py): the truth of the selected simulator source (computed from its own waveform
// functions), what the scope canvas shows (measured from its pixels: grid geometry of widgets/scope.js, trace colours), and what the measurement cards print.
const pick = new URLSearchParams(location.search).get('pick'), sel0 = document.querySelector('#simSource');
if (pick && sel0.value !== pick) { sel0.value = pick; sel0.dispatchEvent(new Event('change', { bubbles: true })); await new Promise((r) => setTimeout(r, 8000)); }
const name = sel0.value;
const { SIM_SOURCES } = await import('/js/simsources.js');
const { samplePeriodNs } = await import('/js/frames.js');
const src = SIM_SOURCES[name], b = src.build(), N = 20000, T = b.period;
const truth = [b.f1, b.f2].map((f) => { let mn = 1e9, mx = -1e9, s = 0, q = 0; for (let i = 0; i < N; i++) { const v = f(T * i / N); if (v < mn) mn = v; if (v > mx) mx = v; s += v; q += v * v; } return { pp: mx - mn, mean: s / N, rms: Math.sqrt(q / N), max: mx, min: mn }; });
// the facts box and the labels are drawn in the channel colours: switch the facts box off
const facts = [...document.querySelectorAll('button')].find((x) => x.textContent.trim() === 'Facts'); if (facts && facts.classList.contains('active')) { facts.click(); await new Promise((r) => setTimeout(r, 400)); }
// persistence layers and the glow blur the trace: persistence off
const pers = [...document.querySelectorAll('select')].find((x) => [...x.options].some((o) => o.text === 'Persistence off')); if (pers && pers.value !== 'off') { pers.value = [...pers.options].find((o) => o.text === 'Persistence off').value; pers.dispatchEvent(new Event('change', { bubbles: true })); await new Promise((r) => setTimeout(r, 900)); }
const cv = document.querySelector('canvas.scope-canvas'), ctx = cv.getContext('2d'), W = cv.width, H = cv.height;
const d = ctx.getImageData(0, 0, W, H).data;
const near = (i, c, t) => Math.abs(d[i] - c[0]) < t && Math.abs(d[i + 1] - c[1]) < t && Math.abs(d[i + 2] - c[2]) < t;
const COL = [[255, 216, 74], [63, 208, 255]];                     // widgets/scope.js COL
const OVER_H = 34, plotH = H - OVER_H, pxdiv = plotH / 8, cy = plotH / 2, Y0 = 20, Y1 = plotH - 40;     // rows above the bottom labels
const meas = COL.map((col) => {
  const mid = new Float64Array(W).fill(NaN); let top = 1e9, bot = -1;
  for (let x = 30; x < W * 0.74; x++) { let s = 0, n = 0; for (let y = Y0; y < Y1; y++) if (near((y * W + x) * 4, col, 45)) { s += y; n++; if (y < top) top = y; if (y > bot) bot = y; } if (n) mid[x] = s / n; }
  const ups = []; let state = null, hyst = 0.12 * (bot - top) / 2 + 1, prev = NaN;
  for (let x = 30; x < W * 0.74; x++) { const v = mid[x]; if (Number.isNaN(v)) continue; if (v > cy + hyst) { state = 'low'; } else if (v < cy - hyst && state === 'low') { ups.push(x); state = 'high'; } else if (v < cy - hyst) state = 'high'; prev = v; }
  const period = ups.length > 1 ? (ups[ups.length - 1] - ups[0]) / (ups.length - 1) : null;
  return { pp_div: (bot - top) / pxdiv, top, bot, ncross: ups.length, period_px: period, mean_div: (() => { let s = 0, n = 0; for (let x = 30; x < W * 0.74; x++) if (!Number.isNaN(mid[x])) { s += cy - mid[x]; n++; } return n ? s / n / pxdiv : null; })() };
});
const tdiv = 200 * samplePeriodNs(+[...document.querySelectorAll('select')].find((s) => [...s.options].some((o) => /µs\/div/.test(o.text))).value) * 1e-9;
const cards = [...document.querySelectorAll('.mcard')].map((c) => {
  const sels = [...c.querySelectorAll('select')].map((s) => s.value), t = c.innerText.split('\n').map((x) => x.trim()).filter(Boolean), i = t.indexOf('×');
  return { ch: sels[0], kind: sels[1], num: parseFloat(t[i + 1]), unit: t[i + 2], text: t.slice(i + 1).join(' ') };
});
return { name, vdiv: src.vdiv, nominal: b.nominal, truth, W, H, pxdiv, tdiv, meas, cards };
