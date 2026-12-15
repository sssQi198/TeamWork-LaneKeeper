import crypto from 'node:crypto';
import { db } from '../db.js';
import { requireUser } from '../auth.js';
import { readJson, sendJson, bad, conflict } from '../lib/http.js';
import { groupOf, messageView } from '../model.js';
import { agentReply } from '../agent.js';

const MAX_MESSAGE = 2000;
const inFlight = new Map();
const mentioned = text => /@(管家|agent)/i.test(text);
const agentFailure = { code: 'agent_failed', message: '消息已发送，但管家回复未完成；请勿重复发送消息' };

/** GET /api/groups/:gid/messages?beforeId=<id>, ?afterId=<id> or legacy ?after=<iso> */
export async function listMessages(req, res, groupId) {
  const user = requireUser(req);
  groupOf(user, groupId);
  const url = new URL(req.url, 'http://localhost');

  if (url.searchParams.has('beforeId')) {
    if (url.searchParams.has('afterId') || url.searchParams.has('after')) {
      throw bad('历史消息游标不能与新消息游标同时使用', 'bad_request');
    }
    const beforeId = url.searchParams.get('beforeId');
    const messages = db.messages().filter(m => m.groupId === groupId);
    const end = beforeId === '' ? messages.length : messages.findIndex(m => m.id === beforeId);
    if (end === -1) throw bad('消息游标无效', 'invalid_cursor');
    const start = Math.max(0, end - 80);
    const list = messages.slice(start, end);
    sendJson(res, 200, {
      messages: list.map(messageView),
      previousCursor: list.length ? list[0].id : beforeId || null,
      hasMore: start > 0
    });
    return;
  }

  // Presence matters: an explicit empty cursor starts at the group's first message.
  if (url.searchParams.has('afterId')) {
    const afterId = url.searchParams.get('afterId');
    const messages = db.messages().filter(m => m.groupId === groupId);
    const index = afterId === '' ? -1 : messages.findIndex(m => m.id === afterId);
    if (afterId !== '' && index === -1) throw bad('消息游标无效', 'invalid_cursor');
    const start = index + 1;
    const list = messages.slice(start, start + 200);
    sendJson(res, 200, {
      messages: list.map(messageView),
      nextCursor: list.length ? list[list.length - 1].id : afterId || null,
      hasMore: start + list.length < messages.length
    });
    return;
  }

  // Preserve the legacy order: take the latest 200, then apply the time filter.
  const after = url.searchParams.get('after');
  let list = db.messagesOf(groupId, 200);
  if (after) {
    const t = Date.parse(after);
    if (Number.isFinite(t)) list = list.filter(m => Date.parse(m.createdAt) > t);
  }
  sendJson(res, 200, {
    messages: list.map(messageView),
    nextCursor: list.length ? list[list.length - 1].id : null,
    hasMore: false
  });
}

function previousResult(message) {
  const reply = db.messages().find(m => m.groupId === message.groupId &&
    m.userId === 'agent' && m.replyToMessageId === message.id);
  return {
    message: messageView(message),
    reply: reply ? messageView(reply) : null,
    agentStatus: reply ? 'completed' : mentioned(message.text) ? 'failed' : 'not_requested',
    ...(!reply && mentioned(message.text) ? { agentError: agentFailure } : {})
  };
}

function findPrevious(all, groupId, userId, clientMessageId, text) {
  if (clientMessageId === undefined) return null;
  const existing = all.find(m => m.groupId === groupId && m.userId === userId &&
    m.clientMessageId === clientMessageId);
  if (existing && existing.text !== text) {
    throw conflict('相同消息标识不能用于不同内容', 'idempotency_conflict');
  }
  return existing;
}

async function deliver({ user, membership, group, text, clientMessageId }) {
  const previous = findPrevious(db.messages(), group.id, user.id, clientMessageId, text);
  // A durable user record is the retry boundary, including after a process restart.
  // Missing replies are never regenerated: the prior process may have called AI.
  if (previous) return previousResult(previous);
  const message = {
    id: 'msg_' + crypto.randomBytes(8).toString('base64url'),
    groupId: group.id, userId: user.id, authorName: membership.name,
    text, createdAt: new Date().toISOString(),
    ...(clientMessageId !== undefined ? { clientMessageId } : {})
  };
  const duplicate = await db.updateMessages(all => {
    const existing = findPrevious(all, group.id, user.id, clientMessageId, text);
    if (existing) return existing;
    all.push(message);
    return null;
  });
  if (duplicate) return previousResult(duplicate);

  const result = { message: messageView(message), reply: null, agentStatus: 'not_requested' };
  if (!mentioned(text)) return result;
  try {
    const clean = text.replace(/@(管家|agent)/gi, '').trim();
    const answer = await agentReply({ text: clean || text, user, membership, group, db });
    const agentMessage = {
      id: 'msg_' + crypto.randomBytes(8).toString('base64url'),
      groupId: group.id, userId: 'agent', authorName: '管家', text: answer.text,
      createdAt: new Date().toISOString(), replyToMessageId: message.id,
      meta: { source: answer.source, evidence: answer.evidence || null }
    };
    await db.updateMessages(all => { all.push(agentMessage); });
    result.reply = messageView(agentMessage);
    result.agentStatus = 'completed';
  } catch (err) {
    // Sending the user message already succeeded. Never turn a reply failure into
    // a failed send, which would invite duplicate user messages on manual retry.
    result.agentStatus = 'failed';
    result.agentError = err.code === 'storage_error'
      ? { code: 'storage_error', message: '消息已发送，但管家回复存储失败' }
      : agentFailure;
  }
  return result;
}

/** POST /api/groups/:gid/messages { text, clientMessageId? } */
export async function postMessage(req, res, groupId) {
  const user = requireUser(req);
  const { group, membership } = groupOf(user, groupId);
  const body = await readJson(req);
  const text = String(body.text || '').trim();
  if (!text) throw bad('消息不能为空', 'empty_message');
  if (text.length > MAX_MESSAGE) throw bad('消息太长了', 'message_too_long');
  const clientMessageId = body.clientMessageId;
  if (clientMessageId !== undefined && (typeof clientMessageId !== 'string' ||
      !/^[A-Za-z0-9_-]{8,128}$/.test(clientMessageId))) {
    throw bad('消息标识必须为 8-128 位字母、数字、下划线或连字符', 'invalid_client_message_id');
  }
  const key = clientMessageId === undefined ? null : JSON.stringify([group.id, user.id, clientMessageId]);
  let pending = key && inFlight.get(key);
  if (pending && pending.text !== text) throw conflict('相同消息标识不能用于不同内容', 'idempotency_conflict');
  if (!pending) {
    const promise = deliver({ user, membership, group, text, clientMessageId });
    pending = { text, promise };
    if (key) inFlight.set(key, pending);
  }
  let result;
  try { result = await pending.promise; }
  finally { if (key && inFlight.get(key) === pending) inFlight.delete(key); }
  sendJson(res, 201, result);
}

/** POST /api/groups/:gid/agent { text } — ask directly, without a chat record. */
export async function askAgent(req, res, groupId) {
  const user = requireUser(req);
  const { group, membership } = groupOf(user, groupId);
  const body = await readJson(req);
  const text = String(body.text || '').trim();
  if (!text) throw bad('问点什么', 'empty_question');
  if (text.length > 1000) throw bad('问题太长了', 'question_too_long');
  const answer = await agentReply({ text, user, membership, group, db });
  sendJson(res, 200, { answer: answer.text, source: answer.source, evidence: answer.evidence || null });
}
