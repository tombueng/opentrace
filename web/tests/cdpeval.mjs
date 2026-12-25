// Evaluate JavaScript in the app with headless Chrome and print the result as JSON (the end-to-end checks of the web workbench read pixels and DOM text this way):
//   node web/tests/cdpeval.mjs <url> <seconds> <script-file> [width=1600] [height=1000]
// The script is the body of an async function; its return value is printed. Needs google-chrome; own profile folder under tools/work (ignored by git).
import { spawn } from 'node:child_process';
import { mkdirSync, rmSync, readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const [url, secs = '5', scriptFile, W = '1600', H = '1000'] = process.argv.slice(2);
if (!url || !scriptFile) { console.error('usage: cdpeval.mjs url seconds script-file [w] [h]'); process.exit(2); }
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const profile = resolve(root, 'tools/work/chrome-profile-eval-' + process.pid), port = 9700 + Math.floor(Math.random() * 200);
rmSync(profile, { recursive: true, force: true }); mkdirSync(profile, { recursive: true });
const chrome = spawn('google-chrome', ['--headless=new', '--no-sandbox', '--disable-gpu', `--user-data-dir=${profile}`, '--hide-scrollbars', `--remote-debugging-port=${port}`, `--window-size=${W},${H}`, 'about:blank'], { stdio: 'ignore' });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let code = 0;
try {
  let targets = null;
  for (let i = 0; i < 60 && !targets; i++) { try { targets = await (await fetch(`http://127.0.0.1:${port}/json`)).json(); } catch (_) { await sleep(200); } }
  const page = targets.find((t) => t.type === 'page'), ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => { ws.onopen = r; });
  let id = 0; const pending = new Map();
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); } };
  const send = (method, params = {}) => new Promise((r) => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
  await send('Emulation.setDeviceMetricsOverride', { width: +W, height: +H, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url });
  await sleep(+secs * 1000);
  const body = readFileSync(scriptFile, 'utf8');
  const r = await send('Runtime.evaluate', { expression: `(async () => {${body}})()`, awaitPromise: true, returnByValue: true });
  if (r.result.exceptionDetails) { console.error(JSON.stringify(r.result.exceptionDetails)); code = 1; }
  else console.log(JSON.stringify(r.result.result.value));
  ws.close();
} finally { chrome.kill(); await sleep(200); rmSync(profile, { recursive: true, force: true }); }
process.exit(code);
