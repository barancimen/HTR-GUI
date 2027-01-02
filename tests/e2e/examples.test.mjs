import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import path from 'node:path';
import { after, before, test } from 'node:test';
import { promisify } from 'node:util';
import { openBrowser, openPage, root, startApp } from './helpers.mjs';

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
  await prepare();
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

const LONG_PDF = `
import sys, pymupdf
pdf = pymupdf.open()
for number in range(1, 131):
    pdf.new_page(width=300, height=400).insert_text((30, 50), f"Page {number}")
pdf.save(sys.argv[1])
`;

// Adds a document with 130 corrected pages, for the tests that need a long list.
async function addLongNotebook() {
  if ((await app.api('GET', '/documents')).some((item) => item.name === 'long-notebook.pdf')) return;
  await promisify(execFile)(path.join(root, '.venv/bin/python'),
    ['-c', LONG_PDF, path.join(app.library, 'long-notebook.pdf')]);
  const documents = await app.seed();
  const long = documents.find((item) => item.name === 'long-notebook.pdf');
  const { pages } = await app.api('GET', `/pages?document_id=${long.id}&limit=200`);
  assert.equal(pages.length, 130);
  await app.api('POST', '/pages/bulk', { page_ids: pages.map((item) => item.id), status: 'corrected' });
}

test('lists a hundred pages at a time, and the examples first when there are many', async () => {
  await addLongNotebook();
  await open();
  const rows = page.locator('.example-pages tbody tr');
  const shown = () => page.locator('.examples-shown').innerText();
  const [, show, sort] = await page.locator('.examples-filters select').all();
  assert.equal(await show.inputValue(), 'only');
  assert.equal(await shown(), '2 of 135 pages shown.');
  assert.equal(await rows.count(), 2);
  assert.ok(await page.locator('.examples-more').isHidden());

  await show.selectOption('all');
  assert.equal(await shown(), '135 of 135 pages match, and the first 100 are listed.');
  assert.equal(await rows.count(), 100);
  assert.ok(await page.locator('.show-more').isHidden(), 'fewer than a hundred are left');
  await button('Select all shown').click();
  assert.equal(await page.locator('.examples-selected').innerText(), '100 pages selected.');

  await button('Show all 135').click();
  assert.equal(await shown(), '135 of 135 pages shown.');
  assert.equal(await rows.count(), 135);
  assert.ok(await page.locator('.examples-more').isHidden());

  // Another order starts with a short list again, and the selection stays.
  await sort.selectOption('error');
  assert.equal(await rows.count(), 100);
  assert.match(await page.locator('.examples-selected').innerText(),
    /^100 pages selected\.( \d+ of them are not in the list below\.)?$/);
  await close();
});

test('selects every matching page, and keeps the selection and the length of the list while a page is open', async () => {
  await addLongNotebook();
  await open();
  const rows = page.locator('.example-pages tbody tr');
  const selected = () => page.locator('.examples-selected').innerText();
  const show = page.locator('.examples-filters select').nth(1);
  await show.selectOption('all');
  await button('Select all 135 matching').click();
  assert.equal(await selected(), '135 pages selected. 35 of them are not in the list below.');
  await button('Show all 135').click();
  assert.ok(await page.locator('.select-matching').isHidden());
  await rows.first().locator('.page-link').click();
  await page.locator('.page-view').waitFor();
  await page.goBack();
  await rows.first().waitFor();
  assert.equal(await rows.count(), 135);
  assert.equal(await selected(), '135 pages selected.');

  // Many pages are only sent again after a question that says the price.
  const asked = [];
  page.on('dialog', (dialog) => { asked.push(dialog.message()); dialog.dismiss(); });
  await button('Send again to measure the error rate').click();
  await page.locator('.examples-actions .batch-choice input').check();
  await button('Send again to measure the error rate').click();
  assert.deepEqual(asked, [
    'This sends 135 pages to the model, now and at the normal price. Do you want to start?',
    'This sends 135 pages to the model, as a batch at half price. Do you want to start?',
  ]);
  assert.equal((await app.api('GET', '/jobs')).active, false);

  await button('Select none').click();
  await rows.first().locator('.select-page').check();
  const sent = page.waitForRequest('**/api/transcribe');
  await button('Send again to measure the error rate').click();
  assert.deepEqual((await sent).postDataJSON(), { page_ids: [(await overview()).pages[0].id], batch: true });
  await app.waitForQueue();
  await close();
});

test('loads the pages again only when the queue has changed, and leaves unchanged parts alone', async () => {
  await addLongNotebook();
  const jobs = await app.api('GET', '/jobs');
  const first = (await overview()).pages[0].id;
  let changed = { batch: 1 };
  page = await openPage(browser);
  await page.route('**/api/jobs', (route) => route.fulfill({
    json: { ...jobs, active: true, counts: { ...jobs.counts, ...changed } },
  }));
  let state = { job_status: 'queued', job_batch: true };
  let loads = 0;
  await page.route('**/api/examples/overview', async (route) => {
    loads += 1;
    const answer = await (await route.fetch()).json();
    Object.assign(answer.pages.find((item) => item.id === first), state);
    await route.fulfill({ json: answer });
  });
  const polled = async (times) => {
    for (let i = 0; i < times; i += 1) await page.waitForResponse((response) => response.url().endsWith('/api/jobs'));
  };
  await page.goto(app.baseUrl + '/#/examples');
  const show = page.locator('.examples-filters select').nth(1);
  await show.selectOption('all');
  const job = page.locator(`.example-pages tr[data-page-id="${first}"] .page-job`);
  assert.equal(await job.innerText(), 'Waiting for a batch');
  await page.evaluate(() => {
    window.parts = ['.choose-style', '.examples-filters option', '#examples-styles option', '.examples-summary a']
      .map((selector) => document.querySelector(selector));
  });
  await polled(4); // the menu asks as well
  assert.equal(loads, 1);

  state = { job_status: 'running', job_batch: true };
  changed = { batch: 2 };
  await job.filter({ hasText: 'In a batch' }).waitFor();
  assert.equal(loads, 2);
  assert.ok(await page.evaluate(() => window.parts.every((node) => node.isConnected)));
  await close();
});
