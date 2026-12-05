document.querySelector('[data-nav-select]')?.addEventListener('change', event => {
  window.location.href = event.currentTarget.value;
});

document.querySelector('[data-docs-filter]')?.addEventListener('input', event => {
  const query = event.currentTarget.value.trim().toLowerCase();
  [...document.querySelectorAll('.docs-nav-tree .docs-nav-item')].reverse().forEach(item => {
    const label = item.querySelector(':scope > .docs-nav-row > .docs-nav-link');
    const children = item.querySelector(':scope > .docs-nav-sublist');
    const childMatches = children && [...children.children].some(child => !child.hidden);
    item.hidden = query !== '' && !label.textContent.toLowerCase().includes(query) && !childMatches;
    if (query && childMatches) {
      children.hidden = false;
      item.querySelector(':scope > .docs-nav-row > [data-nav-toggle]').setAttribute('aria-expanded', 'true');
    }
  });
});

document.querySelectorAll('[data-nav-toggle]').forEach(button => {
  button.addEventListener('click', () => {
    const list = document.getElementById(button.getAttribute('aria-controls'));
    list.hidden = !list.hidden;
    button.setAttribute('aria-expanded', String(!list.hidden));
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
