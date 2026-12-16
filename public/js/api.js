/** Typed-ish fetch wrapper around the LaneKeeper API. */
export class ApiError extends Error {
  constructor(status, code, message, details) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

async function request(method, path, body, options = {}) {
  const headers = { accept: 'application/json' };
  if (body !== undefined) headers['content-type'] = 'application/json';
  const res = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: 'same-origin',
    ...options
  });
  let data = null;
  const text = await res.text();
  if (text) {
    try { data = JSON.parse(text); } catch { data = null; }
  }
  if (!res.ok) {
    throw new ApiError(res.status, data?.code || 'http_error', data?.error || `请求失败（${res.status}）`, data?.details);
  }
  return data;
}

export const api = {
  me: () => request('GET', '/api/auth/me'),
  register: payload => request('POST', '/api/auth/register', payload),
  login: payload => request('POST', '/api/auth/login', payload),
  logout: () => request('POST', '/api/auth/logout'),

  createGroup: payload => request('POST', '/api/groups', payload),
  joinGroup: payload => request('POST', '/api/groups/join', payload),
  snapshot: gid => request('GET', `/api/groups/${gid}`),
  patchGroup: (gid, payload) => request('PATCH', `/api/groups/${gid}`, payload),
  addMember: (gid, payload) => request('POST', `/api/groups/${gid}/members`, payload),
  removeMember: (gid, mid) => request('DELETE', `/api/groups/${gid}/members/${mid}`),
  split: gid => request('POST', `/api/groups/${gid}/split`),
  startRound: (gid, payload) => request('POST', `/api/groups/${gid}/rounds`, payload),
  listRounds: gid => request('GET', `/api/groups/${gid}/rounds`),

  createTask: (gid, payload) => request('POST', `/api/groups/${gid}/tasks`, payload),
  patchTask: (gid, tid, payload) => request('PATCH', `/api/groups/${gid}/tasks/${tid}`, payload),
  deleteTask: (gid, tid) => request('DELETE', `/api/groups/${gid}/tasks/${tid}`),
  claimTask: (gid, tid) => request('POST', `/api/groups/${gid}/tasks/${tid}/claim`),
  releaseTask: (gid, tid) => request('POST', `/api/groups/${gid}/tasks/${tid}/release`),

  sign: (gid, action = 'sign') => request('POST', `/api/groups/${gid}/approvals`, { action }),
  publish: gid => request('POST', `/api/groups/${gid}/publish`),
  prompts: gid => request('GET', `/api/groups/${gid}/prompts`),

  messages: (gid, after) => request('GET', `/api/groups/${gid}/messages${after ? `?after=${encodeURIComponent(after)}` : ''}`),
  messagePage: (gid, afterId, signal) => request('GET', `/api/groups/${gid}/messages?afterId=${encodeURIComponent(afterId || '')}`, undefined, { signal, cache: 'no-store' }),
  messageHistoryPage: (gid, beforeId, signal) => request('GET', `/api/groups/${gid}/messages?beforeId=${encodeURIComponent(beforeId || '')}`, undefined, { signal, cache: 'no-store' }),
  sendMessage: (gid, text, clientMessageId, signal) => request('POST', `/api/groups/${gid}/messages`, { text, clientMessageId }, { signal }),
  askAgent: (gid, text) => request('POST', `/api/groups/${gid}/agent`, { text }),

  submissions: gid => request('GET', `/api/groups/${gid}/submissions`),
  submit: (gid, payload) => request('POST', `/api/groups/${gid}/submissions`, payload),
  recheck: (gid, sid) => request('POST', `/api/groups/${gid}/submissions/${sid}/check`),
  repo: gid => request('GET', `/api/groups/${gid}/repo`),
  setRepo: (gid, repo) => request('PATCH', `/api/groups/${gid}/repo`, { repo }),

  reminders: gid => request('GET', `/api/groups/${gid}/reminders`),
  ackReminder: (gid, key) => request('POST', `/api/groups/${gid}/reminders/ack`, { key })
};
