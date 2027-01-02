import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;
let pages;

before(async () => {
  app = await startApp();
  await app.seed();
  ({ pages } = await app.api('GET', '/pages'));
  const [first] = pages;
  await app.api('PUT', '/versions/' + first.current_version_id, {
    text: 'A Zebra here\n\nand a zebra with {?strips?} and {??}\n<b>bold</b> zebra',
  });
  ({ pages } = await app.api('GET', '/pages'));
  browser = await openBrowser();
  page = await openPage(browser, app.baseUrl + '/#/search');
  await page.waitForSelector('#search-pattern');
});
after(async () => {
  await browser?.close();
  await app?.stop();
});

const summary = (source) => page.waitForFunction((expected) =>
  new RegExp(expected).test(document.querySelector('.search-summary')?.textContent), source);
const marks = () => page.locator('.search-results mark').allTextContents();

test('all uncertain marks are found and marked', async () => {
  await page.getByRole('button', { name: 'Find all uncertain marks' }).click();
  await summary('lines match');
  const found = await marks();
  assert.equal(found.length, pages.reduce((sum, entry) => sum + entry.uncertain_count, 0));
  assert.ok(found.every((mark) => /^\{\?.*\?\}$/.test(mark)));
  assert.ok(found.includes('{?strips?}') && found.includes('{??}'));
  assert.equal(await page.inputValue('#search-pattern'), '\\{\\?.*?\\?\\}');

  const { matches } = await app.api('GET', '/search?q=' + encodeURIComponent('\\{\\?.*?\\?\\}'));
  const links = await page.locator('a.search-match').evaluateAll((all) =>
    all.map((link) => link.getAttribute('href')));
  assert.deepEqual(links, matches.map((match) => `#/page/${match.page_id}?line=${match.line_number}`));
  assert.ok(links.includes(`#/page/${pages[0].id}?line=3`));
  assert.equal(await page.locator('.search-document').count(), new Set(matches.map((m) => m.document_id)).size);
  assert.deepEqual(page.problems, []);
});

test('one document can be searched, and the rest of many matches can be shown', async () => {
  const [first] = pages;
  const other = pages.find((entry) => entry.document_id !== first.document_id);
  const lines = (word, count) => Array.from({ length: count }, (_, index) => `${word} ${index + 1}`).join('\n');
  await app.api('PUT', '/versions/' + first.current_version_id, { text: lines('walrus', 1203) });
  await app.api('PUT', '/versions/' + other.current_version_id, { text: lines('walrus', 2) });

  await page.fill('#search-pattern', 'walrus');
  await page.selectOption('#search-document', String(other.document_id));
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  await summary('^2 lines match\\.$');
  assert.ok(await page.locator('.search-more').isHidden());
  assert.equal(await page.inputValue('#search-document'), String(other.document_id));

  await page.selectOption('#search-document', '');
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  await summary('^1205 lines match\\. The first 500 are shown\\.$');
  await page.getByRole('button', { name: 'Show 500 more' }).click();
  await summary('The first 1000 are shown');
  const links = page.locator('a.search-match');
  assert.equal(await links.count(), 1000);
  assert.ok(await links.nth(500).evaluate((node) => node === document.activeElement));
  assert.ok(await page.locator('.show-more').isHidden(), 'fewer than 500 are left');

  // The way back from a page leads to the same place in the longer list.
  await links.nth(900).click();
  await page.locator('.page-view').waitFor();
  await page.goBack();
  await summary('The first 1000 are shown');
  await page.waitForFunction(() => [...document.querySelectorAll('a.search-match')].indexOf(document.activeElement) === 900);

  await page.getByRole('button', { name: 'Show all 1205' }).click();
  await summary('^1205 lines match\\.$');
  assert.equal(await links.count(), 1205);
  assert.ok(await page.locator('.search-more').isHidden());
  assert.deepEqual(page.problems, []);
});
