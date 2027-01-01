// Opens a page of a document by its number: #/doc/3/page/150. The address is
// replaced by that of the page, so the back button does not come back here.

import { get } from '../api.js';

export async function mount(container, { params }) {
  const { page_id: id } = await get(`/documents/${params.id}/pages/${params.number}`);
  if (container.isConnected) location.replace(`#/page/${id}`);
}
