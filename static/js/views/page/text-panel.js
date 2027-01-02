// The right side of the page view: the versions of the transcription and
// the editor.

import { del, get, patch, post } from '../../api.js';
import { attempt, clear, h, shortDate, toast } from '../../dom.js';
import { createEditor } from '/static/vendor/editor.js';
import { createExamplesInfo, createVersionInfo } from './about.js';
import { createSaver, forgetDrafts, forgetOlderDraft, takeDraft } from './autosave.js';
import { createDiff } from './diff.js';
import { versionLabel } from './labels.js';
import { createWatcher } from './transcribe.js';

const SHORTCUTS = [
  ['Ctrl+Enter', 'Mark the page as corrected and go to the next page to review'],
  ['Alt+Page Down', 'Go to the next page'],
  ['Alt+Page Up', 'Go to the previous page'],
  ['Alt+Shift+Page Down', 'Go to the next page to review'],
  ['Alt+G', 'Type a page number'],
  ['Ctrl+S', 'Save now'],
  ['Ctrl+F', 'Search in the text'],
  ['Alt+Down', 'Go to the next uncertain mark'],
  ['Alt+Up', 'Go to the previous uncertain mark'],
  ['Escape, then Tab', 'Leave the text and go to the next control'],
  ['Alt+Enter', 'Accept the uncertain mark at the cursor and go to the next one'],
];

export function createTextPanel(ctx) {
  let version = null;
  let saver = null;
  let wanted = null; // the version picked last in the select
  let typed = false; // whether the user has changed any text since the page was opened
  let readyId = null; // the new version that is offered but not shown yet
  let olderDraft = null; // text from an earlier visit that the user has to decide about
  let savedStyle = ctx.detail.style;

  // --- Elements -----------------------------------------------------------

  const button = (name, text, onclick) => h('button', { type: 'button', class: name, onclick }, text);
  const actionButton = (name, text, run) => {
    const node = button(name, text, () => ctx.action(node, run));
    return node;
  };

  const versionSelect = h('select', { class: 'version-select', onchange: chooseVersion });
  const versionField = h('label', null, 'Version ', versionSelect);
  const transcribeFirst = actionButton('transcribe-first', 'Transcribe this page', transcribe);
  const startEmpty = actionButton('start-empty', 'Start with an empty text',
    () => addVersion({ text: '' }));
  const transcribeAgain = actionButton('transcribe-again', 'Transcribe again', transcribe);
  const makeCurrent = actionButton('make-current', 'Make this the current version', setCurrent);
  const copy = actionButton('copy-version', 'Copy to a new version',
    () => addVersion({ copy_of: version.id }));
  const remove = button('delete-version', 'Delete this version', () => {
    const question = `Delete version ${version.number} of this page? This cannot be undone.`;
    if (confirm(question)) ctx.action(remove, () => deleteVersion(version.id));
  });
  const jobState = h('p', { class: 'job-state', role: 'status', hidden: true });

  const showReady = actionButton('show-version', 'Show it', async () => {
    await open(readyId);
    newIsShown();
    editor.focus();
  });

  // Two texts exist for one version, and only the user knows which is wanted.
  const keepMine = actionButton('keep-mine', 'Keep my text as a new version', async () => {
    await saver.keepAsNew();
    editor.focus();
  });
  const takeOther = actionButton('take-other', 'Take the other text', async () => {
    showStored(await saver.takeStored());
    editor.focus();
  });
  const conflictNotice = h('div', { class: 'text-notice save-conflict', role: 'alert', hidden: true },
    h('span', null, 'This version was changed somewhere else, for example in another tab. Your last '
      + 'changes are not saved.'), ' ', keepMine, ' ', takeOther);
  const keepDraft = actionButton('keep-draft', 'Keep that text as a new version', async () => {
    const { id } = version;
    await addVersion({ text: olderDraft.text });
    forgetOlderDraft(id);
  });
  const dropDraft = actionButton('drop-draft', 'Delete that text', () => {
    forgetOlderDraft(version.id);
    setOlderDraft(null);
    editor.focus();
  });
  const draftText = h('span');
  const draftNotice = h('div', { class: 'text-notice older-draft', role: 'status', hidden: true },
    draftText, ' ', keepDraft, ' ', dropDraft);

  // A checkbox that changes the page. It keeps what the user chose while the
  // request runs, and shows what is stored after that.
  const pageCheckbox = (save) => {
    const node = h('input', {
      type: 'checkbox',
      onchange() {
        const { checked } = node;
        ctx.action(node, () => save(checked));
      },
    });
    return node;
  };
  const corrected = pageCheckbox(async (checked) => {
    await flush();
    await setStatus(checked ? 'corrected' : 'transcribed');
  });
  const correctedHint = h('span', { class: 'hint corrected-hint' },
    'Make this the current version first.');
  const isExample = pageCheckbox(async (checked) => {
    ctx.setDetail(await patch(`/pages/${ctx.id}`, { is_example: checked }));
  });
  const styleList = h('datalist', { id: 'page-styles' });
  const style = h('input', {
    type: 'text', list: 'page-styles', value: ctx.detail.style, autocomplete: 'off',
    onchange: () => attempt(saveStyle),
  });

  const uncertainCount = h('span', { class: 'uncertain-count' });
  const previousMark = button('uncertain-previous', 'Previous', () => editor.prevUncertain());
  const nextMark = button('uncertain-next', 'Next', () => editor.nextUncertain());
  const acceptMark = button('uncertain-accept', 'Accept', () => {
    editor.acceptUncertain();
    editor.nextUncertain();
  });
  const saveState = h('span', { class: 'save-state' });

  // What is needed now and then stays out of the way until it is asked for.
  let moreOpen = false;
  const more = button('more-button', 'More', () => setMore(!moreOpen));
  more.title = 'Other actions, differences between versions, details and keyboard shortcuts';

  const emptyPage = h('div', { class: 'no-versions' },
    h('p', null, 'This page has no transcription yet.'), transcribeFirst, ' ', startEmpty);
  const versionTools = h('div', { class: 'version-toolbar' },
    versionField, makeCurrent, more, saveState);
  const pageTools = h('div', { class: 'page-toolbar' },
    h('label', { class: 'corrected' }, corrected, ' Corrected'), correctedHint,
    h('label', {
      class: 'is-example',
      title: 'Examples are sent along with other pages, so that the model learns your handwriting. '
        + 'Only examples that are marked as corrected are sent to the model.',
    }, isExample, ' Example'),
    h('label', { class: 'style' }, 'Style ', style), styleList,
    h('span', { class: 'edit-toolbar' }, uncertainCount, previousMark, nextMark, acceptMark));
  const editorHost = h('div', { class: 'editor-host' });
  const diffHost = h('div', { class: 'diff-host', hidden: true });

  const info = createVersionInfo(ctx);
  const diff = createDiff(ctx, { flush, onShow: showDiff, onClose: () => { closeDiff(); editor.focus(); } });
  const extras = h('div', { class: 'panel-extras', hidden: true },
    h('div', { class: 'version-actions' }, transcribeAgain, copy, remove),
    diff.element, info.element, createExamplesInfo(ctx).element,
    h('details', { class: 'shortcuts' }, h('summary', null, 'Keyboard shortcuts'),
      h('dl', null, SHORTCUTS.map(([keys, text]) => [
        h('dt', null, h('kbd', null, keys)), h('dd', null, text)]))));

  const element = h('section', { class: 'text-panel', 'aria-label': 'Transcription' },
    emptyPage, versionTools, pageTools, jobState, conflictNotice, draftNotice, editorHost, diffHost, extras);

  function setMore(open) {
    moreOpen = open;
    render();
  }

  const editor = createEditor({
    parent: editorHost,
    uncertainRegex: ctx.settings.values.uncertain_regex,
    onChange(text) {
      typed = true;
      saver?.change(text);
      renderMarks();
    },
    onSave: saveNow,
  });

  // --- Showing ------------------------------------------------------------

  function render() {
    const { versions, status } = ctx.detail;
    const isCurrent = Boolean(version?.is_current);
    emptyPage.hidden = versions.length > 0;
    versionTools.hidden = versions.length === 0;
    pageTools.hidden = !version;
    editorHost.hidden = !version || !diffHost.hidden;
    extras.hidden = !moreOpen || versions.length === 0;
    more.setAttribute('aria-expanded', String(!extras.hidden));

    // Changing the texts in place keeps an open list open.
    while (versionSelect.length > versions.length) versionSelect.remove(versionSelect.length - 1);
    versions.forEach((item, index) => {
      const option = versionSelect.options[index] ?? versionSelect.appendChild(h('option'));
      option.value = String(item.id);
      option.textContent = versionLabel(item);
    });
    versionSelect.value = String(wanted ?? version?.id ?? '');

    makeCurrent.hidden = isCurrent;
    for (const node of [makeCurrent, copy, remove]) ctx.setDisabled(node, !version);
    for (const node of [transcribeFirst, transcribeAgain]) {
      // A page that waits for a batch can still be sent at once.
      const waitsForBatch = watcher.job?.batch && !watcher.job.batch_sent;
      ctx.setDisabled(node, (watcher.watching && !waitsForBatch) || ctx.detail.missing);
    }
    if (!ctx.isBusy(corrected)) corrected.checked = status === 'corrected' && isCurrent;
    ctx.setDisabled(corrected, !isCurrent);
    correctedHint.hidden = isCurrent;
    if (!ctx.isBusy(isExample)) isExample.checked = ctx.detail.is_example;
    ctx.setDisabled(isExample, !version);
    renderMarks();
  }

  function renderMarks() {
    const count = editor.uncertainCount();
    uncertainCount.textContent = count === 1 ? '1 uncertain mark' : `${count} uncertain marks`;
    for (const node of [previousMark, nextMark, acceptMark]) {
      node.disabled = count === 0 || !diffHost.hidden;
    }
  }

  function renderSaveState(state, error) {
    saveState.textContent = {
      saved: 'Saved.',
      saving: 'Saving.',
      pending: 'Not saved yet.',
      failed: `Could not save: ${error?.message} Your text is kept here, and the app keeps trying `
        + 'to save it.',
      conflict: 'Not saved.',
    }[state];
    saveState.classList.toggle('error', state === 'failed' || state === 'conflict');
    renderNotices();
  }

  function renderNotices() {
    conflictNotice.hidden = !saver?.conflict;
    draftNotice.hidden = !olderDraft || !conflictNotice.hidden;
  }

  function setOlderDraft(draft) {
    olderDraft = draft;
    const typed = draft?.time ? `was typed on ${shortDate(draft.time)}` : 'was typed earlier';
    draftText.textContent = `This browser still has a text for this version that ${typed}. `
      + 'The version has been changed since then, and its stored text is shown here.';
    renderNotices();
  }

  // content is a text or a list of texts and elements.
  function renderJob(content, failed = false) {
    readyId = null;
    clear(jobState).append(...[content].flat());
    jobState.hidden = content === '';
    jobState.classList.toggle('error', failed);
  }

  function renderProgress(job) {
    if (job.batch_sent) {
      renderJob(['This page is in a batch, and the answer can take a day. To stop it, cancel the batch on the ',
        h('a', { href: '#/jobs' }, 'Queue page'), '.']);
    } else if (job.batch) {
      const name = (version ? transcribeAgain : transcribeFirst).textContent;
      renderJob(`This page waits for a batch, and the answer can take a day. Press "${name}" to send it at once instead.`);
    } else {
      const text = job.status === 'running' ? 'Transcribing.' : 'Waiting in the queue.';
      renderJob(job.note ? `${text} ${job.note}` : text);
    }
    render();
  }

  // Says which version counts for the page when it is not the new one.
  function currentNote() {
    const current = ctx.detail.versions.find((item) => item.is_current);
    return current && current.id !== version?.id ? ` Version ${current.number} is still the current one.` : '';
  }

  function newIsShown() {
    ctx.setAddress(version);
    renderJob(`Version ${version.number} is new and is shown now.${currentNote()}`);
  }

  function showDiff(result) {
    clear(diffHost).append(result);
    diffHost.hidden = false;
    moreOpen = false; // the differences get the whole height
    render();
    result.querySelector('.close-diff').focus();
  }

  function closeDiff() {
    clear(diffHost);
    diffHost.hidden = true;
    render();
  }

  // --- Versions and saving --------------------------------------------------

  async function flush() {
    await saver?.flush();
  }

  function saveNow() {
    flush().catch(() => { /* the save state says what went wrong */ });
  }

  // Shows another version, or none. The text shown until now is saved first,
  // and the editor and its saver change together, so that nothing typed in
  // between can end up in the wrong version. Returns false when nothing was
  // shown, because the view was left or stay() says so at the last moment.
  async function open(versionId, stay = () => false) {
    await flush();
    const next = versionId ? await get(`/versions/${versionId}`) : null;
    await flush();
    if (ctx.left || stay()) return false;

    if (readyId === versionId) renderJob('');
    version = next;
    saver = null;
    setOlderDraft(null);
    if (next) startSaver(next);
    editor.setReadOnly(false);
    editor.setValue(next?.text ?? '');
    if (next) restoreDraft(next);
    closeDiff();
    diff.setVersion(next?.id ?? null);
    info.setVersion(next);
    return true;
  }

  function startSaver(opened) {
    const own = createSaver({
      version: opened,
      onState(state, error) { if (saver === own) renderSaveState(state, error); },
      onSaved(stored, sent) {
        if (saver === own) {
          if (sent !== null && stored.text !== sent && editor.getValue() === sent) {
            editor.setValue(stored.text, { keepSelection: true });
          }
          if (version.is_current && !stored.is_current) tellNotCurrent(stored);
          version = stored;
          info.setVersion(version);
        }
        const { text, original_text: original, ...meta } = stored;
        ctx.setDetail({
          ...ctx.detail,
          versions: ctx.detail.versions.map((item) => (item.id === meta.id ? { ...item, ...meta } : item)),
        });
      },
      async onMoved(created, deleted) {
        version = created;
        toast(deleted
          ? `This version was deleted somewhere else. Your text is kept as version ${created.number} of page ${ctx.detail.page_number}.`
          : `Your text is now version ${created.number} of this page.`);
        if (ctx.left) return;
        await reload().catch(() => { /* the text is stored, the list can wait */ });
        setOlderDraft(null);
        diff.setVersion(created.id);
        info.setVersion(version);
        ctx.setAddress(version);
      },
    });
    saver = own;
    renderSaveState('saved');
  }

  function restoreDraft(opened) {
    const draft = takeDraft(opened);
    if (!draft) return;
    if (!draft.certain) {
      setOlderDraft(draft);
      return;
    }
    editor.setValue(draft.text, { keepSelection: true });
    saver.restore(draft.text);
    toast('Text that was not saved earlier is back in the editor.');
  }

  // A transcription that was started somewhere else can take the place of a
  // version whose text was still unchanged.
  function tellNotCurrent({ number }) {
    renderJob(`Another version of this page is the current one now. Your text is saved in version ${number}.`);
    if (!ctx.left) reload().catch(() => { /* the next answer brings the list */ });
  }

  // Shows the text that was stored from somewhere else.
  function showStored(stored) {
    version = stored;
    editor.setValue(stored.text);
    info.setVersion(version);
    renderMarks();
  }

  function chooseVersion() {
    const id = Number(versionSelect.value);
    wanted = id;
    attempt(() => ctx.queue(async () => {
      if (wanted !== id) return; // another one was picked in the meantime
      try {
        await open(id);
        ctx.setAddress(version);
      } finally {
        if (wanted === id) wanted = null;
        render();
      }
    }));
  }

  async function reload() {
    ctx.setDetail(await get(`/pages/${ctx.id}`));
  }

  async function addVersion(body) {
    await flush();
    const created = await post(`/pages/${ctx.id}/versions`, body);
    await reload();
    await open(created.id);
    ctx.setAddress(version);
    editor.focus();
    if (!created.is_current) {
      toast(`The new version is shown.${currentNote()}`);
    }
  }

  // Another version may be the current one by now. The status is meant for the
  // version that is shown.
  async function setStatus(status) {
    ctx.setDetail(await patch(`/pages/${ctx.id}`, { current_version_id: version.id, status }));
  }

  async function setCurrent() {
    await flush();
    const wasCorrected = ctx.detail.status === 'corrected';
    ctx.setDetail(await patch(`/pages/${ctx.id}`, { current_version_id: version.id }));
    ctx.setAddress(version);
    if (wasCorrected) {
      toast('This page is no longer marked as corrected, because another version is current now.');
    }
  }

  async function deleteVersion(id) {
    await flush();
    if (version?.id !== id) return;
    editor.setReadOnly(true);
    let detail;
    try {
      detail = await del(`/versions/${id}`);
    } catch (error) {
      editor.setReadOnly(false);
      throw error;
    }
    forgetDrafts(id);
    version = null;
    saver = null;
    ctx.setDetail(detail);
    await open(detail.current_version_id);
    ctx.setAddress(version);
  }

  async function saveStyle() {
    const value = style.value.trim();
    if (value === savedStyle) return;
    const detail = await ctx.queue(() => patch(`/pages/${ctx.id}`, { style: value }));
    savedStyle = detail.style;
    if (ctx.left) return;
    ctx.setDetail(detail);
    await loadStyles();
  }

  async function loadStyles() {
    const styles = await get('/styles');
    clear(styleList).append(...styles.map((name) => h('option', { value: name })));
  }

  // --- Transcribing ---------------------------------------------------------

  const watcher = createWatcher({
    pageId: ctx.id,
    onProgress: renderProgress,
    onFinished: finishTranscription,
  });

  async function transcribe() {
    await flush();
    const wasInBatch = watcher.watching && watcher.job?.batch;
    const { queued } = await post('/transcribe', { page_ids: [ctx.id], priority: true });
    if (ctx.left) return;
    if (queued) renderJob('Waiting in the queue.');
    await watcher.start();
    if (queued || ctx.left) return;
    toast(wasInBatch && !watcher.job?.batch
      ? 'This page does not wait for a batch any more. It is sent at once.'
      : 'This page was not sent again, because it is already being worked on.');
  }

  async function finishTranscription(job) {
    if (job?.status === 'error') {
      renderJob(`The transcription failed: ${job.error}`, true);
      render();
      return;
    }
    if (job?.status === 'cancelled') {
      renderJob('The transcription was cancelled.');
      render();
      return;
    }
    await attempt(() => ctx.queue(async () => {
      if (ctx.left) return;
      const known = new Set(ctx.detail.versions.map((item) => item.id));
      const wasCurrent = version?.is_current;
      renderJob('');
      // When this fails, the save state says so.
      await flush().catch(() => {});
      await reload();
      // Without an entry in the queue, a version that was not there before
      // is the result.
      const id = job ? job.version_id
        : ctx.detail.versions.findLast((item) => !known.has(item.id) && item.source === 'model')?.id;
      const created = ctx.detail.versions.find((item) => item.id === id);
      if (!created) {
        renderJob('The transcription is no longer in the queue.');
        return;
      }
      // The server keeps a changed text as the current one, but it did not
      // know about changes that were not saved yet.
      if (typed && wasCurrent && created.is_current && version.edited) {
        ctx.setDetail(await patch(`/pages/${ctx.id}`, { current_version_id: version.id }));
      }
      // The user may be reading the scan before typing on, so the text on the
      // screen only changes when nothing was done with it.
      const busy = () => version && (typed || !diffHost.hidden);
      if (!busy() && await open(created.id, busy)) newIsShown();
      else if (!ctx.left) {
        const isCurrent = ctx.detail.versions.some((item) => item.id === created.id && item.is_current);
        renderJob([`Version ${created.number} is ready${isCurrent ? ' and is the current one now' : ''}. `,
          showReady]);
        readyId = created.id;
      }
    }));
    if (!ctx.left) render();
  }

  // --- Starting and leaving -------------------------------------------------

  ctx.onDetail((detail) => {
    const meta = detail.versions.find((item) => item.id === version?.id);
    if (readyId && !detail.versions.some((item) => item.id === readyId)) renderJob('');
    if (meta) {
      version = { ...version, ...meta };
      info.setVersion(version);
    }
    if (document.activeElement !== style && style.value.trim() === savedStyle) {
      style.value = detail.style;
      savedStyle = detail.style;
    }
    render();
  });

  return {
    element,
    saveNow,

    async start({ versionId, line }) {
      const known = ctx.detail.versions.some((item) => item.id === versionId);
      if (versionId && !known) toast('That version does not exist any more. The current one is shown.');
      await open(known ? versionId : ctx.detail.current_version_id);
      if (ctx.left) return;
      const { job } = ctx.detail;
      if (watcher.isActive(job)) {
        renderProgress(job);
        watcher.start();
      } else if (job?.status === 'error') {
        renderJob(`The last transcription failed: ${job.error}`, true);
      }
      attempt(loadStyles);
      if (version && line) editor.gotoLine(line);
      else if (version) editor.focus();
    },

    saveOnExit: () => saver?.saveOnExit(),
    hasUnsavedText: () => Boolean(saver?.failing),

    // Saves the text and marks the page as corrected. Says why and returns
    // false when the page cannot be marked.
    async markCorrected() {
      if (!version?.is_current) {
        toast(version ? 'Make this the current version first. Only the current version can be marked '
          + 'as corrected.' : 'This page has no transcription yet, so it cannot be marked as corrected.');
        return false;
      }
      await flush();
      await setStatus('corrected');
      return true;
    },

    // Stops everything and saves what is not saved yet.
    async leave() {
      watcher.stop();
      const styleSaved = saveStyle().then(() => null, (error) => error);
      try {
        // The text comes last, because the user can type until this is done.
        const styleError = await styleSaved;
        await flush().catch((error) => {
          const page = `page ${ctx.detail.page_number}`;
          throw new Error(saver.conflict
            ? `The last changes to ${page} were not saved, because the version was changed somewhere `
              + 'else. Your text is kept in this browser. Open that version again to decide about it.'
            : `The last changes to ${page} could not be saved. The text is kept in this browser and `
              + `comes back when you open that version again. ${error.message}`);
        });
        if (styleError) throw styleError;
      } finally {
        saver?.stop();
        editor.destroy();
      }
    },
  };
}
