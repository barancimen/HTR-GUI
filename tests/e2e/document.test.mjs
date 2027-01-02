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
  await page.locator('.page-cell').first().waitFor();
});

after(async () => {
  await browser?.close();
  await app?.stop();
});

const text = (selector) => page.locator(selector).innerText();
const numbers = () => page.locator('.page-grid .page-cell:not([hidden]) .page-number').allInnerTexts();
const pagesNow = async () => (await app.api('GET', '/documents/' + doc.id)).pages;

test('the document and its pages are shown', async () => {
  assert.equal(await text('h1'), 'loose-pages');
  assert.match(await text('.document-counts'), /5 pages: 5 new, 0 transcribed, 0 corrected/);
  assert.equal(await page.locator('.back-link').getAttribute('href'), '#/');
  assert.equal(await page.locator('.download-link').getAttribute('href'), `/api/documents/${doc.id}/export.md`);
  assert.equal(await page.locator('.document-view .continue-link').getAttribute('href'), `#/doc/${doc.id}/page/1`);
  assert.deepEqual(await numbers(), ['1', '2', '3', '4', '5']);
  const pages = await pagesNow();
  const first = page.locator('.page-grid .page-cell').first();
  assert.equal(await first.locator('.page-number').getAttribute('href'), '#/page/' + pages[0].id);
  assert.equal(await first.getAttribute('data-status'), 'new');
  assert.equal(await page.locator('.image-settings-notice').isHidden(), true);

  // The scans are only loaded when they are asked for.
  assert.equal(await page.locator('.page-thumb').count(), 0);
  await page.getByLabel('Scans', { exact: true }).check();
  assert.equal(await first.locator('.page-scan').getAttribute('href'), '#/page/' + pages[0].id);
  assert.equal(await first.locator('.page-thumb').getAttribute('loading'), 'lazy');
  await page.waitForFunction(() => document.querySelector('.page-thumb').naturalWidth > 0);

  // The actions on selected pages appear with the selection, and a change shows in the cells.
  assert.ok(await page.locator('.selection-bar').isHidden());
  await first.locator('.page-checkbox').check();
  await page.locator('.page-grid .page-cell').nth(2).locator('.page-checkbox').click({ modifiers: ['Shift'] });
  assert.match(await text('.selection-count'), /^3 pages are selected\./);
  await page.fill('#style-name', 'pencil');
  await page.locator('.set-style-button').click();
  await page.locator('#filter-style option', { hasText: 'pencil' }).waitFor({ state: 'attached' });
  await page.selectOption('#filter-style', '=pencil');
  assert.deepEqual(await numbers(), ['1', '2', '3']);
  assert.match(await first.getAttribute('title'), /^Page 1: new, style pencil$/);
  await page.locator('.select-none-button').click();
  assert.ok(await page.locator('.selection-bar').isHidden());

  await page.fill('.page-jump input', '4');
  await page.keyboard.press('Enter');
  await page.waitForFunction((hash) => location.hash === hash, '#/page/' + pages[3].id);
  assert.deepEqual(page.problems, []);
});

test('an open list is as wide as its box, which keeps its width', async () => {
  await page.goto(`${app.baseUrl}/#/doc/${doc.id}`);
  const filter = page.locator('#filter-status');
  await filter.waitFor();
  const width = () => filter.evaluate((node) => node.getBoundingClientRect().width);
  const before = await width();
  await filter.click();
  const list = await filter.evaluate((node) => parseFloat(getComputedStyle(node, '::picker(select)').width));
  assert.ok(Math.abs(list - before) < 0.5, `the list is ${list} wide and the box ${before}`);
  assert.ok(await filter.evaluate((node) => [...node.options].every((option) => option.scrollWidth <= option.clientWidth)));
  await filter.locator('option', { hasText: 'Transcribed' }).click();
  assert.equal(await filter.inputValue(), 'transcribed');
  assert.equal(await width(), before);
  await filter.selectOption('');
  assert.deepEqual(page.problems, []);
});

test('every view has the same menu, margins and text size', async () => {
  const layout = async (address, ready) => {
    await page.goto(app.baseUrl + address);
    await page.locator(ready).first().waitFor();
    return page.evaluate(() => {
      const main = getComputedStyle(document.querySelector('#app-main'));
      const nav = document.querySelector('#app-nav').getBoundingClientRect();
      // Not the button inside a dropdown, which only holds its text.
      const control = getComputedStyle(document.querySelector('#app-main :not(select) > button'));
      return [nav.left, nav.height, main.paddingLeft, main.fontSize, control.fontSize, control.paddingTop];
    });
  };
  const expected = await layout(`/#/doc/${doc.id}/page/1`, '.page-view button');
  for (const [address, ready] of [
    ['/#/', '.library-view'], [`/#/doc/${doc.id}`, '.document-view'], ['/#/search', '.search-form'],
    ['/#/settings', '.field'], ['/#/prompt', 'textarea'],
  ]) assert.deepEqual(await layout(address, ready), expected, address);
});

test('the button in the corner switches between light and dark, and the choice is kept', async () => {
  const paper = () => page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor);
  const button = page.locator('#theme-button');
  const light = await paper();
  await button.click();
  const dark = await paper();
  assert.notEqual(dark, light);
  await page.reload();
  await page.locator('#theme-button[title="Switch to light mode"]').waitFor();
  assert.equal(await paper(), dark);
  await button.click();
  assert.equal(await paper(), light);
  assert.deepEqual(page.problems, []);
});

// Shows the view what the server would say about a document with many pages.
const MANY = 30;
function manyPages(change = () => ({})) {
  return page.route(`**/api/documents/${doc.id}`, async (route) => {
    const answer = await (await route.fetch()).json();
    const pages = Array.from({ length: MANY }, (_, index) => ({
      ...answer.pages[0], id: 9000 + index, page_number: index + 1, style: '', job_status: null, job_batch: false, ...change(index),
    }));
    await route.fulfill({ json: { ...answer, page_count: MANY, sendable_count: MANY - 1, pages } });
  });
}
const openDocument = async () => {
  await page.goto('about:blank');
  await page.goto(`${app.baseUrl}/#/doc/${doc.id}`);
  await page.locator('.page-grid .page-cell').first().waitFor();
};

test('many pages are only sent after a question that says how many and at which price', async () => {
  await page.evaluate(() => localStorage.removeItem('htr.pages'));
  await manyPages((index) => (index === 0 ? { job_status: 'running', job_batch: true }
    : index === 1 ? { job_status: 'queued', job_batch: true } : {}));
  await openDocument();
  const cells = page.locator('.page-grid .page-cell');
  assert.equal(await cells.nth(0).getAttribute('title'), 'Page 1: new, in a batch');
  assert.equal(await cells.nth(1).getAttribute('title'), 'Page 2: new, waiting for a batch');
  const asked = [];
  const answer = (dialog) => { asked.push(dialog.message()); dialog.dismiss(); };
  page.on('dialog', answer);
  await page.locator('.transcribe-new-button').click();
  await page.locator('.select-all-button').click();
  await page.locator('.batch-choice input').check();
  await page.locator('.transcribe-selected-button').click();
  await page.locator('.batch-choice input').uncheck();
  page.off('dialog', answer);
  assert.deepEqual(asked, [
    'This sends 29 new pages to the model, now and at the normal price. Do you want to start?',
    'This sends 28 pages to the model, as a batch at half price. Do you want to start?',
  ]);
  await page.unroute(`**/api/documents/${doc.id}`);
  assert.deepEqual(page.problems, []);
});

test('the view is still followed after a reload failed, and opens without the names of styles', async () => {
  const address = `**/api/documents/${doc.id}`;
  await page.route('**/api/styles', (route) => route.abort());
  await manyPages(() => ({ job_status: 'queued' }));
  await openDocument();
  await page.unroute(address);

  await page.route('**/api/pages/bulk', (route) => route.fulfill({ json: { updated: 1 } }));
  await page.route(address, (route) => route.abort());
  await page.locator('.page-grid .page-checkbox').first().check();
  const failed = page.waitForEvent('requestfailed', (request) => request.url().endsWith('/documents/' + doc.id));
  await page.locator('.use-examples-button').click();
  await failed;
  await page.unroute(address);
  // The next round shows the five pages that there really are.
  await page.waitForFunction(() => document.querySelectorAll('.page-grid .page-cell').length === 5);
  await page.unroute('**/api/pages/bulk');
  await page.unroute('**/api/styles');
  page.problems.length = 0; // the browser notes every failed request
});

test('the filters and the selection are kept while another page is open', async () => {
  await openDocument();
  const pages = await pagesNow();
  await app.api('POST', '/pages/bulk', { page_ids: pages.slice(0, 3).map((item) => item.id), style: 'pencil' });
  await app.api('POST', `/pages/${pages[1].id}/versions`, { text: 'A {?word?}' });
  await app.api('POST', `/pages/${pages[2].id}/versions`, { text: 'A {?word?}' });
  await openDocument();
  await page.locator('.page-grid .page-checkbox').nth(4).check();
  await page.selectOption('#filter-status', 'transcribed');
  await page.selectOption('#filter-style', '=pencil');
  await page.locator('#filter-uncertain').check();
  assert.deepEqual(await numbers(), ['2', '3']);
  await page.locator('.page-grid .page-cell:not([hidden]) .page-number').first().click();
  await page.locator('.page-view').waitFor();
  await page.goBack();
  await page.locator('.page-grid .page-cell').first().waitFor({ state: 'attached' });
  assert.deepEqual(await numbers(), ['2', '3']);
  assert.equal(await page.inputValue('#filter-status'), 'transcribed');
  assert.equal(await page.inputValue('#filter-style'), '=pencil');
  assert.ok(await page.locator('#filter-uncertain').isChecked());
  assert.match(await text('.selection-count'), /^1 page is selected\. 1 of them is hidden/);

  // Another document has its own.
  const other = (await app.api('GET', '/documents')).find((item) => item.id !== doc.id);
  await page.selectOption('.document-select', String(other.id));
  await page.locator('h1', { hasText: other.name }).waitFor();
  assert.equal(await page.inputValue('#filter-status'), '');
  assert.equal((await numbers()).length, other.page_count);
  assert.ok(await page.locator('.selection-bar').isHidden());
  assert.deepEqual(page.problems, []);
});
