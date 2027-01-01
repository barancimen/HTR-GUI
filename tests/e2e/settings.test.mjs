import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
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
  app = await startApp();
  browser = await openBrowser();
  page = await openView(app.baseUrl + '/#/settings');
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

// The browser reports every refused request in its console.
function assertOnlyRefusals() {
  const others = page.problems.filter((problem) => !/status of 4\d\d/.test(problem));
  assert.deepEqual(others, []);
  page.problems.length = 0;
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

test('an empty input stores null for a nullable setting only', async () => {
  await page.fill('#setting-temperature', '');
  await page.fill('#setting-max_output_tokens', '');
  await submit('.settings-general', 'were saved');
  assert.equal((await values()).temperature, null);
  assert.equal((await values()).max_output_tokens, null);

  await page.fill('#setting-max_retries', '');
  await submit('.settings-general', 'Retries after a failed request.*cannot be empty');
  await page.fill('#setting-max_retries', '4');
  assertOnlyRefusals();
});

test('a refused value shows the message of the server and saves nothing', async () => {
  const before = await values();
  await page.fill('#setting-pdf_dpi', '5');
  await page.fill('#setting-model', 'not-stored');
  await submit('.settings-general', 'must be between 72 and 600');
  await page.fill('#setting-pdf_dpi', '200');
  // Works in a browser but not in Python.
  await page.fill('#setting-uncertain_regex', '(?<=a+)b');
  await submit('.settings-general', 'not a valid regular expression');
  // Works in Python but not in a browser.
  await page.fill('#setting-uncertain_regex', '(?P<word>b)');
  await submit('.settings-general', 'not a valid regular expression in the browser');
  assert.deepEqual(await values(), before);
  assertOnlyRefusals();
});

test('the defaults are filled in and saved only on request', async () => {
  await page.click('.settings-general button:text("Put back the defaults")');
  assert.equal(await page.inputValue('#setting-model'), 'gemini-3.1-flash-lite');
  assert.equal((await values()).model, 'another-model');
  await submit('.settings-general', 'were saved');
  const { values: stored, defaults } = await app.api('GET', '/settings');
  assert.deepEqual(stored, defaults);
  assert.deepEqual(page.problems, []);
});

test('image settings have synchronised controls and are saved', async () => {
  const slider = page.locator('[data-key=gamma] input[type=range]');
  await page.fill('#image-gamma', '1.5');
  assert.equal(await slider.inputValue(), '1.5');
  await slider.focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(await page.inputValue('#image-gamma'), '1.55');
  await page.check('#image-binarize');
  await page.selectOption('#image-rotate', '90');
  await page.fill('#image-flatten_kernel', '60');
  await submit('.settings-image', 'were saved');
  const stored = (await values()).preprocess;
  assert.equal(stored.gamma, 1.55);
  assert.equal(stored.binarize, true);
  assert.equal(stored.rotate, 90);
  // The server only accepts odd sizes, and the form shows what was stored.
  assert.equal(await page.inputValue('#image-flatten_kernel'), String(stored.flatten_kernel));

  await page.fill('#image-gamma', '99');
  await submit('.settings-image', 'between 0.2 and 3');
  await page.click('.settings-image button:text("Put back the defaults")');
  assert.equal(await slider.inputValue(), '1');
  assert.equal((await values()).preprocess.gamma, 1.55);
  await submit('.settings-image', 'were saved');
  const { values: after, defaults } = await app.api('GET', '/settings');
  assert.deepEqual(after.preprocess, defaults.preprocess);
  assert.deepEqual(page.problems, []);
});

test('a new scans folder can be scanned from here', async () => {
  assert.equal(await page.isVisible('.scan-offer'), false);
  await page.fill('#setting-library_dir', app.library);
  await submit('.settings-general', 'were saved');
  assert.match(await page.textContent('.library-folder'), new RegExp(app.library));
  await page.click('.scan-offer button');
  await page.waitForFunction(() =>
    /was scanned/.test(document.querySelector('.scan-offer .form-message').textContent));
  assert.ok((await app.api('GET', '/documents')).length > 0);
  assert.deepEqual(page.problems, []);
});

test('the status stays in test mode with the fake model', async () => {
  await page.fill('#api-key', 'test-key-123');
  await page.click('.settings-credential button');
  await page.waitForFunction(() =>
    /was stored/.test(document.querySelector('.settings-credential .form-message').textContent));
  assert.match(await page.textContent('.credential-status'), /test mode/);
  assert.equal(await page.inputValue('#api-key'), '');
  assert.deepEqual(page.problems, []);
});

test('storing a key configures the credential', async () => {
  const real = await startApp({
    samples: false,
    env: {
      HTR_FAKE_MODEL: '0', GEMINI_API_KEY: '', GOOGLE_API_KEY: '',
      GOOGLE_GENAI_USE_VERTEXAI: '', GOOGLE_GENAI_USE_ENTERPRISE: '',
    },
  });
  try {
    const other = await openView(real.baseUrl + '/#/settings');
    await other.waitForSelector('.credential-status');
    assert.match(await other.textContent('.credential-status'), /No API key is configured/);
    await other.fill('#api-key', 'test-key-123');
    await other.press('#api-key', 'Enter');
    await other.waitForFunction(() =>
      /stored in the \.env file/.test(document.querySelector('.credential-status').textContent));
    assert.match(await readFile(path.join(real.dir, 'env'), 'utf8'), /GEMINI_API_KEY=test-key-123/);
    assert.equal((await other.content()).includes('test-key-123'), false);
    assert.deepEqual(other.problems, []);
  } finally {
    await real.stop();
  }
});
