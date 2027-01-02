// The table of corrected pages. Each page keeps its row for as long as the
// view is open, and only what changed in it is written again, because there
// can be a thousand of them.

import { imageUrl } from '../../api.js';
import { clear, formatPercent, h } from '../../dom.js';

const THUMB_WIDTH = 120;

// selected is a Set of page ids that the table keeps up to date.
// onSelect() runs after the user ticks a row, and onChange(id, changes)
// must save the changes and return a promise.
export function createPageTable({ selected, stylesListId, onSelect, onChange }) {
  const rows = new Map();
  let shown = [];

  const body = h('tbody', {
    onchange(event) {
      const id = Number(event.target.closest('tr').dataset.pageId);
      const row = rows.get(id);
      if (event.target === row.select) {
        if (row.select.checked) selected.add(id);
        else selected.delete(id);
        onSelect();
      } else if (event.target === row.example) {
        save(row, { is_example: row.example.checked });
      } else if (event.target === row.style) {
        save(row, { style: row.style.value.trim() });
      }
    },
  });
  // A thumbnail holds its place with a guessed height until it is loaded.
  // Without it every row starts so low that far too many images load.
  body.addEventListener('load', (event) => event.target.removeAttribute('height'), true);

  const element = h('table', { class: 'example-pages' },
    h('thead', null, h('tr', null,
      ['Select', 'Scan', 'Page', 'Style', 'Error rate', 'Example', 'Queue']
        .map((label) => h('th', { scope: 'col' }, label)))),
    body);

  // Changes to one page are saved one after the other, so the last one wins.
  function save(row, changes) {
    row.pending += 1;
    row.saving = row.saving.then(() => onChange(row.page.id, changes)).then(() => {
      row.pending -= 1;
      fillInputs(row);
    });
  }

  function createRow(page) {
    const name = `page ${page.page_number} of ${page.document_name}`;
    const address = '#/page/' + page.id;
    const row = {
      page,
      written: '',
      pending: 0,
      saving: Promise.resolve(),
      select: h('input', { type: 'checkbox', class: 'select-page', 'aria-label': 'Select ' + name }),
      style: h('input', {
        type: 'text', class: 'page-style', list: stylesListId, autocomplete: 'off', 'aria-label': 'Style of ' + name,
      }),
      error: h('td', { class: 'page-error-rate' }),
      example: h('input', { type: 'checkbox', class: 'use-as-example' }),
      job: h('td', { class: 'page-job' }),
    };
    row.element = h('tr', { dataset: { pageId: page.id } },
      h('td', null, row.select),
      h('td', null, h('a', { href: address }, h('img', {
        src: imageUrl(page.id, 'thumb'), loading: 'lazy', width: THUMB_WIDTH,
        height: Math.round(THUMB_WIDTH * 1.41), alt: 'Scan of ' + name,
      }))),
      h('td', null, h('a', { class: 'page-link', href: address }, `${page.document_name}, page ${page.page_number}`),
        page.missing && h('p', null, 'The scan is missing, so this page is not sent as an example.')),
      h('td', null, row.style),
      row.error,
      h('td', null, h('label', null, row.example, ' Use as an example')),
      row.job);
    return row;
  }

  // Leaves alone what the user is typing and what is still being saved.
  function fillInputs(row) {
    if (row.pending) return;
    row.example.checked = row.page.is_example;
    if (document.activeElement !== row.style) row.style.value = row.page.style;
  }

  function updateRow(row, page) {
    row.page = page;
    const content = JSON.stringify(page);
    if (content === row.written) return;
    row.written = content;
    fillInputs(row);
    row.error.textContent = describeErrorRate(page);
    clear(row.job).append(...describeJob(page));
  }

  return {
    element,
    shownIds: () => shown,

    // Writes the new values into the rows without moving any of them.
    update(pages) {
      const gone = new Set(rows.keys());
      for (const page of pages) {
        gone.delete(page.id);
        const row = rows.get(page.id);
        // Rows are made when they are first shown.
        if (row) updateRow(row, page);
      }
      for (const id of gone) {
        rows.get(id).element.remove();
        rows.delete(id);
      }
      shown = shown.filter((id) => !gone.has(id));
    },

    // Shows exactly these pages in this order.
    show(pages) {
      const ids = pages.map((page) => page.id);
      if (ids.length === shown.length && ids.every((id, index) => id === shown[index])) return;
      shown = ids;
      body.replaceChildren(...pages.map((page) => {
        let row = rows.get(page.id);
        if (!row) {
          row = createRow(page);
          rows.set(page.id, row);
          updateRow(row, page);
          row.select.checked = selected.has(page.id);
        }
        return row.element;
      }));
    },

    updateSelection() {
      for (const [id, row] of rows) row.select.checked = selected.has(id);
    },

    hasFocus: () => body.contains(document.activeElement),

    // Resolves when every change made so far is stored.
    saved: () => Promise.all([...rows.values()].map((row) => row.saving)),
  };
}

function describeErrorRate(page) {
  if (page.model_cer === null) return 'Not measured';
  const count = page.model_example_count;
  const examples = count ? `sent with ${count} ${count === 1 ? 'example' : 'examples'}` : 'sent without examples';
  return `${formatPercent(page.model_cer)}, version ${page.model_version_number}, ${examples}`;
}

function describeJob(page) {
  if (page.job_status === 'queued') return [page.job_batch ? 'Waiting for a batch' : 'Waiting to be transcribed'];
  if (page.job_status === 'running') return [page.job_batch ? 'In a batch' : 'Being transcribed now'];
  if (page.job_status === 'error') {
    return [h('a', { href: '#/jobs' }, 'The last transcription failed')];
  }
  return [];
}
