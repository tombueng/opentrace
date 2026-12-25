// Node runner: node web/tests/run.mjs   (no dependencies)
import { runAll } from './suite.js';
// node web/tests/run.mjs [part of a test name]: only the tests whose name contains it
const res = await runAll((r) => console.log(`${r.ok ? 'PASS' : 'FAIL'}  ${r.name}${r.ok ? '' : '\n      ' + r.error}`), process.argv[2] || null);
console.log(`\n${res.pass}/${res.total} passed${res.fail ? `, ${res.fail} FAILED` : ''}`);
process.exit(res.fail ? 1 : 0);
