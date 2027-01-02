// The queue: what is waiting, running and failed.

import { get, post } from '../api.js';
import { attempt, h, shortDate, toast } from '../dom.js';

const REFRESH_MS = 2000;

const COUNTS = [
  ['queued', 'Waiting'],
  ['running', 'Running'],
  ['batch', 'In batches'],
  ['done', 'Finished'],
  ['error', 'Failed'],
  ['cancelled', 'Cancelled'],
];

const BATCH_STATES = {
  preparing: 'Being prepared',
  sending: 'Being sent to Google',
  waiting: 'Waiting for Google',
  cancelling: 'Being cancelled',
};

export async function mount(container) {
  let timer = null;
  let stopped = false;
  let lastRequest = 0;

  const cells = Object.fromEntries(COUNTS.map(([key]) => [key, h('td', { dataset: { count: key } })]));
  const connection = h('p', { class: 'error message-error', role: 'status', hidden: true });
  const pauseNote = h('p', { class: 'pause-note', role: 'status', hidden: true });
  const runningList = h('ul', { class: 'jobs-running' });
  const noRunning = h('p', { class: 'no-running' });
  const batchBody = h('tbody');
  const batchNote = h('p', { class: 'batch-note', role: 'status' });
  const batchTable = h('table', { class: 'jobs-batches' },
    h('thead', null, h('tr', null, ['Sent', 'Pages', 'State', 'Actions'].map((name) =>
      h('th', { scope: 'col' }, name)))),
    batchBody);
  const batchSection = h('section', { class: 'batches' }, h('h2', null, 'Batches'),
    h('p', { class: 'help' }, 'Google usually answers within a day, and drops a batch after two days. '
      + 'The app has to be running to fetch the answers, but it may be stopped in between.'),
    batchNote, batchTable);
  const errorBody = h('tbody');
  const errorTable = h('table', { class: 'jobs-errors' },
    h('thead', null, h('tr', null, ['Document', 'Page', 'Time', 'Error'].map((name) =>
      h('th', { scope: 'col' }, name)))),
    errorBody);
  const noErrors = h('p', null, 'No page has failed.');
  const moreErrors = h('p', { class: 'jobs-more-errors' });

  function show(jobs) {
    for (const [key] of COUNTS) setText(cells[key], String(jobs.counts[key] ?? 0));
    syncRows(runningList, jobs.running, (job) => h('li', null,
      h('a', { href: '#/page/' + job.page_id }, `${job.document_name}, page ${job.page_number}`),
      job.started_at ? `, started ${shortDate(job.started_at)}` : ''));
    setText(pauseNote, jobs.pause_note || '');
    pauseNote.hidden = !jobs.pause_note;
    setText(noRunning, sentence(jobs.counts.batch ?? 0, 'No page is being transcribed right now.',
      '1 page is in a batch. No other page is being transcribed right now.',
      `${jobs.counts.batch} pages are in batches. No other page is being transcribed right now.`));
    noRunning.hidden = jobs.running.length > 0;
    syncRows(errorBody, jobs.errors, (job) => h('tr', null,
      h('td', null, h('a', { href: '#/page/' + job.page_id }, job.document_name)),
      h('td', null, h('a', { href: '#/page/' + job.page_id }, job.page_number)),
      h('td', null, shortDate(job.finished_at)),
      h('td', { class: 'job-error' }, job.error)));
    syncRows(batchBody, jobs.batches, (batch) => h('tr', null,
      h('td', null, batch.sent_at ? shortDate(batch.sent_at) : 'Not yet'),
      h('td', null, batch.pages),
      h('td', null, BATCH_STATES[batch.status],
        batch.error && h('p', { class: 'job-error' }, `The last check failed and is repeated. ${batch.error}`)),
      h('td', null, ['sending', 'cancelling'].includes(batch.status) ? null
        : actionButton('Cancel this batch', `/batches/${batch.id}/cancel`, () => 'The batch is being cancelled.'))));
    batchTable.hidden = jobs.batches.length === 0;
    setText(batchNote, jobs.batch_note || '');
    batchNote.hidden = !jobs.batch_note;
    batchSection.hidden = batchTable.hidden && batchNote.hidden;
    errorTable.hidden = jobs.errors.length === 0;
    noErrors.hidden = jobs.errors.length > 0;
    moreErrors.hidden = jobs.counts.error <= jobs.errors.length;
    setText(moreErrors, `Only the newest ${jobs.errors.length} of ${jobs.counts.error} failures are shown.`);
  }

  async function refresh() {
    clearTimeout(timer);
    const request = ++lastRequest;
    try {
      const jobs = await get('/jobs');
      // An answer that was overtaken by a later request is out of date.
      if (stopped || request !== lastRequest) return;
      show(jobs);
      connection.hidden = true;
    } catch (error) {
      if (stopped || request !== lastRequest) return;
      setText(connection, 'The queue could not be read: ' + error.message);
      connection.hidden = false;
    }
    timer = setTimeout(refresh, REFRESH_MS);
  }

  function actionButton(label, path, describe) {
    const button = h('button', {
      type: 'button',
      onclick: async () => {
        button.disabled = true;
        const answer = await attempt(() => post(path));
        if (answer) toast(describe(answer));
        if (!stopped) await refresh();
        button.disabled = false;
      },
    }, label);
    return button;
  }

  container.classList.add('jobs-view');
  container.append(
    h('h1', null, 'Queue'),
    connection,
    pauseNote,
    h('table', { class: 'jobs-counts' },
      h('thead', null, h('tr', null, COUNTS.map(([, label]) => h('th', { scope: 'col' }, label)))),
      h('tbody', null, h('tr', null, COUNTS.map(([key]) => cells[key])))),
    h('p', { class: 'actions' },
      actionButton('Cancel the waiting pages', '/jobs/cancel', ({ cancelled }) =>
        sentence(cancelled, 'No page was waiting.', '1 waiting page was cancelled.',
          `${cancelled} waiting pages were cancelled.`)), ' ',
      actionButton('Try the failed pages again', '/jobs/retry-errors', ({ queued }) =>
        sentence(queued, 'There was no failed page to try again.', '1 failed page was put back in the queue.',
          `${queued} failed pages were put back in the queue.`)), ' ',
      actionButton('Clear the finished entries', '/jobs/clear', ({ cleared }) =>
        sentence(cleared, 'There was nothing to clear.', '1 entry was removed from the list.',
          `${cleared} entries were removed from the list.`))),
    h('p', { class: 'help' }, 'Clearing also removes the failed and cancelled entries from this list. '
      + 'The transcriptions are kept.'),
    batchSection,
    h('section', null, h('h2', null, 'Running'), noRunning, runningList),
    h('section', null, h('h2', null, 'Failed'), noErrors, errorTable, moreErrors));
  await refresh();

  return () => {
    stopped = true;
    clearTimeout(timer);
  };
}

function sentence(count, none, one, many) {
  if (count === 0) return none;
  return count === 1 ? one : many;
}

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

// Makes the children of parent match items and keeps the nodes of items that
// did not change, so selected text and links survive a refresh.
function syncRows(parent, items, build) {
  const keys = items.map((item) => JSON.stringify(item));
  const wanted = new Set(keys);
  const existing = new Map();
  for (const node of [...parent.children]) {
    if (wanted.has(node.itemKey)) existing.set(node.itemKey, node);
    else node.remove();
  }
  items.forEach((item, index) => {
    let node = existing.get(keys[index]);
    if (!node) {
      node = build(item);
      node.itemKey = keys[index];
    }
    if (parent.children[index] !== node) parent.insertBefore(node, parent.children[index] || null);
  });
}
