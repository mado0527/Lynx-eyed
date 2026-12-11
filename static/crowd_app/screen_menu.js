(() => {
  const menu = document.querySelector('[data-screen-menu]');
  if (!menu) return;

  const links = Array.from(menu.querySelectorAll('a.action'));
  const storageKey = 'lynx-eyed:last-screen';
  const pathOf = (link) => new URL(link.href, window.location.href).pathname;
  let selectedPath = null;

  const paintSelection = () => {
    for (const link of links) {
      link.classList.toggle('is-selected', pathOf(link) === selectedPath);
    }
  };

  const restoreSelection = () => {
    try {
      selectedPath = window.sessionStorage.getItem(storageKey);
    } catch {
      // Navigation remains available when browser storage is disabled.
    }
    paintSelection();
  };

  for (const link of links) {
    link.addEventListener('click', (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.ctrlKey ||
          event.metaKey || event.shiftKey || event.altKey) return;
      selectedPath = pathOf(link);
      try {
        window.sessionStorage.setItem(storageKey, selectedPath);
      } catch {
        // Keep the link working even if the selection cannot be stored.
      }
      paintSelection();
    });
  }

  restoreSelection();
  // Browser Back may restore this page without rerunning its scripts.
  window.addEventListener('pageshow', restoreSelection);
})();

(() => {
  const trigger = document.getElementById('help-trigger');
  if (!trigger) return;
  const panel = document.getElementById('quick-help-panel');
  const closeButton = panel.querySelector('.help-close');
  function toggle(open) {
    panel.hidden = !open;
    trigger.setAttribute('aria-expanded', String(open));
    (open ? closeButton : trigger).focus({ preventScroll: true });
  }
  trigger.addEventListener('click', () => toggle(panel.hidden));
  closeButton.addEventListener('click', () => toggle(false));
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !panel.hidden) toggle(false);
  });
})();

(() => {
  const menu = document.querySelector('.mobile-menu');
  if (!menu) return;
  const trigger = menu.querySelector('.menu-trigger');
  const panel = document.getElementById('mobile-destinations');
  function setOpen(open) {
    panel.hidden = !open;
    trigger.setAttribute('aria-expanded', String(open));
  }
  trigger.addEventListener('click', () => setOpen(panel.hidden));
  document.addEventListener('click', event => {
    if (!menu.contains(event.target)) setOpen(false);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !panel.hidden) {
      setOpen(false);
      trigger.focus({ preventScroll: true });
    }
  });
  window.matchMedia('(max-width: 767px)').addEventListener('change', () => setOpen(false));
  window.addEventListener('pageshow', () => setOpen(false));
})();
