// Saves the text of one version. Every version that is opened gets its own
// saver, so a text can only ever be written to the version it was typed into.
//
// A text that could not be sent is kept in the browser as a draft and comes
// back when the version is opened again.

import { put } from '../../api.js';
import { recall, remember } from '../../storage.js';

const DELAY = 1000;
const draftKey = (versionId) => `htr.draft.${versionId}`;

// onState(state, error) gets "saved", "saving", "pending" or "failed".
// onSaved(version, sent) gets the server's answer. sent is the text that was
// sent when nothing was typed since, and null otherwise.
export function createSaver({ versionId, stored, onState, onSaved }) {
  let base = stored;
  let text = stored;
  let dirty = false;
  let running = null;
  let timer = null;

  const keepDraft = () => remember(draftKey(versionId), JSON.stringify({ text, base }));

  async function send() {
    const sent = text;
    dirty = false;
    onState('saving');
    try {
      const version = await put(`/versions/${versionId}`, { text: sent });
      base = version.text;
      remember(draftKey(versionId), null);
      if (!dirty) text = version.text;
      onSaved(version, dirty ? null : sent);
      onState(dirty ? 'pending' : 'saved');
    } catch (error) {
      dirty = true;
      keepDraft();
      onState('failed', error);
      throw error;
    } finally {
      running = null;
    }
  }

  // Resolves when everything typed so far, and everything typed while
  // waiting, is stored. Rejects when saving fails.
  async function flush() {
    clearTimeout(timer);
    while (running || dirty) {
      if (running) await running.catch(() => {});
      else {
        running = send();
        await running;
      }
    }
  }

  return {
    versionId,
    flush,
    change(next) {
      text = next;
      dirty = true;
      if (!running) onState('pending');
      clearTimeout(timer);
      timer = setTimeout(() => flush().catch(() => {}), DELAY);
    },
    // For when the browser page is closed and nothing can be awaited.
    saveOnExit() {
      if (!dirty && !running) return;
      keepDraft();
      fetch(`/api/versions/${versionId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
        keepalive: true,
      }).catch(() => {});
    },
  };
}

const withoutLabels = (text) => text.replace(
  /\[[ \t]*Illustration[ \t]*:([^|\]\n]*)(?:\|[^\n]*?\|[ \t]*p\.[ \t]*\d+[ \t]*)?\]/gi,
  (match, description) => `[Illustration: ${description.trim() || 'unknown'}]`);

// Returns the text that was typed into this version but never stored, or
// null. conflict is true when the version was changed after that.
export function takeDraft(version) {
  let draft = null;
  try { draft = JSON.parse(recall(draftKey(version.id))); } catch (error) { /* unreadable */ }
  if (!draft || typeof draft.text !== 'string') return null;
  if (withoutLabels(draft.text) === withoutLabels(version.text)) {
    forgetDraft(version.id);
    return null;
  }
  return { text: draft.text, conflict: draft.base !== version.text };
}

export const forgetDraft = (versionId) => remember(draftKey(versionId), null);
