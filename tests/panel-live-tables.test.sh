#!/usr/bin/env bash
#
# The Events page and the Model calls table are read again every 3 s, only while they are looked at, one read at a time;
# Events asks without the granted permission checks unless the reader picks "all". (2026-12-25: they stood still for 30 s.)
# The real code is run: foundation.js as a whole, startAiPoll cut out of shell.js as written.
#
# USAGE   tests/panel-live-tables.test.sh
set -euo pipefail
cd "$(dirname "$0")/../bootstrap/smart-node-ui/src"
node - <<'JS'
const fs = require('fs'), vm = require('vm'), assert = require('assert')
const html = fs.readFileSync('events/index.html', 'utf8')
const first = html.match(/id="filterType"><option value="([^"]*)"/)[1]
// a provider nobody set up is a choice: a grey dot and a grey word, red is for one that fails
const look = fs.readFileSync('assets/shell.js', 'utf8')
assert.match(look, /'not_configured'\) dotCls = 'off'/); assert.match(look, /isSet \|\| p\.runtime_status === 'not_configured' \? '' : ' err'/); assert.match(fs.readFileSync('assets/shell.css', 'utf8'), /\.health-dot\.off/)
assert.match(look, /location\.hash === '#calls'/)
const el = extra => ({ options: [1, 2], value: '', style: {}, listeners: {}, appendChild() {}, addEventListener(n, f) { this.listeners[n] = f }, ...extra })

async function events() {
  const parts = { '#eventsBody': el(), '#filterType': el({ value: first }), '#filterActor': el() }, asked = [], timers = []
  let answer
  const document = { hidden: false, readyState: 'complete', body: { getAttribute: () => 'events' }, querySelector: s => parts[s] || null, querySelectorAll: () => [], createElement: () => el(), addEventListener(n, f) { if (n === 'DOMContentLoaded') f() } }
  vm.runInNewContext(fs.readFileSync('assets/foundation.js', 'utf8'), { document, window: {}, location: { pathname: '/events/' }, URLSearchParams, Set, Date, console,
    fetch: u => { asked.push(u); return new Promise(r => { answer = () => r({ ok: true, json: async () => ({ events: [] }) }) }) }, setInterval: (f, ms) => timers.push([f, ms]) })
  const settle = () => new Promise(r => setTimeout(r, 5))
  const [tick, ms] = timers[0]
  assert.equal(ms, 3000); assert.equal(asked.length, 1); assert.match(asked[0], /exclude_type=auth\.permission_granted/)
  tick(); assert.equal(asked.length, 1, 'no second read while the first is on its way')
  answer(); await settle(); tick(); assert.equal(asked.length, 2)
  answer(); await settle(); document.hidden = true; tick(); assert.equal(asked.length, 2, 'nobody looks: no read')
  document.hidden = false; parts['#filterType'].value = ''; tick(); assert.doesNotMatch(asked[2], /_type=/)
  answer(); await settle(); parts['#filterType'].value = 'tool.failed'; tick(); assert.match(asked[3], /[?&]event_type=tool\.failed/)
}

function calls() {
  const shell = fs.readFileSync('assets/shell.js', 'utf8'), cut = shell.match(/  function startAiPoll\(\) \{[\s\S]*?\n  \}\n/)[0]
  const timers = [], c = { tl: { hours: 24 }, setText() {}, $: () => null, reads: 0, shown: false, aiCallsBusy: false, document: { hidden: false }, setInterval: (f, ms) => timers.push([f, ms]), fetch: () => new Promise(() => {}) }
  c.loadAiCalls = () => c.reads++; c.aiCallsShown = () => c.shown; c.location = { hash: '' }
  vm.runInNewContext(cut + ';startAiPoll()', c)
  const live = timers.find(t => t[1] === 3000)[0]
  live(); assert.equal(c.reads, 0); c.shown = true; live(); assert.equal(c.reads, 1)
  c.aiCallsBusy = true; live(); assert.equal(c.reads, 1); c.aiCallsBusy = false; c.document.hidden = true; live(); assert.equal(c.reads, 1)
}
// the charts: the last hour every 5 s, a longer window every minute, one read at a time, nothing while nobody looks
async function charts() {
  const shell = fs.readFileSync('assets/shell.js', 'utf8'), cut = shell.match(/  function keepChart\(state, load\) \{[\s\S]*?\n  \}\n/)[0]
  assert.match(shell, /keepChart\(ev, loadEventsChart\)/); assert.match(shell, /keepChart\(mc, loadMessagesChart\)/)
  let now = 0, reads = 0, end, tick
  const state = { hours: 1 }, document = { hidden: false }, settle = () => new Promise(r => setTimeout(r, 1))
  vm.runInNewContext(cut + ';keepChart(state, load)', { state, document, Date: { now: () => now }, setInterval: f => { tick = f }, load: () => { reads++; return new Promise(r => { end = r }) } })
  const pass = async s => { for (let i = 0; i < s; i++) { now += 1000; tick() } await settle() }
  await pass(5); assert.equal(reads, 1); await pass(20); assert.equal(reads, 1, 'one read at a time')
  end(); await settle(); await pass(1); assert.equal(reads, 2); end(); await settle()
  document.hidden = true; await pass(30); assert.equal(reads, 2); document.hidden = false
  await pass(1); end(); await settle(); state.hours = 24; await pass(50); assert.equal(reads, 3); await pass(10); assert.equal(reads, 4)
}
// the timeline of the AI page: every 5 s for the last hour, else every 30 s
async function timeline() {
  const cut = fs.readFileSync('assets/shell.js', 'utf8').match(/  function startAiPoll\(\) \{[\s\S]*?\n  \}\n/)[0]
  const timers = [], c = { tl: { hours: 1 }, setText() {}, $: () => null, renderAi() {}, setOffline() {}, document: { hidden: false }, location: { hash: '' }, asked: 0, aiCallsShown: () => false,
    setInterval: (f, ms) => timers.push([f, ms]), fetch: async () => { c.asked++; return { ok: true, json: async () => ({}) } } }
  vm.runInNewContext(cut + ';startAiPoll()', c)
  const tick = timers.find(t => t[1] === 1000)[0], settle = () => new Promise(r => setTimeout(r, 1))
  const pass = async s => { for (let i = 0; i < s; i++) { tick(); await settle() } }
  await settle(); assert.equal(c.asked, 1); await pass(10); assert.equal(c.asked, 3)
  c.tl.hours = 24; await pass(5); assert.equal(c.asked, 4); await pass(29); assert.equal(c.asked, 4); await pass(1); assert.equal(c.asked, 5)
}
events().then(calls).then(charts).then(timeline).then(() => console.log('ok   both tables and the three charts live'), e => { console.error('FAIL', e.message); process.exit(1) })
JS
