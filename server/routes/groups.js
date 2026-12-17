import { db, newId } from '../db.js';
import { requireUser } from '../auth.js';
import { hashPassword, inviteCode, hashCode } from '../lib/crypto.js';
import { bad, conflict, forbidden, notFound, sendJson, readJson, parseQuery } from '../lib/http.js';
import {
  groupOf, leaderCheck, snapshot, validateBrief, validateDeadline, projectView,
  memberView, clearConfirmation, effectiveGroupStatus
} from '../model.js';
import { splitBrief } from '../splitter.js';

/** A confirmed plan reopens when a real account joins or leaves. Placeholders do not. */
async function accountChangeResetsConfirmation(group, member) {
  if (!member || !member.userId || group.status !== 'confirmed') return;
  await clearConfirmation(group);
}

/** Create a group. The creator is the leader (first account of the group). */
export async function createGroup(req, res) {
  const user = requireUser(req);
  const body = await readJson(req);
  const name = String(body.name || '').trim();
  if (name.length < 2) throw bad('小组名称至少 2 个字', 'name_too_short');
  if (name.length > 40) throw bad('小组名称最多 40 个字', 'name_too_long');
  const brief = validateBrief(body.brief);
  const deadline = validateDeadline(body.deadline);
  const repo = String(body.repo || '').trim().slice(0, 120);
  const planSize = Math.max(1, Math.min(12, Number(body.planSize) || 5));

  const group = {
    id: newId('g'),
    name,
    leaderId: user.id,
    inviteSalt: inviteCode(),
    inviteCode: '',
    projectName: name,
    brief,
    repo,
    deadline,
    planSize,
    status: 'planning',
    publishedAt: null,
    promptVersion: null,
    createdAt: new Date().toISOString()
  };
  group.inviteCode = group.inviteSalt;

  await db.updateGroups(groups => { groups.push(group); });

  const member = {
    id: newId('m'),
    groupId: group.id,
    userId: user.id,
    name: user.name,
    role: user.role || '组长',
    joinedAt: new Date().toISOString()
  };
  await db.updateMemberships(memberships => { memberships.push(member); });

  // First split right away, so the board is never empty.
  const split = splitBrief({ brief, members: [{ ...member, leader: true }], projectName: name, slots: planSize });
  await db.updateTasks(tasks => {
    split.tasks.forEach((t, i) => tasks.push({
      ...t,
      id: newId('t'),
      groupId: group.id,
      order: i,
      updatedAt: new Date().toISOString()
    }));
  });

  await db.saveMessages([
    ...db.messages(),
    {
      id: newId('msg'),
      groupId: group.id,
      userId: 'agent',
      authorName: '管家',
      text: '任务已拆好，还没有负责人，请组员在分工板认领自己的那份。',
      createdAt: new Date().toISOString()
    }
  ]);

  sendJson(res, 201, { group: { id: group.id, name: group.name, inviteCode: group.inviteCode }, snapshot: snapshot(user, group.id) });
}

/** Join with an invite code. */
export async function joinGroup(req, res) {
  const user = requireUser(req);
  const body = await readJson(req);
  const code = String(body.code || '').trim().toUpperCase();
  if (!code) throw bad('填一下邀请码', 'code_required');
  const group = db.groups().find(g => hashCode(g.inviteCode) === hashCode(code));
  if (!group) throw notFound('邀请码不对');
  if (db.memberships().some(m => m.groupId === group.id && m.userId === user.id)) {
    return sendJson(res, 200, { group: { id: group.id, name: group.name }, snapshot: snapshot(user, group.id) });
  }
  if (group.status === 'published') throw conflict('这个小组已经发布分工，暂时不能加入', 'group_published');

  const member = {
    id: newId('m'),
    groupId: group.id,
    userId: user.id,
    name: user.name,
    role: user.role || '组员',
    joinedAt: new Date().toISOString()
  };
  const joined = await db.updateMemberships(memberships => {
    if (memberships.some(m => m.groupId === group.id && m.userId === user.id)) return false;
    memberships.push(member);
    return true;
  });
  if (!joined) {
    return sendJson(res, 200, { group: { id: group.id, name: group.name }, snapshot: snapshot(user, group.id) });
  }
  await accountChangeResetsConfirmation(group, member);

  await db.saveMessages([
    ...db.messages(),
    { id: newId('msg'), groupId: group.id, userId: 'agent', authorName: '管家', text: `${user.name} 加入了小组。「${user.name}」可以在分工板里认领或修改自己那份。`, createdAt: new Date().toISOString() }
  ]);

  sendJson(res, 200, { group: { id: group.id, name: group.name }, snapshot: snapshot(user, group.id) });
}

/** Everything the workspace needs in one call. */
export async function getSnapshot(req, res, groupId) {
  const user = requireUser(req);
  sendJson(res, 200, snapshot(user, groupId));
}

/** Rename the group / set repo / deadline / plan size (leader only). */
export async function patchGroup(req, res, groupId) {
  const user = requireUser(req);
  const body = await readJson(req);
  const { group } = groupOf(user, groupId);
  leaderCheck(user, group);

  if (body.name !== undefined) {
    const name = String(body.name).trim();
    if (name.length < 2) throw bad('小组名称至少 2 个字');
  }
  if (body.deadline !== undefined) validateDeadline(body.deadline);
  if (body.brief !== undefined) {
    if (group.status === 'published') throw conflict('发布后不能改要求', 'already_published');
    validateBrief(body.brief);
  }

  const updated = await db.updateGroups(groups => {
    const g = groups.find(x => x.id === group.id);
    if (!g) throw notFound('小组不存在');
    if (body.name !== undefined) g.name = String(body.name).trim().slice(0, 40);
    if (body.repo !== undefined) {
      const nextRepo = String(body.repo || '').trim().slice(0, 120);
      if (g.status === 'published' && nextRepo !== (g.repo || '')) {
        throw conflict('已发布，换仓库请开始新一轮', 'repo_locked');
      }
      g.repo = nextRepo;
    }
    if (body.deadline !== undefined) g.deadline = validateDeadline(body.deadline);
    if (body.planSize !== undefined) g.planSize = Math.max(1, Math.min(12, Number(body.planSize) || g.planSize));
    if (body.brief !== undefined) {
      if (g.status === 'published') throw conflict('发布后不能改要求', 'already_published');
      g.brief = validateBrief(body.brief);
    }
    return g;
  });

  sendJson(res, 200, { group: { id: updated.id, name: updated.name, inviteCode: updated.inviteCode }, project: projectView(updated) });
}

/** Leader adds a member slot (a person without an account yet). */
export async function addMember(req, res, groupId) {
  const user = requireUser(req);
  const body = await readJson(req);
  const { group } = groupOf(user, groupId);
  leaderCheck(user, group);
  if (group.status === 'published') throw conflict('发布后不能再加人', 'already_published');

  const name = String(body.name || '').trim();
  if (name.length < 1) throw bad('填一下成员名字');
  if (name.length > 24) throw bad('名字最多 24 个字');
  const role = String(body.role || '组员').trim().slice(0, 24);
  const email = String(body.email || '').trim().toLowerCase();

  if (email) {
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) throw bad('邮箱格式不对');
    const existingUser = db.users().find(u => u.email === email);
    if (existingUser) {
      const member = { id: newId('m'), groupId: group.id, userId: existingUser.id, name: existingUser.name, role, joinedAt: new Date().toISOString() };
      await db.updateMemberships(memberships => {
        if (memberships.some(m => m.groupId === group.id && m.userId === existingUser.id)) {
          throw conflict('这个人已经在组里了', 'already_member');
        }
        memberships.push(member);
      });
      await accountChangeResetsConfirmation(group, member);
      return sendJson(res, 201, { member: memberView(member) });
    }
    // Invite by e-mail: create a pending account the person can claim by registering.
    const pending = {
      id: newId('u'),
      name,
      email,
      role,
      passwordHash: null,
      pending: true,
      invitedBy: user.id,
      createdAt: new Date().toISOString()
    };
    await db.updateUsers(users => { users.push(pending); });
    const member = { id: newId('m'), groupId: group.id, userId: pending.id, name, role, joinedAt: new Date().toISOString() };
    await db.updateMemberships(memberships => { memberships.push(member); });
    await accountChangeResetsConfirmation(group, member);
    return sendJson(res, 201, { member: memberView(member) });
  }

  const member = { id: newId('m'), groupId: group.id, userId: null, name, role, joinedAt: new Date().toISOString() };
  await db.updateMemberships(memberships => { memberships.push(member); });
  await accountChangeResetsConfirmation(group, member);
  sendJson(res, 201, { member: memberView(member) });
}

export async function removeMember(req, res, groupId, memberId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  leaderCheck(user, group);
  if (group.status === 'published') throw conflict('发布后不能移除成员');
  if (memberId === db.memberships().find(m => m.userId === user.id && m.groupId === group.id)?.id) {
    throw bad('组长不能移除自己');
  }
  const target = db.memberships().find(m => m.id === memberId && m.groupId === group.id);
  if (!target) throw notFound('成员不存在');
  const leaderMember = await db.updateMemberships(memberships => {
    const idx = memberships.findIndex(m => m.id === memberId && m.groupId === group.id);
    if (idx < 0) throw notFound('成员不存在');
    memberships.splice(idx, 1);
    return memberships.find(m => m.groupId === group.id && m.userId === group.leaderId) || null;
  });
  // hand the removed member's task to the leader
  let reassigned = false;
  if (leaderMember) {
    await db.updateTasks(tasks => {
      for (const t of tasks) {
        if (t.groupId === group.id && t.ownerId === memberId) {
          t.ownerId = leaderMember.id;
          reassigned = true;
        }
      }
    });
  }
  if (reassigned || target.userId) await clearConfirmation(group);
  else await accountChangeResetsConfirmation(group, target);
  sendJson(res, 200, { ok: true });
}

/** Re-split the brief for the current member count. Leader only, planning stage. */
export async function resplit(req, res, groupId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  leaderCheck(user, group);
  if (effectiveGroupStatus(group) !== 'planning') throw conflict('已确认或已发布的分工不能重新拆分', 'not_planning');

  const members = db.membersOf(group.id);
  if (!members.length) throw bad('小组还没有成员');
  const brief = group.brief;
  const split = splitBrief({ brief, members: members.map(m => ({ ...m, leader: m.userId === group.leaderId })), projectName: group.name, slots: members.length });

  const newTasks = split.tasks.map((t, i) => ({
    id: newId('t'),
    groupId: group.id,
    ownerId: t.ownerId ?? null,
    title: t.title,
    goal: t.goal,
    area: t.area,
    files: t.files,
    acceptance: t.acceptance,
    dependencyIds: Array.isArray(t.dependencyIds) ? t.dependencyIds.filter(id => typeof id === 'string' && id.length > 0) : [],
    order: i,
    drift: null,
    updatedAt: new Date().toISOString()
  }));

  await db.updateTasks(tasks => {
    for (let i = tasks.length - 1; i >= 0; i--) {
      if (tasks[i].groupId === group.id) tasks.splice(i, 1);
    }
    for (const t of newTasks) tasks.push(t);
  });

  await db.updateApprovals(approvals => {
    approvals[group.id] = { signed: [], updatedAt: new Date().toISOString() };
  });

  await db.updateGroups(groups => {
    const g = groups.find(x => x.id === group.id);
    if (!g) throw conflict('小组不存在', 'group_missing');
    g.planSize = members.length;
    group.planSize = members.length;
  });

  await db.saveMessages([
    ...db.messages(),
    { id: newId('msg'), groupId: group.id, userId: 'agent', authorName: '管家', text: `按 ${members.length} 人重新拆成了 ${newTasks.length} 份。任务还没有负责人，请组员在分工板认领自己的那份。`, createdAt: new Date().toISOString() }
  ]);

  sendJson(res, 200, snapshot(user, group.id));
}


