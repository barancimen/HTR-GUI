// Compares two versions of a page.

import { get, query } from '../../api.js';
import { clear, formatPercent, h } from '../../dom.js';

const TAGS = { delete: 'del', insert: 'ins' };

// onShow(element) puts the result in place of the editor and onClose brings
// the editor back.
export function createDiff(ctx, { flush, onShow, onClose }) {
  // True once the user has picked something, so the defaults stop applying.
  let chosen = false;
  let shown = null;

  const select = () => h('select', { onchange() { chosen = true; } });
  const first = select();
  const second = select();
  const button = h('button', {
    type: 'button',
    class: 'show-differences',
    onclick: () => ctx.action(button, async () => {
      await flush();
      const [a, b] = [first.value, second.value];
      const result = await get('/diff' + query({ a, b }));
      if (!ctx.left) onShow(resultView(result));
    }),
  }, 'Show differences');

  const element = h('details', { class: 'differences' },
    h('summary', null, 'Differences between versions'),
    h('label', { class: 'diff-first' }, 'From ', first), ' ',
    h('label', { class: 'diff-second' }, 'to ', second), ' ',
    button);

  function resultView({ ops, a_label: a, b_label: b, cer }) {
    const same = ops.every((op) => op.op === 'equal');
    return h('div', { class: 'diff-view' },
      h('p', { class: 'diff-summary' }, same
        ? `${a} and ${b} have the same text.`
        : `These are the changes from ${a} to ${b}. Measured against ${b}, `
          + `the character error rate of ${a} is ${formatPercent(cer)}.`),
      h('button', { type: 'button', class: 'close-diff', onclick: onClose }, 'Back to editing'),
      h('div', { class: 'diff', tabindex: '0' },
        ops.map(({ op, text }) => (TAGS[op] ? h(TAGS[op], null, text) : text))));
  }

  function options() {
    return ctx.detail.versions.flatMap((version) => [
      { value: String(version.id), text: `Version ${version.number}` },
      ...(version.edited
        ? [{ value: `${version.id}:original`, text: `Version ${version.number} before editing` }] : []),
    ]);
  }

  function defaults() {
    const { versions } = ctx.detail;
    const index = versions.findIndex((version) => version.id === shown);
    if (index < 0) return ['', ''];
    const version = versions[index];
    // On a corrected page, other versions are measured against the corrected one.
    const current = versions.find((item) => item.is_current);
    if (ctx.detail.status === 'corrected' && version !== current) {
      return [String(version.id), String(current.id)];
    }
    const other = versions[index - 1] ?? versions[index + 1];
    return [version.edited ? `${version.id}:original` : String(other?.id ?? ''), String(version.id)];
  }

  function render() {
    const list = options();
    element.hidden = list.length < 2;
    const [a, b] = defaults();
    const fill = (node, fallback) => {
      const keep = chosen && list.some((option) => option.value === node.value);
      const value = keep ? node.value : fallback;
      clear(node).append(...list.map((option) => h('option', { value: option.value }, option.text)));
      node.value = value;
    };
    fill(first, a);
    fill(second, b);
  }

  ctx.onDetail(render);
  return {
    element,
    setVersion(versionId) {
      if (versionId !== shown) chosen = false;
      shown = versionId;
      render();
    },
  };
}
