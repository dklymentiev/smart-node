// The door for guests: a page and three calls, for people from outside.
//
// It runs as its own system user, holds no key of the node and reaches core-api only by the
// guests' socket, where nothing but the guests' calls exists. A guest's personal key lives in a
// cookie the page's own script cannot read. What passes through is never written down: the log
// has the method, the kind of address, the code and the size.
import http from 'node:http';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const LARGEST = 64_000, YEAR = 365 * 24 * 3600;
const CLOSED = 'This link does not work any more.';
const CSS = 'text/css; charset=utf-8';

// Which chat of this phone an address means. Not a secret: the key is in the cookie.
export const chatOf = (link) => createHash('sha256').update('chat:' + link).digest('hex').slice(0, 16);

const SAFE = {
  'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer',
  'Strict-Transport-Security': `max-age=${YEAR}`, 'X-Robots-Tag': 'noindex',
};

export function door({ socket, kit, log = console.log }) {
  const here = (f) => readFileSync(new URL('./public/' + f, import.meta.url));
  const page = [here('index.html'), 'text/html; charset=utf-8'];
  const files = { '/': page, '/guest.js': [here('guest.js'), 'text/javascript; charset=utf-8'], '/guest.css': [here('guest.css'), CSS] };
  for (const f of ['tokens', 'base', 'components']) files[`/ui/${f}.css`] = [readFileSync(`${kit}/${f}.css`), CSS];

  return http.createServer((req, res) => {
    let size = 0, kind = '-';
    const path = (req.url || '').split('?')[0];
    res.on('close', () => log(`${req.method} ${kind} ${res.statusCode} ${size}`));
    const answer = (code, body, headers = {}) => {
      const data = Buffer.isBuffer(body) ? body : Buffer.from(JSON.stringify(body));
      size = data.length;
      res.writeHead(code, { ...SAFE, 'Content-Type': 'application/json', 'Cache-Control': 'no-store', 'Content-Length': size, ...headers });
      res.end(req.method === 'HEAD' ? undefined : data);
    };
    const no = (code, detail) => answer(code, { detail }, { Connection: 'close' });

    const chat = path.match(/^\/c\/([0-9a-f]{16})$/), talk = path.match(/^\/api\/([0-9a-f]{16})\/messages$/);
    const file = Object.hasOwn(files, path) ? files[path] : chat ? page : null;
    if (file) {
      kind = chat ? '/c/*' : path;
      if (req.method !== 'GET' && req.method !== 'HEAD') return no(405, 'Not allowed');
      return answer(200, file[0], { 'Content-Type': file[1], 'Cache-Control': 'no-cache' });
    }
    const enter = path === '/api/enter';
    if (!enter && !talk) return no(404, 'Not found');
    kind = enter ? path : '/api/*/messages';
    if (!(req.method === 'POST' || (talk && req.method === 'GET'))) return no(405, 'Not allowed');

    const cookies = Object.fromEntries((req.headers.cookie || '').split(';').map((c) => c.trim().split('=')).filter((c) => c.length === 2));
    const name = (id) => '__Host-guest-' + id;

    // to core-api: only what is named here goes on, never the caller's own headers
    const ask = (method, to, { key, body, live, done }) => {
      const up = http.request({ socketPath: socket, method, path: '/api/guest/' + to, headers: {
        Host: 'core-api', Accept: live ? 'text/event-stream' : 'application/json',
        ...(key ? { Authorization: 'Bearer ' + key } : {}),
        ...(body ? { 'Content-Type': 'application/json', 'Content-Length': body.length } : {}) } }, (r) => {
        if (live && r.statusCode === 200) {
          res.writeHead(200, { ...SAFE, 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no' });
          r.on('data', (d) => { size += d.length; });
          r.on('error', () => res.destroy());
          return r.pipe(res);
        }
        const got = [];
        r.on('data', (d) => got.push(d));
        r.on('error', () => res.headersSent || no(502, 'No connection. Please try again.'));
        r.on('end', () => {
          let a; try { a = JSON.parse(Buffer.concat(got)); } catch { return no(502, 'No connection. Please try again.'); }
          done ? done(r.statusCode, a) : answer(r.statusCode, a);
        });
      });
      up.on('error', () => (res.headersSent ? res.destroy() : no(502, 'No connection. Please try again.')));
      res.on('close', () => up.destroy());      // the page went away: core-api need not go on
      up.end(body);
    };

    if (req.method === 'GET') {
      const key = cookies[name(talk[1])];
      if (!key) return no(403, CLOSED);
      return ask('GET', 'messages', { key, live: (req.headers.accept || '').includes('text/event-stream') });
    }
    // a form on another site can send neither this type nor, SameSite=Strict, the cookie
    if (!/^application\/json\b/i.test(req.headers['content-type'] || '')) return no(415, 'Not allowed');
    const got = []; let long = 0;
    req.on('data', (d) => { long += d.length; if (long <= LARGEST) got.push(d); else if (!res.headersSent) no(413, 'The message is too long.'); });
    req.on('end', () => {
      if (res.headersSent) return;
      const raw = Buffer.concat(got);
      if (talk) {
        const key = cookies[name(talk[1])];
        return key ? ask('POST', 'messages', { key, body: raw }) : no(403, CLOSED);
      }
      let b; try { b = JSON.parse(raw); } catch { b = null; }
      if (typeof b?.link !== 'string' || (b.name != null && typeof b.name !== 'string')) return no(422, 'Not understood');
      const id = chatOf(b.link);
      if (cookies[name(id)]) return answer(200, { id });        // the same phone, the same link: the same guest
      ask('POST', 'enter', { body: Buffer.from(JSON.stringify({ link: b.link, name: b.name ?? null })), done: (code, a) => {
        if (code !== 201) return answer(code, a);
        answer(201, { id }, { 'Set-Cookie': `${name(id)}=${a.key}; Max-Age=${YEAR}; Path=/; HttpOnly; Secure; SameSite=Strict` });
      } });
    });
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { GUEST_SOCKET, UI_KIT } = process.env;
  door({ socket: GUEST_SOCKET, kit: UI_KIT }).listen({ fd: 3 }, () => console.log("guests' door is open"));   // 3: the port, held by systemd
}
