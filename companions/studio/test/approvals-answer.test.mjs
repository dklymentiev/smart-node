// Task 6190: the person answers an agent's question in the Studio.
// What the Studio itself must hold to: the sign-in facts reach core-api only
// as Authum set them, the answer goes to one route, a task decision is sent by
// one function, and an important answer is re-confirmed through Authum on this
// host. The rule itself (who may answer, what an important one needs) lives in
// core-api and is tested there (core-api/tests/test_approvals.py).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8');
const server = read('../src/server.js');
const approvals = read('../public/next2/js/approvals.js');
const app = read('../public/next2/js/app.js');

test('the sign-in facts are relayed from the request, never made up', async () => {
  const start = server.indexOf('function relayHeaders(');
  const fn = server.slice(start, server.indexOf('\n}\n', start) + 2);
  const AUTH_FACTS = ['remote-auth-method', 'remote-reconfirm'];
  const relayHeaders = new Function('AUTH_FACTS', 'PROXY_AUTH_SECRET', `${fn}; return relayHeaders;`)(AUTH_FACTS, 's');
  const req = { headers: { 'remote-auth-method': 'passkey', 'remote-reconfirm': '-', 'x-evil': '1' } };
  assert.deepEqual(
    Object.keys(relayHeaders('owner', {}, req)).filter((k) => k.startsWith('remote-')).sort(),
    ['remote-auth-method', 'remote-reconfirm']);
  // without the request (every other relay) there are none
  assert.equal(relayHeaders('owner')['remote-auth-method'], undefined);
  assert.match(server, /const init = \{ method, headers: relayHeaders\(user, \{\}, req\) \};/);
});

test('an answer has one route, through proxyCore', () => {
  assert.match(server, /app\.post\('\/api\/approvals\/:id\/answer', \(req, res\) =>\s*proxyCore\(/);
});

test('a task decision is sent by one function only', () => {
  assert.equal((app.match(/async function postTaskDecision\(/g) || []).length, 1);
  assert.doesNotMatch(approvals, /fetch\(`\/api\/tasks\//);
  assert.match(approvals, /postTaskDecision\(id, decision/);
});

test('the Studio does not decide which answers need a check: it asks again only when core-api says so', () => {
  assert.match(approvals, /if \(r\.status === 428\) \{/);
  assert.match(approvals, /await reconfirm\(j\.detail && j\.detail\.bind, host\);\s+r = await post\(\);/);
  assert.match(approvals, /fetch\('\/_authum\/\?action=' \+ action/);
  assert.match(approvals, /userVerification: 'required'/);
  // the binding is the node's, computed from the answer it was given (v2, task
  // 6197: the fields too); the Studio hashes nothing of its own
  assert.doesNotMatch(approvals, /sha256hex|crypto\.subtle/);
});

test('who is signed in is believed only beside the proxy proof', async () => {
  const crypto = (await import('node:crypto')).default;
  const start = server.indexOf('function fromProxy(');
  const fn = server.slice(start, server.indexOf('\n}\n', start) + 2);
  const IDENTITY_HEADERS = ['remote-user', 'remote-auth-method', 'remote-reconfirm'];
  const fromProxy = new Function('crypto', 'PROXY_AUTH_SECRET', 'IDENTITY_HEADERS', 'Buffer',
    `${fn}; return fromProxy;`)(crypto, 'right-secret', IDENTITY_HEADERS, Buffer);
  const spoof = { headers: { 'remote-user': 'admin', 'remote-auth-method': 'passkey', 'remote-reconfirm': 'x 1 passkey' } };
  fromProxy(spoof);   // a process on the host, no proof
  assert.deepEqual(spoof.headers, {});
  const wrong = { headers: { 'remote-user': 'admin', 'x-sn-proxy-auth': 'wrong-secre' } };
  fromProxy(wrong);
  assert.equal(wrong.headers['remote-user'], undefined);
  const real = { headers: { 'remote-user': 'admin', 'remote-auth-method': 'passkey', 'x-sn-proxy-auth': 'right-secret' } };
  fromProxy(real);
  assert.deepEqual(real.headers, { 'remote-user': 'admin', 'remote-auth-method': 'passkey' });
  // every route and the live socket go through it
  assert.match(server, /app\.use\(\(req, _res, next\) => \{ fromProxy\(req\); next\(\); \}\);\napp\.use\(express\.json\(\)\);/);
  assert.match(server, /server\.on\('upgrade', \(req, socket, head\) => \{\n  fromProxy\(req\);/);
});
