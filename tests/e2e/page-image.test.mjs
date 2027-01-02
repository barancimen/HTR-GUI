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

  // The scan and the text get most of the height of the window.
  const height = (selector) => page.locator(selector).evaluate((node) => node.clientHeight);
  const [scan, editor] = [await height('.image-scroll'), await height('.editor-host')];
  assert.ok(scan >= 760 && editor >= 720, `the scan gets ${scan} and the text ${editor} of 900`);
});

test('shows the whole page and keeps doing so', async () => {
  const fits = () => page.waitForFunction(() => {
    const scroll = document.querySelector('.image-scroll');
    const image = scroll?.querySelector('img');
    return image?.complete && image.naturalWidth > 0 && scroll.scrollHeight <= scroll.clientHeight
      && scroll.clientHeight - image.clientHeight < 3 && image.clientWidth < scroll.clientWidth;
  });
  await open(pages[0].id);
  assert.ok(await page.locator('.image-scroll').evaluate((node) => node.scrollHeight > node.clientHeight));
  await page.click('.zoom-page');
  await fits();
  await page.setViewportSize({ width: 1400, height: 600 });
  await fits();
  await page.click('.next-page');
  await page.waitForFunction((hash) => location.hash === hash, `#/page/${pages[1].id}`);
  await fits();
  await page.click('.zoom-fit');
  assert.equal(await page.textContent('.zoom-level'), '100%');
  assert.equal(await page.getAttribute('.zoom-page', 'aria-pressed'), 'false');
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
  await page.getByLabel('Original', { exact: true }).check();
  assert.ok(!await page.isVisible('.image-settings'));
  await page.click('.image-settings-button');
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

test('does not turn other pages when the settings of a turned page are saved for all', async () => {
  const [{ id }, { id: other }] = [pages[3], pages[4]];
  await app.api('PATCH', `/pages/${id}`, { preprocess: { rotate: 90, sharpen: 0.4 } });
  await open(id);
  await page.click('.image-settings-button');
  await changeSetting('gamma', 1.6);
  await page.click('.save-document-settings');
  await done('whole document');
  let stored = await preprocess(id);
  assert.deepEqual(stored.page, { rotate: 90 });
  assert.equal(stored.document.gamma, 1.6);
  assert.equal(stored.document.sharpen, 0.4);
  assert.equal((await preprocess(other)).effective.rotate, 0);

  await changeSetting('gamma', 1.7);
  await page.click('.save-default-settings');
  await done('saved as the default');
  stored = await preprocess(id);
  assert.deepEqual([stored.global.gamma, stored.global.rotate, stored.page.rotate], [1.7, 0, 90]);

  // A rotation chosen in the form is meant for all pages.
  const before = await source();
  await page.selectOption('#image-setting-rotate', '180');
  await page.waitForFunction((old) => (
    document.querySelector('.image-scroll img').getAttribute('src') !== old), before);
  await page.waitForFunction(() => !document.querySelector('.message-info'));
  await page.click('.save-document-settings');
  await done('whole document');
  assert.equal((await preprocess(id)).page, null);
  assert.equal((await preprocess(other)).effective.rotate, 180);
  await app.api('PATCH', `/documents/${documentId}`, { preprocess: null });
});

test('moves between pages and documents with links, buttons, keys and typed numbers', async () => {
  const at = (id) => page.waitForFunction((hash) => (
    location.hash === hash && document.querySelector('.cm-focused')), `#/page/${id}`);
  const position = async () => await page.inputValue('.page-number') + await page.textContent('.page-count');
  const status = async (id) => (await app.api('GET', `/pages/${id}`)).status;
  await open(pages[0].id);
  assert.equal(await position(), '1 of 5');
  assert.equal(await page.getAttribute('.document-link', 'href'), `#/doc/${documentId}`);
  assert.equal(await page.locator('.previous-page').count(), 0);
  await page.keyboard.press('Alt+PageUp');
  await done('first page');
  await page.keyboard.press('Alt+PageDown');
  await at(pages[1].id);
  assert.equal(await position(), '2 of 5');
  await page.keyboard.press('Alt+PageUp');
  await at(pages[0].id);
  await page.click('.next-page');
  await at(pages[1].id);

  // A typed number opens that page, and a number that is too large the last page.
  await page.keyboard.press('Alt+g');
  await page.keyboard.type('4');
  await page.keyboard.press('Enter');
  await at(pages[3].id);
  assert.equal(await position(), '4 of 5');
  await page.fill('.page-number', '99');
  await page.keyboard.press('Enter');
  await at(pages[4].id);

  // After the last page comes the first page of the next document. The list
  // of documents goes back to the page that was open last.
  const documents = await app.api('GET', '/documents');
  const other = documents[documents.findIndex(({ id }) => id === documentId) + 1];
  const { pages: otherPages } = await app.api('GET', `/documents/${other.id}`);
  await page.click('.next-page');
  await at(otherPages[0].id);
  assert.equal(await page.inputValue('.document-select'), String(other.id));
  await page.click('.previous-page');
  await at(pages[4].id);
  await page.selectOption('.document-select', String(other.id));
  await at(otherPages[0].id);
  await page.selectOption('.document-select', String(documentId));
  await at(pages[4].id);

  await app.api('PATCH', `/pages/${pages[2].id}`, { status: 'corrected' });
  await open(pages[1].id);
  assert.match(await page.title(), /^Page 2 of loose-pages - /);
  await page.waitForTimeout(700); // the key does nothing on a page that has just opened
  await page.keyboard.type('Checked. ');
  await page.keyboard.press('Control+Enter');
  await at(pages[3].id);
  await page.keyboard.press('Control+Enter'); // pressed twice by accident
  await page.waitForTimeout(300);
  assert.equal(await page.inputValue('.page-number'), '4');
  assert.equal(await status(pages[3].id), 'transcribed');
  assert.equal(await status(pages[1].id), 'corrected');
  const { current_version_id: version } = await app.api('GET', `/pages/${pages[1].id}`);
  assert.match((await app.api('GET', `/versions/${version}`)).text, /^Checked\. # /);
  await page.click('.next-uncertain');
  await at(pages[4].id);
  await page.keyboard.press('Alt+Shift+PageDown');
  await at(otherPages[0].id);
  await page.click('.corrected-next');
  await at(otherPages[1].id);
  assert.equal(await status(otherPages[0].id), 'corrected');

  const all = (await app.api('GET', '/pages')).pages.map(({ id }) => id);
  await app.api('POST', '/pages/bulk', { page_ids: all, status: 'corrected' });
  await page.click('.next-review');
  await done('no other page to review');
});
