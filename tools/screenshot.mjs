// Takes screenshot.png, the picture of the page view that README.md shows.
//
//   node tools/screenshot.mjs [--out FILE]
//
// The picture shows the real app, running in fake mode in temporary folders
// with the made-up scans of the browser tests. Nothing is read from your own
// scans, transcriptions or settings. Two runs on the same machine give the
// same file, byte for byte, as long as the interface has not changed.

import { writeFile } from 'node:fs/promises';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { parseArgs } from 'node:util';
import { openBrowser, root, startApp } from '../tests/e2e/helpers.mjs';

const WINDOW = { width: 1280, height: 800 };
const DATE = '2026-11-20T09:30:00.000Z'; // every date in the picture

// What the first page of notebook-2019.pdf says: the Hexenküche sketch
// in make_samples.py, with an English transcription of it.
const TEXT = `# Hexenküche 1971

- Riemann-Roch theorem: the diagram is commutative!
    - Two hours of patience for one sense
    - Black on white: about 400, 500 pages
- A thirst for knowledge in a logical {?delirium?}
    - while life goes to Hell in a thousand ways
- High time to change our {?course?}!

[Illustration: witches' kitchen with two devils]

6.12.1971, Alexander Grothendieck
`;

// Fills the library and returns the id of the page to show.
async function prepare(app) {
  const documents = await app.seed();
  const notebook = documents.find(({ path: file }) => file === 'notebook-2019.pdf');
  if (!notebook) throw new Error('notebook-2019.pdf is not in the sample library');
  const { pages } = await app.api('GET', `/documents/${notebook.id}`);
  const [first, ...others] = pages;
  const { current_version_id: version } = await app.api('GET', `/pages/${first.id}`);
  await app.api('PUT', `/versions/${version}`, { text: TEXT });
  for (const { id } of others.slice(0, 2)) {
    await app.api('PATCH', `/pages/${id}`, { status: 'corrected' });
  }
  fixDates(path.join(app.dir, 'data', 'htr.sqlite3'));
  return first.id;
}

// Gives every date in the database the same value.
function fixDates(file) {
  const db = new DatabaseSync(file, { timeout: 10000 });
  try {
    const columns = db.prepare(`SELECT m.name AS tbl, c.name AS col
      FROM sqlite_master m, pragma_table_info(m.name) c
      WHERE m.type = 'table' AND c.name LIKE '%\\_at' ESCAPE '\\'`).all();
    for (const { tbl, col } of columns) {
      db.prepare(`UPDATE "${tbl}" SET "${col}" = ? WHERE "${col}" IS NOT NULL`).run(DATE);
    }
  } finally {
    db.close();
  }
}

async function take(app, pageId) {
  const browser = await openBrowser();
  try {
    const context = await browser.newContext({
      viewport: WINDOW, deviceScaleFactor: 1, locale: 'en-GB', timezoneId: 'UTC',
      colorScheme: 'light', reducedMotion: 'reduce',
    });
    const page = await context.newPage();
    page.setDefaultTimeout(30000);
    await page.goto(`${app.baseUrl}/#/page/${pageId}`);
    await page.locator('.page-view').waitFor();
    await page.waitForFunction(() => {
      const image = document.querySelector('.image-scroll img');
      return image?.complete && image.naturalWidth > 0
        && document.querySelector('.editor-host .cm-content')?.textContent.includes('Hexenküche 1971')
        && document.querySelectorAll('.editor-host .cm-uncertain').length > 0;
    });
    await page.waitForLoadState('networkidle');

    // The page is finished when it looks the same twice in a row.
    let last = null;
    for (let i = 0; i < 20; i += 1) {
      const picture = await page.screenshot({ type: 'png', caret: 'hide', animations: 'disabled' });
      if (last?.equals(picture)) return picture;
      last = picture;
      await page.waitForTimeout(250);
    }
    throw new Error('the page did not stop changing');
  } finally {
    await browser.close();
  }
}

async function main() {
  const { values } = parseArgs({ options: { out: { type: 'string' } } });
  const out = path.resolve(values.out ?? path.join(root, 'screenshot.png'));
  const app = await startApp();
  let picture;
  try {
    picture = await take(app, await prepare(app));
  } finally {
    await app.stop();
  }
  await writeFile(out, picture);
  console.error(`screenshot: ${out} is ${picture.readUInt32BE(16)} x ${picture.readUInt32BE(20)} pixels, `
    + `${picture.length} bytes`);
}

main().catch((error) => {
  console.error(`screenshot: ${String(error.message).split('\n')[0]}`);
  process.exit(1);
});
