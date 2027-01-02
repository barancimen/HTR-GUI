// The settings: the Gemini API key, the general settings and the default
// image settings.

import { get, post, put } from '../api.js';
import { clear, h } from '../dom.js';
import { recall, remember } from '../storage.js';
import { createField } from './fields.js';

const CREDENTIAL_TEXT = {
  environment: 'A Gemini API key is set in the environment of the app.',
  env_file: 'A Gemini API key is stored in the .env file.',
  vertex: 'The app uses Vertex AI with the Google Cloud account that is set in the environment.',
  fake: 'The app runs in test mode. It makes up transcriptions and sends nothing to Google.',
};

// The settings that belong together. One that is not named here is shown last,
// under "Other".
const GENERAL_GROUPS = [
  ['Scans', ['library_dir', 'pdf_dpi']],
  ['Model', ['model', 'thinking_level', 'temperature', 'max_output_tokens', 'media_resolution', 'example_media_resolution']],
  ['Examples', ['max_examples', 'examples_prefer_same_style']],
  ['Requests', ['concurrency', 'max_retries', 'request_timeout_s']],
  ['Uncertain text', ['uncertain_regex']],
];
const IMAGE_GROUPS = [
  ['Size and format', ['rotate', 'max_side', 'grayscale', 'jpeg_quality']],
  ['Shadows and noise', ['flatten_background', 'flatten_kernel', 'denoise']],
  ['Contrast', ['autocontrast', 'clip_low', 'clip_high', 'clahe', 'clahe_clip', 'clahe_grid', 'gamma']],
  ['Sharpness', ['sharpen', 'sharpen_radius']],
  ['Black and white', ['binarize', 'binarize_block', 'binarize_c']],
];

// A save that is still running decides whether its changes are kept as a draft.
let saving = Promise.resolve();

export async function mount(container) {
  const [settings, credential] = await Promise.all([get('/settings'), get('/credential')]);
  container.classList.add('settings-view');
  container.append(
    h('h1', null, 'Settings'),
    h('div', { class: 'settings-columns' },
      h('div', null, credentialSection(credential), generalSection(settings)),
      imageSection(settings)));
  return () => saving;
}

// --- Gemini API key ---------------------------------------------------------

function credentialSection(credential) {
  const status = h('p', { class: 'credential-status', role: 'status' });
  const message = createMessage();
  const input = h('input', { id: 'api-key', type: 'password', size: 50, autocomplete: 'new-password' });
  const button = h('button', { type: 'submit' }, 'Store the key');

  function show(current) {
    status.textContent = current.configured
      ? CREDENTIAL_TEXT[current.source] || 'A Gemini API key is set.'
      : 'No Gemini API key is set yet, so pages cannot be transcribed.';
  }

  async function save(event) {
    event.preventDefault();
    const key = input.value.trim();
    if (!key) {
      message.error('Enter a Gemini API key first.');
      return;
    }
    await message.run(button, async () => {
      const answer = await put('/credential', { api_key: key });
      show(answer);
      input.value = '';
      return answer.used === false
        ? 'The key was stored, but it is not used as long as the environment of the app sets another key or Vertex AI.'
        : 'The key was stored.';
    });
  }

  show(credential);
  return h('section', { class: 'settings-credential' },
    h('h2', null, h('label', { for: 'api-key' }, 'Gemini API key')),
    status,
    h('form', { onsubmit: save },
      h('p', null, input, ' ', button),
      message.node),
    h('p', { class: 'help' }, 'The key is kept in a file called ', h('code', null, '.env'),
      ' in the app folder and is never shown here. You can also set ', h('code', null, 'GEMINI_API_KEY'),
      ' in the environment before you start the app. A key in the environment is used instead of the one in the file.'));
}

// --- The two forms ----------------------------------------------------------

function generalSection(settings) {
  const folder = h('p', { class: 'help' });
  const scanOffer = h('div', { class: 'scan-offer', hidden: true });
  const showFolder = (path) => { folder.textContent = 'The scans are read from ' + path + '.'; };
  showFolder(settings.library_dir);

  const form = settingsForm({
    spec: settings.spec,
    groups: GENERAL_GROUPS,
    values: settings.values,
    defaults: settings.defaults,
    idPrefix: 'setting',
    defaultsMessage: 'The defaults are filled in, including the folder that holds the scans. '
      + 'They are used after you choose Save.',
    async save(changes) {
      if ('uncertain_regex' in changes) checkBrowserPattern(changes.uncertain_regex);
      const answer = await put('/settings', changes);
      showFolder(answer.library_dir);
      if ('library_dir' in changes) offerScan(scanOffer);
      return answer.values;
    },
  });
  return h('section', { class: 'settings-general' },
    h('h2', null, 'General settings'), folder, form, scanOffer);
}

function imageSection(settings) {
  const form = settingsForm({
    spec: settings.preprocess_spec,
    groups: IMAGE_GROUPS,
    values: settings.values.preprocess,
    defaults: settings.defaults.preprocess,
    idPrefix: 'image',
    slider: true,
    defaultsMessage: 'The defaults are filled in. They are used after you choose Save.',
    save: async (changes) => (await put('/settings', { preprocess: changes })).values.preprocess,
  });
  return h('section', { class: 'settings-image' },
    h('h2', null, 'Default image settings'),
    h('p', { class: 'help' }, 'These settings prepare each scan before it is sent. They apply to every page that has no '
      + 'image settings of its own. You can try them out with a live preview on any page.'),
    form);
}

// A form with one control per entry of spec. save gets the changed values
// and returns all values as the server stored them. Changes that are not saved
// are kept in this browser, so that they are there again after another view.
function settingsForm({ spec, groups, values, defaults, idPrefix, slider, defaultsMessage, save }) {
  const draftKey = `htr.${idPrefix}-draft`;
  let stored = values;
  const message = createMessage();
  const button = h('button', { type: 'submit', class: 'primary' }, 'Save');
  const fields = spec.map((entry) => createField(entry, {
    value: values[entry.key], defaultValue: defaults[entry.key], idPrefix, slider,
  }));
  const unsaved = h('span', { class: 'unsaved-changes' },
    h('span', { role: 'status' }), ' ',
    h('button', { type: 'button', class: 'discard-changes', onclick: discard }, 'Discard them'));

  function update() {
    const changed = fields.filter((field) => field.draft() !== stored[field.key]);
    unsaved.firstChild.textContent = changed.length ? 'There are unsaved changes.' : '';
    unsaved.lastChild.hidden = !changed.length;
    remember(draftKey, changed.length
      ? JSON.stringify(Object.fromEntries(changed.map((field) => [field.key, field.draft()]))) : null);
  }

  function restoreDraft() {
    let draft = null;
    try { draft = JSON.parse(recall(draftKey)); } catch (error) { /* unreadable */ }
    for (const field of fields) {
      if (draft && field.key in draft) field.write(draft[field.key]);
    }
  }

  function discard() {
    for (const field of fields) field.write(stored[field.key]);
    message.info('');
    update();
    button.focus();
  }

  function submit(event) {
    event.preventDefault();
    const running = message.run(button, async () => {
      const changes = {};
      for (const field of fields) {
        const value = field.read();
        if (value !== stored[field.key]) changes[field.key] = value;
      }
      if (!Object.keys(changes).length) return 'Nothing was changed.';
      stored = await save(changes);
      // The server may have adjusted a value. Leave a control alone when it
      // was changed again while the request was running.
      for (const field of fields) {
        if (field.key in changes && isUnchanged(field, changes[field.key])) field.write(stored[field.key]);
      }
      update();
      return 'The settings were saved.';
    });
    saving = Promise.all([saving, running]);
  }

  function fillDefaults() {
    for (const field of fields) field.write(defaults[field.key]);
    message.info(defaultsMessage);
    update();
  }

  restoreDraft();
  update();
  // The server checks the values, so its messages are the ones to show.
  return h('form', { class: 'settings-form', novalidate: true, onsubmit: submit, oninput: update },
    groupFields(fields, groups),
    h('p', { class: 'actions' }, button, ' ',
      h('button', { type: 'button', onclick: fillDefaults }, 'Put back the defaults'), ' ', unsaved),
    message.node);
}

function groupFields(fields, groups) {
  const named = new Set(groups.flatMap(([, keys]) => keys));
  const other = fields.filter((field) => !named.has(field.key)).map((field) => field.key);
  return [...groups, ['Other', other]].map(([title, keys]) => {
    const nodes = keys.map((key) => fields.find((field) => field.key === key)?.node).filter(Boolean);
    return nodes.length > 0 && h('fieldset', { class: 'settings-group' }, h('legend', null, title), nodes);
  });
}

function isUnchanged(field, sent) {
  try { return field.read() === sent; } catch (error) { return false; }
}

// The server checks the pattern for Python. The editor needs it to work in
// the browser as well.
function checkBrowserPattern(pattern) {
  try {
    new RegExp(pattern, 'g');
  } catch (error) {
    throw new Error('"Pattern that marks uncertain text" is not a valid regular expression '
      + `in the browser: ${error.message}.`);
  }
}

// --- Scanning a new folder --------------------------------------------------

function offerScan(area) {
  const message = createMessage();
  const problems = h('ul', { class: 'scan-errors' });
  const button = h('button', { type: 'button', onclick: scan }, 'Scan the folder now');

  function scan() {
    clear(problems);
    message.run(button, async () => {
      const result = await post('/library/scan');
      for (const { path, error } of result.errors || []) problems.append(h('li', null, `${path}: ${error}`));
      return `The folder was scanned. Documents: ${result.documents}. Pages: ${result.pages}. `
        + `New pages: ${result.added_pages}.`
        + (problems.children.length ? ' These files could not be read:' : '');
    });
  }

  clear(area).append(
    h('p', null, 'The folder that holds the scans was changed. '
      + 'It still has to be scanned before its pages appear. ', button),
    message.node, problems);
  area.hidden = false;
}

// --- Messages next to a form ------------------------------------------------

function createMessage() {
  const node = h('p', { class: 'form-message', role: 'status' });
  const show = (text, failed) => {
    node.textContent = text;
    node.classList.toggle('error', failed);
    node.classList.toggle('message-error', failed);
  };
  return {
    node,
    info: (text) => show(text, false),
    error: (text) => show(text, true),
    // Runs an action with its button disabled and shows the sentence it
    // returns, or its error.
    async run(button, action) {
      button.disabled = true;
      show('', false);
      try {
        show(await action(), false);
      } catch (error) {
        show(error.message, true);
      } finally {
        button.disabled = false;
      }
    },
  };
}
