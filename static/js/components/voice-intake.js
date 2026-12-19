/* «ثبت سریع با ویس»: record (or pick) a voice, send it to /files/voice/, review what was read, apply it to the form.
   The server re-renders the form with the kept values, as «دریافت اطلاعات» does for ad links. */
(function () {
  'use strict';
  const box = document.querySelector('[data-voice]');
  if (!box) return;
  const form = box.closest('form');
  const $ = (s) => box.querySelector(s);
  const FA = '۰۱۲۳۴۵۶۷۸۹', fa = (v) => String(v).replace(/\d/g, (x) => FA[x]);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const csrf = () => (form.querySelector('input[name=csrfmiddlewaretoken]') || {}).value || '';
  const MAX = +box.dataset.voiceMax || 180;
  const URL_ = box.dataset.voiceUrl;
  const KEY_FIELDS = { sale: ['deal', 'etype', 'size', 'rooms', 'price', 'hood'], rent: ['deal', 'etype', 'size', 'rooms', 'deposit', 'rent', 'hood'] };
  const LABELS = { deal: 'نوع معامله', etype: 'نوع ملک', size: 'متراژ', rooms: 'خواب', price: 'قیمت', hood: 'محله', deposit: 'ودیعه', rent: 'اجاره' };

  let more = false;
  let rec = null, chunks = [], stream = null, actx = null, raf = 0, tick = 0, started = 0, cancelled = false;
  let rows = {}, transcript = '', busyTimer = 0;

  /* ── states ── */
  function state(name) {
    box.querySelectorAll('[data-vs]').forEach((el) => { el.hidden = el.dataset.vs !== name; });
    if (name !== 'review') err('');
  }
  function err(msg) {
    const e = $('[data-voice-err]');
    e.hidden = !msg; e.textContent = msg || '';
  }
  const clock = (s) => fa(Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0'));

  /* ── help ── */
  $('[data-voice-help]').addEventListener('click', (e) => {
    const h = $('#vi-help'), open = h.hidden;
    h.hidden = !open; e.currentTarget.setAttribute('aria-expanded', String(open));
  });

  /* ── recording ── */
  function pickMime() {
    if (!window.MediaRecorder || !MediaRecorder.isTypeSupported) return '';
    return ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/mp4', 'audio/webm'].find((m) => MediaRecorder.isTypeSupported(m)) || '';
  }

  async function start() {
    err('');
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) { $('[data-voice-nomic]').hidden = false; return; }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (e) {
      $('[data-voice-nomic]').hidden = false; return;
    }
    $('[data-voice-nomic]').hidden = true;
    const mime = pickMime();
    rec = new MediaRecorder(stream, mime ? { mimeType: mime, audioBitsPerSecond: 32000 } : undefined);
    chunks = []; cancelled = false;
    rec.ondataavailable = (e) => { if (e.data && e.data.size) chunks.push(e.data); };
    rec.onstop = () => {
      cleanup();
      if (cancelled) { state(Object.keys(rows).length ? 'review' : 'idle'); return; }
      const type = rec.mimeType || mime || 'audio/webm';
      const blob = new Blob(chunks, { type });
      const ext = type.includes('mp4') ? 'm4a' : type.includes('ogg') ? 'ogg' : 'webm';
      send(blob, 'voice.' + ext, (Date.now() - started) / 1000);
    };
    rec.start(1000);
    started = Date.now();
    state('rec');
    meter();
    tick = setInterval(() => {
      const s = (Date.now() - started) / 1000;
      $('[data-voice-time]').textContent = clock(s);
      const left = MAX - s;
      $('[data-voice-left]').textContent = left <= 20 ? fa(Math.max(0, Math.ceil(left))) + ' ثانیه مانده' : '';
      if (left <= 0) stop();
    }, 250);
  }

  function meter() {
    try {
      actx = new (window.AudioContext || window.webkitAudioContext)();
      const src = actx.createMediaStreamSource(stream), an = actx.createAnalyser();
      an.fftSize = 256; src.connect(an);
      const data = new Uint8Array(an.fftSize), bars = Array.from(box.querySelectorAll('[data-voice-levels] i'));
      const hist = new Array(bars.length).fill(0);
      let last = 0;
      const loop = (t) => {
        raf = requestAnimationFrame(loop);
        if (t - last < 70) return; last = t;
        an.getByteTimeDomainData(data);
        let sum = 0; for (let i = 0; i < data.length; i++) { const v = (data[i] - 128) / 128; sum += v * v; }
        hist.shift(); hist.push(Math.min(1, Math.sqrt(sum / data.length) * 4));
        bars.forEach((b, i) => { b.style.height = Math.max(10, hist[i] * 100) + '%'; });
      };
      raf = requestAnimationFrame(loop);
    } catch (e) { /* the level meter is optional */ }
  }

  function cleanup() {
    clearInterval(tick); cancelAnimationFrame(raf);
    if (actx) { actx.close().catch(() => {}); actx = null; }
    if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
  }
  function stop() { if (rec && rec.state !== 'inactive') rec.stop(); }
  function cancel() { cancelled = true; more = false; stop(); }

  /* ── sending ── */
  function busy(seconds, label) {
    state('busy');
    $('[data-voice-busy]').textContent = label;
    const bar = $('[data-voice-progress]'), eta = $('[data-voice-eta]');
    // the server needs about 0.8 s per second of speech on CPU; the bar never claims to be done
    const total = Math.max(3, (seconds || 20) * 0.8 + 2), t0 = Date.now();
    clearInterval(busyTimer);
    const step = () => {
      const p = (Date.now() - t0) / 1000 / total;
      bar.style.width = Math.min(95, 100 * (1 - Math.exp(-2.2 * p))) + '%';
      const left = Math.ceil(total - (Date.now() - t0) / 1000);
      eta.textContent = left > 1 ? 'حدود ' + fa(left) + ' ثانیه' : 'کمی بیشتر…';
    };
    step(); busyTimer = setInterval(step, 400);
  }

  function context(fd) {
    ['deal', 'size', 'desc'].forEach((n) => {
      const el = form.querySelector('[name="' + n + '"]:checked') || form.querySelector('[name="' + n + '"]:not([type=radio])');
      if (el) fd.append(n, el.value);
    });
    return fd;
  }

  async function call(fd) {
    const r = await fetch(URL_, { method: 'POST', body: fd, credentials: 'same-origin',
      headers: { 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json' } });
    let js = {}; try { js = await r.json(); } catch (e) { }
    if (!r.ok || js.ok === false) throw new Error(js.error || 'ارتباط با سرور برقرار نشد؛ دوباره تلاش کنید');
    return js;
  }

  async function send(blob, name, seconds) {
    if (blob.size < 1500) { err('ویس خیلی کوتاه بود؛ دوباره ضبط کنید'); state(Object.keys(rows).length ? 'review' : 'idle'); return; }
    busy(seconds, 'در حال تبدیل ویس به متن…');
    const fd = context(new FormData());
    fd.append('audio', blob, name);
    try {
      const js = await call(fd);
      got(js, more);
    } catch (e) {
      state(Object.keys(rows).length ? 'review' : 'idle'); err(e.message);
    } finally { clearInterval(busyTimer); more = false; }
  }

  function duration(file) {
    return new Promise((res) => {
      const a = document.createElement('audio'); const u = URL.createObjectURL(file);
      a.preload = 'metadata'; a.src = u;
      a.onloadedmetadata = () => { URL.revokeObjectURL(u); res(isFinite(a.duration) ? a.duration : 0); };
      a.onerror = () => { URL.revokeObjectURL(u); res(0); };
      setTimeout(() => res(0), 3000);
    });
  }

  /* ── review ── */
  function got(js, append) {
    if (append) {
      transcript = (transcript ? transcript + '\n' : '') + js.text;
      js.rows.forEach((r) => {
        if (r.key === 'note' && rows.note) r = Object.assign({}, r, { value: rows.note.value + '\n' + r.value, display: rows.note.display + '\n' + r.display });
        if (r.key === 'desc' && rows.desc) return;
        rows[r.key] = r;
      });
    } else {
      transcript = js.text;
      rows = {}; js.rows.forEach((r) => { rows[r.key] = r; });
    }
    $('[data-voice-text]').value = transcript;
    $('[data-voice-lowconf]').hidden = !js.low_conf;
    render();
    state('review');
    box.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function render() {
    const list = Object.values(rows).sort((a, b) => a.step - b.step);
    const ul = $('[data-voice-fields]');
    if (!list.length) { ul.innerHTML = '<li class="vi-f"><span></span><span class="muted">موردی شناخته نشد. متن را بررسی کنید یا دوباره و شمرده‌تر بگویید.</span></li>'; }
    else {
      ul.innerHTML = list.map((r) => {
        const long = r.key === 'note' || r.key === 'desc';
        const vis = r.private ? '<span class="vis-ic">خصوصی</span>' : '';
        return '<li><label class="vi-f' + (r.warn ? ' warn' : '') + (long ? ' vi-f-long' : '') + '">' +
          '<input type="checkbox" data-key="' + esc(r.key) + '" checked>' +
          '<span class="vi-f-top"><span>' + esc(r.label) + '</span><b>' + esc(r.display) + '</b>' + vis + '</span>' +
          (r.evidence && !long ? '<span class="vi-ev">' + esc(r.evidence) + '</span>' : '') +
          (r.warn ? '<span class="vi-warn">⚠ ' + esc(r.warn) + '</span>' : '') +
          '</label></li>';
      }).join('');
    }
    ul.querySelectorAll('input').forEach((c) => c.addEventListener('change', () => { c.closest('.vi-f').classList.toggle('off', !c.checked); syncAll(); }));
    syncAll();
    const deal = rows.deal ? rows.deal.value : ((form.querySelector('[name=deal]:checked') || {}).value || 'sale');
    const miss = KEY_FIELDS[deal === 'rent' ? 'rent' : 'sale'].filter((k) => !rows[k]);
    const m = $('[data-voice-missing]');
    m.hidden = !miss.length;
    m.innerHTML = miss.length ? 'گفته نشد: ' + miss.map((k) => '<i>' + LABELS[k] + '</i>').join('') : '';
  }

  function syncAll() {
    const cs = Array.from(box.querySelectorAll('[data-voice-fields] input'));
    const all = $('[data-voice-all]');
    all.checked = cs.length > 0 && cs.every((c) => c.checked);
    all.indeterminate = cs.some((c) => c.checked) && !all.checked;
  }
  $('[data-voice-all]').addEventListener('change', (e) => {
    box.querySelectorAll('[data-voice-fields] input').forEach((c) => { c.checked = e.target.checked; c.closest('.vi-f').classList.toggle('off', !c.checked); });
  });

  async function reread() {
    const text = $('[data-voice-text]').value.trim();
    if (!text) return;
    busy(2, 'در حال تحلیل متن…');
    const fd = context(new FormData()); fd.append('text', text);
    try { const js = await call(fd); got(js, false); }
    catch (e) { state('review'); err(e.message); }
    finally { clearInterval(busyTimer); }
  }

  function apply() {
    const keep = {};
    box.querySelectorAll('[data-voice-fields] input:checked').forEach((c) => { const r = rows[c.dataset.key]; if (r) keep[r.key] = r.value; });
    if (!Object.keys(keep).length) { err('هیچ موردی انتخاب نشده است'); return; }
    try { sessionStorage.setItem('vm-voice-filled', JSON.stringify(Object.keys(keep))); } catch (e) { }
    const add = (n, v) => { const i = document.createElement('input'); i.type = 'hidden'; i.name = n; i.value = v; form.append(i); };
    add('voice_apply', '1'); add('voice_values', JSON.stringify(keep));
    const b = $('[data-voice-apply]'); b.disabled = true; b.textContent = 'در حال اعمال…';
    form.submit();
  }

  /* ── wiring ── */
  $('[data-voice-start]').addEventListener('click', start);
  $('[data-voice-stop]').addEventListener('click', stop);
  $('[data-voice-cancel]').addEventListener('click', cancel);
  $('[data-voice-more]').addEventListener('click', () => { more = true; start(); });
  $('[data-voice-reread]').addEventListener('click', reread);
  $('[data-voice-apply]').addEventListener('click', apply);
  $('[data-voice-reset]').addEventListener('click', () => { rows = {}; transcript = ''; state('idle'); });
  $('[data-voice-file]').addEventListener('change', async (e) => {
    const f = e.target.files[0]; e.target.value = '';
    if (!f) return;
    if (f.size > 15 * 1024 * 1024) { err('فایل صوتی بزرگ‌تر از ۱۵ مگابایت است'); return; }
    send(f, f.name || 'voice', await duration(f));
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && rec && rec.state === 'recording') cancel(); });
  window.addEventListener('beforeunload', cleanup);

  /* fields the voice just filled stay outlined until they are touched */
  try {
    const keys = JSON.parse(sessionStorage.getItem('vm-voice-filled') || '[]');
    sessionStorage.removeItem('vm-voice-filled');
    const names = { hood: ['hood', 'city', 'dist'], feats: ['feats'], etype: ['etype'], utype: ['utype'], deal: ['deal'] };
    keys.forEach((k) => (names[k] || [k]).forEach((n) => form.querySelectorAll('[name="' + n + '"]').forEach((el) => {
      const t = el.type === 'radio' || el.type === 'checkbox' ? el.closest('label') : el;
      if (!t || ((el.type === 'radio' || el.type === 'checkbox') && !el.checked)) return;
      t.classList.add('vi-filled');
      const off = () => t.classList.remove('vi-filled');
      el.addEventListener('input', off, { once: true }); el.addEventListener('change', off, { once: true });
    })));
  } catch (e) { }

  state('idle');
})();
