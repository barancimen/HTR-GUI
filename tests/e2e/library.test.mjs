// The library view: scanning, uploading, counts and actions on everything.

import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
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
