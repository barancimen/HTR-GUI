// The button that switches between light and dark. Until it is used, the app
// follows the system. index.html applies the remembered choice before the
// page is drawn, so that it does not flash in the other colours.

import { recall, remember } from './storage.js';

const root = document.documentElement;
const system = matchMedia('(prefers-color-scheme: dark)');

export function setUpThemeButton(button) {
  const isDark = () => (recall('htr.theme') ?? (system.matches ? 'dark' : 'light')) === 'dark';
  let dark = isDark();

  function show() {
    button.title = dark ? 'Switch to light mode' : 'Switch to dark mode';
    button.setAttribute('aria-label', button.title);
  }

  button.addEventListener('click', () => {
    dark = !dark;
    root.style.colorScheme = dark ? 'dark' : 'light';
    remember('htr.theme', dark ? 'dark' : 'light');
    show();
  });
  system.addEventListener('change', () => {
    if (!root.style.colorScheme) dark = system.matches;
    show();
  });
  show();
}
