/* District and neighborhood picker for one city (فایل متقاضی).

   Markup: an element with [data-region-picker]; the script fills it.
   Sends what it always did, as hidden inputs: dists (a whole district, or the
   district of picked neighborhoods) and hoods. Choosing nothing means the whole
   city; a district without picked neighborhoods means all of it.

     const rp = vmRegionPicker(el, {dists: [...ids], hoods: [...ids]});
     rp.setCity(cityFromTree);   // {dists: [{id, name, hoods}], hoods: [...loose]}
*/
(function () {
  const FA = '۰۱۲۳۴۵۶۷۸۹';
  const fa = n => String(n).replace(/\d/g, d => FA[d]);
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const norm = s => String(s || '').replace(/[۰-۹]/g, d => FA.indexOf(d)).replace(/ي/g, 'ی').replace(/ك/g, 'ک')
    .replace(/[‌\s]+/g, ' ').trim().toLowerCase();
  const ICON = {
    search: 'M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM21 21l-4.3-4.3',
    caret: 'M6 9l6 6 6-6',
    x: 'M6 6l12 12M18 6L6 18',
    pin: 'M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21zM12 12a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z',
  };
  const svg = (k, s) => '<svg class="ic" width="' + s + '" height="' + s + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + ICON[k] + '"/></svg>';

  window.vmRegionPicker = function (root, init) {
    const dists = new Set((init.dists || []).map(String));
    const hoods = new Set((init.hoods || []).map(String));
    const open = new Set();
    let city = null, q = '';

    root.classList.add('rp');
    root.innerHTML =
      '<div class="rp-bar">' +
        '<label class="rp-search">' + svg('search', 18) + '<input type="search" class="input" placeholder="جستجوی منطقه یا محله…" aria-label="جستجوی منطقه یا محله" autocomplete="off"></label>' +
        '<button type="button" class="btn btn-ghost btn-sm rp-clear" hidden>' + svg('x', 16) + ' پاک کردن انتخاب‌ها</button>' +
      '</div>' +
      '<div class="rp-picked" aria-live="polite"></div>' +
      '<div class="rp-list" role="group" aria-label="منطقه‌ها و محله‌ها"></div>' +
      '<div class="rp-out" hidden></div>';
    const search = root.querySelector('.rp-search input');
    const clearBtn = root.querySelector('.rp-clear');
    const picked = root.querySelector('.rp-picked');
    const list = root.querySelector('.rp-list');
    const out = root.querySelector('.rp-out');
    const summaryEl = root.closest('.field') && root.closest('.field').querySelector('[data-rp-summary]');

    const groups = () => {
      if (!city) return [];
      const g = city.dists.map(d => ({ id: String(d.id), name: d.name, hoods: d.hoods, dist: true }));
      if (city.hoods.length) g.push({ id: 'loose', name: city.dists.length ? 'سایر محله‌ها' : 'محله‌ها', hoods: city.hoods, dist: false });
      return g;
    };
    const pickedIn = g => g.hoods.filter(h => hoods.has(String(h.id)));
    const state = g => {
      if (!g.dist) return pickedIn(g).length ? 'some' : 'none';
      if (!dists.has(g.id)) return 'none';
      return pickedIn(g).length ? 'some' : 'all';
    };

    function summary() {
      const gs = groups();
      const whole = gs.filter(g => state(g) === 'all').length;
      const nh = gs.reduce((n, g) => n + pickedIn(g).length, 0);
      if (!whole && !nh) return 'کل شهر';
      return [whole ? fa(whole) + ' منطقه کامل' : '', nh ? fa(nh) + ' محله' : ''].filter(Boolean).join(' · ');
    }

    function write() {
      const gs = groups();
      const known = new Set(gs.filter(g => g.dist).map(g => g.id));
      [...dists].forEach(id => { if (!known.has(id)) dists.delete(id); });
      out.innerHTML = [...dists].map(id => '<input type="hidden" name="dists" value="' + esc(id) + '">').join('') +
        [...hoods].map(id => '<input type="hidden" name="hoods" value="' + esc(id) + '">').join('');
      out.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function renderPicked() {
      const chips = [];
      groups().forEach(g => {
        if (state(g) === 'all') chips.push({ k: 'd', id: g.id, label: g.name, sub: 'کل منطقه' });
        pickedIn(g).forEach(h => chips.push({ k: 'h', id: String(h.id), label: h.name, sub: g.dist ? g.name : '' }));
      });
      picked.hidden = !chips.length;
      picked.innerHTML = chips.map(c =>
        '<span class="rp-chip' + (c.k === 'd' ? ' whole' : '') + '">' + (c.k === 'd' ? svg('pin', 14) : '') +
          '<b>' + esc(c.label) + '</b>' + (c.sub ? '<span>' + esc(c.sub) + '</span>' : '') +
          '<button type="button" data-rm="' + c.k + ':' + esc(c.id) + '" aria-label="حذف ' + esc(c.label) + '">' + svg('x', 12) + '</button></span>').join('');
      clearBtn.hidden = !chips.length;
      if (summaryEl) { summaryEl.textContent = summary(); summaryEl.classList.toggle('on', chips.length > 0); }
    }

    function renderList() {
      const n = norm(q);
      const gs = groups();
      const html = gs.map(g => {
        const gMatch = n && norm(g.name).includes(n);
        const hs = n && !gMatch ? g.hoods.filter(h => norm(h.name).includes(n)) : g.hoods;
        if (n && !gMatch && !hs.length) return '';
        const st = state(g), cnt = pickedIn(g).length;
        const isOpen = open.has(g.id) || (n && !gMatch) || (!g.dist && gs.length === 1);
        const meta = st === 'all' ? '<span class="rp-meta on">کل منطقه</span>'
          : cnt ? '<span class="rp-meta on">' + fa(cnt) + ' از ' + fa(g.hoods.length) + ' محله</span>'
          : '<span class="rp-meta">' + fa(g.hoods.length) + ' محله</span>';
        return '<div class="rp-g' + (isOpen ? ' open' : '') + (st !== 'none' ? ' has' : '') + '" data-g="' + esc(g.id) + '">' +
          '<div class="rp-gh">' +
            (g.dist
              ? '<label class="rp-box"><input type="checkbox" data-d="' + esc(g.id) + '"' + (st === 'all' ? ' checked' : '') + (st === 'some' ? ' data-mixed' : '') + '><b>' + esc(g.name) + '</b></label>'
              : '<span class="rp-box plain"><b>' + esc(g.name) + '</b></span>') +
            meta +
            (g.hoods.length ? '<button type="button" class="rp-tog" data-tog="' + esc(g.id) + '" aria-expanded="' + isOpen + '" aria-label="محله‌های ' + esc(g.name) + '">' + svg('caret', 18) + '</button>' : '') +
          '</div>' +
          (isOpen && hs.length ? '<div class="rp-hoods">' + hs.map(h =>
            '<label class="rp-h"><input type="checkbox" data-h="' + h.id + '" data-of="' + esc(g.id) + '"' + (hoods.has(String(h.id)) ? ' checked' : '') + '><span>' + esc(h.name) + '</span></label>').join('') + '</div>' : '') +
        '</div>';
      }).join('');
      list.innerHTML = html || '<div class="rp-empty">منطقه یا محله‌ای با «' + esc(q) + '» پیدا نشد.</div>';
      list.querySelectorAll('[data-mixed]').forEach(i => { i.indeterminate = true; });
    }

    function render() { renderPicked(); renderList(); }
    function changed() { write(); render(); }

    function toggleDist(id, on) {
      const g = groups().find(x => x.id === id);
      if (on) { dists.add(id); } else { dists.delete(id); if (g) g.hoods.forEach(h => hoods.delete(String(h.id))); }
      changed();
    }

    function toggleHood(id, of, on) {
      const g = groups().find(x => x.id === of);
      if (on) { hoods.add(id); if (g && g.dist) dists.add(of); }
      else {
        hoods.delete(id);
        // the last neighborhood of a district going away takes the district with it
        if (g && g.dist && !pickedIn(g).length) dists.delete(of);
      }
      changed();
    }

    list.addEventListener('change', e => {
      const t = e.target;
      if (t.dataset.d) {
        // a half-picked district clicked: clear it, the same as unticking a full one
        const wasSome = t.hasAttribute('data-mixed');
        toggleDist(t.dataset.d, wasSome ? false : t.checked);
      } else if (t.dataset.h) {
        toggleHood(t.dataset.h, t.dataset.of, t.checked);
      }
    });
    list.addEventListener('click', e => {
      const b = e.target.closest('[data-tog]');
      if (!b) return;
      const id = b.dataset.tog;
      open.has(id) ? open.delete(id) : open.add(id);
      renderList();
      const again = list.querySelector('[data-tog="' + id + '"]');
      if (again) again.focus();
    });
    picked.addEventListener('click', e => {
      const b = e.target.closest('[data-rm]');
      if (!b) return;
      const [k, id] = b.dataset.rm.split(':');
      if (k === 'd') toggleDist(id, false);
      else { const g = groups().find(x => x.hoods.some(h => String(h.id) === id)); toggleHood(id, g ? g.id : '', false); }
    });
    clearBtn.addEventListener('click', () => { dists.clear(); hoods.clear(); changed(); });
    // typing a search is not a change of the form (the referral suggestion listens for those)
    search.addEventListener('input', e => { e.stopPropagation(); q = search.value; renderList(); });
    search.addEventListener('keydown', e => { if (e.key === 'Enter') e.preventDefault(); });

    return {
      setCity(c, keep) {
        city = c || null;
        if (!keep) { dists.clear(); hoods.clear(); open.clear(); }
        q = ''; search.value = '';
        // open the districts that already hold a choice
        groups().forEach(g => { if (pickedIn(g).length) open.add(g.id); });
        write(); render();
      },
    };
  };
})();
