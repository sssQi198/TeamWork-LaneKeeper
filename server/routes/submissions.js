import { db, newId } from '../db.js';
import { requireUser } from '../auth.js';
import { bad, conflict, sendJson, readJson, forbidden } from '../lib/http.js';
import { groupOf, leaderCheck } from '../model.js';
import { branchSnapshot, repoInfo, checkTask, GitHubError } from '../github.js';

function submissionView(s, group) {
  const members = db.membersOf(group.id);
  const tasks = db.tasksOf(group.id);
  const task = tasks.find(t => t.id === s.taskId);
  const member = members.find(m => m.id === s.membershipId);
  return {
    id: s.id,
    taskId: s.taskId,
    taskTitle: task ? task.title : '未知任务',
    order: task ? task.order : 99,
    memberId: s.membershipId,
    memberName: member ? member.name : s.memberName || '未知',
    repo: s.repo,
    branch: s.branch,
    sha: s.sha,
    files: s.files || [],
    status: s.status || 'pending',
    checkedAt: s.checkedAt || null,
    checks: s.checks || [],
    createdAt: s.createdAt,
    note: s.note || ''
  };
}

/** GET /api/groups/:gid/submissions */
export async function listSubmissions(req, res, groupId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  const list = db.submissionsOf(group.id)
    .slice()
    .sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt))
    .map(s => submissionView(s, group));
  sendJson(res, 200, { submissions: list, repo: group.repo || '', repoChecked: !!group.repo });
}

/**
 * POST /api/groups/:gid/submissions
 * { taskId, branch?, note? }
 * Reads the branch from the group's public repo. Only the task owner (or the
 * leader) can submit for a task.
 */
export async function submitWork(req, res, groupId) {
  const user = requireUser(req);
  const { group, membership } = groupOf(user, groupId);
  const body = await readJson(req);
  if (group.status !== 'published') throw conflict('分工还没发布，暂时不能提交', 'not_published');

  const task = db.taskById(String(body.taskId || ''));
  if (!task || task.groupId !== group.id) throw bad('任务不存在');
  if (task.ownerId !== membership.id && group.leaderId !== user.id) throw forbidden('只能提交自己负责的那份');

  const branch = String(body.branch || '').trim();
  const repo = String(body.repo || group.repo || '').trim();
  if (!repo) throw bad('先填写小组的 GitHub 仓库地址', 'no_repo');

  try {
    const info = await repoInfo(repo);
    if (info.private) throw bad('仓库需要是公开的', 'private_repo');
  } catch (err) {
    if (err instanceof GitHubError) throw bad(err.message, 'github_error');
    throw err;
  }

  let snapshot;
  try {
    snapshot = await branchSnapshot({ repo, branch });
  } catch (err) {
    if (err instanceof GitHubError) throw bad(err.message, 'github_error');
    throw err;
  }

  const { checks, status } = checkTask({
    task: { ...task, files: task.files || [], acceptance: task.acceptance || [] },
    snapshot
  });

  const now = new Date().toISOString();
  const submission = {
    id: newId('s'),
    groupId: group.id,
    taskId: task.id,
    membershipId: membership.id,
    memberName: membership.name,
    repo,
    branch: snapshot.branch,
    sha: snapshot.sha,
    files: snapshot.files,
    pr: snapshot.pr || null,
    checks,
    status,
    checkedAt: now,
    createdAt: now,
    note: String(body.note || '').slice(0, 500)
  };
  await db.updateSubmissions(all => {
    // keep the latest submission per task; history is not needed by the product
    for (let i = all.length - 1; i >= 0; i--) {
      if (all[i].groupId === group.id && all[i].taskId === task.id) all.splice(i, 1);
    }
    all.push(submission);
  });

  const gap = checks.find(c => c.status !== 'pass');
  await db.saveMessages([
    ...db.messages(),
    {
      id: 'msg_' + Math.random().toString(36).slice(2, 10),
      groupId: group.id,
      userId: 'agent',
      authorName: '管家',
      text: `检查了 ${membership.name} 的提交（${task.title}，${snapshot.branch}）：${status === 'pass' ? '文件与验收项都对得上。' : gap.title + '。' + (gap.detail || '')}`,
      createdAt: now
    }
  ]);

  sendJson(res, 201, { submission: submissionView(submission, group) });
}

/** POST /api/groups/:gid/submissions/:sid/check — re-run the check. */
export async function recheck(req, res, groupId, submissionId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  const existing = db.submissions().find(x => x.id === submissionId && x.groupId === group.id);
  if (!existing) throw bad('提交不存在');
  if (group.leaderId !== user.id) throw forbidden('只有组长可以重新检查');

  const task = db.taskById(existing.taskId);
  const snapshot = await branchSnapshot({ repo: existing.repo, branch: existing.branch });
  const { checks, status } = checkTask({ task, snapshot });

  const updated = await db.updateSubmissions(all => {
    const s = all.find(x => x.id === submissionId && x.groupId === group.id);
    if (!s) throw bad('提交不存在');
    s.checks = checks;
    s.status = status;
    s.checkedAt = new Date().toISOString();
    s.files = snapshot.files;
    s.sha = snapshot.sha;
    return s;
  });
  sendJson(res, 200, { submission: submissionView(updated, group) });
}

/** GET /api/groups/:gid/repo — validate the configured repository. */
export async function getRepo(req, res, groupId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  if (!group.repo) return sendJson(res, 200, { repo: null });
  try {
    const info = await repoInfo(group.repo);
    sendJson(res, 200, { repo: info });
  } catch (err) {
    sendJson(res, 200, { repo: null, error: err.message });
  }
}

/** PATCH /api/groups/:gid/repo */
export async function setRepo(req, res, groupId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  leaderCheck(user, group);
  const body = await readJson(req);
  const repo = String(body.repo || '').trim();
  await db.updateGroups(groups => {
    const g = groups.find(x => x.id === group.id);
    if (!g) throw conflict('小组不存在', 'group_missing');
    if (g.status === 'published' && repo !== (g.repo || '')) {
      throw conflict('已发布，换仓库请开始新一轮', 'repo_locked');
    }
    g.repo = repo;
  });
  sendJson(res, 200, { repo });
}
