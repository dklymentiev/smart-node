// Sent and read under the person's message, as in a messenger (planner task
// 590, last step). The node says who was given the message (history read_by);
// the page words it and guesses nothing.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const app = readFileSync(join(here, '..', 'public/next2/js/app.js'), 'utf8');
const css = readFileSync(join(here, '..', 'public/next2/css/app.css'), 'utf8');
function extract(name) {
  const found = app.match(new RegExp(`^function ${name}\\([\\s\\S]*?^}`, 'm'));
  assert.ok(found, `${name} missing`);
  return found[0];
}

const TICKS = app.match(/^const _TICK = [\s\S]*?^const _TICKS = .*$/m)[0];
const HELPERS = `${TICKS}; ${extract('msgDate')}; ${extract('readWhen')}; ${extract('agentName')}; ${extract('readLine')}`;

function fakeButton() {
  return { attrs: {}, handlers: {}, setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(k, f) { this.handlers[k] = f; } };
}

function line(readBy, readAt, titles = {}) {
  const made = [];
  const popped = [];
  const el = { appendChild: (d) => made.push(d) };
  const fn = new Function('document', 'agentBySlug', 'showPop', 'esc', `${HELPERS}; return readLine;`)(
    { createElement: fakeButton },
    (s) => (titles[s] ? { title: titles[s] } : null),
    (anchor, html) => popped.push(html),
    (s) => String(s));
  fn(el, readBy, readAt);
  const d = made[0];
  return { d, popped, open: () => d.handlers.click && d.handlers.click({ stopPropagation() {} }) };
}

// a time of today, so it is drawn as hh:mm whatever the day of the run
function today(h, m) {
  const d = new Date(); d.setHours(h, m, 0, 0);
  return d.toISOString();
}

test('nobody given it yet: one tick, sent, nothing to open', () => {
  const { d, open } = line([]);
  assert.equal(d.className, 'sn-read');
  assert.equal((d.innerHTML.match(/<path/g) || []).length, 1);
  assert.equal(d.title, 'Sent');
  assert.equal(d.attrs['aria-label'], 'Sent');
  assert.equal(open(), undefined);
});

test('read: two ticks, who and when in the tooltip', () => {
  const { d } = line(['jess', 'milo'], { jess: today(12, 13), milo: today(12, 14) }, { milo: 'Milo', jess: 'Jess' });
  assert.equal(d.className, 'sn-read sn-read--seen');
  assert.equal((d.innerHTML.match(/<path/g) || []).length, 2);
  assert.equal(d.title, 'Read by Jess 12:13, Milo 12:14');
  assert.equal(line(['theo']).d.title, 'Read by theo');   // an older node: names only
});

test('a click on the ticks lists who read it and when', () => {
  const { popped, open } = line(['jess', 'milo'], { jess: today(9, 5), milo: today(9, 7) }, { milo: 'Milo', jess: 'Jess' });
  open();
  assert.equal(popped.length, 1);
  assert.match(popped[0], /read by/);
  assert.match(popped[0], /Jess<\/span><span class="pop__it__at">09:05/);
  assert.match(popped[0], /Milo<\/span><span class="pop__it__at">09:07/);
});

test('a read on another day carries its date', () => {
  const { d } = line(['milo'], { milo: '2020-01-02T10:00:00Z' });
  assert.match(d.title, /^Read by milo \S+ \S+ \d\d:\d\d$/);
});

test('every person message from the history gets its ticks, and they are styled', () => {
  assert.match(app, /if \(el && isUser && Array\.isArray\(m\.read_by\)\) readLine\(el, m\.read_by, m\.read_at\);/);
  assert.match(css, /\.sn-read \{/);
  assert.match(css, /\.sn-read svg \{/);
});

function bubbleEl(messageId) {
  const el = { dataset: messageId ? { messageId } : {}, isConnected: true, lines: [],
    appendChild(d) { d.remove = () => { el.lines = el.lines.filter((x) => x !== d); }; el.lines.push(d); },
    querySelector() { return el.lines[0] || null; } };
  return el;
}

async function refresh(children, turns, messages) {
  const found = app.match(/^async function refreshReadLines\([\s\S]*?^}/m);
  assert.ok(found, 'refreshReadLines missing');
  const run = new Function('document', 'agentBySlug', 'thread', 'deskTurns', 'fetch', 'activeId', '_threadFor', 'showPop', 'esc',
    `${HELPERS}; ${found[0]}; return refreshReadLines();`);
  await run({ createElement: fakeButton }, () => null, { children }, () => turns,
    async () => ({ ok: true, json: async () => ({ messages }) }), 'd1', 'd1', () => {}, String);
}

test('every bubble is found by an id: the node id, or the turn id of one just sent', async () => {
  const stored = bubbleEl('7'); stored.appendChild({ title: 'Sent' });
  const own = bubbleEl(null);      // sent from this page: no id of the node's yet
  const twin = bubbleEl(null);     // the same words sent again: never taken for the other
  const direct = bubbleEl('12');   // sent to colleagues only: its row id came back with the send
  const early = bubbleEl(null);    // sent to colleagues only, read before the send answered
  early.dataset.clientTurnId = 'c-3';
  await refresh([stored, own, twin, direct, early],
    [{ userEl: own, text: 'hi', clientTurnId: 'c-1' }, { userEl: twin, text: 'hi', clientTurnId: 'c-2' }], [
      { role: 'user', message_id: 7, content: 'old', read_by: ['milo'] },
      { role: 'user', message_id: 8, content: 'hi', client_turn_id: 'c-1', read_by: ['milo'] },
      { role: 'user', message_id: 9, content: 'hi', client_turn_id: 'c-2', read_by: [] },
      { role: 'user', message_id: 12, kind: 'direct', content: 'x', read_by: ['jess', 'theo'] },
      { role: 'user', message_id: 13, kind: 'direct', content: 'y', client_turn_id: 'c-3', read_by: ['jess'] }]);
  assert.deepEqual(stored.lines.map((d) => d.title), ['Read by milo']);
  assert.deepEqual(own.lines.map((d) => d.title), ['Read by milo']);
  assert.equal(own.dataset.messageId, '8');
  assert.deepEqual(twin.lines.map((d) => d.title), ['Sent']);
  assert.equal(twin.dataset.messageId, '9');
  assert.deepEqual(direct.lines.map((d) => d.title), ['Read by jess, theo']);
  assert.deepEqual(early.lines.map((d) => d.title), ['Read by jess']);
  assert.equal(early.dataset.messageId, '13');
});

test('nothing is matched by its text', () => {
  assert.doesNotMatch(app, /_directText/);
  assert.doesNotMatch(app.match(/^async function refreshReadLines\([\s\S]*?^}/m)[0], /\.text === m\.content/);
});

test('a message sent from the page has its one tick at once, and loses it if the node was never reached', () => {
  assert.match(app, /turn\.userEl = bubble\('user', userHtml\(text, deskId\), \{ arrive: true \}\);[\s\S]{0,300}?if \(turn\.userEl\) readLine\(turn\.userEl, \[\]\);/);
  assert.match(app, /turn\.userEl = bubble\('user', userHtml\(turn\.text, id\)\);\s*if \(turn\.userEl\) readLine\(turn\.userEl, \[\]\);/);
  assert.match(app, /if \(!outcome && turn\.userEl\) \{ const tick = turn\.userEl\.querySelector\('\.sn-read'\); if \(tick\) tick\.remove\(\); \}/);
});

// a bubble that knows its tick line by its class, beside other lines
function bubbleWithLines() {
  const el = { dataset: {}, lines: [],
    appendChild(d) { d.remove = () => { el.lines = el.lines.filter((x) => x !== d); }; d.parentElement = el; el.lines.push(d); },
    querySelector(sel) { return el.lines.find((d) => sel === '.sn-read' && /\bsn-read\b/.test(d.className || '')) || null; } };
  return el;
}

test('a message passed into a running turn: one tick, two when passed, words only when it did not get there', () => {
  const steer = new Function('document', 'agentBySlug', 'showPop', 'esc',
    `${HELPERS}; ${extract('steerShown')}; return steerShown;`)({ createElement: fakeButton }, () => ({ title: 'Flint' }), () => {}, String);
  const ticks = (el) => el.lines.filter((d) => /\bsn-read\b/.test(d.className || '')).map((d) => d.title);
  const el = bubbleWithLines();
  const note = { className: 'sn-steer-status', textContent: '', _agent: 'agent-flint' };
  el.appendChild(note);
  steer(note, 'submitted');
  assert.deepEqual(ticks(el), ['Sent']);
  assert.equal(note.textContent, '');
  steer(note, 'delivered');
  assert.deepEqual(ticks(el), ['Read by Flint']);
  steer(note, 'too_late');
  assert.deepEqual(ticks(el), []);
  assert.equal(note.textContent, 'Too late for this turn; send again');
});

test('the direct send draws one tick at once, keeps the id the node gives it, and takes the tick off when the send failed', () => {
  const authors = readFileSync(join(here, '..', 'public/next2/js/chat-authors.js'), 'utf8');
  assert.match(authors, /el\.dataset\.clientTurnId = turnId;\s*readLine\(el, \[\]\);/);
  assert.match(authors, /client_turn_id: turnId/);
  assert.match(authors, /if \(el && sent\.message_id != null\) el\.dataset\.messageId = String\(sent\.message_id\);/);
  assert.match(authors, /the text is back in the box';\s*const tick = el && el\.querySelector\('\.sn-read'\);\s*if \(tick\) tick\.remove\(\);/);
  assert.doesNotMatch(authors, /_directText/);
});

test('the live stream words the lines again when an agent was given a message', () => {
  assert.match(app, /\(t === 'chat\.message_read' \|\| t === 'chat\.message_unread'\) && ev\.desk === activeId\) soon\('read', refreshReadLines\)/);
});
