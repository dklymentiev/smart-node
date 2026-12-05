// A question card written during a new chat's first turn reaches the open page
// without a reload (2026-12-01: the first card of a chat opened 17 s
// earlier showed only after a reload; the second one, in the same chat, came live).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', 'public/next2/js/app.js'), 'utf8');
const found = src.match(/^async function refreshOpenChat\([\s\S]*?^}/m);
assert.ok(found, 'refreshOpenChat missing');

const CARD = { created_at: '2026-12-01T18:54:44Z', role: 'system', content: '```sn-object\n{"type": "approval", "id": "r1"}\n```' };
const ASKED = { created_at: '2026-12-01T18:54:27Z', role: 'user', content: 'ask me' };

async function refresh({ mark, busy, rows }) {
  const seen = { urls: [], drawn: [], loads: 0 };
  const fn = new Function('seen', 'rows', 'mark', 'busy', `
    const activeId = 'd1';
    let _threadFor = 'd1';
    const _histLast = mark == null ? {} : { d1: mark };
    const _busDrawn = {};
    const _histLen = {};
    const _deskMeta = {};
    const thread = { insertBefore() {} };
    const _histKey = (m) => String(m.created_at) + '|' + String(m.content || '').slice(0, 80);
    const hasTurns = () => busy;
    const firstPendingEl = () => null;
    const loadHistory = () => { seen.loads++; };
    const drawStored = (m) => { seen.drawn.push(m); return {}; };
    const paintChatControls = () => {};
    const renderTabs = () => {};
    const deskLast = () => ({});
    const $ = () => null;
    const window = {};
    const fetch = async (url) => { seen.urls.push(url); return { ok: true, json: async () => ({ messages: rows }) }; };
    ${found[0]}
    return refreshOpenChat;
  `)(seen, rows, mark, busy);
  await fn();
  return seen;
}

test('a new chat with no stored message: the card of its first turn is drawn as it arrives', async () => {
  const seen = await refresh({ mark: null, busy: true, rows: [ASKED, CARD] });
  assert.deepEqual(seen.urls, ['/api/desks/d1/history']);   // from the start: there is no mark yet
  assert.deepEqual(seen.drawn, [CARD]);                     // the person's own message is the turn's
});

test('a chat with a mark still reads only what came after it', async () => {
  const seen = await refresh({ mark: '2026-12-01T18:54:27Z', busy: true, rows: [CARD] });
  assert.equal(seen.urls.length, 1);
  assert.match(seen.urls[0], /\/history\?after=2026-12-01T18%3A54%3A27Z$/);
  assert.deepEqual(seen.drawn, [CARD]);
});

test('no mark and no turn: the chat is drawn again from its history, as before', async () => {
  const seen = await refresh({ mark: null, busy: false, rows: [ASKED, CARD] });
  assert.equal(seen.loads, 1);
  assert.deepEqual(seen.urls, []);
});
