/* Shows the names of picked files: <input type=file data-file-label="#label"> */
(function () {
  document.querySelectorAll('[data-file-label]').forEach(input => {
    const label = document.querySelector(input.dataset.fileLabel);
    if (!label) return;
    const empty = label.textContent;
    input.addEventListener('change', () => {
      label.textContent = input.files.length ? [...input.files].map(f => f.name).join('، ') : empty;
    });
  });
})();
