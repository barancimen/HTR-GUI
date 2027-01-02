// The choice between transcribing now and sending a batch. It is remembered,
// and shared by the list of documents and the page of one document.

import { h } from './dom.js';
import { recall, remember } from './storage.js';

export function createBatchChoice(onChange = () => {}) {
  const input = h('input', {
    type: 'checkbox', checked: recall('htr.batch') === 'yes',
    onchange() { remember('htr.batch', input.checked ? 'yes' : null); onChange(); },
  });
  return {
    element: h('label', {
      class: 'batch-choice',
      title: 'Google charges half the price for a batch. The answers usually come within a day, and after two days at the latest.',
    }, input, ' As a batch, at half price'),
    chosen: () => input.checked,
  };
}
