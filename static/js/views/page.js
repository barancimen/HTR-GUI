// The page view: one scan on the left, its transcription on the right.

import { get } from '../api.js';
import { attempt, h, toast } from '../dom.js';
import { continueAddress, pageAddress, rememberPlace } from '../place.js';
import { createDocumentSelect } from './document-select.js';
import { createImagePanel } from './page/image-panel.js';
import { createTextPanel } from './page/text-panel.js';

// A second press of Ctrl+Enter that comes this soon was meant for the page
// before, and would mark this one as corrected before anyone has read it.
const READING_TIME = 700;

export async function mount(container, { params, query }) {
  const [detail, settings, documents] = await Promise.all([
    get(`/pages/${params.id}`), get('/settings'), get('/documents')]);
  rememberPlace(detail.document.id, detail.page_number);
  if (container.isConnected) {
    document.title = `Page ${detail.page_number} of ${detail.document.name} - Handwriting transcription`;
  }
  const ctx = createContext(params.id, detail, settings);
  const images = createImagePanel(ctx);
  const text = createTextPanel(ctx);
  const head = createHeader(ctx, documents, text);

  container.append(h('div', { class: 'page-view' },
    head.element,
    h('div', { class: 'page-panels' }, images.element, text.element)));

  let opened = Infinity; // when the text was shown

  // These keys mean something else to the editor, so they are taken first.
  function onKeydownFirst(event) {
    const command = event.ctrlKey || event.metaKey;
    let run = null;
    if (command && !event.altKey && !event.shiftKey && event.key === 'Enter') {
      run = () => {
        if (performance.now() - opened >= READING_TIME) head.correctedNext.click();
      };
    } else if (event.altKey && !command && !event.shiftKey && event.code === 'KeyG') {
      run = () => head.pageNumber.focus();
    }
    if (!run) return;
    event.preventDefault();
    event.stopPropagation();
    if (!event.repeat) run();
  }

  function onKeydown(event) {
    if (event.altKey && !event.ctrlKey && !event.metaKey
        && (event.key === 'PageDown' || event.key === 'PageUp')) {
      event.preventDefault();
      const next = event.key === 'PageDown';
      if (event.shiftKey) {
        if (next && !event.repeat) head.nextReview.click();
        return;
      }
      const target = next ? detail.next_page_id : detail.prev_page_id;
      if (target) location.hash = `#/page/${target}`;
      else if (!event.repeat) {
        toast(next ? 'This is the last page of the last document.'
          : 'This is the first page of the first document.');
      }
    } else if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 's'
        && !event.defaultPrevented) {
      // The editor handles this key itself when it has the focus.
      event.preventDefault();
      text.saveNow();
    }
  }
  const onPagehide = () => text.saveOnExit();
  // The browser asks before it closes the tab.
  const onBeforeunload = (event) => { if (text.hasUnsavedText()) event.preventDefault(); };
  document.addEventListener('keydown', onKeydownFirst, true);
  document.addEventListener('keydown', onKeydown);
  window.addEventListener('pagehide', onPagehide);
  window.addEventListener('beforeunload', onBeforeunload);

  async function leave() {
    ctx.left = true;
    images.destroy();
    document.removeEventListener('keydown', onKeydownFirst, true);
    document.removeEventListener('keydown', onKeydown);
    try {
      await text.leave();
    } finally {
      window.removeEventListener('pagehide', onPagehide);
      window.removeEventListener('beforeunload', onBeforeunload);
    }
  }

  try {
    await text.start({ versionId: Number(query.get('version')), line: Number(query.get('line')) });
    opened = performance.now();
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

// The line above the panels: where this page is, and the ways to another.
function createHeader(ctx, documents, text) {
  const { document: doc, page_number: number, prev_page_id: previous, next_page_id: next } = ctx.detail;

  async function goToNext(filter, none) {
    const { page_id: target } = await get(`/pages/next?after=${ctx.id}&filter=${filter}`);
    if (ctx.left) return;
    if (target) location.hash = `#/page/${target}`;
    else toast(none);
  }
  const button = (name, label, title, run) => {
    const node = h('button', {
      type: 'button', class: name, title, onclick: () => ctx.action(node, run),
    }, label);
    return node;
  };
  const correctedNext = button('corrected-next primary', 'Corrected and next',
    'Mark this page as corrected and go to the next page to review (Ctrl+Enter)', async () => {
      if (await text.markCorrected()) {
        await goToNext('review', 'This page is marked as corrected. There is no other page to review.');
      }
    });
  const nextReview = button('next-review', 'Next to review',
    'Go to the next page that is transcribed but not corrected (Alt+Shift+Page Down)',
    () => goToNext('review', 'There is no other page to review.'));
  const nextUncertain = button('next-uncertain', 'Next uncertain',
    'Go to the next page with uncertain marks',
    () => goToNext('uncertain', 'There is no other page with uncertain marks.'));

  const pageNumber = h('input', {
    class: 'page-number', type: 'text', inputmode: 'numeric', size: 4, autocomplete: 'off',
    value: String(number), title: 'Type a page number and press Enter (Alt+G)',
    onfocus: () => pageNumber.select(),
    onblur: () => { pageNumber.value = String(number); },
  });
  const position = h('form', {
    class: 'page-position',
    onsubmit(event) {
      event.preventDefault();
      const typed = Number.parseInt(pageNumber.value, 10);
      const wanted = Math.min(Math.max(typed, 1), doc.page_count);
      if (wanted !== number && Number.isFinite(typed)) location.hash = pageAddress(doc.id, wanted);
      else pageNumber.select();
    },
  }, h('label', null, 'Page ', pageNumber), h('span', { class: 'page-count' }, ` of ${doc.page_count}`));

  const element = h('header', { class: 'page-header' },
    createDocumentSelect(documents, doc.id, continueAddress),
    h('a', { class: 'document-link', href: `#/doc/${doc.id}`, title: 'The list of pages of this document' },
      'All pages'),
    position,
    previous && h('a', {
      class: 'previous-page', href: `#/page/${previous}`, title: 'Previous page (Alt+Page Up)',
    }, 'Previous'),
    next && h('a', {
      class: 'next-page', href: `#/page/${next}`, title: 'Next page (Alt+Page Down)',
    }, 'Next'),
    h('span', { class: 'page-jumps' }, correctedNext, nextReview, nextUncertain));
  return { element, correctedNext, nextReview, pageNumber };
}
