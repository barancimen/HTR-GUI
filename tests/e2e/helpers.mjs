// Shared setup for the browser tests. Each test file starts its own copy of
// the app on a free port, in fake mode, with its own temporary folders and a
// small library of made-up scans, and drives it with headless Chrome.
//
//   import { startApp, openBrowser } from './helpers.mjs';
//   const app = await startApp();
//   await app.seed();                      // scan and transcribe every page
//   const browser = await openBrowser();
//   const page = await browser.newPage();
//   await page.goto(app.baseUrl + '/#/');
//   ...
//   await browser.close();
//   await app.stop();
//
// Run all of them with: npm run test:e2e

import { execFile, spawn } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { chromium } from 'playwright-core';

const here = path.dirname(fileURLToPath(import.meta.url));
export const root = path.resolve(here, '../..');
const python = path.join(root, '.venv/bin/python');

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Starts the app. Options: samples (default true) fills the library with
// the made-up scans, env adds environment variables.
export async function startApp({ samples = true, env = {} } = {}) {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'htr-e2e-'));
  const library = path.join(dir, 'scans');
  if (samples) {
    await promisify(execFile)(python, [path.join(here, 'make_samples.py'), library]);
  }
  const port = await freePort();
  const baseUrl = `http://127.0.0.1:${port}`;
  let output = '';
  const child = spawn(python, ['-m', 'htr'], {
    cwd: root,
    env: {
      ...process.env,
      HTR_FAKE_MODEL: '1',
      HTR_HOST: '127.0.0.1',
      HTR_PORT: String(port),
      HTR_DATA_DIR: path.join(dir, 'data'),
      HTR_LIBRARY_DIR: library,
      HTR_EXPORT_DIR: path.join(dir, 'export'),
      HTR_ENV_FILE: path.join(dir, 'env'),
      ...env,
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', (chunk) => { output += chunk; });
  child.stderr.on('data', (chunk) => { output += chunk; });
  let exited = false;
  child.on('exit', () => { exited = true; });

  async function api(method, apiPath, body) {
    const response = await fetch(baseUrl + '/api' + apiPath, {
      method,
      headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await response.text();
    if (!response.ok) throw new Error(`${method} ${apiPath} gave ${response.status}: ${text}`);
    return text ? JSON.parse(text) : null;
  }

  async function stop() {
    if (!exited) {
      child.kill('SIGTERM');
      for (let i = 0; i < 50 && !exited; i += 1) await sleep(100);
      if (!exited) child.kill('SIGKILL');
    }
    await rm(dir, { recursive: true, force: true });
  }

  const deadline = Date.now() + 60000;
  for (;;) {
    if (exited) throw new Error('The app stopped while starting:\n' + output);
    try {
      await api('GET', '/documents');
      break;
    } catch (error) {
      if (Date.now() > deadline) {
        await stop();
        throw new Error('The app did not start in time:\n' + output);
      }
      await sleep(200);
    }
  }

  // Waits until no job is waiting or running.
  async function waitForQueue(timeout = 120000) {
    const end = Date.now() + timeout;
    for (;;) {
      const jobs = await api('GET', '/jobs');
      if (!jobs.active && !jobs.counts.queued && !jobs.counts.running) return jobs;
      if (Date.now() > end) throw new Error('The queue did not finish in time.');
      await sleep(250);
    }
  }

  // Scans the library and, unless transcribe is false, transcribes every
  // page with the fake model. Returns the documents.
  async function seed({ transcribe = true } = {}) {
    await api('POST', '/library/scan', {});
    if (transcribe) {
      await api('POST', '/transcribe', { all_new: true });
      await waitForQueue();
    }
    return api('GET', '/documents');
  }

  return {
    baseUrl, dir, library, api, stop, seed, waitForQueue,
    output: () => output,
  };
}

export function openBrowser() {
  return chromium.launch({ channel: 'chrome' });
}

// Opens a page that fails the test on any uncaught error in the page and
// collects console errors in page.problems.
export async function openPage(browser, url) {
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();
  page.problems = [];
  page.on('pageerror', (error) => page.problems.push(String(error)));
  page.on('console', (message) => {
    if (message.type() === 'error') page.problems.push(message.text());
  });
  if (url) await page.goto(url);
  return page;
}
