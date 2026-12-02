// Smart Node Studio -- Approvals.
//
// Everything that waits for the person's decision, in one place, with one card
// per decision: a HITL request (a signed answer on the decide page) and a
// planner task waiting for approval. The same card fills a ```sn-object```
// reference an agent puts in a chat. Three ways in, one page per decision:
//   /approvals          the cards (left menu item "Approvals", with a count)
//   /approvals/<id>     one decision: a HITL request id, or a task number;
//                       the link an agent sends to Telegram leads here
//   a chat card         an approval or a task an agent showed in a chat
// Live: the node's approval.changed event (a HITL request appeared or was
// settled) re-reads at once; tasks re-read on agents' events, on focus and
// after an action here, since the planner says nothing on the event stream yet.
(function () {
  const F = window.snFormatter;
  const esc = (s) => F.esc(s);
  const UUID = /^[0-9a-f-]{36}$/;
  const TASK = /^[1-9][0-9]{0,9}$/;
  const S = { hitl: [], tasks: [], loaded: false, view: null, id: null };

  async function getJson(url) {
    const r = await fetch(url, { headers: { Accept: 'application/json' } });
    if (!r.ok) {
      let detail = 'HTTP ' + r.status;
      try { const j = await r.json(); if (j && j.detail) detail = j.detail; } catch (_) {}
      const e = new Error(detail); e.status = r.status; throw e;
    }
    return r.json();
  }

  const isLive = (a) => a.status === 'pending' && (!a.expires_at || Date.parse(a.expires_at) > Date.now());
  const stageOf = (t) => t.stage || t.status;
  const who = (slug) => {
    const ag = typeof agentBySlug === 'function' ? agentBySlug(slug) : null;
    return (ag && ag.title) || slug || 'someone';
  };
  function when(v) {
    if (!v) return '';
    const d = new Date(v);
    if (Number.isNaN(d.getTime())) return '';
    const sameDay = d.toDateString() === new Date().toDateString();
    const hm = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
    return sameDay ? hm : d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' ' + hm;
  }
  const excerpt = (t, n) => { const s = String(t || '').replace(/\s+/g, ' ').trim(); return s.length > n ? s.slice(0, n) + '...' : s; };
  const waiting = () => S.hitl.filter(isLive).length + S.tasks.length;

  // ---- data ----
  async function load() {
    const [h, t] = await Promise.allSettled([getJson('/api/approvals'), getJson('/api/approvals/tasks')]);
    if (h.status === 'fulfilled') S.hitl = h.value.approvals || [];
    if (t.status === 'fulfilled') S.tasks = Array.isArray(t.value) ? t.value : [];
    S.loaded = true;
    paintBadge();
    if (S.view === 'list') renderList();
  }
  // Two timers: an approval change re-reads at once, and the agents' events
  // that follow it (the asker is woken) cannot push that back.
  const _soon = {};
  function soon(ms, kind) {
    clearTimeout(_soon[kind]);
    _soon[kind] = setTimeout(() => { load(); if (S.view === 'detail') renderDetail(S.id, true); hydrateAll(true); }, ms);
  }

  // ---- the count on the menu item (and the phone's tab bar) ----
  function badge(host, n, cls) {
    if (!host) return;
    let b = host.querySelector(':scope > .sn-unread');
    if (!n) { if (b) b.remove(); return; }
    if (!b) { b = document.createElement('b'); b.className = 'sn-unread ' + cls; host.appendChild(b); }
    b.textContent = n > 99 ? '99+' : String(n);
  }
  function paintBadge() {
    const n = waiting();
    badge(document.getElementById('navApprovals'), n, 'sn-unread--nav');
    // the tab bar's own placement: the menu's one hung loose over the page on a phone
    badge(document.querySelector('#tabbar [data-for="#navApprovals"]'), n, 'apv-tabcount');
  }

  // ---- how it looks (owner, 2026-11-29). The list is cards in a grid; one
  // decision is the same card opened, in the same column, so nothing jumps:
  // the face, who asks and its state on top, the question, the text, the
  // answers. The state is said where the deadline was ("Approved 16:16"),
  // never as a sentence about a status. No captions under buttons: a button
  // says what it does. Back is the page bar's back button, as on a task.
  function face(slug) {
    const src = typeof avBySlug === 'function' ? avBySlug(slug) : null;
    const initial = esc((who(slug) || '?').trim().charAt(0).toUpperCase());
    return `<span class="apv-av">${src ? `<img src="${esc(src)}" alt="" loading="lazy" onerror="this.remove()">` : ''}${initial}</span>`;
  }
  // "by 21:22", "by Nov 30 16:16": when an answer is due
  function by(v) { const w = when(v); return w ? 'by ' + w : ''; }
  function choiceLabel(a) {
    const v = a.answer && typeof a.answer === 'object' ? a.answer.choice : null;
    const c = (a.choices || []).find((x) => x.value === v);
    return c ? c.label : v || '';
  }
  // the state of a request or a task in two or three words, for the card's top
  // right: due time while it waits, what happened once it is decided
  function hitlState(a) {
    if (isLive(a)) return { text: by(a.expires_at), done: false };
    if (a.status === 'answered') { const c = choiceLabel(a); return { text: c ? 'Answered: ' + c : 'Answered', done: true }; }
    if (a.confirmed_by === 'task-closed') return { text: 'Withdrawn: task closed', done: true };
    return { text: 'Expired', done: true };
  }
  const TASK_STATES = { in_progress: 'Approved', queued: 'Approved', done: 'Done', closed: 'Closed',
                        rejected: 'Rejected', cancelled: 'Cancelled', pending_review: 'In review' };
  function taskState(t) {
    const st = stageOf(t);
    if (t.waits) return { text: when(t.updated_at || t.created_at), done: false };
    if (st === 'awaiting_approval') return { text: when(t.created_at), done: false };
    const word = TASK_STATES[st] || (st ? st.charAt(0).toUpperCase() + st.slice(1).replace(/_/g, ' ') : 'Decided');
    return { text: word + (word === 'Approved' && t.approved_at ? ' ' + when(t.approved_at) : ''), done: true };
  }
  const CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
  function top(slug, state) {
    return `<span class="apv-card__top">${face(slug)}<span class="apv-card__who">${esc(who(slug))}</span>`
      + `<span class="apv-card__side${state.done ? ' is-done' : ''}">${state.done ? CHECK : ''}${esc(state.text || '')}</span></span>`;
  }
  // A card (owner: cards, not a feed). A tone of the page, no frame, no shadow.
  function row({ href, slug, title, sub, state, live, pics }) {
    return `<a class="apv-card${live ? ' is-live' : ''}" href="${esc(href)}" data-apv="${esc(href.split('/').pop())}">`
      + top(slug, state)
      + `<span class="apv-card__title">${esc(title)}</span>`
      + (sub ? `<span class="apv-card__text">${esc(sub)}</span>` : '')
      // a question with pictures shows them on its card, in the chat and the list:
      // what it is about is seen before it is opened (owner, 2026-12-01)
      + (pics && pics.length ? `<span class="apv-card__pics">${pics.slice(0, 8).map((x) => `<img src="/api/attachments/${esc(x.id)}/content" alt="" loading="lazy">`).join('')}</span>` : '')
      + '</a>';
  }
  function hitlRow(a) {
    return row({ href: '/approvals/' + a.request_id, slug: a.agent, title: a.title || 'A decision',
                 sub: excerpt(a.text, 220), state: hitlState(a), live: isLive(a),
                 pics: ((a.manifest && a.manifest.attachments) || []) });
  }
  // the face on a task's card: who asked for it, and on a review who did it
  function taskRow(t) {
    return row({ href: '/approvals/' + t.id, slug: t.waits === 'review' ? (t.assignee || t.requester) : t.requester,
                 title: t.title || 'Task ' + t.id, sub: excerpt(t.description, 220), state: taskState(t),
                 live: !!t.waits || stageOf(t) === 'awaiting_approval' });
  }
  function renderList() {
    bar(false);
    const host = document.getElementById('apvBody');
    if (!host) return;
    if (!S.loaded) { host.innerHTML = '<div class="apv-col"><p class="apv-quiet">Loading</p></div>'; return; }
    const live = S.hitl.filter(isLive);
    const done = S.hitl.filter((a) => !isLive(a));
    const tasks = S.tasks.slice().sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)));
    const of = (w) => tasks.filter((t) => t.waits === w).map(taskRow);
    // Two tabs: what waits for the person, and what is decided. In one list the
    // decided cards stood among the waiting ones and it was not clear which needed
    // an answer (owner, 2026-11-30). The count on Waiting is the menu's count.
    const nWait = live.length + tasks.length, nDone = done.length;
    const tab = S.tab === 'decided' ? 'decided' : 'waiting';
    const group = (title, rows) => rows.length
      ? `<section class="apv-group"><h2 class="apv-group__h">${esc(title)}</h2><div class="apv-grid">${rows.join('')}</div></section>` : '';
    const seg = `<div class="sn-seg apv-tabs" role="tablist">`
      + `<button type="button" role="tab" data-tab="waiting" aria-selected="${tab === 'waiting'}" class="${tab === 'waiting' ? 'is-on' : ''}">Waiting${nWait ? ` <b class="apv-tabs__n">${nWait}</b>` : ''}</button>`
      + `<button type="button" role="tab" data-tab="decided" aria-selected="${tab === 'decided'}" class="${tab === 'decided' ? 'is-on' : ''}">Decided${nDone ? ` <b class="apv-tabs__n">${nDone}</b>` : ''}</button></div>`;
    const body = tab === 'waiting'
      ? (nWait ? group('Questions from agents', live.map(hitlRow)) + group('Tasks to approve', of('approve'))
          + group('Tasks to review', of('review')) + group('Handed to you', of('handed'))
        : '<p class="apv-quiet">Nothing waits for your decision.</p>')
      : (nDone ? group('Questions', done.map(hitlRow)) : '<p class="apv-quiet">Nothing decided yet.</p>');
    host.innerHTML = '<div class="apv-col">' + seg + body + '</div>';
    host.querySelectorAll('.apv-tabs [data-tab]').forEach((b) => b.addEventListener('click', () => {
      S.tab = b.dataset.tab;
      renderList();
    }));
  }

  // ---- one decision ----
  // Where the person came from (a chat, the list), for the approval page and
  // the task page alike: one value, window.snReturnTo, set when a card opens
  // one of them and read by their Back.
  const cameFrom = () => (window.snReturnTo && window.snReturnTo !== location.pathname ? window.snReturnTo : null);
  function back() { const to = cameFrom() || '/approvals'; window.snReturnTo = null; go(to, true); }
  function go(path, returning) {
    if (!returning && /^\/(approvals|tasks)\/[^/]+$/.test(path)) window.snReturnTo = location.pathname;
    history.pushState({}, '', path); window.dispatchEvent(new PopStateEvent('popstate'));
  }
  window.snGo = go;
  // the page bar: the title on the list; the task page's back button beside it
  // on one decision
  const ARROW_LEFT = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 19-7-7 7-7"/><path d="M19 12H5"/></svg>';
  function bar(detail) {
    const head = document.querySelector('#approvalsView .tasksv__head');
    if (!head) return;
    let b = head.querySelector('.taskd__back');
    if (detail && !b) {
      b = document.createElement('button');
      b.type = 'button';
      b.className = 'taskd__back';
      b.innerHTML = ARROW_LEFT;
      b.addEventListener('click', back);
      head.prepend(b);
    } else if (!detail && b) b.remove();
    if (b) b.title = cameFrom() ? 'Back' : 'Back to approvals';
  }
  // one decision: the card from the list, opened
  function opened({ slug, state, title, text, form, taskId, act }) {
    return `<article class="apv-card apv-open">${top(slug, state)}`
      + `<h1 class="apv-open__title">${esc(title)}</h1>`
      // a request's form is drawn by the HITL engine's renderer into this box
      // (mountForm); a task's text is plain text: no links or markup of the agent's
      + (form ? '<div class="apv-form" data-form></div>' : `<div class="apv-open__text">${esc(text || '')}</div>`)
      + (taskId ? `<a class="apv-open__task" href="/tasks/${esc(taskId)}" data-go="/tasks/${esc(taskId)}">Task ${esc(taskId)}</a>` : '')
      // once nothing is left to answer, the way back takes the buttons' place
      + `<div class="apv-actions">${act || '<button type="button" class="sn-btn sn-btn--ghost apv-btn apv-btn--wide" data-back>Back</button>'}</div>`
      + '</article>';
  }
  function answerButtons(a) {
    const opts = answersOf(a).choices || [];
    return '<div class="apv-pair">' + opts.map((c, i) =>
      `<button type="button" class="sn-btn ${i === 0 ? 'sn-btn--primary' : 'sn-btn--ghost'} apv-btn" data-answer="${esc(c.value)}">${esc(c.label)}</button>`).join('') + '</div>'
      + '<div class="apv-reason" data-pw hidden><input type="password" autocomplete="current-password" placeholder="Your password">'
      + '<div class="apv-pair"><button type="button" class="sn-btn sn-btn--ghost apv-btn" data-pw-cancel>Cancel</button>'
      + '<button type="button" class="sn-btn sn-btn--primary apv-btn" data-pw-send>Confirm</button></div></div>';
  }
  function hitlDetail(a) {
    const live = isLive(a);
    let act = '';
    if (live && a.mode === 'studio') {
      act = answerButtons(a);
    } else if (live && a.decide_link) {
      act = `<a class="sn-btn sn-btn--primary apv-btn apv-btn--wide" href="${esc(a.decide_link)}" target="_blank" rel="noopener">Answer</a>`;
    }
    return opened({ slug: a.agent, state: hitlState(a), title: a.title || 'A decision', text: a.text,
                    form: !!a.manifest, taskId: a.task_id, act });
  }
  // What a request may be answered with: its form's answers; a request made
  // before forms has only its choices.
  const answersOf = (a) => (a.manifest && a.manifest.answers) || { choices: a.choices || [] };

  // ---- a request's form ----
  // Drawn by the HITL engine's own renderer (hitl-form.js, the file its signing
  // page uses), so a block or a field looks and reads the same in both places;
  // only the dress is the Studio's: fields in the kit's frame, colours from its
  // tokens (app.css). A request's pictures (its attachments: files on its task)
  // are drawn here from the node, by their file id; the renderer gets no loader.
  function mountForm(box, a) {
    const H = window.HitlForm;
    if (!H) { box.textContent = a.text || ''; return null; }
    const pic = (ref) => {
      const at = (a.manifest.attachments || []).find((x) => x.ref === ref);
      if (!at) return null;
      const img = document.createElement('img');
      img.src = '/api/attachments/' + encodeURIComponent(at.id) + '/content';
      img.alt = at.name || ref;
      img.loading = 'lazy';
      return img;
    };
    const atts = a.manifest.attachments || [];
    const refs = new Set(atts.map((x) => x.ref));
    const optPic = (o) => o.image || (refs.has(o.value) ? o.value : null);
    const named = new Set([...(a.manifest.blocks || []).filter((b) => b.ref).map((b) => b.ref),
      ...((a.manifest.answers || {}).fields || []).flatMap((f) => (f.options || []).map(optPic).filter(Boolean))]);
    for (const b of a.manifest.blocks || []) {
      if (b.type === 'image' && b.ref) {
        const img = pic(b.ref);
        if (img) { img.className = 'apv-form__img'; box.append(img); }
        continue;
      }
      const node = H.renderBlock(b, {});
      // an HTML block takes the page's colours, as an HTML preview in a chat does
      if (node.tagName === 'IFRAME') node.addEventListener('load', () => F.themeFrame(node));
      box.append(node);
    }
    const loose = atts.filter((x) => !named.has(x.ref));
    if (loose.length) {
      const strip = document.createElement('div');
      strip.className = 'apv-form__pics';
      loose.forEach((x) => { const img = pic(x.ref); if (img) strip.append(img); });
      box.append(strip);
    }
    const answers = answersOf(a);
    if (!isLive(a)) {
      box.append(...givenLines(answers, a.answer).map((t) => H.el('p', { class: 'apv-form__given' }, t)));
      // a decided question shows the picture that was chosen
      const given = (a.answer && a.answer.fields) || {};
      for (const f of answers.fields || []) {
        const o = (f.options || []).find((x) => x.value === given[f.name]);
        const img = o && optPic(o) ? pic(optPic(o)) : null;
        if (img) { img.className = 'apv-form__chosen'; box.append(img); }
      }
      return null;
    }
    if (!(answers.fields || []).length) return null;
    const form = H.renderForm(answers, 'apv-f-');
    for (const n of form.nodes) box.append(dress(n));
    // a list whose options name pictures: the pictures to tap, in a grid
    // (owner, 2026-12-01: "make 15 variants, I pick one")
    for (const f of answers.fields || []) {
      if (f.type !== 'select' || f.display !== 'list' || !(f.options || []).some(optPic)) continue;
      box.querySelectorAll(`input[type="radio"][name="apv-f-${f.name}"]`).forEach((input) => {
        const o = f.options.find((x) => x.value === input.value);
        const img = o && optPic(o) ? pic(optPic(o)) : null;
        if (!img) return;
        const label = input.closest('label');
        label.classList.add('pick--pic');
        label.prepend(img);
        label.closest('.list').classList.add('list--pics');
      });
    }
    // a problem said about the form goes once the person changes it
    box.addEventListener('change', () => { const m = document.querySelector('#apvBody .apv-msg'); if (m) m.textContent = ''; });
    return { answers, read: form.read };
  }
  // a text, number, date or dropdown in the kit's field frame
  function dress(n) {
    if (n.tagName !== 'LABEL' || n.classList.contains('check')) return n;
    // the label's own control only: a set of checkboxes stays as it is
    const input = n.querySelector(':scope > input, :scope > select, :scope > textarea');
    if (!input) return n;
    const frame = document.createElement('span');
    frame.className = 'sn-field';
    input.replaceWith(frame);
    frame.append(input);
    return n;
  }
  // what was filled in, in the form's own words: "Reply: Variant B"
  function givenLines(answers, answer) {
    const given = (answer && answer.fields) || {};
    return (answers.fields || []).filter((f) => given[f.name] !== undefined).map((f) => {
      const label = (v) => ((f.options || []).find((o) => o.value === v) || { label: v }).label;
      const v = given[f.name];
      return f.label + ': ' + (Array.isArray(v) ? v.map(label).join(', ') : typeof v === 'boolean' ? (v ? 'yes' : 'no') : label(v));
    });
  }
  const CHEVRON_DOWN = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
  function doerFace(slug) {
    return (slug ? face(slug) + `<span class="apv-doer__nm">${esc(slug === 'admin' ? 'You' : who(slug))}</span>`
      : '<span class="apv-doer__nm">Who does it</span>') + CHEVRON_DOWN;
  }
  function taskDetail(t) {
    // who will do it, as the filer proposed, beside the answers; a tap changes
    // it (app.js pickAgent), and app.js decisionBody sends #tdDoer with the
    // decision, as on the task page
    const doer = t.assignee || t.proposed_assignee || '';
    // waiting for this person: said as waiting since, as on its card in the list
    const w = S.tasks.find((x) => String(x.id) === String(t.id));
    const act = stageOf(t) === 'awaiting_approval'
      ? `<div class="apv-pair"><input type="hidden" id="tdDoer" value="${esc(doer)}">`
        + `<button type="button" class="sn-btn sn-btn--ghost apv-btn apv-doer" data-doer title="Who does it">${doerFace(doer)}</button>`
        + '<button type="button" class="sn-btn sn-btn--ghost apv-btn" data-decide="reject">Reject</button>'
        + '<button type="button" class="sn-btn sn-btn--primary apv-btn" data-decide="approve">Approve</button></div>'
        + '<div class="apv-reason" hidden><textarea rows="3" placeholder="Why it is rejected"></textarea>'
        + '<button type="button" class="sn-btn sn-btn--danger apv-btn apv-btn--wide" data-decide="reject-send">Reject with this reason</button></div>'
      // in review, and this person is the reviewer: confirm it done, or send it
      // back; either with a note (the planner wants the report, the doer the why)
      : stageOf(t) === 'pending_review' && typeof tdViewerMatches === 'function' && tdViewerMatches(meIdentity.user, t.reviewer)
        ? '<div class="apv-pair"><button type="button" class="sn-btn sn-btn--ghost apv-btn" data-review="send_back">Send back</button>'
          + '<button type="button" class="sn-btn sn-btn--primary apv-btn" data-review="close">Confirm</button></div>'
          + '<div class="apv-reason" hidden><textarea rows="3"></textarea>'
          + '<button type="button" class="sn-btn sn-btn--primary apv-btn apv-btn--wide" data-review-send>Send</button></div>'
        // handed to this person and not started: it is theirs to finish or drop here;
        // a card with only Back gave them nothing to do with it (owner, 2026-12-01)
        : w && w.waits === 'handed'
          ? '<div class="apv-pair"><button type="button" class="sn-btn sn-btn--ghost apv-btn" data-review="drop">Not needed</button>'
            + '<button type="button" class="sn-btn sn-btn--primary apv-btn" data-review="done">Done</button></div>'
            + '<div class="apv-reason" hidden><textarea rows="3"></textarea>'
            + '<button type="button" class="sn-btn sn-btn--primary apv-btn apv-btn--wide" data-review-send>Send</button></div>'
          : '';
    return opened({ slug: t.requester, state: taskState(w ? { ...t, waits: w.waits } : t), title: t.title || 'Task ' + t.id, text: t.description,
                    taskId: t.id, act });
  }

  async function decide(id, decision, note, btns) {
    btns.forEach((b) => { b.disabled = true; });
    const msg = document.querySelector('#apvBody .apv-msg');
    try {
      await postTaskDecision(id, decision, decisionBody(note, document.getElementById('apvBody')));
      await load();
      renderDetail(id, true);
    } catch (e) {
      if (msg) msg.textContent = 'Could not record your decision: ' + e.message;
      btns.forEach((b) => { b.disabled = false; });
    }
  }
  async function review(id, decision, note, btns) {
    btns.forEach((b) => { b.disabled = true; });
    const msg = document.querySelector('#apvBody .apv-msg');
    try {
      await postReviewDecision(id, decision, note);
      await load();
      renderDetail(id, true);
    } catch (e) {
      if (msg) msg.textContent = 'Could not record your review: ' + e.message;
      btns.forEach((b) => { b.disabled = false; });
    }
  }
  async function renderDetail(id, quiet) {
    const host = document.getElementById('apvBody');
    if (!host) return;
    bar(true);
    if (!quiet) host.innerHTML = '<div class="apv-col"><p class="apv-quiet">Loading</p></div>';
    let html, request = null;
    try {
      if (UUID.test(id)) html = hitlDetail(request = await getJson('/api/approvals/' + encodeURIComponent(id)));
      else if (TASK.test(id)) html = taskDetail(await getJson('/api/tasks/' + encodeURIComponent(id)));
      else throw Object.assign(new Error('not found'), { status: 404 });
    } catch (e) {
      html = `<p class="apv-quiet">${e.status === 404 ? 'This decision is not yours or no longer exists.' : 'Could not load it: ' + esc(e.message)}</p>`;
    }
    if (S.view !== 'detail' || S.id !== id) return;   // left while it loaded
    host.innerHTML = `<div class="apv-col">${html}<p class="apv-msg" role="status"></p></div>`;
    const formBox = host.querySelector('[data-form]');
    S.form = formBox && request ? mountForm(formBox, request) : null;
    host.querySelectorAll('[data-back]').forEach((b) => b.addEventListener('click', back));
    const doerBtn = host.querySelector('[data-doer]');
    if (doerBtn) doerBtn.addEventListener('click', () => pickAgent(doerBtn, 'who does it', (slug) => {
      closePop();
      host.querySelector('#tdDoer').value = slug;
      doerBtn.innerHTML = doerFace(slug);
    }, true));
    host.querySelectorAll('[data-answer]').forEach((b) => b.addEventListener('click', () =>
      answerHere(id, b.dataset.answer, [...host.querySelectorAll('[data-answer]')])));
    const rbtns = [...host.querySelectorAll('[data-review], [data-review-send]')];
    let rdec = null;
    host.querySelectorAll('[data-review]').forEach((b) => b.addEventListener('click', () => {
      rdec = b.dataset.review;
      const r = host.querySelector('.apv-reason'), ta = r.querySelector('textarea');
      ta.placeholder = { close: 'What was checked', send_back: 'Why it goes back and what to fix',
                         done: 'What was done', drop: 'Why it is not needed' }[rdec];
      r.hidden = false; ta.focus();
    }));
    const rsend = host.querySelector('[data-review-send]');
    if (rsend) rsend.addEventListener('click', () => {
      const note = host.querySelector('.apv-reason textarea').value.trim();
      if (!note) { host.querySelector('.apv-msg').textContent = { close: 'Say what was checked.', send_back: 'Say what to fix.',
                                                                  done: 'Say what was done.', drop: 'Say why it is not needed.' }[rdec]; return; }
      review(id, rdec, note, rbtns);
    });
    const btns = [...host.querySelectorAll('[data-decide]')];
    btns.forEach((b) => b.addEventListener('click', () => {
      const d = b.dataset.decide;
      if (d === 'approve') decide(id, 'approve', null, btns);
      else if (d === 'reject') { const r = host.querySelector('.apv-reason'); r.hidden = false; r.querySelector('textarea').focus(); }
      else if (d === 'reject-send') {
        const note = host.querySelector('.apv-reason textarea').value.trim();
        if (!note) { host.querySelector('.apv-msg').textContent = 'Say why it is rejected.'; return; }
        decide(id, 'reject', note, btns);
      }
    }));
  }

  // ---- answering an agent's question here ----
  // An ordinary request is confirmed by the person's sign-in: one tap. An
  // important one ('fresh') is confirmed again, for this very answer, with what
  // they sign in with: a passkey, or the password where passwords sign in.
  // Authum keeps the check (reached through /_authum/ on this host); the node
  // reads it from the request and binds it to this whole answer.
  const b64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)));
  const unb64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
  async function authum(action, body) {
    const r = await fetch('/_authum/?action=' + action, body
      ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), credentials: 'same-origin' }
      : { credentials: 'same-origin' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.success === false) throw new Error(j.error || 'HTTP ' + r.status);
    return j;
  }
  function askPassword(host) {
    const box = host.querySelector('[data-pw]');
    box.hidden = false;
    const input = box.querySelector('input');
    input.value = '';
    input.focus();
    return new Promise((resolve, reject) => {
      const send = () => { box.hidden = true; resolve(input.value); };
      box.querySelector('[data-pw-send]').onclick = send;
      box.querySelector('[data-pw-cancel]').onclick = () => { box.hidden = true; reject(new Error('not confirmed')); };
      input.onkeydown = (e) => { if (e.key === 'Enter') send(); };
    });
  }
  // bind: what this check is bound to, as the node computed it from the answer
  // it was given (the request, the choice, the fields); the same answer is sent
  // again with the check
  async function reconfirm(bind, host) {
    const ch = await authum('reconfirm_challenge&bind=' + bind);
    // a passkey first; where passwords sign in, the password when this device
    // has no passkey of the account or it could not verify the person
    if (ch.credentialIds && ch.credentialIds.length && window.PublicKeyCredential) {
      try {
        const got = await navigator.credentials.get({ publicKey: {
          challenge: unb64(ch.challenge), rpId: ch.rpId, userVerification: 'required', timeout: 60000,
          allowCredentials: ch.credentialIds.map((cid) => ({ type: 'public-key', id: unb64(cid) })),
        } });
        await authum('reconfirm', { bind, credentialId: b64(got.rawId),
          authenticatorData: b64(got.response.authenticatorData),
          clientDataJSON: b64(got.response.clientDataJSON), signature: b64(got.response.signature) });
        return;
      } catch (e) {
        if (!ch.password) throw e;
        await authum('reconfirm_challenge&bind=' + bind);   // a fresh challenge for the password
      }
    }
    if (!ch.password) throw new Error('this account has no passkey on this device and signs in without a password');
    await authum('reconfirm', { bind, password: await askPassword(host) });
  }
  async function answerHere(id, choice, btns, host = document.getElementById('apvBody'), form = S.form, done = null) {
    const msg = host.querySelector('.apv-msg');
    msg.textContent = '';
    // the form's fields, checked by the engine's rules before anything is sent
    // (Skip is cancel and needs none); the node checks them again
    let fields = null;
    if (form && choice !== 'cancel') {
      try {
        fields = form.read();
        const problem = window.HitlForm.answerProblem(form.answers, window.HitlForm.shapeAnswer(form.answers, choice, fields, ''));
        if (problem) throw new Error(problem);
      } catch (e) { msg.textContent = e.message; return; }
    }
    btns.forEach((b) => { b.disabled = true; });
    const post = () => fetch(`/api/approvals/${encodeURIComponent(id)}/answer`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ choice, fields, comment: '' }),
    });
    try {
      let r = await post();
      if (r.status === 428) {
        const j = await r.json().catch(() => ({}));
        await reconfirm(j.detail && j.detail.bind, host);
        r = await post();
      }
      if (!r.ok) {
        let detail = 'HTTP ' + r.status;
        try { const j = await r.json(); if (j && j.detail) detail = j.detail; } catch (_) {}
        throw new Error(detail);
      }
      await load();
      if (done) done(); else renderDetail(id, true);
    } catch (e) {
      msg.textContent = 'Your answer was not recorded: ' + e.message;
      btns.forEach((b) => { b.disabled = false; });
    }
  }

  // ---- a card an agent put in a chat (```sn-object``` with an id) ----
  const _ref = new Map();   // "approval:<id>" | "task:<id>" -> { at, html }
  async function refCard(kind, id) {
    try {
      if (kind === 'approval') {
        const a = await getJson('/api/approvals/' + encodeURIComponent(id));
        if (isLive(a) && a.mode === 'studio' && a.manifest) {
          return { a, html: `<div class="apv-card apv-card--inline" data-inline="${esc(a.request_id)}">${top(a.agent, hitlState(a))}`
            + `<a class="apv-card__title" href="/approvals/${esc(a.request_id)}">${esc(a.title || 'A decision')}</a>`
            + '<div class="apv-form" data-form></div>'
            + `<div class="apv-actions">${answerButtons(a)}</div><p class="apv-msg" role="status"></p></div>` };
        }
        return hitlRow(a);
      }
      const t = await getJson('/api/tasks/' + encodeURIComponent(id));
      const w = S.tasks.find((x) => String(x.id) === String(t.id));
      if (w || stageOf(t) === 'awaiting_approval') return taskRow(w ? { ...t, waits: w.waits } : t);
      return row({ href: '/tasks/' + t.id, slug: t.assignee || t.requester, title: t.title || 'Task ' + t.id,
                   sub: excerpt(t.description, 160), state: taskState(t) });
    } catch (e) {
      return `<span class="apv-card is-gone"><span class="apv-card__title">Not available</span>`
        + `<span class="apv-card__text">This ${esc(kind)} is not yours or no longer exists.</span></span>`;
    }
  }
  // One fetch per card: the promise is kept before it resolves, so the chat
  // redrawing while it loads asks for nothing more.
  async function hydrate(el, fresh) {
    const key = el.dataset.ref + ':' + el.dataset.id;
    el.dataset.done = '1';
    if (fresh || !_ref.has(key)) _ref.set(key, refCard(el.dataset.ref, el.dataset.id));
    const got = await _ref.get(key);
    if (typeof got === 'string') { el.innerHTML = got; return; }
    // a question answered in place: its form, live, in the card
    el.innerHTML = got.html;
    const card = el.querySelector('[data-inline]');
    const form = mountForm(card.querySelector('[data-form]'), got.a);
    const btns = [...card.querySelectorAll('[data-answer]')];
    btns.forEach((b) => b.addEventListener('click', (e) => {
      e.preventDefault();
      answerHere(got.a.request_id, b.dataset.answer, btns, card, form, () => hydrate(el, true));
    }));
  }
  function hydrateAll(fresh) {
    document.querySelectorAll('.snobj--ref').forEach((el) => {
      if (fresh || !el.dataset.done) hydrate(el, fresh);
    });
  }

  // ---- wiring ----
  window.snApprovals = {
    list() { S.view = 'list'; S.id = null; renderList(); load(); },
    detail(id) { S.view = 'detail'; S.id = String(id); renderDetail(S.id); },
    leave() { S.view = null; S.id = null; bar(false); },
    hydrateAll, isLive, waiting: () => waiting(),
  };
  // every link to an approval or a task inside these cards stays in the Studio
  document.addEventListener('click', (e) => {
    const a = e.target.closest && e.target.closest('a[data-apv], a[data-go], .snobj--ref a[href^="/"]');
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;
    e.preventDefault();
    go(a.dataset.go || a.getAttribute('href'));
  });
  const nav = document.getElementById('navApprovals');
  if (nav) nav.addEventListener('click', () => go('/approvals'));
  document.addEventListener('sn:event', (e) => {
    const t = String((e.detail || {}).type || '');
    if (t.startsWith('approval.')) soon(150, 'approval');
    else if (t.startsWith('agent.')) soon(4000, 'agent');
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) soon(100, 'approval'); });
  // cards in a chat are filled as the chat draws them
  const thread = document.getElementById('thread');
  if (thread && window.MutationObserver) {
    new MutationObserver(() => hydrateAll(false)).observe(thread, { childList: true, subtree: true });
  }
  // opened straight on an approval (a link from Telegram): the router may have
  // run before this script was there, so the page is drawn here too
  const p0 = location.pathname;
  if (p0 === '/approvals') window.snApprovals.list();
  else if (/^\/approvals\/[^/]+$/.test(p0)) window.snApprovals.detail(decodeURIComponent(p0.split('/')[2]));
  load();
  setInterval(() => { if (!document.hidden) paintBadge(); }, 60000);   // a deadline passing lowers the count
})();
