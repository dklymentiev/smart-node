// sn-select.js: every <select> in the Studio opens the Studio's own menu. Loaded
// after app.js, whose showPop, closePop and esc it uses.
//
// The browser's own list was drawn by the system: a white Windows list or a wheel on a
// phone, in no theme of ours, beside menus of our own everywhere else (the owner,
// 2026-11-30: "Apple would not have done it"). One component for all of them: the
// <select> stays in the page, hidden, and keeps its name, value and events, so a form
// reads and submits it as before; a button in its place shows the choice, and opens
// the same popover as the agent picker and the chat menus, with a check on the chosen
// item and the list scrolled to it. A <select multiple> or one marked data-native is
// left alone.
(() => {
  if (typeof showPop !== 'function') return;
  const CHEV = '<svg class="sn-sel__chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>';
  const CHECK = '<svg class="sn-sel__check" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
  const text = (sel) => { const o = sel.options[sel.selectedIndex]; return o ? o.textContent : ''; };

  function enhance(sel) {
    if (sel.dataset.snSel || sel.multiple || sel.hasAttribute('data-native')) return;
    sel.dataset.snSel = '1';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'sn-sel' + (sel.className ? ' ' + sel.className : '');
    btn.setAttribute('aria-haspopup', 'listbox');
    for (const a of ['aria-label', 'title']) if (sel.getAttribute(a)) btn.setAttribute(a, sel.getAttribute(a));
    const paint = () => {
      const html = `<span class="sn-sel__v">${esc(text(sel))}</span>${CHEV}`;
      if (btn.innerHTML !== html) btn.innerHTML = html;
      btn.disabled = sel.disabled;
    };
    sel.classList.add('sn-sel__native');
    sel.tabIndex = -1;
    sel.after(btn);
    paint();
    sel.addEventListener('change', paint);
    // options or attributes changed by code, and a form reset (no change event for either)
    new MutationObserver(paint).observe(sel, { childList: true, subtree: true, attributes: true });
    if (sel.form) sel.form.addEventListener('reset', () => setTimeout(paint));
    btn.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); paint(); open(sel, btn, paint); });
  }

  function open(sel, btn, paint) {
    const items = [...sel.options].map((o, i) => {
      const cur = i === sel.selectedIndex;
      return `<button type="button" role="option" aria-selected="${cur}" class="pop__it sn-sel__it${cur ? ' is-cur' : ''}" data-i="${i}"${o.disabled ? ' disabled' : ''}>`
        + `<span class="pop__it__t">${esc(o.textContent)}</span>${cur ? CHECK : ''}</button>`;
    }).join('');
    const pop = showPop(btn, `<div class="sn-sel__list" role="listbox">${items}</div>`, 'pop--sel');
    if (!pop) return;
    pop.style.minWidth = Math.round(btn.getBoundingClientRect().width) + 'px';
    const cur = pop.querySelector('.is-cur');
    if (cur) cur.scrollIntoView({ block: 'center' });
    pop.addEventListener('click', (e) => {
      const it = e.target.closest('[data-i]');
      if (!it || it.disabled) return;
      closePop();
      const i = Number(it.dataset.i);
      if (i !== sel.selectedIndex) {
        sel.selectedIndex = i;
        sel.dispatchEvent(new Event('input', { bubbles: true }));
        sel.dispatchEvent(new Event('change', { bubbles: true }));
      }
      paint();
      btn.focus();
    });
  }

  document.querySelectorAll('select').forEach(enhance);
  new MutationObserver((muts) => {
    for (const m of muts) for (const n of m.addedNodes) {
      if (n.nodeType !== 1) continue;
      if (n.tagName === 'SELECT') enhance(n);
      else n.querySelectorAll('select').forEach(enhance);
    }
  }).observe(document.body, { childList: true, subtree: true });
})();
