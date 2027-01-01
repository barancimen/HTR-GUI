// The document view: the list of pages, selecting, filtering and changing
// many pages at once.

import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;
let doc; // the folder with five images

before(async () => {
  app = await startApp();
  const documents = await app.seed({ transcribe: false });
  doc = documents.find((item) => item.name === 'loose-pages');
  browser = await openBrowser();
  page = await openPage(browser);
  // Same as in openPage, but the browser's own request for an icon, which the
  // app does not have, is not a problem.
  page.removeAllListeners('console');
  page.on('console', (message) => {
    if (message.type() === 'error' && !message.location().url.endsWith('/favicon.ico')) page.problems.push(message.text());
  });
  await page.goto(`${app.baseUrl}/#/doc/${doc.id}`);
  await page.locator('.page-row').first().waitFor();
});

after(async () => {
  await browser?.close();
  await app?.stop();
});

const text = (selector) => page.locator(selector).innerText();
const column = (name) => page.locator(`.page-row:not([hidden]) .page-${name}`).allInnerTexts();
const pagesNow = async () => (await app.api('GET', '/documents/' + doc.id)).pages;

test('the document and its pages are shown', async () => {
  assert.equal(await text('h1'), 'loose-pages');
  assert.match(await text('.document-counts'), /5 pages: 5 new, 0 transcribed, 0 corrected/);
  assert.equal(await page.locator('.back-link').getAttribute('href'), '#/');
  assert.equal(await page.locator('.download-link').getAttribute('href'), `/api/documents/${doc.id}/export.md`);
  assert.deepEqual(await column('number'), ['1', '2', '3', '4', '5']);
  const pages = await pagesNow();
  const first = page.locator('.page-row').first();
  assert.equal(await first.locator('.page-scan a').getAttribute('href'), '#/page/' + pages[0].id);
  assert.equal(await first.locator('.page-number a').getAttribute('href'), '#/page/' + pages[0].id);
  const thumb = first.locator('.page-thumb');
  assert.equal(await thumb.getAttribute('loading'), 'lazy');
  await page.waitForFunction(() => document.querySelector('.page-thumb').naturalWidth > 0);
  assert.equal(await page.locator('.image-settings-notice').isHidden(), true);
  assert.deepEqual(page.problems, []);
});
