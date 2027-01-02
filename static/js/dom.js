// Small helpers for building the page without a framework.

// h('button', { class: 'primary', onclick: save, disabled: busy }, 'Save')
// Attribute rules: "class" and "for" are set as attributes, "dataset" takes
// an object, names that start with "on" become event listeners, true and
// false add or leave out boolean attributes, and "value" and "checked" are
// set as properties. Children may be strings, numbers, nodes, arrays or
// null.
export function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name === 'dataset') Object.assign(node.dataset, value);
    else if (name.startsWith('on') && typeof value === 'function') {
      node.addEventListener(name.slice(2).toLowerCase(), value);
    } else if (name === 'value' || name === 'checked' || name === 'selected') {
      node[name] = value;
    } else if (value === true) node.setAttribute(name, '');
    else node.setAttribute(name, value);
  }
  append(node, children);
  return node;
}

function append(node, child) {
  if (child === null || child === undefined || child === false) return;
  if (Array.isArray(child)) child.forEach((item) => append(node, item));
  else if (child instanceof Node) node.appendChild(child);
  else node.appendChild(document.createTextNode(String(child)));
}

export function clear(node) {
  node.replaceChildren();
  return node;
}

// Shows a short message in the corner. kind is "info" or "error". Errors
// stay until they are closed, other messages disappear after a few seconds.
// A message that is already there is replaced, so it is never shown twice.
export function toast(message, kind = 'info') {
  const area = document.getElementById('app-messages');
  const isError = kind === 'error';
  const item = h('div', { class: 'message message-' + kind },
    h('span', { class: 'message-text' }, message),
    isError && h('button', {
      type: 'button', class: 'message-close', title: 'Close', 'aria-label': 'Close this message',
      onclick: () => item.remove(),
    }, '\u00d7'));
  for (const shown of [...area.children]) {
    if (shown.className === item.className && shown.textContent === item.textContent) shown.remove();
  }
  area.appendChild(item);
  if (!isError) setTimeout(() => item.remove(), 4000);
}

// Runs an async action and reports a failure as an error message.
// Returns the action's result, or undefined when it failed.
export async function attempt(action) {
  try {
    return await action();
  } catch (error) {
    toast(error.message || String(error), 'error');
    return undefined;
  }
}

// Returns a function that calls fn once, `wait` milliseconds after the last
// call. The returned function has flush() to run a pending call at once and
// cancel() to drop it.
export function debounce(fn, wait) {
  let timer = null;
  let pending = null;
  const run = () => {
    timer = null;
    const args = pending;
    pending = null;
    return fn(...args);
  };
  const debounced = (...args) => {
    pending = args;
    clearTimeout(timer);
    timer = setTimeout(run, wait);
  };
  debounced.flush = () => {
    if (timer === null) return undefined;
    clearTimeout(timer);
    return run();
  };
  debounced.cancel = () => {
    clearTimeout(timer);
    timer = null;
    pending = null;
  };
  return debounced;
}

// "2026-11-20T09:30:00+00:00" becomes "20 Nov 2026 09:30" in the local time.
export function shortDate(iso) {
  const date = new Date(iso);
  if (!iso || Number.isNaN(date.getTime())) return iso || '';
  const day = date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  const time = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  return `${day} ${time}`;
}

// 0.0423 becomes "4.2%". null becomes an empty string.
export function formatPercent(fraction) {
  if (fraction === null || fraction === undefined) return '';
  return (fraction * 100).toFixed(1) + '%';
}
