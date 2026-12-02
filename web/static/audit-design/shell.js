/* Persistent theme shared by the report and evidence shells. */
(function () {
  const button = document.getElementById('themeBtn'), logo = document.getElementById('logo');
  function sync() {
    const light = document.documentElement.dataset.theme === 'light';
    if (logo) logo.src = light ? logo.dataset.light : logo.dataset.dark;
    if (button) {
      button.setAttribute('aria-pressed', String(light));
      button.querySelector('span').textContent = light ? 'Dark theme' : 'Light theme';
    }
  }
  if (button) button.addEventListener('click', function () {
    const light = document.documentElement.dataset.theme !== 'light';
    if (light) document.documentElement.dataset.theme = 'light';
    else delete document.documentElement.dataset.theme;
    try { localStorage.setItem('netra-theme', light ? 'light' : 'dark'); } catch (e) {}
    sync();
  });
  sync();
})();
