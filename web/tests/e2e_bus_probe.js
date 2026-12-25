// Body of an async function run in the page by cdpeval.mjs (tools/tests/test_e2e_web.py): select a simulator source and return the text of the bus decoder widget.
const pick = new URLSearchParams(location.search).get('pick'), sel0 = document.querySelector('#simSource');
if (pick && sel0.value !== pick) { sel0.value = pick; sel0.dispatchEvent(new Event('change', { bubbles: true })); await new Promise((r) => setTimeout(r, 6000)); }
const w = [...document.querySelectorAll('.win, .widget, [class*=win]')].filter((e) => /Bus/i.test(e.innerText.slice(0, 40)));
return w.map((e) => e.innerText.replace(/\n+/g, ' | ').slice(0, 900));
