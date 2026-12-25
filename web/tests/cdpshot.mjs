// Screenshot of the app with headless Chrome in real time (the widgets that log over time need real seconds):
//   node web/tests/cdpshot.mjs <out.png> <url> [seconds=8] [width=1600] [height=1000] [script]
// script (optional): JavaScript run in the page 1.5 s after the load (clicks, scrolling); it may be an async function body result (awaited) - the seconds are counted after it.
// Starts its own Chrome with a fresh profile folder (tools/work/chrome-profile-cdp, ignored by git) and a debugging port on 9300 + a random offset.
import { spawn } from 'node:child_process';
import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const [out, url, secs = '8', W = '1600', H = '1000', script = ''] = process.argv.slice(2);
if (!out || !url) { console.error('usage: cdpshot.mjs out.png url [seconds] [width] [height]'); process.exit(2); }
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const profile = resolve(root, 'tools/work/chrome-profile-cdp'), port = 9300 + Math.floor(Math.random() * 400);
rmSync(profile, { recursive: true, force: true }); mkdirSync(profile, { recursive: true });
const chrome = spawn('google-chrome', ['--headless=new', '--no-sandbox', '--disable-gpu', `--user-data-dir=${profile}`, '--hide-scrollbars', '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${port}`, `--window-size=${W},${H}`, 'about:blank'], { stdio: 'ignore' });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
try {
  let targets = null;
  for (let i = 0; i < 50 && !targets; i++) { try { targets = await (await fetch(`http://127.0.0.1:${port}/json`)).json(); } catch (_) { await sleep(200); } }
  const page = targets.find((t) => t.type === 'page'), ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => { ws.onopen = r; });
  let id = 0; const pending = new Map();
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); } };
  const send = (method, params = {}) => new Promise((r) => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
  await send('Emulation.setDeviceMetricsOverride', { width: +W, height: +H, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url });
  if (script) { await sleep(1500); await send('Runtime.evaluate', { expression: script, awaitPromise: true }); }
  await sleep(+secs * 1000);
  const shot = await send('Page.captureScreenshot', { format: 'png' });
  writeFileSync(out, Buffer.from(shot.result.data, 'base64'));
  ws.close();
} finally { chrome.kill(); }
