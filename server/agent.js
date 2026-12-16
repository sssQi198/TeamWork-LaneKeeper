import { config, hasLlm, resolveLlm } from './config.js';
import { builtinMethodsPrompt } from './builtinSkills.js';
import { taskDrift } from './drift.js';
import { approvalView } from './model.js';

/**
 * Grounded project context. Everything the agent is allowed to know is built
 * here, once, and shared by both the rule engine and the LLM path.
 */
export function buildContext(group, membership, db) {
  const members = db.membersOf(group.id);
  const tasks = db.tasksOf(group.id);
  const approvals = approvalView(group);
  const submissions = db.submissionsOf(group.id);
  const now = Date.now();
  const deadlineMs = group.deadline ? Date.parse(group.deadline) - now : null;
  return {
    projectName: group.projectName || group.name,
    groupName: group.name,
    status: group.status,
    publishedAt: group.publishedAt,
    promptVersion: group.promptVersion,
    repo: group.repo,
    deadline: group.deadline,
    deadlineMs,
    memberCount: members.length,
    signedCount: approvals.signed.length,
    missing: approvals.missing.map(id => members.find(m => m.id === id)?.name).filter(Boolean),
    tasks: tasks.map(t => ({
      id: t.id,
      order: t.order,
      title: t.title,
      owner: members.find(m => m.id === t.ownerId)?.name || '未认领',
      ownerId: t.ownerId,
      acceptance: t.acceptance || [],
      files: t.files || [],
      drift: taskDrift(t, tasks)
    })),
    submissions: submissions.map(s => {
      const task = tasks.find(t => t.id === s.taskId);
      const member = members.find(m => m.id === s.membershipId);
      return {
        taskId: s.taskId,
        taskTitle: task?.title || '未知任务',
        order: task?.order ?? 99,
        member: member?.name || s.memberName || '未知',
        status: s.status,
        checked: !!s.checkedAt,
        gaps: (s.checks || []).filter(c => c.status !== 'pass' && c.status !== 'pending').map(c => c.title),
        sha: s.sha || null,
        branch: s.branch || null
      };
    }),
    me: { name: membership.name, id: membership.id, leader: group.leaderId === undefined ? false : undefined },
    isLeader: false
  };
}

function fmtDeadline(ms) {
  if (ms === null) return '还没设置截止时间';
  if (ms <= 0) return '已经截止';
  const d = Math.floor(ms / 86400e3), h = Math.floor((ms % 86400e3) / 3600e3), m = Math.floor((ms % 3600e3) / 60e3);
  if (d >= 1) return `${d} 天 ${h} 小时`;
  if (h >= 1) return `${h} 小时 ${m} 分`;
  return `${m} 分`;
}

/* ── deterministic engine ─────────────────────────────────── */

function ruleAnswer(text, ctx) {
  const q = text.toLowerCase();

  if (/(提交|仓库|检查|缺|文件)/.test(q)) {
    if (!ctx.submissions.length) return `还没有任何提交。分工${ctx.publishedAt ? '已发布' : '还没发布'}，成员提交后我会按每份任务的验收清单检查。`;
    const lines = ctx.submissions.map(s =>
      `${s.order}. ${s.taskTitle}（${s.member}）：${s.status === 'pass' ? '通过' : s.status === 'warn' ? '要补' : s.status === 'fail' ? '缺文件' : '待检查'}${s.gaps.length ? '，' + s.gaps.join('；') : ''}`
    );
    return `现有 ${ctx.submissions.length} 份提交：\n${lines.join('\n')}\n\n我只核对要点与文件类型，不改内容。`;
  }

  if (/(截止|还剩|提醒|催|ddl)/.test(q)) {
    if (!ctx.missing.length) return `距截止还有 ${fmtDeadline(ctx.deadlineMs)}，全员已确认。`;
    return `距截止还有 ${fmtDeadline(ctx.deadlineMs)}。还没确认：${ctx.missing.join('、')}。\n\n可以这样发：「${ctx.missing.map(n => '@' + n).join(' ')} 分工还差 ${ctx.missing.length} 人确认，距离截止 ${fmtDeadline(ctx.deadlineMs)}，卡住的地方现在说。」`;
  }

  if (/(谁|确认|进度|状态|发布)/.test(q)) {
    if (ctx.status === 'published') return `分工已于 ${ctx.publishedAt ? new Date(ctx.publishedAt).toLocaleString('zh-CN') : '发布'} 发布（${ctx.promptVersion || 'v1'}），任务锁定。${ctx.submissions.length} 份提交，${ctx.submissions.filter(s => s.status !== 'pass').length} 份还有缺口。`;
    if (ctx.missing.length === 0) return `${ctx.signedCount}/${ctx.memberCount} 已确认，可以发布。`;
    return `${ctx.signedCount}/${ctx.memberCount} 已确认，还差 ${ctx.missing.join('、')}。全员确认后才能发布。`;
  }

  if (/(任务|分工|谁负责|拆)/.test(q)) {
    return ctx.tasks.map(t => `${t.order + 1}. ${t.title} — ${t.owner}`).join('\n');
  }

  if (/(冲突|接口|对齐|合并)/.test(q)) {
    const drifted = ctx.tasks.filter(t => typeof t.drift === 'string' && t.drift.indexOf('文件范围重叠') !== -1);
    if (!drifted.length) return '没有发现接口冲突。';
    return `有 ${drifted.length} 处要先对齐：${drifted.map(t => `${t.order + 1}. ${t.title}`).join('、')}。`;
  }

  if (/(提示词|任务说明)/.test(q)) {
    return '发布后每份任务都有对应说明，可以在任务详情里复制；还没发布时说明还不完整。';
  }

  return `可以问我：谁还没确认、提交情况、离截止多久、每份任务谁负责。`;
}

/* ── optional LLM path ───────────────────────────────────── */

const SYSTEM = `你是小组作业管理工具 TeamWork LaneKeeper 的内置管家。
只能用下面给出的项目数据回答；数据里没有的就说"目前没有这项信息"。
不要编造提交、文件或成员。回答简短，用中文，必要时列出依据（任务序号、成员名、状态）。
你不修改任何数据，只回答问题和给出提醒草稿。`;

function contextBlock(ctx) {
  return JSON.stringify({
    project: ctx.projectName,
    group: ctx.groupName,
    status: ctx.status,
    publishedAt: ctx.publishedAt,
    promptVersion: ctx.promptVersion,
    repo: ctx.repo,
    deadline: ctx.deadline,
    deadlineIn: fmtDeadline(ctx.deadlineMs),
    confirmations: `${ctx.signedCount}/${ctx.memberCount}`,
    missingConfirmations: ctx.missing,
    tasks: ctx.tasks.map(t => ({ order: t.order + 1, title: t.title, owner: t.owner, acceptance: t.acceptance, drift: t.drift })),
    submissions: ctx.submissions,
    me: ctx.me.name
  }, null, 0);
}

async function llmAnswer(text, ctx) {
  const resolved = resolveLlm() || {};
  const { baseUrl, model, apiKey } = resolved;
  if (!baseUrl || !model || !apiKey) {
    throw new Error('LLM baseUrl, model, or apiKey missing');
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), config.llm.timeoutMs);
  try {
    const res = await fetch(`${baseUrl.replace(/\/$/, '')}/chat/completions`, {
      method: 'POST',
      signal: controller.signal,
      headers: {
        'content-type': 'application/json',
        authorization: `Bearer ${apiKey}`
      },
      body: JSON.stringify({
        model,
        temperature: 0.2,
        max_tokens: 600,
        messages: [
          { role: 'system', content: SYSTEM },
          { role: 'system', content: builtinMethodsPrompt() },
          { role: 'system', content: '项目数据：' + contextBlock(ctx) },
          { role: 'user', content: text }
        ]
      })
    });
    if (!res.ok) throw new Error(`LLM ${res.status}`);
    const data = await res.json();
    const answer = data?.choices?.[0]?.message?.content?.trim();
    if (!answer) throw new Error('empty LLM answer');
    return answer;
  } finally {
    clearTimeout(timer);
  }
}

/** Public entry: try the configured model, fall back to the grounded rules. */
export async function agentReply({ text, user, membership, group, db }) {
  const ctx = buildContext(group, membership, db);
  ctx.isLeader = group.leaderId === user.id;
  const evidence = {
    confirmations: `${ctx.signedCount}/${ctx.memberCount}`,
    submissions: ctx.submissions.length,
    missing: ctx.missing
  };
  if (hasLlm()) {
    try {
      return { text: await llmAnswer(text, ctx), source: 'llm', evidence };
    } catch (err) {
      console.warn('[agent] LLM failed, falling back to rules:', err.message);
    }
  }
  return { text: ruleAnswer(text, ctx), source: 'rules', evidence };
}
