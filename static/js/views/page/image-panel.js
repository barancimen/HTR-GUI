// The left side of the page view: the scan, with zoom, rotation and the
// settings that prepare it for the model.

import { get, imageUrl, patch } from '../../api.js';
import { h } from '../../dom.js';
import { createImageSettings } from './image-settings.js';
import { recall, remember } from '../../storage.js';

const ZOOM_STEP = 1.25;
const MIN_ZOOM = 0.25;
const MAX_ZOOM = 8;

// A short text that changes whenever the image does, because the browser
// keeps images for an hour.
function cacheKey(detail, settings) {
  const source = JSON.stringify([detail.preprocess.effective, settings.values.pdf_dpi]);
  let hash = 5381;
  for (const char of source) hash = (hash * 33 + char.charCodeAt(0)) >>> 0;
  return hash.toString(36);
}

export function createImagePanel(ctx) {
  const element = h('section', { class: 'image-panel', 'aria-label': 'Scan' });
  if (ctx.detail.missing) {
    element.append(h('p', { class: 'image-missing' },
      `The scan of this page is missing. Put the file ${ctx.detail.source_file} back into `
      + 'the scans folder and scan the folder again on the documents page.'));
    return { element, destroy() {} };
  }

  let variant = recall('htr.image') === 'original' ? 'original' : 'processed';
  // The zoom is a share of the panel's width, or it follows the size of the
  // panel so that the whole page stays in view.
  let wholePage = recall('htr.zoom') === 'page';
  let zoom = Math.min(Math.max(Number(recall('htr.zoom')) || 1, MIN_ZOOM), MAX_ZOOM);
  let preloaded = false;

  const image = h('img', { alt: 'Scan of this page', draggable: 'false' });
  const scroll = h('div', { class: 'image-scroll' }, image);
  const failure = h('p', { class: 'image-error error', hidden: true });
  const zoomLevel = h('span', { class: 'zoom-level' });
  const choices = [
    ['processed', 'Processed', 'The scan as it is sent to the model'],
    ['original', 'Original', 'The scan as it is in the file'],
  ].map(([value, text, title]) => {
    const input = h('input', {
      type: 'radio', name: 'image-variant', value, checked: value === variant,
      onchange() { remember('htr.image', value); show(value); },
    });
    return { input, label: h('label', { title }, input, ' ', text) };
  });

  const settings = createImageSettings(ctx, { onPreview: () => show('processed'), onReset: () => show(variant) });

  function show(next) {
    variant = next;
    for (const { input } of choices) input.checked = input.value === variant;
    const url = imageUrl(ctx.id, variant, settings.changedValues(), cacheKey(ctx.detail, ctx.settings));
    if (image.getAttribute('src') !== url) image.src = url;
  }

  image.addEventListener('load', () => {
    failure.hidden = true;
    image.hidden = false;
    applyZoom();
    if (!preloaded) { preloaded = true; preloadNext(); }
  });
  image.addEventListener('error', () => {
    failure.textContent = 'The image could not be shown. The file may be damaged, or the server '
      + 'cannot be reached.';
    failure.hidden = false;
    image.hidden = true;
  });

  // Has the next page's image ready, because preparing one takes a moment.
  async function preloadNext() {
    if (!ctx.detail.next_page_id) return;
    try {
      const next = await get(`/pages/${ctx.detail.next_page_id}`);
      if (ctx.left || next.missing) return;
      new Image().src = imageUrl(next.id, variant, null, cacheKey(next, ctx.settings));
    } catch (error) { /* only a head start */ }
  }

  // Zooms and keeps the given point of the panel in place.
  function setZoom(next, x = scroll.clientWidth / 2, y = scroll.clientHeight / 2) {
    const value = Math.min(Math.max(next, MIN_ZOOM), MAX_ZOOM);
    const left = (scroll.scrollLeft + x) / (image.clientWidth || 1);
    const top = (scroll.scrollTop + y) / (image.clientHeight || 1);
    zoom = value;
    wholePage = false;
    remember('htr.zoom', String(zoom));
    applyZoom();
    scroll.scrollLeft = left * image.clientWidth - x;
    scroll.scrollTop = top * image.clientHeight - y;
  }

  function showWholePage() {
    wholePage = true;
    remember('htr.zoom', 'page');
    applyZoom();
  }

  // The zoom at which the page is as tall as the panel, and never wider.
  // One pixel is left over, so that rounding cannot bring up a scroll bar.
  function wholePageZoom() {
    const { naturalWidth: width, naturalHeight: height } = image;
    if (!width || !height || !scroll.clientWidth) return zoom;
    return Math.min(1, ((scroll.clientHeight - 1) * width) / (scroll.clientWidth * height));
  }

  function applyZoom() {
    if (wholePage) zoom = wholePageZoom();
    image.style.width = `${zoom * 100}%`;
    zoomLevel.textContent = `${Math.round(zoom * 100)}%`;
    fitPage.setAttribute('aria-pressed', String(wholePage));
  }

  const resized = new ResizeObserver(() => { if (wholePage) applyZoom(); });
  resized.observe(scroll);

  scroll.addEventListener('wheel', (event) => {
    if (!event.ctrlKey) return;
    event.preventDefault();
    const box = scroll.getBoundingClientRect();
    setZoom(zoom * Math.exp(-event.deltaY / 400), event.clientX - box.left, event.clientY - box.top);
  }, { passive: false });

  // Dragging moves the image. The text keeps the keyboard focus.
  image.addEventListener('mousedown', (event) => event.preventDefault());
  image.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || event.pointerType === 'touch') return;
    image.setPointerCapture(event.pointerId);
    const start = {
      x: event.clientX, y: event.clientY, left: scroll.scrollLeft, top: scroll.scrollTop,
    };
    const move = (moved) => {
      scroll.scrollLeft = start.left - (moved.clientX - start.x);
      scroll.scrollTop = start.top - (moved.clientY - start.y);
    };
    image.addEventListener('pointermove', move);
    image.addEventListener('lostpointercapture',
      () => image.removeEventListener('pointermove', move), { once: true });
  });

  async function rotate(degrees) {
    const { page, document, global } = ctx.detail.preprocess;
    const inherited = { ...global, ...document };
    const own = { ...page, rotate: (settings.value('rotate') + degrees) % 360 };
    if (own.rotate === inherited.rotate) delete own.rotate;
    ctx.setDetail(await patch(`/pages/${ctx.id}`, { preprocess: own }));
    settings.rebase('rotate');
    show(variant);
  }

  // The buttons show a sign or one word, and say what they do when pointed at.
  const button = (name, text, title, onclick) =>
    h('button', { type: 'button', class: name, title, 'aria-label': title, onclick }, text);
  const rotateButton = (name, text, title, degrees) => {
    const node = button(name, text, title, () => ctx.action(node, () => rotate(degrees)));
    return node;
  };
  const fitPage = button('zoom-page', 'Page', 'Show the whole page', showWholePage);
  const extras = h('div', { class: 'panel-extras', hidden: true }, settings.element);
  const settingsButton = button('image-settings-button', 'Settings', 'Image settings', () => {
    extras.hidden = !extras.hidden;
    settingsButton.setAttribute('aria-expanded', String(!extras.hidden));
  });
  settingsButton.setAttribute('aria-expanded', 'false');

  element.append(
    h('div', { class: 'image-toolbar' },
      h('span', { class: 'image-choice', role: 'radiogroup', 'aria-label': 'Image to show' },
        choices.map(({ label }) => label)),
      h('span', { class: 'tool-group' },
        button('zoom-out', '\u2212', 'Zoom out', () => setZoom(zoom / ZOOM_STEP)),
        zoomLevel,
        button('zoom-in', '+', 'Zoom in', () => setZoom(zoom * ZOOM_STEP)),
        button('zoom-fit', 'Width', 'Fit to the width of the panel', () => setZoom(1)),
        fitPage),
      h('span', { class: 'tool-group' },
        rotateButton('rotate-left', '\u21ba', 'Rotate left', 270),
        rotateButton('rotate-right', '\u21bb', 'Rotate right', 90)),
      settingsButton),
    failure,
    scroll,
    extras);

  applyZoom();
  show(variant);
  return {
    element,
    destroy() {
      resized.disconnect();
      settings.destroy();
    },
  };
}
