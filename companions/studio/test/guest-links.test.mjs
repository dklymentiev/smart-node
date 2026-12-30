// Guest links on the agent's page: made, shown once, switched off after a question.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const page = readFileSync(new URL('../public/next2/js/agent-page.js', import.meta.url), 'utf8');
const code = page.slice(page.indexOf('  function guestLinks()'), page.indexOf('  const connected = ()'));
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
const draw = (D, S = {}) => new Function('D', 'S', 'sec', 'group', 'row', 'empty', 'esc', 'whenFull', code + 'return guestLinks()')(
  D, S, (t, b) => `<h2>${t}</h2>${b}`, (r) => r.join(''), (r) => `<row>${esc(r.title)}|${r.sub || ''}|${r.end || ''}</row>`, (t) => `<empty>${t}</empty>`, esc, () => 'Dec 31');
const link = { id: 7, name: 'Hall <b>', open: true, guests: 3, max_guests: 30, messages_today: 5, messages_per_day: 500 };

test('nothing is offered while the agent takes no strangers', () => {
  assert.equal(draw({ agent: { accepts_strangers: false }, links: { door: 'x', links: [] } }), '');
});
test('without the module it says so and offers no button', () => {
  const h = draw({ agent: { accepts_strangers: true }, links: { door: null, links: [] } });
  assert.match(h, /Needs the Guest links module/); assert.doesNotMatch(h, /<button/);
});
test('a link shows its counts, a dead one is not listed, a name is text', () => {
  const h = draw({ agent: { accepts_strangers: true }, links: { door: 'x', links: [link, { ...link, id: 8, name: 'Old', open: false }] } });
  assert.match(h, /3 of 30 guests\. 5 of 500 messages today/); assert.doesNotMatch(h, /Old|<b>/);
});
test('switching off asks first', () => {
  const D = { agent: { accepts_strangers: true }, links: { door: 'x', links: [link] } };
  assert.match(draw(D), /data-linkask="7"/); assert.doesNotMatch(draw(D), /data-linkoff/);
  assert.match(draw(D, { linkOff: 7 }), /data-linkkeep[^]*data-linkoff="7"/);
});
test('the new address is shown until Done, with a word that it is the only time', () => {
  assert.match(draw({ agent: { accepts_strangers: true }, links: { door: 'x', links: [link] } }, { linkMade: 'https://g/#t' }), /https:\/\/g\/#t[^]*not shown again/);
});
