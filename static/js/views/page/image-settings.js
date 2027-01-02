// The controls that decide how the scan is prepared, with a live preview.

import { get, patch, put } from '../../api.js';
import { debounce, h, toast } from '../../dom.js';

const PREVIEW_DELAY = 250;

// The values that differ from those in base.
const difference = (values, base) => Object.fromEntries(
  Object.entries(values).filter(([key, value]) => value !== base[key]));

// onPreview is called when changed values should be shown, onReset when the
// controls went back to the saved values.
export function createImageSettings(ctx, { onPreview, onReset }) {
  const spec = ctx.settings.preprocess_spec;
  let saved = ctx.detail.preprocess.effective;
  let values = { ...saved };
  const controls = new Map();
  const preview = debounce(() => onPreview(), PREVIEW_DELAY);

  const changes = () => difference(values, saved);
  const hasChanges = () => Object.keys(changes()).length > 0;

  function change(key, value) {
    values[key] = value;
    render();
    preview();
  }

  function control(entry) {
    const { key, type } = entry;
    const id = `image-setting-${key}`;
    if (type === 'bool') {
      const input = h('input', { type: 'checkbox', id, onchange: () => change(key, input.checked) });
      controls.set(key, (value) => { input.checked = value; });
      return h('div', { class: 'image-setting' }, input, ' ', h('label', { for: id }, entry.label));
    }
    const label = h('label', { for: id }, entry.label);
    if (type === 'choice') {
      const select = h('select', { id, onchange: () => change(key, entry.choices[select.selectedIndex]) },
        entry.choices.map((choice) => h('option', { value: String(choice) }, String(choice))));
      controls.set(key, (value) => { select.value = String(value); });
      return h('div', { class: 'image-setting' }, label, ' ', select);
    }

    const limits = { min: entry.min, max: entry.max, step: entry.step };
    // Returns null while the field holds no usable number.
    const read = (input) => {
      const number = input.valueAsNumber;
      if (!Number.isFinite(number)) return null;
      return type === 'int' ? Math.round(number) : number;
    };
    const range = h('input', {
      type: 'range', ...limits, 'aria-label': entry.label,
      oninput() { number.value = range.value; change(key, read(range)); },
    });
    const number = h('input', {
      type: 'number', id, ...limits,
      oninput() {
        const value = read(number);
        if (value === null || value < entry.min || value > entry.max) return;
        range.value = value;
        change(key, value);
      },
      // Leaving the field puts a number in it that can be used.
      onchange() {
        const value = read(number);
        const allowed = value === null ? values[key] : Math.min(Math.max(value, entry.min), entry.max);
        number.value = allowed;
        range.value = allowed;
        if (allowed !== values[key]) change(key, allowed);
      },
    });
    controls.set(key, (value) => { range.value = value; number.value = value; });
    return h('div', { class: 'image-setting' }, label, ' ', range, ' ', number);
  }

  const fields = h('fieldset', null,
    h('legend', null, 'How the scan is prepared before it is sent'), spec.map(control));
  const origin = h('p', { class: 'image-settings-origin' });
  const notice = h('p', { class: 'image-settings-unsaved', role: 'status' });

  function fillControls() {
    for (const [key, set] of controls) set(values[key]);
    render();
  }

  function load(unsaved) {
    preview.cancel();
    saved = ctx.detail.preprocess.effective;
    values = { ...saved, ...unsaved };
    fillControls();
  }

  // Takes over new saved values. Changes that are not saved stay, apart from
  // the one for the given key.
  function rebase(key) {
    const unsaved = changes();
    delete unsaved[key];
    load(unsaved);
  }

  function reset() {
    load({});
    onReset();
  }

  function originText() {
    const { page, document, global } = ctx.detail.preprocess;
    const names = (keys) => spec.filter((entry) => entry.key in keys)
      .map((entry) => `"${entry.label}"`).join(', ');
    const rest = document
      ? `the document's settings for ${names(document)}, and the defaults for everything else`
      : 'the defaults';
    return page
      ? `This page has its own settings for ${names(page)}. Its other values come from ${rest}.`
      : `The values of this page come from ${rest}.`;
  }

  function saveButton(name, text, save) {
    const button = h('button', {
      type: 'button',
      class: name,
      onclick: () => ctx.action(button, async () => {
        preview.flush();
        fields.disabled = true;
        try {
          const message = await save();
          ctx.setDetail(await get(`/pages/${ctx.id}`));
          reset();
          toast(message);
        } finally {
          fields.disabled = false;
        }
      }),
    }, text);
    return button;
  }

  // The values for more pages than this one. A page that was turned on its own
  // must not turn the others, so the rotation only counts when it was changed
  // here. Otherwise the one in base stays.
  const valuesForAll = (base) => (
    'rotate' in changes() ? values : { ...values, rotate: base.rotate });

  const savePage = saveButton('save-page-settings', 'Save for this page', async () => {
    const { document, global } = ctx.detail.preprocess;
    await patch(`/pages/${ctx.id}`, { preprocess: difference(values, { ...global, ...document }) });
    return 'The image settings are saved for this page.';
  });
  const saveDocument = saveButton('save-document-settings', 'Save for the whole document', async () => {
    const { page, document, global } = ctx.detail.preprocess;
    const turned = 'rotate' in changes();
    await patch(`/documents/${ctx.detail.document.id}`,
      { preprocess: difference(valuesForAll({ ...global, ...document }), global) });
    const own = !turned && page && 'rotate' in page ? { rotate: page.rotate } : null;
    await patch(`/pages/${ctx.id}`, { preprocess: own });
    return 'The image settings are saved for the whole document. Pages with their own settings keep them.';
  });
  const saveDefault = saveButton('save-default-settings', 'Save as the default for all documents', async () => {
    await put('/settings', { preprocess: valuesForAll(ctx.detail.preprocess.global) });
    return 'The image settings are saved as the default. Documents and pages with their own '
      + 'settings keep them.';
  });
  const removePage = saveButton('remove-page-settings', "Remove this page's own settings", async () => {
    await patch(`/pages/${ctx.id}`, { preprocess: null });
    return 'This page no longer has its own image settings.';
  });
  const undo = h('button', { type: 'button', class: 'undo-settings', onclick: reset }, 'Undo the changes');

  function render() {
    origin.textContent = originText();
    const changed = hasChanges();
    notice.textContent = changed
      ? 'You have changed values that are not saved. The image shows a preview of them.' : '';
    ctx.setDisabled(undo, !changed);
    ctx.setDisabled(removePage, !ctx.detail.preprocess.page);
  }

  const element = h('div', { class: 'image-settings' },
    origin,
    notice,
    h('div', { class: 'image-settings-buttons' },
      [savePage, saveDocument, saveDefault, removePage, undo].map((button) => [button, ' '])),
    h('p', { class: 'hint' }, 'Documents and pages with their own settings keep them when you '
      + 'change the default, and pages with their own settings keep them when you change the document.'),
    fields);

  fillControls();
  ctx.onDetail(render);
  return {
    element,
    rebase,
    value: (key) => values[key],
    changedValues: () => (hasChanges() ? changes() : null),
    destroy: () => preview.cancel(),
  };
}
