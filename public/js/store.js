import { mergeMessages } from './chat-sync.js';

/** App state + hash router. Rendering is event driven: every mutation calls emit(). */

const listeners = new Set();
let rerenderFn = null;
/** True while the registered render is on the stack. Nested emit must not paint again. */
let rendering = false;
let snapEpoch = 0;

export function setRerender(fn) { rerenderFn = fn; }
export function rerender() { paint(); }
export function getSnapEpoch() { return snapEpoch; }

function paint() {
  if (!rerenderFn || rendering) return;
  rendering = true;
  try {
    rerenderFn();
  } finally {
    rendering = false;
  }
}

export const store = {
  user: null,
  groups: [],
  groupId: null,
  workspaceVersion: 0,
  snap: null,
  view: 'board',
  route: 'loading',
  taskSort: 'order',
  expanded: new Set(),
  chat: [],
  submissions: [],
  repo: '',
  repoInfo: null,
  reminder: null,
  busy: false,
  error: null,
  authTab: 'login'
};

export function set(patch) {
  let changed = false;
  for (const key of Object.keys(patch)) {
    if (!Object.is(store[key], patch[key])) changed = true;
    store[key] = patch[key];
  }
  if (changed) emit();
}

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function emit() {
  for (const fn of listeners) {
    try { fn(store); } catch (err) { console.error(err); }
  }
  paint();
}

/** Navigate to #/g/<id>/<view> or #/groups. */
export function parseRoute() {
  const hash = location.hash.replace(/^#\/?/, '');
  const parts = hash.split('/').filter(Boolean);
  if (parts[0] === 'g' && parts[1]) {
    return { groupId: parts[1], view: ['board', 'team', 'submissions', 'chat'].includes(parts[2]) ? parts[2] : 'board' };
  }
  return { groupId: null, view: null };
}

export function navigate(groupId, view = 'board') {
  const target = groupId ? `#/g/${groupId}/${view}` : '#/groups';
  if (location.hash === target) {
    if (groupId) loadView(view);
    return;
  }
  location.hash = target;
}

export function loadView(view) {
  store.view = ['board', 'team', 'submissions', 'chat'].includes(view) ? view : 'board';
  emit();
}

export function setSnap(snap) {
  if (!store.user || snap.group.id !== store.groupId) return;
  // Keep the server's insertion-order cursor separate from chronologically sorted UI messages.
  snap.messageCursor = snap.messageCursor ?? snap.messages?.at(-1)?.id ?? '';
  const previousSnap = store.snap?.group.id === snap.group.id ? store.snap : null;
  const previous = previousSnap?.messages || [];
  // Never derive the history cursor from sorted UI messages or local outbox receipts.
  snap.messageHistory = previousSnap?.messageHistory || {
    beforeId: snap.messageHistory?.beforeId ?? snap.messages?.[0]?.id ?? '',
    hasMore: snap.messageHistory?.hasMore ?? (snap.messages?.length >= 80),
    loading: false, error: ''
  };
  snap.messages = mergeMessages(previous, snap.messages);
  store.snap = snap;
  store.reminder = snap.reminder || null;
  if (Array.isArray(store.groups)) {
    const listed = store.groups.find(g => g.id === snap.group.id);
    if (listed) {
      listed.name = snap.group.name;
      if (snap.project?.status) listed.status = snap.project.status;
    }
  }
  snapEpoch += 1;
  emit();
}

export function mergeGroupMessages(groupId, messages, options = {}) {
  if (!store.user || store.groupId !== groupId || store.snap?.group.id !== groupId) return false;
  const current = store.snap.messages;
  const merged = mergeMessages(current, messages, options);
  if (JSON.stringify(current) === JSON.stringify(merged)) return false;
  store.snap.messages = merged;
  return true;
}

export function toggleTask(id) {
  if (store.expanded.has(id)) store.expanded.delete(id);
  else store.expanded.add(id);
  emit();
}

export function setBusy(value) {
  store.busy = value;
  emit();
}
