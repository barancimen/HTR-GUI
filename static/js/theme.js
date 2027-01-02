// The button that switches between light and dark. The app follows the system
// as long as the chosen look is the system's own. index.html applies the
// remembered choice before the page is drawn, so that it does not flash in
// the other colours.

import { recall, remember } from './storage.js';

const KEY = 'htr.theme';
const root = document.documentElement;
const system = matchMedia('(prefers-color-scheme: dark)');

export function setUpThemeButton(button) {
  let choice = recall(KEY);
  const systemTheme = () => (system.matches ? 'dark' : 'light');
  const other = () => ((choice ?? systemTheme()) === 'dark' ? 'light' : 'dark');

  function show() {
    root.style.colorScheme = choice ?? '';
    button.title = `Switch to ${other()} mode`;
    button.setAttribute('aria-label', button.title);
  }

  button.addEventListener('click', () => {
    const wanted = other();
    choice = wanted === systemTheme() ? null : wanted;
    remember(KEY, choice);
    show();
  });
  system.addEventListener('change', show);
  // Another tab changed the choice. The key is null when all was cleared.
  window.addEventListener('storage', ({ key }) => {
    if (key !== KEY && key !== null) return;
    choice = recall(KEY);
    show();
  });
  show();
}
