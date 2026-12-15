/** Merge repeated POST/poll/snapshot deliveries without losing concurrent messages. */
export function mergeMessages(current = [], incoming = [], { prepend = false } = {}) {
  const byId = new Map();
  // A history page precedes the current window; keep server order when timestamps tie.
  for (const message of prepend ? [...incoming, ...current] : [...current, ...incoming]) {
    if (message?.id) byId.set(message.id, message);
  }
  return [...byId.values()].sort((a, b) =>
    (Date.parse(a.at) || 0) - (Date.parse(b.at) || 0));
}

/** One serial polling loop; cursors advance only after successful GET deliveries, never POSTs. */
export function createMessagePoller({
  fetchPage, onMessages, onStatus = () => {},
  intervalMs = 3000, maxDelayMs = 30000, timeoutMs = 15000,
  setTimer = setTimeout, clearTimer = clearTimeout
}) {
  const cursors = new Map();
  let active = null;

  function stop() {
    const session = active;
    active = null;
    if (!session) return;
    clearTimer(session.timer);
    session.controller?.abort();
  }

  function schedule(session, delay) {
    if (active !== session) return;
    clearTimer(session.timer);
    session.timer = setTimer(() => void poll(session), delay);
  }

  async function poll(session) {
    if (active !== session) return;
    if (session.busy) { session.refreshPending = true; return; }
    clearTimer(session.timer);
    session.busy = true;
    session.controller = new AbortController();
    const timeout = setTimer(() => session.controller.abort(), timeoutMs);
    let delay = intervalMs;
    try {
      const page = await fetchPage(session.groupId, cursors.get(session.groupId), session.controller.signal);
      if (active !== session) return;
      onMessages(session.groupId, page.messages || []);
      // Applying messages must succeed before committing the server cursor.
      cursors.set(session.groupId, page.nextCursor ?? cursors.get(session.groupId));
      session.failures = 0;
      onStatus('connected');
      if (page.hasMore) delay = 0;
    } catch (error) {
      if (active !== session) return;
      if ([401, 403, 404].includes(error.status)) {
        onStatus('unavailable');
        stop();
        return;
      }
      if (error.code === 'invalid_cursor') cursors.set(session.groupId, '');
      session.failures++;
      delay = Math.min(maxDelayMs, intervalMs * 2 ** Math.min(session.failures, 5));
      onStatus('retrying');
    } finally {
      clearTimer(timeout);
      session.busy = false;
      if (active === session) {
        if (session.refreshPending) { delay = 0; session.refreshPending = false; }
        schedule(session, delay);
      }
    }
  }

  return {
    start(groupId, initialCursor = '') {
      if (active?.groupId === groupId) return;
      stop();
      if (!cursors.has(groupId)) cursors.set(groupId, initialCursor);
      active = { groupId, busy: false, failures: 0, refreshPending: false };
      onStatus('connecting');
      void poll(active);
    },
    refresh() { if (active) void poll(active); },
    stop,
    reset() { stop(); cursors.clear(); }
  };
}
