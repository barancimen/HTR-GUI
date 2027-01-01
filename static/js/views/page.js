// The page view: one scan on the left, its transcription on the right.

import { get } from '../api.js';
import { attempt, h, toast } from '../dom.js';
import { createImagePanel } from './page/image-panel.js';
import { createTextPanel } from './page/text-panel.js';

export async function mount(container, { params, query }) {
  const [detail, settings] = await Promise.all([get(`/pages/${params.id}`), get('/settings')]);
  const ctx = createContext(params.id, detail, settings);
  const images = createImagePanel(ctx);
  const text = createTextPanel(ctx);

  container.append(h('div', { class: 'page-view' },
    header(ctx),
    h('div', { class: 'page-panels' }, images.element, text.element)));

  function onKeydown(event) {
    if (event.altKey && !event.ctrlKey && !event.metaKey
        && (event.key === 'PageDown' || event.key === 'PageUp')) {
      event.preventDefault();
      const next = event.key === 'PageDown';
      const target = next ? detail.next_page_id : detail.prev_page_id;
      if (target) location.hash = `#/page/${target}`;
      else if (!event.repeat) {
        toast(next ? 'This is the last page of the document.' : 'This is the first page of the document.');
      }
    } else if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 's'
        && !event.defaultPrevented) {
      // The editor handles this key itself when it has the focus.
      event.preventDefault();
      text.saveNow();
    }
  }
  const onPagehide = () => text.saveOnExit();
  document.addEventListener('keydown', onKeydown);
  window.addEventListener('pagehide', onPagehide);

  async function leave() {
    ctx.left = true;
    images.destroy();
    document.removeEventListener('keydown', onKeydown);
    try {
      await text.leave();
    } finally {
      window.removeEventListener('pagehide', onPagehide);
    }
  }

  try {
    await text.start({ versionId: Number(query.get('version')), line: Number(query.get('line')) });
  } catch (error) {
    await leave();
    throw error;
  }
  return leave;
}

// What the parts of the view share: the page's details, and a queue that
// runs actions one after the other, so that their answers cannot overtake
// each other.
function createContext(id, detail, settings) {
  const listeners = [];
  const busy = new Set();
  let last = Promise.resolve();

  const ctx = {
    id,
    detail,
    settings,
    left: false,
    onDetail(listener) { listeners.push(listener); },
    setDetail(next) {
      ctx.detail = next;
      if (!ctx.left) listeners.forEach((listener) => listener(next));
    },

    queue(run) {
      const result = last.then(run);
      last = result.catch(() => {});
      return result;
    },

    // Runs the action of a control, which is disabled meanwhile. A failure
    // is shown as a message.
    async action(control, run) {
      const focused = document.activeElement === control;
      busy.add(control);
      control.disabled = true;
      await attempt(() => ctx.queue(run));
      busy.delete(control);
      if (ctx.left) return;
      control.disabled = false;
      ctx.setDetail(ctx.detail);
      if (focused && document.activeElement === document.body) control.focus();
    },
    isBusy: (control) => busy.has(control),
    setDisabled(control, disabled) { control.disabled = disabled || busy.has(control); },

    // Keeps the version that is shown in the address, so that reloading
    // shows it again.
    setAddress(version) {
      if (ctx.left || !new RegExp(`^#/page/${id}(\\?|$)`).test(location.hash)) return;
      const query = version && !version.is_current ? `?version=${version.id}` : '';
      history.replaceState(null, '', `#/page/${id}${query}`);
    },
  };
  return ctx;
}

function header(ctx) {
  const { document: doc, page_number: number, prev_page_id: previous, next_page_id: next } = ctx.detail;
  const jump = (name, text, filter, none) => {
    const button = h('button', {
      type: 'button',
      class: name,
      onclick: () => ctx.action(button, async () => {
        const { page_id: target } = await get(`/pages/next?after=${ctx.id}&filter=${filter}`);
        if (ctx.left) return;
        if (target) location.hash = `#/page/${target}`;
        else toast(none);
      }),
    }, text);
    return button;
  };
  return h('header', { class: 'page-header' },
    h('a', { class: 'document-link', href: `#/doc/${doc.id}` }, doc.name), ' ',
    h('span', { class: 'page-position' }, `Page ${number} of ${doc.page_count}`), ' ',
    previous && h('a', { class: 'previous-page', href: `#/page/${previous}` }, 'Previous page'), ' ',
    next && h('a', { class: 'next-page', href: `#/page/${next}` }, 'Next page'), ' ',
    jump('next-review', 'Next page to review', 'review', 'There is no other page to review.'), ' ',
    jump('next-uncertain', 'Next page with uncertain marks', 'uncertain',
      'There is no other page with uncertain marks.'));
}
