// The library: every document, how far along it is, and the actions that
// concern more than one document.

import { get, post } from '../api.js';
import { createBatchChoice } from '../batch-choice.js';
import { attempt, clear, h, toast } from '../dom.js';
import { continueAddress, continueText, lastDocument, pageAddress, placeIn } from '../place.js';
import { documentLabel } from './document-select.js';

const POLL_MS = 3000;
const ACCEPT = '.pdf,.jpg,.jpeg,.png,.webp,.bmp,.tif,.tiff';

const count = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;

// The Documents page that is open now. A scan or an upload can take so long
// that the user has left the page it was started from.
let openView = null;

async function deliver(result) {
  const view = openView;
  if (!view) {
    // An error message stays until it is closed.
    toast(scanSentences(result).join(' '), result.errors.length || result.changed.length ? 'error' : 'info');
    return;
  }
  try {
    await view.refresh();
  } finally {
    view.showScanResult(result);
  }
}

const CHANGED_NOTE = 'The scans of these pages are different now, so check whether their texts still fit:';

function scanSentences(result) {
  const found = [count(result.added_documents, 'new document'), count(result.added_pages, 'new page')];
  return [
    `The scan of the folder found ${found.join(' and ')}.`,
    result.moved_pages && `${count(result.moved_pages, 'page')} moved and kept ${result.moved_pages === 1 ? 'its' : 'their'} text.`,
    result.renamed_documents && `${count(result.renamed_documents, 'document was', 'documents were')} renamed or moved.`,
    result.missing_documents
      ? `The files of ${count(result.missing_documents, 'document')} are missing from the folder.`
      : 'No documents are missing.',
    result.errors.length && `${count(result.errors.length, 'file')} could not be read: ${result.errors.map((item) => item.path).join(', ')}.`,
    result.changed.length && `${CHANGED_NOTE} ${result.changed.map((item) =>
      `${item.document}, ${pagesText(item.pages)}`).join('. ')}.`,
  ].filter(Boolean);
}

// [3, 4, 5, 9] becomes [[3, 5], [9, 9]].
function pageRanges(numbers) {
  const ranges = [];
  for (const number of numbers) {
    const last = ranges.at(-1);
    if (last && last[1] === number - 1) last[1] = number;
    else ranges.push([number, number]);
  }
  return ranges;
}

const rangeText = ([from, to]) => (from === to ? `${from}` : `${from} to ${to}`);
const pagesText = (numbers) => (numbers.length === 1 ? 'page ' : 'pages ') + pageRanges(numbers).map(rangeText).join(', ');

export async function mount(container) {
  let closed = false;
  let timer = null;
  let request = 0;
  let pollFailed = false;
  let documents = [];
  let shown = false;
  const busy = new Set();
  const rows = new Map();

  const [settings, credential] = await Promise.all([get('/settings'), get('/credential')]);

  // --- Parts of the page ---

  const scanButton = button('Scan the folder again', 'scan-button', scan);
  const scanResult = h('div', { class: 'scan-result', role: 'status' });
  const fileInput = h('input', { type: 'file', id: 'upload-files', multiple: true, accept: ACCEPT });
  const folderInput = h('input', { type: 'text', id: 'upload-folder', autocomplete: 'off' });
  const uploadButton = button('Upload the files', 'upload-button', upload);

  const totals = {
    pages: h('dd', { class: 'total-pages' }),
    new: h('dd', { class: 'total-new' }),
    transcribed: h('dd', { class: 'total-transcribed' }),
    corrected: h('dd', { class: 'total-corrected' }),
  };
  const transcribeAllButton = button('Transcribe all new pages', 'transcribe-all-button', transcribeAll);
  const batchChoice = createBatchChoice();
  const nextReviewButton = button('Go to the next page to review', 'next-review-button',
    () => goToNext('review', 'There are no transcribed pages waiting for review.'));
  const nextUncertainButton = button('Go to the next page with uncertain marks', 'next-uncertain-button',
    () => goToNext('uncertain', 'There are no pages with uncertain marks.'));
  const exportButton = button('Write all documents to Markdown files', 'export-button', exportAll);
  const exportResult = h('p', { class: 'export-result', role: 'status', hidden: true });

  const resumeLink = h('a', { class: 'continue-link' });
  const resume = h('p', { class: 'continue-place', hidden: true }, resumeLink);
  const folder = h('details', { class: 'library-folder' },
    h('summary', null, 'Add scans'),
    h('p', { class: 'scan-folder' },
      h('span', null, 'Scans are read from the folder ', h('code', { class: 'library-dir' }, settings.library_dir),
        '. Put new files into it and scan it again, or upload them here.'),
      ' ', scanButton),
    h('form', { class: 'upload-form', onsubmit: (event) => { event.preventDefault(); run(uploadButton, upload); } },
      h('p', null, h('label', { for: 'upload-files' }, 'PDF or image files to add'), ' ', fileInput),
      h('p', null, h('label', { for: 'upload-folder' }, 'Folder to put them in (optional)'), ' ', folderInput),
      h('p', null, uploadButton)),
    scanResult);

  const tableBody = h('tbody');
  const emptyMessage = h('p', { class: 'empty', hidden: true },
    'There are no documents yet. Put your scans into the folder above and scan it, or upload them here.');
  const column = (label) => h('th', { scope: 'col' }, label);
  const queueColumn = column('Queue'); // only shown while pages wait
  const table = h('table', { class: 'documents-table', hidden: true },
    h('thead', null, h('tr', null,
      ['Document', 'Progress', 'Pages', 'New', 'Transcribed', 'Corrected'].map(column), queueColumn, column('Actions'))),
    tableBody);

  container.append(h('div', { class: 'library-view' },
    h('div', { class: 'library-head' },
      h('h1', null, 'Documents'),
      h('dl', { class: 'totals' },
        h('div', null, h('dt', null, 'Pages'), totals.pages),
        h('div', null, h('dt', null, 'New'), totals.new),
        h('div', null, h('dt', null, 'Transcribed'), totals.transcribed),
        h('div', null, h('dt', null, 'Corrected'), totals.corrected))),
    credential.configured ? null : h('p', { class: 'credential-notice' },
      'Transcription needs a Gemini API key. ', h('a', { href: '#/settings' }, 'Add a key in the settings'), '.'),
    resume,
    h('div', { class: 'library-actions' },
      transcribeAllButton, batchChoice.element, nextReviewButton, ' ', nextUncertainButton, ' ', exportButton),
    exportResult,
    folder,
    h('section', { class: 'library-documents' }, emptyMessage, table)));

  // --- Buttons ---

  function button(label, className, action) {
    const node = h('button', { type: 'button', class: className, onclick: () => run(node, action) }, label);
    return node;
  }

  // Runs an action with its button disabled.
  async function run(node, action) {
    if (busy.has(node)) return;
    busy.add(node);
    node.disabled = true;
    await attempt(action);
    busy.delete(node);
    node.disabled = false;
    updateButtons();
  }

  function updateButtons() {
    const pages = sum((doc) => doc.page_count);
    const disable = (node, condition) => { node.disabled = busy.has(node) || condition; };
    disable(transcribeAllButton, sum((doc) => doc.sendable_count) === 0);
    disable(nextReviewButton, pages === 0);
    disable(nextUncertainButton, pages === 0);
    disable(exportButton, pages === 0);
    for (const row of rows.values()) {
      disable(row.transcribe, row.doc.sendable_count === 0);
    }
  }

  const sum = (pick) => documents.reduce((total, doc) => total + pick(doc), 0);

  // --- Loading and showing the documents ---

  // The queue is read before the documents, so that the counts are final
  // when the queue turns out to be empty.
  async function refresh() {
    const mine = ++request;
    clearTimeout(timer);
    let jobs;
    let loaded;
    try {
      jobs = await get('/jobs');
      loaded = await get('/documents');
    } catch (error) {
      // Nothing follows a view that could not be opened.
      if (shown && !closed && mine === request) schedule();
      throw error;
    }
    if (closed || mine !== request) return;
    documents = loaded;
    show();
    if (jobs.active) schedule();
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      try {
        await refresh();
        pollFailed = false;
      } catch (error) {
        if (closed) return;
        if (!pollFailed) toast(error.message, 'error');
        pollFailed = true;
      }
    }, POLL_MS);
  }

  function show() {
    // With nothing to show yet, adding scans is the thing to do.
    if (!shown) folder.open = documents.length === 0;
    shown = true;
    totals.pages.textContent = sum((doc) => doc.page_count);
    for (const status of ['new', 'transcribed', 'corrected']) {
      totals[status].textContent = sum((doc) => doc.counts[status]);
    }
    const last = lastDocument(documents);
    resume.hidden = !last;
    if (last) {
      resumeLink.href = continueAddress(last);
      resumeLink.textContent = `Continue with ${documentLabel(last)} at page ${placeIn(last.id)}`;
    }
    queueColumn.hidden = !documents.some((doc) => doc.queue_count || doc.batch_count);
    const ids = new Set(documents.map((doc) => doc.id));
    for (const [id, row] of rows) {
      if (!ids.has(id)) { row.node.remove(); rows.delete(id); }
    }
    documents.forEach((doc, index) => {
      let row = rows.get(doc.id);
      if (!row) rows.set(doc.id, row = makeRow(doc));
      row.update(doc);
      if (tableBody.children[index] !== row.node) {
        tableBody.insertBefore(row.node, tableBody.children[index] || null);
      }
    });
    table.hidden = documents.length === 0;
    emptyMessage.hidden = documents.length > 0;
    updateButtons();
  }

  function makeRow(doc) {
    const link = h('a', { href: `#/doc/${doc.id}` });
    const missing = h('span', { class: 'document-missing', hidden: true }, 'The file is missing.');
    const bars = {
      corrected: h('span', { class: 'progress-corrected' }),
      transcribed: h('span', { class: 'progress-transcribed' }),
    };
    const progress = h('div', { class: 'progress', role: 'img' }, Object.values(bars));
    const cell = (name) => h('td', { class: 'document-' + name });
    const cells = {
      pages: cell('pages'), new: cell('new'), transcribed: cell('transcribed'), corrected: cell('corrected'),
    };
    const queue = cell('queue');
    const go = h('a', { class: 'continue-link' });
    const download = h('a', {
      class: 'download-link', href: `/api/documents/${doc.id}/export.md`, title: 'Download the text as a Markdown file',
    }, 'Download');
    const transcribe = button('Transcribe', 'transcribe-document-button', async () => {
      if (!batchChoice.confirm(row.doc.sendable_count, { noun: 'new page' })) return;
      reportQueued(await post('/transcribe', { document_id: doc.id, only_new: true, batch: batchChoice.chosen() }));
      await refresh();
    });
    const node = h('tr', { class: 'document-row', dataset: { documentId: doc.id } },
      h('th', { scope: 'row', class: 'document-name' }, link, ' ', missing),
      h('td', { class: 'document-progress' }, progress),
      Object.values(cells), queue,
      h('td', { class: 'document-actions' }, go, ' ', transcribe, ' ', download));
    transcribe.title = 'Transcribe the new pages of this document';
    const row = {
      node, transcribe, doc,
      update(next) {
        row.doc = next;
        const { counts } = next;
        link.textContent = next.name;
        link.title = next.path;
        transcribe.setAttribute('aria-label', `Transcribe the new pages of ${next.name}`);
        download.setAttribute('aria-label', `Download ${next.name} as Markdown`);
        missing.hidden = !next.missing;
        node.classList.toggle('missing', next.missing);
        for (const [status, bar] of Object.entries(bars)) {
          bar.style.width = `${(100 * counts[status]) / Math.max(next.page_count, 1)}%`;
        }
        const done = `${counts.corrected} of ${count(next.page_count, 'page')} `
          + `${counts.corrected === 1 ? 'is' : 'are'} corrected, and ${counts.transcribed} more `
          + `${counts.transcribed === 1 ? 'is' : 'are'} transcribed.`;
        progress.title = done;
        progress.setAttribute('aria-label', done);
        cells.pages.textContent = next.page_count;
        for (const status of ['new', 'transcribed', 'corrected']) cells[status].textContent = counts[status];
        queue.hidden = queueColumn.hidden;
        queue.textContent = [
          next.queue_count && `${next.queue_count} waiting`,
          next.batch_count && `${next.batch_count} in a batch`,
        ].filter(Boolean).join(', ');
        queue.title = [
          next.queue_count && `${count(next.queue_count, 'page is', 'pages are')} being transcribed or waiting for it.`,
          next.batch_count && `${count(next.batch_count, 'page is', 'pages are')} waiting for a batch or in one.`,
        ].filter(Boolean).join(' ');
        go.href = continueAddress(next);
        go.textContent = continueText(next);
      },
    };
    return row;
  }

  // --- Actions ---

  async function scan() {
    await deliver(await post('/library/scan'));
  }

  async function upload() {
    if (!fileInput.files.length) {
      toast('Choose one or more files first.', 'error');
      return;
    }
    const form = new FormData();
    for (const file of fileInput.files) form.append('files', file);
    form.append('folder', folderInput.value.trim());
    const result = await post('/upload', form);
    fileInput.value = '';
    await deliver(result);
  }

  function showScanResult(result) {
    folder.open = true;
    clear(scanResult).append(h('p', { class: 'scan-summary' },
      scanSentences({ ...result, errors: [], changed: [] }).join(' ')));
    if (result.changed.length) {
      scanResult.append(
        h('p', { class: 'scan-changed-note' }, CHANGED_NOTE),
        h('ul', { class: 'scan-changed' }, result.changed.map(changedPages)));
    }
    if (result.errors.length) {
      scanResult.append(
        h('p', null, 'These files could not be read:'),
        h('ul', { class: 'scan-errors' },
          result.errors.map((item) => h('li', null, h('code', null, item.path), ': ' + item.error))));
    }
  }

  // The pages are links, unless two documents have this name.
  function changedPages({ document: name, pages }) {
    const named = documents.filter((doc) => doc.name === name);
    if (named.length !== 1) return h('li', null, `${name}, ${pagesText(pages)}`);
    return h('li', null, `${name}, ${pages.length === 1 ? 'page ' : 'pages '}`, pageRanges(pages).map((range, index) => [
      index > 0 && ', ', h('a', { href: pageAddress(named[0].id, range[0]) }, rangeText(range))]));
  }

  async function transcribeAll() {
    if (!batchChoice.confirm(sum((doc) => doc.sendable_count), { noun: 'new page', always: true })) return;
    reportQueued(await post('/transcribe', { all_new: true, batch: batchChoice.chosen() }));
    await refresh();
  }

  function reportQueued({ queued, skipped }) {
    toast(`${count(queued, 'page was', 'pages were')} added to the queue.`
      + (skipped ? ` ${count(skipped, 'page was', 'pages were')} skipped because the scan is missing or the page is already in the queue.` : ''));
  }

  async function goToNext(filter, noneMessage) {
    const { page_id: pageId } = await get('/pages/next?filter=' + filter);
    if (closed) return;
    if (pageId === null) toast(noneMessage);
    else location.hash = '#/page/' + pageId;
  }

  async function exportAll() {
    const { dir, written } = await post('/export');
    clear(exportResult);
    if (written.length) {
      exportResult.append(`${count(written.length, 'file was', 'files were')} written to the folder `,
        h('code', null, dir), '.');
    } else {
      exportResult.append('No files were written because no page has a transcription yet.');
    }
    exportResult.hidden = false;
  }

  await refresh();
  const self = { refresh, showScanResult };
  openView = self;
  return () => {
    closed = true;
    if (openView === self) openView = null;
    clearTimeout(timer);
  };
}
