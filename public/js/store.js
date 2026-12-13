/** App state + hash router. Rendering is event driven: every mutation calls emit(). */

const listeners = new Set();
let rerenderFn = null;
export function setRerender(fn) { rerenderFn = fn; }
export function rerender() { if (rerenderFn) rerenderFn(); }

export const store = {
  user: null,
  groups: [],
  groupId: null,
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
  Object.assign(store, patch);
  emit();
}

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function emit() {
  for (const fn of listeners) {
    try { fn(store); } catch (err) { console.error(err); }
  }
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
  store.snap = snap;
  store.reminder = snap.reminder || null;
  emit();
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
