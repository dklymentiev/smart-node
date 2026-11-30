// A chat's "Thinking" ends when the node says the chat is free (planner task 587).
//
// 2026-11-25: the page drew a "Thinking" turn for a chat the gateway reported
// busy (a context handoff on the agent's session, which brin does not wrap in
// turn events). The node later pushed in_progress:false on the chat's live
// stream; the page dropped it, re-read the chat's state only on agent.* events,
// and none came, so "Milo Thinking 798s" sat over an idle agent until a reload.
// These tests hold the page to one rule: the node's state, read again whenever
// it may have changed and while anything is shown working, ends what it shows.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', 'public/next2/js/app.js'), 'utf8');
const server = readFileSync(join(here, '..', 'src/server.js'), 'utf8');
function extract(name, from = src) {
  const found = from.match(new RegExp(`^(async )?function\\*? ?${name}\\([\\s\\S]*?^}`, 'm'));
  assert.ok(found, `${name} missing`);
  return found[0];
}

// onDeskLive with what it reads, stubbed
function liveHarness({ turns = [] } = {}) {
  const calls = [];
  const env = new Function('calls', 'turns', `
    let activeId = 'd1';
    const _turns = { d1: turns };
    const deskTurns = (id) => _turns[id] || [];
    const _peerTurn = new Set();
    const STEPS_KEPT = 40;
    function soon(key, fn) { calls.push(key); }
    function loadDeskWork() {}
    function refreshOpenChat() {}
    function updateSteerNotes() {}
    function renderLiveText() {}
    function renderSteps() {}
    function paintTurn(t) { calls.push('paint:' + (t.kind || '')); }
    const window = {};
    function agentName(s) { return s; }
    ${extract('liveOf')}
    ${extract('applyLivePush')}
    ${extract('onDeskLive')}
    return { onDeskLive };
  `)(calls, turns);
  return { calls, ...env };
}

test('the end pushed on the live stream makes the page read the chat state again', () => {
  const h = liveHarness();
  h.onDeskLive('d1', { in_progress: false });
  assert.ok(h.calls.includes('work'), 'in_progress:false must re-read in-progress');
});

test('the end pushed on the live stream reaches a turn the page did not start', () => {
  const detached = { state: 'running', detached: true };
  const h = liveHarness({ turns: [detached] });
  h.onDeskLive('d1', { in_progress: false });
  assert.ok(h.calls.includes('work'));
});

test('a maintenance send is shown as what it is', () => {
  const turn = { state: 'running' };
  const h = liveHarness({ turns: [turn] });
  h.onDeskLive('d1', { in_progress: true, kind: 'compacting' });
  assert.equal(turn.kind, 'compacting');
  assert.ok(h.calls.includes('paint:compacting'));
});

test('paintTurn and the indicator word a compacting send', () => {
  const labels = [];
  const paint = new Function('labels', `
    const NO_SIGN_OF_LIFE_MS = 60000;
    function paintTurnStop() {}
    ${extract('liveLabelOf')}
    ${extract('liveLabelFor')}
    ${extract('paintTurn')}
    return paintTurn;
  `)(labels);
  paint({ state: 'running', kind: 'compacting', think: { setLabel: (l) => labels.push(l) } });
  assert.deepEqual(labels, ['compacting']);
  assert.match(src, /compacting: 'Compacting context'/);
});

test('the chat state is read again on every event that may change it', () => {
  const wants = new Function(`${extract('busTouchesWork')}; return busTouchesWork;`)();
  assert.equal(wants('agent.turn_completed'), true);
  assert.equal(wants('desk.work_changed'), true);       // the gateway's own flips
  assert.equal(wants('message.delivered'), false);
  assert.match(src, /if \(busTouchesWork\(t\)\)/);
});

test('while anything is shown working the page checks it against the node', () => {
  const run = (hidden, turns) => {
    let n = 0;
    new Function('document', 'anyTurns', 'loadDeskWork', 'window', 'activeId',
      `${extract('reconcileWork')}; reconcileWork();`)(
      { hidden }, () => turns, () => { n++; }, {}, null);
    return n;
  };
  assert.equal(run(false, true), 1);
  assert.equal(run(false, false), 0, 'nothing shown working: no request');
  assert.equal(run(true, true), 0, 'a hidden page does not ask');
  assert.match(src, /setInterval\(reconcileWork, RECONCILE_MS\)/);
});

test('waiting for an answer reads the node state, not the copy from the last event', async () => {
  let reads = 0;
  const env = new Function('hooks', `
    let _deskWork = { d1: { in_progress: true } };   // stale: the turn ended without an event
    let _deskWorkKnown = true;
    async function loadDeskWork() { hooks.read(); _deskWork = {}; }
    // the old wait looped for as long as the stale copy said "busy": stop the
    // test after many rounds instead of hanging it
    let rounds = 0;
    function nextChatWord() {
      if (++rounds > 50) return Promise.reject(new Error('waited forever on a stale state'));
      return Promise.resolve();
    }
    async function fetchHistory() { return []; }
    function replyFor() { return null; }
    function paintTurn() {}
    let now = 0;
    const Date = { now: () => (now += 31000) };
    ${extract('awaitReply')}
    return { awaitReply };
  `)({ read: () => { reads++; } });
  const got = await env.awaitReply('d1', {});
  assert.equal(got, null, 'a chat the node reports free is given up on, not waited on forever');
  assert.ok(reads >= 1);
});

test('a chat request that never answers is let go after the sync window', async () => {
  let aborted = false;
  const fetch = (_url, opts) => new Promise((_res, rej) => {
    opts.signal.addEventListener('abort', () => { aborted = true; rej(new Error('aborted')); });
  });
  const postChat = new Function('fetch', 'encodeURIComponent', `
    const CHAT_REQUEST_MS = 20;
    ${extract('postChat')}
    return postChat;
  `)(fetch, encodeURIComponent);
  await assert.rejects(postChat('d1', 'hi', null, { clientTurnId: 'x' }));
  assert.equal(aborted, true);
  // task 590: a send asks only for the turn to be accepted, so the bound is
  // short (chat-send-accepted.test.mjs); it must still be a real bound
  const ms = Number((src.match(/const CHAT_REQUEST_MS = (\d+)/) || [])[1]);
  assert.ok(ms > 0 && ms <= 120000);
});

test('a bus that goes quiet ends the page socket instead of looking healthy', async () => {
  const chunks = [];
  const sseData = new Function('Buffer', `${extract('sseData', server)}; return sseData;`)(Buffer);
  async function* body() { yield Buffer.from(': ping\n\n'); yield Buffer.from('data: {"a":1}\n\n'); }
  const got = [];
  for await (const d of sseData(body(), () => chunks.push(1))) got.push(d);
  assert.deepEqual(got, ['{"a":1}']);
  assert.equal(chunks.length, 2, 'the ping comment counts as a sign of life');
  assert.match(server, /BUS_SILENT_MS/);
  assert.match(server, /Date\.now\(\) - busHeardAt > BUS_SILENT_MS\) bus\.abort\(\)/);
});
