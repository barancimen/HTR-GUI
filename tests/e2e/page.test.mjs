// The text side of the page view: editing, saving, versions and marks.

import assert from 'node:assert/strict';
import { cp, readdir } from 'node:fs/promises';
import path from 'node:path';
import { after, afterEach, before, beforeEach, test } from 'node:test';
import { openBrowser, openPage, startApp } from './helpers.mjs';

let app;
let browser;
let page;
let pageIds;

before(async () => {
  app = await startApp();
  // More copies of the scans, so that no test gets a page that another one changed.
  const names = await readdir(app.library);
  for (const copy of ['again', 'once-more']) {
    for (const name of names) {
      await cp(path.join(app.library, name), path.join(app.library, copy, name), { recursive: true });
    }
  }
  const documents = await app.seed();
  const details = await Promise.all(documents.map(({ id }) => app.api('GET', `/documents/${id}`)));
  // Some tests go to the previous page, and the very first page has none.
  pageIds = details.flatMap((document) => document.pages.map(({ id }) => id)).slice(1);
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

// Gives each test another page.
function takePage() {
  assert.ok(pageIds.length > 1, 'there are more tests than pages');
  return pageIds.shift();
}
const detailOf = (id) => app.api('GET', `/pages/${id}`);
const textOf = async (versionId) => (await app.api('GET', `/versions/${versionId}`)).text;
const currentText = async (id) => textOf((await detailOf(id)).current_version_id);
const editorText = () => page.locator('.cm-content').evaluate(
  (node) => [...node.querySelectorAll('.cm-line')].map((line) => line.textContent).join('\n'));
const shown = () => page.locator('.version-select option:checked').textContent();
const saved = () => page.locator('.save-state', { hasText: /^Saved\.$/ }).waitFor();

// The less used parts of the text panel are shown by "More".
async function click(selector) {
  const behindMore = await page.locator(`.text-panel .panel-extras ${selector}`).count();
  if (behindMore && await page.getAttribute('.more-button', 'aria-expanded') !== 'true') {
    await page.click('.more-button');
  }
  await page.click(selector);
}

async function open(id, query = '') {
  await page.goto(`${app.baseUrl}/#/page/${id}${query}`);
  await page.waitForSelector('.cm-editor.cm-focused');
}

async function until(check, message) {
  for (let i = 0; i < 100; i += 1) {
    if (await check()) return;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  assert.fail(message);
}

// Replaces the whole text and waits until it is stored.
async function write(text) {
  await page.click('.cm-content');
  await page.keyboard.press('Control+a');
  await page.keyboard.insertText(text);
  await page.keyboard.press('Control+s');
  await saved();
}

// Holds back the requests that save text until release() is called.
async function holdSaves() {
  const waiting = [];
  let held = true;
  await page.route('**/api/versions/*', async (route) => {
    if (held && route.request().method() === 'PUT') await new Promise((resolve) => waiting.push(resolve));
    await route.continue();
  });
  return {
    count: () => waiting.length,
    release() { held = false; waiting.forEach((resolve) => resolve()); },
  };
}

test('loads the text, saves what is typed and survives a reload', async () => {
  const id = takePage();
  await open(id);
  assert.deepEqual(await page.locator('.cm-uncertain').count(), 3);
  assert.equal(await page.textContent('.uncertain-count'), '3 uncertain marks');
  await page.keyboard.type('Typed first. ');
  assert.equal(await page.textContent('.save-state'), 'Not saved yet.');
  await saved();
  assert.match(await currentText(id), /^Typed first\. # /);
  assert.match(await shown(), /^Version 1, model, \d+ \w+ \d{4} \d\d:\d\d, current, edited$/);
  await page.reload();
  await page.waitForSelector('.cm-focused');
  assert.match(await editorText(), /^Typed first\. # /);

  // Reloading at once does not lose anything either.
  await page.keyboard.type('Just before. ');
  await page.reload();
  await page.waitForSelector('.cm-focused');
  assert.match(await editorText(), /^Just before\. Typed first\. # /);
  await until(async () => (await currentText(id)).startsWith('Just before. '), 'not stored');
});

test('completes illustration labels and keeps the cursor', async () => {
  const id = takePage();
  const { source_file: file, page_number: number } = await detailOf(id);
  await open(id);
  await page.keyboard.type('[Illustration: a cat]');
  await saved();
  const label = `[Illustration: a cat | ${file} | p. ${number}]`;
  assert.ok((await editorText()).startsWith(label));
  await page.keyboard.type(' asleep');
  await saved();
  assert.ok((await currentText(id)).startsWith(`${label} asleep# `));
});

test('leaves the editor alone when the user typed during a save', async () => {
  const id = takePage();
  await open(id);
  const saves = await holdSaves();
  await page.keyboard.type('[Illustration: a dog]');
  await page.keyboard.press('Control+s');
  await until(() => saves.count() === 1, 'no save was sent');
  await page.keyboard.type(' barks');
  await page.keyboard.press('Control+s');
  await page.waitForTimeout(1300);
  assert.equal(saves.count(), 1, 'two saves at the same time');
  saves.release();
  await saved();
  assert.match(await currentText(id), /^\[Illustration: a dog \| .* \| p\. \d+\] barks# /);
  assert.ok((await currentText(id)).startsWith((await editorText()).split('\n')[0]));
});

test('saves when the view is left at once', async () => {
  const id = takePage();
  await open(id);
  await page.keyboard.type('Leaving. ');
  await click('#nav-jobs');
  await page.waitForSelector('.page-view', { state: 'detached' });
  assert.match(await currentText(id), /^Leaving\. # /);
});

test('keeps text that could not be saved', async () => {
  const id = takePage();
  await open(id);
  await page.route('**/api/versions/*', (route) => (
    route.request().method() === 'PUT' ? route.abort() : route.continue()));
  await page.keyboard.type('Offline. ');
  await page.locator('.save-state', { hasText: 'Could not save: ' }).waitFor();
  await page.keyboard.type('More. ');
  await page.click('.previous-page');
  await page.locator('.message-error', { hasText: 'could not be saved' }).waitFor();
  assert.doesNotMatch(await currentText(id), /Offline/);
  await page.unroute('**/api/versions/*');
  await page.waitForSelector('.cm-focused');
  await page.click('.next-page');
  await page.locator('.cm-line', { hasText: 'Offline. More. ' }).waitFor();
  await saved();
  assert.match(await currentText(id), /^Offline\. More\. # /);
  assert.ok(page.problems.every((problem) => problem.includes('ERR_FAILED')));
  page.problems.length = 0;
});

test('tries again by itself, and asks before the tab is closed while a save has failed', async () => {
  const id = takePage();
  await open(id);
  await page.route('**/api/versions/*', (route) => (
    route.request().method() === 'PUT' ? route.abort() : route.continue()));
  await page.keyboard.type('Offline. ');
  await page.locator('.save-state', { hasText: 'Could not save: ' }).waitFor();
  const asked = page.waitForEvent('dialog');
  await page.close({ runBeforeUnload: true });
  const dialog = await asked;
  assert.equal(dialog.type(), 'beforeunload');
  await dialog.dismiss();
  await page.unroute('**/api/versions/*');
  await saved();
  assert.match(await currentText(id), /^Offline\. # /);
  page.problems.length = 0;
});

test('does not take its own text for that of somebody else when an answer is lost', async () => {
  const id = takePage();
  await open(id);
  let lost = 0;
  await page.route('**/api/versions/*', async (route) => {
    if (route.request().method() !== 'PUT' || lost) return route.continue();
    lost += 1;
    await route.fetch();
    return route.abort();
  });
  await page.keyboard.type('One. ');
  await page.locator('.save-state', { hasText: 'Could not save: ' }).waitFor();
  assert.match(await currentText(id), /^One\. # /);
  await page.keyboard.type('Two. ');
  await saved();
  assert.match(await currentText(id), /^One\. Two\. # /);
  page.problems.length = 0;
});

test('keeps both texts when the version was changed somewhere else', async () => {
  const id = takePage();
  const first = (await detailOf(id)).current_version_id;
  await open(id);
  let sent = 0;
  page.on('request', (request) => { if (request.method() === 'PUT') sent += 1; });
  await app.api('PUT', `/versions/${first}`, { text: 'From another tab.' });
  await page.keyboard.type('Mine. ');
  await page.locator('.save-conflict').waitFor();
  await page.keyboard.type('More. ');
  await page.waitForTimeout(3500);
  assert.equal(sent, 1);
  assert.equal(await textOf(first), 'From another tab.');
  await page.click('.keep-mine');
  await page.locator('.version-select option:checked', { hasText: 'Version 2, manual' }).waitFor({ state: 'attached' });
  await saved();
  assert.ok(!await page.isVisible('.save-conflict'));
  assert.match(await currentText(id), /^Mine\. More\. # /);
  assert.equal(await textOf(first), 'From another tab.');

  const second = (await detailOf(id)).current_version_id;
  await app.api('PUT', `/versions/${second}`, { text: 'Changed again.' });
  await page.keyboard.type('Given up. ');
  await page.click('.take-other');
  await page.locator('.cm-line', { hasText: /^Changed again\.$/ }).waitFor();
  await page.keyboard.type('Then: ');
  await saved();
  assert.equal(await currentText(id), 'Then: Changed again.');

  // Leaving without a decision keeps the text for the next visit.
  await app.api('PUT', `/versions/${second}`, { text: 'A third time.' });
  await page.keyboard.type('Undecided. ');
  await page.locator('.save-conflict').waitFor();
  await page.click('#nav-jobs');
  await page.locator('.message-error', { hasText: 'kept in this browser' }).waitFor();
  await open(id);
  await page.locator('.older-draft').waitFor();
  assert.equal(await editorText(), 'A third time.');
  await page.click('.keep-draft');
  await page.locator('.version-select option:checked', { hasText: 'Version 3, manual' }).waitFor({ state: 'attached' });
  assert.match(await currentText(id), /Undecided\. /);
  page.problems.length = 0;
});

test('keeps the text as a new version when the open one is deleted somewhere else', async () => {
  const id = takePage();
  await open(id);
  await app.api('DELETE', `/versions/${(await detailOf(id)).current_version_id}`);
  await page.keyboard.type('Still here. ');
  await page.locator('.message', { hasText: 'kept as version 2' }).waitFor();
  await saved();
  assert.match(await currentText(id), /^Still here\. # /);
  assert.match(await shown(), /^Version 2, manual, .*, current$/);
  assert.equal(await page.locator('.version-select option').count(), 1);
  await page.keyboard.type('And on. ');
  await saved();
  assert.match(await currentText(id), /^Still here\. And on\. # /);
  page.problems.length = 0;
});

test('leaves a newer text alone when a draft from closing the tab is left', async () => {
  const id = takePage();
  const version = (await detailOf(id)).current_version_id;
  await open(id);
  await page.keyboard.type('Closing. ');
  await page.goto('about:blank');
  await until(async () => (await textOf(version)).startsWith('Closing. '), 'not stored');
  await app.api('PUT', `/versions/${version}`, { text: 'Newer.' });
  await open(id);
  await page.locator('.older-draft', { hasText: /was typed on \d+ \w+ \d{4}/ }).waitFor();
  await page.keyboard.type('Go on. ');
  await saved();
  assert.equal(await textOf(version), 'Go on. Newer.');
  await page.reload();
  await page.click('.drop-draft');
  await page.locator('.older-draft').waitFor({ state: 'hidden' });
  await page.reload();
  await page.waitForSelector('.cm-focused');
  assert.ok(!await page.isVisible('.older-draft'));
  assert.equal(await editorText(), 'Go on. Newer.');
});

test('says when another version became the current one', async () => {
  const id = takePage();
  await open(id);
  await app.api('POST', '/transcribe', { page_ids: [id] });
  await app.waitForQueue();
  await page.keyboard.type('Late. ');
  await page.locator('.job-state', { hasText: 'Your text is saved in version 1.' }).waitFor();
  await page.click('.make-current');
  await page.locator('.version-select option:checked', { hasText: 'current' }).waitFor({ state: 'attached' });
  assert.match(await currentText(id), /^Late\. # /);
});

test('switching versions never mixes their texts', async () => {
  const id = takePage();
  const first = (await detailOf(id)).current_version_id;
  const second = (await app.api('POST', `/pages/${id}/versions`, { text: 'second' })).id;
  const third = (await app.api('POST', `/pages/${id}/versions`, { text: 'third' })).id;
  const original = await textOf(first);
  await open(id, `?version=${first}`);
  assert.match(await shown(), /^Version 1,/);

  // The version arrives late, and typing goes on until it does.
  await page.route(`**/api/versions/${second}`, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 600));
    await route.continue();
  });
  await page.keyboard.type('one ');
  await page.selectOption('.version-select', String(second));
  await page.focus('.cm-content');
  await page.keyboard.type('two ');
  await page.locator('.cm-line', { hasText: /^second$/ }).waitFor();
  assert.equal(await textOf(first), `one two ${original}`);
  assert.equal(await textOf(second), 'second');

  // Two quick choices end at the last one.
  await page.click('.cm-content');
  await page.keyboard.press('Control+Home');
  await page.keyboard.type('2 ');
  await page.selectOption('.version-select', String(first));
  await page.selectOption('.version-select', String(third));
  await page.locator('.cm-line', { hasText: /^third$/ }).waitFor();
  assert.equal(await textOf(second), '2 second');
  assert.equal(await textOf(first), `one two ${original}`);
  await page.click('.cm-content');
  await page.keyboard.press('Control+Home');
  await page.keyboard.type('3 ');
  await saved();
  assert.equal(await textOf(third), '3 third');
});

test('transcribes again, also on a corrected page', async () => {
  const id = takePage();
  const current = async () => (await detailOf(id)).versions.find((version) => version.is_current).number;
  await open(id);
  await click('.transcribe-again');
  await page.locator('.job-state', { hasText: /^Version 2 is new and is shown now\.$/ }).waitFor();
  assert.match(await shown(), /^Version 2, model, .*, current$/);
  assert.ok(await page.isEnabled('.transcribe-again'));

  // A text that the user changed stays on the screen and stays the current one.
  await page.click('.cm-content');
  await page.keyboard.type('Mine. ');
  await click('.transcribe-again');
  await page.locator('.job-state', { hasText: /^Version 3 is ready\. / }).waitFor();
  assert.match(await shown(), /^Version 2, .*, current, edited$/);
  assert.match(await editorText(), /Mine\. /);
  assert.equal(await current(), 2);
  await page.click('.show-version');
  await page.locator('.job-state', { hasText: 'Version 2 is still the current one.' }).waitFor();
  assert.match(await shown(), /^Version 3, model, [^,]*$/);
  assert.ok(await page.isDisabled('.corrected input'));
  assert.ok(await page.isVisible('.corrected-hint'));

  await app.api('PATCH', `/pages/${id}`, { status: 'corrected' });
  await page.reload();
  await page.waitForSelector('.cm-focused');
  await click('.transcribe-again');
  await page.locator('.job-state', { hasText: 'Version 4 is new' }).waitFor();
  assert.match(await page.textContent('.job-state'), /Version 2 is still the current one\.$/);
  assert.deepEqual([(await detailOf(id)).status, await current()], ['corrected', 2]);
  await click('.version-info summary');
  await page.locator('.version-info dt', { hasText: 'Error rate' }).waitFor();
  assert.match(await page.textContent('.version-prompt pre'), /transcri/i);

  await click('.make-current');
  await page.locator('.version-select option:checked', { hasText: 'current' }).waitFor({ state: 'attached' });
  assert.equal((await detailOf(id)).status, 'transcribed');
});

// Shows the page with a made-up entry in the queue until null is returned.
async function pretendJob(id, job) {
  await page.route(`**/api/pages/${id}`, async (route) => {
    const response = await route.fetch();
    const detail = await response.json();
    const values = job();
    if (values) detail.job = { id: 0, error: null, version_id: null, batch: false, batch_sent: false, note: null, ...values };
    await route.fulfill({ response, json: detail });
  });
}

test('offers a transcription that was already running when the user has typed', async () => {
  const id = takePage();
  const first = (await detailOf(id)).current_version_id;
  let running = true; // made-up transcriptions are too fast to be caught running
  await pretendJob(id, () => running && { status: 'running' });
  await open(id);
  await page.locator('.job-state', { hasText: 'Transcribing.' }).waitFor();
  assert.ok(await page.isDisabled('.transcribe-again'));
  await page.keyboard.type('Not saved yet,');
  await app.api('POST', '/transcribe', { page_ids: [id] });
  await app.waitForQueue();
  running = false;
  await page.keyboard.type(' still typing this sentence here.', { delay: 50 });
  await page.locator('.job-state', { hasText: 'Version 2 is ready' }).waitFor();
  await page.waitForTimeout(2000);
  assert.match(await editorText(), /^Not saved yet, still typing this sentence here\.# /);
  assert.equal(await currentText(id), await textOf(first));
  assert.match(await textOf(first), /^Not saved yet, still typing this sentence here\.# /);
});

test('keeps an open comparison when a transcription arrives', async () => {
  const id = takePage();
  await app.api('POST', `/pages/${id}/versions`, { text: 'Another text.' });
  let running = true;
  await pretendJob(id, () => running && { status: 'running' });
  await open(id);
  await click('.differences summary');
  await click('.show-differences');
  await page.waitForSelector('.diff');
  await app.api('POST', '/transcribe', { page_ids: [id] });
  await app.waitForQueue();
  running = false;
  await page.locator('.job-state', { hasText: 'Version 3 is ready' }).waitFor();
  assert.ok(await page.isVisible('.diff'));
  await page.click('.show-version');
  await page.waitForSelector('.diff', { state: 'detached' });
  assert.match(await shown(), /^Version 3,/);
});

test('says that a page waits for a batch, and can send it at once', async () => {
  const id = takePage();
  let job = { status: 'queued', batch: true };
  let asked = 0;
  await pretendJob(id, () => { asked += 1; return job; });
  await open(id);
  await page.locator('.job-state', { hasText: 'waits for a batch' }).waitFor();
  await page.waitForTimeout(2500);
  assert.ok(asked <= 3, `the server was asked ${asked} times`);
  const answer = { queued: 0, skipped: 1, job_ids: [] };
  await page.route('**/api/transcribe', (route) => {
    assert.equal(route.request().postDataJSON().priority, true);
    job = { status: 'queued', note: 'The queue is paused for a test.' };
    return route.fulfill({ json: answer });
  });
  await click('.transcribe-again');
  await page.locator('.message', { hasText: 'It is sent at once.' }).waitFor();
  await page.locator('.job-state', { hasText: 'Waiting in the queue. The queue is paused for a test.' }).waitFor();
  assert.ok(await page.isDisabled('.transcribe-again'));
  job = { status: 'running' };
  await page.locator('.job-state', { hasText: 'Transcribing.' }).waitFor();

  job = { status: 'running', batch: true, batch_sent: true };
  await page.locator('.job-state', { hasText: 'To stop it, cancel the batch on the Queue page.' }).waitFor();
  assert.ok(await page.isDisabled('.transcribe-again'));

  // The batch is sent just before the button is pressed.
  job = { status: 'queued', batch: true };
  await page.reload();
  await page.locator('.job-state', { hasText: 'waits for a batch' }).waitFor();
  await page.unroute('**/api/transcribe');
  await page.route('**/api/transcribe', (route) => {
    job = { status: 'running', batch: true, batch_sent: true };
    return route.fulfill({ json: answer });
  });
  await click('.transcribe-again');
  await page.locator('.message', { hasText: 'was not sent again' }).waitFor();
  await page.locator('.job-state', { hasText: 'This page is in a batch' }).waitFor();
});

test('shows why a transcription failed', async () => {
  const id = takePage();
  const { text } = await app.api('GET', '/prompt');
  await app.api('PUT', '/prompt', { text: 'FAKE_ERROR' });
  try {
    await open(id);
    await click('.transcribe-again');
    await page.locator('.job-state.error', { hasText: 'made-up error' }).waitFor();
    assert.ok(await page.isEnabled('.transcribe-again'));
  } finally {
    await app.api('PUT', '/prompt', { text });
  }
});

test('copies and deletes versions, and starts with an empty text', async () => {
  const id = takePage();
  await open(id);
  await page.keyboard.type('Copied. ');
  await click('.copy-version');
  await page.locator('.version-select option:checked', { hasText: 'Version 2, manual' }).waitFor({ state: 'attached' });
  assert.match(await editorText(), /^Copied\. # /);

  page.once('dialog', (dialog) => dialog.dismiss());
  await click('.delete-version');
  assert.equal((await detailOf(id)).versions.length, 2);
  page.on('dialog', (dialog) => dialog.accept());
  await page.click('.cm-content');
  await page.keyboard.type('Gone. ');
  await click('.delete-version');
  await page.locator('.version-select option:checked', { hasText: 'Version 1' }).waitFor({ state: 'attached' });
  assert.equal((await detailOf(id)).versions.length, 1);
  await click('.delete-version');
  await page.locator('.no-versions').waitFor();
  assert.ok(!await page.isVisible('.editor-host'));
  assert.equal((await detailOf(id)).status, 'new');

  await click('.start-empty');
  await page.waitForSelector('.cm-focused');
  await page.keyboard.type('# By hand');
  await saved();
  assert.equal(await currentText(id), '# By hand');
  await click('.delete-version');
  await click('.transcribe-first');
  await page.locator('.job-state', { hasText: 'Version 4 is new' }).waitFor();
  assert.ok(!await page.isVisible('.no-versions'));
});

test('shows differences in place of the editor', async () => {
  const id = takePage();
  await open(id);
  assert.ok(!await page.isVisible('.differences'));
  await write('The red house stood here.');
  await click('.differences summary');
  await page.click('.cm-content');
  await page.keyboard.press('Control+End');
  await page.keyboard.type(' New words.');
  await click('.show-differences');
  await page.waitForSelector('.diff ins');
  const inserted = await page.locator('.diff ins').allTextContents();
  assert.match(inserted.join(''), /New.*words/);
  assert.ok(await page.locator('.diff del').count() > 0);
  assert.match(await page.textContent('.diff-summary'), /from Version 1 before editing to Version 1\..*\d%/);
  assert.ok(!await page.isVisible('.editor-host'));
  await click('.close-diff');
  await page.waitForSelector('.cm-focused');
  assert.equal(await editorText(), 'The red house stood here. New words.');

  const other = await app.api('POST', `/pages/${id}/versions`, { text: 'The blue house stood here.' });
  await page.reload();
  await page.waitForSelector('.cm-focused');
  await click('.differences summary');
  const values = () => page.locator('.differences select').evaluateAll((list) => list.map((node) => node.value));
  assert.deepEqual(await values(), [String((await detailOf(id)).versions[0].id), String(other.id)]);
  await click('.show-differences');
  assert.equal(await page.locator('.diff ins').first().textContent(), 'blue');
  assert.match(await page.locator('.diff del').first().textContent(), /^red$/);
});

test('marks the version that is shown as corrected, also when another one became current', async () => {
  const id = takePage();
  const shownVersion = (await detailOf(id)).current_version_id;
  const state = async () => {
    const { status, current_version_id: current } = await detailOf(id);
    return [status, current];
  };
  await open(id);
  await app.api('POST', `/pages/${id}/versions`, { text: 'Never seen.' });
  await page.check('.corrected input');
  await until(async () => (await state())[0] === 'corrected', 'not corrected');
  assert.deepEqual(await state(), ['corrected', shownVersion]);

  await app.api('PATCH', `/pages/${id}`, { status: 'transcribed' });
  await page.reload();
  await page.waitForSelector('.cm-focused');
  await app.api('POST', `/pages/${id}/versions`, { text: 'Not seen either.' });
  await page.waitForTimeout(700);
  await page.keyboard.press('Control+Enter');
  await until(async () => (await state())[0] === 'corrected', 'not corrected');
  assert.deepEqual(await state(), ['corrected', shownVersion]);
});

test('measures other versions against the corrected one', async () => {
  const id = takePage();
  const corrected = (await detailOf(id)).current_version_id;
  await app.api('PATCH', `/pages/${id}`, { status: 'corrected' });
  const other = (await app.api('POST', `/pages/${id}/versions`, { text: 'Another text.' })).id;
  await open(id, `?version=${other}`);
  await click('.differences summary');
  const values = await page.locator('.differences select').evaluateAll((list) => list.map((node) => node.value));
  assert.deepEqual(values, [String(other), String(corrected)]);
});

test('keeps an opened section about the version open while the text is saved', async () => {
  const id = takePage();
  await open(id);
  await click('.version-info summary');
  await click('.version-prompt summary');
  await page.evaluate(() => { document.querySelector('.version-prompt').marked = true; });
  await page.click('.cm-content');
  await page.keyboard.type('More. ');
  await saved();
  assert.ok(await page.locator('.version-prompt').evaluate((node) => node.open && node.marked));
});

test('sets corrected, example and style', async () => {
  const id = takePage();
  await open(id);
  await page.keyboard.type('Checked. ');
  await page.check('.is-example input');
  await until(async () => (await detailOf(id)).is_example, 'not an example');
  assert.equal((await detailOf(id)).status, 'transcribed');
  await page.check('.corrected input');
  await page.fill('.style input', 'pencil');
  await page.keyboard.press('Alt+PageUp'); // before the field reports a change
  await page.waitForFunction((old) => !location.hash.endsWith(`/${old}`), id);
  await until(async () => (await detailOf(id)).style === 'pencil', 'style not saved');
  const detail = await detailOf(id);
  assert.deepEqual([detail.status, detail.is_example], ['corrected', true]);
  assert.match(await currentText(id), /^Checked\. /);

  const other = pageIds[0];
  await page.goto(`${app.baseUrl}/#/page/${other}`);
  await page.locator('#page-styles option[value=pencil]').waitFor({ state: 'attached' });
  await click('.examples-info summary');
  await page.locator(`.examples-info a[href="#/page/${id}"]`).waitFor();
  assert.match(await page.textContent('.examples-info'), /available: 1\. At most 8 are sent/);

  await open(id);
  await page.uncheck('.corrected input');
  await until(async () => (await detailOf(id)).status === 'transcribed', 'still corrected');
  await page.locator('.is-example input:enabled').uncheck();
  await until(async () => !(await detailOf(id)).is_example, 'still an example');
});

test('steps through uncertain marks and accepts them', async () => {
  const id = takePage();
  await open(id);
  await write('a {?one?} b {?two?} c {?three?}');
  await page.keyboard.press('Control+Home');
  const selection = () => page.evaluate(() => getSelection().toString());
  await click('.uncertain-next');
  assert.equal(await selection(), '{?one?}');
  await click('.uncertain-previous');
  assert.equal(await selection(), '{?three?}');
  await click('.uncertain-next');
  await click('.uncertain-accept');
  assert.equal(await selection(), '{?two?}');
  assert.equal(await page.textContent('.uncertain-count'), '2 uncertain marks');
  await page.keyboard.press('Alt+Enter');
  await page.keyboard.press('Alt+Enter');
  assert.equal(await page.textContent('.uncertain-count'), '0 uncertain marks');
  assert.ok(await page.isDisabled('.uncertain-next'));
  await saved();
  assert.equal(await currentText(id), 'a one b two c three');
});

test('opens the version and line from the address', async () => {
  const id = takePage();
  const text = `${'line\n'.repeat(200)}target\n${'line\n'.repeat(200)}`;
  const version = (await app.api('POST', `/pages/${id}/versions`, { text })).id;
  await app.api('POST', `/pages/${id}/versions`, { text: 'newest' });
  await open(id, `?version=${version}&line=201`);
  await page.locator('.cm-line', { hasText: 'target' }).waitFor();
  await page.waitForTimeout(200);
  await page.keyboard.type('X');
  await saved();
  assert.equal((await textOf(version)).split('\n')[200], 'Xtarget');
});
