// Export: CSV and JSON of a record, WAV of a channel, the report page, and PNG / SVG pictures of widgets and of the whole workspace.
// The builders (csv, json, wav, report) are pure; the picture functions need a DOM and are used from the window menu and the toolbar.
import { TRIG_INDEX, formatSI, tbLabel, timebaseInfo } from './frames.js';
import { frameMeasure, QUANTITIES, formatQuantity } from './dsp.js';

const num = (v, d = 6) => (Number.isFinite(v) ? +v.toPrecision(d) : null);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export const dateStamp = (d = new Date()) => d.toISOString().slice(0, 19).replace(/[:T]/g, '-');

/** Columns: index, t_s (relative to the trigger point), ch1_counts, ch1_V (empty without a known scale), ch2_counts, ch2_V. */
export function samplesCsv(frame) {
  const n = frame.n, rows = ['index,t_s,ch1_counts,ch1_V,ch2_counts,ch2_V'];
  const [a, b] = frame.ch, fv = (c, v) => (c.vpc ? (v * c.vpc).toPrecision(6) : '');
  for (let i = 0; i < n; i++) rows.push(`${i},${((i - TRIG_INDEX) * frame.dt).toExponential(6)},${a.counts[i]},${fv(a, a.counts[i])},${b.counts[i]},${fv(b, b.counts[i])}`);
  return `${rows.join('\n')}\n`;
}

export function measurements(frame) {
  return [0, 1].map((k) => {
    const m = frameMeasure(frame, k), c = frame.ch[k], o = { channel: k + 1, unit: c.unit };
    for (const q of QUANTITIES) o[q.id] = num(m[q.id]);
    return o;
  });
}
/** Record, settings and measurements as an object ('opentrace-record/1'); samples = true adds the counts. */
export function frameJson(frame, { samples = false, settings = null } = {}) {
  const st = frame.status;
  return { format: 'opentrace-record/1', created: new Date().toISOString(), sampleRateHz: 1 / frame.dt, samples: frame.n, triggerIndex: TRIG_INDEX,
    settings: settings || (st ? { timebase: st.timebase, timePerDivS: timebaseInfo(st.timebase) ? timebaseInfo(st.timebase).perDiv : null, slope: st.slope, level: st.level, triggerType: st.trigger_type, auto: st.auto, state: st.state_text } : null),
    channels: frame.ch.map((c) => ({ on: c.on, unit: c.unit, voltsPerCount: c.vpc, voltsPerDiv: c.vdiv, ...(samples ? { counts: Array.from(c.counts) } : {}) })), measurements: measurements(frame) };
}

/** Resamples x from fsIn to fsOut: linear interpolation, with a box average over the input samples of one output sample when decimating (anti-alias, simple). */
export function resample(x, fsIn, fsOut) {
  const n = Math.max(1, Math.floor(x.length * fsOut / fsIn)), out = new Float64Array(n), r = fsIn / fsOut;
  for (let i = 0; i < n; i++) {
    if (r > 1) { const a = Math.floor(i * r), b = Math.min(x.length, Math.max(a + 1, Math.floor((i + 1) * r))); let s = 0; for (let j = a; j < b; j++) s += x[j]; out[i] = s / (b - a); }
    else { const p = i * r, j = Math.floor(p), f = p - j; out[i] = j + 1 < x.length ? x[j] * (1 - f) + x[j + 1] * f : x[j]; }
  }
  return out;
}
export const AUDIO_RATES = [8000, 11025, 22050, 44100, 48000, 96000];
/** 16 bit PCM WAV (Uint8Array). ch: 0, 1 or 'both' (stereo). mode 'real': the signal keeps its real frequencies (resampled to `rate`; useful when the signal is in the audio range
 *  and the record's sample rate is above `rate`); 'stretch': the samples are played at `rate` as they are (a slow signal becomes audible). The mean is removed, the peak is normalised to 90 %. */
export function wavBytes(frame, { ch = 0, rate = 48000, mode = 'real' } = {}) {
  const fs = 1 / frame.dt, list = ch === 'both' ? [0, 1] : [ch];
  const sig = list.map((k) => { const c = frame.ch[k].counts, x = Float64Array.from(c); return mode === 'real' ? resample(x, fs, rate) : x; });
  const frames = sig[0].length, nch = sig.length;
  let peak = 1e-9;
  for (const s of sig) { let m = 0; for (const v of s) m += v; m /= s.length; for (let i = 0; i < s.length; i++) { s[i] -= m; if (Math.abs(s[i]) > peak) peak = Math.abs(s[i]); } }
  const data = new Uint8Array(44 + frames * nch * 2), v = new DataView(data.buffer);
  const tag = (o, t) => { for (let i = 0; i < 4; i++) data[o + i] = t.charCodeAt(i); };
  tag(0, 'RIFF'); v.setUint32(4, 36 + frames * nch * 2, true); tag(8, 'WAVE'); tag(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, nch, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * nch * 2, true); v.setUint16(32, nch * 2, true); v.setUint16(34, 16, true); tag(36, 'data'); v.setUint32(40, frames * nch * 2, true);
  for (let i = 0; i < frames; i++) for (let k = 0; k < nch; k++) v.setInt16(44 + (i * nch + k) * 2, Math.round(sig[k][i] / peak * 0.9 * 32767), true);
  return data;
}

/** Self-contained HTML page: title, date, settings, measurements of both channels, screenshots (PNG data URLs) and notes. */
export function reportHtml({ title = 'OpenTrace report', date = new Date(), frame = null, shots = [], notes = '', device = '' } = {}) {
  const rows = [];
  if (frame) {
    const st = frame.status;
    rows.push(['Source', device || '-'], ['Sample rate', formatSI(1 / frame.dt, 'Sa/s', 4)], ['Record', `${frame.n} samples, trigger at ${TRIG_INDEX}`]);
    if (st) rows.push(['Time base', `${tbLabel(st.timebase)} (index ${st.timebase})`], ['Trigger', `${['edge', 'pulse', '', '', 'timeout'][st.trigger_type] ?? '?'} ${st.slope ? 'falling' : 'rising'}, level ${st.level} cnt, ${st.auto ? 'auto' : 'normal'}`], ['State', st.state_text || '']);
    frame.ch.forEach((c, k) => rows.push([`CH${k + 1}`, c.vdiv ? `${formatSI(c.vdiv, 'V', 3)}/div` : 'counts (scale unknown)']));
  }
  let meas = '';
  if (frame) {
    const ms = [0, 1].map((k) => frameMeasure(frame, k));
    meas = `<table><thead><tr><th>Quantity</th><th>CH1</th><th>CH2</th></tr></thead><tbody>${QUANTITIES.map((q) => `<tr><td>${esc(q.label)}</td>${[0, 1].map((k) => `<td>${esc(formatQuantity(q.kind, ms[k][q.id], frame.ch[k].unit === 'V' ? 'V' : 'cnt', 4))}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
  }
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>${esc(title)}</title><meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{font:15px/1.45 system-ui,sans-serif;max-width:1100px;margin:1.5rem auto;padding:0 1rem;color:#1b232c;background:#fff}h1{font-size:1.5rem;margin:.2em 0}h2{font-size:1.1rem;margin:1.4em 0 .4em;border-bottom:1px solid #c7d0db}
table{border-collapse:collapse;margin:.4em 0}th,td{border:1px solid #c7d0db;padding:.2rem .7rem;text-align:left;font-variant-numeric:tabular-nums}th{background:#f1f4f8}
figure{margin:1rem 0}figcaption{font-size:.85rem;color:#566275}img{max-width:100%;border:1px solid #c7d0db;border-radius:4px}.notes{white-space:pre-wrap;background:#f6f8fb;border:1px solid #c7d0db;padding:.6rem;border-radius:4px}
@media print{figure{break-inside:avoid}}</style></head><body>
<h1>${esc(title)}</h1><p>${esc(date.toISOString().replace('T', ' ').slice(0, 19))} UTC &middot; made with OpenTrace Web</p>
${rows.length ? `<h2>Settings</h2><table><tbody>${rows.map(([k, v]) => `<tr><th>${esc(k)}</th><td>${esc(v)}</td></tr>`).join('')}</tbody></table>` : ''}
${meas ? `<h2>Measurements</h2>${meas}` : ''}
${shots.length ? `<h2>Screenshots</h2>${shots.map((s) => `<figure><img alt="${esc(s.title)}" src="${esc(s.dataUrl)}"><figcaption>${esc(s.title)}</figcaption></figure>`).join('')}` : ''}
${notes.trim() ? `<h2>Notes</h2><div class="notes">${esc(notes)}</div>` : ''}
</body></html>
`;
}

export function downloadData(name, data, type = 'application/octet-stream') {
  const blob = data instanceof Blob ? data : new Blob([data], { type });
  const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

function inlineStyles(src, dst) {
  const cs = getComputedStyle(src);
  let css = '';
  for (let i = 0; i < cs.length; i++) { const p = cs[i]; css += `${p}:${cs.getPropertyValue(p)};`; }
  dst.setAttribute('style', css);
  if (src.tagName === 'CANVAS') {
    const img = document.createElement('img');
    let url = ''; try { url = src.toDataURL('image/png'); } catch (_) { /* tainted: leave empty */ }
    img.setAttribute('src', url); img.setAttribute('style', css);
    img.style.width = `${src.clientWidth}px`; img.style.height = `${src.clientHeight}px`;
    dst.replaceWith(img);
    return;
  }
  if (src.tagName === 'INPUT') { dst.setAttribute('value', src.value); if (src.checked) dst.setAttribute('checked', ''); }
  if (src.tagName === 'SELECT') { [...dst.options].forEach((o, i) => { if (src.options[i] && src.options[i].selected) o.setAttribute('selected', ''); else o.removeAttribute('selected'); }); }
  const sk = src.children, dk = [...dst.children];
  for (let i = 0; i < sk.length; i++) inlineStyles(sk[i], dk[i]);
}

/** SVG text (foreignObject with the inlined, canvas-free copy of the node) and its size. */
export function nodeToSvg(node, { background = null } = {}) {
  const r = node.getBoundingClientRect(), w = Math.ceil(r.width), h = Math.ceil(r.height);
  const clone = node.cloneNode(true);
  inlineStyles(node, clone);
  clone.setAttribute('xmlns', 'http://www.w3.org/1999/xhtml');
  clone.style.position = 'static'; clone.style.left = clone.style.top = '0px'; clone.style.margin = '0'; clone.style.width = `${w}px`; clone.style.height = `${h}px`;
  clone.querySelectorAll('script,.rz,.win-hud').forEach((e) => e.remove());
  const bg = background || getComputedStyle(document.documentElement).getPropertyValue('--bg').trim() || '#0e1216';
  const xml = new XMLSerializer().serializeToString(clone);
  return { w, h, svg: `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><rect width="${w}" height="${h}" fill="${esc(bg)}"/><foreignObject x="0" y="0" width="${w}" height="${h}">${xml}</foreignObject></svg>` };
}

const loadImage = (url) => new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = () => rej(new Error('the picture could not be rendered')); i.src = url; });

/** Canvases only: the fallback when the browser refuses to read back the foreignObject picture. */
function compositeCanvases(node, w, h, scale) {
  const c = document.createElement('canvas'); c.width = Math.round(w * scale); c.height = Math.round(h * scale);
  const g = c.getContext('2d'), base = node.getBoundingClientRect();
  g.fillStyle = getComputedStyle(document.documentElement).getPropertyValue('--panel').trim() || '#171c22'; g.fillRect(0, 0, c.width, c.height);
  g.scale(scale, scale);
  const title = node.querySelector('.win-title');
  if (title) { g.fillStyle = getComputedStyle(node).color || '#e6eaef'; g.font = '600 13px system-ui, sans-serif'; g.textBaseline = 'middle'; g.fillText(title.textContent, 10, 16); }
  for (const cv of node.querySelectorAll('canvas')) { const r = cv.getBoundingClientRect(); g.drawImage(cv, r.left - base.left, r.top - base.top, r.width, r.height); }
  return c;
}

/** PNG blob of a node. Tries the foreignObject picture, falls back to the canvases when the result cannot be read back (tainted). Resolves {blob, via}. */
export async function nodeToPng(node, { scale = 2 } = {}) {
  const { w, h, svg } = nodeToSvg(node);
  try {
    const img = await loadImage(`data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`);
    const c = document.createElement('canvas'); c.width = Math.round(w * scale); c.height = Math.round(h * scale);
    const g = c.getContext('2d'); g.scale(scale, scale); g.drawImage(img, 0, 0, w, h);
    const blob = await new Promise((res, rej) => { try { c.toBlob((b) => (b ? res(b) : rej(new Error('empty'))), 'image/png'); } catch (e) { rej(e); } });
    return { blob, via: 'svg' };
  } catch (_) {
    const c = compositeCanvases(node, w, h, scale);
    const blob = await new Promise((res) => c.toBlob(res, 'image/png'));
    return { blob, via: 'canvas' };
  }
}
export const blobToDataUrl = (blob) => new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result); r.onerror = () => rej(r.error); r.readAsDataURL(blob); });

const slug = (s) => String(s).replace(/[^A-Za-z0-9_-]+/g, '_');
export async function exportWidgetPng(win) { const { blob } = await nodeToPng(win.el); downloadData(`opentrace-${slug(win.type)}-${dateStamp()}.png`, blob); }
export function exportWidgetSvg(win) { downloadData(`opentrace-${slug(win.type)}-${dateStamp()}.svg`, nodeToSvg(win.el).svg, 'image/svg+xml'); }
export async function exportWorkspacePng(ws) { const { blob } = await nodeToPng(ws.root); downloadData(`opentrace-workspace-${dateStamp()}.png`, blob); }
export function exportWorkspaceSvg(ws) { downloadData(`opentrace-workspace-${dateStamp()}.svg`, nodeToSvg(ws.root).svg, 'image/svg+xml'); }

/** Screenshots of all visible widgets as [{title, dataUrl}]. */
export async function widgetShots(ws, scale = 1.5) {
  const out = [];
  for (const win of ws.wins) { if (win.mode === 'min') continue; const { blob } = await nodeToPng(win.el, { scale }); out.push({ title: win.def.label, dataUrl: await blobToDataUrl(blob) }); }
  return out;
}

/** What a widget offers besides PNG and SVG: {name, text, type} entries. */
export function widgetExports(win, hub) {
  const items = [], inst = win.inst || {};
  const stem = `opentrace-${slug(win.type)}-${dateStamp()}`;
  if (inst.exportCsv) { const r = inst.exportCsv(); if (r) items.push({ label: 'CSV', name: r.name || `${stem}.csv`, text: r.text, type: 'text/csv' }); }
  else if (win.type === 'scope' && hub.frame) items.push({ label: 'CSV of the samples', name: `${stem}.csv`, text: samplesCsv(hub.frame), type: 'text/csv' });
  if (inst.exportJson) { const r = inst.exportJson(); if (r) items.push({ label: 'JSON', name: r.name || `${stem}.json`, text: r.text, type: 'application/json' }); }
  else if (win.type === 'scope' && hub.frame) items.push({ label: 'JSON (record, measurements)', name: `${stem}.json`, text: `${JSON.stringify(frameJson(hub.frame), null, 1)}\n`, type: 'application/json' });
  else items.push({ label: 'JSON (settings)', name: `${stem}.json`, text: `${JSON.stringify({ format: 'opentrace-widget/1', type: win.type, state: win.state }, null, 1)}\n`, type: 'application/json' });
  return items;
}

let openMenu = null;
export function closeExportMenu() { if (openMenu) { openMenu.remove(); openMenu = null; } }
/** Pop-up menu below a button: PNG, SVG and the widget's own exports. */
export function openWindowExportMenu(anchor, win, hub, toast = () => {}) {
  closeExportMenu();
  const m = document.createElement('div'); m.className = 'exp-menu'; m.setAttribute('role', 'menu');
  const add = (label, fn) => { const b = document.createElement('button'); b.type = 'button'; b.textContent = label; b.setAttribute('role', 'menuitem'); b.addEventListener('click', async () => { closeExportMenu(); try { await fn(); } catch (e) { toast(`Export failed: ${e.message || e}`, 'bad'); } }); m.append(b); };
  add('PNG picture', () => exportWidgetPng(win));
  add('SVG picture', () => exportWidgetSvg(win));
  for (const it of widgetExports(win, hub)) add(it.label, () => downloadData(it.name, it.text, it.type));
  document.body.append(m);
  const r = anchor.getBoundingClientRect();
  m.style.left = `${Math.max(4, Math.min(window.innerWidth - m.offsetWidth - 4, r.right - m.offsetWidth))}px`; m.style.top = `${r.bottom + 4}px`;
  openMenu = m;
  const away = (e) => { if (!m.contains(e.target)) { closeExportMenu(); document.removeEventListener('pointerdown', away, true); } };
  setTimeout(() => document.addEventListener('pointerdown', away, true), 0);
}
