/* Progressive enhancement only: server filters, pagination and CSV remain canonical. */
(function () {
  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  function activate(tab, focus) {
    tabs.forEach(item => {
      const selected = item === tab;
      item.setAttribute('aria-selected', String(selected));
      item.tabIndex = selected ? 0 : -1;
      document.getElementById(item.getAttribute('aria-controls')).hidden = !selected;
    });
    if (focus) tab.focus();
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener('click', event => {
      event.preventDefault(); activate(tab, false);
      history.replaceState(null, '', tab.hash);
    });
    tab.addEventListener('keydown', event => {
      const next = event.key === 'ArrowRight' ? (index + 1) % tabs.length :
        event.key === 'ArrowLeft' ? (index + tabs.length - 1) % tabs.length :
        event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : null;
      if (next !== null) { event.preventDefault(); activate(tabs[next], true); }
    });
  });
  activate(tabs.find(tab => tab.hash === location.hash) || tabs[0], false);
  const date = document.getElementById('date'), month = document.getElementById('month');
  const period = document.getElementById('periodSwitch');
  period.hidden = false;
  function selectPeriod() {
    const selection = period.querySelector(':checked').value;
    const monthly = selection === 'monthly', daily = selection === 'daily';
    document.getElementById('fDate').hidden = !daily; date.disabled = !daily;
    document.getElementById('fMonth').hidden = !monthly; month.disabled = !monthly;
    for (const suffix of ['Start', 'End']) {
      const field = document.getElementById('fRange' + suffix);
      field.hidden = selection !== 'range'; field.querySelector('input').disabled = selection !== 'range';
    }
    const periodStart = document.getElementById('filters').dataset.periodStart;
    if (monthly && !month.value) month.value = (date.value || periodStart).slice(0, 7);
    if (daily && !date.value) date.value = month.value ? month.value + '-01' : periodStart;
  }
  period.addEventListener('change', selectPeriod); selectPeriod();
  const rows = Array.from(document.querySelectorAll('#rowsBody .pick'));
  const search = document.getElementById('q');
  search.addEventListener('input', () => {
    const q = search.value.trim().toLocaleLowerCase(); let shown = 0;
    rows.forEach(row => { row.hidden = !row.textContent.toLocaleLowerCase().includes(q); if (!row.hidden) shown++; });
    document.getElementById('rowCount').textContent = shown + ' matching displayed rows. CSV exports the full server-filtered report.';
  });
  const drawer = document.getElementById('drawer'); let opener;
  function open(row) {
    opener = row;
    drawer.replaceChildren(document.getElementById(row.dataset.drawer).content.cloneNode(true));
    drawer.querySelectorAll('img[data-src]').forEach(img => {
      img.addEventListener('error', () => {
        const message = document.createElement('p'); message.className = 'note';
        message.textContent = 'Saved image could not be loaded. Open the saved evidence view to inspect this version.';
        img.replaceWith(message);
      }, {once: true});
      img.src = img.dataset.src;
    });
    rows.forEach(item => item.setAttribute('aria-selected', String(item === row)));
    drawer.querySelector('[data-close-drawer]').addEventListener('click', () => drawer.close());
    drawer.showModal();
  }
  rows.forEach(row => {
    row.addEventListener('click', () => open(row));
    row.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); open(row); }
    });
  });
  drawer.addEventListener('close', () => { if (opener) opener.focus(); });
  drawer.addEventListener('click', event => {
    const box = drawer.getBoundingClientRect();
    if (event.target === drawer && (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom)) drawer.close();
  });
  const png = document.getElementById('pngBtn'), note = document.getElementById('exportNote');
  png.addEventListener('click', async () => {
    png.disabled = true; note.textContent = 'Preparing PNG of the active report and theme…';
    try {
      await document.fonts.ready;
      // Theme and tab transitions must finish before their computed styles are cloned.
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      await Promise.all(document.getAnimations().filter(animation =>
        Number.isFinite(animation.effect.getComputedTiming().endTime)
      ).map(animation => animation.finished.catch(() => {})));
      if (!window.htmlToImage) throw new Error('Exporter unavailable');
      const backgroundColor = getComputedStyle(document.body).backgroundColor;
      const data = await window.htmlToImage.toPng(document.getElementById('capture'), {
        backgroundColor, pixelRatio: 1, cacheBust: false,
        filter: node => node.id !== 'exportNote' && (!node.classList || !node.classList.contains('actions'))
      });
      const link = document.createElement('a'); link.href = data;
      const selectedPeriod = period.querySelector(':checked').value;
      link.download = 'netra-report-' + (selectedPeriod === 'pilot' ? 'pilot-2026-10-09-13' :
        selectedPeriod === 'range' ? document.getElementById('start_date').value + '-to-' + document.getElementById('end_date').value :
        selectedPeriod === 'monthly' ? month.value : date.value) + '.png';
      link.click(); note.textContent = 'PNG downloaded. CSV includes every filtered row across all pages.';
    } catch (error) { note.textContent = 'PNG export failed. The report and CSV remain available; try exporting again.'; }
    finally { png.disabled = false; }
  });
})();
