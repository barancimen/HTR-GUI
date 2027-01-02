// Checks the built editor in headless Chrome. Run "npm run build:editor" first.

import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { chromium } from 'playwright-core';

const root = path.resolve(import.meta.dirname, '..');
const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css' };

const server = http.createServer(async (request, response) => {
  const file = path.join(root, new URL(request.url, 'http://localhost').pathname);
  try {
    const body = await readFile(file);
    response.writeHead(200, { 'content-type': types[path.extname(file)] ?? 'text/plain' });
    response.end(body);
  } catch {
    response.writeHead(404).end();
  }
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const url = `http://127.0.0.1:${server.address().port}/editor-src/test.html`;

const browser = await chromium.launch({ channel: 'chrome' });
const page = await browser.newPage();
const pageErrors = [];
page.on('pageerror', (error) => pageErrors.push(error));

const call = (method, ...args) =>
  page.evaluate(([name, list]) => window.editor[name](...list), [method, args]);
const value = () => call('getValue');
const selected = () => page.evaluate(() => getSelection().toString());
const texts = (selector) => page.locator(selector).allTextContents();
const changes = () => page.evaluate(() => window.changes);
const press = (key) => page.keyboard.press(key);
const type = (text) => page.keyboard.type(text);

// Loads the text and puts the cursor at its start, or after `before`.
async function load(text, before = '') {
  await call('setValue', text);
  await call('focus');
  await press('Control+Home');
  for (let i = 0; i < before.length; i++) await press('ArrowRight');
}

const tests = {
  async 'highlights marks and labels'() {
    await load('a {?one?} b {??}\n- [Illustration: a bicycle | n.pdf | p. 12] {?two?}');
    assert.deepEqual(await texts('.cm-uncertain'), ['{?one?}', '{??}', '{?two?}']);
    assert.deepEqual(await texts('.cm-illustration'), ['[Illustration: a bicycle | n.pdf | p. 12]']);
    assert.equal(await call('uncertainCount'), 3);
    const labels = ['[illustration: a [red] bicycle]', '[Illustration: a | scan [1].pdf | p. 3]'];
    await load(labels.join(' '));
    assert.deepEqual(await texts('.cm-illustration'), labels);
  },

  async 'reads labels as the server does'() {
    // The same cases are in tests/test_textops.py.
    await load('[Illustration: a | b] see the table | p. 5]');
    assert.deepEqual(await texts('.cm-illustration'), ['[Illustration: a | b]']);
    const unlabel = (text) => page.evaluate(async (given) => {
      const { withoutLabels } = await import('/static/vendor/editor.js');
      return withoutLabels(given);
    }, text);
    for (const [text, expected] of [
      ['[illustration:a sign [STOP] on a pole | scan [1].pdf | p. 3] x', '[Illustration: a sign [STOP] on a pole] x'],
      ['[Illustration: | old.pdf | p. 3]', '[Illustration: unknown]'],
      ['[Illustration: a cat | a dog [b] | c]', '[Illustration: a cat / a dog [b] / c]'],
      ['[Illustration: a | x] [Illustration: b | f.pdf | p. 1]', '[Illustration: a / x] [Illustration: b]'],
      ['[Illustration: a | b] see the table | p. 5]', '[Illustration: a / b] see the table | p. 5]'],
      ['[Illustration: not closed\nnext]', '[Illustration: not closed\nnext]'],
    ]) assert.equal(await unlabel(text), expected);
  },

  async 'changes the pattern and survives bad ones'() {
    await load('a {?one?} b <<two>> c');
    for (const [pattern, expected] of [
      ['<<(.*?)>>', ['<<two>>']],
      ['(', []],
      ['', []],
      ['x*', []],
      ['\\{\\?.*?\\?\\}|x*', ['{?one?}']],
    ]) {
      await call('setUncertainRegex', pattern);
      assert.deepEqual(await texts('.cm-uncertain'), expected, pattern);
      assert.equal(await call('uncertainCount'), expected.length, pattern);
      assert.equal(await call('nextUncertain'), expected.length > 0, pattern);
    }
    await load('\u{1F600} b <<two>> c');
    await call('setUncertainRegex', 'x*');
    assert.equal(await call('uncertainCount'), 0);
    await call('setUncertainRegex', '<<(.*?)>>');
    await call('nextUncertain');
    assert.equal(await call('acceptUncertain'), true);
    assert.equal(await value(), '\u{1F600} b two c');
    await load('<<two>>');
    await call('setUncertainRegex', '<<.*?>>');
    assert.equal(await call('acceptUncertain'), false);
  },

  async 'moves between marks and wraps around'() {
    await load('{?a?} x {?b?}{?c?}');
    for (const expected of ['{?a?}', '{?b?}', '{?c?}', '{?a?}']) {
      assert.equal(await call('nextUncertain'), true);
      assert.equal(await selected(), expected);
    }
    for (const expected of ['{?c?}', '{?b?}', '{?a?}']) {
      await press('Alt+ArrowUp');
      assert.equal(await selected(), expected);
    }
    await press('Alt+ArrowDown');
    assert.equal(await selected(), '{?b?}');
    await load('nothing');
    assert.equal(await call('nextUncertain'), false);
    assert.equal(await call('prevUncertain'), false);
  },

  async 'scrolls a distant mark to the middle'() {
    await load(`${'line\n'.repeat(300)}{?far?}\n${'line\n'.repeat(300)}`);
    await call('nextUncertain');
    await page.waitForTimeout(200);
    const host = await page.locator('.editor-host').boundingBox();
    const mark = await page.locator('.cm-uncertain').boundingBox();
    const middle = mark.y + mark.height / 2 - host.y;
    assert.ok(Math.abs(middle - host.height / 2) < 40, `mark is at ${middle}`);
    const heights = await page.evaluate(() => ['.editor-host', '.cm-editor']
      .map((selector) => document.querySelector(selector).getBoundingClientRect().height));
    assert.equal(heights[0], heights[1]);
    await call('setValue', 'line\n'.repeat(600));
    await page.waitForTimeout(200);
    assert.equal(await page.evaluate(() => document.querySelector('.cm-scroller').scrollTop), 0);
  },

  async 'goes to a line'() {
    await load(`${'line\n'.repeat(299)}target\n${'line\n'.repeat(300)}`);
    await page.evaluate(() => document.activeElement.blur());
    await call('gotoLine', 300);
    await page.waitForTimeout(200);
    const host = await page.locator('.editor-host').boundingBox();
    const line = await page.locator('.cm-line', { hasText: 'target' }).boundingBox();
    const middle = line.y + line.height / 2 - host.y;
    assert.ok(Math.abs(middle - host.height / 2) < 40, `line is at ${middle}`);
    await type('X');
    assert.equal((await value()).split('\n')[299], 'Xtarget');
    await load('a\nb');
    await call('gotoLine', 99);
    await type('X');
    await call('gotoLine', 0);
    await type('Y');
    assert.equal(await value(), 'Ya\nXb');
  },

  async 'accepts both forms of mark'() {
    await load('x {?abc?} y {??} z', 'x {?');
    assert.equal(await call('acceptUncertain'), true);
    assert.equal(await value(), 'x abc y {??} z');
    await type('!');
    assert.equal(await value(), 'x abc! y {??} z');
    assert.equal(await call('acceptUncertain'), false);

    await load('{?a?}{?b?} {?c?}');
    await press('Alt+ArrowDown');
    await press('Alt+ArrowDown');
    await press('Alt+Enter');
    assert.equal(await value(), '{?a?}b {?c?}');
    assert.equal(await selected(), '{?c?}');
    await press('Control+z');
    assert.equal(await value(), '{?a?}{?b?} {?c?}');
  },

  async 'keeps the mark of a missing word'() {
    const accept = {
      // What the "Accept" button of the page view does.
      button: () => page.evaluate(() => { window.editor.acceptUncertain(); window.editor.nextUncertain(); }),
      keys: () => press('Alt+Enter'),
    };
    for (const [name, run] of Object.entries(accept)) {
      await load('a {??} b {?c?} {??} d', 'a {?');
      await run();
      assert.equal(await selected(), '{??}', name);
      await run();
      assert.equal(await selected(), '{?c?}', name);
      await run();
      assert.equal(await value(), 'a {??} b c {??} d', name);
      assert.equal(await selected(), '{??}', name);
      await type('word');
      assert.equal(await value(), 'a {??} b c word d', name);
      await run();
      assert.equal(await selected(), '{??}', name);
      await type('x');
      assert.equal(await value(), 'a x b c word d', name);
    }
    // Going to the next mark later on is not held back.
    await load('a {??} b {?c?}', 'a {?');
    assert.equal(await call('acceptUncertain'), true);
    assert.equal(await call('nextUncertain'), true);
    assert.equal(await selected(), '{?c?}');
  },

  async 'reports changes by the user only'() {
    await page.evaluate(() => { window.changes = []; });
    await load('first');
    await call('setValue', 'second', { keepSelection: true });
    assert.deepEqual(await changes(), []);
    await type('a');
    assert.deepEqual(await changes(), ['asecond']);
  },

  async 'keeps the cursor with keepSelection'() {
    await load('[Illustration: a]\nmiddle\n[Illustration: b]', '[Illustration: a]\nmid');
    await call('setValue', '[Illustration: a | f]\nmiddle\n[Illustration: b | f]', { keepSelection: true });
    await type('X');
    assert.equal(await value(), '[Illustration: a | f]\nmidXdle\n[Illustration: b | f]');
    await call('setValue', 'new line\n[Illustration: a | f]\nmidXdle\n[Illustration: b | f]', { keepSelection: true });
    await type('Y');
    assert.equal(await value(), 'new line\n[Illustration: a | f]\nmidXYdle\n[Illustration: b | f]');
  },

  async 'undo stays within one text'() {
    await load('page one');
    await type('typed ');
    await call('setValue', 'page two');
    await press('Control+z');
    assert.equal(await value(), 'page two');
    await type('typed ');
    await call('setValue', 'typed page two!', { keepSelection: true });
    await press('Control+z');
    assert.equal(await value(), 'page two!');
    await press('Control+z');
    assert.equal(await value(), 'page two!');
  },

  async 'indents with Tab'() {
    await load('- a\n- b', '- a');
    await press('Tab');
    assert.equal(await value(), '    - a\n- b');
    await press('Control+a');
    await press('Tab');
    assert.equal(await value(), '        - a\n    - b');
    await press('Shift+Tab');
    await press('Shift+Tab');
    assert.equal(await value(), '- a\n- b');
  },

  async 'continues lists with Enter'() {
    await load('- a\n            - deep', '- a\n            - deep');
    await press('Enter');
    await type('next');
    assert.equal(await value(), '- a\n            - deep\n            - next');
    await load('    - one two', '    - one');
    await press('Enter');
    assert.equal(await value(), '    - one\n    - two');
    await load('    - ', '    - ');
    await press('Enter');
    assert.equal(await value(), '- ');
    await press('Enter');
    assert.equal(await value(), '');
    await load('9. a', '9. a');
    await press('Enter');
    assert.equal(await value(), '9. a\n10. ');
    await load('# Title', '# Title');
    await press('Enter');
    await type('x');
    assert.equal(await value(), '# Title\nx');
  },

  async 'hangs wrapped list lines under their text'() {
    await load(`        - ${'word '.repeat(40)}\nplain`);
    const offsets = await page.evaluate(() => {
      const line = document.querySelector('.cm-line');
      const text = line.firstChild;
      const nodes = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
      let node = nodes.nextNode();
      let index = 10;
      while (node.length <= index) { index -= node.length; node = nodes.nextNode(); }
      const range = document.createRange();
      range.setStart(node, index);
      range.setEnd(node, index + 1);
      const textLeft = range.getBoundingClientRect().left;
      range.selectNodeContents(line);
      const lefts = [...range.getClientRects()].filter((r) => r.width > 20).map((r) => r.left);
      range.selectNodeContents(document.querySelectorAll('.cm-line')[1]);
      return { textLeft, wrapped: lefts.at(-1), first: lefts[0], plain: range.getBoundingClientRect().left };
    });
    assert.ok(Math.abs(offsets.textLeft - offsets.wrapped) < 1, JSON.stringify(offsets));
    assert.ok(Math.abs(offsets.first - offsets.plain) < 1, JSON.stringify(offsets));
    // A click in the indent, which lies in the margin, still places the cursor.
    const line = await page.locator('.cm-line').first().boundingBox();
    await page.mouse.click(offsets.plain + 1, line.y + 5);
    await type('X');
    assert.ok((await value()).startsWith('X        - word'));
  },

  async 'calls onSave'() {
    await press('Control+s');
    assert.equal(await page.evaluate(() => window.saves), 1);
  },

  async 'opens the search panel with regular expressions'() {
    await load('a {?b?}');
    await press('Control+f');
    assert.equal(await page.locator('.cm-search input[name=re]').count(), 1);
    await call('setValue', 'next page');
    assert.equal(await page.locator('.cm-search').count(), 1);
    await press('Escape');
    assert.equal(await page.locator('.cm-search').count(), 0);
  },

  async 'can be read only'() {
    await load('a {?b?}');
    await call('setReadOnly', true);
    await type('x');
    await press('Enter');
    await press('Tab');
    await call('focus');
    await press('Alt+ArrowDown');
    assert.equal(await selected(), '{?b?}');
    await press('Alt+Enter');
    assert.equal(await call('acceptUncertain'), false);
    assert.equal(await value(), 'a {?b?}');
    await call('setReadOnly', false);
    await call('acceptUncertain');
    assert.equal(await value(), 'a b');
  },

  async 'turns off spelling help'() {
    const content = page.locator('.cm-content');
    assert.equal(await content.getAttribute('spellcheck'), 'false');
    assert.equal(await content.getAttribute('autocorrect'), 'off');
    assert.equal(await content.getAttribute('autocapitalize'), 'off');
  },

  async 'works when its parent is attached later'() {
    const style = await page.evaluate(async () => {
      const { createEditor } = await import('/static/vendor/editor.js');
      const parent = document.createElement('div');
      parent.className = 'editor-host';
      const late = createEditor({ parent, doc: '    - late' });
      document.body.append(parent);
      await new Promise((resolve) => setTimeout(resolve, 300));
      const { marginLeft } = parent.querySelector('.cm-line').style;
      late.destroy();
      parent.remove();
      return marginLeft;
    });
    assert.ok(parseFloat(style) > 0, `margin is "${style}"`);
  },

  async 'can be destroyed'() {
    await call('destroy');
    assert.equal(await page.locator('.cm-editor').count(), 0);
  },
};

let failed = 0;
try {
  await page.goto(url);
  await page.waitForFunction(() => window.editor);
  for (const [name, test] of Object.entries(tests)) {
    try {
      await call('setUncertainRegex', '\\{\\?.*?\\?\\}');
      await test();
      assert.deepEqual(pageErrors.splice(0), []);
      console.log(`ok    ${name}`);
    } catch (error) {
      failed += 1;
      console.log(`FAIL  ${name}\n${error.stack}`);
    }
  }
} finally {
  await browser.close();
  server.close();
}
console.log(failed ? `${failed} failed` : 'All tests passed');
process.exitCode = failed ? 1 : 0;
