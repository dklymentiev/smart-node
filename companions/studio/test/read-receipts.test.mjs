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

function words(readBy, titles = {}) {
  const made = [];
  const el = { appendChild: (d) => made.push(d) };
  const fn = new Function('document', 'agentBySlug', `${extract('agentName')}; ${extract('readLine')}; return readLine;`)(
    { createElement: () => ({ set textContent(v) { this._t = v; }, get textContent() { return this._t; } }) },
    (s) => (titles[s] ? { title: titles[s] } : null));
  fn(el, readBy);
  return made.map((d) => [d.className, d.textContent]);
}

test('nobody given it yet: sent', () => {
  assert.deepEqual(words([]), [['sn-read', 'Sent']]);
});

test('read by the agents that were given it, by their names', () => {
  assert.deepEqual(words(['jess', 'milo'], { milo: 'Milo', jess: 'Jess' }), [['sn-read sn-read--seen', 'Read by Jess, Milo']]);
  assert.deepEqual(words(['theo']), [['sn-read sn-read--seen', 'Read by theo']]);
});

test('every person message from the history gets its line, and it is styled', () => {
  assert.match(app, /if \(el && isUser && Array\.isArray\(m\.read_by\)\) readLine\(el, m\.read_by\);/);
  assert.match(css, /\.sn-read \{/);
});
