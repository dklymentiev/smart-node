// Sending a chat message is a short request; the answer comes when it is ready.
//
// The Studio held the request for the agent's whole turn, up to the gateway's
// 285 s sync window, then got "still working" and waited for the answer by
// another path anyway. Every messenger works the other way: the server takes
// the message, says so at once, and the answer arrives on the live connection
// whenever it is ready. The node already does the second half (the stored
// answer, read on the chat's live events); the send now asks for the turn to
// be accepted, not finished, so no time limit stands between a person and an
// answer.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const server = readFileSync(join(here, '..', 'src/server.js'), 'utf8');
const page = readFileSync(join(here, '..', 'public/next2/js/app.js'), 'utf8');

function chatRoute() {
  const at = server.indexOf("app.post('/api/desks/:id/chat'");
  assert.ok(at >= 0, 'chat route missing');
  return server.slice(at, server.indexOf('\napp.', at + 10));
}

test('the chat route asks brin to accept the turn, not to finish it', () => {
  const route = chatRoute();
  const call = route.slice(route.indexOf('/api/message'));
  assert.match(call.slice(0, 900), /wait_seconds: CHAT_ACCEPT_S/);
  const s = Number((server.match(/const CHAT_ACCEPT_S = (\d+(?:\.\d+)?)/) || [])[1]);
  assert.ok(s > 0 && s <= 2, 'accepting a message takes seconds, not a turn');
});

test('the page lets a send go quickly when nothing answers', () => {
  const ms = Number((page.match(/const CHAT_REQUEST_MS = (\d+)/) || [])[1]);
  assert.ok(ms >= 15000, 'room for a slow accept');
  assert.ok(ms <= 120000, 'a send is not a turn: no five-minute hold');
});

test('an accepted turn is waited for on the chat, never sent again', () => {
  // runTurn: a "working" answer goes to awaitReply, which reads the stored
  // answer on the chat's events; it never posts the message a second time.
  const at = page.indexOf('async function runTurn(');
  const body = page.slice(at, page.indexOf('\n}\n', at));
  assert.match(body, /const got = await awaitReply\(deskId, turn\)/);
  assert.equal((body.match(/postChat\(/g) || []).length, 1, 'one send per turn');
  assert.match(body, /!\(data && data\.working\)/, 'an accepted turn is not "reconnecting"');
});
