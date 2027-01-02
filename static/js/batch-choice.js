// The choice between transcribing now and sending a batch. It is remembered,
// and shared by every view that sends several pages.

import { h } from './dom.js';
import { recall, remember } from './storage.js';

const ASK_ABOVE = 20; // pages that are sent without a question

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
    // Asks before many pages are sent, because that costs money.
    confirm(pages, { noun = 'page', always = false } = {}) {
      if (pages <= ASK_ABOVE && !always) return true;
      return window.confirm(`This sends ${pages} ${pages === 1 ? noun : noun + 's'} to the model, `
        + (input.checked ? 'as a batch at half price.' : 'now and at the normal price.') + ' Do you want to start?');
    },
  };
}
