// The live line of a reply says who is working and what on, and keeps changing
// (2026-11-25: Stop covered the T of "Thinking", the
// line did not say which agent, and it sat still for 52 s).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', 'public/next2/js/app.js'), 'utf8');
const css = readFileSync(join(here, '..', 'public/next2/css/app.css'), 'utf8');
function extract(name) {
  const found = src.match(new RegExp('^(async )?function ' + name + '\\(' + '[\\s\\S]*?^}', 'm'));
  assert.ok(found, name + ' missing');
  return found[0];
}

test('the line words writing and the latest reasoning', () => {
  const ind = extract('thinkingIndicator');
  assert.match(ind, /liveLabelWords\(label\)/);
});

test('the line names the agent', () => {
  const ind = extract('thinkingIndicator');
  assert.match(ind, /sn-think__who/);
  assert.match(ind, /setWho\(/);
});

function paintWith(turn) {
  const labels = [];
  const paint = new Function('labels', `
    const NO_SIGN_OF_LIFE_MS = 60000;
    function paintTurnStop() {}
    ${extract('liveLabelOf')}
    ${extract('liveLabelFor')}
    ${extract('paintTurn')}
    return paintTurn;
  `)(labels);
  turn.think = { setLabel: (l) => labels.push(l) };
  paint(turn);
  return labels[0];
}

test('a tool call names the line; between tools the model says what it is on', () => {
  assert.equal(paintWith({ state: 'running', action: 'Bash: ls' }), 'working: Bash: ls');
  assert.equal(paintWith({ state: 'running', phase: 'writing' }), 'writing');
  assert.equal(paintWith({ state: 'running', phase: 'thinking', thought: 'Checking the gin' }), 'thinking: Checking the gin');
  assert.equal(paintWith({ state: 'running', phase: 'thinking', thought: '' }), 'working');
  // reasoning kept hidden by the model: named by the step it follows
  assert.equal(paintWith({ state: 'running', phase: 'thinking', thought: '', after: 'mcp__warehouse__x' }),
    'thinking-after: mcp__warehouse__x');
  assert.match(extract('liveLabelWords'), /'Thinking over: ' \+ doingWords/);
  assert.equal(paintWith({ state: 'running', kind: 'compacting', phase: 'writing' }), 'compacting');
});

test('the live push carries the phase, the reasoning line and the agent', () => {
  const calls = [];
  const turn = { state: 'running', think: { setWho: (w) => calls.push('who:' + w) } };
  const env = new Function('calls', 'turn', `
    let activeId = 'd1';
    const deskTurns = () => [turn];
    const _peerTurn = new Set();
    const STEPS_KEPT = 40;
    function soon() {}
    function loadDeskWork() {}
    function refreshOpenChat() {}
    function updateSteerNotes() {}
    function renderLiveText() {}
    function renderSteps() {}
    function agentBySlug(s) { return s === 'milo' ? { title: 'Milo' } : null; }
    function paintTurn(t) { calls.push('paint:' + t.phase + ':' + (t.thought || '')); }
    const window = {};
    ${extract('agentName')}
    ${extract('liveOf')}
    ${extract('applyLivePush')}
    ${extract('onDeskLive')}
    return onDeskLive;
  `)(calls, turn);
  env('d1', { in_progress: true, agent: 'milo', phase: 'thinking', thought: 'Checking the gin' });
  assert.ok(calls.includes('who:Milo'));
  assert.ok(calls.includes('paint:thinking:Checking the gin'));
});

test('Stop takes its own place in the line and covers nothing', () => {
  const rule = css.match(/\.sn-think > \.turn-stop \{([^}]*)\}/);
  assert.ok(rule);
  assert.doesNotMatch(rule[1], /position:\s*absolute/);
});

const authors = readFileSync(join(here, '..', 'public/next2/js/chat-authors.js'), 'utf8');

test('the chat agent\'s pending reply is signed like a colleague\'s: avatar and name in its head', () => {
  const tb = extract('turnBubble');
  assert.match(tb, /turn\.el\.dataset\.author = slug/);
  assert.match(extract('onDeskLive'), /turn\.el\.dataset\.author = j\.agent/);
  // the name inside the line only where the reply has no head
  assert.match(css, /\.sn-who \+ \.sn-msg--agent \.sn-think__who \{ display: none; \}/);
});

test('a colleague\'s live line is worded by the same rule as the chat agent\'s', () => {
  const label = new Function(`${extract('liveLabelOf')}; return liveLabelOf;`)();
  assert.equal(label({ action: 'Bash: ls' }), 'working: Bash: ls');
  assert.equal(label({ phase: 'writing' }), 'writing');
  assert.equal(label({ phase: 'thinking', thought: 'x' }), 'thinking: x');
  assert.equal(label({ phase: 'thinking', after: 'mcp__w' }), 'thinking-after: mcp__w');
  assert.equal(label({}), 'working');
  assert.match(authors, /const lab = liveLabelFor\(liveOf\(j\)\);/);
});

test('a colleague\'s pushed line is kept until a newer push, not worn down by the poll', () => {
  // silent reasoning sends nothing for tens of seconds; the 4 s poll knows only
  // "working" and used to take the line back after 6 s
  assert.match(authors, /const pushed = !!x\.liveAt;/);
  assert.doesNotMatch(authors, /Date\.now\(\) - x\.liveAt < 6000/);
});

test('a colleague\'s last pushed line survives its bubble being drawn again', () => {
  assert.match(authors, /_lastPush\[agent\] = \{ desk: activeId, lab \}/);
  assert.match(authors, /const last = _lastPush\[w\.agent\];/);
});

test('the chat stays watched while a colleague works in it', () => {
  // the watch closed with the chat agent's turn, so a colleague working after it
  // pushed nothing to the page and its line stayed a bare "Thinking"
  assert.match(extract('syncDeskLive'), /window\.snColleaguesWorking && window\.snColleaguesWorking\(id\)/);
  assert.match(authors, /window\.snColleaguesWorking = \(id\) =>/);
  assert.match(authors, /if \(typeof syncDeskLive === 'function'\) syncDeskLive\(\);/);
});

test('a colleague\'s last line is forgotten when its work in the chat is over', () => {
  // called again later, the bubble opened with the old line
  const drop = authors.match(/function dropWait\(agent\) \{[\s\S]*?\n  \}/);
  assert.ok(drop, 'dropWait missing');
  assert.match(drop[0], /delete _lastPush\[agent\]/);
});

test('only the newest read of who the chat waits on counts', () => {
  // an older answer landing last brought back a closed bubble
  assert.match(authors, /const gen = \+\+_waitGen;/);
  assert.match(authors, /gen !== _waitGen\) return;/);
});


// Code review, 2026-11-27: the chat agent's pending reply and a colleague's were
// two copies of one thing, and had drifted: a colleague compacting its context
// read "Thinking", its steps were cut at a literal 40, and the Stop button was
// built twice. One push, one label rule, one button, for both.
function shared() {
  return new Function(`
    const STEPS_KEPT = 3;
    const drawn = [];
    function renderLiveText(t) { drawn.push('text:' + t.liveText); }
    function renderSteps(t) { drawn.push('steps:' + t.steps.length); }
    ${extract('liveLabelOf')}
    ${extract('liveLabelFor')}
    ${extract('liveOf')}
    ${extract('applyLivePush')}
    return { applyLivePush, liveLabelFor, liveOf, drawn };
  `)();
}

test('one push drives a working reply, the chat agent\'s or a colleague\'s', () => {
  const { applyLivePush, liveLabelFor, drawn } = shared();
  const t = { steps: [], liveText: '' };
  assert.equal(applyLivePush(t, { text: 'We have', steps: [1, 2, 3, 4, 5], phase: 'writing' }), true);
  assert.deepEqual(drawn, ['text:We have', 'steps:3']);
  assert.equal(liveLabelFor(t), 'writing');
  assert.equal(applyLivePush(t, { text: 'We have', phase: 'writing' }), false, 'nothing new, no repaint');
  applyLivePush(t, { kind: 'compacting', phase: 'writing' });
  assert.equal(liveLabelFor(t), 'compacting');
  applyLivePush(t, { action: 'Bash', detail: 'ls' });
  assert.equal(liveLabelFor(t), 'working: Bash: ls');
});

test('both replies use the one push, label and Stop button', () => {
  assert.match(extract('onDeskLive'), /applyLivePush\(turn, j\)/);
  assert.match(authors, /applyLivePush\(x\.live, j\)/);
  assert.match(extract('paintTurn'), /liveLabelFor\(turn\)/);
  assert.match(extract('paintTurnStop'), /stopButton\(/);
  assert.match(authors, /stopButton\('Stop ' \+ nameOf\(agent\)/);
  assert.doesNotMatch(authors, /slice\(-40\)/);
  assert.doesNotMatch(authors, /turn-stop__sq/);
});

test('an agent is named by one rule', () => {
  const name = new Function('agentBySlug', `${extract('agentName')}; return agentName;`)(
    (s) => (s === 'milo' ? { title: 'Milo' } : null));
  assert.equal(name('milo'), 'Milo');
  assert.equal(name('otto'), 'otto');
  assert.equal(name(''), '');
  assert.doesNotMatch(extract('turnBubble'), /turn\.agent \|\|/);
});


// Code review pass 3 (2026-11-27): a label's prefix was cut off by its counted
// length (slice(10), slice(16), ...); one split now, for every state.
test('a label is worded by its state and what it is on', () => {
  const words = new Function(`
    function doingWords(s) { return 'doing ' + s; }
    const meIdentity = { debug: false };
    ${src.match(/^const LIVE_STATE_WORDS = [\s\S]*?\};$/m)[0]}
    ${src.match(/^const LONGER = .*$/m)[0]}
    ${src.match(/^const LONGER_WHY = [\s\S]*?\};$/m)[0]}
    ${extract('liveLabelWords')}
    return Object.assign(liveLabelWords, { debug: (on) => { meIdentity.debug = on; } });`)();
  assert.equal(words('working'), 'Thinking');
  assert.equal(words('writing'), 'Writing the answer');
  assert.equal(words('compacting'), 'Compacting context');
  assert.equal(words('thinking: the 5th: free?'), 'Thinking: the 5th: free?');
  assert.equal(words('thinking-after: Warehouse'), 'Thinking over: doing Warehouse');
  // whatever holds the answer up reads the same; which one it is, only in debug mode
  for (const s of ['waiting', 'reconnecting', 'node-unavailable']) {
    assert.equal(words(s), 'Taking a little longer than usual');
  }
  words.debug(true);
  assert.match(words('waiting'), /free process/);
  assert.match(words('node-unavailable'), /node is not answering/);
  words.debug(false);
  assert.equal(words('working: Bash: ls'), 'doing Bash: ls');
  assert.equal(words('something new'), 'something new');
  assert.doesNotMatch(extract('liveLabelWords'), /slice\(\d+\)/);
});

test('a chat row names a colleague by the record, not by a relay line', () => {
  const { deskLastLine } = new Function(`
    const deskAgent = (d) => d.agent;
    function agentBySlug(s) { return { nora: { title: 'Nora' }, milo: { title: 'Milo' } }[s] || null; }
    function snHumanFailure() { return null; }
    ${extract('agentName')}
    ${extract('deskLast')}
    ${extract('deskLastLine')}
    return { deskLastLine, deskLast };`)();
  const d = { agent: 'milo' };
  const last = (text, by) => ({ lastMsg: text, lastBy: by });
  assert.equal(deskLastLine(d, last('free on the 5th', 'nora')), 'Nora: free on the 5th');
  assert.equal(deskLastLine(d, last('done', 'milo')), 'done', 'the chat\'s own agent');
  assert.equal(deskLastLine(d, last('ok', 'system')), 'ok');
  assert.equal(deskLastLine(d, last('', 'nora')), '');
});

test('who waits is asked on events, with no timer after a send', () => {
  const authors = readFileSync(join(here, '..', 'public/next2/js/chat-authors.js'), 'utf8');
  assert.doesNotMatch(authors, /setTimeout\(pollWaiting/);
  assert.doesNotMatch(authors, /function waitFor/);
  const server = readFileSync(join(here, '..', 'src/server.js'), 'utf8');
  assert.doesNotMatch(server, /app\.get\('\/api\/desks\/:id\/live'/, 'one live path: the page socket');
});
