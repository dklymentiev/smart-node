// Who wrote a message in a chat is the node's record, not the text.
//
// A colleague's answer came into the chat as "Answer from jess: ...", and the
// Studio read the name out of that line. The node now writes the colleague's
// words alone and records who answered; the chat history names it (author).
// The Studio shows that name. An old row's "Answer from" line is read by the
// node (desk_rows), so the Studio holds no pattern for it (code review pass 3).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const app = readFileSync(join(here, '..', 'public/next2/js/app.js'), 'utf8');
const authors = readFileSync(join(here, '..', 'public/next2/js/chat-authors.js'), 'utf8');

function authorOfHarness() {
  const at = authors.indexOf('  function authorOf(el) {');
  const end = authors.indexOf('\n  }\n', at) + 4;
  const body = authors.slice(at, end);
  return new Function('deskSlug', `${body}; return authorOf;`)(() => 'milo');
}

test('a message recorded as a colleague\'s is shown as that colleague\'s', () => {
  const authorOf = authorOfHarness();
  const el = { dataset: { authorFrom: 'jess' }, _raw: 'free on the 5th' };
  assert.equal(authorOf(el), 'jess');
  assert.equal(authorOf({ dataset: {}, _raw: 'hi' }), 'milo', 'unrecorded: the chat\'s agent');
});

test('the Studio reads no relay line: the node does', () => {
  const js = ['app.js', 'chat-authors.js', 'chat-shell.js', 'chat-shell-model.js', 'phone-chats.js']
    .map((f) => readFileSync(join(here, '..', 'public/next2/js', f), 'utf8')).join('\n');
  assert.doesNotMatch(js, /Answer from/);
});

test('the chat history\'s author is put on the bubble', () => {
  assert.match(app, /el\.dataset\.authorFrom = String\(m\.author\)/);
});


test('silence is the node\'s mark on the message, not the bubble\'s text', () => {
  assert.match(authors, /if \(el\.dataset\.silent\) \{/);
  assert.doesNotMatch(authors, /silent\(el\.textContent\)/);
  assert.match(app, /if \(el && m\.silent\) el\.dataset\.silent = '1'/);
  assert.match(app, /if \(outcome\.silent\) el\.dataset\.silent = '1'/);
  assert.match(app, /filter\(\(m\) => m\.role === 'assistant' && !m\.silent\)/, 'a chat row\'s last line is never a silence');
});

test('an @name in a message opens the agent\'s menu', () => {
  assert.match(authors, /function linkAts\(el\)/);
  assert.match(authors, /linkAts\(el\);/, 'every drawn message gets its @names linked');
  assert.match(authors, /closest\('\.sn-mention'\)/);
  assert.match(authors, /openAgentMenu\(m, m\.dataset\.at\)/);
});

test('a silent outcome is not drawn as "did not reply" (D2)', () => {
  const i = app.indexOf("if (outcome.kind === 'ok' && outcome.silent)");
  assert.ok(i > 0, 'renderOutcome takes a silence first');
  assert.ok(i < app.indexOf('if (!html.trim()) return drawFailure(el, NO_ANSWER)'));
});


test('D7: a quick answer takes its silence from the stored row', () => {
  const at = app.indexOf("return { kind: 'ok', content: (_s0 && _s0.content) || data.content, specialist: data.specialist");
  assert.ok(at > 0);
  assert.match(app.slice(at - 400, at), /replyFor\(_m0, turn\)/, 'the sync answer is matched to its stored row first');
});

test('D7: a colleague\'s Stop that fails does not stick, its last push is always cleared, and the 15 s check covers colleagues', () => {
  assert.match(authors, /if \(!r\.ok\) throw new Error/);
  assert.match(authors, /Could not stop /);
  const drop = authors.slice(authors.indexOf('function dropWait'), authors.indexOf('function dropWait') + 600);
  assert.ok(drop.indexOf('delete _lastPush[agent]') < drop.indexOf('if (!x) return'), 'cleared before the early return');
  assert.match(app, /window\.snColleaguesWorking && window\.snColleaguesWorking\(activeId\)/);
  assert.match(authors, /window\.snPollWaiting = \(\) => pollWaiting\(\)/);
});

test('the thread and the field are 980 px wide (owner, 2026-11-27)', () => {
  const css = readFileSync(join(here, '..', 'public/next2/css/app.css'), 'utf8');
  assert.match(css, /#thread \{ width: 100%; max-width: 980px;/);
  assert.match(css, /\.task \.composer \{ width: min\(980px, 90%\); \}/);
});

