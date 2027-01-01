(() => {
  const button = document.querySelector('[data-language]');
  if (!button) return;
  let language = 'en';
  try { if (localStorage.getItem('scrpc-site-language') === 'hu') language = 'hu'; } catch (_) {}
  function render() {
    document.documentElement.lang = language;
    document.querySelectorAll('[data-en][data-hu]').forEach(node => { node.textContent = node.dataset[language]; });
    document.querySelectorAll('[data-en-html][data-hu-html]').forEach(node => {
      // These short, static translations are part of the page, not user input.
      node.innerHTML = node.dataset[`${language}Html`];
    });
    button.textContent = language === 'en' ? 'HU' : 'EN';
    button.setAttribute('aria-label', language === 'en' ? 'Switch language to Hungarian' : 'Switch language to English');
  }
  button.addEventListener('click', () => {
    language = language === 'en' ? 'hu' : 'en';
    try { localStorage.setItem('scrpc-site-language', language); } catch (_) {}
    render();
  });
  render();
})();
