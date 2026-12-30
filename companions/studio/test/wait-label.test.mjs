// The pending bubble of a colleague called into a chat: a wake that failed reads as a
// calm wait; why, and the node's next try, are said in debug mode only.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const authors = readFileSync(join(here, '..', 'public/next2/js/chat-authors.js'), 'utf8');
const src = authors.match(/const waitLabel = \(w\) => [\s\S]*?: 'working'\);/)[0];
const label = (debug) => new Function('nameOf', 'readWhen', 'LONGER', 'meIdentity', `${src}; return waitLabel;`)(
  (s) => ({ ivy: 'Ivy' }[s] || s), () => '21:46', 'A little longer than usual', { debug });
const waitLabel = label(false);

test('a failed wake is a calm wait', () => {
  assert.equal(waitLabel({ agent: 'ivy', state: 'failing', reason: 'wake 503', retry_at: '2026-11-29T03:46:32Z' }),
    'A little longer than usual');
});

test('debug mode says why, and the next try when there is one', () => {
  assert.equal(label(true)({ agent: 'ivy', state: 'failing', reason: 'wake 503', retry_at: '2026-11-29T03:46:32Z' }),
    'A little longer than usual (Ivy could not start: wake 503, next try at 21:46)');
  assert.equal(label(true)({ agent: 'ivy', state: 'failing', reason: 'wake 503', retry_at: null }),
    'A little longer than usual (Ivy could not start: wake 503)');
});

test('the other states keep their words', () => {
  assert.equal(waitLabel({ agent: 'ivy', state: 'queued' }), 'Waiting for Ivy to start');
  assert.equal(waitLabel({ agent: 'ivy', state: 'busy' }), 'Busy with another task; this is next');
  assert.equal(waitLabel({ agent: 'ivy', state: 'working' }), 'working');
});
