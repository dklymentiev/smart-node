// The guests' door against a stand-in for core-api on a real unix socket.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { door, chatOf } from '../server.mjs';

const socket = mkdtempSync(tmpdir() + '/door-') + '/s', KEY = 'k'.repeat(43), seen = [], logged = [];
let up, srv, base, gone = 0;
before(async () => {
  up = http.createServer((req, res) => {
    const got = []; req.on('data', (d) => got.push(d)); req.on('end', () => {
      seen.push({ method: req.method, url: req.url, headers: req.headers, body: Buffer.concat(got).toString() });
      const say = (c, b) => { res.writeHead(c, { 'Content-Type': 'application/json', 'Set-Cookie': 'x=1' }); res.end(JSON.stringify(b)); };
      if (req.url === '/api/guest/enter') return JSON.parse(seen.at(-1).body).link === 'good' ? say(201, { key: KEY, chat: 'c', agent: 'Mia' }) : say(403, { detail: 'closed' });
      if ((req.headers.accept || '').includes('event-stream')) { res.writeHead(200, { 'Content-Type': 'text/event-stream' }); res.write('data: {"a":1}\n\n'); return req.socket.on('close', () => gone++); }
      say(req.method === 'POST' ? 202 : 200, { ok: 1 });
    });
  }).listen(socket);
  srv = door({ socket, kit: fileURLToPath(new URL('../../studio/public/ui', import.meta.url)), log: (l) => logged.push(l) });
  await new Promise((r) => srv.listen(0, '127.0.0.1', r)); base = `http://127.0.0.1:${srv.address().port}`;
});
after(() => { up.closeAllConnections(); up.close(); srv.closeAllConnections(); srv.close(); });
const post = (path, body, headers = {}) => fetch(base + path, { method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: typeof body === 'string' ? body : JSON.stringify(body) });
const id = chatOf('good'), cookie = { Cookie: `__Host-guest-${id}=${KEY}` };

test('a link is exchanged for a cookie the page cannot read, and the key is not in the answer', async () => {
  const r = await post('/api/enter', { link: 'good', name: 'Ann' });
  assert.equal(r.status, 201); assert.deepEqual(await r.json(), { id });
  const c = r.headers.get('set-cookie');
  assert.ok(c.startsWith(`__Host-guest-${id}=${KEY};`));
  for (const w of ['HttpOnly', 'Secure', 'SameSite=Strict', 'Path=/']) assert.ok(c.includes(w), w);
  const n = seen.length, again = await post('/api/enter', { link: 'good' }, cookie);
  assert.deepEqual(await again.json(), { id }); assert.equal(seen.length, n);     // the same phone takes no second place
  const bad = await post('/api/enter', { link: 'bad' });
  assert.equal(bad.status, 403); assert.equal(bad.headers.get('set-cookie'), null);
});

test('only the key of that chat goes on, and none of the caller\'s headers', async () => {
  const r = await post(`/api/${id}/messages`, { text: 'hi' }, { ...cookie, Authorization: 'Bearer other', 'Remote-User': 'admin', 'X-SN-Service': 'brin' });
  assert.equal(r.status, 202);
  const h = seen.at(-1).headers;
  assert.equal(h.authorization, 'Bearer ' + KEY);
  for (const k of ['remote-user', 'x-sn-service', 'cookie']) assert.equal(h[k], undefined, k);
  const n = seen.length;
  for (const path of [`/api/${'0'.repeat(16)}/messages`]) { assert.equal((await post(path, { text: 'x' }, cookie)).status, 403); assert.equal((await fetch(base + path, { headers: cookie })).status, 403); }
  assert.equal((await post(`/api/${id}/messages`, { text: 'x' })).status, 403);
  assert.equal(seen.length, n);
});

test('nothing else of the node is reachable', async () => {
  const n = seen.length;
  for (const p of ['/api/agents', '/api/guest/messages', '/api/guest-links', `/api/${id}/messages/x`, '/server.mjs', '/ui/../server.mjs', '/ui/%2e%2e/server.mjs', '/__proto__', '/constructor', '/c/x'])
    assert.equal((await fetch(base + p, { headers: cookie })).status, 404, p);
  assert.equal((await fetch(`${base}/api/${id}/messages`, { method: 'DELETE', headers: cookie })).status, 405);
  assert.equal(seen.length, n);
});

test('a form of another site and a large body are refused', async () => {
  const n = seen.length;
  assert.equal((await post(`/api/${id}/messages`, 'text=x', { ...cookie, 'Content-Type': 'text/plain' })).status, 415);
  assert.equal((await post('/api/enter', { link: 'good', name: 'x'.repeat(70_000) })).status, 413);
  for (const b of ['{', '[]', 'null', '{"link":1}', '{"link":"good","name":{}}']) assert.equal((await post('/api/enter', b)).status, 422, b);
  assert.equal(seen.length, n);
});

test('the page forbids frames, foreign scripts and referrers', async () => {
  for (const p of ['/', '/c/' + id]) {
    const r = await fetch(base + p); assert.equal(r.status, 200);
    const csp = r.headers.get('content-security-policy');
    assert.match(csp, /frame-ancestors 'none'/); assert.match(csp, /script-src 'self'/); assert.doesNotMatch(csp, /unsafe/);
    assert.equal(r.headers.get('referrer-policy'), 'no-referrer');
    assert.doesNotMatch(await r.text(), /<style|style=|<script>|onclick/);      // the policy would block them
  }
  for (const f of ['/guest.js', '/guest.css', '/ui/tokens.css', '/ui/base.css', '/ui/components.css']) assert.equal((await fetch(base + f)).status, 200, f);
});

test('a live chat passes through, and ends in core-api when the page goes away', async () => {
  const stop = new AbortController();
  const r = await fetch(`${base}/api/${id}/messages`, { headers: { ...cookie, Accept: 'text/event-stream' }, signal: stop.signal });
  assert.equal(r.headers.get('content-type'), 'text/event-stream');
  const { value } = await r.body.getReader().read();
  assert.equal(Buffer.from(value).toString(), 'data: {"a":1}\n\n');
  stop.abort();
  for (let i = 0; i < 40 && !gone; i++) await new Promise((f) => setTimeout(f, 25));
  assert.equal(gone, 1);
});

test('the log has no key, no link and no words', async () => {
  await post(`/api/${id}/messages?t=secretquery`, { text: 'secretword' }, cookie);
  await fetch(base + '/secretpath');
  await new Promise((f) => setTimeout(f, 50));
  const all = logged.join('\n');
  for (const w of [KEY, 'secret', 'good', id]) assert.ok(!all.includes(w), w);
  assert.ok(logged.includes('POST /api/enter 201 25')); assert.ok(logged.some((l) => /^GET - 404 \d+$/.test(l)));
});
