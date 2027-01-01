// One document: its pages, and actions on many pages at once.

import { get, imageUrl, patch, post } from '../api.js';
import { attempt, h, toast } from '../dom.js';

const POLL_MS = 3000;
const STATUSES = { new: 'New', transcribed: 'Transcribed', corrected: 'Corrected' };
const JOBS = { queued: 'Waiting', running: 'Running', error: 'Failed' };

const count = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;
const pagesWere = (n) => count(n, 'page was', 'pages were');

export async function mount(container, { params }) {
  const url = '/documents/' + params.id;
  let closed = false;
  let timer = null;
  let request = 0;
  let pollFailed = false;
  let doc = null;
  let anchor = null; // the page whose box was clicked last, for shift+click
  let thumbKey = Date.now(); // the rotation may have changed since the last visit
  const busy = new Set();
  const rows = new Map(); // page id -> row
  const selected = new Set(); // page ids

  // --- Parts of the page ---

  const title = h('h1');
  const counts = h('p', { class: 'document-counts' });
  const missingNotice = h('p', { class: 'missing-notice', hidden: true },
    'The file of this document is missing from the scans folder. Put it back and scan the folder again.');
  const transcribeNewButton = button('Transcribe new pages', 'transcribe-new-button', () => transcribe(
    { document_id: params.id, only_new: true }));
  const resetImageButton = button('Remove these image settings', 'reset-image-settings-button', resetImageSettings);
  const imageNotice = h('p', { class: 'image-settings-notice', hidden: true },
    'This document has its own image settings, which are used instead of the general ones. ', resetImageButton);

  const statusFilter = h('select', { id: 'filter-status', onchange: applyFilters },
    h('option', { value: '' }, 'All'),
    Object.entries(STATUSES).map(([value, label]) => h('option', { value }, label)));
  const styleFilter = h('select', { id: 'filter-style', onchange: applyFilters });

  const selectionCount = h('p', { class: 'selection-count', role: 'status' });
  const styleInput = h('input', { type: 'text', id: 'style-name', list: 'style-names', autocomplete: 'off' });
  const styleList = h('datalist', { id: 'style-names' });
  const setStyleButton = button('Set the style', 'set-style-button', setStyle);
  const selectionButtons = [
    button('Transcribe the selected pages', 'transcribe-selected-button',
      () => transcribe({ page_ids: [...selected] })),
    button('Mark as corrected', 'mark-corrected-button',
      () => change({ status: 'corrected' }, 'marked as corrected')),
    button('Mark as not corrected', 'mark-not-corrected-button',
      () => change({ status: 'transcribed' }, 'marked as not corrected')),
    button('Use as examples', 'use-examples-button',
      () => change({ is_example: true }, 'chosen as examples')),
    button('Stop using as examples', 'stop-examples-button',
      () => change({ is_example: false }, 'removed from the examples')),
  ];
  const clearStyleButton = button('Clear the style', 'clear-style-button',
    () => change({ style: '' }, 'left without a style'));
  selectionButtons.push(setStyleButton, clearStyleButton);

  const tableBody = h('tbody');
  const table = h('table', { class: 'pages-table' },
    h('thead', null, h('tr', null,
      ['Select', 'Scan', 'Page', 'Status', 'Style', 'Example', 'Uncertain marks', 'Queue', 'Notes']
        .map((label) => h('th', { scope: 'col' }, label)))),
    tableBody);
  const noMatches = h('p', { class: 'empty', hidden: true }, 'No pages match these filters.');

  const selectButton = (label, className, matches) => h('button', {
    type: 'button', class: className, onclick: () => selectShown(matches),
  }, label);

  const view = h('div', { class: 'document-view' },
    h('p', null, h('a', { class: 'back-link', href: '#/' }, 'Back to all documents')),
    title, counts, missingNotice,
    h('p', { class: 'document-actions' }, transcribeNewButton, ' ',
      h('a', { class: 'download-link', href: `/api/documents/${params.id}/export.md` }, 'Download as Markdown')),
    imageNotice,
    h('section', { class: 'page-filters' },
      h('h2', null, 'Pages to show'),
      h('label', { for: 'filter-status' }, 'Status'), ' ', statusFilter, ' ',
      h('label', { for: 'filter-style' }, 'Style'), ' ', styleFilter),
    h('section', { class: 'page-selection' },
      h('h2', null, 'Selected pages'),
      h('p', { class: 'selection-help' },
        'These buttons choose among the pages shown below. To select a range, click one box and then hold Shift and click another.'),
      h('div', { class: 'selection-helpers' },
        selectButton('Select all', 'select-all-button', () => true), ' ',
        selectButton('Select none', 'select-none-button', () => false), ' ',
        selectButton('Select all new', 'select-new-button', (page) => page.status === 'new'), ' ',
        selectButton('Select all transcribed', 'select-transcribed-button', (page) => page.status === 'transcribed'), ' ',
        selectButton('Select all corrected', 'select-corrected-button', (page) => page.status === 'corrected')),
      selectionCount,
      h('div', { class: 'selection-actions' },
        selectionButtons.slice(0, 5).flatMap((node) => [node, ' '])),
      h('p', { class: 'example-help' }, 'Only examples that are marked as corrected are sent to the model.'),
      h('form', { class: 'style-form', onsubmit: (event) => { event.preventDefault(); run(setStyleButton, setStyle); } },
        h('p', { class: 'style-help' },
          'A style is a name you give to a kind of handwriting, such as pencil or fast notes. It lets you choose example pages for each kind.'),
        h('label', { for: 'style-name' }, 'Style'), ' ', styleInput, styleList, ' ',
        setStyleButton, ' ', clearStyleButton)),
    h('section', { class: 'page-list' }, h('h2', null, 'Pages'), noMatches, table));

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
    disable(transcribeNewButton, doc.counts.new === 0 || doc.missing);
    for (const node of selectionButtons) disable(node, selected.size === 0);
  }

  // --- Loading and showing the pages ---

  async function load() {
    const mine = ++request;
    clearTimeout(timer);
    const loaded = await get(url);
    if (closed || mine !== request) return;
    doc = loaded;
    show();
    if (doc.pages.some((page) => page.job_status === 'queued' || page.job_status === 'running')) schedule();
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
        schedule();
      }
    }, POLL_MS);
  }

  async function loadStyles() {
    const styles = await get('/styles');
    styleList.replaceChildren(...styles.map((value) => h('option', { value })));
  }

  // Rows are kept and only changed where a page changed, so that a reload
  // does not move the list or load the pictures again.
  function show() {
    title.textContent = doc.name;
    counts.textContent = `${count(doc.page_count, 'page')}: ${doc.counts.new} new, `
      + `${doc.counts.transcribed} transcribed, ${doc.counts.corrected} corrected.`;
    missingNotice.hidden = !doc.missing;
    imageNotice.hidden = doc.preprocess === null;

    const ids = new Set(doc.pages.map((page) => page.id));
    for (const [id, row] of rows) {
      if (ids.has(id)) continue;
      row.node.remove();
      rows.delete(id);
      selected.delete(id);
    }
    let next = tableBody.firstChild;
    for (const page of doc.pages) {
      let row = rows.get(page.id);
      if (!row) rows.set(page.id, row = makeRow(page));
      row.update(page);
      if (row.node === next) next = next.nextSibling;
      else tableBody.insertBefore(row.node, next);
    }
    updateStyleFilter();
    applyFilters();
  }

  function makeRow(page) {
    const href = `#/page/${page.id}`;
    const checkbox = h('input', { type: 'checkbox', class: 'page-checkbox', onclick: (event) => toggle(page.id, event) });
    const scan = h('td', { class: 'page-scan' });
    const number = h('a', { href });
    const cell = (name) => h('td', { class: 'page-' + name });
    const cells = {
      status: cell('status'), style: cell('style'), example: cell('example'),
      uncertain: cell('uncertain'), job: cell('job'), notes: cell('notes'),
    };
    const node = h('tr', { class: 'page-row', dataset: { pageId: page.id } },
      h('td', { class: 'page-select' }, checkbox), scan,
      h('th', { scope: 'row', class: 'page-number' }, number), Object.values(cells));
    let shown = '';
    const row = {
      node, checkbox, page,
      update(next) {
        row.page = next;
        const state = JSON.stringify(next);
        if (state === shown) return;
        shown = state;
        node.dataset.status = next.status;
        node.classList.toggle('missing', next.missing);
        checkbox.setAttribute('aria-label', `Select page ${next.page_number}`);
        number.textContent = next.page_number;
        number.title = next.source_file;
        showScan(next);
        cells.status.textContent = STATUSES[next.status];
        cells.style.textContent = next.style;
        cells.example.textContent = next.is_example ? 'Yes' : '';
        cells.uncertain.textContent = next.uncertain_count || '';
        cells.job.textContent = JOBS[next.job_status] || '';
        cells.notes.textContent = next.missing ? 'The scan is missing.' : '';
      },
      refreshThumb() { scan.replaceChildren(); showScan(row.page); },
    };
    function showScan(next) {
      const wanted = next.missing ? 'none' : 'image';
      if (scan.firstChild && scan.dataset.shows === wanted) return;
      scan.dataset.shows = wanted;
      // "loading" has to be set before "src" to have an effect.
      scan.replaceChildren(h('a', { href, tabindex: '-1' }, next.missing ? 'Open' : h('img', {
        class: 'page-thumb', loading: 'lazy', width: 120, height: 160,
        alt: `Scan of page ${next.page_number}`, src: imageUrl(next.id, 'thumb', null, thumbKey),
      })));
    }
    return row;
  }

  // --- Filters ---

  // Names of styles are written with "=" in front, so that no name can be
  // confused with "all" or "none".
  function updateStyleFilter() {
    const current = styleFilter.value || 'all';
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
    let shown = 0;
    for (const { page, node } of rows.values()) {
      const matches = (!status || page.status === status)
        && (style === 'all' || page.style === (style === 'none' ? '' : style.slice(1)));
      if (node.hidden === matches) node.hidden = !matches;
      if (matches) shown += 1;
    }
    noMatches.hidden = shown > 0;
    table.hidden = shown === 0;
    showSelection();
  }

  const shownRows = () => doc.pages.map((page) => rows.get(page.id)).filter((row) => !row.node.hidden);

  // --- Selection ---

  function selectShown(matches) {
    selected.clear();
    anchor = null;
    for (const { page } of shownRows()) if (matches(page)) selected.add(page.id);
    showSelection();
  }

  function toggle(id, event) {
    const on = event.target.checked;
    let ids = [id];
    if (event.shiftKey && anchor !== null) {
      const order = shownRows().map((row) => row.page.id);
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

  function showSelection() {
    let hidden = 0;
    for (const [id, { checkbox, node }] of rows) {
      const on = selected.has(id);
      if (checkbox.checked !== on) checkbox.checked = on;
      if (on && node.hidden) hidden += 1;
    }
    selectionCount.textContent = `${count(selected.size, 'page is', 'pages are')} selected.`
      + (hidden ? ` ${count(hidden, 'of them is', 'of them are')} hidden by the filters and will be changed too.` : '');
    updateButtons();
  }

  // --- Actions ---

  async function transcribe(body) {
    const { queued, skipped } = await post('/transcribe', body);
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
    for (const row of rows.values()) row.refreshThumb();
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
