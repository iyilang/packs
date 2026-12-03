document.querySelector('[data-nav-select]')?.addEventListener('change', event => {
  window.location.href = event.currentTarget.value;
});

document.querySelector('[data-docs-filter]')?.addEventListener('input', event => {
  const query = event.currentTarget.value.trim().toLowerCase();
  document.querySelectorAll('.docs-nav-tree > .docs-nav-item').forEach(item => {
    item.hidden = query !== '' && !item.textContent.toLowerCase().includes(query);
  });
});

document.querySelector('[data-theme-toggle]')?.addEventListener('click', () => {
  const root = document.documentElement;
  root.dataset.theme = root.dataset.theme === 'light' ? 'dark' : 'light';
});

document.querySelectorAll('[data-copy]').forEach(button => {
  button.addEventListener('click', async () => {
    await navigator.clipboard.writeText(button.previousElementSibling.textContent);
    button.textContent = 'Copied';
  });
});
