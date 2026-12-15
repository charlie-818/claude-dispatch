// Approving a credential request (static/index.html): one match grants straight
// away, and the card says which credential that is. The picker is only for a real
// choice. Extracts the real functions, so it fails if the page drifts.
import { readFileSync } from 'fs';
import vm from 'vm';
import assert from 'assert';

const html = readFileSync(new URL('../static/index.html', import.meta.url), 'utf8');
const cut = (from, to) => {
  const a = html.indexOf(from), b = html.indexOf(to, a);
  assert.ok(a >= 0 && b > a, `${from} not found in index.html`);
  return html.slice(a, b);
};
const src = cut('function reqCreds(r){', 'function renderIntegrations(')
          + cut('async function approveReq(', 'async function denyReq(');

const INTS = [
  {id: 'id', provider: 'cloudflare', env_var: 'R2_ACCESS_KEY_ID', label: 'Cloudflare R2', live: true},
  {id: 'sec', provider: 'cloudflare', env_var: 'R2_SECRET_ACCESS_KEY', label: 'Cloudflare R2', live: true},
];
function sandbox(req, post) {
  const log = [], els = {};
  const sb = {
    AUTH_INTS: INTS, AUTH_REQS: [{id: 'r', uuid: 'pane-uuid', ...req}], SESSIONS: [],
    document: {getElementById: id => els[id] || (els[id] = {})}, els, log,
    esc: s => s, pvHTML: () => '<icon>', buzz() {}, toast: t => log.push(`toast:${t}`),
    post: post || (async (u, b) => log.push(`post:${u}:${b.cred_id}`)),
    sheetChoose: (t, items) => { log.push('picker'); sb.items = items; },
    closeSheet: () => log.push('close'), loadAuth: () => log.push('reload'),
    openAddIntegration: () => log.push('add'),
  };
  vm.createContext(sb);
  vm.runInContext(src, sb);
  return sb;
}
async function run(name, fn) {
  try { await fn(); console.log(`ok - ${name}`); }
  catch (e) { console.error(`FAIL - ${name}`); console.error(e); process.exitCode = 1; }
}

await run('one match: card names it, approve grants it, no picker', async () => {
  const sb = sandbox({service: 'r2-access-key-id', matches: ['id']});
  sb.renderRequests(sb.AUTH_REQS);
  assert.ok(sb.els['auth-reqlist'].innerHTML.includes('grants R2_ACCESS_KEY_ID · Cloudflare R2'));
  await sb.approveReq('r');
  assert.deepStrictEqual(sb.log,
    ['post:/api/requests/r/approve:id', 'toast:granted R2_ACCESS_KEY_ID', 'reload']);
});
await run('double tap grants once', async () => {
  const sb = sandbox({service: 'x', matches: ['id']});
  await Promise.all([sb.approveReq('r'), sb.approveReq('r')]);
  assert.strictEqual(sb.log.filter(l => l.startsWith('post:')).length, 1);
});
await run('several matches: picker lists only those, told apart by env var', async () => {
  const sb = sandbox({service: 'cloudflare-r2', matches: ['id', 'sec']});
  await sb.approveReq('r');
  assert.deepStrictEqual(sb.log, ['picker']);
  assert.strictEqual(new Set(sb.items.map(i => i.label)).size, 2);
  await sb.items[1].on();
  assert.ok(sb.log.includes('post:/api/requests/r/approve:sec'));
});
await run('older server without matches: exact env var still skips the picker', async () => {
  const sb = sandbox({service: 'R2_ACCESS_KEY_ID'});
  await sb.approveReq('r');
  assert.ok(sb.log.includes('post:/api/requests/r/approve:id'));
});
await run('failed grant says so and reloads the request', async () => {
  const sb = sandbox({service: 'x', matches: ['id']}, async () => { throw new Error('nope'); });
  await sb.approveReq('r');
  assert.deepStrictEqual(sb.log, ['toast:grant failed: nope', 'reload']);
});
