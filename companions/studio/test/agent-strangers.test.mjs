// The switch must be on the page people open. It was first put on the old agent
// page, which nothing shows any more, so nobody could turn it (2026-12-23).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const src = (f) => readFileSync(new URL(`../public/next2/js/${f}`, import.meta.url), 'utf8');

test('the Channels tab has the switch and saves it', () => {
  const page = src('agent-page.js');
  const tab = page.slice(page.indexOf('function channels()'), page.indexOf('function addChannel()'));
  assert.match(tab, /\+ strangers\(\)/);
  assert.match(page, /role="switch"[^`]*data-strangers/);
  assert.match(page, /matches\('\[data-strangers\]'\)[^\n]*method: 'PUT'[^\n]*accepts_strangers: el\.checked/);
  assert.doesNotMatch(src('app.js'), /accepts_strangers/);
});
