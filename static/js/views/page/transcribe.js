// Follows the transcription of one page until it is finished.

import { get } from '../../api.js';

const INTERVAL = 1000;
const BATCH_INTERVAL = 20000; // the answer of a batch can take a day
const isActive = (job) => job?.status === 'queued' || job?.status === 'running';

// onProgress(job) is called while the page waits or is being transcribed,
// onFinished(job) once after that. job is null when its entry in the queue
// was removed.
export function createWatcher({ pageId, onProgress, onFinished }) {
  let timer = null;
  let watching = false;
  let job = null; // as it was last seen
  let round = 0;

  async function poll() {
    const current = ++round;
    clearTimeout(timer);
    const wait = () => { timer = setTimeout(poll, job?.batch ? BATCH_INTERVAL : INTERVAL); };
    let detail;
    try {
      detail = await get(`/pages/${pageId}`);
    } catch (error) {
      if (watching && current === round) wait();
      return;
    }
    if (!watching || current !== round) return;
    job = detail.job;
    if (isActive(job)) {
      onProgress(job);
      wait();
    } else {
      watching = false;
      onFinished(job);
    }
  }

  return {
    isActive,
    // Asks at once, also when the page is being watched already.
    async start() {
      watching = true;
      await poll();
    },
    stop() {
      watching = false;
      clearTimeout(timer);
    },
    get watching() { return watching; },
    get job() { return job; },
  };
}
