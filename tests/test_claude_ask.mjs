// Claude's approval dialog (static/index.html): the card shows the command that is
// waiting, and an answered dialog leaves nothing behind in the transcript.
// Extracts the real functions, so it fails if the page drifts.
import { readFileSync } from 'fs';
import vm from 'vm';
import assert from 'assert';

const html = readFileSync(new URL('../static/index.html', import.meta.url), 'utf8');
const a = html.indexOf('const DIALOG_RULE ='), b = html.indexOf('function stripGrokPrompt(', a);
assert.ok(a >= 0 && b > a, 'dialog functions not found in index.html');
const sb = {};
vm.createContext(sb);
vm.runInContext(html.slice(a, b) + ';this.read = readClaudeAsk; this.hide = hideAnsweredDialogs;', sb);

const RULE = '─'.repeat(60), DASH = '╌'.repeat(60), GONE = '\uE002';
const dialog = cmd => [RULE, ' Bash command', ' Run the suite', DASH, ...cmd.map(c => ' │ ' + c)];
const ASK = [DASH, ' Do you want to proceed?', ' ❯ 1. Yes', '   2. No', '', ' Esc to cancel · Tab to amend'];
const shown = rows => Array.from(rows).filter(r => r !== GONE);
function run(name, fn) {
  try { fn(); console.log(`ok - ${name}`); }
  catch (e) { console.error(`FAIL - ${name}`); console.error(e); process.exitCode = 1; }
}

run('card reads the title, description and whole command', () => {
  const r = sb.read(['⏺ On it.', '', ...dialog(['cd /x', '  make test', '', 'echo ok']), ...ASK]);
  assert.deepStrictEqual({...r}, {title: 'Bash command', desc: 'Run the suite', cmd: 'cd /x\n  make test\n\necho ok'});
});
run('a safety note in its own gutter is not part of the command', () => {
  const r = sb.read([...dialog(['rm x']), DASH, ' │ Dangerous rm operation', '', ...ASK.slice(1)]);
  assert.strictEqual(r.cmd, 'rm x');
});
run('two requests in a row: the card shows the one waiting now', () => {
  const r = sb.read([...dialog(['first']), '⏺ Bash(first)', ...dialog(['second']), ...ASK]);
  assert.strictEqual(r.cmd, 'second');
});
run('no command in a gutter, or a list in a reply: no card', () => {
  assert.strictEqual(sb.read([RULE, ' Pick one', ...ASK.slice(1)]), null);
  assert.strictEqual(sb.read(['⏺ Options:', ' ❯ 1. Yes', '   2. No']), null);
});
run('answered dialog cut off by the screen edge is hidden, its neighbours stay', () => {
  const rows = ['⏺ Rerunning.', '', ...dialog(['cat <<E', 'half a li']), '     7895: output', '', '⏺ Bash(sed)'];
  const n = rows.length, out = sb.hide(rows, false);
  assert.strictEqual(out.length, n);                     // the live/scrollback split must not move
  assert.deepStrictEqual(shown(out), ['⏺ Rerunning.', '', '     7895: output', '', '⏺ Bash(sed)']);
});
run('answered dialog with its question and options is hidden whole', () => {
  assert.deepStrictEqual(shown(sb.hide(['⏺ a', ...dialog(['x']), ...ASK, '⏺ b'], false)), ['⏺ a', '⏺ b']);
});
run('a swiped-away card leaves the waiting dialog readable', () => {
  const rows = [...dialog(['old']), '⏺ Bash(old)', ...dialog(['waiting']), ' Do you want to proceed?'];
  const out = shown(sb.hide(rows, true));
  assert.ok(out.includes(' │ waiting') && !out.includes(' │ old'));
});
run('rules, tables and quotes in a reply are left alone', () => {
  const rows = ['⏺ Done', RULE, ' A heading', ' some text', '  ' + RULE, '  Bash command', ' │ a quoted line', RULE, '', '❯ next'];
  assert.deepStrictEqual(Array.from(sb.hide(rows.slice(), false)), rows);
});
