import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;
let pages;

// The app has no icon, which Chrome reports as an error of its own.
async function openView(url) {
  const view = await openPage(browser);
  view.removeAllListeners('console');
  view.on('console', (message) => {
    if (message.type() === 'error' && !message.location().url.endsWith('/favicon.ico')) {
      view.problems.push(message.text());
    }
  });
  await view.goto(url);
  return view;
}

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
  page = await openView(app.baseUrl + '/#/search');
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

test('all illustrations are found', async () => {
  await page.getByRole('button', { name: 'Find all illustrations' }).click();
  await page.waitForFunction(() => document.querySelector('#search-pattern')?.value.includes('Illustration'));
  await summary(`${pages.length - 1} lines match`);
  assert.deepEqual(new Set(await marks()), new Set(['[Illustration:']));
  assert.deepEqual(page.problems, []);
});

test('upper and lower case, the address and the back button', async () => {
  await page.fill('#search-pattern', 'zebra');
  await page.press('#search-pattern', 'Enter');
  await summary('^3 lines match');
  assert.deepEqual(await marks(), ['Zebra', 'zebra', 'zebra']);
  assert.ok((await page.textContent('.search-results')).includes('<b>bold</b>'));

  await page.check('#search-case');
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  await summary('^2 lines match');
  assert.match(page.url(), /#\/search\?q=zebra&case=1$/);

  await page.reload();
  await summary('^2 lines match');
  assert.equal(await page.isChecked('#search-case'), true);
  await page.goBack();
  await summary('^3 lines match');
  assert.equal(await page.isChecked('#search-case'), false);

  // Characters with a meaning in an address survive the round trip.
  const pattern = '(rain|ze.ra)? [&+%#=]?';
  await page.fill('#search-pattern', pattern);
  await page.press('#search-pattern', 'Enter');
  await page.waitForFunction(() => location.hash.includes('rain'));
  await summary('lines match');
  await page.reload();
  await summary('lines match');
  assert.equal(await page.inputValue('#search-pattern'), pattern);
  assert.deepEqual(page.problems, []);
});

test('the back button returns to the match that was opened', async () => {
  await page.goto(app.baseUrl + '/#/search?q=zebra');
  await summary('^3 lines match');
  await page.locator('a.search-match').nth(1).click();
  await page.waitForFunction(() => location.hash.startsWith('#/page/'));
  assert.ok(page.url().endsWith(`#/page/${pages[0].id}?line=3`));
  // The page view is tested in its own file.
  page.problems.length = 0;
  await page.goBack();
  await page.waitForFunction(() => document.activeElement?.matches('a.search-match'));
  assert.ok((await page.evaluate(() => document.activeElement.href)).endsWith('?line=3'));
});

test('no match and a long list are described', async () => {
  await page.goto(app.baseUrl + '/#/search?q=nothinglikethis');
  await summary('No line matches');
  const text = Array.from({ length: 600 }, (_, i) => 'row ' + i).join('\n');
  await app.api('PUT', '/versions/' + pages[1].current_version_id, { text });
  await page.goto(app.baseUrl + '/#/search?q=' + encodeURIComponent('^row'));
  await summary('600 lines match. Only the first 500 are shown');
});

test('an invalid pattern shows the error of the server near the input', async () => {
  page.problems.length = 0;
  await page.fill('#search-pattern', '(open');
  await page.press('#search-pattern', 'Enter');
  await page.waitForSelector('#search-error:not([hidden])');
  assert.match(await page.textContent('#search-error'), /pattern is not valid/);
  assert.equal(await page.inputValue('#search-pattern'), '(open');
  assert.ok(page.problems.every((problem) => problem.includes('status of 400')), page.problems.join('\n'));
});
