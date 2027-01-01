// The library view: scanning, uploading, counts and actions on everything.

import assert from 'node:assert/strict';
import { readdir, rename, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;

before(async () => {
  app = await startApp();
  browser = await openBrowser();
  page = await openPage(browser);
  // Same as in openPage, but the browser's own request for an icon, which the
  // app does not have, is not a problem.
  page.removeAllListeners('console');
  page.on('console', (message) => {
    if (message.type() === 'error' && !message.location().url.endsWith('/favicon.ico')) page.problems.push(message.text());
  });
  await page.goto(app.baseUrl + '/#/');
});

after(async () => {
  await browser?.close();
  await app?.stop();
});

const text = (selector) => page.locator(selector).innerText();
const row = (name) => page.locator('.document-row', { has: page.getByRole('link', { name, exact: true }) });
const totals = async () => Promise.all(['pages', 'new', 'transcribed', 'corrected']
  .map(async (name) => Number(await text('.total-' + name))));

async function waitForText(selector, pattern) {
  await page.locator(selector).filter({ hasText: pattern }).first().waitFor();
}

async function openLibrary() {
  await page.goto('about:blank');
  await page.goto(app.baseUrl + '/#/');
  await page.locator('.library-view').waitFor();
}

test('an empty library explains what to do', async () => {
  await waitForText('.empty', 'Put your scans into the folder');
  assert.equal(await text('.library-dir'), app.library);
  assert.equal(await page.locator('.credential-notice').count(), 0);
  assert.equal(await page.locator('.transcribe-all-button').isDisabled(), true);
  assert.deepEqual(page.problems, []);
});

test('a scan shows the documents, what was added and unreadable files', async () => {
  await writeFile(path.join(app.library, 'broken.pdf'), 'this is not a PDF');
  await page.locator('.scan-button').click();
  await waitForText('.scan-summary', '3 new documents and 12 new pages');
  await waitForText('.scan-errors', 'broken.pdf');
  assert.equal(await page.locator('.document-row').count(), 3);
  assert.deepEqual(await totals(), [12, 12, 0, 0]);
  const pdf = row('notebook-2019.pdf');
  assert.equal(await pdf.locator('.document-kind').innerText(), 'PDF');
  assert.equal(await pdf.locator('.document-pages').innerText(), '4');
  assert.equal(await pdf.locator('.document-file').innerText(), 'Found');
  const id = await pdf.getAttribute('data-document-id');
  assert.equal(await pdf.locator('.document-name a').getAttribute('href'), '#/doc/' + id);
  assert.equal(await pdf.locator('.download-link').getAttribute('href'), `/api/documents/${id}/export.md`);
  assert.deepEqual(page.problems, []);
});

test('files are uploaded into a folder', async () => {
  await page.locator('.upload-button').click();
  await waitForText('.message-error', 'Choose one or more files first.');
  await page.locator('.message-error').click();
  await page.getByLabel('PDF or image files to add').setInputFiles([
    path.join(app.library, 'loose-pages', 'page01.jpg'),
    path.join(app.library, 'loose-pages', 'page02.jpg'),
  ]);
  await page.getByLabel('Folder to put them in').fill('letters');
  await page.locator('.upload-button').click();
  await waitForText('.scan-summary', '1 new document and 2 new pages');
  await row('letters').waitFor();
  assert.deepEqual((await readdir(path.join(app.library, 'letters'))).sort(), ['page01.jpg', 'page02.jpg']);
  assert.deepEqual(await totals(), [14, 14, 0, 0]);
  assert.deepEqual(page.problems, []);
});

test('with nothing transcribed, the next page buttons say so', async () => {
  await page.locator('.next-review-button').click();
  await waitForText('.message', 'no transcribed pages waiting for review');
  await page.locator('.next-uncertain-button').click();
  await waitForText('.message', 'no pages with uncertain marks');
  await page.locator('.export-button').click();
  await waitForText('.export-result', 'No files were written');
  assert.deepEqual(page.problems, []);
});

test('the new pages of one document are transcribed and the counts follow', async () => {
  const letters = row('letters');
  await letters.locator('.transcribe-document-button').click();
  await waitForText('.message', '2 pages were added to the queue.');
  await letters.locator('.document-transcribed').filter({ hasText: /^2$/ }).waitFor();
  assert.equal(await letters.locator('.document-new').innerText(), '0');
  assert.equal(await letters.locator('.transcribe-document-button').isDisabled(), true);
  assert.deepEqual(await totals(), [14, 12, 2, 0]);
  assert.deepEqual(page.problems, []);
});

test('all new pages are transcribed after a confirmation', async () => {
  let question = '';
  page.once('dialog', (dialog) => { question = dialog.message(); dialog.dismiss(); });
  await page.locator('.transcribe-all-button').click();
  assert.match(question, /12 new pages/);
  assert.equal((await app.api('GET', '/jobs')).active, false);

  page.once('dialog', (dialog) => dialog.accept());
  await page.locator('.transcribe-all-button').click();
  await waitForText('.message', '12 pages were added to the queue.');
  await waitForText('.total-transcribed', /^14$/);
  assert.deepEqual(await totals(), [14, 0, 14, 0]);
  assert.deepEqual(page.problems, []);
});

test('the counts are refreshed only while the queue is active and the view is open', async () => {
  let requests = 0;
  const listen = (request) => { if (request.url().endsWith('/api/documents')) requests += 1; };
  await app.waitForQueue();
  await openLibrary();
  page.on('request', listen);
  await page.waitForTimeout(3500);
  assert.equal(requests, 0, 'an idle queue needs no refresh');

  await page.route('**/api/jobs', (route) => route.fulfill({ json: {
    counts: { queued: 1, running: 0, done: 0, error: 0, cancelled: 0 }, active: true, running: [], errors: [],
  } }));
  await openLibrary();
  await page.waitForTimeout(3500);
  assert.ok(requests >= 2, 'an active queue is followed');
  await page.evaluate(() => { location.hash = '#/nothing-here'; });
  await page.getByText('This page does not exist.').waitFor();
  requests = 0;
  await page.waitForTimeout(3500);
  assert.equal(requests, 0, 'nothing is requested after leaving');
  await page.unroute('**/api/jobs');
  page.off('request', listen);
  assert.deepEqual(page.problems, []);
});

test('the next page buttons lead to a page, and all documents are written to files', async () => {
  await openLibrary();
  await page.locator('.export-button').click();
  await waitForText('.export-result', '4 files were written to the folder');
  assert.ok((await text('.export-result')).includes(path.join(app.dir, 'export')));
  assert.equal((await readdir(path.join(app.dir, 'export'))).length, 4);
  assert.deepEqual(page.problems, []);

  for (const [name, filter] of [['review', 'review'], ['uncertain', 'uncertain']]) {
    const { page_id: id } = await app.api('GET', '/pages/next?filter=' + filter);
    // The page view has its own tests, so it is replaced here.
    await page.route('**/static/js/views/page.js', (route) => route.fulfill({
      contentType: 'text/javascript', body: 'export async function mount() {}',
    }));
    await openLibrary();
    await page.locator(`.next-${name}-button`).click();
    await page.waitForURL('**/#/page/' + id);
  }
  assert.deepEqual(page.problems, []);
});

test('a missing document is reported', async () => {
  await rename(path.join(app.library, 'letters'), path.join(app.dir, 'moved-letters'));
  await openLibrary();
  await page.locator('.scan-button').click();
  await waitForText('.scan-summary', 'The files of 1 document are missing');
  await row('letters').locator('.document-file').filter({ hasText: 'Missing' }).waitFor();
  assert.deepEqual(page.problems, []);
});

test('without a credential there is a link to the settings', async () => {
  await page.route('**/api/credential', (route) => route.fulfill({ json: { configured: false, source: null } }));
  await openLibrary();
  await waitForText('.credential-notice', 'Transcription needs a Google API key.');
  assert.equal(await page.locator('.credential-notice a').getAttribute('href'), '#/settings');
  if (process.env.SCREENSHOTS) await page.screenshot({ path: path.join(process.env.SCREENSHOTS, 'library.png'), fullPage: true });
  assert.deepEqual(page.problems, []);
});
