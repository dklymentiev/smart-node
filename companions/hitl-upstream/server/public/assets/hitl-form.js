// hitl form: how a request's content blocks and answer fields are drawn and read, and the rules an
// answer must meet before it is sent. One file for every page that shows a request: the decide
// page (app.js) and any host that shows the same request itself. No cryptography and
// no network here: a host hands in how an attachment is loaded (host.load) and, for a PDF, how
// pdf.js is loaded (host.pdfjs). The caller library holds the same rules (caller/hitl_schema.py).
'use strict';

window.HitlForm = (() => {
  const TEXT_LIMIT = 2000;  // a text answer without a max_length of its own; the caller library's limit too
  const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
  const MEDIA_TYPES = {
    video: ['video/mp4', 'video/webm', 'video/ogg', 'video/quicktime'],
    audio: ['audio/mpeg', 'audio/mp4', 'audio/aac', 'audio/ogg', 'audio/webm', 'audio/wav', 'audio/x-wav'],
  };
  const dec = new TextDecoder();

  // What the person must put right before an answer can go: its message is shown as it is.
  class FormError extends Error {}

  function el(tag, attrs = {}, ...children) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') e.className = v;
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v);
    }
    for (const c of children) e.append(c);
    return e;
  }

  // The one form of an answer, wherever on the page it is given, and the form the caller library
  // accepts: a choice when the schema has choices; fields, as an object, whenever the schema has
  // fields and the choice is not cancel, even if none was filled in; a comment only when one was written.
  function shapeAnswer(schema, choice, fields, comment) {
    const answer = {};
    if ((schema.choices || []).length || choice === 'cancel') answer.choice = choice;
    if (answer.choice !== 'cancel' && (schema.fields || []).length) answer.fields = fields || {};
    if (schema.comment && typeof comment === 'string' && comment.trim() !== '') {
      answer.comment = comment.trim().slice(0, schema.comment.max_length);
    }
    return answer;
  }

  const CANCEL = { value: 'cancel', label: 'Cancel' };
  function withCancel(choices) {
    return choices.some(c => c.value === 'cancel') ? choices : [...choices, CANCEL];
  }

  // ---------------------------------------------------------------- content blocks

  // A placeholder that fills in once the attachment is loaded.
  function deferred(b, host, build) {
    const name = b.name || 'Attachment';
    const status = el('p', { class: 'note' }, name + ', loading...');
    const box = el('div', { class: 'attachment', 'data-ref': b.ref }, status);
    const load = host && host.load ? host.load(b.ref, p => { status.textContent = name + ', ' + Math.round(p * 100) + '%'; })
      : Promise.reject(new FormError(name + ' cannot be shown here.'));
    load.then(f => box.replaceChildren(build(f)))
      .catch(e => box.replaceChildren(el('p', { class: 'error' }, e.message || String(e))));
    return box;
  }

  // Grows a content frame to its document's height, and keeps it fitted as images load.
  function fitHeight(frame) {
    const fit = () => {
      const d = frame.contentDocument;
      if (d && d.documentElement) frame.style.height = (d.documentElement.scrollHeight + 2) + 'px';
    };
    frame.addEventListener('load', () => {
      fit();
      const d = frame.contentDocument;
      if (d && window.ResizeObserver) new ResizeObserver(fit).observe(d.documentElement);
    });
  }

  function renderMedia(kind, f, b) {
    if (!MEDIA_TYPES[kind].includes(f.mime)) return renderFile(f, b);
    const m = el(kind, { class: kind, controls: '', preload: 'metadata', 'data-ref': b.ref });
    if (kind === 'video') m.setAttribute('playsinline', '');
    m.src = URL.createObjectURL(new Blob([f.bytes], { type: f.mime }));
    const box = el('div', {}, m, renderFile(f, b));
    return b.caption ? el('figure', {}, box, el('figcaption', {}, b.caption)) : box;
  }

  // Downloads are served as octet-stream so the browser never renders an attachment in this origin.
  function renderFile(f, b) {
    const name = f.name || b.name || 'attachment';
    const a = el('a', { class: 'file', download: name }, 'Download ' + name);
    a.href = URL.createObjectURL(new Blob([f.bytes], { type: 'application/octet-stream' }));
    return el('p', {}, a);
  }

  function renderPdf(f, b, host) {
    const name = f.name || b.name || 'PDF';
    const box = el('div', { class: 'pdf', 'data-ref': b.ref }, el('p', { class: 'note' }, name + ', loading...'));
    (async () => {
      if (!host || !host.pdfjs) throw new FormError('PDF pages cannot be shown here');
      const lib = await host.pdfjs();
      const doc = await lib.getDocument({ data: f.bytes.slice(), isEvalSupported: false }).promise;
      box.replaceChildren(el('p', { class: 'note' }, name + ', ' + doc.numPages + ' page(s)'));
      for (let i = 1; i <= doc.numPages; i++) {
        const page = await doc.getPage(i);
        const base = page.getViewport({ scale: 1 });
        const scale = Math.min(2, (box.clientWidth || 600) / base.width) * (window.devicePixelRatio || 1);
        const viewport = page.getViewport({ scale });
        const canvas = el('canvas', { class: 'pdf-page' });
        canvas.width = Math.floor(viewport.width);
        canvas.height = Math.floor(viewport.height);
        box.append(canvas);
        await page.render({ canvas, canvasContext: canvas.getContext('2d'), viewport }).promise;
      }
      box.dataset.pages = String(doc.numPages);
      box.append(renderFile(f, b));
    })().catch(e => {
      box.replaceChildren(el('p', { class: 'error' }, 'Could not display the PDF: ' + e.message), renderFile(f, b));
    });
    return box;
  }

  // What is being answered, in its author's words: a post, a message, a passage. Its source is a
  // name and, when there is one, a link; the text is never markup.
  function renderQuote(b) {
    const q = el('blockquote', { class: 'quote' }, el('p', {}, String(b.text || '')));
    if (b.cite || b.url) {
      const src = b.url && /^https:\/\//.test(b.url)
        ? el('a', { href: b.url, target: '_blank', rel: 'noopener noreferrer' }, b.cite || b.url)
        : String(b.cite);
      q.append(el('footer', {}, src));
    }
    return q;
  }

  function renderBlock(b, host) {
    switch (b.type) {
      case 'text':
        return el('p', { class: 'text' }, String(b.text || ''));
      case 'quote':
        return renderQuote(b);
      case 'html': {
        // Scripts, forms, popups and navigation of the page are all off (sandbox without allow-scripts);
        // allow-same-origin only lets this page measure the frame to fit its height. The inherited CSP
        // permits the fragment's own CSS but no remote images, fonts or requests.
        const frame = (html) => {
          const f = el('iframe', { sandbox: 'allow-same-origin', class: 'fragment', title: b.title || 'Request content' });
          f.srcdoc = html;
          fitHeight(f);
          return f;
        };
        return b.html !== undefined ? frame(b.html) : deferred(b, host, f => frame(dec.decode(f.bytes)));
      }
      case 'image':
        return deferred(b, host, f => {
          if (!IMAGE_TYPES.includes(f.mime)) return renderFile(f, b);
          const img = el('img', { class: 'image', alt: b.alt || f.name || 'image', 'data-ref': b.ref });
          img.src = URL.createObjectURL(new Blob([f.bytes], { type: f.mime }));
          return b.caption ? el('figure', {}, img, el('figcaption', {}, b.caption)) : img;
        });
      case 'pdf':
        return deferred(b, host, f => renderPdf(f, b, host));
      case 'video':
      case 'audio':
        return deferred(b, host, f => renderMedia(b.type, f, b));
      case 'file':
        return deferred(b, host, f => renderFile(f, b));
      default:
        return el('p', { class: 'note' }, 'This page cannot show content of type "' + b.type + '".');
    }
  }

  // ---------------------------------------------------------------- answer form

  // A select shown as a list (display "list"): every option at once, one to tap. The same answer
  // as the dropdown, so a page that knows only the dropdown answers it too. An option's note, when
  // it has one, is said under it: what it means, why it is offered.
  function optionList(id, f) {
    return el('div', { id, class: 'list', role: 'radiogroup' }, ...f.options.map(o =>
      el('label', { class: 'pick' }, el('input', { type: 'radio', name: id, value: o.value }),
        el('span', {}, o.label, ...(o.note ? [el('small', { class: 'note' }, o.note)] : [])))));
  }

  // fields: the schema's fields; prefix keeps their ids apart from the host page's own
  function renderForm(schema, prefix = 'field-') {
    const inputs = {};
    const nodes = (schema.fields || []).map(f => {
      const id = prefix + f.name;
      let input;
      switch (f.type) {
        case 'textarea': input = el('textarea', { id, rows: '3' }); break;
        case 'number': input = el('input', { id, type: 'number', step: '1' }); break;
        case 'date': input = el('input', { id, type: 'date' }); break;
        case 'select':
          input = f.display === 'list' ? optionList(id, f)
            : el('select', { id }, el('option', { value: '' }, 'Choose...'),
              ...f.options.map(o => el('option', { value: o.value }, o.label)));
          break;
        case 'multiselect':
          input = el('div', { id, class: 'multi' }, ...f.options.map(o =>
            el('label', { class: 'check' }, el('input', { type: 'checkbox', value: o.value }), ' ' + o.label)));
          break;
        case 'checkbox': input = el('input', { id, type: 'checkbox' }); break;
        default: input = el('input', { id, type: 'text' });
      }
      if (f.type === 'number') {
        if (f.min !== undefined) input.min = String(f.min);
        if (f.max !== undefined) input.max = String(f.max);
      }
      if (['text', 'textarea', undefined].includes(f.type)) input.maxLength = f.max_length || TEXT_LIMIT;
      inputs[f.name] = { f, input };
      const label = f.label + (f.required ? ' *' : '');
      if (f.type === 'checkbox') return el('label', { class: 'check' }, input, ' ' + label);
      if (f.type === 'select' && f.display === 'list') return el('fieldset', { class: 'field' }, el('legend', {}, label), input);
      return el('label', {}, label, input);
    });
    return { nodes, read: () => readForm(inputs) };
  }

  function readForm(inputs) {
    const out = {};
    for (const [name, { f, input }] of Object.entries(inputs)) {
      if (f.type === 'checkbox') {
        if (f.required && !input.checked) throw new FormError('Please confirm: ' + f.label);
        out[name] = input.checked;
        continue;
      }
      let v;
      if (f.type === 'multiselect') v = [...input.querySelectorAll('input:checked')].map(i => i.value);
      else if (f.type === 'select' && f.display === 'list') v = (input.querySelector('input:checked') || { value: '' }).value;
      else if (f.type === 'number') v = input.value === '' ? null : Number(input.value);
      else v = input.value.trim();
      if (v === null || v === '' || (Array.isArray(v) && v.length === 0)) {
        if (f.required) throw new FormError('Please fill in: ' + f.label);
        continue;
      }
      if (f.type === 'number' && !Number.isSafeInteger(v)) throw new FormError(f.label + ' must be a whole number.');
      if (typeof v === 'string' && ['text', 'textarea', undefined].includes(f.type) && [...v].length > (f.max_length || TEXT_LIMIT)) {
        throw new FormError(f.label + ' is too long.');
      }
      if (f.type === 'number' && ((f.min !== undefined && v < f.min) || (f.max !== undefined && v > f.max))) {
        throw new FormError(f.label + ' is out of range.');
      }
      out[name] = v;
    }
    return out;
  }

  // The same rules the caller applies, so the person sees a problem before the answer goes.
  function answerProblem(schema, answer) {
    const choices = (schema.choices || []).map(c => c.value);
    if (answer.choice === 'cancel') return null;
    if (choices.length && !choices.includes(answer.choice)) return 'Choose one of the options.';
    for (const f of schema.fields || []) {
      const v = (answer.fields || {})[f.name];
      const missing = v === undefined || v === '' || (Array.isArray(v) && !v.length) || (f.type === 'checkbox' && v !== true && f.required);
      if (missing) {
        if (f.required) return 'Please fill in: ' + f.label;
        continue;
      }
      const options = (f.options || []).map(o => o.value);
      if (f.type === 'number' && (!Number.isSafeInteger(v) || (f.min !== undefined && v < f.min) || (f.max !== undefined && v > f.max))) return f.label + ' is out of range.';
      if (['text', 'textarea', undefined].includes(f.type) && (typeof v !== 'string' || [...v].length > (f.max_length || TEXT_LIMIT))) return f.label + ' is too long.';
      if (f.type === 'select' && !options.includes(v)) return f.label + ': choose one of the options.';
      if (f.type === 'multiselect' && v.some(x => !options.includes(x))) return f.label + ': unknown option.';
      if (f.type === 'date' && !/^\d{4}-\d{2}-\d{2}$/.test(v)) return f.label + ' must be a date.';
    }
    return null;
  }

  return { TEXT_LIMIT, IMAGE_TYPES, CANCEL, FormError, el, shapeAnswer, withCancel, renderBlock, renderFile,
           renderForm, readForm, answerProblem };
})();
