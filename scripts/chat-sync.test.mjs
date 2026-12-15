// Run directly: node scripts/chat-sync.test.mjs (no child-process test runner needed).
import test from 'node:test';
import assert from 'node:assert/strict';
import { createMessagePoller, mergeMessages } from '../public/js/chat-sync.js';
import { store, setSnap, mergeGroupMessages } from '../public/js/store.js';
import { receiveChatMessages, refreshSnapshot, refreshSubmissions, bindWorkspace } from '../public/js/views.js';
import { api } from '../public/js/api.js';

const message = (id, at = '2026-12-14T00:00:00.000Z') => ({ id, text: id, at, authorId: 'other', authorName: '成员' });
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };

function harness(fetchPage) {
  let nextId = 0;
  const timers = new Map(), deliveries = [], statuses = [], calls = [];
  const poller = createMessagePoller({
    fetchPage: (...args) => { calls.push(args); return fetchPage(...args); },
    onMessages: (gid, messages) => deliveries.push({ gid, messages }),
    onStatus: status => statuses.push(status),
    setTimer: (fn, delay) => { const id = ++nextId; timers.set(id, { fn, delay }); return id; },
    clearTimer: id => timers.delete(id)
  });
  return { poller, timers, deliveries, statuses, calls,
    async tick(delay) {
      const entry = [...timers].find(([, timer]) => timer.delay === delay);
      assert.ok(entry, `expected a ${delay}ms timer`);
      timers.delete(entry[0]); entry[1].fn(); await flush();
    }
  };
}

function setupStore(gid = 'A', messages = []) {
  Object.assign(store, { user: { id: 'me' }, groupId: gid, workspaceVersion: 1, route: 'workspace', view: 'chat', snap: null });
  setSnap({ group: { id: gid }, messages, project: {} });
}

test('message merge deduplicates POST/poll deliveries and sorts chronologically', () => {
  const first = message('first', '2026-12-14T00:00:00.000Z');
  const last = message('last', '2026-12-14T00:00:02.000Z');
  const middle = message('middle', '2026-12-14T00:00:01.000Z');
  assert.deepEqual(mergeMessages([first, last], [last, middle]).map(m => m.id), ['first', 'middle', 'last']);
  assert.equal(mergeMessages([message('b')], [message('a'), message('b')]).length, 2);
});

test('polling starts immediately, continues every 3 seconds and does not duplicate loops', async () => {
  const h = harness(async () => ({ messages: [message('new')], nextCursor: 'new', hasMore: false }));
  h.poller.start('A', 'old'); h.poller.start('A', 'old'); await flush();
  assert.equal(h.calls.length, 1); assert.equal(h.calls[0][1], 'old');
  assert.deepEqual(h.statuses, ['connecting', 'connected']);
  await h.tick(3000);
  assert.equal(h.calls[1][1], 'new');
  h.poller.stop(); assert.equal(h.timers.size, 0);
});

test('backlog pages drain immediately, including an empty initial cursor', async () => {
  const pages = [
    { messages: [message('one')], nextCursor: 'one', hasMore: true },
    { messages: [message('two')], nextCursor: 'two', hasMore: false }
  ];
  const h = harness(async () => pages.shift());
  h.poller.start('A'); await flush();
  assert.equal(h.calls[0][1], '');
  await h.tick(0);
  assert.equal(h.calls[1][1], 'one');
  assert.equal(h.deliveries.length, 2);
  h.poller.stop();
});

test('switching groups aborts old requests and ignores late results even if transport ignores abort', async () => {
  const old = deferred();
  const h = harness(gid => gid === 'A' ? old.promise : Promise.resolve({ messages: [message('B1')], nextCursor: 'B1' }));
  h.poller.start('A', 'A0'); const oldSignal = h.calls[0][2];
  h.poller.start('B', 'B0'); await flush();
  assert.equal(oldSignal.aborted, true);
  old.resolve({ messages: [message('A1')], nextCursor: 'A1' }); await flush();
  assert.deepEqual(h.deliveries.map(d => d.gid), ['B']);
  assert.equal(h.timers.size, 1);
  h.poller.stop();
});

test('stop/resume retains only the GET cursor, reset clears previous login cursors', async () => {
  const h = harness(async () => ({ messages: [], nextCursor: 'read-through' }));
  h.poller.start('A', 'snapshot'); await flush(); h.poller.stop();
  h.poller.start('A', 'newer-POST-or-snapshot'); await flush();
  assert.equal(h.calls[1][1], 'read-through');
  h.poller.reset();
  h.poller.start('A', 'new-login'); await flush();
  assert.equal(h.calls[2][1], 'new-login');
  h.poller.stop();
});

test('network errors back off, recovery resets delay, and focus refresh does not overlap requests', async () => {
  const waiting = deferred(); let attempt = 0;
  const h = harness(async () => {
    attempt++;
    if (attempt <= 2) throw new Error('offline');
    if (attempt === 3) return waiting.promise;
    return { messages: [], nextCursor: 'ok' };
  });
  h.poller.start('A'); await flush();
  await h.tick(6000); await h.tick(12000);
  h.poller.refresh(); h.poller.refresh();
  assert.equal(h.calls.length, 3);
  waiting.resolve({ messages: [], nextCursor: 'ok' }); await flush();
  await h.tick(0);
  assert.equal(h.calls.length, 4);
  assert.equal(h.statuses.at(-1), 'connected');
  assert.ok([...h.timers.values()].some(t => t.delay === 3000));
  h.poller.stop();
});

test('request timeout aborts and retries rather than permanently blocking the loop', async () => {
  const h = harness((_gid, _cursor, signal) => new Promise((_, reject) => signal.addEventListener('abort', () => reject(new Error('aborted')))));
  h.poller.start('A'); await h.tick(15000);
  assert.equal(h.calls[0][2].aborted, true);
  assert.equal(h.statuses.at(-1), 'retrying');
  assert.ok([...h.timers.values()].some(t => t.delay === 6000));
  h.poller.stop();
});

test('expired session or removed membership stops polling without repeated requests', async () => {
  for (const status of [401, 403, 404]) {
    const h = harness(async () => { throw Object.assign(new Error('denied'), { status }); });
    h.poller.start('A'); await flush();
    assert.equal(h.statuses.at(-1), 'unavailable');
    assert.equal(h.timers.size, 0);
  }
});

test('an invalid cursor safely restarts from the beginning on retry', async () => {
  let first = true;
  const h = harness(async () => {
    if (first) { first = false; throw Object.assign(new Error('bad cursor'), { code: 'invalid_cursor' }); }
    return { messages: [], nextCursor: null };
  });
  h.poller.start('A', 'missing'); await flush(); await h.tick(6000);
  assert.equal(h.calls[1][1], '');
  h.poller.stop();
});

test('snapshots keep concurrent received messages and preserve the server insertion-order cursor', () => {
  setupStore('A', [message('z'), message('a')]);
  assert.equal(store.snap.messageCursor, 'a');
  mergeGroupMessages('A', [message('new', '2026-12-14T00:00:02.000Z')]);
  setSnap({ group: { id: 'A' }, messages: [message('z'), message('a')], project: {} });
  assert.equal(store.snap.messages.length, 3);
  assert.equal(mergeGroupMessages('B', [message('wrong')]), false);
  setSnap({ group: { id: 'B' }, messages: [message('wrong')], project: {} });
  assert.equal(store.snap.group.id, 'A');
});

test('incoming messages only update the log, retain compose draft/focus and respect historical scroll', () => {
  setupStore('A', [message('old')]);
  const log = { innerHTML: '', scrollTop: 100, scrollHeight: 1000, clientHeight: 300 };
  const compose = { value: '未发送的草稿', selectionStart: 3 };
  const original = globalThis.document;
  let lookups = [];
  globalThis.document = { activeElement: compose, getElementById: id => { lookups.push(id); return id === 'chat-log' ? log : null; } };
  try {
    receiveChatMessages('A', [message('incoming', '2026-12-14T00:00:01.000Z')]);
    assert.equal(compose.value, '未发送的草稿');
    assert.equal(document.activeElement, compose); assert.equal(compose.selectionStart, 3);
    assert.deepEqual(lookups, ['chat-log']);
    assert.equal(log.scrollTop, 100); assert.match(log.innerHTML, /incoming/);
    lookups = [];
    receiveChatMessages('A', [message('incoming', '2026-12-14T00:00:01.000Z')]);
    assert.deepEqual(lookups, []);
    log.scrollTop = 690;
    receiveChatMessages('A', [message('latest', '2026-12-14T00:00:02.000Z')]);
    assert.equal(log.scrollTop, 1000);
  } finally { globalThis.document = original; }
});

test('late snapshot and submission requests cannot replace a new workspace, even A to B to A', async () => {
  setupStore();
  const oldSnapshot = api.snapshot, oldSubmissions = api.submissions;
  const snapRequest = deferred(), subRequest = deferred();
  api.snapshot = () => snapRequest.promise; api.submissions = () => subRequest.promise;
  try {
    const snapPromise = refreshSnapshot(), subPromise = refreshSubmissions();
    store.workspaceVersion += 2;
    snapRequest.resolve({ group: { id: 'A' }, messages: [message('stale')], project: {} });
    subRequest.resolve({ submissions: ['stale'] });
    await Promise.all([snapPromise, subPromise]);
    assert.equal(store.snap.messages.length, 0);
    assert.notDeepEqual(store.submissions, ['stale']);
  } finally { api.snapshot = oldSnapshot; api.submissions = oldSubmissions; }
});

test('POST response merges with concurrent polls without duplicates or advancing the GET cursor', async () => {
  setupStore('A', []);
  const oldSend = api.sendMessage, request = deferred();
  const oldDocument = globalThis.document;
  globalThis.document = { getElementById: () => null };
  const listeners = {};
  bindWorkspace({ addEventListener: (name, fn) => { (listeners[name] ||= []).push(fn); } });
  api.sendMessage = () => request.promise;
  try {
    const pending = listeners.click[1]({ target: { closest: selector => selector === '[data-ask]' ? { dataset: { ask: '问题' } } : null } });
    receiveChatMessages('A', [message('other'), message('mine')]);
    request.resolve({ message: message('mine'), reply: message('answer') });
    await pending;
    assert.equal(store.snap.messages.length, 3);
    assert.equal(store.snap.messageCursor, '');
    const stale = deferred(); api.sendMessage = () => stale.promise;
    const pendingStale = listeners.click[1]({ target: { closest: selector => selector === '[data-ask]' ? { dataset: { ask: '旧问题' } } : null } });
    store.workspaceVersion++;
    stale.resolve({ message: message('stale') }); await pendingStale;
    assert.ok(!store.snap.messages.some(m => m.id === 'stale'));
  } finally { api.sendMessage = oldSend; globalThis.document = oldDocument; }
});
