// Follows the transcription of one page until it is finished.

import { get } from '../../api.js';

const INTERVAL = 1000;
const isActive = (job) => job?.status === 'queued' || job?.status === 'running';

// onProgress(job) is called while the page waits or is being transcribed,
// onFinished(job) once after that. job is null when its entry in the queue
// was removed.
export function createWatcher({ pageId, onProgress, onFinished }) {
  let timer = null;
  let watching = false;

  async function poll() {
    let detail;
    try {
      detail = await get(`/pages/${pageId}`);
    } catch (error) {
      if (watching) timer = setTimeout(poll, INTERVAL);
      return;
    }
    if (!watching) return;
    if (isActive(detail.job)) {
      onProgress(detail.job);
      timer = setTimeout(poll, INTERVAL);
    } else {
      watching = false;
      onFinished(detail.job);
    }
  }

  return {
    isActive,
    start() {
      if (watching) return;
      watching = true;
      poll();
    },
    stop() {
      watching = false;
      clearTimeout(timer);
    },
    get watching() { return watching; },
  };
}
