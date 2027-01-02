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

test('a view that could not be loaded can be tried again', async () => {
  const again = page.getByRole('button', { name: 'Try again', exact: true });
  // The view itself, a module that it needs, and its data.
  for (const [view, blocked] of [
    ['examples', '**/views/examples.js'],
    ['settings', '**/views/fields.js'],
    ['prompt', '**/api/prompt'],
  ]) {
    await page.route(blocked, (route) => route.abort());
    await page.click(`#app-nav [data-route=${view}]`);
    await again.waitFor();
    assert.equal(await page.textContent('#app-main .error'),
      'This view could not be shown. The server could not be reached.');
    await page.unroute(blocked);
    await again.click();
    await page.waitForSelector('#app-main h1');
    assert.equal(await again.count(), 0);
  }
  assert.ok(page.problems.length > 0);
  page.problems.length = 0;
});

test('the menu and the title say which view is open', async () => {
  for (const [hash, title, entry] of [
    ['#/jobs', 'Queue - Handwriting transcription', 'jobs'],
    ['#/nothing', 'Handwriting transcription', null],
    ['#/', 'Documents - Handwriting transcription', 'documents'],
  ]) {
    await go(hash);
    await page.waitForFunction((wanted) => document.title === wanted, title);
    assert.deepEqual(await page.locator('#app-nav [aria-current=page]')
      .evaluateAll((links) => links.map((link) => link.dataset.route)), entry ? [entry] : []);
  }
});

test('the wheel scrolls and leaves a focused number alone', async () => {
  await go('#/settings');
  const field = page.locator('#setting-max_retries');
  await field.focus();
  await field.hover();
  const before = await field.inputValue();
  await page.mouse.wheel(0, 200);
  await page.waitForFunction(() => window.scrollY > 0);
  assert.equal(await field.inputValue(), before);
});

test('the look follows the system until another one is chosen, in every tab', async () => {
  const other = await page.context().newPage();
  await other.goto(app.baseUrl + '/#/search');
  const offers = (tab, look) => tab.waitForFunction((wanted) =>
    document.getElementById('theme-button').title === `Switch to ${wanted} mode`, look);
  const colour = (tab) => tab.evaluate(() => getComputedStyle(document.body).color);
  for (const tab of [page, other]) await tab.emulateMedia({ colorScheme: 'light' });
  await offers(other, 'dark');
  const light = await colour(page);

  await page.click('#theme-button');
  await offers(page, 'light');
  await offers(other, 'light');
  assert.notEqual(await colour(page), light);
  assert.equal(await colour(other), await colour(page));

  // Back to the look of the system, which is followed again.
  await page.click('#theme-button');
  await offers(other, 'dark');
  assert.equal(await colour(other), light);
  for (const tab of [page, other]) {
    await tab.emulateMedia({ colorScheme: 'dark' });
    await offers(tab, 'light');
    assert.notEqual(await colour(tab), light);
  }
  await page.emulateMedia({ colorScheme: null });
  await other.close();
});

test('an error is shown once and can be closed with the keyboard', async () => {
  await page.evaluate(async () => {
    const { toast } = await import('/static/js/dom.js');
    toast('It failed.', 'error');
    toast('Something else failed.', 'error');
    toast('It failed.', 'error');
  });
  const errors = page.locator('.message-error .message-text');
  assert.deepEqual(await errors.allTextContents(), ['Something else failed.', 'It failed.']);
  await page.getByRole('button', { name: 'Close this message' }).first().focus();
  await page.keyboard.press('Enter');
  assert.deepEqual(await errors.allTextContents(), ['It failed.']);
  await page.getByRole('button', { name: 'Close this message' }).click();
  assert.equal(await errors.count(), 0);
});
