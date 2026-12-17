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
  const user = m.userId ? db.userById(m.userId) : null;
  return {
    id: m.id,
    userId: m.userId || null,
    name: m.name,
    role: m.role || '组员',
    joinedAt: m.joinedAt,
    placeholder: !m.userId,
    pending: Boolean(user && user.pending)
  };
}

export function taskView(t, tasks) {
  const siblings = tasks || (t.groupId ? db.tasksOf(t.groupId) : [t]);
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
    drift: describeDrift(t, siblings),
    updatedAt: t.updatedAt || null
  };
}

export function effectiveGroupStatus(group, { approvals, tasks } = {}) {
  if (!group) return 'planning';
  if (group.status === 'published') return 'published';
  const currentApprovals = approvals || approvalView(group);
  const currentTasks = tasks || db.tasksOf(group.id);
  const allAssigned = currentTasks.length > 0 && currentTasks.every(t => Boolean(t.ownerId));
  return currentApprovals.ready && allAssigned ? 'confirmed' : 'planning';
}

export function projectView(group, { approvals, tasks } = {}) {
  return {
    name: group.projectName || group.name,
    brief: group.brief || '',
    repo: group.repo || '',
    deadline: group.deadline || null,
    planSize: group.planSize || 0,
    status: effectiveGroupStatus(group, { approvals, tasks }),
    publishedAt: group.publishedAt || null,
    promptVersion: group.promptVersion || null,
    mergeDoc: group.mergeDoc || null
  };
}

function memberCanConfirm(member) {
  if (!member || !member.userId) return false;
  const user = db.userById(member.userId);
  return Boolean(user && !user.pending);
}

export function approvalView(group) {
  const approval = db.approvalOf(group.id);
  const members = db.membersOf(group.id).filter(memberCanConfirm);
  const signed = (approval.signed || []).filter(id => members.some(member => member.id === id));
  return {
    signed,
    required: members.length,
    ready: members.length > 0 && signed.length === members.length,
    missing: members.filter(member => !signed.includes(member.id)).map(member => member.id),
    updatedAt: approval.updatedAt || null
  };
}

/** Clear this round of signatures. Confirmed plans return to planning; published plans stay locked. */
export async function clearConfirmation(group) {
  if (!group || group.status === 'published') return;
  await db.updateApprovals(approvals => {
    const approval = approvals[group.id];
    if (approval && Array.isArray(approval.signed) && approval.signed.length) {
      approvals[group.id] = { signed: [], updatedAt: new Date().toISOString() };
    }
  });
  if (group.status !== 'confirmed') return;
  await db.updateGroups(groups => {
    const current = groups.find(item => item.id === group.id);
    if (!current || current.status !== 'confirmed') return;
    current.status = 'planning';
    group.status = 'planning';
  });
}

function listFiles(task) {
  if (!Array.isArray(task.files)) return [];
  const seen = new Set();
  const files = [];
  for (const file of task.files) {
    if (typeof file !== 'string') continue;
    const filePath = file.trim();
    if (!filePath || seen.has(filePath)) continue;
    seen.add(filePath);
    files.push(filePath);
  }
  return files;
}

function pathsOverlap(left, right) {
  if (left === right) return true;
  return right.startsWith(`${left}/`) || left.startsWith(`${right}/`);
}

function describeDrift(task, tasks) {
  const mine = listFiles(task);
  const titles = [];
  const overlapPaths = [];
  const seenPaths = new Set();
  for (const other of tasks) {
    if (!other || other.id === task.id) continue;
    const theirs = listFiles(other);
    const hit = [];
    const seenHit = new Set();
    const addHit = filePath => {
      if (seenHit.has(filePath)) return;
      seenHit.add(filePath);
      hit.push(filePath);
    };
    for (const own of mine) {
      if (theirs.some(filePath => pathsOverlap(own, filePath))) addHit(own);
    }
    for (const filePath of theirs) {
      if (mine.some(own => pathsOverlap(own, filePath))) addHit(filePath);
    }
    if (!hit.length) continue;
    titles.push(`「${other.title || ''}」`);
    for (const filePath of hit) {
      if (seenPaths.has(filePath)) continue;
      seenPaths.add(filePath);
      overlapPaths.push(filePath);
    }
  }
  const parts = [];
  if (titles.length) parts.push(`和${titles.join('、')}的文件范围重叠：${overlapPaths.join('、')}`);
  const known = new Set(tasks.map(item => item.id));
  const deps = Array.isArray(task.dependencyIds) ? task.dependencyIds : [];
  if (deps.some(id => !known.has(id))) parts.push('依赖了不存在的任务');
  return parts.length ? parts.join('，') : null;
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
  const storedTasks = db.tasksOf(group.id);
  const tasks = storedTasks.map(task => taskView(task, storedTasks));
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
    project: projectView(group, { approvals, tasks: storedTasks }),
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
