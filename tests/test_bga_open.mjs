// Opening the background-agents sheet (static/index.html): the list must be
// fetched and painted BEFORE the sheet is raised. Raising it first showed the
// previous sheet's content, or an empty stub, that snapped to full height when
// the list landed. Extracts the real function, so it fails if the page drifts.
import { readFileSync } from 'fs';
import vm from 'vm';
import assert from 'assert';

const html = readFileSync(new URL('../static/index.html', import.meta.url), 'utf8');
const start = html.indexOf('let bgaOpening = false;');
assert.ok(start >= 0, 'openBgAgents not found in index.html');
const src = html.slice(start, html.indexOf('\n}\n', start) + 3);

function sandbox(fetchBga) {
  const log = [];
  const els = {};
  const el = id => els[id] || (els[id] = { textContent: '', classList: {
    set: new Set(),
    add(c) { this.set.add(c); log.push(`${id}+${c}`); },
    remove(c) { this.set.delete(c); },
    contains(c) { return this.set.has(c); } } });
  const sb = {
    current: {uuid: 'A'}, openKind: null, bgaSel: null, bgaTimer: null, bgaLogTimer: null,
    document: {getElementById: el}, fetchBga, el,
    paintBgaList: a => log.push(`paint:${a.length}`),
    pushNav: () => log.push('nav'), toast: () => log.push('toast'),
    refreshBgaList() {}, setInterval: () => 1, clearInterval() {}, clearTimeout() {},
    log,
  };
  vm.createContext(sb);
  vm.runInContext(src, sb);
  return sb;
}
const deferred = () => { let ok, no; const p = new Promise((a, b) => { ok = a; no = b; }); return {p, ok, no}; };

async function run(name, fn) {
  try { await fn(); console.log(`ok - ${name}`); }
  catch (e) { console.error(`FAIL - ${name}`); console.error(e); process.exitCode = 1; }
}

await run('sheet stays down until the list is painted', async () => {
  const d = deferred(), sb = sandbox(() => d.p);
  const done = sb.openBgAgents();
  assert.ok(!sb.log.includes('sheet+on'));
  assert.strictEqual(sb.openKind, null);
  d.ok([1, 2]); await done;
  assert.deepStrictEqual(sb.log, ['bgabtn+busy', 'paint:2', 'sheet+on', 'sheet-bg+on', 'nav']);
});

await run('double tap opens once', async () => {
  const d = deferred(); let calls = 0;
  const sb = sandbox(() => { calls++; return d.p; });
  const a = sb.openBgAgents(), b = sb.openBgAgents();
  d.ok([1]); await a; await b;
  assert.strictEqual(calls, 1);
  assert.strictEqual(sb.log.filter(x => x === 'nav').length, 1);
});

await run('back from a detail view does not stack a second history entry', async () => {
  const sb = sandbox(async () => [1]);
  sb.el('sheet').classList.set.add('on'); sb.openKind = 'bga'; sb.bgaSel = 'x';
  await sb.openBgAgents();
  assert.ok(!sb.log.includes('nav'));
  assert.strictEqual(sb.bgaSel, null);
});

await run('leaving the chat, or opening another sheet, cancels the open', async () => {
  for (const move of [sb => { sb.current = null; }, sb => { sb.openKind = 'keys'; }]) {
    const d = deferred(), sb = sandbox(() => d.p);
    const done = sb.openBgAgents();
    move(sb); d.ok([1]); await done;
    assert.deepStrictEqual(sb.log, ['bgabtn+busy']);
  }
});

await run('a failed fetch says so and the button works again', async () => {
  let fail = true;
  const sb = sandbox(async () => { if (fail) throw new Error('net'); return [1]; });
  await sb.openBgAgents();
  assert.deepStrictEqual(sb.log, ['bgabtn+busy', 'toast']);
  assert.ok(!sb.el('bgabtn').classList.contains('busy'));
  fail = false; await sb.openBgAgents();
  assert.ok(sb.log.includes('sheet+on'));
});
