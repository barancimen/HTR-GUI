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
      const control = getComputedStyle(document.querySelector('#app-main button'));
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
