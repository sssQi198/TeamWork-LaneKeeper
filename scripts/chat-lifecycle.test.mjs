// Run: node scripts/chat-lifecycle.test.mjs
// Executes the actual main/store/views/poller sources in an isolated VM with a minimal DOM.
// This checks event/state wiring, not browser layout, HTML parsing or real network transport.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import path from 'node:path';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { webcrypto } from 'node:crypto';

const root = fileURLToPath(new URL('../', import.meta.url));
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((a, b) => { resolve = a; reject = b; });
  return { promise, resolve, reject };
};
const flush = async () => { for (let i = 0; i < 40; i++) await Promise.resolve(); };
const message = id => ({ id, text: id, authorId: 'other', authorName: 'Member', at: '2026-12-14T00:00:00.000Z' });

function eventTarget() {
  const listeners = new Map();
  return {
    addEventListener(type, callback) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(callback);
    },
    dispatch(type, event = {}) { return Promise.all((listeners.get(type) || []).map(fn => fn(event))); }
  };
}

function fixture(gid) {
  return {
    group: { id: gid, name: `Group ${gid}` }, project: { name: gid, brief: 'Test assignment', status: 'planning', repo: '', planSize: 1 },
    me: { id: 'membership', name: 'Member', role: 'member', isLeader: true },
    members: [{ id: 'membership', name: 'Member' }], tasks: [], messages: [message(`${gid}-initial`)],
    stats: { approvals: { signed: [], required: 1, missing: ['membership'] }, submissions: 0, failing: 0, warning: 0 },
    reminder: null
  };
}

function memoryStorage() {
  const data = new Map();
  return { get length() { return data.size; }, key: i => [...data.keys()][i] ?? null,
    getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key) };
}

function harness({ slowBackground = false, pendingPages = false, ignoreAbort = false, browserStorage = memoryStorage(), pendingSends = false, withHistory = false, snapshotOverride = null } = {}) {
  const window = eventTarget(), document = { ...eventTarget(), visibilityState: 'visible', hidden: false, activeElement: null };
  const nodes = new Map(), timers = new Map(), calls = [], sends = [], histories = [], errors = [];
  let timerId = 0, workspaceRenders = 0;
  const background = { submissions: deferred(), repo: deferred() };
  const shellLogout = { ...eventTarget() }, shellSwitch = { ...eventTarget() };
  const element = () => ({ ...eventTarget(), dataset: {}, querySelectorAll: () => [], querySelector: () => null });
  const app = element();
  Object.defineProperty(app, 'innerHTML', {
    set(html) {
      nodes.delete('view-root'); nodes.delete('chat-log'); nodes.delete('chat-sync-status'); nodes.delete('compose');
      document.activeElement = null;
      if (html.includes('id="view-root"')) {
        workspaceRenders++;
        const viewRoot = element();
        Object.defineProperty(viewRoot, 'innerHTML', {
          set(viewHtml) {
            if (viewHtml.includes('id="chat-log"')) {
              nodes.set('chat-log', { innerHTML: '', scrollTop: 0, scrollHeight: 1000, clientHeight: 300 });
              nodes.set('chat-sync-status', { textContent: '' });
              nodes.set('chat-history-controls', { innerHTML: '' });
              nodes.set('compose', { dataset: {}, value: '', selectionStart: 0, selectionEnd: 0,
                matches: selector => selector === '.chat-compose textarea', focus() { document.activeElement = this; } });
              nodes.set('chat-draft-status', { textContent: '' });
            }
          }
        });
        nodes.set('view-root', viewRoot);
      }
    }
  });
  app.querySelectorAll = selector => selector === '[data-shell="logout"]' ? [shellLogout]
    : selector === '[data-shell="switch"]' ? [shellSwitch] : [];
  nodes.set('app', app);
  document.getElementById = id => nodes.get(id) || null;
  document.querySelector = selector => selector === '.chat-compose textarea' ? nodes.get('compose') : null;
  // Explicit hashchange dispatch lets tests control the browser event boundary.
  const location = { hash: '#/g/A/chat', reload() { throw new Error('unexpected reload'); } };
  const api = {
    me: async () => ({ user: { id: 'me', name: 'Member', email: 'member@test.local' }, groups: [{ id: 'A', name: 'A' }, { id: 'B', name: 'B' }] }),
    snapshot: async gid => {
      const base = { ...fixture(gid), messageHistory: { beforeId: `${gid}-initial`, hasMore: withHistory } };
      return snapshotOverride ? snapshotOverride(gid, base) : base;
    },
    messageHistoryPage(gid, cursor, signal) {
      const request = { gid, cursor, signal, ...deferred() }; histories.push(request);
      if (!ignoreAbort) signal.addEventListener('abort', () => request.reject(Object.assign(new Error('aborted'), { name: 'AbortError' })), { once: true });
      return request.promise;
    },
    submissions: () => slowBackground ? background.submissions.promise : Promise.resolve({ submissions: [] }),
    repo: () => slowBackground ? background.repo.promise : Promise.resolve({ repo: null }),
    logout: async () => ({}),
    sendMessage(gid, text, clientMessageId, signal) {
      const request = { gid, text, clientMessageId, signal, ...deferred() };
      sends.push(request);
      signal.addEventListener('abort', () => request.reject(Object.assign(new Error('aborted'), { name: 'AbortError' })), { once: true });
      if (!pendingSends) request.resolve({ message: { ...message(`server-${clientMessageId}`), text, authorId: 'me', clientMessageId }, reply: null, agentStatus: 'not_requested' });
      return request.promise;
    },
    messagePage(gid, cursor, signal) {
      const request = { gid, cursor, signal, ...deferred() };
      calls.push(request);
      if (!ignoreAbort) signal.addEventListener('abort', () => request.reject(Object.assign(new Error('aborted'), { name: 'AbortError' })), { once: true });
      if (!pendingPages) request.resolve({ messages: [], nextCursor: cursor, hasMore: false });
      return request.promise;
    }
  };
  class ApiError extends Error {}
  const mocks = {
    'public/js/api.js': { api, ApiError },
    'public/js/ui.js': {
      esc: value => String(value ?? ''), icon: () => '', raw: value => value,
      toast: (...args) => errors.push(args), copy() {}, openModal() {}, confirmModal() {}
    }
  };
  const context = vm.createContext({
    window, document, location, console, AbortController, crypto: webcrypto, localStorage: browserStorage,
    FormData: class { constructor(form) { this.form = form; } get(key) { return key === 'text' ? nodes.get('compose')?.value : null; } },
    setTimeout: (fn, delay) => { const id = ++timerId; timers.set(id, { fn, delay }); return id; },
    clearTimeout: id => timers.delete(id), requestAnimationFrame: fn => fn()
  });
  const cache = new Map();
  function load(relative) {
    if (mocks[relative]) return mocks[relative];
    if (cache.has(relative)) return cache.get(relative);
    let source = readFileSync(path.join(root, relative), 'utf8').replace(/^\uFEFF/, '');
    const names = [...source.matchAll(/export\s+(?:async\s+)?(?:function|class|const|let)\s+(\w+)/g)].map(m => m[1]);
    source = source.replace(/export\s*\{([^}]+)\};?/g, (_all, list) => { names.push(...list.split(',').map(s => s.trim())); return ''; });
    source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"];?/g,
      (_all, bindings, from) => `const {${bindings}} = require(${JSON.stringify(path.posix.normalize(path.posix.join(path.posix.dirname(relative), from)))});`);
    source = source.replace(/\bexport\s+/g, '');
    if (relative === 'public/js/main.js') source = source.replace(/boot\(\);\s*$/, 'globalThis.bootPromise = boot();');
    const factory = new vm.Script(`(function(require) {\n${source}\nreturn {${names.join(',')}};\n})`, { filename: relative }).runInContext(context);
    const result = factory(load);
    cache.set(relative, result);
    return result;
  }
  load('public/js/main.js');
  const storeModule = load('public/js/store.js');
  return {
    window, document, location, nodes, calls, sends, histories, timers, errors, background, browserStorage, store: storeModule.store,
    loadHistory() {
      return nodes.get('view-root').dispatch('click', { target: { closest: selector => selector === '[data-load-history]' ? {} : null } });
    },
    async type(text) {
      const textarea = nodes.get('compose'); textarea.value = text;
      await nodes.get('view-root').dispatch('input', { target: textarea }); await flush();
    },
    submit() {
      const form = { dataset: { form: 'chat' } };
      return nodes.get('view-root').dispatch('submit', { preventDefault() {}, target: { closest: selector => selector === 'form[data-form]' ? form : null } });
    },
    retry(id) {
      return nodes.get('view-root').dispatch('click', { target: { closest: selector => selector === '[data-retry-chat]' ? { dataset: { retryChat: id } } : null } });
    },
    get workspaceRenders() { return workspaceRenders; },
    get bootPromise() { return context.bootPromise; },
    async navigate(hash) { location.hash = hash; const pending = window.dispatch('hashchange'); await flush(); return pending; },
    async visibility(hidden) {
      document.hidden = hidden; document.visibilityState = hidden ? 'hidden' : 'visible';
      await document.dispatch('visibilitychange'); await flush();
    },
    async logout() { await shellLogout.dispatch('click'); await flush(); },
    async tick(delay) {
      const entry = [...timers].find(([, value]) => value.delay === delay);
      assert.ok(entry, `expected timer with delay ${delay}`);
      timers.delete(entry[0]); entry[1].fn(); await flush();
    }
  };
}

test('initial slow background loading does not swallow hash navigation away from chat', async () => {
  const h = harness({ slowBackground: true, pendingPages: true });
  await flush();
  assert.equal(h.store.view, 'chat');
  assert.ok(h.nodes.get('compose'));
  assert.equal(h.calls.length, 1);
  const oldSignal = h.calls[0].signal;
  await h.navigate('#/g/A/board');
  assert.equal(h.store.view, 'board');
  assert.equal(oldSignal.aborted, true);
  h.background.submissions.resolve({ submissions: [] }); h.background.repo.resolve({ repo: null });
  await h.bootPromise; await flush();
  assert.equal(h.store.view, 'board');
  assert.equal(h.calls.length, 1);
  const nonPollTimers = [...h.timers.values()].filter(t => t.delay !== 5000);
  assert.equal(nonPollTimers.length, 0);
});

test('initial background responses and incoming polls retain the existing compose node, draft and focus', async () => {
  const h = harness({ slowBackground: true, pendingPages: true });
  await flush();
  const compose = h.nodes.get('compose');
  compose.value = '尚未发送的草稿'; compose.selectionStart = 3; compose.selectionEnd = 5; compose.focus();
  const rendered = h.workspaceRenders;
  h.background.submissions.resolve({ submissions: [] }); h.background.repo.resolve({ repo: null });
  await h.bootPromise; await flush();
  assert.equal(h.workspaceRenders, rendered);
  assert.equal(h.nodes.get('compose'), compose);
  h.calls[0].resolve({ messages: [message('incoming')], nextCursor: 'incoming', hasMore: false });
  await flush();
  assert.equal(h.nodes.get('compose'), compose);
  assert.equal(compose.value, '尚未发送的草稿');
  assert.equal(h.document.activeElement, compose);
  assert.equal(compose.selectionStart, 3); assert.equal(compose.selectionEnd, 5);
  assert.match(h.nodes.get('chat-log').innerHTML, /incoming/);
  await h.visibility(true);
  assert.equal(h.timers.size, 0);
});

test('main lifecycle stops hidden or departed polling, resumes its GET cursor and serializes focus refresh', async () => {
  const h = harness({ pendingPages: true });
  await h.bootPromise; await flush();
  h.calls[0].resolve({ messages: [message('received')], nextCursor: 'received', hasMore: false });
  await flush();
  await h.visibility(true);
  assert.equal(h.calls[0].signal.aborted, true);
  assert.equal(h.timers.size, 0);
  await h.window.dispatch('focus'); await flush();
  assert.equal(h.calls.length, 1, 'focus while hidden must not start a poll');
  await h.visibility(false);
  assert.equal(h.calls.length, 2);
  assert.equal(h.calls[1].cursor, 'received');
  await h.window.dispatch('focus'); await h.window.dispatch('online'); await flush();
  assert.equal(h.calls.length, 2, 'focus/online must not overlap an in-flight GET');
  await h.navigate('#/g/A/board');
  assert.equal(h.calls[1].signal.aborted, true);
  h.calls[1].resolve({ messages: [message('late-hidden')], nextCursor: 'late-hidden' }); await flush();
  assert.ok(!h.store.snap.messages.some(m => m.id === 'late-hidden'));
  await h.navigate('#/groups');
  assert.equal(h.store.route, 'groups');
  await h.navigate('#/g/A/chat');
  assert.equal(h.store.route, 'workspace');
  assert.equal(h.calls.length, 3);
  assert.equal(h.calls[2].cursor, 'received');
  await h.window.dispatch('pagehide');
  assert.equal(h.calls[2].signal.aborted, true);
  assert.equal(h.timers.size, 0);
  await h.window.dispatch('pageshow'); await flush();
  assert.equal(h.calls.length, 4);
  assert.equal(h.calls[3].cursor, 'received');
  await h.logout();
  assert.equal(h.store.user, null); assert.equal(h.store.snap, null);
  assert.equal(h.calls[3].signal.aborted, true);
  assert.equal(h.timers.size, 0);
});

test('switching groups and logout reject late polls; logged-out focus cannot restart synchronization', async () => {
  // Deliberately ignore abort here to exercise the stale-session guard as well.
  const h = harness({ pendingPages: true, ignoreAbort: true });
  await h.bootPromise; await flush();
  const requestA = h.calls[0];
  await h.navigate('#/g/B/chat');
  assert.equal(requestA.signal.aborted, true);
  assert.equal(h.store.snap.group.id, 'B');
  assert.equal(h.calls[1].gid, 'B');
  requestA.resolve({ messages: [message('A-late')], nextCursor: 'A-late' }); await flush();
  assert.ok(!h.store.snap.messages.some(m => m.id === 'A-late'));
  const requestB = h.calls[1];
  await h.logout();
  requestB.resolve({ messages: [message('B-late')], nextCursor: 'B-late' }); await flush();
  assert.equal(h.store.snap, null);
  const count = h.calls.length;
  await h.window.dispatch('focus'); await h.window.dispatch('online'); await h.visibility(false);
  assert.equal(h.calls.length, count);
  assert.equal(h.timers.size, 0);
  assert.deepEqual(h.errors, []);
});

test('drafts survive group/page navigation and a fresh browser instance, logout clears this account', async () => {
  const storage = memoryStorage();
  const h = harness({ browserStorage: storage }); await h.bootPromise; await flush();
  await h.type('A组的草稿');
  await h.navigate('#/g/B/chat'); assert.equal(h.nodes.get('compose').value, '');
  await h.type('B组的草稿');
  await h.navigate('#/g/B/board'); await h.navigate('#/g/A/chat');
  assert.equal(h.nodes.get('compose').value, 'A组的草稿');
  await h.window.dispatch('pagehide'); await flush();
  const reopened = harness({ browserStorage: storage }); await reopened.bootPromise; await flush();
  assert.equal(reopened.nodes.get('compose').value, 'A组的草稿');
  await reopened.navigate('#/g/B/chat'); assert.equal(reopened.nodes.get('compose').value, 'B组的草稿');
  await reopened.logout(); assert.equal(storage.length, 0);
  await h.visibility(true);
});

test('real compose flow retains a failed message, manually retries its ID and preserves a newer draft', async () => {
  const h = harness({ pendingSends: true }); await h.bootPromise; await flush();
  await h.type('不能丢的消息'); const sending = h.submit(); await flush();
  assert.equal(h.sends.length, 1);
  assert.equal(h.nodes.get('compose').value, '');
  assert.match(h.nodes.get('chat-log').innerHTML, /发送中/);
  await h.type('下一条尚未发送');
  h.sends[0].reject(Object.assign(new Error('disk full'), { code: 'storage_error', status: 503 }));
  await sending; await flush();
  assert.match(h.nodes.get('chat-log').innerHTML, /服务器保存失败/);
  assert.match(h.nodes.get('chat-log').innerHTML, /不能丢的消息/);
  const id = h.sends[0].clientMessageId;
  const retry = h.retry(id); await flush();
  const duplicateClick = h.retry(id); await flush();
  assert.equal(h.sends.length, 2); assert.equal(h.sends[1].clientMessageId, id);
  h.sends[1].resolve({ message: { ...message('saved-message'), authorId: 'me', text: '不能丢的消息', clientMessageId: id }, reply: null, agentStatus: 'not_requested' });
  await Promise.all([retry, duplicateClick]); await flush();
  assert.match(h.nodes.get('chat-log').innerHTML, /已发送/);
  assert.doesNotMatch(h.nodes.get('chat-log').innerHTML, /重试发送/);
  assert.equal(h.nodes.get('compose').value, '下一条尚未发送');
  await h.navigate('#/g/A/board'); await h.navigate('#/g/A/chat');
  assert.equal(h.nodes.get('compose').value, '下一条尚未发送');
  await h.logout(); assert.equal(h.browserStorage.length, 0);
});

test('reopening a pending send shows a manual retry and never automatically sends', async () => {
  const storage = memoryStorage(), h = harness({ browserStorage: storage, pendingSends: true });
  await h.bootPromise; await flush(); await h.type('刷新前发送'); const sending = h.submit(); await flush();
  await h.window.dispatch('pagehide');
  const fresh = harness({ browserStorage: storage, pendingSends: true }); await fresh.bootPromise; await flush();
  assert.equal(fresh.sends.length, 0);
  assert.match(fresh.nodes.get('view-root') ? fresh.store.snap.group.id : '', /A/);
  // Trigger a local log refresh through the next incoming poll; restored failure also exists in chatView HTML.
  await fresh.type('新草稿');
  const id = h.sends[0].clientMessageId;
  const retry = fresh.retry(id); await flush();
  assert.equal(fresh.sends[0].clientMessageId, id);
  await fresh.logout(); await retry;
  await h.logout(); await sending;
});

test('logout notification from another tab clears drafts and stops in-flight sends', async () => {
  const h = harness({ pendingSends: true }); await h.bootPromise; await flush();
  await h.type('进行中的消息'); const sending = h.submit(); await flush();
  await h.type('不能在退出后复活的草稿');
  await h.window.dispatch('storage', { key: 'lanekeeper:chat:logout', newValue: JSON.stringify({ userId: 'another-user' }) });
  assert.ok(h.store.user);
  await h.window.dispatch('storage', { key: 'lanekeeper:chat:logout', newValue: JSON.stringify({ userId: 'me' }) });
  await sending; await flush();
  assert.equal(h.store.user, null); assert.equal(h.browserStorage.length, 0);
  assert.equal(h.sends[0].signal.aborted, true);
});

test('history button requests the snapshot cursor and navigation cancels late historical pages', async () => {
  const h = harness({ withHistory: true, ignoreAbort: true }); await h.bootPromise; await flush();
  await h.type('历史加载时的草稿'); const pending = h.loadHistory(); await flush();
  assert.equal(h.histories.length, 1); assert.equal(h.histories[0].cursor, 'A-initial');
  await h.navigate('#/g/B/chat');
  assert.equal(h.histories[0].signal.aborted, true);
  h.histories[0].resolve({ messages: [message('A-old')], previousCursor: 'A-old', hasMore: false });
  await pending; await flush();
  assert.equal(h.store.snap.group.id, 'B');
  assert.ok(!h.store.snap.messages.some(m => m.id === 'A-old'));
  await h.navigate('#/g/A/chat'); assert.equal(h.nodes.get('compose').value, '历史加载时的草稿');
  const closing = h.loadHistory(); await flush();
  const request = h.histories.at(-1);
  await h.logout(); assert.equal(request.signal.aborted, true);
  request.resolve({ messages: [message('logout-old')], previousCursor: 'logout-old', hasMore: false });
  await closing; assert.equal(h.store.snap, null);
});

test('5-second workspace polling retains compose node, draft, selection, and focus even when snapshot changes', async () => {
  let signed = [];
  const h = harness({
    snapshotOverride: (_gid, base) => ({
      ...base,
      stats: { ...base.stats, approvals: { ...base.stats.approvals, signed: [...signed] } }
    })
  });
  await h.bootPromise; await flush();
  const compose = h.nodes.get('compose');
  compose.value = '正在输入一半的中文';
  compose.selectionStart = 4;
  compose.selectionEnd = 4;
  compose.focus();
  const rendered = h.workspaceRenders;
  await h.tick(5000);
  assert.equal(h.workspaceRenders, rendered);
  assert.equal(h.nodes.get('compose'), compose);
  assert.equal(compose.value, '正在输入一半的中文');
  assert.equal(h.document.activeElement, compose);
  assert.equal(compose.selectionStart, 4);
  assert.equal(compose.selectionEnd, 4);
  signed = ['membership'];
  await h.tick(5000);
  assert.equal(h.workspaceRenders, rendered);
  assert.equal(h.nodes.get('compose'), compose);
  assert.equal(compose.value, '正在输入一半的中文');
  assert.equal(h.document.activeElement, compose);
  assert.equal(compose.selectionStart, 4);
  assert.equal(compose.selectionEnd, 4);
  await h.logout();
  assert.equal(h.timers.size, 0);
});
