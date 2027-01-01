// Where the user was in each document, remembered in this browser.

import { recall, remember } from './storage.js';

const key = (documentId) => `htr.place.${documentId}`;

export function rememberPlace(documentId, pageNumber) {
  remember(key(documentId), String(pageNumber));
  remember('htr.place', String(documentId));
}

// The number of the page that was open last in a document, or null.
export function placeIn(documentId) {
  const number = Number(recall(key(documentId)));
  return Number.isInteger(number) && number >= 1 ? number : null;
}

// The document that was open last, or undefined.
export function lastDocument(documents) {
  const id = Number(recall('htr.place'));
  return documents.find((doc) => doc.id === id && placeIn(id) !== null);
}

// The number of the page to go on with in a document: the one that was open
// last, or the first one that is not corrected yet.
export const continueNumber = (doc) => placeIn(doc.id) ?? doc.continue_page_number;

export const pageAddress = (documentId, pageNumber) => `#/doc/${documentId}/page/${pageNumber}`;

export const continueAddress = (doc) => pageAddress(doc.id, continueNumber(doc));

export function continueText(doc) {
  const number = continueNumber(doc);
  return number === 1 && placeIn(doc.id) === null ? 'Start at page 1' : `Continue at page ${number}`;
}
