// Run directly: node scripts/chat-history.test.mjs
// Real views/store/merge modules; minimal geometric DOM, no browser/network/live data.
import test from 'node:test';
import assert from 'node:assert/strict';
import { api, ApiError } from '../public/js/api.js';
import { store, setSnap } from '../public/js/store.js';
import { mergeMessages, createMessagePoller } from '../public/js/chat-sync.js';
import { loadOlderMessages, cancelChatHistory, receiveChatMessages, clearChatSession, chatView } from '../public/js/views.js';
import { chatSession } from '../public/js/chat-session.js';

const at = '2026-12-14T00:00:00.000Z';
const msg = (id, time = at) => ({ id, at: time, authorId: 'peer', authorName: '同学', text: id, agent: false });
const ids = list => list.map(m => m.id);
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve(); };
let serial = 0;

function fixture(t, { messages = [msg('z-current'), msg('a-current')], history = { beforeId: 'server-boundary', hasMore: true }, geometric = true, heights = {}, clientHeight = 100, scrollTop = 0 } = {}) {
  cancelChatHistory();
  const oldDocument = globalThis.document, oldApi = api.messageHistoryPage;
  const user = { id: `history-user-${++serial}`, name: '自己' };
  Object.assign(store, { user, groupId: 'A', workspaceVersion: serial, route: 'workspace', view: 'chat', snap: null });
  const snapshot = (group = 'A', list = messages, metadata = history) => ({
    group: { id: group }, project: {}, me: { name: '自己' }, messages: list,
    messageHistory: { ...metadata }, messageCursor: 'forward-snapshot-cursor',
    stats: { approvals: { signed: [], required: 1 }, submissions: 0, failing: 0, warning: 0 }
  });
  setSnap(snapshot());
  let renderedIds = ids(store.snap.messages), html = '';
  const height = id => heights[id] ?? 40;
  const log = { clientHeight, scrollTop,
    get scrollHeight() { return renderedIds.reduce((sum, id) => sum + height(id), 0); },
    get innerHTML() { return html; },
    set innerHTML(value) { html = value; renderedIds = [...value.matchAll(/data-message-id="([^"]+)"/g)].map(m => m[1]); }
  };
  if (geometric) {
    log.getBoundingClientRect = () => ({ top: 200, bottom: 200 + log.clientHeight });
    log.querySelectorAll = selector => {
      assert.equal(selector, '[data-message-id]');
      let y = 0;
      return renderedIds.map(id => {
        const offset = y; y += height(id);
        return { dataset: { messageId: id }, getBoundingClientRect: () => ({ top: 200 + offset - log.scrollTop, bottom: 200 + offset + height(id) - log.scrollTop }) };
      });
    };
  }
  const controls = { innerHTML: '' };
  const compose = { value: '尚未发送的草稿', selectionStart: 2, selectionEnd: 5 };
  const document = { activeElement: compose, getElementById: id => id === 'chat-log' ? log : id === 'chat-history-controls' ? controls : null };
  globalThis.document = document;
  const calls = [];
  api.messageHistoryPage = (gid, cursor, signal) => {
    const request = { gid, cursor, signal, ...deferred() };
    calls.push(request); return request.promise; // Deliberately ignores abort: test stale guards.
  };
  t.after(() => { cancelChatHistory(); chatSession.clearUser(user.id); api.messageHistoryPage = oldApi; globalThis.document = oldDocument; });
  return { user, snapshot, log, controls, compose, document, calls,
    get renderedIds() { return renderedIds; },
    anchor(id) { const node = log.querySelectorAll('[data-message-id]').find(node => node.dataset.messageId === id); return node.getBoundingClientRect().top - log.getBoundingClientRect().top; },
    async page(messages, previousCursor, hasMore) { const pending = loadOlderMessages(); const request = calls.at(-1); request.resolve({ messages, previousCursor, hasMore }); await pending; return request; }
  };
}

test('history uses snapshot metadata, never sorted UI IDs or local outbox; each click loads one page', async t => {
  const h = fixture(t, { messages: [msg('late', '2026-12-14T00:00:02Z'), msg('ui-first', '2026-12-14T00:00:01Z')], history: { beforeId: 'actual-server-first', hasMore: true } });
  const local = chatSession.enqueue(h.user.id, 'A', 'local pending text', '自己');
  assert.notEqual(local.clientMessageId, 'actual-server-first');
  const pending = loadOlderMessages();
  assert.equal(h.calls.length, 1); assert.equal(h.calls[0].cursor, 'actual-server-first'); assert.equal(h.calls[0].gid, 'A');
  h.calls[0].resolve({ messages: [msg('older')], previousCursor: 'older', hasMore: true }); await pending; await flush();
  assert.equal(h.calls.length, 1, 'hasMore must not automatically drain all history');
  assert.equal(store.snap.messageHistory.beforeId, 'older');
  assert.equal(store.snap.messageHistory.hasMore, true); assert.equal(store.snap.messageHistory.loading, false);
  assert.equal(store.snap.messageCursor, 'forward-snapshot-cursor');
});

test('prepend merge preserves same-millisecond server order across overlapping pages without duplicates', async t => {
  const h = fixture(t, { messages: [msg('z5'), msg('a6')], history: { beforeId: 'z5', hasMore: true } });
  await h.page([msg('z3'), msg('a4'), msg('z5')], 'z3', true);
  assert.deepEqual(ids(store.snap.messages), ['z3', 'a4', 'z5', 'a6']);
  await h.page([msg('z1'), msg('a2'), msg('z3')], 'z1', false);
  assert.deepEqual(ids(store.snap.messages), ['z1', 'a2', 'z3', 'a4', 'z5', 'a6']);
  assert.equal(new Set(ids(store.snap.messages)).size, 6);
  assert.deepEqual(h.calls.map(call => call.cursor), ['z5', 'z3']);
  await loadOlderMessages(); assert.equal(h.calls.length, 2);
  assert.match(h.controls.innerHTML, /已到最早消息/);
  assert.deepEqual(ids(mergeMessages([msg('z5'), msg('a6')], [msg('z3'), msg('a4'), msg('z5')], { prepend: true })), ['z3', 'a4', 'z5', 'a6']);
});

test('loading disables controls and prevents overlapping clicks', async t => {
  const h = fixture(t); const first = loadOlderMessages();
  assert.equal(store.snap.messageHistory.loading, true); assert.match(h.controls.innerHTML, /disabled/); assert.match(h.controls.innerHTML, /正在加载/);
  await Promise.all([loadOlderMessages(), loadOlderMessages()]); assert.equal(h.calls.length, 1);
  h.calls[0].resolve({ messages: [], previousCursor: null, hasMore: false }); await first;
  assert.equal(store.snap.messageHistory.loading, false);
});

test('network/server errors preserve cursor and messages and allow explicit retry with the original cursor', async t => {
  const h = fixture(t); const original = ids(store.snap.messages), history = store.snap.messageHistory;
  const first = loadOlderMessages(); h.calls[0].reject(new ApiError(503, 'storage_error', '存储不可用')); await first;
  assert.equal(history.beforeId, 'server-boundary'); assert.equal(history.loading, false); assert.equal(history.hasMore, true);
  assert.deepEqual(ids(store.snap.messages), original); assert.match(history.error, /存储不可用/); assert.match(h.controls.innerHTML, /重试加载更早消息/);
  await flush(); assert.equal(h.calls.length, 1);
  await h.page([msg('retry-history')], 'retry-history', false);
  assert.deepEqual(h.calls.map(call => call.cursor), ['server-boundary', 'server-boundary']); assert.equal(history.error, '');
});

test('invalid cursor and aborted timeouts remain retryable and do not mutate history progress', async t => {
  const h = fixture(t);
  for (const [error, pattern] of [[new ApiError(400, 'invalid_cursor', 'invalid'), /定位已失效/], [Object.assign(new Error('aborted'), { name: 'AbortError' }), /超时/]]) {
    const pending = loadOlderMessages(); h.calls.at(-1).reject(error); await pending;
    assert.equal(store.snap.messageHistory.beforeId, 'server-boundary'); assert.equal(store.snap.messageHistory.loading, false);
    assert.match(store.snap.messageHistory.error, pattern);
  }
});

test('malformed/nonadvancing pages are rejected before moving the history cursor', async t => {
  const h = fixture(t);
  for (const page of [{ messages: null, previousCursor: 'next', hasMore: true }, { messages: [], previousCursor: 'server-boundary', hasMore: true }, { messages: [], hasMore: true }, { messages: [], hasMore: 'yes' }]) {
    const pending = loadOlderMessages(); h.calls.at(-1).resolve(page); await pending;
    assert.equal(store.snap.messageHistory.beforeId, 'server-boundary'); assert.match(store.snap.messageHistory.error, /响应无效/);
  }
});

test('explicit cancellation aborts transport, resets loading and ignores late successful or failed delivery', async t => {
  const h = fixture(t); const initial = ids(store.snap.messages), history = store.snap.messageHistory;
  const first = loadOlderMessages(); cancelChatHistory(); assert.equal(h.calls[0].signal.aborted, true); assert.equal(history.loading, false);
  const second = loadOlderMessages(); assert.equal(h.calls.length, 2);
  h.calls[0].resolve({ messages: [msg('cancelled-late')], previousCursor: 'cancelled-late', hasMore: false }); await first;
  assert.equal(history.loading, true, 'old finally cannot unlock the newer history request');
  assert.deepEqual(ids(store.snap.messages), initial);
  cancelChatHistory(); h.calls[1].reject(new Error('late cancelled failure')); await second;
  assert.equal(history.loading, false); assert.equal(history.error, ''); assert.equal(history.beforeId, 'server-boundary');
});

for (const change of ['switch-group', 'logout', 'replace-account', 'workspace-version', 'leave-chat']) {
  test(`${change}: an old history response cannot pollute current state even without transport abort`, async t => {
    const h = fixture(t); const pending = loadOlderMessages();
    if (change === 'switch-group') { store.groupId = 'B'; store.snap = null; store.workspaceVersion++; setSnap(h.snapshot('B', [msg('B-message')], { beforeId: 'B-message', hasMore: false })); }
    if (change === 'logout') { clearChatSession(h.user.id); store.user = null; store.snap = null; store.groupId = null; }
    if (change === 'replace-account') store.user = { id: 'another-account' };
    if (change === 'workspace-version') store.workspaceVersion++;
    if (change === 'leave-chat') store.view = 'board';
    const current = store.snap, oldMessages = current ? ids(current.messages) : null;
    h.calls[0].resolve({ messages: [msg('forbidden-old-history')], previousCursor: 'wrong-cursor', hasMore: false }); await pending;
    assert.equal(store.snap, current);
    if (current) { assert.deepEqual(ids(current.messages), oldMessages); assert.notEqual(current.messageHistory.beforeId, 'wrong-cursor'); }
    if (change === 'logout') assert.equal(h.calls[0].signal.aborted, true);
  });
}

test('history merge cannot advance automatic receiving cursor and cannot overwrite new concurrent messages', async t => {
  const h = fixture(t); const pending = loadOlderMessages();
  receiveChatMessages('A', [msg('new-concurrent', '2026-12-14T00:00:03Z')]);
  const tasks = new Map(), cursors = []; let timerId = 0;
  const poller = createMessagePoller({
    fetchPage: async (_gid, cursor) => { cursors.push(cursor); return { messages: [], nextCursor: 'GET-only-cursor', hasMore: false }; },
    onMessages: receiveChatMessages,
    setTimer: (fn, delay) => { const id = ++timerId; tasks.set(id, { fn, delay }); return id; }, clearTimer: id => tasks.delete(id)
  });
  t.after(() => poller.stop()); poller.start('A', store.snap.messageCursor); await flush();
  h.calls[0].resolve({ messages: [msg('earlier')], previousCursor: 'earlier', hasMore: false }); await pending;
  assert.deepEqual(ids(store.snap.messages), ['earlier', 'z-current', 'a-current', 'new-concurrent']);
  assert.equal(store.snap.messageCursor, 'forward-snapshot-cursor');
  const entry = [...tasks].find(([, task]) => task.delay === 3000); assert.ok(entry);
  tasks.delete(entry[0]); entry[1].fn(); await flush();
  assert.deepEqual(cursors, ['forward-snapshot-cursor', 'GET-only-cursor']);
});

test('prepending while near bottom preserves visible anchor offset, not bottom, and keeps compose draft/focus/selection', async t => {
  const h = fixture(t, { messages: [msg('current1'), msg('current2'), msg('current3')], clientHeight: 100, scrollTop: 20,
    heights: { older1: 70, older2: 35 } });
  const offset = h.anchor('current1'), before = h.log.scrollTop;
  assert.ok(h.log.scrollHeight - h.log.clientHeight - h.log.scrollTop < 64, 'setup is near bottom');
  await h.page([msg('older1'), msg('older2')], 'older1', false);
  assert.equal(h.anchor('current1'), offset); assert.equal(h.log.scrollTop, before + 105);
  assert.notEqual(h.log.scrollTop, h.log.scrollHeight);
  assert.equal(h.compose.value, '尚未发送的草稿'); assert.equal(h.document.activeElement, h.compose);
  assert.equal(h.compose.selectionStart, 2); assert.equal(h.compose.selectionEnd, 5);
});

test('without geometric DOM support history prepend compensates total height even near bottom', async t => {
  const h = fixture(t, { geometric: false, messages: [msg('current1'), msg('current2'), msg('current3')], scrollTop: 20, heights: { older: 91 } });
  await h.page([msg('older')], 'older', false);
  assert.equal(h.log.scrollTop, 111);
});

test('concurrent append away from bottom and subsequent history prepend keep the same visible message anchored', async t => {
  const h = fixture(t, { messages: ['one', 'two', 'three', 'four', 'five', 'six'].map(id => msg(id)), clientHeight: 100, scrollTop: 55,
    heights: { earlier1: 83, earlier2: 27, newest: 150 } });
  const offset = h.anchor('two'); const pending = loadOlderMessages();
  receiveChatMessages('A', [msg('newest', '2026-12-14T00:00:05Z')]); assert.equal(h.anchor('two'), offset);
  h.calls[0].resolve({ messages: [msg('earlier1'), msg('earlier2')], previousCursor: 'earlier1', hasMore: false }); await pending;
  assert.equal(h.anchor('two'), offset); assert.equal(h.log.scrollTop, 165); assert.ok(ids(store.snap.messages).includes('newest'));
});

test('snapshot refresh retains loaded history object/cursor, messages and errors instead of resetting to recent metadata', async t => {
  const h = fixture(t); await h.page([msg('loaded-old')], 'loaded-old', true);
  const savedHistory = store.snap.messageHistory; savedHistory.error = '上次历史请求失败';
  setSnap(h.snapshot('A', [msg('recent-refresh')], { beforeId: 'recent-refresh', hasMore: false }));
  assert.equal(store.snap.messageHistory, savedHistory); assert.equal(savedHistory.beforeId, 'loaded-old'); assert.equal(savedHistory.hasMore, true);
  assert.equal(savedHistory.error, '上次历史请求失败'); assert.ok(ids(store.snap.messages).includes('loaded-old'));
  const pending = loadOlderMessages();
  setSnap(h.snapshot('A', [msg('second-refresh')], { beforeId: 'second-refresh', hasMore: false }));
  assert.equal(store.snap.messageHistory, savedHistory); assert.equal(savedHistory.loading, true);
  h.calls.at(-1).resolve({ messages: [msg('even-older')], previousCursor: 'even-older', hasMore: false }); await pending;
  assert.equal(savedHistory.beforeId, 'even-older'); assert.equal(savedHistory.loading, false);
  assert.ok(ids(store.snap.messages).includes('second-refresh')); assert.ok(ids(store.snap.messages).includes('even-older'));
});

test('snapshot metadata initializes history independently of displayed ordering and empty/exhausted snapshots remain exhausted', t => {
  const h = fixture(t, { messages: [msg('z', '2026-12-14T00:00:03Z'), msg('a', '2026-12-14T00:00:01Z')], history: { beforeId: 'z', hasMore: false } });
  assert.deepEqual(ids(store.snap.messages), ['a', 'z']);
  assert.deepEqual(store.snap.messageHistory, { beforeId: 'z', hasMore: false, loading: false, error: '' });
  store.snap = null; setSnap(h.snapshot('A', [], { beforeId: null, hasMore: false }));
  assert.equal(store.snap.messageHistory.beforeId, ''); assert.equal(store.snap.messageHistory.hasMore, false);
  assert.match(chatView(store.snap), /已到最早消息/);
});
