// Run directly: node scripts/chat-delivery.test.mjs
// Pure session/delivery tests: no browser, network, live data or wall-clock waits.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createChatSession } from '../public/js/chat-session.js';
import { createChatDelivery } from '../public/js/chat-delivery.js';

function memoryStorage() {
  const values = new Map();
  return { values, get length() { return values.size; }, key: i => [...values.keys()][i] ?? null,
    getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)),
    removeItem: key => values.delete(key) };
}
function makeSession(storage = memoryStorage()) {
  let id = 0;
  return { storage, session: createChatSession({ storage: () => storage, makeId: () => `client-${++id}`,
    now: () => '2026-12-14T00:00:00.000Z' }) };
}
function deferred() {
  let resolve, reject;
  const promise = new Promise((a, b) => { resolve = a; reject = b; });
  return { promise, resolve, reject };
}
const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };
function harness({ transport, storage = memoryStorage() } = {}) {
  const { session } = makeSession(storage);
  let timerId = 0;
  const timers = new Map(), calls = [], changes = [], deliveries = [];
  const delivery = createChatDelivery({ session,
    sendMessage: (...args) => { calls.push(args); return transport(...args); },
    onChange: (...args) => changes.push(args), onMessages: (...args) => deliveries.push(args),
    setTimer: (fn, delay) => { const id = ++timerId; timers.set(id, { fn, delay }); return id; },
    clearTimer: id => timers.delete(id)
  });
  return { session, delivery, timers, calls, changes, deliveries,
    enqueue: (text = 'hello', uid = 'alice', gid = 'group') => session.enqueue(uid, gid, text, 'Alice'),
    tick(delay) { const entry = [...timers].find(([, timer]) => timer.delay === delay);
      assert.ok(entry, `expected ${delay}ms timer`); timers.delete(entry[0]); entry[1].fn(); }
  };
}
function ack(item, extra = {}) {
  return { id: `server-${item.clientMessageId}`, clientMessageId: item.clientMessageId,
    authorId: 'alice', text: item.text, ...extra };
}

test('refresh restores draft and outbox; pending becomes manually retryable without automatic transport', async () => {
  const { storage, session } = makeSession();
  session.setDraft('alice', 'group', 'unsent draft');
  const pending = session.enqueue('alice', 'group', '@管家 question', 'Alice');
  assert.equal(pending.status, 'sending'); assert.equal(pending.agentStatus, 'pending');
  let sends = 0;
  const restored = createChatSession({ storage: () => storage });
  const delivery = createChatDelivery({ session: restored, sendMessage: () => { sends++; } });
  const state = restored.get('alice', 'group');
  assert.equal(state.draft, 'unsent draft'); assert.equal(state.outbox.length, 1);
  assert.equal(state.outbox[0].clientMessageId, pending.clientMessageId);
  assert.equal(state.outbox[0].text, pending.text);
  assert.equal(state.outbox[0].status, 'failed');
  assert.equal(state.outbox[0].agentStatus, 'unknown');
  assert.match(state.outbox[0].error, /手动重试/);
  await flush(); assert.equal(sends, 0); delivery.reset();
});

test('moving a draft into the outbox persists one atomic browser snapshot', () => {
  const { session, storage } = makeSession();
  session.setDraft('alice', 'group', 'send this draft');
  const writes = [], write = storage.setItem;
  storage.setItem = (key, value) => { writes.push(JSON.parse(value)); write(key, value); };
  const item = session.enqueue('alice', 'group', 'send this draft', 'Alice', { consumeDraft: true });
  assert.equal(writes.length, 1);
  assert.equal(writes[0].draft, '');
  assert.equal(writes[0].outbox[0].clientMessageId, item.clientMessageId);
  const restored = createChatSession({ storage: () => storage });
  assert.equal(restored.get('alice', 'group').draft, '');
  assert.equal(restored.get('alice', 'group').outbox[0].text, 'send this draft');
});

test('drafts and receipts are isolated by account and group, including encoded delimiters', () => {
  const { session, storage } = makeSession();
  for (const [uid, gid, text] of [['alice', 'one', 'a1'], ['alice', 'two', 'a2'], ['bob', 'one', 'b1'],
    ['a:b', 'c', 'colon-user'], ['a', 'b:c', 'colon-group']]) {
    session.setDraft(uid, gid, text); session.enqueue(uid, gid, text, uid);
  }
  const restored = createChatSession({ storage: () => storage });
  assert.equal(restored.get('alice', 'one').draft, 'a1');
  assert.equal(restored.get('alice', 'two').outbox[0].text, 'a2');
  assert.equal(restored.get('bob', 'one').draft, 'b1');
  assert.equal(restored.get('a:b', 'c').draft, 'colon-user');
  assert.equal(restored.get('a', 'b:c').draft, 'colon-group');
  assert.deepEqual(restored.get('unknown', 'one'), { draft: '', outbox: [] });
});

test('clearUser clears all current-user groups from cache/storage but preserves other users and unrelated keys', () => {
  const { session, storage } = makeSession();
  storage.setItem('unrelated', 'keep');
  for (const [uid, gid] of [['alice', 'one'], ['alice', 'two'], ['alice-other', 'one'], ['bob', 'one']]) {
    session.setDraft(uid, gid, `${uid}-${gid}`); session.enqueue(uid, gid, 'message', uid);
  }
  assert.equal(session.clearUser('alice'), true);
  assert.deepEqual(session.get('alice', 'one'), { draft: '', outbox: [] });
  assert.deepEqual(session.get('alice', 'two'), { draft: '', outbox: [] });
  const restored = createChatSession({ storage: () => storage });
  assert.equal(restored.get('alice', 'one').outbox.length, 0);
  assert.equal(restored.get('alice-other', 'one').draft, 'alice-other-one');
  assert.equal(restored.get('bob', 'one').outbox.length, 1);
  assert.equal(storage.getItem('unrelated'), 'keep');
});

test('quota failure degrades to in-page memory without losing draft or failed message text', () => {
  const storage = memoryStorage();
  storage.setItem = () => { throw Object.assign(new Error('quota'), { name: 'QuotaExceededError' }); };
  const { session } = makeSession(storage);
  assert.equal(session.setDraft('alice', 'group', 'precious draft'), false);
  const item = session.enqueue('alice', 'group', 'precious message', 'Alice');
  session.patch('alice', 'group', item.clientMessageId, { status: 'failed', error: 'offline' });
  assert.equal(session.get('alice', 'group').draft, 'precious draft');
  assert.equal(session.get('alice', 'group').outbox[0].text, 'precious message');
  assert.equal(session.get('alice', 'group').outbox[0].status, 'failed');
  assert.match(session.warning(), /只保留在本页/);
  assert.deepEqual(createChatSession({ storage: () => storage }).get('alice', 'group'), { draft: '', outbox: [] });
});

test('unavailable/corrupt storage is recoverable and exposes a warning', () => {
  for (const storage of [undefined, { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); } },
    { getItem: () => '{bad json', setItem() {} }]) {
    const session = createChatSession({ storage: () => storage, makeId: () => 'safe-id' });
    assert.deepEqual(session.get('alice', 'group'), { draft: '', outbox: [] });
    session.setDraft('alice', 'group', 'draft');
    assert.equal(session.get('alice', 'group').draft, 'draft');
    assert.ok(session.warning());
  }
});

test('failed sends require explicit retry; retry preserves client ID and concurrent attempts share one request', async () => {
  const first = deferred(), second = deferred(); let attempt = 0;
  const h = harness({ transport: () => ++attempt === 1 ? first.promise : second.promise });
  const item = h.enqueue();
  const initial = h.delivery.send('alice', 'group', item, 7);
  assert.equal(h.delivery.send('alice', 'group', item, 7), initial);
  assert.equal(h.calls.length, 1); assert.equal(h.timers.size, 1);
  first.reject(new TypeError('offline')); await initial;
  assert.equal(item.status, 'failed'); assert.equal(item.retryable, true);
  await flush(); assert.equal(h.calls.length, 1); assert.equal(h.timers.size, 0);
  const retry = h.delivery.send('alice', 'group', item, 7);
  assert.equal(h.delivery.send('alice', 'group', item, 7), retry);
  assert.equal(h.calls.length, 2);
  assert.equal(h.calls[0][2], h.calls[1][2]);
  assert.equal(h.calls[1][1], 'hello');
  second.resolve({ message: ack(item), agentStatus: 'not_requested' }); await retry;
  assert.equal(item.status, 'sent'); assert.equal(item.serverMessageId, ack(item).id);
  assert.equal(h.deliveries.length, 1); assert.equal(h.deliveries[0][3], 7);
  assert.equal(h.timers.size, 0);
});

test('same text still pending reuses one outbox entry; accounts/groups do not share active request identity', async () => {
  const h = harness({ transport: async (_gid, text, id) => ({ message: { id: `s-${id}`, text } }) });
  const a = h.enqueue('same'); assert.equal(h.enqueue('same'), a);
  const b = h.enqueue('same', 'bob'), c = h.enqueue('same', 'alice', 'other');
  await Promise.all([h.delivery.send('alice', 'group', a), h.delivery.send('bob', 'group', b), h.delivery.send('alice', 'other', c)]);
  assert.equal(h.calls.length, 3); assert.equal(a.status, 'sent'); assert.equal(b.status, 'sent'); assert.equal(c.status, 'sent');
});

test('network error and server storage_error become distinct retained failed receipts', async () => {
  for (const [error, pattern] of [[new TypeError('lost response'), /网络异常.*尚未确认/],
    [Object.assign(new Error('disk failure'), { status: 500, code: 'storage_error' }), /服务器保存失败.*尚未发送/]]) {
    const h = harness({ transport: async () => { throw error; } });
    const item = h.enqueue('retained text'); await h.delivery.send('alice', 'group', item);
    assert.equal(item.status, 'failed'); assert.equal(item.text, 'retained text');
    assert.equal(item.retryable, true); assert.match(item.error, pattern);
    assert.equal(h.deliveries.length, 0); assert.equal(h.timers.size, 0);
  }
});

test('permanent HTTP errors disallow retry while missing server acknowledgement remains retryable', async () => {
  for (const status of [400, 403, 404, 409]) {
    const h = harness({ transport: async () => { throw Object.assign(new Error(`HTTP ${status}`), { status }); } });
    const item = h.enqueue(); await h.delivery.send('alice', 'group', item);
    assert.equal(item.status, 'failed'); assert.equal(item.retryable, false); assert.equal(item.error, `HTTP ${status}`);
  }
  const h = harness({ transport: async () => ({}) });
  const item = h.enqueue(); await h.delivery.send('alice', 'group', item);
  assert.equal(item.status, 'failed'); assert.equal(item.retryable, true);
});

test('GET acknowledgement outranks a lost POST response and never becomes a failed user message', async () => {
  const request = deferred(); const h = harness({ transport: () => request.promise });
  const item = h.enqueue('@管家 question'); const pending = h.delivery.send('alice', 'group', item);
  assert.equal(h.session.reconcile('alice', 'group', [ack(item)]), true);
  assert.equal(item.status, 'sent');
  request.reject(new TypeError('POST response lost')); await pending;
  assert.equal(item.status, 'sent'); assert.equal(item.error, ''); assert.equal(item.agentStatus, 'unknown');
  assert.equal(h.deliveries.length, 0);
});

test('GET AI reply completion survives POST transport failure; foreign receipts cannot acknowledge local outbox', async () => {
  const request = deferred(); const h = harness({ transport: () => request.promise });
  const item = h.enqueue('@管家 question'); const pending = h.delivery.send('alice', 'group', item);
  h.session.reconcile('alice', 'group', [ack(item, { authorId: 'bob' })]);
  assert.equal(item.status, 'sending');
  h.session.reconcile('alice', 'group', [ack(item), { id: 'reply', authorId: 'agent', replyToMessageId: ack(item).id }]);
  assert.equal(item.agentStatus, 'completed');
  request.reject(new TypeError('lost')); await pending;
  assert.equal(item.status, 'sent'); assert.equal(item.agentStatus, 'completed');
});

test('GET-completed AI replies cannot be downgraded by late pending, unknown or failed POST statuses', async () => {
  for (const agentStatus of ['pending', 'unknown', 'failed']) {
    const request = deferred(); const h = harness({ transport: () => request.promise });
    const item = h.enqueue('@管家 question'); const pending = h.delivery.send('alice', 'group', item);
    h.session.reconcile('alice', 'group', [ack(item), { id: 'reply', authorId: 'agent', replyToMessageId: ack(item).id }]);
    request.resolve({ message: ack(item), agentStatus, agentError: { message: 'stale error' } }); await pending;
    assert.equal(item.status, 'sent'); assert.equal(item.agentStatus, 'completed'); assert.equal(item.agentError, '');
  }
});

test('reply-first GET batches still reconcile completed status after matching their question', () => {
  const { session } = makeSession(); const item = session.enqueue('alice', 'group', '@管家 question', 'Alice');
  session.reconcile('alice', 'group', [{ id: 'reply', authorId: 'agent', replyToMessageId: ack(item).id }, ack(item)]);
  assert.equal(item.status, 'sent'); assert.equal(item.serverMessageId, ack(item).id); assert.equal(item.agentStatus, 'completed');
});

test('AI failure is separate from successful persistence of the user message', async () => {
  let item;
  const h = harness({ transport: async () => ({ message: ack(item), agentStatus: 'failed', agentError: { message: 'AI timed out' } }) });
  item = h.enqueue('@管家 question'); await h.delivery.send('alice', 'group', item);
  assert.equal(item.status, 'sent'); assert.equal(item.error, '');
  assert.equal(item.agentStatus, 'failed'); assert.equal(item.agentError, 'AI timed out');
  assert.equal(h.deliveries[0][2][0].id, ack(item).id);
});

test('reply and no-AI success fallback statuses are sensible', async () => {
  for (const text of ['normal message', '@管家 question']) {
    let item;
    const h = harness({ transport: async () => ({ message: ack(item), ...(text.includes('@') ? { reply: { id: 'AI-reply' } } : {}) }) });
    item = h.enqueue(text); await h.delivery.send('alice', 'group', item);
    assert.equal(item.status, 'sent');
    assert.equal(item.agentStatus, text.includes('@') ? 'completed' : 'not_requested');
    assert.equal(h.deliveries[0][2].length, text.includes('@') ? 2 : 1);
  }
});

test('logout reset aborts requests and late success/rejection cannot recreate cleared user state', async () => {
  for (const outcome of ['success', 'failure']) {
    const request = deferred(); const h = harness({ transport: () => request.promise });
    const item = h.enqueue(); const pending = h.delivery.send('alice', 'group', item);
    const signal = h.calls[0][3], changesBefore = h.changes.length;
    h.session.setDraft('bob', 'group', 'other account');
    h.delivery.reset(); h.session.clearUser('alice');
    assert.equal(signal.aborted, true);
    if (outcome === 'success') request.resolve({ message: ack(item) }); else request.reject(new Error('late failure'));
    await pending;
    assert.deepEqual(h.session.get('alice', 'group'), { draft: '', outbox: [] });
    assert.equal(h.session.get('bob', 'group').draft, 'other account');
    assert.equal(h.deliveries.length, 0); assert.equal(h.changes.length, changesBefore); assert.equal(h.timers.size, 0);
  }
});

test('a reset request cannot clear a newer active request for the same client ID', async () => {
  const first = deferred(), second = deferred(); let attempt = 0;
  const h = harness({ transport: () => ++attempt === 1 ? first.promise : second.promise });
  const item = h.enqueue(); const old = h.delivery.send('alice', 'group', item);
  h.delivery.reset(); const current = h.delivery.send('alice', 'group', item);
  first.resolve({ message: ack(item) }); await old;
  assert.equal(h.delivery.send('alice', 'group', item), current); assert.equal(h.calls.length, 2);
  second.resolve({ message: ack(item) }); await current;
  assert.equal(item.status, 'sent'); assert.equal(h.deliveries.length, 1); assert.equal(h.timers.size, 0);
});

test('request timeout aborts transport and becomes a manually retryable uncertain result', async () => {
  const h = harness({ transport: (_gid, _text, _id, signal) => new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })), { once: true });
  }) });
  const item = h.enqueue(); const pending = h.delivery.send('alice', 'group', item);
  h.tick(30000); await pending;
  assert.equal(h.calls[0][3].aborted, true); assert.equal(item.status, 'failed'); assert.equal(item.retryable, true);
  assert.match(item.error, /发送超时.*尚未确认/); assert.equal(h.calls.length, 1); assert.equal(h.timers.size, 0);
});

test('GET acknowledgement also outranks request timeout', async () => {
  const h = harness({ transport: (_gid, _text, _id, signal) => new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })), { once: true });
  }) });
  const item = h.enqueue(); const pending = h.delivery.send('alice', 'group', item);
  h.session.reconcile('alice', 'group', [ack(item)]);
  h.tick(30000); await pending;
  assert.equal(item.status, 'sent'); assert.equal(item.error, ''); assert.equal(h.timers.size, 0);
});

test('successful receipt bound never silently discards unsent text', () => {
  const { session } = makeSession();
  const unsent = session.enqueue('alice', 'group', 'never discard', 'Alice');
  session.patch('alice', 'group', unsent.clientMessageId, { status: 'failed' });
  for (let i = 0; i < 110; i++) {
    const item = session.enqueue('alice', 'group', `sent ${i}`, 'Alice');
    session.patch('alice', 'group', item.clientMessageId, { status: 'sent' });
  }
  const entries = session.get('alice', 'group').outbox;
  assert.equal(entries.filter(item => item.status === 'sent').length, 100);
  assert.equal(entries.find(item => item.clientMessageId === unsent.clientMessageId).text, 'never discard');
});
