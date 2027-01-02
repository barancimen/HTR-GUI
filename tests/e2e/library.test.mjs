// The library view: scanning, uploading, counts and actions on everything.

import assert from 'node:assert/strict';
import { copyFile, mkdir, rename, writeFile } from 'node:fs/promises';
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

test('a scan shows the documents, what was added and unreadable files', async () => {
  await writeFile(path.join(app.library, 'broken.pdf'), 'this is not a PDF');
  await page.locator('.scan-button').click();
  await waitForText('.scan-summary', '3 new documents and 12 new pages');
  await waitForText('.scan-errors', 'broken.pdf');
  assert.equal(await page.locator('.document-row').count(), 3);
  assert.deepEqual(await totals(), [12, 12, 0, 0]);
  const pdf = row('notebook-2019.pdf');
  assert.equal(await pdf.locator('.document-pages').innerText(), '4');
  assert.ok(await pdf.locator('.document-missing').isHidden());
  assert.match(await pdf.locator('.progress').getAttribute('title'), /^0 of 4 pages are corrected/);
  const id = await pdf.getAttribute('data-document-id');
  assert.equal(await pdf.locator('.document-name a').getAttribute('href'), '#/doc/' + id);
  assert.equal(await pdf.locator('.download-link').getAttribute('href'), `/api/documents/${id}/export.md`);

  // A document continues at the page that was open last.
  assert.ok(await page.locator('.continue-place').isHidden());
  assert.equal(await pdf.locator('.continue-link').innerText(), 'Start at page 1');
  await pdf.locator('.continue-link').click();
  await page.locator('.next-page').click();
  await page.locator('.page-count', { hasText: 'of 4' }).waitFor();
  await page.waitForFunction(() => document.querySelector('.page-number')?.value === '2');
  await page.locator('#app-nav a[data-route=documents]').click();
  await waitForText('.continue-place', 'Continue with notebook-2019.pdf at page 2');
  assert.equal(await pdf.locator('.continue-link').innerText(), 'Continue at page 2');
  assert.equal(await pdf.locator('.continue-link').getAttribute('href'), `#/doc/${id}/page/2`);
  assert.ok(!await page.locator('.library-folder').getAttribute('open'), 'the upload form is folded away');
  assert.deepEqual(page.problems, []);
});

test('the link to continue with keeps the keyboard focus while the queue is followed', async () => {
  const batches = await app.api('GET', '/jobs');
  await page.route('**/api/jobs', (route) => route.fulfill({ json: { ...batches, active: true } }));
  const polled = () => page.waitForResponse('**/api/documents');
  await page.reload();
  await page.locator('.continue-place a').waitFor();
  await page.locator('.continue-place a').focus();
  await polled();
  await polled();
  assert.ok(await page.locator('.continue-place a').evaluate((node) => node === document.activeElement));
  await page.unroute('**/api/jobs');
});

test('the list of documents shows the name first and the folder after it', async () => {
  await mkdir(path.join(app.library, 'archive/box 3'), { recursive: true });
  await copyFile(path.join(app.library, 'notebook-2019.pdf'), path.join(app.library, 'archive/box 3/notebook-2019.pdf'));
  await app.api('POST', '/library/scan', {});
  const doc = (await app.api('GET', '/documents')).find((item) => item.path.startsWith('archive/'));
  await page.goto(`${app.baseUrl}/#/doc/${doc.id}`);
  const select = page.locator('.document-select');
  const option = select.locator(`option[value="${doc.id}"]`);
  assert.equal(await option.textContent(), 'notebook-2019.pdf (archive/box 3)');
  assert.equal(await option.getAttribute('title'), 'archive/box 3/notebook-2019.pdf');
  assert.match(await select.getAttribute('title'), /^archive\/box 3\/notebook-2019\.pdf\n/);
  await page.goto(app.baseUrl + '/#/');
  assert.deepEqual(page.problems, []);
});

// Shows the page what the server would say about other numbers of pages.
const changeDocuments = (changes) => page.route('**/api/documents', async (route) => {
  const documents = await (await route.fetch()).json();
  await route.fulfill({ json: documents.map((doc) => ({ ...doc, ...changes[doc.name] })) });
});
const asked = [];
const answerNo = (dialog) => { asked.push(dialog.message()); dialog.dismiss(); };

test('pages in the queue and in batches are shown, and only pages that can be sent are counted', async () => {
  assert.ok(await page.getByRole('columnheader', { name: 'Queue' }).isHidden());
  const none = { queue_count: 0, batch_count: 0, sendable_count: 0 };
  await changeDocuments({
    'notebook-2019.pdf': { ...none, counts: { new: 340, transcribed: 0, corrected: 0 }, queue_count: 2, batch_count: 300, sendable_count: 38 },
    'loose-pages': { ...none, batch_count: 5 },
  });
  await page.reload();
  const pdf = page.locator('.document-row', { hasText: 'notebook-2019.pdf' }).last();
  assert.equal(await pdf.locator('.document-queue').innerText(), '2 waiting, 300 in a batch');
  assert.ok(await row('loose-pages').locator('.transcribe-document-button').isDisabled());
  const sendable = (await page.evaluate(async () => (await fetch('/api/documents')).json()))
    .reduce((sum, doc) => sum + doc.sendable_count, 0);

  page.on('dialog', answerNo);
  const sent = [];
  page.on('request', (request) => { if (request.url().endsWith('/api/transcribe')) sent.push(request.postDataJSON()); });
  await page.locator('.transcribe-all-button').click();
  await pdf.locator('.transcribe-document-button').click();
  await page.locator('.batch-choice input').check();
  await pdf.locator('.transcribe-document-button').click();
  await page.locator('.batch-choice input').uncheck();
  assert.deepEqual(asked, [
    `This sends ${sendable} new pages to the model, now and at the normal price. Do you want to start?`,
    'This sends 38 new pages to the model, now and at the normal price. Do you want to start?',
    'This sends 38 new pages to the model, as a batch at half price. Do you want to start?',
  ]);
  assert.deepEqual(sent, []);
  page.off('dialog', answerNo);
  await page.unroute('**/api/documents');
  assert.deepEqual(page.problems, []);
});

test('the list is still followed after a reload failed', async () => {
  const jobs = await app.api('GET', '/jobs');
  await page.route('**/api/jobs', (route) => route.fulfill({ json: { ...jobs, active: true } }));
  await page.reload();
  await page.locator('.document-row').first().waitFor();
  await page.route('**/api/documents', (route) => route.abort());
  const failed = page.waitForEvent('requestfailed', (request) => request.url().endsWith('/api/documents'));
  await page.evaluate(() => { document.querySelector('.library-folder').open = true; });
  await page.locator('.scan-button').click();
  await failed;
  await page.unroute('**/api/documents');
  await page.waitForResponse('**/api/documents');
  await page.unroute('**/api/jobs');
  page.problems.length = 0; // the browser notes every failed request
});
