// Details that are only looked at now and then: how a version was made, and
// which example pages would be sent now.

import { get } from '../../api.js';
import { attempt, clear, formatPercent, h } from '../../dom.js';
import { pageLabel, shortDate } from './labels.js';

const USAGE = [
  ['prompt_tokens', 'sent'],
  ['cached_tokens', 'of them from the cache'],
  ['thinking_tokens', 'for thinking'],
  ['output_tokens', 'received'],
  ['total_tokens', 'in total'],
];

const pageLink = (id, text) => h('a', { href: `#/page/${id}` }, text);

export function createVersionInfo(ctx) {
  const body = h('div');
  const element = h('details', { class: 'version-info', ontoggle: render },
    h('summary', null, 'About this version'), body);
  let version = null;
  let drawn = '';

  function render() {
    element.hidden = !version;
    if (!version || !element.open) return;
    // The text does not appear here, so most saves change nothing.
    const { text, original_text: original, ...rest } = version;
    const state = JSON.stringify(rest);
    if (state === drawn) return;
    drawn = state;

    const rows = [
      ['Made by', version.source === 'model' ? `the model ${version.model}` : 'hand'],
      ['Created', shortDate(version.created_at)],
      ['Last changed', shortDate(version.updated_at)],
    ];
    if (version.cer !== null) {
      rows.push(['Error rate against the corrected text', formatPercent(version.cer)]);
    }
    if (version.usage) {
      rows.push(['Tokens', USAGE.filter(([key]) => version.usage[key] !== undefined)
        .map(([key, words]) => `${version.usage[key].toLocaleString('en-GB')} ${words}`).join(', ')]);
    }
    if (version.source === 'model') rows.push(['Example pages sent with it', exampleLinks()]);

    const used = version.params?.preprocess;
    clear(body).append(
      h('dl', null, rows.map(([name, value]) => [h('dt', null, name), h('dd', null, value)])),
      ...(version.prompt_text ? [h('details', { class: 'version-prompt' },
        h('summary', null, 'The prompt that was used'), h('pre', null, version.prompt_text))] : []),
      ...(used ? [h('details', { class: 'version-image-settings' },
        h('summary', null, 'The image settings that were used'),
        h('dl', null, ctx.settings.preprocess_spec.filter(({ key }) => key in used).map(
          ({ key, label }) => [h('dt', null, label), h('dd', null, settingText(used[key]))])))] : []));
  }

  const settingText = (value) => (typeof value === 'boolean' ? (value ? 'yes' : 'no') : value);

  function exampleLinks() {
    if (!version.example_page_ids.length) return 'none';
    return h('ul', null, version.example_page_ids.map((id) => {
      const link = pageLink(id, `Page with the number ${id}`);
      get(`/pages/${id}`).then(
        (page) => { link.textContent = pageLabel(page.document_name, page.page_number); },
        () => { /* the link keeps its number */ });
      return h('li', null, link);
    }));
  }

  return { element, setVersion(next) { version = next; render(); } };
}

export function createExamplesInfo(ctx) {
  const body = h('div');
  const element = h('details', {
    class: 'examples-info',
    ontoggle() { if (element.open) attempt(load); },
  }, h('summary', null, 'Examples that would be sent now'), body);

  async function load() {
    const { examples, available, max_examples: most } = await get(`/pages/${ctx.id}/examples`);
    clear(body).append(h('p', null, available === 0
      ? 'There are no other corrected pages to use as examples yet.'
      : `Example pages available: ${available}. At most ${most} are sent with this page.`));
    if (examples.length) {
      body.append(h('ul', null, examples.map((example) => h('li', null,
        pageLink(example.page_id, pageLabel(example.document_name, example.page_number)),
        example.style ? `, style "${example.style}"` : ''))));
    }
  }

  return { element };
}
