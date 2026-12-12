// Search, filters and sorting run on the server: the form is a plain GET.
// Adds the `/` search shortcut, filter auto-submit, `[data-copy-text]` copy
// buttons with an execCommand fallback, outside-click and Escape dismissal for
// `details.version-picker`, and keyboard focusability for overflowing blocks.
function copyText(text) {
  const fallback = () => {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.top = '0';
    textarea.style.left = '0';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    textarea.remove();
    return ok;
  };
  return navigator.clipboard && window.isSecureContext
    ? navigator.clipboard.writeText(text).then(() => true, fallback)
    : Promise.resolve(fallback());
}

function markScrollables() {
  document.querySelectorAll('main pre, main .code-block, main .table-wrap').forEach(el => {
    if (el.closest('.code-block') && el.tagName === 'PRE') return;
    if (el.scrollWidth > el.clientWidth + 1) {
      el.setAttribute('tabindex', '0');
      el.dataset.scroll = '';
    } else if ('scroll' in el.dataset) {
      el.removeAttribute('tabindex');
      delete el.dataset.scroll;
    }
  });
}

document.addEventListener('keydown', event => {
  if (
    event.key === '/' &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.altKey &&
    (!document.activeElement ||
      (!['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName) &&
        !document.activeElement.isContentEditable))
  ) {
    const search = document.querySelector('#search') || document.querySelector('.search-input');
    if (search) {
      event.preventDefault();
      search.focus();
    }
  }
  if (event.key === 'Escape') {
    for (const picker of document.querySelectorAll('details.version-picker[open]')) {
      const inside = picker.contains(document.activeElement);
      picker.open = false;
      if (inside) picker.querySelector('summary')?.focus();
    }
  }
});

document.addEventListener('click', event => {
  for (const picker of document.querySelectorAll('details.version-picker[open]')) {
    if (!picker.contains(event.target)) picker.open = false;
  }
  const button = event.target instanceof Element ? event.target.closest('[data-copy-text]') : null;
  if (!button) return;
  copyText(button.dataset.copyText ?? '').then(ok => {
    button.textContent = ok ? 'Copied' : 'Select and copy';
    if (!ok && button.previousElementSibling) {
      const range = document.createRange();
      range.selectNodeContents(button.previousElementSibling);
      const selection = getSelection();
      if (selection) {
        selection.removeAllRanges();
        selection.addRange(range);
      }
    }
    clearTimeout(button._copyTimer);
    button._copyTimer = setTimeout(() => { button.textContent = 'Copy'; }, 1600);
  });
});

for (const form of document.querySelectorAll('form.filters')) {
  for (const select of form.querySelectorAll('select')) {
    select.addEventListener('change', () => form.requestSubmit());
  }
}

window.addEventListener('load', markScrollables);
window.addEventListener('resize', markScrollables);
markScrollables();
