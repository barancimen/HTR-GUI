import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;
let total;

before(async () => {
  app = await startApp();
  const documents = await app.seed({ transcribe: false });
  total = documents.reduce((sum, document) => sum + document.page_count, 0);
  await app.api('PUT', '/settings', { concurrency: 1 });
  browser = await openBrowser();
  page = await openPage(browser, app.baseUrl + '/#/jobs');
  await page.waitForSelector('.jobs-counts');
});
after(async () => {
  await browser?.close();
  await app?.stop();
});

const waitForCount = (key, count) => page.waitForFunction(([name, expected]) =>
  document.querySelector(`[data-count=${name}]`).textContent === String(expected), [key, count]);

async function press(name, message) {
  await page.getByRole('button', { name, exact: true }).click();
  await page.locator('.message', { hasText: message }).first().waitFor();
}

test('failed pages are listed with links and can be tried again', async () => {
  const { text: original } = await app.api('GET', '/prompt');
  await app.api('PUT', '/prompt', { text: 'FAKE_ERROR' });
  try {
    await app.api('POST', '/transcribe', { all_new: true });
    await page.locator('.jobs-running a').first().waitFor();
    assert.match(await page.locator('.jobs-running a').first().getAttribute('href'), /^#\/page\/\d+$/);
    await app.waitForQueue();
  } finally {
    await app.api('PUT', '/prompt', { text: original });
  }
  await waitForCount('error', total);
  assert.equal(await page.locator('.jobs-errors tbody tr').count(), total);
  const { errors } = await app.api('GET', '/jobs');
  const row = page.locator('.jobs-errors tbody tr').first();
  assert.equal(await row.locator('a').first().getAttribute('href'), '#/page/' + errors[0].page_id);
  const rowText = await row.textContent();
  assert.ok(rowText.includes(errors[0].document_name));
  assert.match(rowText, /made-up error/);

  // A refresh without news must leave the page alone.
  await page.evaluate(() => {
    window.changes = 0;
    new MutationObserver((records) => { window.changes += records.length; })
      .observe(document.querySelector('.jobs-view'), { childList: true, subtree: true, characterData: true });
  });
  await page.waitForResponse((response) => response.url().endsWith('/api/jobs'));
  await page.waitForTimeout(4500);
  assert.equal(await page.evaluate(() => window.changes), 0);

  await press('Try the failed pages again', `${total} failed pages were put back in the queue.`);
  await app.waitForQueue();
  await waitForCount('done', total);
  assert.equal(await page.isVisible('.jobs-errors'), false);
  assert.deepEqual(page.problems, []);
});

test('pages can be sent as a batch', async () => {
  const { counts: before } = await app.api('GET', '/jobs');
  await page.goto(app.baseUrl + '/#/');
  const row = page.locator('.document-row', { hasText: 'notebook-2019.pdf' });
  const id = await row.getAttribute('data-document-id');
  await page.goto(`${app.baseUrl}/#/doc/${id}`);
  await page.getByLabel('As a batch, at half price').check();
  await page.locator('.select-all-button').click();
  const request = page.waitForRequest((candidate) => candidate.url().endsWith('/api/transcribe'));
  await page.getByRole('button', { name: 'Transcribe as a batch', exact: true }).click();
  assert.equal((await request).postDataJSON().batch, true);
  await page.goto(app.baseUrl + '/#/jobs');
  await app.waitForQueue();
  await waitForCount('done', before.done + 4);
  assert.ok(await page.locator('.batches').isHidden());

  // The choice is remembered.
  await page.goto(app.baseUrl + '/#/');
  assert.ok(await page.getByLabel('As a batch, at half price').isChecked());
  assert.deepEqual(page.problems, []);
});

test('pages in batches are counted on their own', async () => {
  // Without what the tests before this one have left in the queue.
  const real = await app.api('GET', '/jobs');
  const jobs = {
    ...real, counts: Object.fromEntries(Object.keys(real.counts).map((key) => [key, 0])),
    running: [], errors: [], batches: [],
  };
  const batch = (id, status) => ({
    id, status, error: null, created_at: '2026-11-20T09:30:00+00:00', sent_at: '2026-11-20T09:30:00+00:00', pages: 200,
  });
  let answer = {
    ...jobs,
    counts: { ...jobs.counts, running: 0, queued: 12, batch: 400, error: 2 },
    running: [],
    batches: [batch(1, 'waiting'), batch(2, 'sending')],
    pause_note: 'The queue is paused for a minute.',
  };
  await page.route('**/api/jobs', (route) => route.fulfill({ json: answer }));
  await page.goto(app.baseUrl + '/#/jobs');
  await waitForCount('batch', 400);
  await waitForCount('running', 0);
  assert.equal(await page.textContent('.pause-note'), 'The queue is paused for a minute.');
  assert.equal(await page.textContent('.no-running'),
    '400 pages are in batches. No other page is being transcribed right now.');
  const menu = (text) => page.waitForFunction((wanted) =>
    document.getElementById('nav-jobs').textContent === wanted, text);
  await menu('Queue (12 waiting, 400 in batches, 2 failed)');

  // The server cannot cancel a batch while it is being sent.
  const rows = page.locator('.jobs-batches tbody tr');
  assert.equal(await rows.nth(0).getByRole('button').count(), 1);
  assert.equal(await rows.nth(1).getByRole('button').count(), 0);

  answer = { ...jobs, counts: { ...jobs.counts, batch: undefined }, pause_note: undefined };
  await menu('Queue');
  await waitForCount('batch', 0);
  assert.ok(await page.locator('.pause-note').isHidden());
  assert.equal(await page.textContent('.no-running'), 'No page is being transcribed right now.');
  await page.unroute('**/api/jobs');
  assert.deepEqual(page.problems, []);
});
