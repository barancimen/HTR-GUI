import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;
let total;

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
  const documents = await app.seed({ transcribe: false });
  total = documents.reduce((sum, document) => sum + document.page_count, 0);
  await app.api('PUT', '/settings', { concurrency: 1 });
  browser = await openBrowser();
  page = await openView(app.baseUrl + '/#/jobs');
  await page.waitForSelector('.jobs-counts');
});
after(async () => {
  await browser?.close();
  await app?.stop();
});

const waitForCount = (key, count) => page.waitForFunction(([name, expected]) =>
  document.querySelector(`[data-count=${name}]`).textContent === String(expected), [key, count]);

async function press(name, message) {
  await page.getByRole('button', { name, exact: true }).click();
  await page.locator('.message', { hasText: message }).first().waitFor();
}

test('an empty queue says so', async () => {
  assert.equal(await page.isVisible('.jobs-errors'), false);
  await press('Cancel the waiting pages', 'No page was waiting.');
  await press('Try the failed pages again', 'There was no failed page to try again.');
  await press('Clear the finished entries', 'There was nothing to clear.');
  assert.deepEqual(page.problems, []);
});

test('failed pages are listed with links and can be tried again', async () => {
  const { default_text: original } = await app.api('GET', '/prompt');
  await app.api('PUT', '/prompt', { text: 'FAKE_ERROR' });
  await app.api('POST', '/transcribe', { all_new: true });
  await page.locator('.jobs-running a').first().waitFor();
  assert.match(await page.locator('.jobs-running a').first().getAttribute('href'), /^#\/page\/\d+$/);
  await app.waitForQueue();
  await waitForCount('error', total);
  assert.equal(await page.locator('.jobs-errors tbody tr').count(), total);
  const { errors } = await app.api('GET', '/jobs');
  const row = page.locator('.jobs-errors tbody tr').first();
  assert.equal(await row.locator('a').first().getAttribute('href'), '#/page/' + errors[0].page_id);
  const rowText = await row.textContent();
  assert.ok(rowText.includes(errors[0].document_name));
  assert.match(rowText, /made-up error/);

  // A refresh without news must leave the page alone.
  await page.evaluate(() => {
    window.changes = 0;
    new MutationObserver((records) => { window.changes += records.length; })
      .observe(document.querySelector('.jobs-view'), { childList: true, subtree: true, characterData: true });
  });
  await page.waitForResponse((response) => response.url().endsWith('/api/jobs'));
  await page.waitForTimeout(4500);
  assert.equal(await page.evaluate(() => window.changes), 0);

  await app.api('PUT', '/prompt', { text: original });
  await press('Try the failed pages again', `${total} failed pages were put back in the queue.`);
  await app.waitForQueue();
  await waitForCount('done', total);
  assert.equal(await page.isVisible('.jobs-errors'), false);
  assert.deepEqual(page.problems, []);
});

test('waiting pages can be cancelled and the list cleared', async () => {
  const { pages } = await app.api('GET', '/pages');
  await app.api('POST', '/transcribe', { page_ids: pages.map((entry) => entry.id) });
  await press('Cancel the waiting pages', /waiting pages? (was|were) cancelled/);
  const jobs = await app.waitForQueue();
  assert.ok(jobs.counts.cancelled > 0);
  await waitForCount('cancelled', jobs.counts.cancelled);
  const entries = jobs.counts.done + jobs.counts.cancelled;
  await press('Clear the finished entries', `${entries} entries were removed from the list.`);
  await waitForCount('done', 0);
  await waitForCount('cancelled', 0);
  assert.deepEqual(page.problems, []);
});

test('the refresh stops when the view is left', async () => {
  await page.click('#app-nav a[data-route="settings"]');
  await page.waitForSelector('.settings-view h1');
  let requests = 0;
  page.on('request', (request) => { if (request.url().endsWith('/api/jobs')) requests += 1; });
  await page.waitForTimeout(6500);
  // Only the menu still asks, every three seconds.
  assert.ok(requests <= 3, `${requests} requests`);
  assert.deepEqual(page.problems, []);
});
