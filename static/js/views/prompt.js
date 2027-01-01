// The prompt editor: the instructions that are sent with every page.

import { get, put } from '../api.js';
import { attempt, clear, formatDate, h, toast } from '../dom.js';

// Unsaved text is kept here while another view is open.
const DRAFT_KEY = 'prompt-draft';

// A textarea turns every line ending into \n, so compare in that form.
const normalise = (text) => text.replace(/\r\n?/g, '\n');

export async function mount(container) {
  let prompt = await get('/prompt');
  let saved = normalise(prompt.text);
  let loaded = null; // the last text put in by a button
  let saving = null;
  let lastShown = 0;

  const draft = sessionStorage.getItem(DRAFT_KEY);
  const restored = draft !== null && draft !== saved;

  const textarea = h('textarea', {
    id: 'prompt-text', class: 'prompt-text', rows: 30, cols: 100, spellcheck: 'false',
    value: restored ? draft : saved, oninput: update,
  });
  const state = h('p', { class: 'prompt-state', role: 'status' });
  const saveButton = h('button', { type: 'submit', class: 'primary' }, 'Save');
  const restoredNotice = h('p', { class: 'prompt-restored', hidden: !restored },
    'Unsaved changes from your last visit were restored. ',
    h('button', { type: 'button', onclick: () => replaceText(saved) }, 'Discard the unsaved changes'));
  const historyBody = h('tbody');
  const oldPrompt = h('section', { class: 'prompt-old', hidden: true });

  function update() {
    const dirty = textarea.value !== saved;
    state.textContent = dirty ? 'There are unsaved changes.' : 'All changes are saved.';
    if (dirty) sessionStorage.setItem(DRAFT_KEY, textarea.value);
    else {
      sessionStorage.removeItem(DRAFT_KEY);
      restoredNotice.hidden = true;
    }
  }

  function replaceText(text) {
    textarea.value = text;
    loaded = textarea.value;
    update();
    textarea.focus();
  }

  // Asks first when text that the user typed would be lost.
  function loadText(text) {
    const typed = textarea.value !== saved && textarea.value !== loaded;
    if (typed && !window.confirm('This replaces your unsaved changes. Do you want to continue?')) return;
    replaceText(text);
  }

  async function save() {
    saveButton.disabled = true;
    await attempt(async () => {
      prompt = await put('/prompt', { text: textarea.value });
      saved = normalise(prompt.text);
      update();
      showHistory();
      toast('The prompt was saved. It is used for pages transcribed from now on.');
    });
    saveButton.disabled = false;
  }

  function showHistory() {
    clear(historyBody).append(...prompt.history.map((entry) => h('tr', { dataset: { promptId: entry.id } },
      h('td', null, formatDate(entry.created_at), entry.id === prompt.id ? ' (in use)' : ''),
      h('td', { class: 'prompt-preview' }, entry.preview),
      h('td', null, h('button', { type: 'button', onclick: (event) => showOld(entry.id, event.currentTarget) },
        'Show the full text')))));
  }

  async function showOld(id, button) {
    const request = ++lastShown;
    button.disabled = true;
    const entry = await attempt(() => get('/prompts/' + id));
    button.disabled = false;
    if (!entry || request !== lastShown) return;
    clear(oldPrompt).append(
      h('h3', null, 'Prompt saved on ' + formatDate(entry.created_at)),
      h('textarea', {
        class: 'prompt-old-text', rows: 20, cols: 100, readonly: true, value: entry.text,
        'aria-label': 'Full text of the chosen prompt',
      }),
      h('p', null,
        h('button', { type: 'button', onclick: () => loadText(entry.text) }, 'Load this text into the editor'), ' ',
        h('button', { type: 'button', onclick: () => { oldPrompt.hidden = true; } }, 'Close'),
        ' Loading does not save it.'));
    oldPrompt.hidden = false;
    oldPrompt.scrollIntoView({ block: 'nearest' });
  }

  container.classList.add('prompt-view');
  container.append(
    h('h1', null, 'Prompt'),
    h('p', null, 'These instructions are sent to the model with every page. '
      + 'A saved change only affects pages that are transcribed afterwards.'),
    restoredNotice,
    h('form', {
      class: 'prompt-form',
      onsubmit: (event) => {
        event.preventDefault();
        saving = save();
      },
    },
      h('p', null, h('label', { for: 'prompt-text' }, 'Instructions for the model')),
      textarea,
      state,
      h('p', { class: 'actions' }, saveButton, ' ',
        h('button', { type: 'button', onclick: () => loadText(prompt.default_text) },
          'Put back the default prompt'))),
    h('p', { class: 'help' },
      'The app highlights and counts the marks for uncertain words, ', h('code', null, '{?word?}'), ' and ',
      h('code', null, '{??}'), ', and it adds the file name and page number to the label ',
      h('code', null, '[Illustration: ...]'), '. If you tell the model to use other marks for uncertain words, '
      + 'also change the pattern in the ', h('a', { href: '#/settings' }, 'settings'), '.'),
    h('section', { class: 'prompt-history' },
      h('h2', null, 'Earlier prompts'),
      h('table', null,
        h('thead', null, h('tr', null,
          h('th', { scope: 'col' }, 'Saved on'),
          h('th', { scope: 'col' }, 'How it begins'),
          h('th', { scope: 'col' }, 'Full text'))),
        historyBody),
      oldPrompt));
  update();
  showHistory();

  // A save that is still running decides whether the draft is kept.
  return () => saving;
}
