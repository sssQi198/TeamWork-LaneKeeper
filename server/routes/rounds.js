import { db, newId } from '../db.js';
import { requireUser } from '../auth.js';
import { bad, conflict, sendJson, readJson } from '../lib/http.js';
import { groupOf, leaderCheck, snapshot, validateBrief, validateDeadline } from '../model.js';

/** 仓库必须是 owner/repo，不带网址，最多 120 字；留空表示这一轮先不设仓库。 */
function validateRepo(value) {
  const text = String(value || '').trim();
  if (!text) return '';
  if (text.length > 120) throw bad('仓库地址最多 120 字', 'repo_too_long');
  if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(text)) {
    throw bad('仓库要写成 owner/repo，不要带网址', 'bad_repo');
  }
  return text;
}

/** POST /api/groups/:gid/rounds — 只有组长、且当前轮已发布时才能开始新一轮。 */
export async function startRound(req, res, groupId) {
  const user = requireUser(req);
  const body = await readJson(req);
  const { group } = groupOf(user, groupId);
  leaderCheck(user, group);

  const repo = validateRepo(body.repo);
  const brief = validateBrief(body.brief);
  const deadline = validateDeadline(body.deadline);

  const now = new Date().toISOString();

  // The published check and the archived snapshot both happen inside the write
  // queue, against the latest committed group, so two concurrent starts can't
  // both pass and archive the same round.
  const { savedGroup, round } = await db.updateGroups(groups => {
    const g = groups.find(x => x.id === group.id);
    if (!g) throw conflict('小组不存在', 'group_missing');
    if (g.status !== 'published') throw conflict('当前这轮还没发布', 'not_published');

    const rounds = Array.isArray(g.rounds) ? g.rounds : [];
    const archived = {
      number: rounds.length + 1,
      archivedAt: now,
      repo: g.repo || '',
      brief: g.brief || '',
      deadline: g.deadline || null,
      promptVersion: g.promptVersion || null,
      publishedAt: g.publishedAt || null,
      promptContract: g.promptContract || null,
      mergeDoc: g.mergeDoc || null,
      tasks: structuredClone(db.tasksOf(g.id)),
      approvals: structuredClone(db.approvalOf(g.id)),
      submissions: structuredClone(db.submissionsOf(g.id))
    };

    g.rounds = [...rounds, archived];
    g.status = 'planning';
    g.repo = repo;
    g.brief = brief;
    g.deadline = deadline;
    g.promptVersion = null;
    g.publishedAt = null;
    g.promptContract = null;
    g.mergeDoc = null;
    return { savedGroup: g, round: archived };
  });

  // 清空活动轮的任务、提交与确认；成员、邀请码、群聊都保留。
  await db.updateTasks(tasks => {
    for (let i = tasks.length - 1; i >= 0; i--) {
      if (tasks[i].groupId === group.id) tasks.splice(i, 1);
    }
  });
  await db.updateSubmissions(submissions => {
    for (let i = submissions.length - 1; i >= 0; i--) {
      if (submissions[i].groupId === group.id) submissions.splice(i, 1);
    }
  });
  await db.updateApprovals(approvals => {
    approvals[group.id] = { signed: [], updatedAt: new Date().toISOString() };
  });

  const oldRepo = round.repo || '未设置';
  const newRepo = repo || '未设置';
  await db.saveMessages([
    ...db.messages(),
    {
      id: newId('msg'),
      groupId: group.id,
      userId: 'agent',
      authorName: '管家',
      text: `第 ${round.number + 1} 轮开始：旧仓库「${oldRepo}」，新仓库「${newRepo}」。`,
      createdAt: now
    }
  ]);

  sendJson(res, 200, { round, rounds: savedGroup.rounds, snapshot: snapshot(user, group.id) });
}

/** GET /api/groups/:gid/rounds — 组员可读的只读轮次列表。 */
export async function listRounds(req, res, groupId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  sendJson(res, 200, { rounds: Array.isArray(group.rounds) ? group.rounds : [] });
}
