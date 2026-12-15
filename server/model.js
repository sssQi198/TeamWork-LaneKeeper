import { db } from './db.js';
import { conflict, bad, forbidden, notFound } from './lib/http.js';
import { extras } from './lib/extras.js';

export const GROUP_STATUS = ['planning', 'confirmed', 'published'];

export function groupOf(user, groupId) {
  const group = db.groupById(groupId);
  if (!group) throw notFound('小组不存在');
  const membership = db.membershipOf(user.id, groupId);
  if (!membership) throw forbidden('你不在这个小组里');
  return { group, membership };
}

export function leaderCheck(user, group) {
  if (group.leaderId !== user.id) throw forbidden('只有组长可以做这一步');
}

export function memberView(m) {
  return {
    id: m.id,
    userId: m.userId || null,
    name: m.name,
    role: m.role || '组员',
    joinedAt: m.joinedAt,
    placeholder: !m.userId
  };
}

export function taskView(t) {
  return {
    id: t.id,
    title: t.title,
    goal: t.goal || '',
    area: t.area || null,
    ownerId: t.ownerId || null,
    files: t.files || [],
    acceptance: t.acceptance || [],
    dependencyIds: t.dependencyIds || [],
    order: t.order,
    drift: t.drift || null,
    updatedAt: t.updatedAt || null
  };
}

export function projectView(group) {
  return {
    name: group.projectName || group.name,
    brief: group.brief || '',
    repo: group.repo || '',
    deadline: group.deadline || null,
    planSize: group.planSize || 0,
    status: GROUP_STATUS.includes(group.status) ? group.status : 'planning',
    publishedAt: group.publishedAt || null,
    promptVersion: group.promptVersion || null
  };
}

export function approvalView(group) {
  const approval = db.approvalOf(group.id);
  const members = db.membersOf(group.id);
  const signed = approval.signed.filter(id => members.some(m => m.id === id));
  return {
    signed,
    required: members.length,
    ready: members.length > 0 && signed.length === members.length,
    missing: members.filter(m => !signed.includes(m.id)).map(m => m.id),
    updatedAt: approval.updatedAt || null
  };
}

export function messageView(m) {
  return {
    id: m.id,
    authorId: m.userId || 'agent',
    authorName: m.authorName,
    text: m.text,
    at: m.createdAt,
    agent: m.userId === 'agent',
    ...(m.clientMessageId !== undefined ? { clientMessageId: m.clientMessageId } : {}),
    ...(m.replyToMessageId !== undefined ? { replyToMessageId: m.replyToMessageId } : {})
  };
}

export function snapshot(user, groupId) {
  const { group, membership } = groupOf(user, groupId);
  const members = db.membersOf(group.id).map(memberView);
  const tasks = db.tasksOf(group.id).map(taskView);
  const submissions = db.submissionsOf(group.id);
  const approvals = approvalView(group);
  const ex = extras(group, { approvals, submissions, tasks });
  // Derive the window and its cursor from the same read, preserving storage order.
  const allMessages = db.messages().filter(m => m.groupId === group.id);
  const messages = allMessages.slice(-80);

  return {
    group: {
      id: group.id,
      name: group.name,
      inviteCode: group.inviteCode,
      leaderId: group.leaderId,
      createdAt: group.createdAt
    },
    project: projectView(group),
    me: { ...memberView(membership), isLeader: group.leaderId === user.id },
    members,
    tasks,
    stats: {
      approvals,
      submissions: submissions.length,
      failing: ex.counts.failing,
      warning: ex.counts.warning,
      unchecked: ex.counts.unchecked
    },
    canPublish: ex.canPublish,
    reminder: ex.reminder,
    messages: messages.map(messageView),
    messageHistory: {
      beforeId: messages.length ? messages[0].id : '',
      hasMore: allMessages.length > 80
    }
  };
}

export function validateBrief(brief) {
  const text = String(brief || '').trim();
  if (text.length < 20) throw bad('作业要求太短了，至少写 20 个字', 'brief_too_short');
  if (text.length > 20000) throw bad('作业要求太长了，控制在 2 万字以内', 'brief_too_long');
  return text;
}

export function validateDeadline(value) {
  if (!value) return null;
  const t = Date.parse(value);
  if (!Number.isFinite(t)) throw bad('截止时间格式不对', 'bad_deadline');
  if (t < Date.now() - 7 * 86400e3) throw bad('截止时间已经过去了', 'deadline_in_past');
  return new Date(t).toISOString();
}

export function ensureEditable(group) {
  if (group.status === 'published') throw conflict('分工已发布，任务已锁定', 'already_published');
}
