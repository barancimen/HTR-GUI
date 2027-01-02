// The list of all documents, for moving from one to another.

import { h } from '../dom.js';

// Two documents in different folders can have the same name. The folder comes
// after the name, because the end is what is cut off when there is no room.
export function documentLabel(doc) {
  const folder = doc.path.split('/').slice(0, -1).join('/');
  return folder ? `${doc.name} (${folder})` : doc.name;
}

export const documentOptions = (documents) => documents.map((doc) => h('option', {
  value: String(doc.id), title: doc.path === '.' ? doc.name : doc.path,
}, documentLabel(doc)));

// address(doc) gives the place to open when a document is chosen.
// The button inside the select lets the stylesheet end a long name with dots.
export function createDocumentSelect(documents, currentId, address) {
  const current = documents.find((doc) => doc.id === currentId);
  const select = h('select', {
    class: 'document-select',
    'aria-label': 'Document',
    title: (current && current.path !== '.' ? `${current.path}\n` : '') + 'Go to another document',
    onchange() {
      const chosen = documents.find((doc) => String(doc.id) === select.value);
      if (chosen && chosen.id !== currentId) location.hash = address(chosen);
    },
  }, h('button', null, h('selectedcontent')), documentOptions(documents));
  select.value = String(currentId);
  return select;
}
