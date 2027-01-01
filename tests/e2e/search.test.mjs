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
