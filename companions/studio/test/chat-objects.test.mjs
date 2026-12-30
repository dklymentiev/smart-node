// Objects in a chat message: an agent puts a ```sn-object``` block
// with JSON in its message and the Studio draws it. The agent never sends
// markup: text is escaped, frames come only from YouTube and Google Docs/Drive,
// pictures only from the node, and a task or an approval is only an id that the
// page fills from the node (approvals.js).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', 'public/next2/js/formatter.js'), 'utf8');
const win = {};
new Function('window', 'document', 'location', src)(win, {}, { origin: 'https://studio.example.com' });
const md = (s) => win.snFormatter.markdown(s);
const obj = (o) => md('Here it is:\n\n```sn-object\n' + (typeof o === 'string' ? o : JSON.stringify(o)) + '\n```\n');
const frames = (html) => [...html.matchAll(/<iframe src="([^"]+)"/g)].map((m) => m[1]);

test('a table is a table, and markup in a cell is shown as text', () => {
  const html = obj({ type: 'table', title: 'Prices', columns: ['Plan', 'Price'],
                     rows: [['Pro', '$20'], ['<img src=x onerror=alert(1)>', 1]] });
  assert.match(html, /<table class="snobj__table"><thead><tr><th>Plan<\/th><th>Price<\/th><\/tr><\/thead>/);
  assert.match(html, /<td>&lt;img src=x onerror=alert\(1\)&gt;<\/td>/);
  assert.doesNotMatch(html, /<img src=x/);
});

test('a long table shows fifty rows and says how many more', () => {
  const html = obj({ type: 'table', rows: Array.from({ length: 70 }, (_, i) => [i]) });
  assert.equal((html.match(/<tr>/g) || []).length, 50);
  assert.match(html, /and 20 more rows/);
});

test('a YouTube video plays in a no-cookie frame; any other video is a link', () => {
  assert.deepEqual(frames(obj({ type: 'video', url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ' })),
    ['https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ']);
  assert.deepEqual(frames(obj({ type: 'video', url: 'https://youtu.be/dQw4w9WgXcQ' })),
    ['https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ']);
  const other = obj({ type: 'video', url: 'https://evil.example.net/v.mp4' });
  assert.deepEqual(frames(other), []);
  assert.match(other, /class="snobj__link" href="https:\/\/evil\.example\.net\/v\.mp4"/);
  assert.match(obj({ type: 'video', url: '/files/demo.mp4' }), /<video class="snobj__video" src="https:\/\/studio\.example\.com\/files\/demo\.mp4"/);
});

test('a Google document is shown as its preview; any other page is a link card', () => {
  assert.deepEqual(frames(obj({ type: 'page', url: 'https://docs.google.com/document/d/abc_DEF-123/edit' })),
    ['https://docs.google.com/document/d/abc_DEF-123/preview']);
  assert.deepEqual(frames(obj({ type: 'page', url: 'https://drive.google.com/file/d/XyZ/view' })),
    ['https://drive.google.com/file/d/XyZ/preview']);
  assert.deepEqual(frames(obj({ type: 'page', url: 'https://example.com/pricing' })), []);
  assert.deepEqual(frames(obj({ type: 'page', url: 'https://docs.google.com.evil.example/document/d/x/edit' })), []);
});

test('a picture is the card itself: no Open header, the title is a caption', () => {
  const html = obj({ type: 'image', url: '/api/attachments/3f0c2a1e-0000-4000-8000-000000000000/content', title: 'Cover' });
  assert.match(html, /<figure class="snobj snobj--image"><a class="snobj__imglink" href="https:\/\/studio\.example\.com\/api\/attachments\//);
  assert.match(html, /<figcaption class="snobj__caption">Cover<\/figcaption><\/figure>$/);
  assert.doesNotMatch(html, /snobj__open|snobj__head/);
  assert.match(html, /<a class="snobj__dl" href="https:\/\/studio\.example\.com\/api\/attachments\/[^"]+" download /);
  assert.doesNotMatch(obj({ type: 'image', url: '/avatars/x.webp' }), /figcaption/);
});

test('a picture loads only from the node; elsewhere it is a link', () => {
  assert.match(obj({ type: 'image', url: '/avatars/x.webp', title: 'Logo' }), /<img class="snobj__img" src="https:\/\/studio\.example\.com\/avatars\/x\.webp" alt="Logo"/);
  assert.doesNotMatch(obj({ type: 'image', url: 'https://tracker.example.com/p.gif' }), /<img/);
  assert.match(obj({ type: 'image', url: '/api/attachments/3f0c2a1e-0000-4000-8000-000000000000/content' }),
    /<img class="snobj__img" src="https:\/\/studio\.example\.com\/api\/attachments\//);
});

test('a path on the node disk is said, not drawn as a broken picture', () => {
  const html = obj({ type: 'image', url: '/var/lib/smart-node/agents/agent-a/work/image-gen/1-0.png' });
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /was not published to the chat/);
  assert.match(html, /\/var\/lib\/smart-node\/agents\/agent-a\/work\/image-gen\/1-0\.png/);
});

test('no scheme but https and the node itself gets through', () => {
  for (const url of ['javascript:alert(1)', 'data:text/html,hi', 'http://example.com/x', 'file:///etc/passwd']) {
    const html = obj({ type: 'page', url });
    assert.doesNotMatch(html, /href="javascript|href="data|<iframe/, url);
  }
});

test('a task and an approval carry only their id; the page fills them', () => {
  assert.match(obj({ type: 'task', id: 6188 }), /<div class="snobj snobj--ref" data-ref="task" data-id="6188"><a class="snobj__link" href="\/tasks\/6188">/);
  const rid = '316d6b15-e2ff-4b3c-96b0-d559ff88e427';
  assert.match(obj({ type: 'approval', request_id: rid, title: 'Ignored: the node says the title' }),
    new RegExp(`data-ref="approval" data-id="${rid}"><a class="snobj__link" href="/approvals/${rid}">Approval</a>`));
  assert.doesNotMatch(obj({ type: 'approval', request_id: rid, title: 'X' }), /Ignored/);
  assert.match(obj({ type: 'task', id: '1; drop' }), /lang-sn-object/);    // not an id: plain code
});

test('anything that is not a known object stays the code it was', () => {
  assert.match(obj('{not json'), /<pre><code class="lang-sn-object">\{not json<\/code><\/pre>/);
  assert.match(obj({ type: 'rocket' }), /lang-sn-object/);
  assert.match(obj({ type: 'table', rows: 'none' }), /lang-sn-object/);
});

test('approvals.js fills a reference only from the node and keeps links inside the Studio', () => {
  const a = readFileSync(join(here, '..', 'public/next2/js/approvals.js'), 'utf8');
  assert.match(a, /getJson\('\/api\/approvals\/' \+ encodeURIComponent\(id\)\)/);
  assert.match(a, /getJson\('\/api\/tasks\/' \+ encodeURIComponent\(id\)\)/);
  // live on the node's event, on its own timer: agents' events cannot push it back
  assert.match(a, /t\.startsWith\('approval\.'\)\) soon\(150, 'approval'\)/);
  assert.match(a, /t\.startsWith\('agent\.'\)\) soon\(4000, 'agent'\)/);
  // the agent's text beside Sign is plain text
  assert.match(a, /apv-open__text">\$\{esc\(text \|\| ''\)\}/);
});
