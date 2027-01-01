import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;

before(async () => {
  app = await startApp();
  browser = await openBrowser();
  page = await openPage(browser, app.baseUrl + '/#/settings');
  await page.waitForSelector('.settings-image form');
});
after(async () => {
  await browser?.close();
  await app?.stop();
});

const values = async () => (await app.api('GET', '/settings')).values;

async function submit(section, expected) {
  await page.click(`${section} .settings-form button[type=submit]`);
  await page.waitForFunction(([selector, source]) =>
    new RegExp(source).test(document.querySelector(selector).textContent),
  [`${section} .settings-form .form-message`, expected]);
}

test('every type of control can be changed and saved', async () => {
  const note = page.locator('[data-key=concurrency] .field-default');
  assert.equal(await note.isVisible(), false);
  await page.fill('#setting-model', 'another-model');
  await page.fill('#setting-concurrency', '2');
  await page.fill('#setting-temperature', '0.5');
  await page.uncheck('#setting-examples_prefer_same_style');
  await page.selectOption('#setting-thinking_level', { label: 'Model default' });
  assert.match(await note.textContent(), /default is 4\./);
  assert.equal(await note.isVisible(), true);

  const request = page.waitForRequest((candidate) => candidate.method() === 'PUT');
  await submit('.settings-general', 'were saved');
  assert.deepEqual((await request).postDataJSON(), {
    model: 'another-model', concurrency: 2, temperature: 0.5,
    examples_prefer_same_style: false, thinking_level: '',
  });
  const stored = await values();
  assert.equal(stored.model, 'another-model');
  assert.equal(stored.temperature, 0.5);
  assert.equal(stored.thinking_level, '');
  await submit('.settings-general', 'Nothing was changed');
  assert.deepEqual(page.problems, []);
});
