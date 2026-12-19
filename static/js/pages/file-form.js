/* Property file form (فرم فایل ملک): six steps in one <form id="pf">.

   Saved location: data-* on [data-loc-init] (prov, city, dist, hood, distName, hoodName).
   Server data (json_script):
     #pf-err      field → error message; steps with errors are flagged
     #loc-tree    province → city → district → neighborhood tree
     #neshan-cfg  Neshan map config (only when the map is enabled)

   Photos, number steppers and the description counter are separate components
   (static/js/components/*). */
(function (vm) {
  const form = document.getElementById('pf');
  if (!form) return;

  const readJSON = id => { const el = document.getElementById(id); return el ? JSON.parse(el.textContent) : null; };
  const $ = sel => form.querySelector(sel);
  const $$ = sel => [...form.querySelectorAll(sel)];
  const fa = n => (vm.fa ? vm.fa(n) : String(n));
  const isWide = () => window.innerWidth >= 768;

  /* ── steps ── */
  // which step holds each field, so a step with a server error is flagged
  const FIELD_STEP = { owner: 0, oname: 0, omob: 0, src_url: 0, size: 1, rooms: 1, year: 1, city: 2, hood: 2, map: 2, address: 2,
    price: 3, floor_price: 3, deposit: 3, vis: 5 };
  const MAP_STEP = 2;
  const panes = $$('[data-pane]');
  const stepTabs = $$('[data-step]');
  const stepInput = $('[name=step]');
  const prevBtn = $('[data-prev]');
  const nextBtn = $('[data-next]');
  const publishBtn = $('[data-publish]');
  const saveLastBtn = $('[data-save-last]');
  const badSteps = new Set(Object.keys(readJSON('pf-err') || {}).map(k => FIELD_STEP[k]));
  let current = +stepInput.value || 0;
  let onMapStep = null;  // set by the Neshan map once it can be shown

  const isLast = () => current === panes.length - 1;

  function syncFinalActions() {
    if (!publishBtn || !saveLastBtn) return;
    saveLastBtn.hidden = !isLast() || !publishBtn.hidden;
  }

  function syncProgress() {
    const pct = Math.round((current + 1) / panes.length * 100);
    const bar = $('[data-progress]');
    const label = $('[data-progress-n]');
    if (bar) bar.style.width = pct + '%';
    if (label) label.textContent = fa(pct) + '٪';
  }

  function show(i) {
    current = Math.max(0, Math.min(panes.length - 1, i));
    stepInput.value = current;
    panes.forEach((pane, j) => { pane.hidden = j !== current; });
    stepTabs.forEach((tab, j) => {
      tab.classList.toggle('on', j === current);
      tab.classList.toggle('done', j < current);
      tab.classList.toggle('bad', badSteps.has(j));
      tab.setAttribute('aria-selected', j === current);
    });
    prevBtn.disabled = current === 0;
    nextBtn.hidden = isLast();
    syncProgress();
    syncFinalActions();
    if (current === MAP_STEP && onMapStep) onMapStep();
    if (!isWide()) window.scrollTo({ top: 0 });
  }

  /* ── required fields per step: the same rules as form_errors() on the server ── */
  const val = name => { const el = $(`[name=${name}]`); return el ? String(el.value || '').trim() : ''; };
  const num = name => +vm.toEn(val(name)).replace(/\D/g, '') || 0;
  const picked = name => !!$(`[name=${name}]:checked`);

  const RULES = [
    () => {  // owner
      const e = {};
      if (checked('owner_mode') === 'pick') {
        if (!val('owner')) e.owner = 'مالک را انتخاب کنید';
      } else {
        if (!val('oname')) e.oname = 'نام مالک را وارد کنید';
        if (!/^09\d{9}$/.test(vm.toEn(val('omob')))) e.omob = 'موبایل ۱۱ رقمی و با ۰۹ شروع شود';
      }
      if (val('src_url') && !/^https?:\/\//.test(val('src_url'))) e.src_url = 'لینک آگهی باید با https:// شروع شود';
      return e;
    },
    () => {  // specs
      const e = {};
      if (!picked('utype')) e.utype = 'کاربری را انتخاب کنید';
      if (!picked('etype')) e.etype = 'نوع ملک را انتخاب کنید';
      const size = num('size');
      if (size < 15 || size > 5000) e.size = 'متراژ بین ۱۵ تا ۵۰۰۰ متر';
      if (val('rooms') === '') e.rooms = 'تعداد خواب را وارد کنید';
      const year = num('year');
      if (val('year') && (year < 1300 || year > 1410)) e.year = 'سال ساخت شمسی، مثلاً ۱۳۹۸';
      return e;
    },
    () => {  // location
      const e = {};
      if (!val('city')) e.city = 'استان و شهر را انتخاب کنید';
      const hood = select('hood');
      if (val('city') && hood && !hood.disabled && hood.options.length > 1 && !hood.value) e.hood = 'محله را انتخاب کنید';
      if (!(val('lat') && val('lng')) && !(val('x') && val('y'))) e.x = 'نقطه ملک را روی نقشه انتخاب کنید';
      if (val('address').length < 8) e.address = 'آدرس دقیق را کامل‌تر بنویسید';
      return e;
    },
    () => {  // price
      const e = {};
      if (checked('deal') === 'sale') {
        if (num('price') < 1e8) e.price = 'قیمت اعلامی را به تومان وارد کنید';
        if (val('floor_price') && num('floor_price') > num('price')) e.floor_price = 'کف قیمت نباید از قیمت اعلامی بیشتر باشد';
      } else if (num('deposit') < 1e6 && num('rent') < 1e5) {
        e.deposit = 'ودیعه یا اجاره را وارد کنید';
      }
      return e;
    },
    () => ({}),  // photos: optional
    () => (picked('vis') ? {} : { vis: 'سطح دید را انتخاب کنید' }),
  ];

  const fieldOf = name => { const el = $(`[name=${name}]`); return el && el.closest('.field'); };

  function clearErrors(pane) {
    pane.querySelectorAll('[data-cerr]').forEach(x => x.remove());
    pane.querySelectorAll('.field.has-err').forEach(f => { if (!f.querySelector('.err')) f.classList.remove('has-err'); });
  }

  function showErrors(i, errs) {
    clearErrors(panes[i]);
    let first = null;
    Object.entries(errs).forEach(([name, msg]) => {
      const f = fieldOf(name);
      if (!f) return;
      f.querySelectorAll('.err').forEach(x => x.remove());  // a stale server message
      f.classList.add('has-err');
      const s = document.createElement('span');
      s.className = 'err'; s.dataset.cerr = ''; s.textContent = msg;
      f.appendChild(s);
      first = first || f;
    });
    return first;
  }

  // the field's message goes as soon as the user touches it
  panes.forEach(pane => {
    const drop = e => {
      const f = e.target.closest('.field.has-err');
      if (!f) return;
      f.querySelectorAll('.err').forEach(x => x.remove());
      f.classList.remove('has-err');
    };
    pane.addEventListener('input', drop);
    pane.addEventListener('change', drop);
  });
  // the map writes its hidden inputs from script, so it says so with an event
  form.addEventListener('vm:point', () => { const f = fieldOf('x'); if (f) { f.querySelectorAll('.err').forEach(x => x.remove()); f.classList.remove('has-err'); } });

  // Forward moves pass through every step on the way; the first one with a gap stops it.
  function go(target) {
    if (target <= current) return show(target);
    for (let i = current; i < target; i++) {
      const errs = RULES[i] ? RULES[i]() : {};
      if (Object.keys(errs).length) {
        badSteps.add(i);
        if (i !== current) show(i);
        else stepTabs[i] && stepTabs[i].classList.add('bad');
        const f = showErrors(i, errs);
        if (f) {
          f.scrollIntoView({ behavior: 'smooth', block: 'center' });
          const input = f.querySelector('input:not([type=hidden]),select,textarea');
          if (input) input.focus({ preventScroll: true });
        }
        if (window.toast) toast('فیلدهای الزامی این مرحله را کامل کنید', { tone: 'err' });
        return;
      }
      badSteps.delete(i);
    }
    show(target);
  }

  stepTabs.forEach((tab, i) => tab.addEventListener('click', () => go(i)));
  prevBtn.addEventListener('click', () => show(current - 1));
  nextBtn.addEventListener('click', () => go(current + 1));

  /* ── toggles: owner mode, deal type, visibility ── */
  const checked = name => ($(`[name=${name}]:checked`) || {}).value;

  function bindToggle(name, sync) {
    $$(`[name=${name}]`).forEach(r => r.addEventListener('change', sync));
    sync();
  }

  const syncOwnerMode = () => $$('[data-mode]').forEach(x => { x.hidden = x.dataset.mode !== checked('owner_mode'); });
  bindToggle('owner_mode', syncOwnerMode);
  document.addEventListener('vm:use-contact', e => {
    $('[name=owner_mode][value=pick]').checked = true;
    $('[name=owner]').value = e.detail.id;
    $('[name=owner]').dispatchEvent(new Event('change', { bubbles: true }));
    syncOwnerMode();
    if (window.toast) toast('مخاطب «' + e.detail.name + '» انتخاب شد');
  });

  bindToggle('deal', () => $$('[data-deal]').forEach(x => { x.hidden = x.dataset.deal !== checked('deal'); }));
  bindToggle('vis', () => { publishBtn.hidden = checked('vis') !== 'public'; syncFinalActions(); });

  /* ── location: cascading selects ── */
  const tree = readJSON('loc-tree') || [];
  const init = ($('[data-loc-init]') || {}).dataset || {};
  const select = level => $(`[data-loc=${level}]`);
  const byId = (items, id) => items.find(x => String(x.id) === String(id));
  const province = () => byId(tree, select('prov').value);
  const city = () => byId((province() || { cities: [] }).cities, select('city').value);
  const district = () => byId((city() || { dists: [] }).dists, select('dist').value);
  // A neighborhood is offered under its district; without one, the city's own list applies.
  const neighborhoods = () => { const d = district(); return d ? d.hoods : (city() || { hoods: [] }).hoods; };
  const locNote = document.getElementById('loc-note');

  // `name`: a value that is not a choice in this city yet (learned from the map) is still shown
  function fill(sel, items, placeholder, value, name) {
    const known = items.some(x => String(x.id) === String(value));
    sel.innerHTML = '<option value="">' + placeholder + '</option>'
      + items.map(x => '<option value="' + x.id + '"' + (String(x.id) === String(value) ? ' selected' : '') + '>' + vm.esc(x.name) + '</option>').join('')
      + (name && !known ? '<option value="' + vm.esc(value || '') + '" selected>' + vm.esc(name) + '</option>' : '');
    sel.disabled = !items.length;
  }

  function syncLocNote() {
    const c = city();
    locNote.hidden = !c || !select('hood').disabled || select('hood').selectedIndex > 0 || select('dist').selectedIndex > 0 || (c.dists.length > 0 && !district());
  }

  const fillCities = value => fill(select('city'), (province() || { cities: [] }).cities, 'شهر', value);
  const fillDistricts = (value, name) => fill(select('dist'), (city() || { dists: [] }).dists, 'منطقه', value, name);
  const fillNeighborhoods = (value, name) => fill(select('hood'), neighborhoods(), 'محله', value, name);

  fill(select('prov'), tree, 'استان', init.prov);
  fillCities(init.city);
  fillDistricts(init.dist, init.distName);
  fillNeighborhoods(init.hood, init.hoodName);
  syncLocNote();
  select('prov').addEventListener('change', () => { fillCities(''); fill(select('dist'), [], 'منطقه', ''); fill(select('hood'), [], 'محله', ''); syncLocNote(); });
  select('city').addEventListener('change', () => { fillDistricts(''); fillNeighborhoods(''); syncLocNote(); });
  select('dist').addEventListener('change', () => { fillNeighborhoods(''); syncLocNote(); });

  /* ── map point: schematic picker (fallback) ── */
  const schematic = document.getElementById('pmap');
  const marker = document.getElementById('pmark');
  const X = $('[name=x]');
  const Y = $('[name=y]');
  const placeMarker = () => { if (X.value !== '') { marker.hidden = false; marker.style.left = X.value + '%'; marker.style.top = Y.value + '%'; } };
  schematic.addEventListener('click', e => {
    const r = schematic.getBoundingClientRect();
    X.value = ((e.clientX - r.left) / r.width * 100).toFixed(1);
    Y.value = ((e.clientY - r.top) / r.height * 100).toFixed(1);
    placeMarker();
    form.dispatchEvent(new Event('vm:point'));
  });
  placeMarker();

  /* ── map point: Neshan map — picking a point fills the location and the address ── */
  const neshanCfg = readJSON('neshan-cfg');
  const neshanBox = document.getElementById('nmap');
  if (neshanCfg && neshanBox && window.L) setUpNeshan(neshanCfg, neshanBox);

  function setUpNeshan(cfg, box) {
    const LAT = $('[name=lat]');
    const LNG = $('[name=lng]');
    const address = $('[name=address]');
    const status = document.getElementById('nstatus');
    let map = null, pin = null, autoAddress = address.value, seq = 0, outlines = null;

    const say = (html, tone) => { status.hidden = !html; status.className = 'note-box small' + (tone ? ' ' + tone : ''); status.innerHTML = html || ''; };
    const getJSON = async url => (await fetch(url, { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } })).json();
    const placeQuery = () => {
      const q = new URLSearchParams();
      ['prov', 'city', 'dist', 'hood'].forEach(k => { if (select(k).value) q.set(k, select(k).value); });
      return q.toString();
    };

    function setPin(lat, lng) {
      if (pin) { pin.setLatLng([lat, lng]); return; }
      pin = L.marker([lat, lng], { draggable: true, icon: L.divIcon({ className: 'npin', html: '<span class="pin me"></span>', iconSize: [0, 0] }) }).addTo(map);
      pin.on('dragend', () => { const p = pin.getLatLng(); pick(p.lat, p.lng); });
    }

    function applyPlace(js) {
      if (!js.prov) return;
      select('prov').value = js.prov;
      fillCities(js.city || '');
      fillDistricts(js.dist || '', js.zone_name);
      fillNeighborhoods(js.hood || '', js.hood_name);
      syncLocNote();
      if (outlines) outlines.show(placeQuery());
    }

    // Fill the address unless the user typed their own; returns true when theirs was kept.
    function applyAddress(text) {
      if (!text) return false;
      if (!address.value.trim() || address.value === autoAddress) { address.value = text; autoAddress = text; return false; }
      return true;
    }

    async function pick(lat, lng) {
      const n = ++seq;
      LAT.value = lat.toFixed(6);
      LNG.value = lng.toFixed(6);
      setPin(lat, lng);
      form.dispatchEvent(new Event('vm:point'));
      say('در حال خواندن آدرس این نقطه…');
      try {
        const js = await getJSON('/geo/reverse/?lat=' + LAT.value + '&lng=' + LNG.value);
        if (n !== seq) return;
        if (!js.ok) { say(vm.esc(js.error) + ' · نقطه ثبت شد؛ محل و آدرس را دستی وارد کنید.', 'warn'); return; }
        applyPlace(js);
        const kept = applyAddress(js.address);
        const notes = [];
        if (js.missing && js.missing.length) notes.push(vm.esc(js.missing.join(' و ')) + ' در فهرست پیدا نشد؛ دستی انتخاب کنید.');
        if (js.outside) notes.push('این نقطه خارج از محدوده شهر است؛ مرکز شهرستان انتخاب شد. نام روستا یا محل را در «نام محل» بنویسید.');
        if (kept) notes.push('آدرس این نقطه: ' + vm.esc(js.address) + ' <button type="button" class="btn btn-ghost btn-sm" data-use-addr>جایگزینی آدرس</button>');
        say(notes.join('<br>') || 'محل و آدرس از روی نقشه پر شد. آدرس را با پلاک و واحد کامل کنید.', notes.length ? 'warn' : 'ok');
        const use = status.querySelector('[data-use-addr]');
        if (use) use.onclick = () => { address.value = js.address; autoAddress = js.address; say('آدرس جایگزین شد.', 'ok'); };
      } catch (e) {
        if (n === seq) say('خواندن آدرس ممکن نشد؛ محل و آدرس را دستی وارد کنید.', 'warn');
      }
    }

    async function focusPlace() {
      const q = placeQuery();
      if (!q || !map) return;
      if (await outlines.show(q, { fit: true })) return;
      try { const js = await getJSON('/geo/locate/?' + q); if (js.ok) map.setView([js.lat, js.lng], js.zoom); else say(vm.esc(js.error), 'warn'); } catch (e) { /* keep the current view */ }
    }

    ['prov', 'city', 'dist', 'hood'].forEach(k => select(k).addEventListener('change', focusPlace));

    // The map is created the first time its step is shown (Leaflet needs a visible box).
    onMapStep = () => {
      if (map) { map.invalidateSize(); return; }
      try {
        const has = LAT.value !== '';
        map = new L.Map('nmap', { key: cfg.key, maptype: 'neshan', poi: false, traffic: false, center: has ? [+LAT.value, +LNG.value] : cfg.center, zoom: has ? 16 : 11 });
        schematic.hidden = true;
        box.hidden = false;
        map.invalidateSize();
        map.on('click', e => pick(e.latlng.lat, e.latlng.lng));
        outlines = vm.outlines(map);
        if (has) { setPin(+LAT.value, +LNG.value); outlines.show(placeQuery()); } else focusPlace();
      } catch (e) {
        map = null;
        box.hidden = true;
      }
    };
  }


  // «دریافت اطلاعات»: the server reads the Divar or Sheypoor ad and sends the form back filled
  const adBtn = form.querySelector('[data-ad-fetch]');
  if (adBtn) {
    const link = form.querySelector('#src_url');
    const read = () => {
      if (!link.value.trim()) { link.focus(); return; }
      const flag = document.createElement('input');
      flag.type = 'hidden'; flag.name = 'fetch_ad'; flag.value = '1';
      form.append(flag);
      adBtn.disabled = true;
      adBtn.textContent = 'در حال خواندن آگهی…';
      form.submit();
    };
    adBtn.addEventListener('click', read);
    link.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); read(); } });
  }

  show(current);
})(window.vm = window.vm || {});
