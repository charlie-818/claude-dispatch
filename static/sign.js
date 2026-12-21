/* Sign from the phone (server half: signing.py).

   Two views in one screen. The list: what chats have queued for signing. The run:
   the real terminal, with whatever it is asking right now as buttons underneath.
   Loaded before the page's main script; everything here runs later, on a tap, so
   it can use the page's helpers (post, toast, buzz, esc, b64url, pushNav …). */
(() => {
const CSS = `
#s-sign{background:var(--bg)}
.sg-head{display:flex;align-items:center;gap:6px;padding:8px 14px 8px 4px;min-height:52px;
  border-bottom:1px solid var(--line);flex:none}
.sg-back{width:44px;height:44px;border:none;background:none;color:var(--fg2);padding:11px;cursor:pointer;flex:none}
.sg-title{flex:1;min-width:0;font:700 16px/1.3 var(--ui);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sg-stop{flex:none;height:40px;padding:0 14px;border-radius:var(--r);border:1px solid var(--line2);
  background:none;color:var(--red);font:600 14px var(--ui);cursor:pointer}
.sg-scroll{flex:1;min-height:0;overflow-y:auto;padding:14px;display:flex;flex-direction:column;gap:12px}
.sg-empty{color:var(--dim);font:15px/1.5 var(--ui);padding:24px 4px}
.sg-card{background:var(--panel2);border:1px solid var(--line);border-radius:var(--r2);padding:14px;
  display:flex;flex-direction:column;gap:8px}
.sg-card h3{margin:0;font:700 17px/1.3 var(--ui);overflow-wrap:anywhere}
.sg-detail{font:15px/1.45 var(--ui);color:var(--fg2);white-space:pre-wrap;overflow-wrap:anywhere}
.sg-meta{font:13px/1.45 var(--ui);color:var(--dim);overflow-wrap:anywhere}
.sg-warn{color:var(--amber)} .sg-ok{color:var(--green)} .sg-bad{color:var(--red)}
.sg-row{display:flex;gap:8px;margin-top:4px}
.sg-btn{flex:1;min-width:0;min-height:50px;border-radius:var(--r);border:1px solid var(--line2);
  background:var(--panel3);color:var(--fg);font:700 15px/1.2 var(--ui);padding:8px 12px;cursor:pointer}
.sg-btn.go{background:#d77757;border-color:#d77757;color:#2a1206;flex:2}
.sg-btn:active{filter:brightness(.88)} .sg-btn:disabled{opacity:.4}
.sg-link{align-self:flex-start;border:none;background:none;color:var(--blue);font:600 14px var(--ui);
  padding:8px 0;cursor:pointer}
.sg-code{margin:0;max-height:46vh;overflow:auto;background:var(--bg);border:1px solid var(--line);
  border-radius:var(--r);padding:10px;font:11.5px/1.5 var(--mono);color:var(--fg2);white-space:pre}
.sg-lab{font:600 13px var(--ui);color:var(--dim);padding:8px 2px 0}
.sg-card.later{background:none}
.sg-card.later [data-a=run]{background:none;border-color:var(--line2);color:var(--amber);opacity:1}
.sg-past{display:flex;align-items:center;gap:10px;padding:11px 2px;border-top:1px solid var(--line)}
.sg-past>div{flex:1;min-width:0}
.sg-past .sg-why{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden}
.sg-past b{display:block;font:600 14px/1.35 var(--ui);overflow-wrap:anywhere}
.sg-past button{flex:none;height:40px;padding:0 12px;border-radius:var(--r);border:1px solid var(--line2);
  background:none;color:var(--fg2);font:600 13px var(--ui);cursor:pointer}
.sg-foot{flex:none;padding:10px 14px calc(env(safe-area-inset-bottom) + 12px);border-top:1px solid var(--line);
  background:var(--panel2);display:flex;flex-direction:column;gap:8px}
.sg-user{position:absolute;width:1px;height:1px;opacity:0;border:0;padding:0;pointer-events:none}
.sg-term{flex:1;min-height:0;overflow-y:auto;margin:0;padding:12px 14px;font:12px/1.5 var(--mono);
  color:var(--fg2);white-space:pre-wrap;overflow-wrap:anywhere}
.sg-q{font:600 16px/1.4 var(--ui);overflow-wrap:anywhere;max-height:30vh;overflow-y:auto}
.sg-sub{font:14px/1.45 var(--ui);color:var(--dim)}
.sg-in{width:100%;background:var(--panel3);border:1px solid var(--line2);border-radius:var(--r);
  padding:13px 12px;color:var(--fg);font:16px var(--ui);outline:none}
.sg-in:focus{border-color:var(--blue)}
.sg-n{flex:none;min-width:22px;height:22px;border-radius:11px;background:var(--amber);color:#2b1d00;
  font:700 12px/22px var(--ui);text-align:center;padding:0 6px}
#fab .sg-dot{position:absolute;top:-3px;right:-3px}
/* a toast low on this screen would sit on top of the question being approved */
body:has(#s-sign.on) #toast{bottom:auto;top:calc(env(safe-area-inset-top) + 64px)}
`;
const PEN = '<svg class="dp-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>';
const NEED = {password: 'a password (the script says which one)', keychain: 'a tap on the popup on your Mac',
              ledger: 'your Ledger, plugged into the Mac'};
const ARM_MS = 500;        // a new question's buttons ignore taps meant for the last one
const $ = id => document.getElementById(id);
const on = () => $('s-sign') && $('s-sign').classList.contains('on');
let COUNT = 0, ITEMS = [], OPEN = null, RUN = null, WS = null, retryT = null, tries = 0;

function mount(){
  if ($('sg-css')) return;
  const st = document.createElement('style');
  st.id = 'sg-css'; st.textContent = CSS; document.head.appendChild(st);
}

/* ── entry points: the + sheet, its badge, the push ── */
function setSignCount(n){
  const was = COUNT; COUNT = n || 0; mount();
  const fab = $('fab'); if (!fab) return;
  let d = fab.querySelector('.sg-dot');
  if (!COUNT){ if (d) d.remove(); }
  else {
    if (!d){ d = document.createElement('span'); d.className = 'sg-n sg-dot'; fab.appendChild(d); }
    d.textContent = COUNT;
  }
  if (was !== COUNT && on() && !RUN) loadList();
}
function signRow(){
  mount();
  const r = document.createElement('button');
  r.className = 'dp-row'; r.dataset.name = 'sign';
  r.innerHTML = PEN + '<span class="dp-name">Sign</span>'
    + (COUNT ? `<span class="sg-n">${COUNT}</span>` : '') + DP_ICONS.chev;
  // closeSheet() pops the sheet's history entry asynchronously; showing the screen
  // before that pop lands would have it popped straight back off.
  r.onclick = () => {
    const go = () => showSign();
    if (window.history.state && window.history.state.v === 'sheet')
      window.addEventListener('popstate', () => setTimeout(go), {once: true});
    else setTimeout(go);
    closeSheet();
  };
  return r;
}
function showSign(pane){
  mount();
  if (!on() || (pane || null) !== RUN) pushNav({v: 'sign', pane: pane || undefined});
  hideScreens();
  $('s-sign').classList.add('on');
  setThemeColor('#14171b');
  stopWatch();
  RUN = pane || null;
  if (RUN) openRun(); else { $('s-sign').innerHTML = ''; loadList(); }
}

/* ── the passkey, once per run ── */
async function touch(body){
  const o = await post('/api/sign/auth', body);
  o.challenge = b64url.dec(o.challenge);
  (o.allowCredentials || []).forEach(c => c.id = b64url.dec(c.id));
  const c = await navigator.credentials.get({publicKey: o});
  const response = {};
  for (const k of ['clientDataJSON', 'authenticatorData', 'signature', 'userHandle'])
    if (c.response[k]) response[k] = b64url.enc(c.response[k]);
  return post('/api/sign/start', {...body, credential: {id: c.id, rawId: b64url.enc(c.rawId),
    type: c.type, clientExtensionResults: c.getClientExtensionResults(), response}});
}
const why = e => e && e.name === 'NotAllowedError' ? 'not confirmed, nothing ran' : String(e.message || e);
async function start(body, btn){
  if (btn) btn.disabled = true;
  try { const r = await touch(body); buzz(20); showSign(r.uuid); }
  catch(e){ toast(why(e), true); if (btn) btn.disabled = false; if (on() && !RUN) loadList(); }
}

/* ── list ── */
const listed = a => a.length < 2 ? a.join('') : a.slice(0, -1).join(', ') + ' and ' + a[a.length - 1];
const ago = t => { const m = Math.max(0, (Date.now() / 1000 - t) / 60);
  return m < 1 ? 'just now' : m < 60 ? `${m | 0}m ago` : m < 1440 ? `${m / 60 | 0}h ago` : `${m / 1440 | 0}d ago`; };
// The phone's own time zone: scripts print Pacific, and a card must not make anyone convert.
const at = t => { const d = new Date(t * 1000), hm = d.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  return d.toDateString() === new Date().toDateString() ? hm : d.toLocaleDateString([], {weekday: 'short'}) + ' ' + hm; };
async function loadList(){
  let d;
  try {
    const r = await fetch('/api/sign');
    if (r.status === 401){ authState().then(relock); return; }
    d = await r.json();
    if (!r.ok) throw new Error(d.error || r.status);
  } catch(e){ toast(why(e), true); d = {items: ITEMS}; }
  ITEMS = d.items;
  if (on() && !RUN) paintList();
}
function paintList(){
  const todo = ITEMS.filter(i => i.status === 'pending' || i.status === 'running');
  const live = todo.filter(i => i.open || i.status === 'running');
  const later = todo.filter(i => !live.includes(i)).sort((x, y) => x.after - y.after);
  const claude = ITEMS.filter(i => i.status === 'waiting');
  const past = ITEMS.filter(i => i.status === 'done' || i.status === 'stopped');
  $('s-sign').innerHTML = `
    <div class="sg-head"><button class="sg-back" data-a="back" aria-label="back">${DP_ICONS.back}</button>
      <div class="sg-title">Sign</div></div>
    <div class="sg-scroll">
      ${live.length ? live.map(card).join('') : later.length ? '' : '<div class="sg-empty">Nothing to sign now. When a chat needs your signature, it shows up here and on your lock screen.</div>'}
      ${claude.length ? '<div class="sg-lab">Waiting on Claude</div><div>' + claude.map(claudeRow).join('') + '</div>' : ''}
      ${later.length ? '<div class="sg-lab">Later. Your phone tells you when each one opens.</div>' + later.map(card).join('') : ''}
      ${past.length ? '<div class="sg-lab">Recent</div><div>' + past.map(pastRow).join('') + '</div>' : ''}
    </div>
    <div class="sg-foot"><button class="sg-btn" data-a="shell">Open a blank terminal</button></div>`;
}
function card(i){
  const opened = OPEN && OPEN.id === i.id;
  const from = [i.chat || 'a closed chat', ago(i.created)].join(' · ');
  const need = i.needs.length ? `<div class="sg-meta">Needs ${listed(i.needs.map(n => NEED[n]))}.</div>` : '';
  // What the chat tried before it queued this. An edit since then makes that worthless.
  const c = i.checked, byChat = c && c.by === 'chat';
  const chk = (!c || (byChat && i.edited) ? '' : `<div class="sg-meta ${c.ok ? 'sg-ok' : 'sg-bad'}">${byChat && c.msg
      ? `Rehearsed ${ago(c.at)}: ${esc(c.msg)}` : `${byChat ? 'Status check' : 'Dry run'} ${c.ok ? 'passed' : 'failed'} ${ago(c.at)}`}</div>`)
    + (i.skipped ? `<div class="sg-meta sg-warn">Not rehearsed: ${esc(i.skipped)}</div>` : '');
  const cmd = [i.script, ...i.args].join(' ');
  const wait = !i.open && i.status === 'pending';
  return `<div class="sg-card${wait ? ' later' : ''}" data-id="${esc(i.id)}"><h3>${esc(i.title)}</h3>
    ${i.detail ? `<div class="sg-detail">${esc(i.detail)}</div>` : ''}
    ${i.half ? `<div class="sg-meta sg-ok">First part signed ${ago(i.half)}. This is the second.</div>` : ''}
    ${need}<div class="sg-meta">${esc(from)}</div>
    ${i.edited && !i.missing ? '<div class="sg-meta sg-warn">The chat edited this script after queueing it. Read it again before you sign.</div>' : ''}
    ${i.missing ? '<div class="sg-meta sg-bad">The script file is gone.</div>' : ''}${chk}
    ${i.status === 'running'
      ? `<div class="sg-row"><button class="sg-btn go" data-a="resume">Go back to it</button></div>`
      : `<button class="sg-link" data-a="script">${opened ? 'Hide script' : 'Read the script'}</button>
         ${opened ? `<div class="sg-meta">${esc(cmd)}</div><pre class="sg-code">${esc(OPEN.text)}</pre>` : ''}
         ${i.failed ? `<div class="sg-row">${fixBtn(i)}</div>` : ''}
         <div class="sg-row"><button class="sg-btn" data-a="dismiss">Dismiss</button>
         ${i.check.length ? `<button class="sg-btn" data-a="check" ${i.missing ? 'disabled' : ''}>Dry run</button>` : ''}
         <button class="sg-btn go" data-a="run" ${i.missing || wait ? 'disabled' : ''}>${wait ? 'Opens ' + esc(at(i.after)) : 'Sign'}</button></div>`}
  </div>`;
}
function pastRow(i){
  const ok = i.status === 'done';
  return `<div class="sg-past" data-id="${esc(i.id)}"><div><b>${esc(i.title)}</b>
    <span class="sg-meta"><span class="${ok ? 'sg-ok' : 'sg-bad'}">${ok ? 'Done' : 'Stopped'}</span>
    ${ago(i.finished)}${!ok && i.result ? ' · ' + esc(i.result) : ''}</span></div>
    ${ok ? '' : `<button data-a="fix">${i.fix ? 'Open fix' : 'Fix'}</button>`}
    ${ok || i.missing ? '' : '<button data-a="run">Run again</button>'}</div>`;
}
/* A run that paused for a chat. If that chat was listening it is already on it. If not,
   one tap tells it, and if it is closed one tap starts another. */
function claudeRow(i){
  const act = i.fix ? ['fix', 'Open chat'] : !i.chat_live ? ['fix', 'Start a chat'] : i.told ? null : ['tell', 'Tell Claude'];
  return `<div class="sg-past" data-id="${esc(i.id)}"><div><b>${esc(i.title)}</b>
    <span class="sg-meta">${!i.fix && !i.chat_live ? 'Its chat is closed' : i.fix || i.told ? 'Claude knows' : 'Claude has not been told'}
    · ${ago(i.finished)}</span><span class="sg-meta sg-why">${esc(i.result)}</span></div>
    ${act ? `<button data-a="${act[0]}">${act[1]}</button>` : i.missing ? '' : '<button data-a="run">Run again</button>'}</div>`;
}
async function tell(i){
  await post('/api/send', {uuid: i.chat_uuid, text: i.ask});
  await post(`/api/sign/${i.id}/told`, {});
  toast(`told ${i.chat}`);
}
/* A failed card's way out: a chat that starts with the output and finds the cause.
   While that chat is open the button leads to it instead of starting another. */
const fixBtn = (i, go) => `<button class="sg-btn${go ? ' go' : ''}" data-a="fix">${i.fix ? 'Open the fixing chat' : 'Fix in a new chat'}</button>`;
async function fix(i, pane, btn){
  btn.disabled = true; buzz(14);
  if (!i.fix) toast(i.status === 'waiting' ? 'starting a chat…' : 'starting a chat to fix it…');
  try {
    const r = await post(`/api/sign/${i.id}/fix`, {});
    if (pane) await post('/api/sign/close', {uuid: pane}).catch(() => {});   // its output is saved
    stopWatch(); RUN = null;
    showFleet();
    if (SESSIONS.some(s => s.uuid === r.uuid)) openSession(r.uuid);
    else PENDING_PANE = r.uuid;              // drop into it once it lands in the fleet
  } catch(e){ toast(why(e), true); btn.disabled = false; }
}
async function listTap(a, i, btn){
  if (a === 'back') return window.history.back();
  if (a === 'shell') return start({mode: 'shell'}, btn);
  if (!i) return;
  if (a === 'resume') return showSign(i.pane);
  if (a === 'fix') return fix(i, null, btn);
  if (a === 'tell'){
    btn.disabled = true;
    try { await tell(i); } catch(e){ toast(why(e), true); }
    return loadList();
  }
  // i.sha is the file as it was when this card was drawn. If it changed since,
  // the server refuses and the reload below shows the edited-script warning.
  if (a === 'run' || a === 'check') return start({mode: a, id: i.id, sha: i.sha}, btn);
  if (a === 'dismiss'){
    btn.disabled = true;
    try { await post(`/api/sign/${i.id}/dismiss`, {}); } catch(e){ toast(why(e), true); }
    return loadList();
  }
  if (a === 'script'){
    if (OPEN && OPEN.id === i.id){ OPEN = null; return paintList(); }
    try {
      const r = await fetch(`/api/sign/${i.id}/script`), d = await r.json();
      if (!r.ok) throw new Error(d.error || r.status);
      OPEN = {id: i.id, text: d.text}; i.sha = d.sha; paintList();
    } catch(e){ toast(why(e), true); }
  }
}

/* ── run ── */
let NOW = null, shownKey = '', armT = null;
function stopWatch(){
  clearTimeout(retryT); clearTimeout(armT);
  if (WS){ const w = WS; WS = null; w.onclose = w.onmessage = null; w.close(); }
}
function itemOf(pane){ return ITEMS.find(i => i.pane === pane); }
async function openRun(){
  const pane = RUN;
  NOW = null; shownKey = ''; tries = 0;
  $('s-sign').innerHTML = `
    <div class="sg-head"><button class="sg-back" data-a="back" aria-label="back">${DP_ICONS.back}</button>
      <div class="sg-title" id="sg-title">Terminal</div>
      <button class="sg-stop" data-a="interrupt" id="sg-stop">Stop</button></div>
    <pre class="sg-term" id="sg-term"></pre><div class="sg-foot" id="sg-foot"></div>`;
  paintRun({state: 'opening', text: ''});
  watch(pane);
  await loadList();
  const it = itemOf(pane);
  if (RUN === pane && it){
    RUNITEM = it;
    $('sg-title').textContent = (it.mode === 'check' ? 'Dry run: ' : '') + it.title;
    shownKey = ''; if (NOW) paintRun(NOW);
  }
}
let RUNITEM = null;
function watch(pane){
  const w = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/sign/' + pane);
  WS = w;
  w.onmessage = e => {
    if (!on() || RUN !== pane) return stopWatch();
    tries = 0; paintRun(JSON.parse(e.data));
  };
  w.onclose = () => {
    if (WS !== w || !on() || RUN !== pane || (NOW && NOW.state === 'gone')) return;
    if (NOW) paintRun({...NOW, state: 'offline', prompt: null});
    retryT = setTimeout(() => { if (on() && RUN === pane) watch(pane); }, Math.min(700 * 2 ** tries++, 5000));
  };
}
function paintRun(d){
  if (d.state === 'gone' && NOW) d = {...NOW, state: 'gone', prompt: null};
  NOW = d;
  const t = $('sg-term'), foot = $('sg-foot');
  if (!t) return;
  if (t.textContent !== d.text){
    const low = t.scrollHeight - t.scrollTop - t.clientHeight < 60;
    t.textContent = d.text;
    if (low) t.scrollTop = t.scrollHeight;
  }
  $('sg-stop').hidden = !['running', 'prompt', 'keychain', 'ledger'].includes(d.state);
  // Repaint the foot only when what is asked changes: output keeps streaming, and
  // rebuilding it would wipe a half-typed password or eat a tap.
  const key = d.state + '|' + (d.prompt ? d.prompt.id : '') + '|' + (d.message || '');
  if (key === shownKey) return;
  shownKey = key;
  foot.innerHTML = footer(d);
  clearTimeout(armT);
  if (d.prompt){
    const bs = [...foot.querySelectorAll('button')];
    bs.forEach(b => b.disabled = true);
    armT = setTimeout(() => bs.forEach(b => b.disabled = false), ARM_MS);
    buzz(14);
  }
  t.scrollTop = t.scrollHeight;
}
const b = (a, label, go) => `<button class="sg-btn${go ? ' go' : ''}" data-a="${a}">${esc(label)}</button>`;
// The encrypted key backup a lock script prints: 184 characters, hopeless to select by hand on a phone.
function backupLine(text, question){
  const m = /copy it back/i.test(question) && /^[ \t]*(vaulto-key-1\.[\w-]{171}|vaulto-evm-key-1\.[\w-]{128})[ \t]*$/m.exec(text);
  return m ? m[1] : '';
}
const row = (...x) => `<div class="sg-row">${x.join('')}</div>`;
function footer(d){
  const p = d.prompt, it = RUNITEM && RUNITEM.pane === RUN ? RUNITEM : null;
  if (p){
    const q = `<div class="sg-q">${esc(p.question)}</div>`;
    const bk = p.kind === 'password' && backupLine(d.text, p.question);
    if (bk) return q + row(b('copybackup', 'Copy backup line'))
      + `<form data-f="password"><input class="sg-in" id="sg-in" type="password" autocomplete="off" autocapitalize="off" spellcheck="false" aria-label="saved backup line" placeholder="paste it from where you saved it">`
      + `<div class="sg-row"><button class="sg-btn go" type="submit">Check</button></div></form>`
      + '<div class="sg-sub">Save it in your password manager first, then copy it from there.</div>';
    // A bot wallet or agent key's password may come from the phone's password manager, behind its screen lock. The name
    // keeps it apart from other logins saved for this site. Any other key (the multisig one) still has to be typed.
    const wallet = p.kind === 'password' && (/^(\w+ (?:wallet|agent) key) password\b/.exec(p.question) || [])[1];
    if (p.kind === 'password') return q
      + `<form data-f="password">${wallet ? `<input class="sg-user" type="text" name="username" autocomplete="username" value="${esc(wallet)}" readonly tabindex="-1" aria-hidden="true">` : ''}`
      + `<input class="sg-in" id="sg-in" type="password" name="password" autocomplete="${wallet ? 'current-password' : 'off'}" autocapitalize="off" spellcheck="false" aria-label="password" placeholder="password">`
      + `<div class="sg-row"><button class="sg-btn go" type="submit">Unlock</button></div></form>`
      + '<div class="sg-sub">Goes straight to the terminal. It is not saved.</div>';
    if (p.kind === 'enter') return q + row(b('no', 'Stop here'), b('yes', 'Continue', true));
    if (p.kind === 'typed') return q + row(b('no', 'Stop here'), b('yes', 'Type ' + p.typed, true));
    if (p.kind === 'retry') return q + row(b('quit', 'Quit'), b('skip', 'Skip'), b('retry', 'Retry', true));
    return q + row(b('no', 'No'), b('yes', 'Yes', true));
  }
  const msg = (cls, head, sub) => `<div class="sg-q ${cls}">${esc(head)}</div>` + (sub ? `<div class="sg-sub">${esc(sub)}</div>` : '');
  const reply = (it && it.reply) || d.reply;
  switch (d.state){
    case 'keychain': return msg('sg-warn', 'Waiting for the popup on your Mac',
      'macOS wants you to allow the key on its own screen. It can\'t be tapped from here.');
    case 'ledger': return msg('sg-warn', 'Confirm on your Ledger', 'Unlock it, open the app and approve on the device.');
    case 'done': if (d.again) return msg('sg-ok', 'First part done', `The rest opens ${at(d.again)}. It is back on your list, and your phone tells you then.`)
      + row(b('close', 'Close'));
      return msg('sg-ok', 'Done', d.message.replace(/\s*Tell Claude.*$/, ''))
      + row(b('close', 'Close'), reply && it && it.chat_live ? b('reply', `Tell ${it.chat} "${reply}"`, true) : '');
    case 'waiting': {
      const knows = !it || (d.told && it.chat_live);
      return msg('', 'Waiting on Claude', d.message)
        + `<div class="sg-sub">${knows ? 'Claude knows. Nothing for you to do.' : it.chat_live ? 'The chat has not been told yet.' : 'The chat that queued this is closed.'}
          The card comes back when it is ready.</div>`
        + row(b('close', 'Close'), knows ? '' : it.chat_live ? b('tell', `Tell ${it.chat}`, true) : b('fix', 'Start a chat for it', true));
    }
    case 'stopped': return msg('sg-bad', 'Stopped', d.message) + (it ? row(fixBtn(it, true)) : '')
      + row(b('close', 'Close'), it ? b('rerun', 'Run again') : '');
    case 'shell': return `<form data-f="command"><input class="sg-in" id="sg-in" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" aria-label="command" placeholder="bash ~/.vaulto/…">`
      + `<div class="sg-row">${b('close', 'Close')}<button class="sg-btn go" type="submit">Run</button></div></form>`;
    case 'gone': return msg('', 'This terminal is closed') + row(b('back', 'Back to the list'));
    case 'offline': return msg('', 'Reconnecting' , 'The script keeps running on your Mac.');
    case 'opening': return msg('', 'Opening a terminal on your Mac');
    default: return msg('', 'Running');
  }
}
async function answer(body){
  const pane = RUN, send = () => post('/api/sign/answer', {uuid: pane, ...body});
  try {
    try { await send(); }
    catch(e){                                   // the 15-minute approval ran out
      if (String(e.message) !== 'confirm it is you') throw e;
      await touch({mode: 'resume', uuid: pane}); await send();
    }
    buzz(20); return true;
  } catch(e){ toast(why(e), true); shownKey = ''; if (RUN === pane && NOW) paintRun(NOW); return false; }
}
async function runTap(a, btn){
  if (a === 'back') return window.history.back();
  if (a === 'copybackup'){
    try { await navigator.clipboard.writeText(backupLine(NOW.text, NOW.prompt.question)); toast('copied, now save it'); }
    catch(e){ toast('could not copy: press and hold the line above', true); }
    return;
  }
  const it = RUNITEM && RUNITEM.pane === RUN ? RUNITEM : null;
  if (a === 'fix') return fix(it, RUN, btn);
  btn.disabled = true;
  if (a === 'interrupt'){ await answer({action: a}); btn.disabled = false; return; }
  if (a === 'close' || a === 'reply' || a === 'rerun' || a === 'tell'){
    try {
      if (a === 'tell'){                     // the server wrote the message when the run ended
        await loadList();
        await tell(ITEMS.find(x => x.id === it.id));
      }
      if (a === 'reply'){
        await post('/api/send', {uuid: it.chat_uuid, text: it.reply || NOW.reply});
        toast(`told ${it.chat}`);
      }
      await post('/api/sign/close', {uuid: RUN});
      if (a !== 'rerun') return window.history.back();
      await loadList();
      const again = ITEMS.find(x => x.id === it.id);
      return start({mode: 'run', id: again.id, sha: again.sha}, btn);
    } catch(e){ toast(why(e), true); btn.disabled = false; return; }
  }
  if (!NOW || !NOW.prompt) return;
  $('sg-foot').querySelectorAll('button').forEach(x => x.disabled = true);
  await answer({action: a, prompt: NOW.prompt.id});
}

document.addEventListener('click', e => {
  const btn = e.target.closest('#s-sign [data-a]');
  if (!btn || btn.disabled) return;
  if (RUN) return runTap(btn.dataset.a, btn);
  const host = btn.closest('[data-id]');
  listTap(btn.dataset.a, host && ITEMS.find(i => i.id === host.dataset.id), btn);
});
document.addEventListener('submit', async e => {
  const f = e.target.closest('#s-sign form[data-f]');
  if (!f) return;
  e.preventDefault();
  const inp = $('sg-in'), value = inp.value, btn = f.querySelector('[type=submit]');
  if (!value || btn.disabled) return;
  btn.disabled = true; inp.value = '';
  await answer({action: f.dataset.f, value, prompt: NOW && NOW.prompt ? NOW.prompt.id : undefined});
  btn.disabled = false;
});

Object.assign(window, {showSign, signRow, setSignCount});
})();
