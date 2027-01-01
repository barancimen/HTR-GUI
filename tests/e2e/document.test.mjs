// The document view: the list of pages, selecting, filtering and changing
// many pages at once.

import assert from 'node:assert/strict';
import { rm } from 'node:fs/promises';
import path from 'node:path';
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
const box = (number) => page.getByLabel(`Select page ${number}`, { exact: true });
const column = (name) => page.locator(`.page-row:not([hidden]) .page-${name}`).allInnerTexts();
const pagesNow = async () => (await app.api('GET', '/documents/' + doc.id)).pages;

async function selection() {
  const numbers = [];
  for (let i = 1; i <= 5; i += 1) if (await box(i).isChecked()) numbers.push(i);
  return numbers;
}

async function waitForText(selector, pattern) {
  await page.locator(selector).filter({ hasText: pattern }).first().waitFor();
}

// Runs a bulk action and waits for its report and the end of the reload.
async function act(button, message) {
  await page.locator(button).click();
  await page.getByText(message, { exact: true }).waitFor();
  await page.locator(button + ':not([disabled])').waitFor();
  await page.getByText(message, { exact: true }).click(); // closes the message
}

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

test('pages are selected one by one, in ranges and all together', async () => {
  assert.equal(await page.locator('.transcribe-selected-button').isDisabled(), true);
  await box(2).click();
  await box(4).click({ modifiers: ['Shift'] });
  assert.deepEqual(await selection(), [2, 3, 4]);
  assert.match(await text('.selection-count'), /3 pages are selected/);
  await box(3).click({ modifiers: ['Shift'] });
  assert.deepEqual(await selection(), [2], 'a range can be taken out again');
  await page.locator('.select-all-button').click();
  assert.deepEqual(await selection(), [1, 2, 3, 4, 5]);
  await page.locator('.select-none-button').click();
  assert.deepEqual(await selection(), []);
  await page.locator('.select-transcribed-button').click();
  assert.deepEqual(await selection(), []);
  await page.locator('.select-new-button').click();
  assert.deepEqual(await selection(), [1, 2, 3, 4, 5]);
  await page.locator('.select-none-button').click();
  assert.deepEqual(page.problems, []);
});

test('the selected pages are transcribed and the list follows the queue', async () => {
  await box(1).click();
  await box(2).click();
  await page.locator('.transcribe-selected-button').click();
  await waitForText('.message', '2 pages were added to the queue.');
  await waitForText('.document-counts', '3 new, 2 transcribed');
  assert.deepEqual(await selection(), [1, 2], 'the selection is kept');
  assert.deepEqual(await column('status'), ['Transcribed', 'Transcribed', 'New', 'New', 'New']);
  assert.deepEqual(await column('uncertain'), ['3', '3', '', '', '']);
  assert.deepEqual(page.problems, []);
});

test('pages are marked as corrected and back, and pages without text are skipped', async () => {
  await page.locator('.select-all-button').click();
  await act('.mark-corrected-button',
    '2 pages were marked as corrected. 3 pages were skipped because there is no transcription yet.');
  assert.deepEqual(await column('status'), ['Corrected', 'Corrected', 'New', 'New', 'New']);
  assert.deepEqual(await selection(), [1, 2, 3, 4, 5]);
  await page.locator('.select-corrected-button').click();
  assert.deepEqual(await selection(), [1, 2]);
  await box(2).click();
  await act('.mark-not-corrected-button', '1 page was marked as not corrected.');
  assert.deepEqual(await column('status'), ['Transcribed', 'Corrected', 'New', 'New', 'New']);
  assert.deepEqual(page.problems, []);
});

test('pages are used as examples and removed again', async () => {
  await act('.use-examples-button', '1 page was chosen as examples.');
  assert.deepEqual(await column('example'), ['Yes', '', '', '', '']);
  await act('.stop-examples-button', '1 page was removed from the examples.');
  assert.deepEqual((await pagesNow()).map((item) => item.is_example), [false, false, false, false, false]);
  assert.deepEqual(page.problems, []);
});

test('a style is set and cleared', async () => {
  await page.locator('.set-style-button').click();
  await waitForText('.message-error', 'Type the name of a style first.');
  await page.locator('.message-error').click();
  await page.locator('.select-all-button').click();
  await box(5).click();
  await page.locator('#style-name').fill('pencil');
  await act('.set-style-button', '4 pages were given the style "pencil".');
  assert.deepEqual(await column('style'), ['pencil', 'pencil', 'pencil', 'pencil', '']);
  await page.locator('#style-names option[value="pencil"]').waitFor({ state: 'attached' });
  await page.locator('.select-none-button').click();
  await box(4).click();
  await act('.clear-style-button', '1 page was left without a style.');
  assert.deepEqual(await column('style'), ['pencil', 'pencil', 'pencil', '', '']);
  assert.deepEqual(page.problems, []);
});

test('filters limit the list and the selection buttons', async () => {
  const status = page.locator('#filter-status');
  const style = page.locator('#filter-style');
  await style.selectOption({ label: 'pencil' });
  assert.deepEqual(await column('number'), ['1', '2', '3']);
  assert.match(await text('.selection-count'), /1 page is selected\. 1 of them is hidden by the filters/);
  await status.selectOption('new');
  assert.deepEqual(await column('number'), ['3']);
  await page.locator('.select-all-button').click();
  assert.deepEqual(await selection(), [3]);
  await status.selectOption('');
  await style.selectOption({ label: 'No style' });
  assert.deepEqual(await column('number'), ['4', '5']);
  await status.selectOption('corrected');
  assert.equal(await page.getByText('No pages match these filters.').isVisible(), true);
  await status.selectOption('');
  await style.selectOption({ label: 'All' });
  assert.deepEqual(await column('number'), ['1', '2', '3', '4', '5']);
  assert.deepEqual(page.problems, []);
});

test('new pages are transcribed without losing the filter, the selection or the scroll position', async () => {
  await page.locator('#filter-style').selectOption({ label: 'No style' });
  await page.locator('.select-all-button').click();
  await page.locator('.transcribe-new-button').click();
  await waitForText('.message', '3 pages were added to the queue.');
  await page.setViewportSize({ width: 1400, height: 400 });
  const scrolled = await page.evaluate(() => { window.scrollTo(0, 300); return window.scrollY; });
  assert.ok(scrolled > 0);
  await waitForText('.document-counts', '0 new, 4 transcribed, 1 corrected');
  assert.equal(await page.evaluate(() => window.scrollY), scrolled);
  await page.setViewportSize({ width: 1400, height: 900 });
  assert.deepEqual(await column('number'), ['4', '5']);
  assert.deepEqual(await selection(), [4, 5]);
  assert.equal(await page.locator('.transcribe-new-button').isDisabled(), true);
  assert.deepEqual(page.problems, []);
});

test('the list is not reloaded once the queue is empty or the view is left', async () => {
  let requests = 0;
  const listen = (request) => { if (request.url().endsWith('/api/documents/' + doc.id)) requests += 1; };
  page.on('request', listen);
  await page.waitForTimeout(3500);
  assert.equal(requests, 0);
  await page.route('**/api/documents/' + doc.id, async (route) => {
    const json = await (await route.fetch()).json();
    json.pages[0].job_status = 'queued';
    await route.fulfill({ json });
  });
  await page.reload();
  await waitForText('.page-job', 'Waiting');
  await page.waitForTimeout(3500);
  assert.ok(requests >= 2);
  await page.evaluate(() => { location.hash = '#/nothing-here'; });
  await page.getByText('This page does not exist.').waitFor();
  requests = 0;
  await page.waitForTimeout(3500);
  assert.equal(requests, 0);
  page.off('request', listen);
  await page.unroute('**/api/documents/' + doc.id);
  assert.deepEqual(page.problems, []);
});

test('image settings of the document are removed, and a missing scan is noted', async () => {
  await app.api('PATCH', '/documents/' + doc.id, { preprocess: { rotate: 90 } });
  await rm(path.join(app.library, 'loose-pages', 'page05.jpg'));
  await app.api('POST', '/library/scan', {});
  await page.goto(`${app.baseUrl}/#/doc/${doc.id}`);
  await page.locator('.image-settings-notice').waitFor();
  assert.deepEqual(await column('notes'), ['', '', '', '', 'The scan is missing.']);
  if (process.env.SCREENSHOTS) await page.screenshot({ path: path.join(process.env.SCREENSHOTS, 'document.png'), fullPage: true });
  await page.locator('.reset-image-settings-button').click();
  await page.locator('.image-settings-notice').waitFor({ state: 'hidden' });
  assert.equal((await app.api('GET', '/documents/' + doc.id)).preprocess, null);
  assert.deepEqual(page.problems, []);
});
