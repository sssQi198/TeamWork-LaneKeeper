import crypto from 'node:crypto';
import { db } from '../db.js';
import { requireUser } from '../auth.js';
import { conflict, forbidden, sendJson } from '../lib/http.js';
import { groupOf, approvalView, snapshot, ensureEditable, taskView } from '../model.js';
import { taskPrompt, mergeProtocol, CONTRACT_VERSION } from '../prompts.js';

/** POST /api/groups/:gid/approvals  { action: "sign" | "revoke" } — only for yourself. */
export async function signApproval(req, res, groupId) {
  const user = requireUser(req);
  const body = await readBody(req);
  const { group, membership } = groupOf(user, groupId);
  if (group.status === 'published') throw conflict('已发布，不能改确认状态', 'already_published');

  const action = body.action === 'revoke' ? 'revoke' : 'sign';
  const current = approvalView(group);
  const signed = new Set(current.signed);
  if (!signed.has(membership.id)) {
    // A member cannot confirm before they have a task.
    const owns = db.tasksOf(group.id).some(t => t.ownerId === membership.id);
    if (!owns) throw conflict('你还没有认领任务，先在分工板认领一份', 'no_task_assigned');
  }
  if (action === 'sign') signed.add(membership.id); else signed.delete(membership.id);

  await db.saveApproval(group.id, [...signed]);

  const next = approvalView(group);
  const groups = db.groups();
  const g = groups.find(x => x.id === group.id);
  if (g.status !== 'published') g.status = next.ready ? 'confirmed' : 'planning';
  await db.saveGroups(groups);

  sendJson(res, 200, { approvals: next });
}

/** POST /api/groups/:gid/publish — leader only, requires every member to have signed. */
export async function publish(req, res, groupId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  if (group.leaderId !== user.id) throw forbidden('只有组长可以发布');
  if (group.status === 'published') throw conflict('已经发布过了', 'already_published');

  const members = db.membersOf(group.id);
  const tasks = db.tasksOf(group.id);
  const approvals = approvalView(group);

  if (members.length < 1) throw conflict('小组还没有成员', 'no_members');
  if (tasks.length < 1) throw conflict('还没有任务，先拆分一次', 'no_tasks');
  if (!approvals.ready) throw conflict(`还有 ${approvals.missing.length} 人没有确认`, 'not_all_signed', { missing: approvals.missing });
  for (const t of tasks) {
    if (!t.ownerId) throw conflict('有任务没有负责人', 'unassigned_task');
    if (!t.title) throw conflict('有任务没有标题', 'untitled_task');
  }

  const version = `v${new Date().toISOString().slice(0, 10)}-${crypto.createHash('sha256').update(tasks.map(t => t.id + t.updatedAt).join('|')).digest('hex').slice(0, 6)}`;
  const prompts = tasks.map(t => {
    const owner = members.find(m => m.id === t.ownerId);
    return {
      taskId: t.id,
      ownerId: t.ownerId,
      ownerName: owner ? owner.name : '未分配',
      version,
      text: taskPrompt({
        task: t,
        project: { name: group.projectName || group.name },
        group,
        owner: owner || { name: '未分配', role: '' },
        members
      })
    };
  });
  const protocol = mergeProtocol({ project: { name: group.projectName || group.name }, tasks, members });

  const groups = db.groups();
  const g = groups.find(x => x.id === group.id);
  g.status = 'published';
  g.publishedAt = new Date().toISOString();
  g.promptVersion = version;
  g.promptContract = CONTRACT_VERSION;
  await db.saveGroups(groups);

  await db.saveMessages([
    ...db.messages(),
    {
      id: 'msg_' + crypto.randomBytes(6).toString('base64url'),
      groupId: group.id,
      userId: 'agent',
      authorName: '管家',
      text: `分工已发布（${version}）。${tasks.length} 份任务说明已按人生成，任务锁定；提交后我会按验收清单检查。`,
      createdAt: new Date().toISOString()
    }
  ]);

  sendJson(res, 200, {
    version,
    publishedAt: g.publishedAt,
    prompts,
    protocol,
    snapshot: snapshot(user, group.id)
  });
}

/** GET /api/groups/:gid/prompts — published prompts for every member. */
export async function listPrompts(req, res, groupId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  if (group.status !== 'published') throw conflict('分工还没发布', 'not_published');
  const members = db.membersOf(group.id);
  const tasks = db.tasksOf(group.id);
  const prompts = tasks.map(t => {
    const owner = members.find(m => m.id === t.ownerId);
    return {
      taskId: t.id,
      ownerId: t.ownerId,
      ownerName: owner ? owner.name : '未分配',
      version: group.promptVersion,
      text: taskPrompt({ task: t, project: { name: group.projectName || group.name }, group, owner: owner || { name: '未分配', role: '' }, members })
    };
  });
  sendJson(res, 200, { version: group.promptVersion, prompts, protocol: mergeProtocol({ project: { name: group.projectName || group.name }, tasks, members }) });
}

async function readBody(req) {
  // local import keeps this module free of circulars at boot
  const { readJson } = await import('../lib/http.js');
  return readJson(req);
}
