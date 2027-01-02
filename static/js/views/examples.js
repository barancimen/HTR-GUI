// The examples view: how well the model reads each handwriting style, and
// which corrected pages are sent along with every request to help it.

import { get, patch, post } from '../api.js';
import { createBatchChoice } from '../batch-choice.js';
import { attempt, formatPercent, h, toast } from '../dom.js';
import { choosePages, countPages, sortStyles, styleLabel, summarizeStyles } from './examples/model.js';
import { createPageTable } from './examples/page-table.js';

const POLL_MS = 2500;
const STYLES_LIST_ID = 'examples-styles';
const LIST_STEP = 100;  // rows listed at first, and added by "Show more"

// Kept while the app is open, so that looking at a page and coming back
// does not lose them.
const filters = { style: null, examples: 'all', sort: 'library' };
const styleSort = { key: 'mean_cer', descending: true };
const selected = new Set();
let listed = LIST_STEP; // how many of the matching pages may be listed
let filtersChosen = false;

// What the pages depend on: how many jobs are in which state.
async function queueState() {
  const { counts, batches } = await get('/jobs');
  return JSON.stringify([counts, batches.map(({ id, status }) => [id, status])]);
}

export async function mount(container) {
  let pages = [];
  let pagesById = new Map();
  let maxExamples = 0;
  let changes = 0;        // grows with every saved change, to notice outdated answers
  let loadedFor = null;   // the state of the queue that the shown pages belong to
  let orderOutdated = false;
  let busy = false;       // an action on the selected pages is running
  let left = false;
  let timer = null;
  let matching = [];      // the ids of the pages that match the filters, listed or not
  const written = new Map();

  // --- The parts of the view ---

  const stylesList = h('datalist', { id: STYLES_LIST_ID });
  const empty = h('section', { class: 'examples-empty', hidden: true },
    h('p', null, 'There are no corrected pages yet, so nothing can be sent as an example.'),
    h('p', null, 'To get one, open a transcribed page from ', h('a', { href: '#/' }, 'your documents'),
      ', correct its text and tick "Corrected". The page then appears here.'));

  const summary = h('p', { class: 'examples-summary' });
  const stylesBody = h('tbody');
  const styleColumns = [
    ['style', 'Style'],
    ['corrected', 'Corrected pages'],
    ['examples', 'Used as examples'],
    ['mean_cer', 'Average error rate'],
    ['measured', 'Pages measured'],
  ].map(([key, label]) => ({
    key,
    header: h('th', { scope: 'col' }, h('button', { type: 'button', onclick: () => sortStylesBy(key) }, label)),
  }));

  const styleFilter = h('select', {
    onchange: () => filterByStyle(styleFilter.value === 'all' ? null : styleFilter.value.slice(1)),
  });
  const examplesFilter = h('select', { onchange: () => { filters.examples = examplesFilter.value; arrange(true); } },
    h('option', { value: 'all' }, 'All corrected pages'),
    h('option', { value: 'only' }, 'Only examples'),
    h('option', { value: 'not' }, 'Only pages that are not examples'));
  const sortSelect = h('select', { onchange: () => { filters.sort = sortSelect.value; arrange(true); } },
    h('option', { value: 'library' }, 'Library order'),
    h('option', { value: 'error' }, 'Error rate, worst first'),
    h('option', { value: 'style' }, 'Style'));
  examplesFilter.value = filters.examples;
  sortSelect.value = filters.sort;

  const shownCount = h('p', { class: 'examples-shown', role: 'status' });
  const moreButton = h('button', { type: 'button', class: 'show-more', onclick: () => listMore(LIST_STEP) },
    `Show ${LIST_STEP} more`);
  const allButton = h('button', { type: 'button', class: 'show-all', onclick: () => listMore(Infinity) });
  const more = h('p', { class: 'examples-more', hidden: true }, moreButton, ' ', allButton);
  const selectMatchingButton = h('button', { type: 'button', class: 'select-matching', onclick: () => select(matching) });
  const selectedCount = h('p', { class: 'examples-selected', role: 'status' });
  const bulkStyle = h('input', {
    type: 'text', class: 'bulk-style', list: STYLES_LIST_ID, autocomplete: 'off',
  });
  const action = (label, run) => h('button', { type: 'button', onclick: () => runAction(run) }, label);
  const actions = [
    action('Use as examples', (ids) => changeSelected(ids, { is_example: true },
      (count) => `${countPages(count)} will be used as examples.`)),
    action('Stop using as examples', (ids) => changeSelected(ids, { is_example: false },
      (count) => `${countPages(count)} will not be used as examples.`)),
    action('Set the style', (ids) => {
      const style = bulkStyle.value.trim();
      return changeSelected(ids, { style }, (count) => (style
        ? `The style of ${countPages(count)} is now "${style}".`
        : `The style of ${countPages(count)} was removed.`));
    }),
    action('Send again to measure the error rate', sendAgain),
  ];
  const [useButton, stopButton, styleButton, sendButton] = actions;
  const batchChoice = createBatchChoice();

  const table = createPageTable({
    selected,
    stylesListId: STYLES_LIST_ID,
    onSelect: showSelection,
    onChange: changePage,
  });

  const content = h('div', { class: 'examples-content', hidden: true },
    summary,
    h('section', { class: 'examples-styles' },
      h('h2', null, 'Handwriting styles'),
      h('p', null, 'Choose a style to see only its pages below. Choose it again to see every page.'),
      h('table', { class: 'style-table' },
        h('thead', null, h('tr', null, styleColumns.map((column) => column.header))),
        stylesBody)),
    h('section', { class: 'examples-pages' },
      h('h2', null, 'Corrected pages'),
      h('div', { class: 'examples-filters' },
        h('label', null, 'Style ', styleFilter), ' ',
        h('label', null, 'Show ', examplesFilter), ' ',
        h('label', null, 'Sort by ', sortSelect)),
      shownCount,
      h('div', { class: 'examples-actions', role: 'group', 'aria-label': 'Selected pages' },
        selectedCount,
        h('p', null,
          h('button', { type: 'button', class: 'select-all', onclick: () => select(table.shownIds()) }, 'Select all shown'), ' ',
          selectMatchingButton, ' ',
          h('button', { type: 'button', class: 'select-none', onclick: () => select(null) }, 'Select none')),
        h('p', null, useButton, ' ', stopButton),
        h('p', null, h('label', null, 'Style for the selected pages ', bulkStyle), ' ', styleButton,
          ' Leave it empty to remove the style.'),
        h('p', null, sendButton, ' ', batchChoice.element,
          ' This transcribes the selected pages again with the examples you have now, so you can see whether they help.'
          + ' Your corrected text is not replaced.')),
      table.element,
      more));

  container.append(
    h('h1', null, 'Examples'),
    h('p', { class: 'examples-intro' },
      'You can send some of your corrected pages along with every request, so that the model can learn your handwriting from them.'
      + ' A style is a name you give to pages that look alike, such as "pencil" or "fast notes", and the table shows how well the model reads each one.'
      + ' The error rate is how much the newest transcription by the model differs from your corrected text, so a style with a high error rate needs more examples.'),
    stylesList, empty, content);

  // --- Loading and showing ---

  async function load() {
    let overview;
    let styles;
    let seen;
    do {
      seen = changes;
      [overview, styles] = await Promise.all([get('/examples/overview'), get('/styles')]);
      if (left) return;
    } while (seen !== changes);
    pages = overview.pages;
    pagesById = new Map(pages.map((page) => [page.id, page]));
    maxExamples = overview.max_examples;
    for (const id of selected) if (!pagesById.has(id)) selected.delete(id);
    matching = matching.filter((id) => pagesById.has(id));
    showStyleNames(styles);
    table.update(pages);
    showNumbers();
  }

  // Fills a part again only when its content is another one. New buttons and
  // options would take away the focus, close an open list and lose a click.
  function fill(node, content, build) {
    const key = JSON.stringify(content);
    if (written.get(node) === key) return;
    written.set(node, key);
    node.replaceChildren(...build());
  }

  function showStyleNames(styles) {
    fill(stylesList, styles, () => styles.map((style) => h('option', { value: style })));
  }

  // Everything except the order of the list, which arrange() decides.
  function showNumbers() {
    empty.hidden = pages.length > 0;
    content.hidden = pages.length === 0;
    const examples = pages.filter((page) => page.is_example).length;
    fill(summary, [pages.length, examples, maxExamples], () => [
      `You have ${pages.length} corrected ${pages.length === 1 ? 'page' : 'pages'}, and ${examples} of them `
      + `${examples === 1 ? 'is' : 'are'} ticked as ${examples === 1 ? 'an example' : 'examples'}. At most `,
      h('a', { href: '#/settings' }, `${maxExamples} ${maxExamples === 1 ? 'example is' : 'examples are'} sent with one request`),
      '.']);

    const styles = summarizeStyles(pages);
    showStyleTable(styles);
    // The chosen style stays in the list even when its last page got another.
    if (filters.style !== null && !styles.some((row) => row.style === filters.style)) {
      styles.push({ style: filters.style, corrected: 0 });
    }
    fill(styleFilter, styles.map((row) => [row.style, row.corrected]), () => [
      h('option', { value: 'all' }, 'All styles'),
      ...styles.map((row) => h('option', { value: '=' + row.style }, `${styleLabel(row.style)} (${row.corrected})`))]);
    const value = filters.style === null ? 'all' : '=' + filters.style;
    if (styleFilter.value !== value) styleFilter.value = value;
    showSelection();
  }

  function showStyleTable(styles) {
    for (const { key, header } of styleColumns) {
      if (key === styleSort.key) header.setAttribute('aria-sort', styleSort.descending ? 'descending' : 'ascending');
      else header.removeAttribute('aria-sort');
    }
    const focused = stylesBody.contains(document.activeElement) ? document.activeElement.dataset.style : null;
    const sorted = sortStyles(styles, styleSort);
    fill(stylesBody, [filters.style, sorted], () => sorted.map((row) => h('tr', null,
      h('th', { scope: 'row' }, h('button', {
        type: 'button',
        class: 'choose-style',
        dataset: { style: row.style },
        'aria-pressed': String(row.style === filters.style),
        onclick: () => filterByStyle(row.style === filters.style ? null : row.style),
      }, styleLabel(row.style))),
      h('td', null, row.corrected),
      h('td', null, row.examples),
      h('td', null, row.mean_cer === null ? 'Not measured' : formatPercent(row.mean_cer)),
      h('td', null, row.measured))));
    if (focused !== null) {
      const button = [...stylesBody.querySelectorAll('button')].find((item) => item.dataset.style === focused);
      if (button !== document.activeElement) button?.focus();
    }
  }

  function sortStylesBy(key) {
    styleSort.descending = styleSort.key === key ? !styleSort.descending : key !== 'style';
    styleSort.key = key;
    showStyleTable(summarizeStyles(pages));
  }

  function filterByStyle(style) {
    filters.style = style;
    showNumbers();
    arrange(true);
  }

  // Applies the filters and the order. This does not happen after a change
  // to a single page: the row would jump away from under the mouse.
  // Only the first pages are listed, because there can be thousands, and a
  // new choice of filters starts with a short list again.
  function arrange(fromTheTop = false) {
    orderOutdated = false;
    if (fromTheTop) listed = LIST_STEP;
    const chosen = choosePages(pages, filters);
    matching = chosen.map((page) => page.id);
    table.show(chosen.slice(0, listed));
    more.hidden = matching.length <= listed;
    moreButton.hidden = matching.length - listed <= LIST_STEP;
    allButton.textContent = `Show all ${matching.length}`;
    selectMatchingButton.hidden = matching.length <= listed;
    selectMatchingButton.textContent = `Select all ${matching.length} matching`;
    showSelection();
  }

  function listMore(count) {
    listed += count;
    arrange();
  }

  function showSelection() {
    const shown = new Set(table.shownIds());
    if (!matching.length) shownCount.textContent = 'No corrected page matches these filters.';
    else if (shown.size < matching.length) {
      shownCount.textContent = `${matching.length} of ${countPages(pages.length)} match, and the first ${shown.size} are listed.`;
    } else shownCount.textContent = `${shown.size} of ${countPages(pages.length)} shown.`;
    const hidden = [...selected].filter((id) => !shown.has(id)).length;
    selectedCount.textContent = (selected.size ? `${countPages(selected.size)} selected.` : 'No pages are selected.')
      + (hidden ? ` ${hidden} of them ${hidden === 1 ? 'is' : 'are'} not in the list below.` : '');
    for (const button of actions) button.disabled = busy || selected.size === 0;
  }

  // --- Changes ---

  function select(ids) {
    if (ids) ids.forEach((id) => selected.add(id));
    else selected.clear();
    table.updateSelection();
    showSelection();
  }

  async function changePage(id, values) {
    await attempt(async () => {
      const { style, is_example, status } = await patch('/pages/' + id, values);
      changes += 1;
      const page = pagesById.get(id);
      if (!page || left) return;
      Object.assign(page, { style, is_example, status });
      table.update(pages);
      showNumbers();
      if (values.style !== undefined) showStyleNames(await get('/styles'));
    });
  }

  async function runAction(run) {
    busy = true;
    showSelection();
    await attempt(async () => {
      await table.saved();
      if (await run([...selected]) === false) return;
      await load();
      if (!left) arrange();
    });
    busy = false;
    showSelection();
  }

  async function changeSelected(ids, values, describe) {
    const { updated } = await post('/pages/bulk', { page_ids: ids, ...values });
    changes += 1;
    toast(describe(updated));
  }

  async function sendAgain(ids) {
    const sendable = ids.map((id) => pagesById.get(id))
      .filter((page) => !page.missing && !['queued', 'running'].includes(page.job_status));
    if (!batchChoice.confirm(sendable.length)) return false;
    const { queued, skipped } = await post('/transcribe', { page_ids: ids, batch: batchChoice.chosen() });
    changes += 1;
    toast(`${countPages(queued)} will be transcribed again.`
      + (skipped ? ` ${countPages(skipped)} ${skipped === 1 ? 'was' : 'were'} skipped, because the scan is missing or the page is already waiting.` : ''));
    return true;
  }

  // --- Following the queue ---

  // Loads the pages only when the queue has changed, because there can be
  // thousands of them and a batch can take two days. The queue is read first,
  // so that a change in between is noticed in the next round. A failure is
  // not reported, because the next round tries again.
  async function follow() {
    try {
      const state = await queueState();
      if (left) return;
      if (state !== loadedFor) {
        await load();
        loadedFor = state;
        orderOutdated = true;
      }
      if (!left && orderOutdated && !table.hasFocus()) arrange();
    } catch (error) { /* see above */ }
    if (!left) timer = setTimeout(follow, POLL_MS);
  }

  loadedFor = await queueState().catch(() => null);
  await load();
  // With many corrected pages, the ones that are sent to the model are the
  // ones to look at first. This is decided once, and not against a choice
  // the user made.
  if (!filtersChosen && pages.length > LIST_STEP && pages.some((page) => page.is_example)) {
    filters.examples = examplesFilter.value = 'only';
  }
  filtersChosen = true;
  if (filters.style !== null && !pages.some((page) => page.style === filters.style)) {
    filterByStyle(null);
  } else {
    arrange();
  }
  timer = setTimeout(follow, POLL_MS);

  return async () => {
    left = true;
    clearTimeout(timer);
    // Leaving the input saves a style that is still being typed.
    if (table.hasFocus()) document.activeElement.blur();
    await table.saved();
  };
}
