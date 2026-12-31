// Recover expired Instagram image URLs throughout a long-lived page session.
window.createPostThumbnails = function ({refresh, canRefresh}) {
  const fallback = '/static/post-unavailable.svg';
  const minimumDelay = 60 * 1000, maximumDelay = 15 * 60 * 1000;
  const failed = new Set();
  let pending = false, recovering = false, timer = null;
  let nextAttemptAt = 0, retryDelay = minimumDelay;

  function ready() {
    return canRefresh() && !document.hidden && navigator.onLine !== false;
  }
  function schedule() {
    if (!pending || recovering || timer !== null || !ready()) return;
    timer = setTimeout(recover, Math.max(0, nextAttemptAt - Date.now()));
  }
  async function recover() {
    timer = null;
    if (!pending || !ready()) return;
    pending = false;
    recovering = true;
    const delay = retryDelay;
    retryDelay = Math.min(retryDelay * 2, maximumDelay);
    try {
      await refresh();
    } catch {
      // A failed request must retry even after every image shows its fallback.
      pending = true;
    } finally {
      recovering = false;
      nextAttemptAt = Date.now() + delay;
      schedule();
    }
  }

  document.addEventListener('error', event => {
    const image = event.target;
    if (!image?.matches?.('img[data-post-thumbnail]')) return;
    const source = image.getAttribute('src');
    if (!source || source === fallback) return;
    failed.add(source);
    image.src = fallback;
    if (source.startsWith('https://')) {
      // A later, separate expiry can recover immediately. Repeated failures
      // during recovery retain their backoff, even if the API returned 200.
      if (!pending && !recovering && Date.now() >= nextAttemptAt) retryDelay = minimumDelay;
      pending = true;
      schedule();
    }
  }, true);
  document.addEventListener('visibilitychange', schedule);
  window.addEventListener('online', schedule);

  return {
    url(source) {
      // Normal state renders also resume recovery after Instagram reconnects.
      schedule();
      return typeof source === 'string' && !failed.has(source) &&
        (source.startsWith('/static/') || source.startsWith('https://')) ? source : fallback;
    },
    retry() {
      failed.clear();
      pending = false;
      if (timer !== null) clearTimeout(timer);
      timer = null;
    },
  };
};
