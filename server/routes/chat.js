import crypto from 'node:crypto';
import { db } from '../db.js';
import { requireUser } from '../auth.js';
import { readJson, sendJson, bad } from '../lib/http.js';
import { groupOf, messageView, approvalView } from '../model.js';
import { agentReply } from '../agent.js';

const MAX_MESSAGE = 2000;

/** GET /api/groups/:gid/messages?after=<iso> */
export async function listMessages(req, res, groupId) {
  const user = requireUser(req);
  groupOf(user, groupId);
  const url = new URL(req.url, 'http://localhost');
  const after = url.searchParams.get('after');
  let list = db.messagesOf(groupId, 200);
  if (after) {
    const t = Date.parse(after);
    if (Number.isFinite(t)) list = list.filter(m => Date.parse(m.createdAt) > t);
  }
  sendJson(res, 200, { messages: list.map(messageView) });
}

/** POST /api/groups/:gid/messages  { text } */
export async function postMessage(req, res, groupId) {
  const user = requireUser(req);
  const { group, membership } = groupOf(user, groupId);
  const body = await readJson(req);
  const text = String(body.text || '').trim();
  if (!text) throw bad('消息不能为空', 'empty_message');
  if (text.length > MAX_MESSAGE) throw bad('消息太长了', 'message_too_long');

  const now = new Date().toISOString();
  const message = {
    id: 'msg_' + crypto.randomBytes(8).toString('base64url'),
    groupId: group.id,
    userId: user.id,
    authorName: membership.name,
    text,
    createdAt: now
  };
  const all = db.messages();
  all.push(message);
  await db.saveMessages(all);

  // The member speaks to the group; the agent only answers when mentioned.
  const mentioned = /@(管家|agent)/i.test(text);
  let reply = null;
  if (mentioned) {
    const clean = text.replace(/@(管家|agent)/gi, '').trim();
    const answer = await agentReply({
      text: clean || text,
      user,
      membership,
      group,
      db
    });
    const agentMessage = {
      id: 'msg_' + crypto.randomBytes(8).toString('base64url'),
      groupId: group.id,
      userId: 'agent',
      authorName: '管家',
      text: answer.text,
      createdAt: new Date(Date.now() + 1).toISOString(),
      meta: { source: answer.source, evidence: answer.evidence || null }
    };
    const all2 = db.messages();
    all2.push(agentMessage);
    await db.saveMessages(all2);
    reply = messageView(agentMessage);
  }

  sendJson(res, 201, { message: messageView(message), reply });
}

/** POST /api/groups/:gid/agent  { text } — ask the agent directly (no chat record of the question). */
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
