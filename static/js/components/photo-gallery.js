/* Photo gallery with a cover image (تصویر شاخص).

   One gallery holds three kinds of tiles, each with a data-cover key:
     ad:<url>   photos of the source ad   — kept while their checkbox is ticked
     old:<pk>   photos already saved      — removed when their delete box is ticked
     new:<i>    files picked in this form — kept in a DataTransfer so the user can add
                more than once and drop single files
   The star on a tile makes it the cover; the chosen key goes to the hidden cover input.

   Markup hooks (see templates/components/photo_gallery/*):
     [data-gallery]            the grid           [data-gallery-cover]   cover preview
     [data-gallery-input]      <input type=file>  [data-gallery-cover-input] hidden input
     [data-gallery-new]        container for new tiles
     template[data-gallery-tile] markup for a new tile
     [data-gallery-count]      optional counter text                                     */
(function (vm) {
  const fa = n => (vm.fa ? vm.fa(n) : String(n));

  vm.photoGallery = function (root) {
    const grid = root.querySelector('[data-gallery]');
    const coverInput = root.querySelector('[data-gallery-cover-input]');
    const coverBox = root.querySelector('[data-gallery-cover]');
    const coverImg = coverBox.querySelector('img');
    const coverTag = coverBox.querySelector('[data-cover-tag]');
    const fileInput = root.querySelector('[data-gallery-input]');
    const newTiles = root.querySelector('[data-gallery-new]');
    const tileTemplate = root.querySelector('template[data-gallery-tile]');
    const counter = root.querySelector('[data-gallery-count]');
    const adTiles = root.querySelector('[data-gallery-set="ad"]');
    const picked = new DataTransfer();

    const tiles = () => [...grid.querySelectorAll('.ptile')];
    const isKept = tile => !tile.classList.contains('off');

    function render() {
      let cover = tiles().find(t => t.dataset.cover === coverInput.value && isKept(t));
      if (!cover) {
        cover = tiles().find(isKept);
        coverInput.value = cover ? cover.dataset.cover : '';
      }
      tiles().forEach(t => t.classList.toggle('first', t === cover));
      // The source ad's first ticked photo is its main photo, so keep a chosen ad photo first.
      if (cover && adTiles && cover.parentNode === adTiles && adTiles.firstElementChild !== cover) adTiles.prepend(cover);

      const src = cover && cover.querySelector('img').src;
      coverImg.hidden = !src;
      if (coverTag) coverTag.hidden = !src;
      if (src) coverImg.src = src;
      coverBox.toggleAttribute('data-empty', !src);
      if (counter) counter.textContent = fa(tiles().filter(isKept).length) + ' تصویر · ستاره هر تصویر آن را شاخص می‌کند';
    }

    function makeCover(tile) {
      const box = tile.querySelector('input[type=checkbox]');
      if (box) box.checked = box.name === 'ad_photo';  // keep an ad photo, un-delete a saved one
      tile.classList.remove('off');
      coverInput.value = tile.dataset.cover;
      render();
    }

    function renderNewTiles() {
      newTiles.innerHTML = '';
      [...picked.files].forEach((file, i) => {
        const tile = tileTemplate.content.firstElementChild.cloneNode(true);
        tile.dataset.cover = 'new:' + i;
        tile.dataset.index = i;
        const img = tile.querySelector('img');
        img.src = URL.createObjectURL(file);
        img.alt = file.name;
        newTiles.append(tile);
      });
      fileInput.files = picked.files;
      render();
    }

    function addFiles(files) {
      const before = picked.files.length;
      [...files].forEach(f => { if (f.type.startsWith('image/')) picked.items.add(f); });
      return picked.files.length > before ? before : -1;  // index of the first added file
    }

    function removeNew(i) {
      const current = coverInput.value;
      picked.items.remove(i);
      if (current === 'new:' + i) coverInput.value = '';
      else if (current.startsWith('new:') && +current.slice(4) > i) coverInput.value = 'new:' + (+current.slice(4) - 1);
      renderNewTiles();
    }

    grid.addEventListener('click', e => {
      const star = e.target.closest('.ptile-main');
      if (star) { e.preventDefault(); makeCover(star.closest('.ptile')); return; }
      const remove = e.target.closest('.ptile-x');
      if (remove && remove.closest('[data-gallery-new]')) { e.preventDefault(); removeNew(+remove.closest('.ptile').dataset.index); }
    });
    grid.addEventListener('change', e => {
      const box = e.target;
      if (box.type !== 'checkbox') return;
      // ad photos: ticked = kept · saved photos: ticked = delete
      box.closest('.ptile').classList.toggle('off', box.name === 'ad_photo' ? !box.checked : box.checked);
      render();
    });
    fileInput.addEventListener('change', () => { addFiles(fileInput.files); renderNewTiles(); });

    [grid, coverBox].forEach(zone => {
      zone.addEventListener('dragover', e => { e.preventDefault(); zone.classList.add('over'); });
      zone.addEventListener('dragleave', () => zone.classList.remove('over'));
      zone.addEventListener('drop', e => {
        e.preventDefault();
        zone.classList.remove('over');
        const first = addFiles(e.dataTransfer.files);
        if (zone === coverBox && first >= 0) coverInput.value = 'new:' + first;
        renderNewTiles();
      });
    });

    render();
  };

  document.querySelectorAll('[data-photo-gallery]').forEach(vm.photoGallery);
})(window.vm = window.vm || {});
