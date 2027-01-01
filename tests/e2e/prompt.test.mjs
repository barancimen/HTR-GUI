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
  assert.match(await page.textContent('.prompt-history tbody tr:first-child'), /in use.*My second prompt/);
  assert.deepEqual(page.problems, []);
});
