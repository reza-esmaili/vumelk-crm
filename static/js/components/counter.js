/* Number stepper: <div data-counter><button data-dec>…<input>…<button data-inc></div>
   Accepts Persian or Latin digits and never goes below zero. */
(function () {
  const PERSIAN = '۰۱۲۳۴۵۶۷۸۹';
  const toNumber = value => +String(value).replace(/[۰-۹]/g, d => PERSIAN.indexOf(d)) || 0;

  function bind(root) {
    const input = root.querySelector('input');
    const step = delta => {
      input.value = Math.max(0, toNumber(input.value) + delta);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    };
    root.querySelector('[data-dec]').addEventListener('click', () => step(-1));
    root.querySelector('[data-inc]').addEventListener('click', () => step(1));
  }

  document.querySelectorAll('[data-counter]').forEach(bind);
})();
