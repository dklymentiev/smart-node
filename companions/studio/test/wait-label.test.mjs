// The pending bubble of a colleague called into a chat says what holds it up:
// a wake that failed is worded, with the node's next try.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const authors = readFileSync(join(here, '..', 'public/next2/js/chat-authors.js'), 'utf8');
const src = authors.match(/const waitLabel = \(w\) => [\s\S]*?: 'working'\);/)[0];
const waitLabel = new Function('nameOf', 'readWhen', `${src}; return waitLabel;`)(
  (s) => ({ ivy: 'Ivy' }[s] || s), () => '21:46');

test('a failed wake is said, with the next try', () => {
  assert.equal(waitLabel({ agent: 'ivy', state: 'failing', retry_at: '2026-11-29T03:46:32Z' }),
    'Ivy could not start: the model provider is not answering. Next try at 21:46');
});

test('a wake the node gave up on has no next try', () => {
  assert.equal(waitLabel({ agent: 'ivy', state: 'failing', retry_at: null }),
    'Ivy could not start: the model provider is not answering');
});

test('the other states keep their words', () => {
  assert.equal(waitLabel({ agent: 'ivy', state: 'queued' }), 'Waiting for Ivy to start');
  assert.equal(waitLabel({ agent: 'ivy', state: 'busy' }), 'Busy with another task; this is next');
  assert.equal(waitLabel({ agent: 'ivy', state: 'working' }), 'working');
});
