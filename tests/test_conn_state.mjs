// Connection-state logic in static/index.html: the heartbeat watchdog, the
// pill's state priority, outage bookkeeping and the build pin. Like
// test_build_reload.mjs it extracts the real functions from the page, so it
// fails the moment the shipped code drifts from what is asserted here.
import { readFileSync } from 'fs';
import vm from 'vm';
import assert from 'assert';

const html = readFileSync(new URL('../static/index.html', import.meta.url), 'utf8');

function fn(name) {
  const head = html.indexOf(`function ${name}(`);
  assert.ok(head >= 0, `function ${name} not found in index.html`);
  const start = html.lastIndexOf('\n', head) + 1;       // keep a leading `async`
  const end = html.indexOf('\n}\n', head) + 3;
  return html.slice(start, end);
}

const OPEN = 1, CONNECTING = 0;

function sandbox(extra = {}) {
  const posted = [];
  const store = {};
  const sb = {
    Date, JSON, Math, console,
    HB_STALE_MS: 30000, STUCK_AGE_S: 20,
    CONN: { fleet: {at: 0, hb: false, age: 0}, pane: {at: 0, hb: false},
            outage: null, unreach: false, offline: false, downSince: 0,
            probeT: null, paintT: null, shown: '' },
    sockOpen: w => !!(w && w.readyState === 1),
    started: true, tries: 3, fleetWS: null, paneWS: null, paneWantUuid: null,
    MY_BUILD: 'abc',
    document: { visibilityState: 'visible' },
    localStorage: { getItem: k => (k in store ? store[k] : null),
                    setItem: (k, v) => { store[k] = String(v); },
                    removeItem: k => { delete store[k]; } },
    fetch: async (url, opts) => { posted.push({url, body: opts && opts.body}); return {ok: true}; },
    clearTimeout() {}, setTimeout() { return 0; },
    connPaint() {}, connProbe() {},
    ...extra,
  };
  sb.__posted = posted;
  sb.__store = store;
  vm.createContext(sb);
  for (const f of ['connTouch', 'connStale', 'connView', 'connLost', 'connMaybeBack',
                   'connReport', 'connFlush', 'connWatch', 'pageBuild'])
    if (!(f in extra)) vm.runInContext(fn(f), sb);
  return sb;
}

async function run(name, f) {
  try { await f(); console.log(`ok - ${name}`); }
  catch (e) { console.error(`FAIL - ${name}`); console.error(e); process.exitCode = 1; }
}

await run('a silent socket is only stale once it has proved it sends heartbeats', () => {
  const sb = sandbox();
  const now = Date.now();
  assert.strictEqual(sb.connStale({at: now - 60000, hb: false}, now, true), false,
    'old server (no hb ever) — quiet is not dead');
  assert.strictEqual(sb.connStale({at: now - 29000, hb: true}, now, true), false);
  assert.strictEqual(sb.connStale({at: now - 31000, hb: true}, now, true), true);
  assert.strictEqual(sb.connStale({at: now - 31000, hb: true}, now, false), false,
    'a socket that is not open is the reconnect path\'s job, not the watchdog\'s');
});

await run('heartbeat frames refresh liveness and the fleet build age', () => {
  const sb = sandbox();
  sb.connTouch('fleet', {hb: 1, age: 42});
  assert.strictEqual(sb.CONN.fleet.hb, true);
  assert.strictEqual(sb.CONN.fleet.age, 42);
  assert.ok(Date.now() - sb.CONN.fleet.at < 1000);
  sb.connTouch('pane', {text: 'x'});
  assert.strictEqual(sb.CONN.pane.hb, false, 'a data frame alone does not prove hb support');
});

await run('pill priority: offline > unreachable > reconnecting > stuck > busy', () => {
  const sb = sandbox();
  const v = s => (sb.connView(s) || {k: null}).k;
  assert.strictEqual(v({offline: true, down: true, unreach: true, busy: true}), 'off');
  assert.strictEqual(v({down: true, unreach: true, busy: true}), 'unreach');
  assert.strictEqual(v({down: true, busy: true}), 're');
  assert.strictEqual(v({stuck: true, busy: true}), 'stuck');
  assert.strictEqual(v({busy: true}), 'busy');
  assert.strictEqual(v({}), null);
});

// The reproduced bug: after a network switch the phone's socket keeps
// readyState OPEN but nothing ever arrives again. Before the watchdog nothing
// redialled it until the OS timed the TCP connection out, minutes later.
await run('watchdog redials an OPEN-but-dead fleet and pane socket (zombie)', () => {
  let fleetDials = 0, paneDials = 0;
  const sb = sandbox({
    connectFleet() { fleetDials++; },
    connectPane(u) { paneDials++; assert.strictEqual(u, 'P1'); },
  });
  sb.fleetWS = {readyState: OPEN};
  sb.paneWS = {readyState: OPEN};
  sb.paneWantUuid = 'P1';
  sb.CONN.fleet = {at: Date.now() - 45000, hb: true, age: 0};
  sb.CONN.pane = {at: Date.now() - 45000, hb: true};
  sb.connWatch();
  assert.strictEqual(fleetDials, 1);
  assert.strictEqual(paneDials, 1);
  assert.strictEqual(sb.tries, 0, 'a stale redial starts the fast backoff over');
  assert.ok(sb.CONN.outage, 'the zombie counts as an outage');
  assert.strictEqual(sb.CONN.outage.cause, 'stale');
});

await run('watchdog leaves a live socket and a hidden page alone', () => {
  let dials = 0;
  const sb = sandbox({ connectFleet() { dials++; }, connectPane() { dials++; } });
  sb.fleetWS = {readyState: OPEN};
  sb.CONN.fleet = {at: Date.now() - 5000, hb: true, age: 0};
  sb.connWatch();
  assert.strictEqual(dials, 0);
  sb.CONN.fleet.at = Date.now() - 90000;
  sb.document.visibilityState = 'hidden';
  sb.connWatch();
  assert.strictEqual(dials, 0, 'hidden: the OS may freeze us; onResume redials');
});

await run('an outage is reported once both sockets are back, with its window', () => {
  const sb = sandbox();
  sb.connLost('fleet', 'close', 1006);
  sb.connLost('fleet', 'close', 1006);           // failed redial
  assert.strictEqual(sb.CONN.outage.attempts, 1);
  sb.CONN.outage.lost_at -= 8000;                // it lasted 8s
  sb.paneWantUuid = 'P1';
  sb.fleetWS = {readyState: OPEN};
  sb.paneWS = {readyState: CONNECTING};
  sb.connMaybeBack();
  assert.ok(sb.CONN.outage, 'pane still down — not back yet');
  sb.paneWS = {readyState: OPEN};
  sb.connMaybeBack();
  assert.strictEqual(sb.CONN.outage, null);
  assert.strictEqual(sb.__posted.length, 1);
  assert.strictEqual(sb.__posted[0].url, '/api/connlog');
  const [o] = JSON.parse(sb.__posted[0].body).outages;
  assert.strictEqual(o.ch, 'fleet');
  assert.strictEqual(o.code, 1006);
  assert.strictEqual(o.build, 'abc');
  assert.ok(o.back_at - o.lost_at >= 8000);
});

await run('blips and backgrounded drops are not reported', () => {
  const sb = sandbox();
  sb.connLost('fleet', 'close', 1006);           // back within 2s
  sb.fleetWS = {readyState: OPEN};
  sb.connMaybeBack();
  assert.strictEqual(sb.__posted.length, 0);
  sb.fleetWS = null;
  sb.document.visibilityState = 'hidden';
  sb.connLost('fleet', 'close', 1006);
  assert.strictEqual(sb.CONN.outage, null, 'a hidden page losing its socket is expected');
});

// The build pin. A tab opened at /?pane=… (every notification tap) used to pin
// whatever "/" held in the HTTP cache — an older build — so the first ping
// looked like a deploy and the tab reloaded on a loop. The stamped meta is
// this document's own build.
await run('pageBuild reads the build the server stamped into this document', () => {
  const sb = sandbox();
  const doc = { querySelector: sel => sel === 'meta[name="dispatch-build"]'
                ? { getAttribute: () => 'b1ld' } : null };
  assert.strictEqual(sb.pageBuild(doc), 'b1ld');
  assert.strictEqual(sb.pageBuild({ querySelector: () => null }), null);
});

await run('the page pins MY_BUILD from the meta before any ping', () => {
  const at = html.indexOf('MY_BUILD = pageBuild(document);');
  const ping = html.indexOf("if (MY_BUILD === null) checkBuild();");
  assert.ok(at > 0 && ping > at, 'meta pin must run before the ping fallback');
  assert.ok(html.indexOf('if (MY_BUILD !== null) return;') > at,
    'the force-cache guess is skipped when the meta is there');
});

if (!process.exitCode) console.log('\nAll connection-state tests passed');
