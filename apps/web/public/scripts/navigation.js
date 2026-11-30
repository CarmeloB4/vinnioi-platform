const toggle = document.querySelector('#menu-toggle');
toggle?.addEventListener('click', () => {
  const expanded = toggle.getAttribute('aria-expanded') === 'true';
  toggle.setAttribute('aria-expanded', String(!expanded));
  document.querySelector('#navigazione')?.classList.toggle('is-open', !expanded);
});
