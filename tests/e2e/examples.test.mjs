import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;
let ids;        // the pages that take part, in library order

// For each page: its style, whether it is an example, and how many letters
// are added to its text. More letters give a higher error rate.
const SETUP = [
  { style: 'pencil', is_example: false, extra: 400 },
  { style: 'fast notes', is_example: true, extra: 20 },
  { style: 'pencil', is_example: true, extra: 200 },
  { style: '', is_example: false, extra: 60 },
  { style: 'typed by me', is_example: false, extra: null },   // no model version left
];

const overview = () => app.api('GET', '/examples/overview');
const percent = (fraction) => (fraction * 100).toFixed(1) + '%';
const button = (name) => page.getByRole('button', { name, exact: true });

const styleTable = () => page.locator('.style-table tbody tr')
  .evaluateAll((rows) => rows.map((item) => [...item.cells].map((cell) => cell.textContent)));

async function open() {
  page = await openPage(browser, app.baseUrl + '/#/examples');
  page.setDefaultTimeout(8000);
  await page.locator('.examples-content, .examples-empty').locator('visible=true').first().waitFor();
}

async function close() {
  assert.deepEqual(page.problems, []);
  await page.context().close();
}

before(async () => {
  app = await startApp();
  browser = await openBrowser();
  await app.seed();
  const { pages } = await app.api('GET', '/pages');
  assert.ok(pages.length > SETUP.length, 'the samples hold enough pages');
  ids = pages.slice(0, SETUP.length).map((item) => item.id);
});

after(async () => {
  await browser?.close();
  await app?.stop();
});

// Gives the pages their styles, ticks and texts.
async function prepare() {
  for (const [index, { style, is_example, extra }] of SETUP.entries()) {
    const id = ids[index];
    const detail = await app.api('GET', '/pages/' + id);
    const version = await app.api('GET', '/versions/' + detail.current_version_id);
    if (extra === null) {
      await app.api('POST', `/pages/${id}/versions`, { text: 'Written by hand' });
      await app.api('DELETE', '/versions/' + version.id);
    } else {
      await app.api('PUT', '/versions/' + version.id, { text: version.text + '\n' + 'x'.repeat(extra) });
    }
    await app.api('PATCH', '/pages/' + id, { style, is_example, status: 'corrected' });
  }
}

test('shows the numbers and the styles, worst first', async () => {
  await prepare();
  await open();
  const data = await overview();
  assert.match(await page.locator('.examples-summary').innerText(),
    /^You have 5 corrected pages, and 2 of them are ticked as examples\. At most 8 examples are sent with one request\.$/);
  assert.equal(await page.locator('.examples-summary a').getAttribute('href'), '#/settings');

  const mean = (style) => percent(data.styles.find((item) => item.style === style).mean_cer);
  const expected = [
    ['pencil', '2', '1', mean('pencil'), '2'],
    ['No style', '1', '0', mean(''), '1'],
    ['fast notes', '1', '1', mean('fast notes'), '1'],
    ['typed by me', '1', '0', 'Not measured', '0'],
  ];
  assert.deepEqual(await styleTable(), expected);

  // The other way round, the style without a measurement is still last.
  await button('Average error rate').click();
  assert.deepEqual((await styleTable()).map((cells) => cells[0]),
    ['fast notes', 'No style', 'pencil', 'typed by me']);
  assert.equal(await page.locator('.style-table th[aria-sort]').getAttribute('aria-sort'), 'ascending');
  await close();
});
