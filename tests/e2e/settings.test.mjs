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

async function reopen() {
  await page.click('#app-nav [data-route=search]');
  await page.waitForSelector('#search-pattern');
  await page.click('#app-nav [data-route=settings]');
  await page.waitForSelector('.settings-image form');
}
const unsaved = (section) => page.locator(`${section} .unsaved-changes`).innerText();

test('unsaved changes come back and can be discarded', async () => {
  const before = await values();
  await page.fill('#setting-model', 'a-draft-model');
  await page.fill('#setting-concurrency', '3');
  assert.match(await unsaved('.settings-general'), /^There are unsaved changes\. ?Discard them$/);
  assert.equal(await unsaved('.settings-image'), '');
  await page.fill('#image-gamma', '999'); // outside the range
  await reopen();
  assert.equal(await page.inputValue('#setting-model'), 'a-draft-model');
  assert.equal(await page.inputValue('#setting-concurrency'), '3');
  assert.equal(await page.inputValue('#image-gamma'), '999');
  assert.match(await unsaved('.settings-image'), /unsaved/);
  assert.deepEqual(await values(), before);

  await page.locator('.settings-image .discard-changes').click();
  assert.equal(await page.inputValue('#image-gamma'), String(before.preprocess.gamma));
  assert.equal(await unsaved('.settings-image'), '');
  await submit('.settings-general', 'were saved');
  assert.equal(await unsaved('.settings-general'), '');
  await reopen();
  assert.equal(await unsaved('.settings-general'), '');
  assert.equal(await unsaved('.settings-image'), '');
  assert.equal(await page.inputValue('#setting-model'), 'a-draft-model');
  assert.equal(await page.inputValue('#setting-concurrency'), '3');
  assert.deepEqual(page.problems, []);
});

test('coming back during a save shows what was saved', async () => {
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  await page.route('**/api/settings', async (route) => {
    if (route.request().method() === 'PUT') await held;
    await route.continue();
  });
  await page.fill('#setting-model', 'slow-model');
  const request = page.waitForRequest((candidate) => candidate.method() === 'PUT');
  await page.click('.settings-general .settings-form button[type=submit]');
  await request;
  await page.evaluate(() => { document.querySelector('.settings-view').dataset.old = ''; });
  await page.click('#app-nav [data-route=search]');
  await page.click('#app-nav [data-route=settings]');
  await page.waitForTimeout(400);
  release();
  await page.waitForSelector('.settings-view:not([data-old]) .settings-image form');
  assert.equal(await page.inputValue('#setting-model'), 'slow-model');
  assert.equal(await unsaved('.settings-general'), '');
  await page.unroute('**/api/settings');
  assert.deepEqual(page.problems, []);
});

test('a stored key that is not used is announced', async () => {
  let answer = { configured: true, source: 'environment', used: false };
  await page.route('**/api/credential', (route) => route.fulfill({ json: answer }));
  const store = async (expected) => {
    await page.getByLabel('Gemini API key', { exact: true }).fill('made-up');
    await page.getByRole('button', { name: 'Store the key' }).click();
    await page.locator('.settings-credential .form-message', { hasText: expected }).waitFor();
  };
  await store(/^The key was stored, but it is not used /);
  answer = { configured: true, source: 'env_file' };
  await store(/^The key was stored\.$/);
  await page.unroute('**/api/credential');
  assert.deepEqual(page.problems, []);
});
