const PREFIX = 'lanekeeper:chat:v1:';

/** Browser-only drafts and delivery receipts, scoped to account + group. No automatic resend. */
export function createChatSession({ storage = () => typeof window === 'undefined' ? null : globalThis.localStorage, makeId = () => {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  if (!globalThis.crypto?.getRandomValues) throw new Error('浏览器不支持安全消息 ID，请使用较新的浏览器');
  return [...globalThis.crypto.getRandomValues(new Uint8Array(16))].map(n => n.toString(16).padStart(2, '0')).join('');
}, now = () => new Date().toISOString() } = {}) {
  const cache = new Map();
  let storageWarning = '';
  const keyFor = (uid, gid) => `${PREFIX}${encodeURIComponent(uid)}:${encodeURIComponent(gid)}`;
  const warn = () => { storageWarning = '浏览器本地保存不可用，草稿和失败消息暂时只保留在本页，请勿刷新或关闭。'; };

  function get(uid, gid) {
    const key = keyFor(uid, gid);
    if (cache.has(key)) return cache.get(key);
    let state = { draft: '', outbox: [] };
    try {
      const raw = storage()?.getItem(key);
      if (raw) {
        const saved = JSON.parse(raw);
        state.draft = typeof saved.draft === 'string' ? saved.draft : '';
        state.outbox = Array.isArray(saved.outbox) ? saved.outbox.filter(item =>
          item && typeof item.clientMessageId === 'string' && typeof item.text === 'string' &&
          ['sending', 'sent', 'failed'].includes(item.status)).map(item => ({ ...item,
            status: item.status === 'sending' ? 'failed' : item.status,
            error: item.status === 'sending' ? '上次发送结果尚未确认，请手动重试核对（不会重复保存）。' : item.error,
            agentStatus: item.agentStatus === 'pending' ? 'unknown' : item.agentStatus
          })) : [];
      }
    } catch { warn(); }
    cache.set(key, state);
    return state;
  }

  function save(uid, gid) {
    const state = get(uid, gid);
    // Bound successful receipts, never silently discard unsent text.
    const sent = state.outbox.filter(item => item.status === 'sent').slice(-100);
    state.outbox = state.outbox.filter(item => item.status !== 'sent').concat(sent);
    try {
      const target = storage();
      if (!target) { warn(); return false; }
      target.setItem(keyFor(uid, gid), JSON.stringify(state));
      return true;
    } catch { warn(); return false; }
  }

  function patch(uid, gid, id, changes) {
    const item = get(uid, gid).outbox.find(entry => entry.clientMessageId === id);
    if (!item) return null;
    Object.assign(item, changes); save(uid, gid); return item;
  }

  return {
    get,
    warning: () => storageWarning,
    setDraft(uid, gid, text) { get(uid, gid).draft = text; return save(uid, gid); },
    enqueue(uid, gid, text, authorName, { consumeDraft = false } = {}) {
      const state = get(uid, gid);
      if (consumeDraft) state.draft = '';
      const existing = state.outbox.find(item => item.status === 'sending' && item.text === text);
      if (existing) { if (consumeDraft) save(uid, gid); return existing; }
      const item = { clientMessageId: makeId(), text, authorName, at: now(), status: 'sending',
        agentStatus: /@(管家|agent)/i.test(text) ? 'pending' : 'not_requested', error: '' };
      state.outbox.push(item); save(uid, gid); return item;
    },
    patch,
    reconcile(uid, gid, messages) {
      let changed = false;
      const state = get(uid, gid);
      for (const message of messages) {
        const item = message.authorId === uid && message.clientMessageId ? state.outbox.find(entry => entry.clientMessageId === message.clientMessageId) : null;
        if (item && (item.status !== 'sent' || item.serverMessageId !== message.id)) {
          Object.assign(item, { status: 'sent', serverMessageId: message.id, error: '' }); changed = true;
        }
      }
      // Replies may be sorted before their questions when timestamps tie.
      for (const message of messages) {
        if (message.replyToMessageId) {
          const question = state.outbox.find(entry => entry.serverMessageId === message.replyToMessageId);
          if (question && question.agentStatus !== 'completed') { question.agentStatus = 'completed'; question.agentError = ''; changed = true; }
        }
      }
      if (changed) save(uid, gid);
      return changed;
    },
    clearUser(uid) {
      const prefix = `${PREFIX}${encodeURIComponent(uid)}:`;
      for (const key of cache.keys()) if (key.startsWith(prefix)) cache.delete(key);
      try {
        const target = storage();
        if (!target) return false;
        const keys = [];
        for (let i = 0; i < target.length; i++) if (target.key(i)?.startsWith(prefix)) keys.push(target.key(i));
        for (const key of keys) target.removeItem(key);
        return true;
      } catch { return false; }
    }
  };
}

export const chatSession = createChatSession();
