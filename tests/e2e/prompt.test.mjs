import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;

before(async () => {
  app = await startApp({ samples: false });
  browser = await openBrowser();
  page = await openPage(browser, app.baseUrl + '/#/prompt');
  await page.waitForSelector('#prompt-text');
});
after(async () => {
  await browser?.close();
  await app?.stop();
});

const state = () => page.textContent('.prompt-state');
const text = () => page.inputValue('#prompt-text');
const rows = () => page.locator('.prompt-history tbody tr').count();
const button = (name) => page.getByRole('button', { name, exact: true });

test('editing and saving adds to the history', async () => {
  const original = (await app.api('GET', '/prompt')).text;
  assert.equal(await text(), original);
  assert.equal(await state(), 'All changes are saved.');
  assert.equal(await rows(), 1);

  await page.fill('#prompt-text', 'My second prompt.\nWith two lines.');
  assert.equal(await state(), 'There are unsaved changes.');
  await button('Save').click();
  await page.waitForFunction(() => document.querySelectorAll('.prompt-history tbody tr').length === 2);
  assert.equal(await state(), 'All changes are saved.');
  assert.equal((await app.api('GET', '/prompt')).text, 'My second prompt.\nWith two lines.');
  assert.match(await page.textContent('.prompt-history tbody tr:first-child'),
    /^\d{1,2} \w{3,4} \d{4} \d\d:\d\d \(in use\)My second prompt/);
  assert.deepEqual(page.problems, []);
});

test('coming back during a save shows what was saved', async () => {
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  await page.route('**/api/prompt', async (route) => {
    if (route.request().method() === 'PUT') await held;
    await route.continue();
  });
  const request = page.waitForRequest((candidate) => candidate.method() === 'PUT');
  await page.fill('#prompt-text', 'My third prompt.');
  await button('Save').click();
  await request;
  await page.evaluate(() => { location.hash = '#/search'; });
  await page.waitForTimeout(200);
  await page.evaluate(() => { location.hash = '#/prompt'; });
  await page.waitForTimeout(500);
  release();
  await page.waitForFunction(() => document.querySelectorAll('.prompt-history tbody tr').length === 3);
  assert.equal(await text(), 'My third prompt.');
  assert.equal(await state(), 'All changes are saved.');
  assert.ok(await page.locator('.prompt-restored').isHidden());
  await page.unroute('**/api/prompt');
  assert.deepEqual(page.problems, []);
});

test('unsaved text outlives the tab and can be discarded', async () => {
  const saved = await text();
  await page.fill('#prompt-text', 'A draft.');
  const next = await page.context().newPage();
  await page.close();
  page = next;
  page.problems = [];
  await page.goto(app.baseUrl + '/#/prompt');
  await page.waitForSelector('#prompt-text');
  assert.equal(await text(), 'A draft.');
  await button('Discard the unsaved changes').click();
  assert.equal(await text(), saved);
  assert.equal(await state(), 'All changes are saved.');
});

test('the prompt can be edited when the browser blocks storage', async () => {
  const blocked = await openPage(browser);
  await blocked.addInitScript(() => {
    for (const name of ['localStorage', 'sessionStorage']) {
      Object.defineProperty(window, name, { get() { throw new DOMException('Blocked', 'SecurityError'); } });
    }
  });
  await blocked.goto(app.baseUrl + '/#/prompt');
  await blocked.fill('#prompt-text', 'Without storage.');
  assert.equal(await blocked.textContent('.prompt-state'), 'There are unsaved changes.');
  assert.deepEqual(blocked.problems, []);
  await blocked.context().close();
});
