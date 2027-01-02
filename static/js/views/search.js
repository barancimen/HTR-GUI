// Searches the current text of every page with a regular expression. The
// search is kept in the address: #/search?q=...&case=1&document=3

import { get, query as queryString } from '../api.js';
import { attempt, h } from '../dom.js';
import { documentOptions } from './document-select.js';

const STEP = 500; // matches listed at first, and added by "Show more"
const LIMIT = 100000; // the most that the server gives

export async function mount(container, { query }) {
  const pattern = query.get('q') || '';
  const exact = query.get('case') === '1';
  const documentId = query.get('document') || '';
  let limit = history.state?.searchLimit ?? STEP;
  const documents = await get('/documents');

  const input = h('input', {
    id: 'search-pattern', type: 'text', size: 50, value: pattern, spellcheck: 'false',
    autocomplete: 'off', 'aria-describedby': 'search-error search-help',
  });
  const caseBox = h('input', { id: 'search-case', type: 'checkbox', checked: exact });
  const documentSelect = h('select', { id: 'search-document' },
    h('option', { value: '' }, 'All documents'), documentOptions(documents));
  documentSelect.value = documentId;
  const button = h('button', { type: 'submit', class: 'primary' }, 'Search');
  const problem = h('p', { id: 'search-error', class: 'error message-error', role: 'alert', hidden: true });
  const summary = h('p', { class: 'search-summary', role: 'status' });
  const results = h('div', { class: 'search-results' });
  const moreButton = h('button', { type: 'button', class: 'show-more', onclick: () => showMore(limit + STEP) },
    `Show ${STEP} more`);
  const allButton = h('button', { type: 'button', class: 'show-all', onclick: () => showMore(LIMIT) });
  const more = h('p', { class: 'search-more', hidden: true }, moreButton, ' ', allButton);

  function open(q, matchCase) {
    const target = '#/search' + queryString({ q, case: matchCase ? 1 : '', document: documentSelect.value });
    if (target === location.hash) run();
    else location.hash = target; // shows this view again with the new search
  }

  async function run() {
    if (!pattern) return;
    button.disabled = true;
    problem.hidden = true;
    results.replaceChildren();
    more.hidden = true;
    summary.textContent = 'Searching.';
    try {
      await list();
    } catch (error) {
      summary.textContent = '';
      problem.textContent = error.message;
      problem.hidden = false;
    }
    button.disabled = false;
  }

  async function list() {
    const answer = await get('/search' + queryString({ q: pattern, case: exact ? 1 : '', document_id: documentId, limit }));
    summary.textContent = describe(answer);
    results.replaceChildren(...groupMatches(answer.matches));
    more.hidden = !answer.truncated || limit >= LIMIT;
    moreButton.hidden = answer.total - answer.matches.length <= STEP;
    allButton.textContent = `Show all ${answer.total}`;
  }

  // The list is made again with more matches. The focus goes to the first new
  // one, because the buttons may be gone.
  async function showMore(wanted) {
    const before = { limit, shown: results.querySelectorAll('a.search-match').length };
    limit = Math.min(wanted, LIMIT);
    moreButton.disabled = allButton.disabled = true;
    if (await attempt(async () => { await list(); return true; })) {
      results.querySelectorAll('a.search-match')[before.shown]?.focus({ preventScroll: true });
    } else limit = before.limit;
    moreButton.disabled = allButton.disabled = false;
  }

  // Remembers the chosen match in this entry of the browser history, so that
  // the back button returns to the same place in the list.
  results.addEventListener('click', (event) => {
    const link = event.target.closest('a.search-match');
    if (!link) return;
    const index = [...results.querySelectorAll('a.search-match')].indexOf(link);
    history.replaceState({ searchMatch: index, searchLimit: limit }, '');
  });

  async function findUncertain(event) {
    const source = event.currentTarget;
    source.disabled = true;
    const settings = await attempt(() => get('/settings'));
    source.disabled = false;
    // The editor looks for the marks with upper and lower case kept apart.
    if (settings && container.isConnected) open(settings.values.uncertain_regex, true);
  }

  container.classList.add('search-view');
  container.append(
    h('h1', null, 'Search'),
    h('form', {
      class: 'search-form', role: 'search',
      onsubmit: (event) => {
        event.preventDefault();
        open(input.value, caseBox.checked);
      },
    },
      h('p', null, h('label', { for: 'search-pattern' }, 'Pattern to search for'), ' ', input, ' ', button),
      problem,
      h('p', { class: 'search-options' },
        h('label', { for: 'search-document' }, 'Search in'), ' ', documentSelect, ' ',
        caseBox, ' ', h('label', { for: 'search-case' }, 'Match upper and lower case exactly')),
      h('p', { id: 'search-help', class: 'help' },
        'The pattern is a regular expression. Put a backslash before any of the characters ',
        h('code', null, '{ } [ ] ( ) ? . * + ^ $ \\ |'), ' to find the character itself.'),
      h('p', { class: 'actions' },
        h('button', { type: 'button', onclick: findUncertain }, 'Find all uncertain marks'), ' ',
        h('button', { type: 'button', onclick: () => open('\\[Illustration:', false) }, 'Find all illustrations'))),
    summary,
    results,
    more);

  const returnTo = history.state?.searchMatch;
  if (returnTo === undefined) input.focus({ preventScroll: true });
  await run();
  if (returnTo !== undefined && container.isConnected) {
    const links = results.querySelectorAll('a.search-match');
    links[Math.min(returnTo, links.length - 1)]?.focus();
  }
}

function describe({ total, truncated, matches }) {
  if (total === 0) return 'No line matches this pattern.';
  const count = total === 1 ? '1 line matches.' : `${total} lines match.`;
  return truncated ? `${count} The first ${matches.length} are shown.` : count;
}

// The matches arrive in library order, so each document and page is one run.
function groupMatches(matches) {
  const sections = [];
  let documentId = null;
  let pageId = null;
  let list = null;
  for (const match of matches) {
    if (match.document_id !== documentId) {
      documentId = match.document_id;
      pageId = null;
      sections.push(h('section', { class: 'search-document' },
        h('h2', null, h('a', { href: '#/doc/' + documentId }, match.document_name))));
    }
    if (match.page_id !== pageId) {
      pageId = match.page_id;
      list = h('ul');
      sections.at(-1).append(
        h('h3', null, h('a', { href: '#/page/' + pageId }, 'Page ' + match.page_number)), list);
    }
    list.append(h('li', null,
      h('a', { class: 'search-match', href: `#/page/${pageId}?line=${match.line_number}` },
        h('span', { class: 'search-line-number' }, 'Line ' + match.line_number), ': ',
        h('span', { class: 'search-line' }, highlight(match.line, match.spans)))));
  }
  return sections;
}

function highlight(line, spans) {
  const parts = [];
  let end = 0;
  for (const [from, to] of spans) {
    parts.push(line.slice(end, from), h('mark', null, line.slice(from, to)));
    end = to;
  }
  parts.push(line.slice(end));
  return parts;
}
