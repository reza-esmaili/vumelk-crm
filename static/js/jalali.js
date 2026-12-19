/* Jalali ⇄ Gregorian conversion (jalaali-js algorithm) and a small Persian date picker. */
(function () {
  'use strict';
  const div = (a, b) => ~~(a / b), mod = (a, b) => a - ~~(a / b) * b;
  const BREAKS = [-61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210, 1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178];
  function jalCal(jy) {
    let bl = BREAKS.length, gy = jy + 621, leapJ = -14, jp = BREAKS[0], jm, jump, leap, n, i;
    for (i = 1; i < bl; i++) { jm = BREAKS[i]; jump = jm - jp; if (jy < jm) break; leapJ += div(jump, 33) * 8 + div(mod(jump, 33), 4); jp = jm; }
    n = jy - jp; leapJ += div(n, 33) * 8 + div(mod(n, 33) + 3, 4);
    if (mod(jump, 33) === 4 && jump - n === 4) leapJ += 1;
    const leapG = div(gy, 4) - div((div(gy, 100) + 1) * 3, 4) - 150, march = 20 + leapJ - leapG;
    if (jump - n < 6) n = n - jump + div(jump + 4, 33) * 33;
    leap = mod(mod(n + 1, 33) - 1, 4); if (leap === -1) leap = 4;
    return { leap, gy, march };
  }
  function g2d(gy, gm, gd) {
    let d = div((gy + div(gm - 8, 6) + 100100) * 1461, 4) + div(153 * mod(gm + 9, 12) + 2, 5) + gd - 34840408;
    return d - div(div(gy + 100100 + div(gm - 8, 6), 100) * 3, 4) + 752;
  }
  function d2g(jdn) {
    let j = 4 * jdn + 139361631; j = j + div(div(4 * jdn + 183187720, 146097) * 3, 4) * 4 - 3908;
    const i = div(mod(j, 1461), 4) * 5 + 308, gd = div(mod(i, 153), 5) + 1, gm = mod(div(i, 153), 12) + 1, gy = div(j, 1461) - 100100 + div(8 - gm, 6);
    return { gy, gm, gd };
  }
  function j2d(jy, jm, jd) { const r = jalCal(jy); return g2d(r.gy, 3, r.march) + (jm - 1) * 31 - div(jm, 7) * (jm - 7) + jd - 1; }
  function d2j(jdn) {
    const gy = d2g(jdn).gy; let jy = gy - 621; const r = jalCal(jy), jdn1f = g2d(gy, 3, r.march); let jd, jm, k = jdn - jdn1f;
    if (k >= 0) { if (k <= 185) { jm = 1 + div(k, 31); jd = mod(k, 31) + 1; return { jy, jm, jd }; } k -= 186; }
    else { jy -= 1; k += 179; if (r.leap === 1) k += 1; }
    jm = 7 + div(k, 30); jd = mod(k, 30) + 1; return { jy, jm, jd };
  }
  const toJ = (d) => d2j(g2d(d.getFullYear(), d.getMonth() + 1, d.getDate()));
  const toG = (jy, jm, jd) => { const g = d2g(j2d(jy, jm, jd)); return new Date(g.gy, g.gm - 1, g.gd); };
  const monthLen = (jy, jm) => jm <= 6 ? 31 : jm <= 11 ? 30 : (jalCal(jy).leap === 0 ? 30 : 29);
  const FA = '۰۱۲۳۴۵۶۷۸۹', fa = (v) => String(v).replace(/\d/g, (x) => FA[x]);
  const MONTHS = ['فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور', 'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند'];
  const WD = ['شنبه', 'یکشنبه', 'دوشنبه', 'سه‌شنبه', 'چهارشنبه', 'پنجشنبه', 'جمعه'];
  const satIndex = (d) => (d.getDay() + 1) % 7; // 0 = Saturday
  const iso = (d) => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  const label = (d) => { const j = toJ(d); return WD[satIndex(d)] + ' ' + fa(j.jd) + ' ' + MONTHS[j.jm - 1] + ' ' + fa(j.jy); };

  /* Picker: <div data-jcal data-input="#hidden-iso" [data-min="today"]></div> */
  function picker(el) {
    const input = document.querySelector(el.dataset.input);
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const minToday = el.dataset.min === 'today';
    let sel = input.value ? new Date(input.value + 'T00:00') : today;
    let view = toJ(sel);
    // drawn arrows, not ‹ ›: those characters are mirrored in right-to-left text and point the wrong way
    const arrow = (d) => '<svg class="ic" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + d + '"/></svg>';
    function render() {
      const first = toG(view.jy, view.jm, 1), len = monthLen(view.jy, view.jm), pad = satIndex(first);
      let h = '<div class="jcal-h"><button type="button" class="btn btn-icon btn-ghost btn-sm" data-m="-1" aria-label="ماه قبل">' + arrow('M9 18l6-6-6-6') + '</button><b>' +
        MONTHS[view.jm - 1] + ' ' + fa(view.jy) + '</b><button type="button" class="btn btn-icon btn-ghost btn-sm" data-m="1" aria-label="ماه بعد">' + arrow('M15 18l-6-6 6-6') + '</button></div><div class="jcal-g">';
      ['ش', 'ی', 'د', 'س', 'چ', 'پ', 'ج'].forEach((w) => { h += '<span class="w">' + w + '</span>'; });
      for (let i = 0; i < pad; i++) h += '<span></span>';
      for (let d = 1; d <= len; d++) {
        const g = toG(view.jy, view.jm, d), dis = minToday && g < today;
        const cls = [(pad + d - 1) % 7 === 6 ? 'fri' : '', +g === +today ? 'today' : '', +g === +sel ? 'sel' : ''].join(' ');
        h += '<button type="button" class="' + cls + '" data-d="' + iso(g) + '"' + (dis ? ' disabled' : '') + ' aria-label="' + label(g) + '">' + fa(d) + '</button>';
      }
      el.innerHTML = h + '</div>';
    }
    el.addEventListener('click', (e) => {
      const m = e.target.closest('[data-m]'), d = e.target.closest('[data-d]');
      if (m) { let jm = view.jm + +m.dataset.m, jy = view.jy; if (jm < 1) { jm = 12; jy--; } if (jm > 12) { jm = 1; jy++; } view = { jy, jm, jd: 1 }; render(); }
      if (d && !d.disabled) { set(new Date(d.dataset.d + 'T00:00')); }
    });
    function set(d) { sel = d; view = toJ(d); input.value = iso(d); input.dispatchEvent(new Event('change', { bubbles: true })); render(); }
    el.jset = set;
    render();
  }
  window.Jalali = { toJ, toG, monthLen, fa, MONTHS, WD, iso, label, picker, satIndex };
})();
