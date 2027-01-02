// Details that are only looked at now and then: how a version was made, and
// which example pages would be sent now.

import { get } from '../../api.js';
import { attempt, clear, formatPercent, h, shortDate } from '../../dom.js';
import { pageLabel } from './labels.js';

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
  let drawn = null; // the id of the version whose details are shown
  const changed = h('span');
  const errorRate = h('dd');
  const errorRateName = h('dt', null, 'Error rate against the corrected text');

  function render() {
    element.hidden = !version;
    if (!version || !element.open) return;
    // These change while the user types. The rest stays as it is, so that a
    // section that was opened stays open.
    changed.textContent = shortDate(version.updated_at);
    errorRate.textContent = formatPercent(version.cer);
    errorRate.hidden = version.cer === null;
    errorRateName.hidden = errorRate.hidden;
    if (version.id === drawn) return;
    drawn = version.id;

    const rows = [
      ['Made by', version.source === 'model' ? `the model ${version.model}` : 'hand'],
      ['Created', shortDate(version.created_at)],
      ['Last changed', changed],
    ];
    if (version.usage) {
      rows.push(['Tokens', USAGE.filter(([key]) => version.usage[key] !== undefined)
        .map(([key, words]) => `${version.usage[key].toLocaleString('en-GB')} ${words}`).join(', ')]);
    }
    if (version.source === 'model') rows.push(['Example pages sent with it', exampleLinks()]);

    const used = version.params?.preprocess;
    clear(body).append(
      h('dl', null, rows.map(([name, value]) => [h('dt', null, name), h('dd', null, value)]),
        errorRateName, errorRate),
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
