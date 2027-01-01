// The list of all documents, for moving from one to another.

import { h } from '../dom.js';

// Two documents in different folders can have the same name.
export const documentLabel = (doc) => (doc.path === '.' ? doc.name : doc.path);

// address(doc) gives the place to open when a document is chosen.
export function createDocumentSelect(documents, currentId, address) {
  const select = h('select', {
    class: 'document-select',
    'aria-label': 'Document',
    title: 'Go to another document',
    onchange() {
      const chosen = documents.find((doc) => String(doc.id) === select.value);
      if (chosen && chosen.id !== currentId) location.hash = address(chosen);
    },
  }, documents.map((doc) => h('option', { value: String(doc.id) }, documentLabel(doc))));
  select.value = String(currentId);
  return select;
}
