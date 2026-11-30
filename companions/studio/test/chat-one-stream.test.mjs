// The chat is read from the bus alone:
// a row's message_id is its id on sn_core.messages, no longer its id in the
// gateway transcript. What the page matches against those ids must use the same
// ids, or a control silently stops finding its row.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', 'public/next2/js/app.js'), 'utf8');
function extract(name) {
  const found = src.match(new RegExp(`^(async )?function ${name}\\([\\s\\S]*?^}`, 'm'));
  assert.ok(found, `${name} missing`);
  return found[0];
}

test('"Cancel queued" finds its row by the id the chat rows carry', () => {
  const rows = [];
  const made = [];
  const row = (id) => ({
    dataset: { messageId: String(id) },
    querySelector: () => null,
    appendChild: (b) => made.push([id, b.textContent]),
  });
  rows.push(row(77), row(9));
  const paint = new Function('rows', 'made', `
    const activeId = 'd1';
    const _deskWork = { d1: { queued_turns: [{ client_turn_id: 'c1', message_id: 9, bus_message_id: 77 }] } };
    const deskTurns = () => [];
    const thread = { querySelectorAll: () => rows };
    const document = { createElement: () => ({ addEventListener() {}, set textContent(v) { this._t = v; }, get textContent() { return this._t; } }) };
    function cancelQueuedHistoryMessage() {}
    ${extract('paintQueuedHistoryControls')}
    return paintQueuedHistoryControls;
  `)(rows, made);
  paint('d1');
  assert.deepEqual(made.map((m) => m[0]), [77], 'the bus id row gets the button, the transcript id does not');
});
