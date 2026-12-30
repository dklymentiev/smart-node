// A failure is drawn from what the node says (failure.text, failure.action), calmly, and
// no page script words one itself.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const js = join(here, '..', 'public/next2/js');
const app = readFileSync(join(js, 'app.js'), 'utf8');
const cut = (from, to) => app.slice(app.indexOf(from), app.indexOf(to, app.indexOf(from)));

const page = new Function('calls', `
  const esc = (s) => String(s);
  const deliverChat = (id, text) => calls.push(['send', id, text]);
  const createDeskFor = (a) => calls.push(['new', a]);
  const openAgentPage = (a) => calls.push(['agent', a]);
  const activeId = 'd1', desks = [{ id: 'd1', agent: 'milo' }], deskAgent = (d) => d.agent;
  const location = {};
  ${cut('const NO_ANSWER =', 'async function fetchHistory(')
    .replace('window.snHumanFailure =', 'const snHumanFailure =')}
  ${cut('const FAILURE_ACTIONS =', '// Why, under a message')}
  return { drawFailure, storedOutcome, snHumanFailure };`);
function el() {
  const b = { listeners: [], addEventListener(_t, f) { this.listeners.push(f); } };
  return { button: b, innerHTML: '', querySelector() { return this.innerHTML.includes('<button') ? b : null; } };
}

test('a failure says the node\'s words and offers its action', () => {
  const calls = [], p = page(calls);
  const a = el();
  p.drawFailure(a, { code: 'failed', text: 'Could not answer. Your message is saved.', action: 'retry' }, 'two coffees');
  assert.match(a.innerHTML, /Could not answer\. Your message is saved\..*Try again/);
  assert.doesNotMatch(a.innerHTML, /err|danger/);
  a.button.listeners[0]();
  const b = el();
  p.drawFailure(b, { code: 'agent_stopped', text: 'This agent is stopped.', action: 'agent' });
  b.button.listeners[0]();
  const c = el();
  p.drawFailure(c, { code: 'too_long', text: 'This chat has grown too long.', action: 'new-chat' });
  c.button.listeners[0]();
  assert.deepEqual(calls, [['send', 'd1', 'two coffees'], ['agent', 'milo'], ['new', 'milo']]);
});

test('an older failure, with nothing to send again, has no button', () => {
  const a = el();
  page([]).drawFailure(a, { code: 'failed', text: 'Could not answer.', action: 'retry' });
  assert.doesNotMatch(a.innerHTML, /<button/);
});

test('a stored failure is a failure, not an answer with its text', () => {
  const p = page([]);
  assert.equal(p.storedOutcome({ content: 'x', failure: { code: 'failed' } }).kind, 'failed');
  assert.equal(p.storedOutcome({ content: 'Ten percent.' }).kind, 'ok');
  assert.equal(p.snHumanFailure('API Error: 529 overloaded'), 'Could not answer. Your message is saved.');
  assert.equal(p.snHumanFailure('The API Error page is fixed'), null);
});

test('no page script words a technical failure', () => {
  const told = /(ended with an error|spawn cap|agent slots are busy|encountered an error|Could not reach the agent|did not respond in time|No sign of life|lost when the node restarted|The agent did not reply)/;
  for (const f of readdirSync(js)) assert.doesNotMatch(readFileSync(join(js, f), 'utf8'), told, f);
});

test('a failure read from the history is on the screen, with its question to send again', () => {
  // bubble() draws nothing for empty html: a stored failure went that way and the chat
  // showed a question with nothing under it (seen on a stand, 2026-12-24)
  const guard = cut('function bubble(role, html, opts) {', '  const d = document.createElement');
  const drawn = [];
  const drawStored = new Function('drawn', `
    const thread = { querySelectorAll: () => [] }, window = {}, esc = (s) => String(s), userHtml = esc, stoppedNote = () => '';
    const make = () => { const el = { dataset: {} }; drawn.push(el); return el; };
    ${guard} return make(); }
    const drawFailure = (el, f, text) => { el.failure = f; el.again = text; };
    const debugLine = (el, why) => { el.debug = why; };
    const stampTime = () => {}, usedLine = () => {}, readLine = () => {};
    ${cut('function drawStored(m, opts) {', 'async function loadHistory(')}
    return drawStored;`)(drawn);
  drawStored({ role: 'assistant', content: 'Could not answer.', failure: { code: 'failed' }, debug: '6/6' }, { retryText: 'two coffees' });
  assert.equal(drawn.length, 1);
  assert.deepEqual([drawn[0].failure.code, drawn[0].again, drawn[0].debug], ['failed', 'two coffees', '6/6']);
});
