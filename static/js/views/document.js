// One document: all its pages on one screen, and actions on many pages at once.

import { get, imageUrl, patch, post } from '../api.js';
import { createBatchChoice } from '../batch-choice.js';
import { attempt, h, toast } from '../dom.js';
import { continueAddress, continueText } from '../place.js';
import { recall, remember } from '../storage.js';
import { createDocumentSelect } from './document-select.js';

const POLL_MS = 3000;
const STATUSES = { new: 'New', transcribed: 'Transcribed', corrected: 'Corrected' };
const JOBS = {
  queued: 'waiting in the queue', running: 'being transcribed', error: 'the last transcription failed',
};
const BATCH_JOBS = { queued: 'waiting for a batch', running: 'in a batch' };

const count = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;
const pagesWere = (n) => count(n, 'page was', 'pages were');
const isWaiting = (page) => page.job_status === 'queued' || page.job_status === 'running';

// The filters and the selected pages of each document, kept while the app is
// open, so that looking at a page and coming back does not lose them.
const choices = new Map();

export async function mount(container, { params }) {
  const url = '/documents/' + params.id;
  let closed = false;
  let timer = null;
  let request = 0;
  let pollFailed = false;
  let doc = null;
  let anchor = null; // the page whose box was clicked last, for shift+click
  let thumbKey = Date.now(); // the rotation may have changed since the last visit
  let withScans = recall('htr.pages') === 'scans';
  const busy = new Set();
  const cells = new Map(); // page id -> cell
  if (!choices.has(params.id)) {
    choices.set(params.id, { status: '', style: 'all', uncertain: false, failed: false, selected: new Set() });
  }
  const chosen = choices.get(params.id);
  const { selected } = chosen; // page ids

  const documents = await get('/documents');

  // --- Parts of the page ---

  const title = h('h1');
  const counts = h('p', { class: 'document-counts' });
  const missingNotice = h('p', { class: 'missing-notice', hidden: true },
    'The file of this document is missing from the scans folder. Put it back and scan the folder again.');
  const continueLink = h('a', { class: 'continue-link' });
  const batchChoice = createBatchChoice(nameTranscribeButton);
  const transcribeNewButton = button('Transcribe new pages', 'transcribe-new-button', () => transcribe(
    { document_id: params.id, only_new: true }, doc.sendable_count, 'new page'));
  const resetImageButton = button('Remove these image settings', 'reset-image-settings-button', resetImageSettings);
  const imageNotice = h('p', { class: 'image-settings-notice', hidden: true },
    'This document has its own image settings, which are used instead of the general ones. ', resetImageButton);

  const statusFilter = h('select', { id: 'filter-status', onchange: applyFilters },
    h('option', { value: '' }, 'All'),
    Object.entries(STATUSES).map(([value, label]) => h('option', { value }, label)));
  const styleFilter = h('select', { id: 'filter-style', onchange: applyFilters });
  const uncertainFilter = h('input', { type: 'checkbox', id: 'filter-uncertain', onchange: applyFilters });
  const failedFilter = h('input', { type: 'checkbox', id: 'filter-failed', onchange: applyFilters });
  statusFilter.value = chosen.status;
  uncertainFilter.checked = chosen.uncertain;
  failedFilter.checked = chosen.failed;
  const pageInput = h('input', {
    type: 'text', inputmode: 'numeric', size: 4, autocomplete: 'off', class: 'page-number-input',
  });
  const layouts = [['numbers', 'Numbers'], ['scans', 'Scans']].map(([value, label]) => h('label', null,
    h('input', {
      type: 'radio', name: 'pages-layout', value, checked: (value === 'scans') === withScans,
      onchange() { showScans(value === 'scans'); },
    }), ' ', label));

  const selectionCount = h('span', { class: 'selection-count', role: 'status' });
  const styleInput = h('input', {
    type: 'text', id: 'style-name', list: 'style-names', autocomplete: 'off',
    title: 'A style is a name you give to a kind of handwriting, such as pencil or fast notes. '
      + 'It lets you choose example pages for each kind.',
  });
  const styleList = h('datalist', { id: 'style-names' });
  const setStyleButton = button('Set the style', 'set-style-button', setStyle);
  const selectionButtons = [
    button('Transcribe', 'transcribe-selected-button', () => transcribe({ page_ids: [...selected] },
      doc.pages.filter((page) => selected.has(page.id) && !page.missing && !isWaiting(page)).length, 'page')),
    button('Mark as corrected', 'mark-corrected-button',
      () => change({ status: 'corrected' }, 'marked as corrected')),
    button('Mark as not corrected', 'mark-not-corrected-button',
      () => change({ status: 'transcribed' }, 'marked as not corrected')),
    button('Use as examples', 'use-examples-button',
      () => change({ is_example: true }, 'chosen as examples')),
    button('Stop using as examples', 'stop-examples-button',
      () => change({ is_example: false }, 'removed from the examples')),
  ];
  selectionButtons[3].title = 'Only examples that are marked as corrected are sent to the model.';
  const clearStyleButton = button('Clear the style', 'clear-style-button',
    () => change({ style: '' }, 'left without a style'));
  const selectionBar = h('div', { class: 'selection-bar', hidden: true },
    selectionCount,
    selectionButtons.slice(),
    h('form', { class: 'style-form', onsubmit: (event) => { event.preventDefault(); run(setStyleButton, setStyle); } },
      h('label', { for: 'style-name' }, 'Style'), styleInput, styleList, setStyleButton, clearStyleButton),
    h('button', { type: 'button', class: 'clear-selection-button', onclick: () => selectShown(() => false) },
      'Select none'));
  selectionButtons.push(setStyleButton, clearStyleButton);

  const grid = h('div', { class: 'page-grid' });
  const noMatches = h('p', { class: 'empty', hidden: true }, 'No pages match these filters.');

  const selectButton = (label, className, matches) => h('button', {
    type: 'button', class: className, onclick: () => selectShown(matches),
  }, label);
  const sample = (status) => h('span', { class: 'page-cell', dataset: { status } }, STATUSES[status]);

  const view = h('div', { class: 'document-view' },
    h('p', { class: 'document-nav' },
      h('a', { class: 'back-link', href: '#/' }, 'Back to all documents'),
      h('label', null, 'Go to ', createDocumentSelect(documents, params.id, (other) => `#/doc/${other.id}`))),
    h('div', { class: 'document-head' }, title, counts,
      h('span', { class: 'document-actions document-continue' }, continueLink, transcribeNewButton, batchChoice.element,
        h('a', { class: 'download-link', href: `/api/documents/${params.id}/export.md` }, 'Download as Markdown'))),
    missingNotice,
    imageNotice,
    h('div', { class: 'page-filters' },
      h('label', null, 'Status ', statusFilter),
      h('label', null, 'Style ', styleFilter),
      h('label', null, uncertainFilter, ' With uncertain marks'),
      h('label', null, failedFilter, ' Failed'),
      h('form', { class: 'page-jump', onsubmit: goToPage }, h('label', null, 'Go to page ', pageInput)),
      h('span', { class: 'pages-layout', role: 'radiogroup', 'aria-label': 'How the pages are shown' }, layouts)),
    h('div', { class: 'selection-helpers', title: 'To select a range, click one box, then hold Shift and click another.' },
      h('span', null, 'Select'),
      selectButton('All', 'select-all-button', () => true),
      selectButton('None', 'select-none-button', () => false),
      selectButton('New', 'select-new-button', (page) => page.status === 'new'),
      selectButton('Transcribed', 'select-transcribed-button', (page) => page.status === 'transcribed'),
      selectButton('Corrected', 'select-corrected-button', (page) => page.status === 'corrected'),
      h('span', { class: 'grid-legend' },
        sample('new'), sample('transcribed'), sample('corrected'),
        h('span', null, h('span', { class: 'page-uncertain' }, '3'), ' uncertain marks'),
        h('span', null, h('span', { class: 'page-example' }, '\u2605'), ' example'),
        h('span', { class: 'page-cell', dataset: { job: 'queued' } }, 'In the queue'),
        h('span', { class: 'page-cell', dataset: { job: 'error' } }, 'Failed'))),
    noMatches, grid, selectionBar);

  function nameTranscribeButton() {
    selectionButtons[0].textContent = batchChoice.chosen() ? 'Transcribe as a batch' : 'Transcribe';
  }
  nameTranscribeButton();

  // --- Buttons ---

  function button(label, className, action) {
    const node = h('button', { type: 'button', class: className, onclick: () => run(node, action) }, label);
    return node;
  }

  // Runs an action with its button disabled.
  async function run(node, action) {
    if (busy.has(node) || node.disabled) return;
    busy.add(node);
    node.disabled = true;
    await attempt(action);
    busy.delete(node);
    node.disabled = false;
    updateButtons();
  }

  function updateButtons() {
    const disable = (node, condition) => { node.disabled = busy.has(node) || condition; };
    disable(transcribeNewButton, doc.sendable_count === 0);
    for (const node of selectionButtons) disable(node, selected.size === 0);
  }

  // --- Loading and showing the pages ---

  async function load() {
    const mine = ++request;
    clearTimeout(timer);
    let loaded;
    try {
      loaded = await get(url);
    } catch (error) {
      // Nothing follows a view that could not be opened.
      if (doc && !closed && mine === request) schedule();
      throw error;
    }
    if (closed || mine !== request) return;
    doc = loaded;
    show();
    if (doc.pages.some(isWaiting)) schedule();
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      try {
        await load();
        pollFailed = false;
      } catch (error) {
        if (closed) return;
        if (!pollFailed) toast(error.message, 'error');
        pollFailed = true;
      }
    }, POLL_MS);
  }

  // They are only suggestions, so the view works without them.
  async function loadStyles() {
    const styles = await get('/styles').catch(() => []);
    styleList.replaceChildren(...styles.map((value) => h('option', { value })));
  }

  // Cells are kept and only changed where a page changed, so that a reload
  // does not move the grid or load the pictures again.
  function show() {
    title.textContent = doc.name;
    counts.textContent = `${count(doc.page_count, 'page')}: ${doc.counts.new} new, `
      + `${doc.counts.transcribed} transcribed, ${doc.counts.corrected} corrected.`;
    missingNotice.hidden = !doc.missing;
    imageNotice.hidden = doc.preprocess === null;
    continueLink.href = continueAddress(doc);
    continueLink.textContent = continueText(doc);
    pageInput.title = `Type a page number from 1 to ${doc.page_count} and press Enter`;

    const ids = new Set(doc.pages.map((page) => page.id));
    for (const [id, cell] of cells) {
      if (ids.has(id)) continue;
      cell.node.remove();
      cells.delete(id);
    }
    for (const id of selected) if (!ids.has(id)) selected.delete(id);
    let next = grid.firstChild;
    for (const page of doc.pages) {
      let cell = cells.get(page.id);
      if (!cell) cells.set(page.id, cell = makeCell(page));
      cell.update(page);
      if (cell.node === next) next = next.nextSibling;
      else grid.insertBefore(cell.node, next);
    }
    grid.classList.toggle('with-scans', withScans);
    updateStyleFilter();
    applyFilters();
  }

  // A cell says everything about its page in a small space: the shade is the
  // status, and the rest is in the words shown when the cell is pointed at.
  function makeCell(page) {
    const href = `#/page/${page.id}`;
    const checkbox = h('input', { type: 'checkbox', class: 'page-checkbox', onclick: (event) => toggle(page.id, event) });
    const scan = h('a', { class: 'page-scan', href, tabindex: '-1' });
    const number = h('a', { class: 'page-number', href });
    const uncertain = h('span', { class: 'page-uncertain' });
    const example = h('span', { class: 'page-example' }, '\u2605');
    const caption = h('span', { class: 'page-caption' });
    const node = h('div', { class: 'page-cell', dataset: { pageId: page.id } },
      scan, h('span', { class: 'page-line' }, checkbox, number, uncertain, example), caption);
    let shown = '';
    const cell = {
      node, checkbox, page,
      update(next) {
        cell.page = next;
        const state = JSON.stringify(next);
        if (state !== shown) {
          shown = state;
          const marks = next.uncertain_count;
          const facts = [
            STATUSES[next.status].toLowerCase(),
            next.style && `style ${next.style}`,
            marks && count(marks, 'uncertain mark'),
            next.is_example && 'used as an example',
            (next.job_batch ? BATCH_JOBS : JOBS)[next.job_status],
            next.missing && 'the scan is missing',
          ].filter(Boolean);
          node.dataset.status = next.status;
          node.dataset.job = next.job_status || '';
          node.classList.toggle('missing', next.missing);
          node.title = `Page ${next.page_number}: ${facts.join(', ')}`;
          checkbox.setAttribute('aria-label', `Select page ${next.page_number}`);
          number.textContent = next.page_number;
          uncertain.textContent = marks || '';
          uncertain.hidden = !marks;
          example.hidden = !next.is_example;
          caption.textContent = facts.slice(0, next.style ? 2 : 1).join(', ');
        }
        cell.showScan();
      },
      // The picture is only asked for when scans are shown.
      showScan(again = false) {
        if (!withScans) return;
        const wanted = cell.page.missing ? 'none' : 'image';
        if (!again && scan.dataset.shows === wanted) return;
        scan.dataset.shows = wanted;
        // "loading" has to be set before "src" to have an effect.
        scan.replaceChildren(cell.page.missing ? 'No scan' : h('img', {
          class: 'page-thumb', loading: 'lazy', width: 120, height: 160,
          alt: `Scan of page ${cell.page.page_number}`, src: imageUrl(cell.page.id, 'thumb', null, thumbKey),
        }));
      },
    };
    return cell;
  }

  function showScans(wanted) {
    withScans = wanted;
    remember('htr.pages', wanted ? 'scans' : 'numbers');
    grid.classList.toggle('with-scans', withScans);
    for (const cell of cells.values()) cell.showScan();
  }

  // --- Filters ---

  // Names of styles are written with "=" in front, so that no name can be
  // confused with "all" or "none".
  function updateStyleFilter() {
    const current = styleFilter.value || chosen.style;
    const styles = new Set(doc.pages.map((page) => page.style).filter(Boolean));
    if (current.startsWith('=')) styles.add(current.slice(1));
    const names = [...styles].sort((a, b) => a.localeCompare(b));
    const key = JSON.stringify(names);
    if (styleFilter.dataset.names === key) return;
    styleFilter.dataset.names = key;
    styleFilter.replaceChildren(
      h('option', { value: 'all' }, 'All'), h('option', { value: 'none' }, 'No style'),
      ...names.map((name) => h('option', { value: '=' + name }, name)));
    styleFilter.value = current;
  }

  function applyFilters() {
    const status = statusFilter.value;
    const style = styleFilter.value;
    Object.assign(chosen, { status, style, uncertain: uncertainFilter.checked, failed: failedFilter.checked });
    let shown = 0;
    for (const { page, node } of cells.values()) {
      const matches = (!status || page.status === status)
        && (style === 'all' || page.style === (style === 'none' ? '' : style.slice(1)))
        && (!uncertainFilter.checked || page.uncertain_count > 0)
        && (!failedFilter.checked || page.job_status === 'error');
      if (node.hidden === matches) node.hidden = !matches;
      if (matches) shown += 1;
    }
    noMatches.hidden = shown > 0;
    grid.hidden = shown === 0;
    showSelection();
  }

  const shownCells = () => doc.pages.map((page) => cells.get(page.id)).filter((cell) => !cell.node.hidden);

  function goToPage(event) {
    event.preventDefault();
    const typed = Number.parseInt(pageInput.value, 10);
    if (!Number.isFinite(typed) || !doc.pages.length) {
      pageInput.select();
      return;
    }
    const wanted = Math.min(Math.max(typed, 1), doc.pages.length);
    location.hash = `#/page/${doc.pages[wanted - 1].id}`;
  }

  // --- Selection ---

  function selectShown(matches) {
    selected.clear();
    anchor = null;
    for (const { page } of shownCells()) if (matches(page)) selected.add(page.id);
    showSelection();
  }

  function toggle(id, event) {
    const on = event.target.checked;
    let ids = [id];
    if (event.shiftKey && anchor !== null) {
      const order = shownCells().map((cell) => cell.page.id);
      const from = order.indexOf(anchor);
      const to = order.indexOf(id);
      if (from >= 0) ids = order.slice(Math.min(from, to), Math.max(from, to) + 1);
    }
    for (const item of ids) {
      if (on) selected.add(item);
      else selected.delete(item);
    }
    anchor = id;
    showSelection();
  }

  // The actions on the selected pages only take up room while pages are selected.
  function showSelection() {
    let hidden = 0;
    for (const [id, { checkbox, node }] of cells) {
      const on = selected.has(id);
      if (checkbox.checked !== on) checkbox.checked = on;
      if (on && node.hidden) hidden += 1;
    }
    selectionCount.textContent = `${count(selected.size, 'page is', 'pages are')} selected.`
      + (hidden ? ` ${count(hidden, 'of them is', 'of them are')} hidden by the filters and will be changed too.` : '');
    selectionBar.hidden = selected.size === 0;
    updateButtons();
  }

  // --- Actions ---

  // pages is the number that will really be sent.
  async function transcribe(body, pages, noun) {
    if (!batchChoice.confirm(pages, { noun })) return;
    const { queued, skipped } = await post('/transcribe', { ...body, batch: batchChoice.chosen() });
    toast(`${pagesWere(queued)} added to the queue.`
      + (skipped ? ` ${pagesWere(skipped)} skipped because the scan is missing or the page is already in the queue.` : ''));
    await load();
  }

  async function change(changes, done) {
    const ids = [...selected];
    const { updated } = await post('/pages/bulk', { page_ids: ids, ...changes });
    const skipped = ids.length - updated;
    toast(`${pagesWere(updated)} ${done}.`
      + (skipped ? ` ${pagesWere(skipped)} skipped because there is no transcription yet.` : ''));
    await load();
    if ('style' in changes) await loadStyles();
  }

  async function setStyle() {
    const style = styleInput.value.trim();
    if (!style) {
      toast('Type the name of a style first.', 'error');
      styleInput.focus();
      return;
    }
    await change({ style }, `given the style "${style}"`);
  }

  async function resetImageSettings() {
    await patch(url, { preprocess: null });
    thumbKey = Date.now();
    for (const cell of cells.values()) cell.showScan(true);
    toast('The image settings of this document were removed.');
    await load();
  }

  await Promise.all([load(), loadStyles()]);
  container.append(view);
  return () => {
    closed = true;
    clearTimeout(timer);
  };
}
