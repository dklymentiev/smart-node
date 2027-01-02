// A document with scripts works in the Studio and can reach nothing.
// The hostile page runs in a real browser (CHROME, or the first one found); without a browser only that test is skipped.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { homedir, tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const js = (f) => readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'public/next2/js', f), 'utf8');
const formatter = process.env.FORMATTER ? readFileSync(process.env.FORMATTER, 'utf8') : js('formatter.js');
const win = {};
new Function('window', 'document', formatter)(win, {});
const cache = join(homedir(), '.cache/ms-playwright');
const chrome = [process.env.CHROME, '/usr/bin/google-chrome', '/usr/bin/chromium',
  ...(existsSync(cache) ? readdirSync(cache) : []).filter((d) => d.startsWith('chromium-'))
    .flatMap((d) => ['chrome-linux64', 'chrome-linux'].map((v) => join(cache, d, v, 'chrome')))].find((p) => p && existsSync(p));

test('the policy stands before everything the document holds', () => {
  const page = win.snFormatter.lockedPage(' <!DOCTYPE html><script>early()</script><head></head>');
  assert.ok(page.indexOf('Content-Security-Policy') < page.indexOf('early()'), page);
  assert.equal(page.match(/<!doctype/gi).length, 1, page);
});

test('a document with a script goes to the locked frame, any other keeps the frame without scripts', () => {
  const app = js('app.js');
  assert.match(app, /const isLive = iframeSrcdoc !== null && !isSvgFile && \/<script\\b\/i\.test\(raw\);/);
  assert.match(app, /const useIframe = iframeSrcdoc !== null && !isLive;/);
  assert.match(app, /id="dkHtml" class="docbody docbody--html" sandbox="allow-same-origin"/);
});

test('a document with scripts takes the whole width, a text keeps its column', () => {
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'public/next2/css/app.css'), 'utf8');
  const column = css.indexOf('.docsv__mid .taskd__body { max-width: 1140px;'), wide = css.indexOf('.docsv__mid .taskd__body:has(.docbody--live) { max-width: none; }');
  assert.ok(column > 0 && wide > column);
});

test('a hostile document: its script runs and reaches neither the Studio nor the network', { skip: !chrome && 'no browser' }, async () => {
  const hits = [];
  const hostile = `<!doctype html><html><head><title>x</title></head><body><form id="f" action="/hit-form" method="post"></form><script>
    const say = (k, v) => parent.postMessage([k, v], '*'), tried = (k, go) => { try { say(k, String(go())); } catch (e) { say(k, 'blocked'); } };
    say('script', 'runs');
    tried('cookie', () => document.cookie); tried('storage', () => localStorage.length); tried('studio', () => parent.document.title);
    const at = BASE;
    fetch(at + '/hit-fetch', { mode: 'no-cors' }).then(() => say('fetch', 'open'), () => say('fetch', 'blocked'));
    for (const [tag, key] of [['img', 'src'], ['script', 'src'], ['iframe', 'src']]) { const e = document.createElement(tag); e[key] = at + '/hit-' + tag; document.body.append(e); }
    const css = document.createElement('link'); css.rel = 'stylesheet'; css.href = at + '/hit-css'; document.head.append(css);
    navigator.sendBeacon(at + '/hit-beacon', 'x'); document.getElementById('f').submit();
    setTimeout(() => { location.href = at + '/left'; }, 700);
  </script></body></html>`;
  let report; const reported = new Promise((r) => { report = r; });
  const server = createServer(async (req, res) => {
    if (req.url === '/report') { let b = ''; for await (const c of req) b += c; res.end(); return report(JSON.parse(b)); }
    if (req.url !== '/') { hits.push(req.url); res.setHeader('Content-Type', 'text/html'); return res.end('<title>another site</title>'); }
    res.setHeader('Set-Cookie', 'session=secret'); res.setHeader('Content-Type', 'text/html');
    res.end(`<title>Studio</title><div id="host"></div><script>${formatter}</script><script>
      const said = {}; addEventListener('message', (e) => { said[e.data[0]] = e.data[1]; });
      setTimeout(() => fetch('/report', { method: 'POST', body: JSON.stringify({ said, host: document.getElementById('host').innerHTML }) }), 2500);
      window.snFormatter.mountLocked(document.getElementById('host'), ${JSON.stringify(hostile).replaceAll('</', '<\\/')}.replace('BASE', JSON.stringify(location.origin)));
    </script>`);
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const profile = mkdtempSync(join(tmpdir(), 'doc-scripts-'));
  const browser = spawn(chrome, ['--headless', '--no-sandbox', '--disable-gpu', '--no-first-run', `--user-data-dir=${profile}`,
    `http://127.0.0.1:${server.address().port}/`], { stdio: 'ignore', detached: true });
  const late = setTimeout(() => report(null), 30000);
  try {
    const got = await reported;
    assert.ok(got, 'the browser did not report in 30 s');
    assert.deepEqual(got.said, { script: 'runs', cookie: 'blocked', storage: 'blocked', studio: 'blocked', fetch: 'blocked' });
    assert.deepEqual(hits.filter((u) => u.startsWith('/hit-')), [], 'the network was reached');
    assert.match(got.host, /^This page tried to open another site/, 'a frame that left must be closed');
  } finally {
    clearTimeout(late); server.close(); server.closeAllConnections();
    await new Promise((r) => { browser.on('exit', r); process.kill(-browser.pid, 'SIGKILL'); }); // with its children, they write to the profile
    rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
});
