import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;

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
  app = await startApp({ samples: false });
  browser = await openBrowser();
  page = await openView(app.baseUrl + '/#/prompt');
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

async function visitSettingsAndReturn() {
  await page.click('#app-nav a[data-route="settings"]');
  await page.waitForSelector('.settings-view h1');
  await page.click('#app-nav a[data-route="prompt"]');
  await page.waitForSelector('#prompt-text');
}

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

test('an earlier prompt can be shown, loaded and saved', async () => {
  await page.locator('.prompt-history tbody tr').last().getByRole('button').click();
  await page.waitForSelector('.prompt-old-text');
  const { default_text: original } = await app.api('GET', '/prompt');
  assert.equal(await page.inputValue('.prompt-old-text'), original);
  await button('Load this text into the editor').click();
  assert.equal(await text(), original);
  assert.equal(await state(), 'There are unsaved changes.');
  assert.equal((await app.api('GET', '/prompt')).history.length, 2);
  await button('Save').click();
  await page.waitForFunction(() => document.querySelectorAll('.prompt-history tbody tr').length === 3);
  assert.equal((await app.api('GET', '/prompt')).text, original);
  assert.deepEqual(page.problems, []);
});

test('the default prompt is filled in without saving, and typed text is not lost silently', async () => {
  await app.api('PUT', '/prompt', { text: 'Short prompt.' });
  await visitSettingsAndReturn();
  assert.equal(await text(), 'Short prompt.');

  await page.fill('#prompt-text', 'Typed but not saved.');
  page.once('dialog', (dialog) => dialog.dismiss());
  await button('Put back the default prompt').click();
  assert.equal(await text(), 'Typed but not saved.');

  page.once('dialog', (dialog) => dialog.accept());
  await button('Put back the default prompt').click();
  const stored = await app.api('GET', '/prompt');
  assert.equal(await text(), stored.default_text);
  assert.equal(stored.text, 'Short prompt.');
  assert.deepEqual(page.problems, []);
});

test('unsaved text is restored after leaving and can be discarded', async () => {
  await page.fill('#prompt-text', 'Half finished');
  await visitSettingsAndReturn();
  assert.equal(await text(), 'Half finished');
  assert.match(await page.textContent('.prompt-restored'), /were restored/);
  await page.reload();
  await page.waitForSelector('#prompt-text');
  assert.equal(await text(), 'Half finished');

  await button('Discard the unsaved changes').click();
  assert.equal(await text(), 'Short prompt.');
  assert.equal(await page.isVisible('.prompt-restored'), false);
  await visitSettingsAndReturn();
  assert.equal(await text(), 'Short prompt.');
  assert.equal(await page.isVisible('.prompt-restored'), false);
  assert.deepEqual(page.problems, []);
});

test('an empty prompt is refused with the message of the server', async () => {
  await page.fill('#prompt-text', ' ');
  await button('Save').click();
  await page.waitForSelector('.message-error');
  assert.match(await page.textContent('.message-error'), /cannot be empty/);
  assert.equal(await state(), 'There are unsaved changes.');
  assert.ok(page.problems.every((problem) => problem.includes('status of 400')), page.problems.join('\n'));
});
