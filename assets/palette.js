'use strict';
(() => {
  const key = 'wenbo-reading-palette';
  const allowed = new Set(['navy', 'ink', 'paper', 'wine']);
  const valid = value => allowed.has(value) ? value : 'navy';
  let current = 'navy';
  try { current = valid(localStorage.getItem(key)); } catch (_) {}
  const root = document.documentElement;
  root.dataset.wenboTheme = current;
  document.addEventListener('DOMContentLoaded', () => {
    const chooser = document.querySelector('.site-palette');
    if (!chooser) return;
    const buttons = Array.from(chooser.querySelectorAll('[data-palette]'));
    const summary = chooser.querySelector('summary');
    const menu = document.querySelector('.site-menu');
    function apply(value, persist) {
      current = valid(value);
      root.dataset.wenboTheme = current;
      buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.palette === current)));
      if (persist) { try { localStorage.setItem(key, current); } catch (_) {} }
    }
    apply(current, false);
    chooser.hidden = false;
    buttons.forEach(button => button.addEventListener('click', () => {
      apply(button.dataset.palette, true);
      chooser.open = false;
      summary.focus();
    }));
    chooser.addEventListener('toggle', () => {
      if (chooser.open && menu) menu.open = false;
    });
    if (menu) menu.addEventListener('toggle', () => {
      if (menu.open) chooser.open = false;
    });
    document.addEventListener('pointerdown', event => {
      if (!chooser.contains(event.target)) chooser.open = false;
    });
    chooser.addEventListener('keydown', event => {
      if (event.key === 'Escape' && chooser.open) {
        event.preventDefault();
        chooser.open = false;
        summary.focus();
      }
    });
    window.addEventListener('storage', event => {
      if (event.key === key || event.key === null) apply(event.newValue, false);
    });
  });
})();
