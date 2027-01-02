// The shell: picks a view from the address and shows the queue in the menu.
//
// Each view is a module in ./views/ that exports
//
//   export async function mount(container, { params, query }) { ... }
//
// params holds the numbered parts of the address (for #/page/12 it is
// { id: 12 }, for #/doc/3/page/150 it is { id: 3, number: 150 }) and query
// is a URLSearchParams. mount may return a function,
// which is awaited before the next view is shown. Use it to save pending
// work and stop timers.

import { ApiError, get, UNREACHABLE } from './api.js';
import { clear, h, toast } from './dom.js';
import { keepSelectWidths } from './select-width.js';
import { setUpThemeButton } from './theme.js';

const routes = [
  { pattern: /^\/$/, name: 'documents', module: './views/library.js' },
  { pattern: /^\/doc\/(\d+)$/, name: 'documents', module: './views/document.js' },
  { pattern: /^\/doc\/(\d+)\/page\/(\d+)$/, name: 'documents', module: './views/goto.js' },
  { pattern: /^\/page\/(\d+)$/, name: 'documents', module: './views/page.js' },
  { pattern: /^\/examples$/, name: 'examples', module: './views/examples.js' },
  { pattern: /^\/search$/, name: 'search', module: './views/search.js' },
  { pattern: /^\/prompt$/, name: 'prompt', module: './views/prompt.js' },
  { pattern: /^\/settings$/, name: 'settings', module: './views/settings.js' },
  { pattern: /^\/jobs$/, name: 'jobs', module: './views/jobs.js' },
];

const TITLES = {
  documents: 'Documents', examples: 'Examples', search: 'Search',
  prompt: 'Prompt', settings: 'Settings', jobs: 'Queue',
};

const main = document.getElementById('app-main');
keepSelectWidths(main);
setUpThemeButton(document.getElementById('theme-button'));
let unmount = null;
let leaving = Promise.resolve(); // settles when every view that was left has saved its work
let navigation = 0;

// A module that cannot be fetched gives a TypeError with a technical text.
async function load(path) {
  try {
    return await import(path);
  } catch (error) {
    if (!(error instanceof TypeError)) throw error;
    console.error(error);
    throw new ApiError(0, UNREACHABLE);
  }
}

function leave(view) {
  leaving = leaving.then(view).catch((error) => toast(error.message, 'error'));
  return leaving;
}

async function navigate() {
  const current = ++navigation;
  const hash = location.hash.replace(/^#/, '') || '/';
  const [path, search = ''] = hash.split('?');
  const route = routes.find((candidate) => candidate.pattern.test(path));

  if (unmount) {
    const view = unmount;
    unmount = null;
    leave(view);
  }
  // The address may have changed again meanwhile. Every call waits here, so
  // that no view reads what an earlier one is still saving.
  await leaving;
  if (current !== navigation) return;

  clear(main);
  for (const link of document.querySelectorAll('#app-nav a')) {
    const active = Boolean(route) && link.dataset.route === route.name;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  // A view may choose a more exact title when it is mounted.
  document.title = (route ? TITLES[route.name] + ' - ' : '') + 'Handwriting transcription';
  if (!route) {
    main.appendChild(h('p', null, 'This page does not exist.'));
    return;
  }

  const container = h('div', { class: 'view' });
  main.appendChild(container);
  const [, id, number] = path.match(route.pattern);
  const params = {};
  if (id !== undefined) params.id = Number(id);
  if (number !== undefined) params.number = Number(number);
  try {
    const view = await load(route.module);
    const result = await view.mount(container, { params, query: new URLSearchParams(search) });
    if (current === navigation) unmount = typeof result === 'function' ? result : null;
    else if (typeof result === 'function') await leave(result);
  } catch (error) {
    console.error(error);
    clear(container).append(
      h('p', { class: 'error' }, 'This view could not be shown. ' + error.message),
      h('p', { class: 'actions' }, h('button', { type: 'button', onclick: navigate }, 'Try again')));
  }
}

// Shows how many pages are running, waiting, in batches or failed next to "Queue".
async function refreshQueue() {
  const link = document.getElementById('nav-jobs');
  try {
    const { counts } = await get('/jobs');
    const parts = [];
    if (counts.running) parts.push(counts.running + ' running');
    if (counts.queued) parts.push(counts.queued + ' waiting');
    if (counts.batch) parts.push(counts.batch + ' in batches');
    if (counts.error) parts.push(counts.error + ' failed');
    link.textContent = parts.length ? `Queue (${parts.join(', ')})` : 'Queue';
    link.classList.toggle('has-errors', counts.error > 0);
  } catch (error) {
    link.textContent = 'Queue';
  }
}

// The wheel would change the number in a focused field instead of scrolling.
document.addEventListener('wheel', ({ target }) => {
  if (target === document.activeElement && target.type === 'number') target.blur();
}, { passive: true });

window.addEventListener('hashchange', navigate);
navigate();
refreshQueue();
setInterval(refreshQueue, 3000);
