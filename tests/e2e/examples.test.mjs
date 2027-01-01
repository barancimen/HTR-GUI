import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;
let ids;        // the pages that take part, in library order
let plainId;    // a page that is never corrected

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
const row = (id) => page.locator(`.example-pages tbody tr[data-page-id="${id}"]`);
const button = (name) => page.getByRole('button', { name, exact: true });
const choice = (name) => page.getByRole('combobox', { name, exact: true });
const styleButton = (name) => page.locator('.style-table').getByRole('button', { name, exact: true });

const shownIds = () => page.locator('.example-pages tbody tr')
  .evaluateAll((rows) => rows.map((item) => Number(item.dataset.pageId)));
const styleTable = () => page.locator('.style-table tbody tr')
  .evaluateAll((rows) => rows.map((item) => [...item.cells].map((cell) => cell.textContent)));

async function until(check, message, timeout = 15000) {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    try {
      if (await check()) return;
    } catch (error) { last = error; }
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw new Error(`Timed out: ${message} ${last || ''}`);
}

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
  plainId = pages.at(-1).id;
});

after(async () => {
  await browser?.close();
  await app?.stop();
});

// Gives the pages the same styles and ticks before every test. The texts
// are prepared once, after the test of the empty view.
let prepared = false;
async function prepare() {
  for (const [index, { style, is_example, extra }] of SETUP.entries()) {
    const id = ids[index];
    if (!prepared) {
      const detail = await app.api('GET', '/pages/' + id);
      const version = await app.api('GET', '/versions/' + detail.current_version_id);
      if (extra === null) {
        await app.api('POST', `/pages/${id}/versions`, { text: 'Written by hand' });
        await app.api('DELETE', '/versions/' + version.id);
      } else {
        await app.api('PUT', '/versions/' + version.id, { text: version.text + '\n' + 'x'.repeat(extra) });
      }
    }
    await app.api('PATCH', '/pages/' + id, { style, is_example, status: 'corrected' });
  }
  prepared = true;
}

test('explains how to get corrected pages when there are none', async () => {
  await open();
  const text = await page.locator('.examples-empty').innerText();
  assert.match(text, /no corrected pages yet/);
  assert.match(text, /tick "Corrected"/);
  assert.equal(await page.locator('.examples-empty a').getAttribute('href'), '#/');
  assert.equal(await page.locator('.examples-content').isVisible(), false);
  await close();
});

test('with corrected pages', async (t) => {
  const check = (name, run) => t.test(name, async () => {
    await prepare();
    await open();
    await run();
    await close();
  });

  await check('shows the numbers and the styles, worst first', async () => {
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
  });

  await check('shows each corrected page', async () => {
    const data = await overview();
    assert.deepEqual(await shownIds(), ids);
    const first = row(ids[0]);
    const info = data.pages[0];
    assert.equal(await first.locator('.page-link').innerText(), `${info.document_name}, page ${info.page_number}`);
    assert.deepEqual(await first.locator('a').evaluateAll((links) => links.map((link) => link.getAttribute('href'))),
      ['#/page/' + ids[0], '#/page/' + ids[0]]);
    const image = first.locator('img');
    assert.equal(await image.getAttribute('loading'), 'lazy');
    assert.equal(await image.getAttribute('width'), '120');
    await until(() => image.evaluate((node) => node.naturalWidth > 0 && !node.hasAttribute('height')), 'thumbnail');
    assert.equal(await first.locator('.page-error-rate').innerText(),
      `${percent(info.model_cer)}, version 1, sent without examples`);
    assert.equal(await row(ids[4]).locator('.page-error-rate').innerText(), 'Not measured');
    assert.ok((await page.locator('#examples-styles option').evaluateAll((items) => items.map((item) => item.value)))
      .includes('fast notes'));
  });

  await check('filters by style', async () => {
    await styleButton('pencil').click();
    assert.deepEqual(await shownIds(), [ids[0], ids[2]]);
    assert.equal(await choice('Style').inputValue(), '=pencil');
    assert.equal(await styleButton('pencil').getAttribute('aria-pressed'), 'true');
    assert.equal(await styleButton('pencil').evaluate((node) => node === document.activeElement), true);
    await styleButton('pencil').click();
    assert.deepEqual(await shownIds(), ids);

    const select = choice('Style');
    await select.selectOption({ label: 'No style (1)' });
    assert.deepEqual(await shownIds(), [ids[3]]);
    await select.selectOption({ label: 'fast notes (1)' });
    assert.deepEqual(await shownIds(), [ids[1]]);
    assert.equal(await page.locator('.examples-shown').innerText(), '1 of 5 pages shown.');
    await select.selectOption('all');
    assert.deepEqual(await shownIds(), ids);
  });

  await check('filters by example and sorts', async () => {
    const show = choice('Show');
    await show.selectOption({ label: 'Only examples' });
    assert.deepEqual(await shownIds(), [ids[1], ids[2]]);
    await show.selectOption({ label: 'Only pages that are not examples' });
    assert.deepEqual(await shownIds(), [ids[0], ids[3], ids[4]]);
    await styleButton('fast notes').click();
    assert.deepEqual(await shownIds(), []);
    assert.match(await page.locator('.examples-shown').innerText(), /No corrected page matches/);
    await styleButton('fast notes').click();
    await show.selectOption('all');

    const sort = choice('Sort by');
    await sort.selectOption({ label: 'Error rate, worst first' });
    const data = await overview();
    const worstFirst = [...data.pages].sort((a, b) => (b.model_cer ?? -1) - (a.model_cer ?? -1)).map((item) => item.id);
    assert.equal(worstFirst[4], ids[4]);
    assert.deepEqual(await shownIds(), worstFirst);
    await sort.selectOption({ label: 'Style' });
    assert.deepEqual(await shownIds(), [ids[1], ids[0], ids[2], ids[4], ids[3]]);

    // The choices are still there after looking at another view.
    await page.goto(app.baseUrl + '/#/examples?');
    await until(async () => (await shownIds())[0] === ids[1], 'the order is kept');
    await choice('Sort by').selectOption('library');
    assert.deepEqual(await shownIds(), ids);
  });

  await check('ticks and unticks one example', async () => {
    const node = await row(ids[0]).elementHandle();
    const box = row(ids[0]).getByLabel('Use as an example');
    await box.check();
    await until(async () => (await app.api('GET', '/pages/' + ids[0])).is_example, 'saved');
    await until(async () => /3 of them are ticked/.test(await page.locator('.examples-summary').innerText()), 'counted');
    assert.equal((await styleTable())[0][2], '2');
    await box.uncheck();
    await until(async () => !(await app.api('GET', '/pages/' + ids[0])).is_example, 'saved');
    await until(async () => (await styleTable())[0][2] === '1', 'counted');
    assert.equal(await node.evaluate((element) => element.isConnected), true, 'the row was not built again');

    // Quick changes end with the last one.
    await box.click();
    await box.click();
    await box.click();
    await until(async () => (await styleTable())[0][2] === '2', 'counted');
    await page.waitForTimeout(500);
    assert.equal((await app.api('GET', '/pages/' + ids[0])).is_example, true);
    assert.equal(await box.isChecked(), true);
  });

  await check('puts a tick back when it could not be saved', async () => {
    await page.route('**/api/pages/' + ids[0], (route) => route.fulfill({
      status: 400, contentType: 'application/json', body: '{"detail": "This did not work."}',
    }));
    const box = row(ids[0]).getByLabel('Use as an example');
    await box.click();
    await page.locator('.message-error', { hasText: 'This did not work.' }).waitFor();
    await until(async () => !(await box.isChecked()), 'put back');
    page.problems = page.problems.filter((text) => !/status of 400/.test(text));
  });

  await check('changes a style in the list', async () => {
    await styleButton('fast notes').click();
    const input = row(ids[1]).locator('.page-style');
    assert.equal(await input.inputValue(), 'fast notes');
    await input.fill('  very fast notes ');
    await input.press('Tab');
    await until(async () => (await app.api('GET', '/pages/' + ids[1])).style === 'very fast notes', 'saved');
    await until(async () => (await styleTable()).some((cells) => cells[0] === 'very fast notes'), 'in the table');
    await until(async () => await input.inputValue() === 'very fast notes', 'trimmed');
    await until(() => page.locator('#examples-styles option[value="very fast notes"]').count(), 'suggested');

    // The row stays until the filter changes, and the filter is not lost.
    assert.deepEqual(await shownIds(), [ids[1]]);
    assert.equal(await choice('Style').inputValue(), '=fast notes');

    // A style that is still being typed is saved when the view is left.
    await input.fill('left early');
    await page.evaluate(() => { location.hash = '#/settings'; });
    await until(async () => (await app.api('GET', '/pages/' + ids[1])).style === 'left early', 'saved on leaving');
  });

  await check('selects pages and changes them together', async () => {
    const count = page.locator('.examples-selected');
    assert.equal(await button('Use as examples').isDisabled(), true);
    await styleButton('pencil').click();
    await button('Select all shown').click();
    assert.equal(await count.innerText(), '2 pages selected.');
    await styleButton('No style').click();
    assert.equal(await count.innerText(), '2 pages selected. 2 of them are not shown because of the filters.');
    await row(ids[3]).locator('.select-page').check();
    await styleButton('No style').click();
    assert.equal(await count.innerText(), '3 pages selected.');

    const examples = async () => (await overview()).pages.filter((item) => item.is_example).map((item) => item.id);
    await button('Use as examples').click();
    await page.getByText('3 pages will be used as examples.').waitFor();
    assert.deepEqual(await examples(), [ids[0], ids[1], ids[2], ids[3]]);
    await until(() => row(ids[3]).getByLabel('Use as an example').isChecked(), 'the row is updated');

    await until(() => button('Stop using as examples').isEnabled(), 'enabled again');
    await button('Stop using as examples').click();
    await page.getByText('3 pages will not be used as examples.').waitFor();
    assert.deepEqual(await examples(), [ids[1]]);

    await until(() => button('Set the style').isEnabled(), 'enabled again');
    await page.getByLabel('Style for the selected pages').fill('thick pen');
    await button('Set the style').click();
    await page.getByText('The style of 3 pages is now "thick pen".').waitFor();
    assert.deepEqual((await overview()).pages.map((item) => item.style),
      ['thick pen', 'fast notes', 'thick pen', 'thick pen', 'typed by me']);
    await until(async () => await row(ids[3]).locator('.page-style').inputValue() === 'thick pen', 'the row is updated');
    assert.equal(await count.innerText(), '3 pages selected.', 'the selection is kept');

    await button('Select none').click();
    assert.equal(await row(ids[0]).locator('.select-page').isChecked(), false);
    assert.equal(await count.innerText(), 'No pages are selected.');
  });

  await check('sends a page again and shows the new error rate', async () => {
    const before = await app.api('GET', '/pages/' + ids[0]);
    const line = row(ids[0]).locator('.page-error-rate');
    assert.match(await line.innerText(), /version 1, sent without examples/);
    await choice('Sort by').selectOption('error');
    await row(ids[0]).locator('.select-page').check();
    await button('Send again to measure the error rate').click();
    await page.getByText('1 page will be transcribed again.').waitFor();
    await until(async () => /version 2, sent with 2 examples/.test(await line.innerText()), 'new error rate');

    const info = (await overview()).pages.find((item) => item.id === ids[0]);
    assert.equal(await line.innerText(), `${percent(info.model_cer)}, version 2, sent with 2 examples`);
    await until(async () => await row(ids[0]).locator('.page-job').innerText() === '', 'the queue state is gone');
    assert.equal(await row(ids[0]).locator('.select-page').isChecked(), true);
    assert.equal(await choice('Sort by').inputValue(), 'error');
    const now = await app.api('GET', '/pages/' + ids[0]);
    assert.equal(now.status, 'corrected');
    assert.equal(now.current_version_id, before.current_version_id);
  });

  await check('reloads the overview only while the queue is active', async () => {
    let active = true;
    let loads = 0;
    await page.route('**/api/jobs', async (route) => {
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...(await response.json()), active } });
    });
    await page.route('**/api/examples/overview', async (route) => {
      loads += 1;
      const response = await route.fetch();
      const data = await response.json();
      data.pages[0].job_status = active ? 'queued' : null;
      await route.fulfill({ response, json: data });
    });
    const job = row(ids[0]).locator('.page-job');
    await until(async () => await job.innerText() === 'Waiting to be transcribed', 'queue state');
    active = false;
    await until(async () => await job.innerText() === '', 'one last load');
    const finished = loads;
    await page.waitForTimeout(3500);
    assert.equal(loads, finished);

    active = true;
    await until(() => loads > finished, 'active again');
    await page.evaluate(() => { location.hash = '#/nothing'; });
    await page.waitForTimeout(500);
    const atLeave = loads;
    await page.waitForTimeout(3500);
    assert.equal(loads, atLeave, 'stopped after leaving');
  });

  assert.ok(!(await overview()).pages.some((item) => item.id === plainId));
});
