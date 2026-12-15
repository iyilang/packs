document.querySelectorAll('.iyi-masthead').forEach((header) => {
  const button = header.querySelector('.iyi-menu-toggle');
  header.dataset.js = 'true';
  button.addEventListener('click', () => {
    const open = header.dataset.open !== 'true';
    header.dataset.open = String(open);
    button.setAttribute('aria-expanded', String(open));
  });
});
