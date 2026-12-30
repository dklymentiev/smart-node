// The page of a guest: one button, then the talk. Everything a person or the agent wrote is
// put in as text, never as markup.
const $ = (id) => document.getElementById(id), page = $('page');
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const NO_NET = 'No connection. Please try again.';
let chat = (location.pathname.match(/^\/c\/([0-9a-f]{16})$/) || [])[1], state = null, sending = [], live = null, quiet;

function say(text) { $('said').textContent = text; $('said').classList.add('is-on'); clearTimeout(quiet); quiet = setTimeout(() => $('said').classList.remove('is-on'), 4000); }
async function send(path, body) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).catch(() => null);
  const a = r ? await r.json().catch(() => ({})) : {};
  return { ok: !!r && r.ok, code: r ? r.status : 0, ...a, detail: typeof a.detail === 'string' ? a.detail : NO_NET };
}

function over(text) {
  live?.close(); live = null; chat = null; state = null;
  page.replaceChildren(el('div', { className: 'hello' }, el('h1', { textContent: text }), el('p', { textContent: 'Ask the person who gave it to you for a new one.' })));
}

function hello(link) {
  const name = el('input', { placeholder: 'Your name (optional)', maxLength: 40, autocomplete: 'given-name' }); name.setAttribute('aria-label', 'Your name (optional)');
  const start = el('button', { className: 'sn-btn sn-btn--primary', type: 'submit', textContent: 'Start' });
  const form = el('form', { className: 'hello' }, el('h1', { textContent: 'Chat with an AI agent' }), el('p', { textContent: 'The owner of the agent can read this chat.' }),
    el('label', { className: 'sn-field' }, name), start);
  form.onsubmit = async (e) => {
    e.preventDefault(); start.disabled = true;
    const a = await send('/api/enter', { link, name: name.value });
    if (a.ok) return go(a.id);
    if (a.code === 403) return over(a.detail);
    start.disabled = false; say(a.detail);
  };
  page.replaceChildren(form);
}

function talk() {
  const input = el('input', { placeholder: 'Message', autocomplete: 'off', enterKeyHint: 'send' }); input.setAttribute('aria-label', 'Message');
  const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), use = document.createElementNS(icon.namespaceURI, 'use');
  use.setAttribute('href', '#arrow-up'); icon.setAttribute('aria-hidden', 'true'); icon.append(use);
  const button = el('button', { className: 'sn-send', type: 'submit' }, icon); button.setAttribute('aria-label', 'Send');
  const form = el('form', { className: 'sn-field' }, input, button);
  form.onsubmit = async (e) => {
    e.preventDefault(); const text = input.value.trim(); if (!text) return;
    const mine = { id: crypto.randomUUID(), text }; sending.push(mine); input.value = ''; lines(true);
    const a = await send(`/api/${chat}/messages`, mine);
    if (a.ok) return;
    if (a.code === 403) return over(a.detail);
    sending = sending.filter((x) => x !== mine); if (!input.value) input.value = text;   // not sent: the words go back into the field
    lines(); say(a.detail);
  };
  const fresh = el('button', { className: 'sn-btn sn-btn--ghost', id: 'fresh', type: 'button', textContent: 'New chat' });
  fresh.onclick = async () => { fresh.disabled = true; const a = await send(`/api/${chat}/messages`, { new: true }); fresh.disabled = false; if (a.code === 403) over(a.detail); else if (!a.ok) say(a.detail); };
  const box = el('div', { className: 'talk', id: 'talk' }); box.setAttribute('role', 'log');
  page.replaceChildren(el('div', { className: 'head' }, el('h1', { textContent: state.agent }), fresh), box, form);
  document.title = state.agent; input.focus();
}

function lines(down) {
  const box = $('talk'); if (!box) return;
  sending = sending.filter((s) => !state.messages.some((m) => m.id === s.id));
  $('fresh').hidden = !state.messages.length;
  const near = down || box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  const all = [...state.messages.filter((m) => !m.checking).map((m) => el('div', { className: 'sn-msg sn-msg--' + (m.mine ? 'user' : 'agent'), textContent: m.text })),
    ...sending.map((s) => el('div', { className: 'sn-msg sn-msg--user is-sending', textContent: s.text }))];
  if (!all.length) all.push(el('p', { textContent: `Write to ${state.agent}.` }));
  if (state.waiting || state.messages.at(-1)?.checking) all.push(el('span', { className: 'sn-status sn-status--work', textContent: 'Working on it' }));
  // only what changed is touched: the page must not jump under the reader
  all.forEach((e, i) => { const old = box.children[i]; if (!old) box.append(e); else if (old.className !== e.className || old.textContent !== e.textContent) old.replaceWith(e); });
  while (box.children.length > all.length) box.lastChild.remove();
  if (near) box.scrollTop = box.scrollHeight;
}

function listen() {
  live?.close(); const mine = live = new EventSource(`/api/${chat}/messages`);
  mine.onmessage = (e) => { const next = JSON.parse(e.data), other = !state || state.chat !== next.chat; state = next; if (other) { sending = []; talk(); } lines(other); };
  mine.addEventListener('closed', () => over('This link does not work any more.'));
  mine.onerror = async () => {
    if (mine.readyState !== EventSource.CLOSED || mine !== live) return;      // otherwise the browser tries again itself
    const r = await fetch(`/api/${chat}/messages`).catch(() => null);
    if (mine !== live) return;
    if (r && r.status === 403) over('This link does not work any more.'); else setTimeout(() => mine === live && listen(), 3000);
  };
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && chat) listen(); });     // a phone that slept has lost its connection

async function open() {
  const link = location.hash.slice(1) || (chat ? '' : sessionStorage.getItem('link'));
  if (!link) return chat ? listen() : over('This page opens by a link.');
  // the link leaves the address bar at once; this tab keeps it until Start, for a page that is loaded again
  sessionStorage.setItem('link', link); history.replaceState(null, '', '/');
  live?.close(); live = null; chat = null; state = null;
  // who has been here goes straight to their talk (the same sum as chatOf in server.mjs)
  const sum = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode('chat:' + link)));
  const id = [...sum.slice(0, 8)].map((b) => b.toString(16).padStart(2, '0')).join('');
  const r = await fetch(`/api/${id}/messages`).catch(() => null);
  r && r.ok ? go(id) : hello(link);
}
function go(id) { sessionStorage.removeItem('link'); history.replaceState(null, '', '/c/' + id); chat = id; listen(); }
addEventListener('hashchange', open);
open();
