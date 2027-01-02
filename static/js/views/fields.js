// Form controls built from the entries of a settings list.

import { h } from '../dom.js';

// Builds the control for one entry and returns
//   { key, node, read(), draft(), write(value) }
// read() returns the value in the type the server expects and throws an
// Error with a readable message when the control holds something else.
// draft() returns what the control holds even when read() would refuse it,
// and undefined when a number field holds no number.
// With slider, numbers get a range input next to the number input, and
// read() also refuses an empty value or one outside the range.
export function createField(entry, { value, defaultValue, idPrefix = 'setting', slider = false }) {
  const id = `${idPrefix}-${entry.key}`;
  const helpId = entry.help ? id + '-help' : null;
  const defaultNote = h('span', { class: 'field-default' });
  const control = makeControl(entry, { id, 'aria-describedby': helpId, name: entry.key }, slider);

  function showDefault() {
    let same = false;
    try { same = control.read() === defaultValue; } catch (error) { /* not a valid value yet */ }
    defaultNote.hidden = same;
    defaultNote.textContent = ` The default is ${describe(entry, defaultValue)}.`;
  }

  function write(next) {
    control.write(next);
    showDefault();
  }

  const label = h('label', { for: id }, entry.label);
  const node = h('div', { class: 'field field-' + entry.type, dataset: { key: entry.key } },
    label, h('div', { class: 'field-control' }, control.nodes, defaultNote),
    helpId && h('p', { id: helpId, class: 'help' }, entry.help));
  node.addEventListener('input', showDefault);
  write(value);
  return { key: entry.key, node, read: control.read, draft: control.draft ?? control.read, write };
}

function makeControl(entry, attrs, slider) {
  if (entry.type === 'bool') {
    const input = h('input', { ...attrs, type: 'checkbox' });
    return { nodes: [input], read: () => input.checked, write: (value) => { input.checked = value; } };
  }
  if (entry.type === 'choice') {
    const select = h('select', attrs, entry.choices.map((choice) =>
      h('option', { value: String(choice) }, choiceName(choice))));
    return {
      nodes: [select],
      read: () => entry.choices[select.selectedIndex],
      write: (value) => { select.selectedIndex = entry.choices.indexOf(value); },
    };
  }
  if (entry.type === 'int' || entry.type === 'float') return makeNumber(entry, attrs, slider);
  const input = h('input', { ...attrs, type: 'text', size: 50, spellcheck: 'false', autocomplete: 'off' });
  return { nodes: [input], read: () => input.value, write: (value) => { input.value = value; } };
}

function makeNumber(entry, attrs, slider) {
  const limits = { min: entry.min, max: entry.max, step: entry.step };
  const input = h('input', { ...attrs, ...limits, type: 'number' });
  const range = slider && h('input', { ...limits, type: 'range', 'aria-label': entry.label });
  if (range) {
    range.addEventListener('input', () => { input.value = range.value; });
    input.addEventListener('input', () => { if (input.value !== '') range.value = input.value; });
  }
  const draft = () => {
    if (input.validity.badInput) return undefined;
    return input.value === '' ? null : Number(input.value);
  };
  return {
    draft,
    nodes: range ? [range, ' ', input] : [input],
    read() {
      const value = draft();
      if (value === undefined) throw new Error(`"${entry.label}" must be a number.`);
      if (slider && (value === null || value < entry.min || value > entry.max)) {
        throw new Error(`"${entry.label}" must be a number between ${entry.min} and ${entry.max}.`);
      }
      return value;
    },
    write(value) {
      input.value = value === null ? '' : value;
      if (range && value !== null) range.value = value;
    },
  };
}

function choiceName(choice) {
  return choice === '' ? 'Model default' : String(choice).replaceAll('_', ' ');
}

function describe(entry, value) {
  if (entry.type === 'bool') return value ? 'on' : 'off';
  if (entry.type === 'choice') return choiceName(value);
  return value === null || value === '' ? 'empty' : String(value);
}
