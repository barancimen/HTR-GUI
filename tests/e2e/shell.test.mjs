import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;

before(async () => {
  app = await startApp();
  await app.seed();
  browser = await openBrowser();
  page = await openPage(browser, app.baseUrl + '/#/search');
  page.setDefaultTimeout(8000);
  await page.waitForSelector('#search-pattern');
});
after(async () => {
  await browser?.close();
  await app?.stop();
});

const go = (hash) => page.evaluate((next) => { location.hash = next; }, hash);

test('coming back to a page during a slow save shows the saved text', async () => {
  const [document] = await app.api('GET', '/documents');
  const { pages } = await app.api('GET', `/documents/${document.id}`);
  const id = pages[0].id;
  await go('#/page/' + id);
  await page.waitForSelector('.cm-focused');
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  await page.route('**/api/versions/*', async (route) => {
    if (route.request().method() === 'PUT') await held;
    await route.continue();
  });
  const request = page.waitForRequest((candidate) => candidate.method() === 'PUT');
  await page.keyboard.press('Control+Home');
  await page.keyboard.type('First words. ');
  await page.click('.next-page');
  await request;
  await page.evaluate(() => document.querySelector('.page-view').setAttribute('data-old', ''));
  await page.goBack();
  await page.waitForTimeout(700);
  release();
  await page.waitForSelector('.page-view:not([data-old]) .cm-focused');
  assert.match(await page.textContent('.cm-content'), /^First words\. /);

  // The next change keeps what was saved.
  const saved = page.waitForResponse((response) => response.request().method() === 'PUT');
  await page.keyboard.press('Control+Home');
  await page.keyboard.type('Second words. ');
  await page.keyboard.press('Control+s');
  await saved;
  const { versions } = await app.api('GET', '/pages/' + id);
  const { text } = await app.api('GET', '/versions/' + versions.find((version) => version.is_current).id);
  assert.match(text, /^Second words\. First words\. /);
  await page.unroute('**/api/versions/*');
  assert.deepEqual(page.problems, []);
});
