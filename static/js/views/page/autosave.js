// Saves the text of one version. Every version that is opened gets its own
// saver, so a text can only ever be written to the version it was typed into.
//
// A text that could not be sent is kept in the browser as a draft and comes
// back when the version is opened again.

import { get, post, put } from '../../api.js';
import { recall, remember } from '../../storage.js';
import { withoutLabels } from '/static/vendor/editor.js';

const DELAY = 1000;
const RETRY_DELAY = 3000; // doubles with every failure
const LONGEST_RETRY_DELAY = 60000;
const draftKey = (versionId) => `htr.draft.${versionId}`;
// A draft that waits for the user to decide, so that a new one cannot replace it.
const olderKey = (versionId) => `htr.draft.${versionId}.older`;

// The server completes the labels of illustrations when it stores a text.
const same = (a, b) => typeof a === 'string' && typeof b === 'string'
  && withoutLabels(a) === withoutLabels(b);

// onState(state, error) gets "saved", "saving", "pending", "failed", or
// "conflict" when somebody else changed the version. Nothing is sent after a
// conflict until keepAsNew() or takeStored() is called.
// onSaved(version, sent) gets the server's answer. sent is the text that was
// sent when nothing was typed since, and null otherwise.
// onMoved(version, deleted) is called when the text became a new version,
// which the saver goes on with. deleted tells whether the old one is gone.
export function createSaver({ version: opened, onState, onSaved, onMoved }) {
  let versionId = opened.id;
  let base = opened.text; // what the server sent last
  let text = base;
  let dirty = false;
  let running = null;
  let sending = null; // the text that is being sent
  let timer = null;
  let failures = 0;
  let conflict = false;
  let ownDraft = null;
  // Texts that were sent without an answer. The server may have stored them.
  const unanswered = new Set();

  function keepDraft() {
    const sent = sending ?? [...unanswered].at(-1);
    ownDraft = JSON.stringify({ text, base, sent, time: Date.now() });
    remember(draftKey(versionId), ownDraft);
  }

  // Another tab may have put its own draft there.
  function dropDraft() {
    if (ownDraft !== null && recall(draftKey(versionId)) === ownDraft) remember(draftKey(versionId), null);
    ownDraft = null;
  }

  async function store(sent) {
    try {
      return await put(`/versions/${versionId}`, { text: sent, base });
    } catch (error) {
      if (error.status === 404) return move(sent, true);
      if (error.status !== 409) {
        unanswered.add(sent);
        throw error;
      }
    }
    // The other text may be one from here whose answer was lost.
    const { text: other } = await get(`/versions/${versionId}`);
    if (![...unanswered].some((item) => same(item, other))) {
      conflict = true;
      throw new Error('This version was changed somewhere else. Choose above the text what to do '
        + 'with your changes.');
    }
    unanswered.clear();
    base = other;
    return put(`/versions/${versionId}`, { text: sent, base });
  }

  async function move(sent, deleted) {
    const created = await post(`/pages/${opened.page_id}/versions`, { text: sent });
    dropDraft();
    versionId = created.id;
    conflict = false;
    await onMoved(created, deleted);
    return created;
  }

  async function send(how) {
    const sent = text;
    dirty = false;
    sending = sent;
    onState('saving');
    try {
      const version = await how(sent);
      base = version.text;
      failures = 0;
      unanswered.clear();
      dropDraft();
      if (!dirty) text = version.text;
      onSaved(version, dirty ? null : sent);
      onState(dirty ? 'pending' : 'saved');
    } catch (error) {
      dirty = true;
      sending = null;
      keepDraft();
      onState(conflict ? 'conflict' : 'failed', error);
      clearTimeout(timer);
      if (!conflict) {
        timer = setTimeout(saveQuietly, Math.min(RETRY_DELAY * 2 ** failures, LONGEST_RETRY_DELAY));
      }
      failures += 1;
      throw error;
    } finally {
      sending = null;
      running = null;
    }
  }

  // Resolves when everything typed so far, and everything typed while
  // waiting, is stored. Rejects when saving fails.
  async function flush() {
    clearTimeout(timer);
    while (running || dirty) {
      if (running) await running.catch(() => {});
      else if (conflict) {
        keepDraft();
        throw new Error('This version was changed somewhere else. Choose above the text what to do '
          + 'with your changes first.');
      } else {
        running = send(store);
        await running;
      }
    }
  }

  const saveQuietly = () => flush().catch(() => { /* onState was told */ });

  return {
    flush,
    get conflict() { return conflict; },
    // Whether the last attempt to save did not work.
    get failing() { return failures > 0; },
    change(next) {
      text = next;
      dirty = true;
      if (conflict) return;
      if (!running) onState('pending');
      clearTimeout(timer);
      timer = setTimeout(saveQuietly, DELAY);
    },
    // Goes on with a draft from takeDraft().
    restore(draft) {
      this.change(draft);
      keepDraft();
    },
    // Ends a conflict: the text typed here becomes a new version.
    async keepAsNew() {
      running = send((sent) => move(sent, false));
      await running;
    },
    // Ends a conflict: the text typed here is given up for the stored one.
    async takeStored() {
      const version = await get(`/versions/${versionId}`);
      dropDraft();
      base = version.text;
      text = base;
      dirty = false;
      failures = 0;
      conflict = false;
      unanswered.clear();
      onState('saved');
      return version;
    },
    // For when the browser page is closed and nothing can be awaited. Nobody
    // will know whether this worked, so the draft is always kept.
    saveOnExit() {
      if (!dirty && !running) return;
      keepDraft();
      if (conflict) return;
      unanswered.add(text);
      // A save that is still running arrives first, so its text is the base.
      fetch(`/api/versions/${versionId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, base: sending ?? base }),
        keepalive: true,
      }).catch(() => {});
    },
    // No more attempts to save.
    stop: () => clearTimeout(timer),
  };
}

function readDraft(key) {
  try {
    const draft = JSON.parse(recall(key));
    return typeof draft?.text === 'string' ? draft : null;
  } catch (error) {
    return null;
  }
}

// Returns the text that was typed into this version but is not stored in it,
// or null. certain is true when the version still holds the text that was
// there before. Otherwise it was changed since, perhaps after the draft had
// been saved, and only the user can tell which text is wanted.
export function takeDraft(version) {
  const draft = readDraft(draftKey(version.id));
  if (draft) {
    remember(draftKey(version.id), null);
    if (!same(draft.text, version.text)) {
      if (same(draft.base, version.text) || same(draft.sent, version.text)) return { ...draft, certain: true };
      remember(olderKey(version.id), JSON.stringify(draft));
    }
  }
  const older = readDraft(olderKey(version.id));
  return older && !same(older.text, version.text) ? { ...older, certain: false } : null;
}

export const forgetOlderDraft = (versionId) => remember(olderKey(versionId), null);

export function forgetDrafts(versionId) {
  remember(draftKey(versionId), null);
  forgetOlderDraft(versionId);
}
