/* Searchable single choice on top of a native <select data-combo>.

   The select stays in the form (it is what gets submitted) and is only hidden;
   this script puts a text box and a list in front of it. Options may carry
   data-sub, a second line shown on the left (a masked mobile, for instance);
   its visible digits are searchable too, so «۰۹۱۲» or «۴۵۵» find a contact
   without the full number ever being in the page.

   Setting select.value from script and firing «change» updates the box. */
(function () {
  const FA = '۰۱۲۳۴۵۶۷۸۹', AR = '٠١٢٣٤٥٦٧٨٩';
  const norm = s => String(s || '')
    .replace(/[۰-۹]/g, d => FA.indexOf(d)).replace(/[٠-٩]/g, d => AR.indexOf(d))
    .replace(/ي/g, 'ی').replace(/ك/g, 'ک').replace(/[‌‏‎]/g, '')
    .replace(/\s+/g, ' ').trim().toLowerCase();
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const LIMIT = 60;
  let seq = 0;

  function enhance(sel) {
    if (sel.dataset.comboReady) return;
    sel.dataset.comboReady = '1';
    const id = 'cb' + (++seq);
    const items = [...sel.options].filter(o => o.value).map(o => {
      const sub = o.dataset.sub || '';
      return { value: o.value, name: o.textContent.trim(), sub, key: norm(o.textContent), digits: norm(sub).replace(/\D/g, '') };
    });

    const box = document.createElement('div');
    box.className = 'cb';
    box.innerHTML =
      '<div class="cb-field">' +
        '<svg class="ic cb-search" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM21 21l-4.3-4.3"/></svg>' +
        '<input class="input cb-input" type="text" autocomplete="off" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="' + id + '-list">' +
        '<span class="cb-sub ltr" aria-hidden="true"></span>' +
        '<button type="button" class="cb-clear" aria-label="پاک کردن انتخاب" hidden><svg class="ic" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>' +
        '<svg class="ic cb-caret" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>' +
      '</div>' +
      '<div class="cb-pop" hidden><div class="cb-list" role="listbox" id="' + id + '-list"></div><div class="cb-foot"></div></div>';
    sel.before(box);
    sel.classList.add('cb-native');
    sel.tabIndex = -1;
    sel.setAttribute('aria-hidden', 'true');

    const input = box.querySelector('.cb-input');
    const subEl = box.querySelector('.cb-sub');
    const clear = box.querySelector('.cb-clear');
    const pop = box.querySelector('.cb-pop');
    const list = box.querySelector('.cb-list');
    const foot = box.querySelector('.cb-foot');
    const label = sel.id && document.querySelector('label[for="' + sel.id + '"]');
    if (label) { input.id = sel.id + '-q'; label.htmlFor = input.id; }
    input.placeholder = sel.dataset.comboPlaceholder || 'جستجوی نام یا شماره…';

    let shown = [], active = -1;
    const current = () => items.find(x => x.value === sel.value);

    function sync() {
      const c = current();
      input.value = c ? c.name : '';
      subEl.textContent = c ? c.sub : '';
      clear.hidden = !c;
      box.classList.toggle('has-val', !!c);
    }

    function filter(q) {
      const n = norm(q);
      if (!n) return items;
      const words = n.replace(/\d/g, ' ').split(' ').filter(Boolean);
      const digits = n.replace(/\D/g, '');
      return items.filter(x => {
        if (words.length && !words.every(w => x.key.includes(w))) return false;
        if (!digits) return true;
        // a full number is matched on the parts the user may see: its first and last four digits
        if (digits.length === 11) return x.digits === digits.slice(0, 4) + digits.slice(-4);
        return x.digits.includes(digits);
      });
    }

    function mark(text, q) {
      const words = norm(q).replace(/\d/g, ' ').split(' ').filter(Boolean);
      let out = esc(text);
      words.forEach(w => {
        const i = norm(text).indexOf(w);
        if (i < 0) return;
        out = esc(text.slice(0, i)) + '<mark>' + esc(text.slice(i, i + w.length)) + '</mark>' + esc(text.slice(i + w.length));
      });
      return out;
    }

    function render(q) {
      const all = filter(q);
      shown = all.slice(0, LIMIT);
      active = shown.findIndex(x => x.value === sel.value);
      if (active < 0 && q) active = 0;
      list.innerHTML = shown.map((x, i) =>
        '<div class="cb-opt' + (i === active ? ' on' : '') + (x.value === sel.value ? ' sel' : '') + '" role="option" id="' + id + '-o' + i + '" data-i="' + i + '" aria-selected="' + (x.value === sel.value) + '">' +
          '<span class="cb-av" aria-hidden="true">' + esc(x.name.charAt(0)) + '</span>' +
          '<span class="cb-name">' + mark(x.name, q) + '</span>' +
          (x.sub ? '<span class="cb-mob ltr">' + esc(x.sub) + '</span>' : '') +
        '</div>').join('') ||
        '<div class="cb-empty">' + esc(sel.dataset.comboEmpty || 'موردی پیدا نشد') + '</div>';
      foot.textContent = all.length > LIMIT ? 'نمایش ' + fa(LIMIT) + ' مورد از ' + fa(all.length) + '؛ برای دیدن بقیه جستجو کنید' : (q && all.length ? fa(all.length) + ' نتیجه' : '');
      foot.hidden = !foot.textContent;
      input.setAttribute('aria-activedescendant', active >= 0 ? id + '-o' + active : '');
      scrollActive();
    }
    const fa = n => String(n).replace(/\d/g, d => FA[d]);

    function scrollActive() {
      const el = list.querySelector('.cb-opt.on');
      if (el) el.scrollIntoView({ block: 'nearest' });
    }

    function open(q) {
      if (!pop.hidden) return render(q);
      pop.hidden = false;
      box.classList.add('open');
      input.setAttribute('aria-expanded', 'true');
      render(q);
    }

    function close() {
      if (pop.hidden) return;
      pop.hidden = true;
      box.classList.remove('open');
      input.setAttribute('aria-expanded', 'false');
      sync();
    }

    function choose(i) {
      const x = shown[i];
      if (!x) return;
      sel.value = x.value;
      sel.dispatchEvent(new Event('change', { bubbles: true }));
      close();
    }

    input.addEventListener('focus', () => { input.select(); open(''); });
    input.addEventListener('click', () => open(box.classList.contains('typed') ? input.value : ''));
    input.addEventListener('input', () => { box.classList.add('typed'); subEl.textContent = ''; open(input.value); });
    input.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (pop.hidden) return open('');
        const n = shown.length;
        if (!n) return;
        active = (active + (e.key === 'ArrowDown' ? 1 : -1) + n) % n;
        list.querySelectorAll('.cb-opt').forEach((el, i) => el.classList.toggle('on', i === active));
        input.setAttribute('aria-activedescendant', id + '-o' + active);
        scrollActive();
      } else if (e.key === 'Enter') {
        if (!pop.hidden) { e.preventDefault(); choose(active); }
      } else if (e.key === 'Escape') {
        if (!pop.hidden) { e.preventDefault(); close(); }
      } else if (e.key === 'Tab') {
        close();
      }
    });
    list.addEventListener('mousedown', e => e.preventDefault());  // keep focus in the box
    list.addEventListener('click', e => { const o = e.target.closest('.cb-opt'); if (o) choose(+o.dataset.i); });
    list.addEventListener('mousemove', e => {
      const o = e.target.closest('.cb-opt');
      if (!o || +o.dataset.i === active) return;
      active = +o.dataset.i;
      list.querySelectorAll('.cb-opt').forEach((el, i) => el.classList.toggle('on', i === active));
    });
    clear.addEventListener('click', () => {
      sel.value = '';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
      input.focus();
    });
    box.querySelector('.cb-caret').addEventListener('mousedown', e => { e.preventDefault(); pop.hidden ? input.focus() : close(); });
    document.addEventListener('mousedown', e => { if (!box.contains(e.target)) close(); });
    input.addEventListener('blur', () => setTimeout(() => { if (!box.contains(document.activeElement)) { box.classList.remove('typed'); close(); } }, 0));
    sel.addEventListener('change', sync);
    sync();
  }

  function scan(root) { (root || document).querySelectorAll('select[data-combo]').forEach(enhance); }
  scan();
  document.addEventListener('vm:swapped', () => scan());
  window.vmCombo = { scan };
})();
