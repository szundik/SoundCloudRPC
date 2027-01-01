(() => {
  const button = document.querySelector('[data-language]');
  const motionButton = document.querySelector('[data-motion-toggle]');
  if (!button || !motionButton) return;
  let language = 'en';
  let motionOff = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  try {
    if (localStorage.getItem('scrpc-site-language') === 'hu') language = 'hu';
    const savedMotion = localStorage.getItem('scrpc-site-motion');
    if (savedMotion === 'off' || savedMotion === 'on') motionOff = savedMotion === 'off';
  } catch (_) {}
  function render() {
    document.documentElement.lang = language;
    document.querySelectorAll('[data-en][data-hu]').forEach(node => { node.textContent = node.dataset[language]; });
    document.querySelectorAll('[data-en-html][data-hu-html]').forEach(node => {
      // These short, static translations are part of the page, not user input.
      node.innerHTML = node.dataset[`${language}Html`];
    });
    button.textContent = language === 'en' ? 'HU' : 'EN';
    button.setAttribute('aria-label', language === 'en' ? 'Switch language to Hungarian' : 'Switch language to English');
    document.documentElement.dataset.motion = motionOff ? 'off' : 'on';
    motionButton.textContent = motionOff ? '▶' : 'Ⅱ';
    motionButton.setAttribute('aria-pressed', String(motionOff));
    const motionLabel = language === 'en'
      ? (motionOff ? 'Resume visual animation' : 'Pause visual animation')
      : (motionOff ? 'Animáció folytatása' : 'Animáció szüneteltetése');
    motionButton.setAttribute('aria-label', motionLabel);
    motionButton.title = motionLabel;
  }
  button.addEventListener('click', () => {
    language = language === 'en' ? 'hu' : 'en';
    try { localStorage.setItem('scrpc-site-language', language); } catch (_) {}
    render();
  });
  motionButton.addEventListener('click', () => {
    motionOff = !motionOff;
    try { localStorage.setItem('scrpc-site-motion', motionOff ? 'off' : 'on'); } catch (_) {}
    render();
  });
  render();
})();
