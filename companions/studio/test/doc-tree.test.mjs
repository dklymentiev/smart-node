// The document list holds documents only: a folder's own row is not one.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const app = readFileSync(process.env.APP || join(dirname(fileURLToPath(import.meta.url)), '..', 'public/next2/js/app.js'), 'utf8');
const from = app.indexOf('let _docsAll = [];'), to = app.indexOf('function openDoc(', from);
const row = (path, doc_type) => ({ guid: 'id:' + path, path, title: path.split('/').pop(), doc_type, updated_at: '2027-01-02' });

// The page's own code, from the answer of the store to the two lists it paints.
const lucide = { Folder: 'folder', FolderOpen: 'folder-open', createElement: (name) => ({ outerHTML: `<svg ${name}>` }) };
async function paint(documents, opened = [], dir = null) {
  const box = () => ({ innerHTML: '', querySelectorAll: (s) => (dir && s === '.dktree__dir' ? [dir] : []) });
  const boxes = { '#dkTree': box(), '#dkRecent': box() };
  const load = new Function('$', '$$', 'esc', 'localStorage', 'fetch', 'lucide', app.slice(from, to) + '; return loadDocs;')(
    (s) => boxes[s], () => [], String, { getItem: () => JSON.stringify(opened), setItem() {} }, async () => ({ ok: true, json: async () => ({ documents }) }), lucide);
  await load();
  const all = (html, re) => [...html.matchAll(re)].map((m) => m[1]);
  return { icons: all(boxes['#dkTree'].innerHTML, /<svg ([a-z-]+)>/g), files: all(boxes['#dkTree'].innerHTML, /data-path="([^"]*)"/g), dirs: all(boxes['#dkTree'].innerHTML, /data-dir="([^"]*)"/g),
    recent: all(boxes['#dkRecent'].innerHTML, /data-id="([^"]*)"/g) };
}

test('a folder is shown once and its documents stay in it', async () => {
  const got = await paint([row('handbook', 'folder'), row('handbook/guides', 'folder'), row('handbook/guides/a.md', 'document'),
    row('handbook/b.md', 'document'), row('index.md', 'document')]);
  assert.deepEqual(got.files.sort(), ['handbook/b.md', 'handbook/guides/a.md', 'index.md']);
  assert.deepEqual(got.dirs, ['/handbook', '/handbook/guides']);
  assert.equal(got.recent.length, 3);
});

test('a folder without documents is not shown, a row without a type is a document', async () => {
  const got = await paint([row('empty', 'folder'), row('empty/inner', 'folder'), row('old.md', undefined)]);
  assert.deepEqual(got, { icons: [], files: ['old.md'], dirs: [], recent: ['id:old.md'] });
});

test('a folder has an icon of the library: closed, open, and changed by a click', async () => {
  const docs = [row('a/1.md', 'document'), row('b/2.md', 'document')];
  let click, isOpen = false;
  const sign = { innerHTML: '' };
  const dir = { dataset: { dir: '/a' }, nextElementSibling: { classList: { toggle: () => (isOpen = !isOpen) } }, querySelector: () => sign, addEventListener: (_, f) => { click = f; } };
  assert.deepEqual((await paint(docs, ['/b'], dir)).icons, ['folder', 'folder-open']);
  click(); assert.equal(sign.innerHTML, '<svg folder-open>');
  click(); assert.equal(sign.innerHTML, '<svg folder>');
  const library = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'public/vendor/lucide.min.js'), 'utf8');
  for (const name of ['createElement', 'Folder', 'FolderOpen']) assert.match(library, new RegExp(`\\.${name}=`));
});
