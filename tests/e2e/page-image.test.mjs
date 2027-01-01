// The image side of the page view, its settings, and moving between pages.

import assert from 'node:assert/strict';
import { after, afterEach, before, beforeEach, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;
let pages;
let documentId;

before(async () => {
  app = await startApp();
  const documents = await app.seed();
  documentId = documents.find((document) => document.name === 'loose-pages').id;
  ({ pages } = await app.api('GET', `/documents/${documentId}`));
  browser = await openBrowser();
});
after(async () => {
  await browser?.close();
  await app?.stop();
});
beforeEach(async () => { page = await openPage(browser); });
afterEach(async () => {
  const { problems } = page;
  await page.context().close();
  assert.deepEqual(problems, []);
});

const preprocess = async (id) => (await app.api('GET', `/pages/${id}`)).preprocess;
const source = () => page.getAttribute('.image-scroll img', 'src');
const address = async () => new URL(await source(), app.baseUrl).searchParams;
const loaded = () => page.waitForFunction(() => {
  const image = document.querySelector('.image-scroll img');
  return image.complete && image.naturalWidth > 0;
});

async function open(id) {
  await page.goto(`${app.baseUrl}/#/page/${id}`);
  await page.waitForSelector('.cm-focused');
  await loaded();
}

async function changeSetting(key, value) {
  const before = await source();
  await page.fill(`#image-setting-${key}`, String(value));
  await page.waitForFunction((old) => (
    document.querySelector('.image-scroll img').getAttribute('src') !== old), before);
}

const done = (text) => page.locator('.message-info', { hasText: text }).waitFor();

test('fills the window with two panels that scroll on their own', async () => {
  await open(pages[0].id);
  for (let i = 0; i < 3; i += 1) await page.click('.zoom-in');
  const text = 'line\n'.repeat(200);
  await page.click('.cm-content');
  await page.keyboard.insertText(text);
  await page.waitForTimeout(300); // the editor is still following the cursor
  await page.evaluate(() => { document.querySelector('.cm-scroller').scrollTop = 300; });
  await page.waitForTimeout(300);
  const layout = await page.evaluate(() => {
    const image = document.querySelector('.image-scroll');
    image.scrollTop = 120;
    return {
      bottoms: [...document.querySelector('.page-panels').children]
        .map((node) => node.getBoundingClientRect().bottom),
      imageTop: image.scrollTop,
      textMoved: document.querySelector('.cm-scroller').scrollTop > 0,
      overflow: document.documentElement.scrollHeight - innerHeight,
    };
  });
  const { bottoms: [left, right], ...scrolling } = layout;
  assert.equal(left, right);
  assert.ok(left > 800 && left <= 900, `the panels end at ${left} of 900`);
  assert.deepEqual(scrolling, { imageTop: 120, textMoved: true, overflow: 0 });
});

test('rotates and keeps other settings of the page', async () => {
  const { id } = pages[1];
  await app.api('PATCH', `/pages/${id}`, { preprocess: { gamma: 1.5 } });
  await open(id);
  const before = await source();
  await page.click('.rotate-right');
  await page.waitForFunction((old) => (
    document.querySelector('.image-scroll img').getAttribute('src') !== old), before);
  await loaded();
  assert.deepEqual((await preprocess(id)).page, { gamma: 1.5, rotate: 90 });
  await page.locator('.rotate-left:enabled').click();
  await page.locator('.rotate-left:enabled').click();
  await page.locator('.rotate-left:enabled').waitFor();
  assert.equal((await preprocess(id)).effective.rotate, 270);
});

test('previews, undoes and saves image settings', async () => {
  const { id } = pages[2];
  await open(id);
  await page.getByLabel('Original image').check();
  await page.click('.image-settings summary');
  assert.match(await page.textContent('.image-settings-origin'), /come from the defaults/);
  assert.ok(await page.isDisabled('.undo-settings'));

  await changeSetting('gamma', 1.4);
  let query = await address();
  assert.equal(query.get('variant'), 'processed');
  assert.deepEqual(JSON.parse(query.get('params')), { gamma: 1.4 });
  assert.equal(await page.locator('.image-setting', { hasText: 'Gamma' }).locator('[type=range]').inputValue(), '1.4');
  assert.match(await page.textContent('.image-settings-unsaved'), /not saved/);
  await page.click('.undo-settings');
  assert.equal((await address()).get('params'), null);
  assert.equal(await page.inputValue('#image-setting-gamma'), '1');
  assert.equal(await page.textContent('.image-settings-unsaved'), '');

  // Everything together ends up on the document, then on the page.
  await changeSetting('gamma', 1.3);
  await page.click('.save-document-settings');
  await done('whole document');
  let stored = await preprocess(id);
  assert.deepEqual([stored.document, stored.page], [{ gamma: 1.3 }, null]);
  assert.match(await page.textContent('.image-settings-origin'), /document's settings for "Gamma/);

  await page.uncheck('#image-setting-clahe');
  await changeSetting('sharpen', 0.5);
  await page.click('.save-page-settings');
  await done('saved for this page');
  stored = await preprocess(id);
  assert.deepEqual([stored.document, stored.page], [{ gamma: 1.3 }, { clahe: false, sharpen: 0.5 }]);
  assert.match(await page.textContent('.image-settings-origin'), /its own settings/);
  assert.equal((await address()).get('params'), null);

  await page.click('.remove-page-settings');
  await done('no longer has its own');
  assert.equal((await preprocess(id)).page, null);
  assert.ok(await page.isChecked('#image-setting-clahe'));
  assert.ok(await page.isDisabled('.remove-page-settings'));

  await changeSetting('denoise', 3);
  await page.click('.save-default-settings');
  await done('saved as the default');
  stored = await preprocess(id);
  assert.deepEqual([stored.global.denoise, stored.global.gamma], [3, 1.3]);
  assert.deepEqual(stored.document, { gamma: 1.3 });
});

test('moves between pages with links, buttons and keys', async () => {
  const at = (id) => page.waitForFunction((hash) => (
    location.hash === hash && document.querySelector('.cm-focused')), `#/page/${id}`);
  await open(pages[0].id);
  assert.equal(await page.textContent('.page-position'), 'Page 1 of 5');
  assert.equal(await page.getAttribute('.document-link', 'href'), `#/doc/${documentId}`);
  assert.equal(await page.locator('.previous-page').count(), 0);
  await page.keyboard.press('Alt+PageUp');
  await done('first page');
  await page.keyboard.press('Alt+PageDown');
  await at(pages[1].id);
  await page.locator('.page-position', { hasText: 'Page 2 of 5' }).waitFor();
  await page.keyboard.press('Alt+PageUp');
  await page.locator('.page-position', { hasText: 'Page 1 of 5' }).waitFor();
  await page.click('.next-page');
  await page.locator('.page-position', { hasText: 'Page 2 of 5' }).waitFor();

  await app.api('PATCH', `/pages/${pages[2].id}`, { status: 'corrected' });
  await page.click('.next-review');
  await at(pages[3].id);
  await page.locator('.page-position', { hasText: 'Page 4 of 5' }).waitFor();
  await page.click('.next-uncertain');
  await at(pages[4].id);
  await page.locator('.page-position', { hasText: 'Page 5 of 5' }).waitFor();

  const all = (await app.api('GET', '/pages')).pages.map(({ id }) => id);
  await app.api('POST', '/pages/bulk', { page_ids: all, status: 'corrected' });
  await page.click('.next-review');
  await done('no other page to review');
});
