import { db, newId } from '../db.js';
import { requireUser } from '../auth.js';
import { bad, conflict, forbidden, notFound, readJson, sendJson } from '../lib/http.js';
import { groupOf, leaderCheck, ensureEditable, taskView, approvalView, snapshot } from '../model.js';

const MAX_TASKS = 32;

/** PATCH /api/groups/:gid/tasks/:tid — assignment text is leader-only. */
export async function patchTask(req, res, groupId, taskId) {
  const user = requireUser(req);
  const body = await readJson(req);
  const { group } = groupOf(user, groupId);
  ensureEditable(group);
  const task = db.taskById(taskId);
  if (!task || task.groupId !== group.id) throw notFound('任务不存在');
  if (group.leaderId !== user.id) throw forbidden('只有组长能改分工内容');

  const tasks = db.tasks();
  const target = tasks.find(t => t.id === task.id);

  if (body.title !== undefined) {
    const title = String(body.title).trim();
    if (!title) throw bad('标题不能为空', 'title_required');
    if (title.length > 60) throw bad('标题最多 60 个字');
    target.title = title;
  }
  if (body.goal !== undefined) target.goal = String(body.goal || '').trim().slice(0, 2000);
  if (body.files !== undefined) {
    if (!Array.isArray(body.files)) throw bad('文件范围需要是数组');
    target.files = body.files.map(f => String(f).trim()).filter(Boolean).slice(0, 20);
  }
  if (body.acceptance !== undefined) {
    if (!Array.isArray(body.acceptance)) throw bad('验收清单需要是数组');
    target.acceptance = body.acceptance.map(a => String(a).trim()).filter(Boolean).slice(0, 20);
  }
  if (body.ownerId !== undefined) {
    const member = db.membershipById(String(body.ownerId));
    if (!member || member.groupId !== group.id) throw bad('负责人不在这个小组');
    target.ownerId = member.id;
  }
  target.updatedAt = new Date().toISOString();
  await db.saveTasks(tasks);

  // any structural edit invalidates the confirmation round
  const approval = approvalView(group);
  if (approval.signed.length) await db.saveApproval(group.id, []);

  sendJson(res, 200, { task: taskView(target) });
}

/** POST /api/groups/:gid/tasks  (leader only) */
export async function createTask(req, res, groupId) {
  const user = requireUser(req);
  const body = await readJson(req);
  const { group } = groupOf(user, groupId);
  leaderCheck(user, group);
  ensureEditable(group);
  const tasks = db.tasksOf(group.id);
  if (tasks.length >= MAX_TASKS) throw bad(`最多 ${MAX_TASKS} 份任务`);

  const owner = body.ownerId ? db.membershipById(String(body.ownerId)) : null;
  if (owner && owner.groupId !== group.id) throw bad('负责人不在这个小组');
  const task = {
    id: newId('t'),
    groupId: group.id,
    ownerId: owner ? owner.id : (db.membersOf(group.id)[0]?.id || null),
    title: String(body.title || '新任务').trim().slice(0, 60),
    goal: String(body.goal || '').trim().slice(0, 2000),
    area: null,
    files: Array.isArray(body.files) ? body.files.map(String).slice(0, 20) : [],
    acceptance: Array.isArray(body.acceptance) ? body.acceptance.map(String).slice(0, 20) : [],
    dependencyIds: [],
    order: tasks.length,
    drift: null,
    updatedAt: new Date().toISOString()
  };
  const all = db.tasks();
  all.push(task);
  await db.saveTasks(all);
  await db.saveApproval(group.id, []);
  sendJson(res, 201, { task: taskView(task) });
}

function assertPlanning(group, actionLabel) {
  if (group.status === 'planning') return;
  if (group.status === 'published') throw conflict(`分工已发布，不能${actionLabel}`, 'already_published');
  throw conflict(`只有草拟中可以${actionLabel}`, 'not_planning');
}

async function clearApprovals(group) {
  const approval = approvalView(group);
  if (approval.signed.length) await db.saveApproval(group.id, []);
}

/** POST /api/groups/:gid/tasks/:tid/claim — current member, planning only. */
export async function claimTask(req, res, groupId, taskId) {
  const user = requireUser(req);
  const { group, membership } = groupOf(user, groupId);
  const tasks = db.tasks();
  const target = tasks.find(t => t.id === taskId && t.groupId === group.id);
  if (!target) throw notFound('任务不存在');
  assertPlanning(group, '认领');
  if (target.ownerId && target.ownerId !== membership.id) {
    throw conflict('这份任务已经有人认领了', 'already_claimed');
  }
  if (target.ownerId !== membership.id) {
    target.ownerId = membership.id;
    target.updatedAt = new Date().toISOString();
    await db.saveTasks(tasks);
    await clearApprovals(group);
  }
  sendJson(res, 200, { task: taskView(target), snapshot: snapshot(user, group.id) });
}

/** POST /api/groups/:gid/tasks/:tid/release — claimer only, planning only. */
export async function releaseTask(req, res, groupId, taskId) {
  const user = requireUser(req);
  const { group, membership } = groupOf(user, groupId);
  const tasks = db.tasks();
  const target = tasks.find(t => t.id === taskId && t.groupId === group.id);
  if (!target) throw notFound('任务不存在');
  assertPlanning(group, '放开');
  if (!target.ownerId) throw conflict('这份任务还没有负责人', 'unclaimed');
  if (target.ownerId !== membership.id) {
    if (group.leaderId === user.id) throw forbidden('组长不能替别人放开');
    throw forbidden('只能放开自己认领的那份');
  }
  target.ownerId = null;
  target.updatedAt = new Date().toISOString();
  await db.saveTasks(tasks);
  await clearApprovals(group);
  sendJson(res, 200, { task: taskView(target), snapshot: snapshot(user, group.id) });
}

/** DELETE /api/groups/:gid/tasks/:tid  (leader only) */
export async function deleteTask(req, res, groupId, taskId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  leaderCheck(user, group);
  ensureEditable(group);
  const all = db.tasks();
  const target = all.find(t => t.id === taskId && t.groupId === group.id);
  if (!target) throw notFound('任务不存在');
  const remaining = all.filter(t => t.id !== taskId);
  remaining.filter(t => t.groupId === group.id).sort((a, b) => a.order - b.order).forEach((t, i) => { t.order = i; });
  await db.saveTasks(remaining);
  await db.saveApproval(group.id, []);
  sendJson(res, 200, { ok: true });
}

/** GET /api/groups/:gid/tasks/:tid/prompt */
export async function getPrompt(req, res, groupId, taskId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  const task = db.taskById(taskId);
  if (!task || task.groupId !== group.id) throw notFound('任务不存在');
  if (!group.publishedAt) throw conflict('分工还没发布，提示词暂时不能对外发', 'not_published');
  const { taskPrompt } = await import('../prompts.js');
  const members = db.membersOf(group.id);
  const owner = members.find(m => m.id === task.ownerId);
  const text = taskPrompt({
    task,
    project: { name: group.projectName || group.name },
    group,
    owner: owner || { name: '未分配', role: '' },
    members
  });
  sendJson(res, 200, { prompt: text, version: group.promptVersion });
}
