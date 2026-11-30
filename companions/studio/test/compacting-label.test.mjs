// An agent compacting its context says so wherever it is shown working
// (planner task 590 item 12; the chat says it since task 587).
//
// The gateway names a maintenance send (kind "compacting") in the agent's
// console. The chat drew "Compacting context"; the agent page and the chat
// shell's agent card still said "Thinking", so a minute of handoff looked like
// a minute of thinking about the person's message.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const read = (f) => readFileSync(join(here, '..', 'public/next2/js', f), 'utf8');

for (const [file, sites] of [['agent-page.js', 2], ['chat-shell.js', 1]]) {
  test(`${file} words a compacting turn as what it is`, () => {
    const lines = read(file).split('\n').filter((l) => /const doing = /.test(l));
    assert.equal(lines.length, sites);
    for (const l of lines) {
      assert.match(l, /turn\.kind === 'compacting' \? 'Compacting context'/);
      assert.ok(l.indexOf("'Compacting context'") < l.indexOf("'Thinking'"));
    }
  });
}

test('the label is chosen before an action or a step', () => {
  // a handoff names no action; a stale step from the turn before must not win
  const l = read('agent-page.js').split('\n').find((x) => /const doing = /.test(x));
  const doing = new Function('turn', 'step', 'doingWords', 'plainStep',
    `${l.trim()} return doing;`);
  assert.equal(doing({ kind: 'compacting' }, { text: 'Read a file' }, (x) => x, (x) => x), 'Compacting context');
  assert.equal(doing({ kind: 'turn' }, null, (x) => x, (x) => x), 'Thinking');
});
