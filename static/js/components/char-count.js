/* Live character count: <textarea maxlength="1000" data-char-count="#out"> */
(function () {
  const fa = n => (window.vm && vm.fa ? vm.fa(n) : String(n));

  function bind(field) {
    const out = document.querySelector(field.dataset.charCount);
    if (!out) return;
    const update = () => { out.textContent = fa(field.value.length) + ' / ' + fa(field.maxLength); };
    field.addEventListener('input', update);
    update();
  }

  document.querySelectorAll('[data-char-count]').forEach(bind);
})();
