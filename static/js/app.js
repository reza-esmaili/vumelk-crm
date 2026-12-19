/* CRM ویوملک — progressive enhancement for the server-rendered pages. */
(function () {
  'use strict';
  const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const FA = '۰۱۲۳۴۵۶۷۸۹', fa = (v) => String(v).replace(/\d/g, (x) => FA[x]);
  const toEn = (s) => String(s || '').replace(/[۰-۹]/g, (d) => FA.indexOf(d)).replace(/[٠-٩]/g, (d) => '٠١٢٣٤٥٦٧٨٩'.indexOf(d));
  const csrf = () => ($('input[name=csrfmiddlewaretoken]') || {}).value || '';
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  async function post(url, data) {
    const body = data instanceof FormData ? data : new URLSearchParams(data || {});
    const r = await fetch(url, { method: 'POST', body, headers: { 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json' }, credentials: 'same-origin' });
    let js = {}; try { js = await r.json(); } catch (e) { }
    if (!r.ok || js.ok === false) throw new Error(js.error || 'خطا در ارتباط با سرور');
    quietUntil = Date.now() + 4000;   // our own change: refresh badges, no «تغییرات تازه»
    return js;
  }
  let quietUntil = 0;

  // Setup that binds to elements: runs on load and again on every part of the page swapped in by swap().
  const wired = [];
  const wire = (fn) => { wired.push(fn); fn(document); };

  /* ── toasts ── */
  const box = $('#toasts');
  function toast(msg, o = {}) {
    const t = document.createElement('div');
    t.className = 'toast' + (o.tone === 'err' ? ' err' : '');
    t.innerHTML = '<span class="grow"></span>';
    t.firstChild.textContent = msg;
    if (o.act) { const b = document.createElement('button'); b.className = 'act'; b.textContent = o.label || 'انجام'; b.onclick = () => { t.remove(); o.act(); }; t.append(b); }
    const x = document.createElement('button'); x.className = 'x'; x.textContent = '✕'; x.setAttribute('aria-label', 'بستن'); x.onclick = () => t.remove(); t.append(x);
    box.append(t); setTimeout(() => t.remove(), o.ms || 5000);
  }
  window.toast = toast;
  $$('[data-toast]').forEach((t) => {
    const tags = (t.dataset.tags || '').split(' ').find((x) => x.startsWith('act|'));
    if (tags) {
      const [, url, label, method] = tags.split('|');
      let el;
      if (method === 'post') { el = document.createElement('form'); el.method = 'post'; el.action = url; el.innerHTML = '<input type="hidden" name="csrfmiddlewaretoken" value="' + csrf() + '"><button class="act">' + esc(label) + '</button>'; }
      else { el = document.createElement('a'); el.href = url; el.textContent = label; }
      t.insertBefore(el, t.querySelector('.x'));
    }
    t.querySelector('.x').onclick = () => t.remove();
    setTimeout(() => t.remove(), tags ? 8000 : 5000);
  });
  try { const q = sessionStorage.getItem('vm-toast'); if (q) { sessionStorage.removeItem('vm-toast'); const o = JSON.parse(q); toast(o.msg, o.undo ? { act: () => post(o.undo.url, o.undo.data).then(() => { sessionStorage.setItem('vm-toast', JSON.stringify({ msg: 'جابه‌جایی برگشت' })); location.reload(); }), label: 'بازگردانی', ms: 7000 } : {}); } } catch (e) { }
  const reloadWith = (msg, undo) => { try { sessionStorage.setItem('vm-toast', JSON.stringify({ msg, undo })); } catch (e) { } location.reload(); };

  /* ── popovers ── */
  let openPop = null;
  function closePop() { if (openPop) { openPop.hidden = true; openPop = null; } }
  document.addEventListener('click', (e) => {
    const t = e.target.closest('[data-pop]');
    if (t) {
      e.preventDefault(); e.stopPropagation();
      const p = $(t.dataset.pop); const was = openPop === p; closePop();
      if (!was) {
        p.hidden = false; openPop = p;
        if (p.id === 'user-menu') {
          const r = t.getBoundingClientRect(); p.style.position = 'fixed';
          if (r.top > window.innerHeight / 2) { p.style.bottom = (window.innerHeight - r.top + 6) + 'px'; p.style.top = 'auto'; p.style.right = '12px'; p.style.left = 'auto'; }
          else { p.style.top = (r.bottom + 6) + 'px'; p.style.bottom = 'auto'; p.style.left = Math.max(12, r.left) + 'px'; p.style.right = 'auto'; }
        }
        if (t.hasAttribute('data-notifs')) loadNotifs(p);
      }
      return;
    }
    if (openPop && !openPop.contains(e.target)) closePop();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closePop();
    if (e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) { const q = $('#gsearch-q'); if (q && q.offsetParent) { e.preventDefault(); q.focus(); } else if ($('#dlg-search')) { e.preventDefault(); openDlg($('#dlg-search')); } }
  });

  /* ── dialogs ── */
  function openDlg(d, trigger) {
    if (!d) return;
    if (trigger) {
      const f = d.querySelector('form');
      if (f && trigger.dataset.action) f.action = trigger.dataset.action;
      Object.keys(trigger.dataset).forEach((k) => {
        if (k.startsWith('f') && k.length > 1 && k[1] === k[1].toUpperCase()) {
          const name = k[1].toLowerCase() + k.slice(2), el = d.querySelector('[name="' + name + '"]');
          if (el) { if (el.type === 'checkbox') el.checked = !!trigger.dataset[k]; else el.value = trigger.dataset[k]; el.dispatchEvent(new Event('change', { bubbles: true })); }
        }
        if (k.startsWith('t') && k.length > 1 && k[1] === k[1].toUpperCase()) {
          const name = k[1].toLowerCase() + k.slice(2); $$('[data-text="' + name + '"]', d).forEach((el) => { el.textContent = trigger.dataset[k]; });
        }
      });
    }
    if (typeof d.showModal === 'function') d.showModal(); else d.setAttribute('open', '');
    const af = d.querySelector('[autofocus]') || d.querySelector('input:not([type=hidden]),select,textarea');
    if (af && window.innerWidth > 767) setTimeout(() => af.focus(), 30);
    d.dispatchEvent(new Event('vm:open'));
  }
  window.openDlg = openDlg;
  document.addEventListener('click', (e) => {
    const o = e.target.closest('[data-open]');
    if (o) { e.preventDefault(); closePop(); openDlg($(o.dataset.open), o); return; }
    const c = e.target.closest('[data-close]');
    if (c) { e.preventDefault(); c.closest('dialog').close(); }
  });
  wire((R) => $$('dialog.dlg', R).forEach((d) => d.addEventListener('click', (e) => { if (e.target === d) d.close(); })));
  const params = new URLSearchParams(location.search);
  $$('[data-autoopen]').forEach((d) => { if (params.get(d.dataset.autoopen)) openDlg(d); });

  /* ── confirm before submit ── */
  const conf = document.createElement('dialog');
  conf.className = 'dlg'; conf.style.setProperty('--w', '440px');
  conf.innerHTML = '<div class="dlg-h"><h2 data-c-title></h2></div><div class="dlg-b"><p data-c-msg style="font-size:13.5px;text-wrap:pretty"></p></div><div class="dlg-f"><button class="btn btn-secondary" data-c-no>انصراف</button><button class="btn btn-primary" data-c-yes></button></div>';
  document.body.append(conf);
  let pending = null;
  document.addEventListener('submit', (e) => {
    const f = e.target;
    if (f.dataset.confirm && !f._confirmed) {
      e.preventDefault(); pending = f;
      $('[data-c-title]', conf).textContent = f.dataset.confirmTitle || 'تأیید';
      $('[data-c-msg]', conf).textContent = f.dataset.confirm;
      const y = $('[data-c-yes]', conf); y.textContent = f.dataset.confirmOk || 'تأیید';
      y.className = 'btn ' + (f.dataset.confirmDanger ? 'btn-secondary btn-danger' : 'btn-primary');
      conf.showModal(); return;
    }
    if (f.hasAttribute('data-call')) {
      e.preventDefault();
      post(f.action, new FormData(f)).then((js) => { toast('تماس برقرار می‌شود · شماره در CRM نمایش داده نشد'); location.href = js.tel; }).catch((er) => toast(er.message, { tone: 'err' }));
    }
  }, true);
  $('[data-c-no]', conf).onclick = () => { conf.close(); pending = null; };
  $('[data-c-yes]', conf).onclick = () => { conf.close(); if (pending) { pending._confirmed = true; pending.requestSubmit ? pending.requestSubmit() : pending.submit(); } };
  // A select that submits its form on change (e.g. status pickers)
  document.addEventListener('change', (e) => { if (e.target.matches('[data-autosubmit]')) e.target.form.requestSubmit ? e.target.form.requestSubmit() : e.target.form.submit(); });
  // Row links
  document.addEventListener('click', (e) => {
    const r = e.target.closest('[data-href]');
    if (r && !e.target.closest('a,button,form,input,select,label')) location.href = r.dataset.href;
  });

  /* ── global search ── */
  function wireSearch(input, out, popMode) {
    if (!input) return;
    let tm, last = '';
    input.addEventListener('input', () => {
      clearTimeout(tm);
      tm = setTimeout(async () => {
        const q = input.value.trim(); if (q === last) return; last = q;
        if (q.length < 2) { out.innerHTML = ''; if (popMode) out.hidden = true; return; }
        try {
          const js = await (await fetch('/search/?q=' + encodeURIComponent(q), { credentials: 'same-origin' })).json();
          out.innerHTML = js.groups.length ? js.groups.map((g) => '<div class="grp">' + esc(g.label) + '</div>' + g.items.map((i) =>
            '<a href="' + esc(i.href) + '"><span class="grow"><b style="font-weight:600">' + esc(i.t) + '</b></span><span class="muted xs">' + esc(i.s) + '</span></a>').join('')).join('')
            : '<div class="muted small" style="padding:12px">نتیجه‌ای پیدا نشد.</div>';
          if (popMode) out.hidden = false;
        } catch (e) { }
      }, 180);
    });
    if (popMode) { input.addEventListener('focus', () => { if (out.innerHTML) out.hidden = false; }); document.addEventListener('click', (e) => { if (!e.target.closest('#gsearch')) out.hidden = true; }); }
  }
  wireSearch($('#gsearch-q'), $('#gsearch-res'), true);
  wireSearch($('#msearch-q'), $('#msearch-res'), false);

  /* ── notifications ── */
  async function loadNotifs(p) {
    const list = $('[data-notif-list]', p);
    try {
      const js = await (await fetch('/notifications/?format=json', { credentials: 'same-origin' })).json();
      list.innerHTML = js.items.length ? js.items.map((n) => '<a href="' + esc(n.url || '#') + '" class="t-' + esc(n.tone) + '" style="' + (n.read ? '' : 'font-weight:600') +
        '"><span class="dot" style="background:var(--solid)"></span><span class="grow">' + esc(n.text) + '</span><span class="muted xs">' + esc(n.ago) + '</span></a>').join('')
        : '<div class="muted small" style="padding:12px">اعلانی نیست.</div>';
    } catch (e) { list.innerHTML = '<div class="red small" style="padding:12px">بارگذاری ناموفق بود.</div>'; }
  }

  /* ── reveal masked number (asks for a reason; logged) ── */
  const rv = $('#dlg-reveal');
  if (rv) {
    let target = null;
    document.addEventListener('click', (e) => { const b = e.target.closest('[data-reveal]'); if (b) { e.preventDefault(); target = b; $('form', rv).action = b.dataset.reveal; openDlg(rv); } });
    $('form', rv).addEventListener('submit', async (e) => {
      e.preventDefault();
      try { const js = await post(e.target.action, new FormData(e.target)); rv.close(); const out = $(target.dataset.revealOut); if (out) { out.textContent = js.mobile; out.classList.add('green'); } target.remove(); toast('شماره نمایش داده شد · در سوابق دسترسی ثبت شد'); }
      catch (er) { toast(er.message, { tone: 'err' }); }
    });
  }

  /* ── export with SMS code ── */
  wire((R) => $$('[data-export-otp]', R).forEach((b) => b.addEventListener('click', async () => {
    try { const js = await post('/otp/export/', {}); const hint = $(b.dataset.exportOtp); hint.hidden = false; hint.textContent = 'کد به ' + js.masked + ' پیامک شد' + (js.demo ? ' · کد دمو: ' + fa(js.demo) : ''); b.textContent = 'ارسال دوباره کد'; }
    catch (er) { toast(er.message, { tone: 'err' }); }
  })));

  /* ── duplicate contact detection by mobile ── */
  wire((R) => $$('[data-lookup]', R).forEach((inp) => {
    const out = $(inp.dataset.lookup);
    inp.addEventListener('input', async () => {
      const m = toEn(inp.value).replace(/\D/g, '');
      if (m.length !== 11) { out.hidden = true; return; }
      try {
        const js = await (await fetch('/contacts/lookup/?mobile=' + m, { credentials: 'same-origin' })).json();
        if (!js.found) { out.hidden = true; return; }
        out.hidden = false;
        out.innerHTML = '<b>این شماره قبلاً ثبت شده: ' + esc(js.name) + '</b>' + (js.roles.length ? ' · ' + esc(js.roles.join('، ')) : '') +
          (inp.dataset.lookupUse ? ' <button type="button" class="btn btn-secondary btn-sm" data-use="' + js.id + '">استفاده از همین مخاطب</button>' : '');
        const use = $('[data-use]', out);
        if (use) use.onclick = () => { document.dispatchEvent(new CustomEvent('vm:use-contact', { detail: { id: js.id, name: js.name, input: inp } })); };
      } catch (e) { }
    });
  }));

  /* ── amount in words while typing ── */
  const ONES = ['', 'یک', 'دو', 'سه', 'چهار', 'پنج', 'شش', 'هفت', 'هشت', 'نه'], TEENS = ['ده', 'یازده', 'دوازده', 'سیزده', 'چهارده', 'پانزده', 'شانزده', 'هفده', 'هجده', 'نوزده'],
    TENS = ['', '', 'بیست', 'سی', 'چهل', 'پنجاه', 'شصت', 'هفتاد', 'هشتاد', 'نود'], HUND = ['', 'یکصد', 'دویست', 'سیصد', 'چهارصد', 'پانصد', 'ششصد', 'هفتصد', 'هشتصد', 'نهصد'];
  const w3 = (n) => { const p = [], h = Math.floor(n / 100), r = n % 100; if (h) p.push(HUND[h]); if (r >= 10 && r < 20) p.push(TEENS[r - 10]); else { if (Math.floor(r / 10)) p.push(TENS[Math.floor(r / 10)]); if (r % 10) p.push(ONES[r % 10]); } return p.join(' و '); };
  const words = (n) => { n = Math.floor(+n || 0); if (!n) return ''; const u = ['', 'هزار', 'میلیون', 'میلیارد', 'هزار میلیارد'], p = []; let i = 0; while (n > 0) { const c = n % 1000; if (c) p.unshift(w3(c) + (u[i] ? ' ' + u[i] : '')); n = Math.floor(n / 1000); i++; } return p.join(' و '); };
  window.vmWords = words; window.vmNum = (v) => +toEn(v || '').replace(/[^\d]/g, '') || 0;
  function money(n) { if (!n) return '—'; if (n >= 1e9) return fa((Math.round(n / 1e8) / 10).toString().replace('.', '٫')) + ' میلیارد'; if (n >= 1e6) return fa(Math.round(n / 1e6)) + ' میلیون'; return fa(n.toLocaleString('en-US').replace(/,/g, '٬')); }
  window.vmMoney = money;
  // Amounts read 1,400,000,000 while typing; the server keeps only the digits.
  const group = (v) => toEn(v).replace(/\D/g, '').replace(/^0+(?=\d)/, '').replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  const regroup = (inp) => {
    const digits = toEn(inp.value.slice(0, inp.selectionStart ?? inp.value.length)).replace(/\D/g, '').length;
    inp.value = group(inp.value);
    if (document.activeElement !== inp) return;
    let at = 0;
    for (let seen = 0; at < inp.value.length && seen < digits; at++) if (inp.value[at] !== ',') seen++;
    inp.setSelectionRange(at, at);
  };
  wire((R) => $$('[data-words]', R).forEach((inp) => {
    const out = $(inp.dataset.words), per = inp.dataset.per ? $(inp.dataset.per) : null;
    inp.value = group(inp.value);
    inp.addEventListener('input', () => regroup(inp));
    const upd = () => { const n = window.vmNum(inp.value); out.textContent = n ? words(n) + ' تومان' : ''; if (per) { const s = window.vmNum(($(per.dataset.size) || {}).value); per.textContent = n && s ? 'قیمت متری: ' + money(Math.round(n / s)) + ' تومان' : ''; } };
    inp.addEventListener('input', upd); upd();
  }));

  /* ── Jalali pickers ── */
  wire((R) => $$('[data-jcal]', R).forEach((el) => window.Jalali.picker(el)));

  /* ── kanban drag & drop ── */
  const board = $('[data-board]');
  if (board) {
    let drag = null;
    board.addEventListener('dragstart', (e) => { const c = e.target.closest('.kcard'); if (!c) return; drag = c; c.classList.add('drag'); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', c.dataset.id); });
    board.addEventListener('dragend', () => { if (drag) drag.classList.remove('drag'); $$('.kcol.over', board).forEach((k) => k.classList.remove('over')); });
    board.addEventListener('dragover', (e) => { const col = e.target.closest('.kcol'); if (col && drag) { e.preventDefault(); $$('.kcol.over', board).forEach((k) => k !== col && k.classList.remove('over')); col.classList.add('over'); } });
    board.addEventListener('drop', async (e) => {
      const col = e.target.closest('.kcol'); if (!col || !drag) return; e.preventDefault(); col.classList.remove('over');
      const card = drag, id = card.dataset.id, to = col.dataset.stage, from = card.closest('.kcol').dataset.stage;
      if (to === from) return;
      if (from === 'contract') { toast('قرارداد ثبت شده؛ مرحله قابل تغییر نیست', { tone: 'err' }); return; }
      if (to === 'contract') { location.href = '/cases/' + id + '/?contract=1'; return; }
      if (to === 'closed') { const d = $('#dlg-outcome'); $('form', d).action = '/cases/' + id + '/close/'; $$('[data-text="case"]', d).forEach((x) => { x.textContent = card.dataset.code; }); openDlg(d); return; }
      try {
        const js = await post('/cases/' + id + '/move/', { stage: to });
        reloadWith(js.msg, { url: '/cases/' + id + '/move/', data: { stage: js.prev } });
      } catch (er) { toast(er.message, { tone: 'err' }); }
    });
  }
  // Mobile: stage tabs instead of horizontal drag
  $$('[data-ktab]').forEach((b) => b.addEventListener('click', () => {
    $$('[data-ktab]').forEach((x) => x.classList.toggle('on', x === b));
    $$('.kcol', board).forEach((c) => c.classList.toggle('on', c.dataset.stage === b.dataset.ktab));
  }));

  /* ── calendar drag & drop (day/week) + click empty slot ── */
  const cal = $('[data-cal]');
  if (cal) {
    const H0 = +cal.dataset.h0, H1 = +cal.dataset.h1;
    let drag = null, grabY = 0;
    const minutesAt = (col, y) => { const r = col.getBoundingClientRect(); const m = H0 * 60 + (y - r.top) / r.height * (H1 - H0) * 60; return Math.max(H0 * 60, Math.min(H1 * 60 - 30, Math.round(m / 30) * 30)); };
    const isoAt = (date, m) => date + 'T' + String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
    cal.addEventListener('dragstart', (e) => { const ev = e.target.closest('.ev[data-id]'); if (!ev) return; drag = ev; grabY = e.clientY - ev.getBoundingClientRect().top; ev.classList.add('drag'); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', ev.dataset.id); });
    cal.addEventListener('dragend', () => { if (drag) drag.classList.remove('drag'); $$('.cal-col.over', cal).forEach((c) => c.classList.remove('over')); });
    cal.addEventListener('dragover', (e) => { const col = e.target.closest('.cal-col'); if (col && drag) { e.preventDefault(); $$('.cal-col.over', cal).forEach((c) => c !== col && c.classList.remove('over')); col.classList.add('over'); } });
    cal.addEventListener('drop', async (e) => {
      const col = e.target.closest('.cal-col'); if (!col || !drag) return; e.preventDefault();
      const at = isoAt(col.dataset.date, minutesAt(col, e.clientY - grabY)), id = drag.dataset.id, prev = drag.dataset.at;
      try { const js = await post('/activities/' + id + '/move/', { at }); reloadWith((drag.dataset.label || 'فعالیت') + ' ← ' + js.msg, { url: '/activities/' + id + '/move/', data: { at: prev, undo: '1' } }); }
      catch (er) { toast(er.message, { tone: 'err' }); }
    });
    cal.addEventListener('click', (e) => {
      const col = e.target.closest('.cal-col'); if (!col || e.target.closest('.ev')) return;
      const m = minutesAt(col, e.clientY), d = $('#dlg-activity'); if (!d) return;
      openDlg(d);
      const jc = $('[data-jcal]', d); if (jc && jc.jset) jc.jset(new Date(col.dataset.date + 'T00:00'));
      $('[name=hour]', d).value = String(Math.floor(m / 60)); $('[name=minute]', d).value = String(m % 60).padStart(2, '0');
      d.dispatchEvent(new Event('change'));
    });
  }

  /* ── activity dialog: quick dates/times and live summary ── */
  wire((R) => $$('[data-actdlg]', R).forEach((d) => {
    const date = $('[name=date]', d), hr = $('[name=hour]', d), mn = $('[name=minute]', d), sum = $('[data-summary]', d), jc = $('[data-jcal]', d);
    const upd = () => {
      if (!sum || !date.value) return;
      const st = ($('[name=status]:checked', d) || {}).value;
      sum.textContent = window.Jalali.label(new Date(date.value + 'T00:00')) + ' · ساعت ' + fa(String(hr.value).padStart(2, '0') + ':' + mn.value) + (st === 'done' ? ' · ثبت به‌عنوان انجام‌شده' : ' · به تقویم اضافه می‌شود');
    };
    d.addEventListener('change', upd); d.addEventListener('vm:open', upd);
    $$('[data-qd]', d).forEach((b) => b.addEventListener('click', () => { const x = new Date(); x.setHours(0, 0, 0, 0); x.setDate(x.getDate() + +b.dataset.qd); jc.jset(x); upd(); }));
    $$('[data-qt]', d).forEach((b) => b.addEventListener('click', () => { const [h, m] = b.dataset.qt.split(':'); hr.value = String(+h); mn.value = m; upd(); }));
    $$('[name=type]', d).forEach((r) => r.addEventListener('change', () => { const sms = $('[data-visit-only]', d); if (sms) sms.hidden = r.value !== 'visit' || !r.checked; }));
    upd();
  }));

  /* ── SMS dialog: template → body preview ── */
  wire((R) => $$('[data-smsdlg]', R).forEach((d) => {
    const body = $('[name=body]', d), cnt = $('[data-count]', d);
    const count = () => { if (cnt) cnt.textContent = fa(body.value.length) + ' نویسه · ' + fa(Math.max(1, Math.ceil(body.value.length / 70))) + ' پیامک'; };
    $$('[data-tpl]', d).forEach((b) => b.addEventListener('click', () => { $$('[data-tpl]', d).forEach((x) => x.classList.toggle('on', x === b)); body.value = b.dataset.body; $('[name=tpl]', d).value = b.dataset.tpl; count(); }));
    body.addEventListener('input', count); count();
  }));

  /* ── PWA ── */
  const net = $('#net-banner');
  const setNet = () => { if (net) net.hidden = navigator.onLine !== false; };
  window.addEventListener('online', () => { setNet(); toast('دوباره آنلاین شدید'); }); window.addEventListener('offline', setNet); setNet();
  let deferred = null; const pb = $('#pwa-banner');
  const dismissed = () => { try { return localStorage.getItem('vm_pwa_dismiss') === '1'; } catch (e) { return true; } };
  const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); deferred = e; if (pb && !dismissed() && window.innerWidth < 768) { pb.hidden = false; $('[data-pwa-install]', pb).hidden = false; } });
  if (pb && !standalone && !dismissed() && /iphone|ipad|ipod/i.test(navigator.userAgent) && window.innerWidth < 768) { pb.hidden = false; $('[data-pwa-text]', pb).textContent = 'برای نصب: دکمه اشتراک‌گذاری ⬆︎ و سپس «افزودن به صفحه اصلی».'; }
  if (pb) {
    $('[data-pwa-install]', pb).onclick = async () => { if (!deferred) return; deferred.prompt(); await deferred.userChoice; deferred = null; pb.hidden = true; };
    $('[data-pwa-close]', pb).onclick = () => { pb.hidden = true; try { localStorage.setItem('vm_pwa_dismiss', '1'); } catch (e) { } };
  }
  if ('serviceWorker' in navigator && location.protocol === 'https:' || location.hostname === 'localhost') {
    navigator.serviceWorker && navigator.serviceWorker.register('/sw.js').then((reg) => {
      reg.addEventListener('updatefound', () => { const w = reg.installing; w && w.addEventListener('statechange', () => { if (w.state === 'installed' && navigator.serviceWorker.controller) { const b = $('#sw-banner'); if (b) b.hidden = false; } }); });
    }).catch(() => { });
    const swr = $('[data-sw-reload]'); if (swr) swr.onclick = () => location.reload();
  }
  // Referral suggestions: [data-route] reads the fields of its form (or a fixed
  // query in data-route-query), asks /routing/suggest/ and lets the user pick a
  // consultant into the form's [name=agent] select.
  function routePanel(box) {
    const form = box.dataset.routeForm ? $(box.dataset.routeForm) : box.closest('form');
    const pick = () => form && form.querySelector('[name=agent]');
    let timer = null, auto = !(pick() && pick().value);
    const query = () => {
      if (box.dataset.routeQuery) return box.dataset.routeQuery;
      const q = new URLSearchParams(), fd = new FormData(form), skip = /^(csrfmiddlewaretoken|name|mobile|cname|cmob|oname|omob|note|desc|address|agent)$/;
      for (const k of new Set(fd.keys())) if (!skip.test(k)) q.set(k, fd.getAll(k).map(toEn).join(','));
      if (box.dataset.routeKind) q.set('kind', box.dataset.routeKind);
      return q.toString();
    };
    const mark = () => { const v = pick() && pick().value; $$('[data-agent]', box).forEach((b) => b.classList.toggle('on', b.dataset.agent === v)); };
    async function load() {
      box.setAttribute('aria-busy', 'true');
      try {
        const js = await (await fetch('/routing/suggest/?' + query(), { credentials: 'same-origin' })).json();
        if (!js.items.length) { box.innerHTML = '<span class="xs muted">' + esc(js.note || 'مشاوری با حوزه کاری این معامله فعال نیست.') + '</span>'; return; }
        box.innerHTML = (js.note ? '<span class="xs muted">' + esc(js.note) + '</span>' : '') + js.items.map((s, i) =>
          '<button type="button" class="route-opt" data-agent="' + s.id + '"><span class="row gap8"><b class="grow">' + esc(s.name) +
          (i === 0 ? ' <span class="badge plain t-green">پیشنهاد اول</span>' : '') + '</b><span class="pill acc">' + fa(s.score) + '٪</span></span>' +
          '<span class="xs muted">' + s.reasons.map(esc).join(' · ') + '</span></button>').join('');
        const p = pick();
        // Follow the best suggestion until the user picks someone themselves.
        if (p && auto && js.items[0]) p.value = String(js.items[0].id);
        mark();
      } catch (e) { box.innerHTML = '<span class="xs muted">پیشنهاد در دسترس نیست.</span>'; }
      finally { box.removeAttribute('aria-busy'); }
    }
    box.addEventListener('click', (e) => {
      const b = e.target.closest('[data-agent]'); const p = pick(); if (!b || !p) return;
      p.value = b.dataset.agent; auto = false; p.dispatchEvent(new Event('change', { bubbles: true })); mark();
    });
    if (form && !box.dataset.routeQuery) {
      const later = () => { clearTimeout(timer); timer = setTimeout(load, 450); };
      form.addEventListener('input', later); form.addEventListener('change', (e) => { if (e.target.name === 'agent') { auto = false; mark(); } else later(); });
    }
    box.routeLoad = load;
    load();
  }
  wire((R) => $$('[data-route]', R).forEach(routePanel));

  // Draws a chosen place on a Neshan map, and faintly the parts it divides into.
  // show() answers whether an outline was found, so the caller can fall back to a plain zoom.
  const outlines = (map) => {
    const css = getComputedStyle(document.documentElement);
    const main = css.getPropertyValue('--color-accent').trim() || '#2f9e5b', soft = css.getPropertyValue('--color-neutral-700').trim() || '#5d5d60';
    const PART = { area: { color: main, weight: 1.5, dashArray: '5 5', fill: false }, hood: { color: soft, weight: 1, opacity: .55, fillOpacity: 0 }, district: { color: soft, weight: 1.2, opacity: .7, fillOpacity: 0 }, city: { color: soft, weight: 1, opacity: .6, fillOpacity: 0 } };
    let layer = null, seq = 0, credited = false;
    const draw = (x, style, tip) => { const g = L.geoJSON(x.geometry, { style, interactive: tip }); if (tip) g.bindTooltip(esc(x.name), { sticky: true, direction: 'top', className: 'mline-tip' }); g.addTo(layer); };
    const show = async (query, opt = {}) => {
      const n = ++seq; let js;
      try { js = await (await fetch('/geo/shape/?' + query, { credentials: 'same-origin' })).json(); } catch (e) { return false; }
      if (n !== seq) return false;
      if (layer) { layer.remove(); layer = null; }
      if (!js.shapes || !js.shapes.length) return false;
      layer = L.layerGroup().addTo(map);
      js.parts.forEach((x) => draw(x, PART[x.level] || PART.hood, true));
      js.shapes.forEach((x) => draw(x, { color: main, weight: 2.5, fillColor: main, fillOpacity: js.parts.length ? .04 : .1 }, !js.parts.length));
      if (!credited && js.shapes.concat(js.parts).some((x) => x.source === 'osm')) {
        credited = true;
        (map.attributionControl || L.control.attribution({ prefix: false }).addTo(map)).addAttribution('<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap</a>');
      }
      if (opt.fit) map.fitBounds([[js.bounds[0], js.bounds[1]], [js.bounds[2], js.bounds[3]]], { padding: [24, 24] });
      return true;
    };
    return { show };
  };

  // Files on a Neshan map: pins, counts where they crowd, a hover card. Shared by the file list and the network.
  const fileMap = (box, pins, cfg, opts = {}) => {
  const touch=matchMedia('(hover: none)').matches;
  let m;
  try{box.hidden=false;m=new L.Map(box.id,{key:cfg.key,maptype:'neshan',poi:false,traffic:false,center:cfg.center,zoom:11})}catch(e){box.hidden=true;return}
  if(opts.ready)opts.ready();
  const card=p=>'<a class="fcard" href="'+esc(p.url)+'">'+(p.photo?'<img src="'+esc(p.photo)+'" alt="">':'')+
    '<span class="fcard-b"><span class="row gap6"><span class="xs muted grow">'+esc(p.kind)+'</span><span class="badge plain t-'+esc(p.tone)+'">'+esc(p.status)+'</span></span>'+
    '<b class="fcard-p">'+esc(p.price)+'</b><span class="fcard-t">'+esc(p.title)+'</span>'+
    '<span class="xs muted">'+esc(p.facts)+(p.region?' · '+esc(p.region):'')+'</span>'+
    '<span class="xs muted">'+esc(p.code)+' · '+esc(p.agent)+(p.approx?' · موقعیت تقریبی':'')+'</span></span></a>';
  const pop=L.popup({closeButton:false,autoPan:true,autoPanPadding:[16,16],offset:[0,-18],className:'fpop',minWidth:240,maxWidth:260});
  let timer=null,shown=null;
  const hide=()=>{timer=setTimeout(()=>{m.closePopup(pop);shown=null},220)},keep=()=>clearTimeout(timer);
  const show=(p,ll)=>{keep();shown=p;pop.setLatLng(ll).setContent(card(p)).openOn(m);const el=pop.getElement();if(el){el.onmouseenter=keep;el.onmouseleave=hide}};
  // Files close together on screen share one count, ringed by their share of sale and rent.
  // Below LABELS a lone file is a count too; from there on it shows its label, and labels need more room.
  const LABELS=14,layer=L.layerGroup().addTo(m);
  const groups=z=>{const label=z>=LABELS,gx=label?130:56,gy=label?34:56,out=[];
    pins.forEach(p=>{const at=m.project([p.lat,p.lng],z),g=out.find(x=>Math.abs(x.at.x-at.x)<gx&&Math.abs(x.at.y-at.y)<gy);
      if(g)g.items.push(p);else out.push({at,items:[p]})});
    return out};
  const countIcon=items=>{const n=items.length,sale=items.filter(p=>p.deal!=='rent').length,size=n<10?36:n<50?42:50;
    return L.divIcon({className:'fpin-w',iconSize:[0,0],html:'<span class="fclu" style="--s:'+size+'px;--sale:'+Math.round(sale/n*100)+'%"><b>'+vm.fa(n)+'</b></span>'})};
  const summary=items=>{const sale=items.filter(p=>p.deal!=='rent').length,rent=items.length-sale;
    return vm.fa(items.length)+' فایل'+(sale&&rent?' · '+vm.fa(sale)+' فروش · '+vm.fa(rent)+' اجاره':sale?' فروش':' اجاره')};
  const list=items=>'<div class="flist">'+items.map(p=>'<a href="'+esc(p.url)+'"><b>'+esc(p.price)+'</b><span class="xs muted">'+esc(p.kind)+(p.region?' · '+esc(p.region):'')+'</span></a>').join('')+'</div>';
  const one=(p,icon)=>{
    const mk=L.marker([p.lat,p.lng],{riseOnHover:true,alt:p.title,title:'',icon}).addTo(layer);
    mk.on('mouseover',()=>show(p,mk.getLatLng()));mk.on('mouseout',hide);
    // On a touch screen the first tap opens the card; the card itself is the link.
    mk.on('click',()=>{if(touch&&shown!==p)show(p,mk.getLatLng());else location.href=p.url})};
  const many=items=>{
    const box=L.latLngBounds(items.map(p=>[p.lat,p.lng])),mk=L.marker(box.getCenter(),{riseOnHover:true,alt:summary(items),title:'',icon:countIcon(items)}).addTo(layer);
    if(!touch)mk.bindTooltip(summary(items),{direction:'top',offset:[0,-20],className:'mline-tip'});
    // Files too close to ever part on screen open as a list instead of zooming on.
    mk.on('click',()=>{if(m.getBoundsZoom(box.pad(.4))>m.getZoom()&&m.getZoom()<m.getMaxZoom()&&!box.getNorthEast().equals(box.getSouthWest()))m.fitBounds(box.pad(.4));
      else{keep();shown=null;pop.setLatLng(box.getCenter()).setContent(list(items)).openOn(m)}})};
  const render=()=>{layer.clearLayers();const z=m.getZoom();
    groups(z).forEach(g=>{const p=g.items[0];
      if(g.items.length>1)many(g.items);
      else one(p,z<LABELS?countIcon(g.items):L.divIcon({className:'fpin-w',iconSize:[0,0],html:'<span class="fpin '+(p.deal==='rent'?'rent':'sale')+(p.approx?' approx':'')+'"><span>'+esc(p.label)+'</span></span>'}))})};
  m.on('zoomstart',()=>{m.closePopup(pop);shown=null});m.on('zoomend',render);
  // A chosen place wins over the pins. One after the other, not both: Leaflet drops a move made during a zoom.
  const place=opts.place;
  const fitPins=()=>{if(pins.length)m.fitBounds(L.latLngBounds(pins.map(p=>[p.lat,p.lng])).pad(0.15),{maxZoom:15})};
  if(place)vm.outlines(m).show(place,{fit:true}).then(ok=>{if(!ok)fitPins()});else fitPins();
  render();
  };

  // The photo strip of a file page and its full-screen view.
  const gallery = () => {
  const lb=document.getElementById('pd-lb');if(!lb)return;const urls=JSON.parse(document.getElementById('pd-photos').textContent);
    const img=lb.querySelector('img'),count=lb.querySelector('.pd-lb-c');let at=0;
    const go=i=>{at=(i+urls.length)%urls.length;img.src=urls[at];count.textContent=vm.fa(at+1)+' از '+vm.fa(urls.length)};
    lb.querySelectorAll('.pd-lb-n').forEach(b=>{b.hidden=urls.length<2});
    document.querySelectorAll('[data-shot]').forEach(b=>b.onclick=()=>{go(+b.dataset.shot);lb.showModal()});
    lb.onclick=e=>{const b=e.target.closest('[data-lb]');if(e.target===lb||(b&&b.dataset.lb==='close'))lb.close();else if(b)go(at+ +b.dataset.lb)};
    lb.onkeydown=e=>{if(e.key==='ArrowLeft')go(at+1);if(e.key==='ArrowRight')go(at-1)};
  };

  /* ── swap: filters and tabs without reloading the page ──
     A link or GET form inside data-swap loads its page in the background and
     puts in place every part of this page marked data-swap-part (by id).
     The server sends the whole page, so a link opened in a new tab, a reload
     or a browser without script all keep working. The page's own scripts
     (inside data-swap-scripts) run again for the new parts, and the back
     button goes back through them. */
  let swapping = null;
  const runScripts = async (doc) => {
    // a stylesheet the new page needs (Neshan's, for a map in the new part)
    doc.querySelectorAll('head link[rel=stylesheet]').forEach((l) => {
      if (!$$('link[rel=stylesheet]').some((x) => x.href === l.href)) document.head.append(document.importNode(l, true));
    });
    for (const old of doc.querySelectorAll('[data-swap-scripts] script')) {
      const type = old.getAttribute('type') || '';
      if (type && !/javascript|module/.test(type)) {
        // data the scripts read (json_script): the new values, under the same id
        const was = old.id && document.getElementById(old.id);
        if (was) was.textContent = old.textContent; else document.body.append(document.importNode(old, true));
        continue;
      }
      if (old.src && $$('script[src]').some((x) => x.src === old.src)) continue;
      const s = document.createElement('script');
      for (const a of old.attributes) s.setAttribute(a.name, a.value);
      if (old.src) await new Promise((done) => { s.onload = s.onerror = done; document.body.append(s); });
      else { s.textContent = old.textContent; document.body.append(s); s.parentNode.removeChild(s); }
    }
  };
  async function swap(url, o = {}) {
    if (swapping) swapping.abort();
    const ctl = swapping = new AbortController();
    const parts = $$('[data-swap-part]');
    parts.forEach((p) => p.setAttribute('aria-busy', 'true'));
    try {
      const r = await fetch(url, { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest', 'X-Swap': '1' }, signal: ctl.signal });
      const html = (r.headers.get('content-type') || '').includes('text/html');
      if (!r.ok || !html || new URL(r.url).pathname !== new URL(url, location.href).pathname) { location.href = url; return; }
      const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
      const fresh = parts.map((p) => doc.getElementById(p.id));
      if (fresh.some((x) => !x)) { location.href = url; return; }
      if (o.push !== false) history.pushState({ swap: true }, '', r.url);
      document.title = doc.title;
      parts.forEach((p, i) => {
        const n = document.importNode(fresh[i], true);
        n.classList.remove('anim');
        // what the user opened or closed (the filters on a phone) stays that way
        $$('details[id]', p).forEach((d) => { const m = n.querySelector('#' + CSS.escape(d.id)); if (m) m.open = d.open; });
        p.replaceWith(n);
        wired.forEach((fn) => fn(n));
      });
      closePop();
      await runScripts(doc);
      document.dispatchEvent(new CustomEvent('vm:swapped', { detail: { url: r.url } }));
    } catch (e) {
      if (e.name !== 'AbortError') location.href = url;
    } finally {
      if (swapping === ctl) { swapping = null; $$('[data-swap-part]').forEach((p) => p.removeAttribute('aria-busy')); }
    }
  }
  const plainClick = (e) => !(e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey);
  document.addEventListener('click', (e) => {
    const a = e.target.closest('a[href]');
    if (!a || !plainClick(e) || a.target || a.hasAttribute('download') || !a.closest('[data-swap]') || a.closest('[data-swap-off]')) return;
    const u = new URL(a.href, location.href);
    if (u.origin !== location.origin || u.pathname !== location.pathname) return;
    e.preventDefault();
    swap(u.href);
  });
  document.addEventListener('submit', (e) => {
    const f = e.target;
    if (e.defaultPrevented || (f.getAttribute('method') || 'get').toLowerCase() !== 'get' || !f.closest('[data-swap]')) return;
    e.preventDefault();
    const u = new URL(f.getAttribute('action') || location.href, location.href);
    u.search = new URLSearchParams(new FormData(f)).toString();
    swap(u.href);
  });
  if ($('[data-swap-part]')) {
    history.replaceState({ swap: true }, '', location.href);
    window.addEventListener('popstate', (e) => { if (e.state && e.state.swap) swap(location.href, { push: false }); });
  }

  /* ── sidebar: fold to icons (wide screens), with the label on hover ── */
  const root = document.documentElement;
  const fold = $('[data-side-fold]');
  const tip = $('#side-tip');
  const isMini = () => root.classList.contains('side-mini') && window.innerWidth >= 1200;
  function syncFold() {
    if (!fold) return;
    const mini = root.classList.contains('side-mini');
    const label = mini ? 'باز کردن منو' : 'جمع کردن منو';
    fold.setAttribute('aria-expanded', String(!mini));
    fold.setAttribute('aria-label', label);
    fold.dataset.tip = label;
  }
  if (fold) {
    syncFold();
    fold.addEventListener('click', () => {
      const mini = root.classList.toggle('side-mini');
      try { localStorage.setItem('vm-side', mini ? 'mini' : 'full'); } catch (e) { /* private mode */ }
      syncFold();
      if (tip) tip.hidden = true;
    });
  }
  if (tip) {
    const showTip = (el) => {
      if (!isMini()) return;
      const r = el.getBoundingClientRect();
      const side = el.closest('.side').getBoundingClientRect();
      tip.textContent = el.dataset.tip;
      tip.style.left = (side.left - 10) + 'px';
      tip.style.top = (r.top + r.height / 2) + 'px';
      tip.hidden = false;
    };
    const hideTip = () => { tip.hidden = true; };
    const target = (e) => e.target.closest && e.target.closest('.side [data-tip]');
    document.addEventListener('mouseover', (e) => { const el = target(e); if (el) showTip(el); });
    document.addEventListener('mouseout', (e) => { const el = target(e); if (el && !el.contains(e.relatedTarget)) hideTip(); });
    document.addEventListener('focusin', (e) => { const el = target(e); if (el && el.matches(':focus-visible')) showTip(el); else hideTip(); });
    document.addEventListener('focusout', (e) => { if (target(e)) hideTip(); });
    window.addEventListener('scroll', hideTip, { passive: true });
    $('.side nav') && $('.side nav').addEventListener('scroll', hideTip, { passive: true });
  }

  /* ── live updates: open pages ask /live/ every few seconds while visible ── */
  (function live() {
    const body = document.body;
    if (!body.dataset.live) return;
    let v = +body.dataset.live, last = +body.dataset.liveN || 0, timer = 0, fails = 0, offered = false;
    const EVERY = 5000, HIDDEN = 60000;
    const setBadge = (host, n, cls, label) => {
      if (!host) return;
      let b = host.querySelector('.' + cls);
      if (!n) { if (b) b.remove(); return; }
      if (!b) { b = document.createElement(cls === 'bnav-dot' ? 'i' : 'span'); b.className = cls; host.append(b); }
      if (cls !== 'bnav-dot') b.textContent = fa(n);
      b.setAttribute('aria-label', fa(n) + ' ' + label);
    };
    const offer = () => {
      if (offered || $('[data-live-bar]')) return;
      offered = true;
      const bar = document.createElement('div');
      bar.className = 'toast'; bar.setAttribute('data-live-bar', ''); bar.setAttribute('role', 'status');
      bar.innerHTML = '<span class="grow">تغییرات تازه‌ای ثبت شده است</span><button class="act">به‌روزرسانی</button><button class="x" aria-label="بستن">✕</button>';
      bar.querySelector('.act').onclick = () => location.reload();
      bar.querySelector('.x').onclick = () => bar.remove();
      box.append(bar);
    };
    async function tick() {
      timer = 0;
      if (document.hidden) return schedule(HIDDEN);
      let js;
      try {
        const r = await fetch('/live/?v=' + v + '&n=' + last, { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json' } });
        if (r.redirected || !r.ok || !(r.headers.get('content-type') || '').includes('json')) {
          if (r.status === 401 || r.redirected) return;   // signed out: the next click shows the sign-in page
          throw new Error(r.status);
        }
        js = await r.json(); fails = 0;
      } catch (e) { fails++; return schedule(Math.min(EVERY * 2 ** fails, HIDDEN)); }
      if (!js.same) {
        const c = js.counts || {};
        const bell = $('[data-notifs]');
        setBadge(bell, c.unread, 'badge-n', 'اعلان تازه');
        $$('.side nav a[data-nav]').forEach((a) => setBadge(a, c[a.dataset.nav], 'bd', 'مورد تازه'));
        setBadge($('.bnav [data-nav=more]'), c.more, 'bnav-dot', 'مورد تازه');
        (js.notifs || []).reverse().forEach((n) => toast(n.text, n.url ? { act: () => { location.href = n.url; }, label: 'مشاهده', ms: 8000, tone: n.tone === 'danger' ? 'err' : '' } : { ms: 8000 }));
        last = js.last || last;
        // list pages (/, /leads/, /files/, …) offer a reload; a form being filled is never reloaded
        if (Date.now() > quietUntil && location.pathname.split('/').filter(Boolean).length <= 1 && !$('main form :focus')) offer();
        v = js.v;
      }
      schedule(EVERY);
    }
    function schedule(ms) { clearTimeout(timer); timer = setTimeout(tick, ms); }
    document.addEventListener('visibilitychange', () => { if (!document.hidden) schedule(300); });
    schedule(1000);
  })();

  window.vm = { post, toast, fa, toEn, esc, openDlg, reloadWith, routePanel, outlines, fileMap, gallery, swap };
})();
