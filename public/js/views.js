import { api, ApiError } from './api.js';
import { esc, icon, raw, toast, copy, openModal, confirmModal } from './ui.js';
import { store, set, setSnap, toggleTask, rerender, mergeGroupMessages } from './store.js';
import { chatSession } from './chat-session.js';
import { createChatDelivery } from './chat-delivery.js';

const chatDelivery = createChatDelivery({
  session: chatSession,
  sendMessage: (...args) => api.sendMessage(...args),
  onMessages(uid, gid, messages, version) {
    if (store.user?.id === uid && store.workspaceVersion === version) receiveChatMessages(gid, messages);
  },
  onChange(uid, gid) {
    if (store.user?.id === uid && store.groupId === gid) updateChatLog({ scrollToBottom: false });
  }
});

/* ── helpers ───────────────────────────────────────────────── */

let roundsCache = [];
let roundsCacheGroupId = null;
/** 已为哪个小组发起过「既往轮次」请求；同一小组只请求一次，切换小组后重新请求。 */
let roundsRequestedFor = null;

export async function loadRounds(gid) {
  try {
    const data = await api.listRounds(gid);
    const next = data?.rounds || [];
    // 已经切到别的小组：丢弃过期响应，避免把别组的轮次写进缓存。
    if (store.groupId !== gid) return;
    const same = roundsCacheGroupId === gid && JSON.stringify(next) === JSON.stringify(roundsCache);
    roundsCache = next;
    roundsCacheGroupId = gid;
    if (!same && store.view === 'team' && store.groupId === gid) rerender();
  } catch { /* 既往轮次加载失败时仍显示当前小组 */ }
}

function ensureRoundsLoaded(gid) {
  if (!gid || roundsRequestedFor === gid) return;
  roundsRequestedFor = gid;
  void loadRounds(gid);
}

function errText(err) {
  if (err instanceof ApiError) return err.message;
  return err?.message || '操作失败';
}

async function run(fn, { success, quiet = false } = {}) {
  try {
    set({ error: null });
    const result = await fn();
    if (success) toast(success);
    return result;
  } catch (err) {
    if (!quiet) toast(errText(err), 'bad');
    if (err instanceof ApiError && err.status === 401) location.reload();
    return null;
  }
}

function rerenderSnap(data) {
  if (data?.snapshot) setSnap(data.snapshot);
  else if (data?.tasks) { /* partial updates rely on the caller */ }
}

const memberOf = (snap, id) => snap?.members.find(m => m.id === id) || null;
const taskOwner = (snap, task) => memberOf(snap, task.ownerId);

function roleBadge(isLeader) {
  return isLeader
    ? '<span class="role-badge leader">★ 组长</span>'
    : '<span class="role-badge member">○ 组员</span>';
}

function statusPill(type, text) {
  const symbols = { ok: '✓', warn: '◷', danger: '!', draft: '◌', mine: '●', other: '●' };
  const sym = symbols[type] || '●';
  return `<span class="status-pill ${esc(type)}"><span class="sym">${sym}</span><span>${esc(text)}</span></span>`;
}

/* ── board ─────────────────────────────────────────────────── */

export function boardView(snap) {
  const { project, tasks, members, stats, me, group, reminder } = snap;
  const published = project.status === 'published';
  const missing = stats.approvals.required - stats.approvals.signed.length;
  const sorted = store.taskSort === 'owner'
    ? [...tasks].sort((a, b) => (a.ownerId || '').localeCompare(b.ownerId || '') || a.order - b.order)
    : [...tasks].sort((a, b) => a.order - b.order);

  const onboard = !published && stats.approvals.signed.length === 0
    ? `<div class="onboard">
        <div class="ob-body">
          <b>先看一眼分工，再让每个人确认</b>
          <ol>
            <li>组长在「小组」页把成员补到计划人数，然后重新拆分。</li>
            <li>每个人在分工板认领一份，再打开确认要做什么、改哪些文件。</li>
            <li>${missing} 人全部确认后，组长点「发布分工」，任务锁定并生成每人的提示词。</li>
          </ol>
        </div>
        <button class="btn action sm" data-go="team">去补成员</button>
      </div>`
    : '';

  const unassignedCount = tasks.filter(t => !t.ownerId).length;
  const canActuallyPublish = snap.canPublish && unassignedCount === 0;
  const summaryPill = published
    ? statusPill('ok', `已发布锁定 ${project.promptVersion || 'v1'}`)
    : unassignedCount > 0
      ? statusPill('warn', `还有 ${unassignedCount} 份任务未认领`)
      : stats.approvals.ready
        ? statusPill('ok', `全员已确认 (${stats.approvals.signed.length}/${stats.approvals.required})`)
        : statusPill('warn', `等待确认 (${stats.approvals.signed.length}/${stats.approvals.required}) · 还差 ${missing} 人`);
  const summaryHint = published
    ? '成员可复制每份任务的提示词开工'
    : unassignedCount > 0
      ? '全部任务认领且全员确认后，可在下方发布并锁定'
      : stats.approvals.ready
        ? '全部条件已齐备，组长可在下方确认栏发布分工'
        : '全员确认后可发布并锁定';

  return `
    <section class="board">
      <div class="lk-block board-summary">
        <div class="board-summary-body">
          <div class="board-head">
            <div>
              <h1 class="board-title">${esc(project.name || group.name)}</h1>
              <p class="board-intro">${published
                ? '分工已发布，任务锁定。每份任务下方有对应的成员提示词，提交到仓库后回到「提交」核对缺口。'
                : '按人数拆成子任务，写清各自要交的东西。每个人确认后，组长才能发布。'}</p>
              <div class="board-stats">
                <span class="stat"><b>${members.length}</b> 人</span>
                <span class="stat"><b>${tasks.length}</b> 份子任务</span>
                <span class="stat"><b>${stats.approvals.signed.length}/${stats.approvals.required}</b> 已确认</span>
                ${published ? `<span class="stat">版本 <b>${esc(project.promptVersion || 'v1')}</b></span>` : ''}
                ${stats.failing ? statusPill('danger', `${stats.failing} 份提交有缺口`) : ''}
              </div>
            </div>
            <aside class="note">
              <div class="n-head">${icon('lanes', 12)}管家</div>
              <p>${published
                ? '分工锁定后，要开下一轮请组长到「小组」页点「开始新一轮」。现在可以复制每人的提示词开工。'
                : unassignedCount > 0
                  ? `还有 ${unassignedCount} 份任务未认领，点开任务卡片即可认领；认领后全员确认再发布。`
                  : stats.approvals.ready
                    ? '全员已确认分工，现在处于待发布状态。组长点下方「发布分工」后，任务会锁定并生成每人提示词。'
                    : `还差 ${missing} 人确认。确认只代表“我看过并同意这份分工”，不代表已经做完。`}</p>
              ${reminder?.label ? `<div class="tiny muted mono">距离截止 ${esc(reminder.label)}</div>` : ''}
            </aside>
          </div>

          <details class="brief">
            <summary>
              ${icon('doc', 13)}
              <span class="brief-title">原始作业要求</span>
              <span class="chev chev-closed">${esc(project.brief.length)} 字 · 展开</span>
              <span class="chev chev-open">${esc(project.brief.length)} 字 · 收起</span>
            </summary>
            <div class="brief-body"><pre>${esc(project.brief)}</pre></div>
          </details>
        </div>

        <div class="board-summary-foot">
          <div class="row wrap" style="gap:10px">
            ${summaryPill}
            <span class="small muted">${summaryHint}</span>
          </div>
          ${published
            ? `<button class="btn sm" data-action="go-submissions">${icon('commit', 12)}看提交检查</button>`
            : canActuallyPublish
              ? '<span class="small strong" style="color:var(--ok)">✓ 可以发布了</span>'
              : ''}
        </div>
      </div>

      ${onboard}

      <div class="section-head">
        <h2>子任务</h2>
        <div class="right">
          <div class="seg" role="group" aria-label="排序">
            <button type="button" class="${store.taskSort === 'order' ? 'on' : ''}" data-sort="order">按顺序</button>
            <button type="button" class="${store.taskSort === 'owner' ? 'on' : ''}" data-sort="owner">按成员</button>
          </div>
          ${me.isLeader && !published ? `<button class="btn sm" type="button" data-go="team">★ 按人数重新拆分</button>` : ''}
          ${published ? `<button class="btn action sm" data-action="all-prompts">${icon('copy', 12)}全部提示词</button>` : ''}
        </div>
      </div>

      <div class="tasks">
        ${sorted.map(t => taskView(snap, t, { published })).join('') || '<div class="lk-block empty">还没有子任务。组长可以在「小组」页补成员后重新拆分。</div>'}
      </div>

      ${approvalView(snap)}
    </section>`;
}

function taskView(snap, task, { published }) {
  const owner = taskOwner(snap, task);
  const open = store.expanded.has(task.id);
  const unclaimed = !task.ownerId;
  const isMine = !unclaimed && task.ownerId === snap.me.id;
  const planning = snap.project.status === 'planning';
  const deps = (task.dependencyIds || [])
    .map(id => memberOf(snap, id)?.name)
    .filter(Boolean);
  const ownerName = owner?.name || '未认领';
  const stateCls = published ? 'locked' : unclaimed ? 'unclaimed' : isMine ? 'mine' : '';
  const ownerBadge = unclaimed
    ? statusPill('draft', '未认领')
    : isMine
      ? statusPill('mine', `${ownerName}（我）`)
      : statusPill('other', ownerName);
  return `
    <article class="task ${open ? 'open' : ''} ${stateCls}" data-task="${esc(task.id)}">
      <div class="task-head">
        <div class="task-head-left">
          <span class="task-index">${String(task.order + 1).padStart(2, '0')}</span>
          <div class="task-title">
            ${esc(task.title)}
            ${published ? '<span class="task-lock">🔒 已锁定</span>' : ''}
          </div>
        </div>
        <div class="task-owner">
          ${owner?.role ? `<span class="role-hint">${esc(owner.role)}</span>` : ''}
          ${ownerBadge}
          <span class="task-toggle">${open ? '收起' : '详情'}</span>
        </div>
      </div>
      <div class="task-content">
        <p class="task-goal">${esc(task.goal || '还没有写目标')}</p>
        ${task.drift ? `<div class="task-flag">${icon('alert', 12)}${esc(task.drift)}</div>` : ''}
        <div class="task-meta">
          ${(task.files || []).slice(0, 4).map(f => `<span class="chip">${esc(f)}</span>`).join('')}
          ${(task.files || []).length > 4 ? `<span class="chip">+${task.files.length - 4}</span>` : ''}
          ${deps.length ? `<span class="chip">依赖 ${esc(deps.join('、'))}</span>` : ''}
        </div>
        <div class="task-body">
          <div class="grid">
            <div>
              <h4>验收</h4>
              <ul>${(task.acceptance || []).map(a => `<li>${icon('check', 12)}<span>${esc(a)}</span></li>`).join('') || '<li class="faint">还没写验收项</li>'}</ul>
            </div>
            <div>
              <h4>文件边界</h4>
              <div class="files">${(task.files || []).map(f => `<span class="chip">${esc(f)}</span>`).join('') || '<span class="faint small">还没写文件范围</span>'}</div>
              ${published ? `<h4 style="margin-top:14px">提示词版本</h4><div class="small muted mono">${esc(snap.project.promptVersion || 'v1')} · 发布后锁定</div>` : ''}
            </div>
          </div>
          <div class="actions">
            ${taskActionButtons(snap, task, { published, isMine, planning })}
          </div>
        </div>
      </div>
    </article>`;
}

function taskActionButtons(snap, task, { published, isMine, planning }) {
  if (published) {
    return `
      <div class="actions-left">
        <button class="btn action sm" data-action="copy-prompt" data-task-id="${esc(task.id)}">${icon('copy', 12)}复制提示词</button>
        ${snap.project.repo
          ? `<a class="btn sm" href="https://github.com/${esc(snap.project.repo)}" target="_blank" rel="noreferrer noopener">${icon('github', 12)}打开仓库</a>`
          : ''}
      </div>`;
  }
  const memberButtons = [];
  if (!task.ownerId && planning) {
    memberButtons.push(`<button class="btn action sm" data-action="claim-task" data-task-id="${esc(task.id)}">我来认领</button>`);
  } else if (isMine) {
    if (planning) memberButtons.push(`<button class="btn sm" data-action="release-task" data-task-id="${esc(task.id)}">放开这份</button>`);
  } else {
    memberButtons.push(`<button class="btn sm" data-action="edit-task" data-task-id="${esc(task.id)}">查看这份</button>`);
  }

  const leaderControls = [];
  if (snap.me.isLeader) {
    leaderControls.push(`<button class="btn ghost sm" style="color:var(--action)" data-action="edit-task" data-task-id="${esc(task.id)}">编辑这份</button>`);
    if (tasksCount(snap) > 1) {
      leaderControls.push(`<button class="btn danger sm" data-action="delete-task" data-task-id="${esc(task.id)}">删除</button>`);
    }
  }

  return `
    <div class="actions-left">${memberButtons.join('')}</div>
    ${leaderControls.length ? `<div class="leader-strip"><b>★ 组长</b>${leaderControls.join('')}</div>` : ''}`;
}

const tasksCount = snap => snap.tasks.length;

function approvalView(snap) {
  const { stats, canPublish, me } = snap;
  const published = snap.project.status === 'published';
  if (published) {
    return `<div class="approval">
      ${statusPill('ok', `分工已发布 ${snap.project.promptVersion || 'v1'} · 任务锁定`)}
      <div class="cta">
        <button class="btn action sm" data-action="go-submissions">${icon('commit', 12)}看提交检查</button>
      </div>
    </div>`;
  }
  const signedSet = new Set(stats.approvals.signed);
  const mySigned = signedSet.has(me.id);
  const myHasTask = snap.tasks.some(t => t.ownerId === me.id);
  const unassignedCount = snap.tasks.filter(t => !t.ownerId).length;
  const publishReady = canPublish && unassignedCount === 0;
  const publishHint = unassignedCount > 0
    ? `还有 ${unassignedCount} 份任务未认领，全部认领后才能发布`
    : '全员确认后才能发布';
  const signDisabled = !mySigned && !myHasTask;
  const stateNote = unassignedCount > 0
    ? `，还有 ${unassignedCount} 份任务未认领`
    : stats.approvals.ready
      ? '，可以发布'
      : '';
  return `<div class="approval">
    <span class="state"><b>${stats.approvals.signed.length}/${stats.approvals.required}</b> 已确认${stateNote}</span>
    <div class="seals">
      ${snap.members.map(m => {
        const ok = signedSet.has(m.id);
        const isSelf = m.id === me.id;
        const disabled = !isSelf || (!ok && !myHasTask);
        const title = !isSelf ? '只能确认自己' : (!ok && !myHasTask ? '请先在上方分工板认领一份任务' : '');
        return `<button class="seal ${ok ? 'ok' : ''}" type="button" data-approve="${esc(m.id)}" ${disabled ? 'disabled' : ''} ${title ? `title="${title}"` : ''}>
          <span>${ok ? '✓' : '◷'}</span>${esc(m.name)}
        </button>`;
      }).join('')}
    </div>
    <div class="cta">
      <button class="btn sm" data-action="toggle-my-sign" ${signDisabled ? 'disabled title="请先在上方分工板认领一份任务"' : ''}>${mySigned ? '撤回我的确认' : '我确认这份分工'}</button>
      ${signDisabled ? '<span class="tiny muted">先认领任务再确认</span>' : ''}
      ${me.isLeader
        ? `<button class="btn primary sm" data-action="publish" ${publishReady ? '' : 'disabled'} title="${publishReady ? '' : publishHint}">★ 发布分工</button>`
        : `<span class="small muted">等组长发布</span>`}
    </div>
  </div>`;
}

/* ── team ──────────────────────────────────────────────────── */

export function teamView(snap) {
  ensureRoundsLoaded(store.groupId);
  const { members, me, group, project, stats } = snap;
  const published = project.status === 'published';
  const rounds = Array.isArray(snap.rounds) ? snap.rounds : (roundsCacheGroupId === store.groupId ? roundsCache : []);
  return `
    <section>
      <div class="page-head">
        <h1>小组</h1>
        <p>成员、邀请码与拆分。第一个注册并登录小组的人是组长；组员用邀请码加入。</p>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h2>邀请成员</h2>
          <span class="tiny muted">把邀请码发给他们，注册登录后在「选择小组」页点“加入小组”</span>
        </div>
        <div class="panel-body">
          <div class="invite">
            <code id="invite-code">${esc(group.inviteCode)}</code>
            <button class="btn" type="button" data-action="copy-invite">${icon('copy', 12)}复制邀请码</button>
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h2>成员</h2>
          <span class="tiny muted mono">${members.length} 人 · 计划 ${project.planSize || members.length} 人</span>
        </div>
        <div class="member-list">
          ${members.map(m => {
            const isLeaderMember = m.userId === group.leaderId;
            const confirmed = stats.approvals.signed.includes(m.id);
            const statePill = (m.placeholder || m.pending)
              ? statusPill('draft', '不计入确认')
              : confirmed
                ? statusPill('ok', '已确认')
                : statusPill('warn', '待确认');
            return `
              <div class="member">
                <span class="avatar ${isLeaderMember ? 'leader' : ''}" aria-hidden="true">${esc(m.name.slice(0, 1))}</span>
                <div class="m-main">
                  <b>${esc(m.name)}${isLeaderMember ? roleBadge(true) : ''}${m.id === me.id ? '<span class="status-pill mine">● 我</span>' : ''}${m.placeholder ? '<span class="tag">未注册</span>' : ''}${m.pending ? '<span class="tag">待注册</span>' : ''}</b>
                  <span class="m-sub">${esc(m.role)}${m.userId && !m.pending ? '' : ' · 还没有账号'}</span>
                </div>
                <div class="m-side">
                  ${statePill}
                  ${me.isLeader && m.id !== me.id && project.status !== 'published'
                    ? `<button class="btn danger sm" type="button" data-action="remove-member" data-member-id="${esc(m.id)}" title="移除成员">移除</button>`
                    : ''}
                </div>
              </div>`;
          }).join('')}
        </div>
        ${me.isLeader && project.status !== 'published' ? `
          <form class="add-member" data-form="add-member">
            <div class="field" style="margin:0"><label>名字</label><input class="input" name="name" required maxlength="24" /></div>
            <div class="field" style="margin:0"><label>分工</label><input class="input" name="role" placeholder="例：前端" maxlength="24" /></div>
            <div class="field" style="margin:0"><label>邮箱 <span class="hint">选填，用于绑定账号</span></label><input class="input" name="email" type="email" /></div>
            <button class="btn action" type="submit">${icon('plus', 12)}添加成员</button>
          </form>` : ''}
      </div>

      <div class="panel leader-panel">
        <div class="panel-head">
          <h2>拆分与轮次</h2>
          ${roleBadge(true)}
          <span class="tiny muted">按当前人数重新拆一次；会清空已有的确认</span>
          <div class="right">
            ${published && me.isLeader ? `<button class="btn sm primary" type="button" data-action="start-round">${icon('refresh', 12)}开始新一轮</button>` : ''}
            <button class="btn sm" type="button" data-action="resplit" ${project.status !== 'planning' ? 'disabled' : ''}>${icon('lanes', 12)}按 ${members.length} 人重新拆分</button>
          </div>
        </div>
        <div class="panel-body">
          ${!published ? '<p class="small muted" style="line-height:1.7;margin-bottom:6px">发布之后才能开始下一轮。</p>' : ''}
          <p class="small muted" style="line-height:1.7">拆分依据是作业要求里的能力域：界面、接口、管家、提交检查、合并文档。每份任务都会带上文件边界和验收清单，拆完后还没有负责人，由组员在分工板认领。发布后会生成对应的成员提示词。</p>
        </div>
      </div>

      <div class="panel${me.isLeader ? ' leader-panel' : ''}">
        <div class="panel-head">
          <h2>项目设置</h2>
          ${me.isLeader ? roleBadge(true) : '<span class="tiny muted">只有组长可以修改</span>'}
        </div>
        <div class="panel-body">
          <form data-form="project">
            <div class="field"><label>项目名称</label><input class="input" name="name" value="${esc(project.name)}" ${me.isLeader ? '' : 'disabled'} /></div>
            <div class="field"><label>公开仓库 <span class="hint">${published ? '已发布，换仓库请开始新一轮' : 'owner/repo，用于提交检查'}</span></label><input class="input mono" name="repo" value="${esc(project.repo)}" placeholder="owner/repo" ${me.isLeader && !published ? '' : 'disabled'} /></div>
            <div class="field"><label>截止时间</label><input class="input mono" name="deadline" type="datetime-local" value="${esc(toLocal(project.deadline))}" ${me.isLeader ? '' : 'disabled'} /></div>
            ${me.isLeader ? '<button class="btn primary" type="submit">★ 保存设置</button>' : ''}
          </form>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h2>既往轮次</h2>
          <span class="tiny muted">已归档的轮次，只读</span>
        </div>
        ${rounds.length ? rounds.map(roundRow).join('') : '<p class="empty">还没有归档的轮次。</p>'}
      </div>
    </section>`;
}

function roundRow(r) {
  const version = r.promptVersion ? '<span>版本 ' + esc(r.promptVersion) + '</span>' : '';
  const deadlineText = r.deadline ? fmtWhen(r.deadline) : '未设置';
  const when = fmtWhen(r.archivedAt || r.publishedAt);
  return '<div class="round">'
    + '<div class="r-head">'
    + '<b>第 ' + esc(r.number) + ' 轮</b>'
    + '<span class="tiny faint">' + esc(when) + '</span>'
    + '<span class="grow"></span>'
    + '<span class="tiny faint">' + (r.tasks || []).length + ' 份任务 · ' + (r.submissions || []).length + ' 份提交</span>'
    + '</div>'
    + '<div class="r-meta">'
    + '<span>仓库 ' + esc(r.repo || '未设置') + '</span>'
    + '<span>截止 ' + esc(deadlineText) + '</span>'
    + version
    + '</div>'
    + '<details class="round-brief"><summary>作业要求</summary><pre>' + esc(r.brief || '') + '</pre></details>'
    + '</div>';
}

function fmtWhen(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}

function toLocal(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

/* ── submissions ───────────────────────────────────────────── */

export function submissionsView(snap) {
  const { me, project, tasks } = snap;
  const myTasks = tasks.filter(t => t.ownerId === me.id);
  const published = project.status === 'published';
  return `
    <section>
      <div class="page-head">
        <h1>提交检查</h1>
        <p>成员把分支推到组长的公开仓库，这里读取提交并核对约定文件与验收项。只报缺口，不改内容。</p>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h2>公开 GitHub 仓库</h2>
          <span class="tiny muted">只读核对缺口</span>
        </div>
        <div class="panel-body">
          <div class="repo-bar">
            ${icon('github', 14)}
            <input class="input" id="repo-input" value="${esc(store.repo || project.repo || '')}" placeholder="owner/repo" ${me.isLeader && !published ? '' : 'disabled'} />
            ${me.isLeader && !published ? '<button class="btn action sm" type="button" data-action="save-repo">保存仓库</button>' : ''}
            <button class="btn sm" type="button" data-action="load-repo">${icon('refresh', 12)}校验</button>
            ${published ? '<span class="tiny muted">已发布，换仓库请开始新一轮</span>' : ''}
          </div>
          <div id="repo-status" class="small muted" style="margin-top:8px"></div>
        </div>
      </div>

      ${published ? `
        <div class="panel">
          <div class="panel-head"><h2>提交我的任务</h2><span class="tiny muted">读取仓库里的分支，不必输入提交号</span></div>
          <div class="panel-body">
            <form class="submit-form" data-form="submit">
              <div class="field" style="margin:0">
                <label>任务</label>
                <select class="select" name="taskId">
                  ${myTasks.map(t => `<option value="${esc(t.id)}">${t.order + 1}. ${esc(t.title)}</option>`).join('') || '<option value="">没有分到任务</option>'}
                </select>
              </div>
              <div class="field" style="margin:0">
                <label>分支名 <span class="hint">留空则读默认分支</span></label>
                <input class="input mono" name="branch" placeholder="feat/my-part" />
              </div>
              <button class="btn action" type="submit" ${myTasks.length ? '' : 'disabled'}>${icon('commit', 12)}检查这次提交</button>
            </form>
          </div>
        </div>` : `<div class="onboard" style="background:var(--warn-bg);border-color:var(--warn-bd);border-left-color:var(--warn)"><div class="ob-body"><b>◷ 分工还没发布</b><p class="small" style="color:var(--warn)">发布后成员才能提交。先回到分工板确认并发布。</p></div><button class="btn action sm" data-go="board">去分工板 →</button></div>`}

      <div class="panel">
        <div class="panel-head">
          <h2>最近的提交</h2>
          <div class="right tiny muted">只保留每份任务的最新一次</div>
        </div>
        <div class="sub-list">
          ${store.submissions.length ? store.submissions.map(s => submissionRow(snap, s)).join('') : '<div class="empty">还没有提交。发布分工后，让成员提交分支并在这里检查。</div>'}
        </div>
      </div>
    </section>`;
}

function submissionRow(snap, s) {
  const pill = s.status === 'pass'
    ? statusPill('ok', '通过')
    : s.status === 'warn'
      ? statusPill('warn', '要补')
      : s.status === 'fail'
        ? statusPill('danger', '缺少文件')
        : statusPill('draft', '待检查');
  return `
    <div class="sub-row ${esc(s.status)}">
      <div class="s-head">
        <b>${esc(s.taskTitle)}</b>
        <span class="who">${esc(s.memberName)} · ${esc(s.branch || '默认分支')}</span>
        ${pill}
        <span class="when">${esc(timeAgo(s.checkedAt || s.createdAt))}</span>
        ${snap.me.isLeader ? `<button class="btn sm" type="button" data-action="recheck" data-sub-id="${esc(s.id)}">重查</button>` : ''}
      </div>
      <ul class="checks">
        ${(s.checks || []).map(c => `<li class="${esc(c.status)}">
          ${c.status === 'pass' ? icon('check', 12) : c.status === 'fail' ? icon('x', 12) : icon('alert', 12)}
          <span>${esc(c.title)}${c.detail ? `<small>${esc(c.detail)}</small>` : ''}</span>
        </li>`).join('')}
      </ul>
    </div>`;
}

function timeAgo(iso) {
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return '';
  const d = Date.now() - t;
  if (d < 60e3) return '刚刚';
  if (d < 3600e3) return `${Math.floor(d / 60e3)} 分钟前`;
  if (d < 86400e3) return `${Math.floor(d / 3600e3)} 小时前`;
  return `${Math.floor(d / 86400e3)} 天前`;
}

/* ── chat drafts ───────────────────────────────────────────── */

/** 对话输入草稿。只活在这次页面进程里，按小组 id 记，不进 localStorage，也不发给服务器。 */
const chatDrafts = new Map();

export function captureChatDraft() {
  const ta = document.querySelector('form.chat-compose textarea[name="text"]');
  if (!ta) return;
  const gid = ta.closest('form')?.dataset.groupId || store.groupId;
  if (!gid) return;
  chatDrafts.set(gid, ta.value);
}

export function clearChatDrafts() {
  chatDrafts.clear();
}

function clearSentDraft(gid, sentText) {
  const ta = document.querySelector('form.chat-compose textarea[name="text"]');
  const owner = ta?.closest('form')?.dataset.groupId || '';
  if (ta && owner === gid) {
    const trimmed = ta.value.trim();
    if (trimmed === '' || trimmed === sentText) {
      ta.value = '';
      chatDrafts.delete(gid);
    }
    return;
  }
  const saved = chatDrafts.get(gid);
  if (typeof saved !== 'string') return;
  const trimmed = saved.trim();
  if (trimmed === '' || trimmed === sentText) chatDrafts.delete(gid);
}

/* ── chat ──────────────────────────────────────────────────── */

let historyRequest = null;

export function chatAsideStatsHtml(snap) {
  const { stats, project } = snap;
  return `
    <div><span>确认</span><b>${stats.approvals.signed.length}/${stats.approvals.required}</b></div>
    <div><span>发布</span><b>${project.status === 'published' ? esc(project.promptVersion || '已发布') : project.status === 'confirmed' ? '待发布' : '未发布'}</b></div>
    <div><span>提交</span><b>${stats.submissions} 份</b></div>
    <div><span>缺口</span><b>${stats.failing + stats.warning} 份</b></div>`;
}

export function chatView(snap) {
  const local = chatSession.get(store.user.id, snap.group.id);
  const messages = visibleChatMessages(snap);
  return `
    <section>
      <div class="page-head">
        <h1>对话</h1>
        <p>组内讨论。提到 <b>@管家</b>，它会读当前分工、确认与提交状态再回答；回答只依据真实数据。</p>
      </div>
      <div class="chat">
        <div class="chat-main">
          <div class="chat-top-bar">
            <div class="chat-history-controls" id="chat-history-controls">${historyControls(snap.messageHistory)}</div>
            <p class="tiny muted" id="chat-sync-status" role="status">正在连接消息同步…</p>
          </div>
          <div class="chat-log" id="chat-log" role="log" aria-live="polite" aria-relevant="additions">
            ${messages.map(messageView).join('') || '<div class="empty">还没有消息。可以问管家：“谁还没确认？”</div>'}
          </div>
          <div class="chat-compose-wrap">
            <form class="chat-compose" data-form="chat">
              <textarea name="text" rows="2" maxlength="2000" data-chat-user="${esc(store.user.id)}" data-chat-group="${esc(snap.group.id)}" placeholder="说点什么，或 @管家 提问（Enter 发送，Shift+Enter 换行）" aria-label="消息">${esc(local.draft)}</textarea>
              <div class="chat-actions">
                <button class="btn ghost sm" type="button" data-action="mention-agent">${icon('at', 12)}管家</button>
                <button class="btn action sm" type="submit">发送</button>
              </div>
            </form>
            <p class="chat-draft-status tiny muted" id="chat-draft-status" role="status">${esc(chatSession.warning() || '草稿保存在当前浏览器，退出登录时清除。')}</p>
          </div>
        </div>
        <aside class="chat-aside">
          <div class="chat-aside-block">
            <h3>当前状态</h3>
            <div class="kv" id="chat-aside-kv">${chatAsideStatsHtml(snap)}</div>
          </div>
          <div class="chat-aside-block">
            <h3>可以这样问</h3>
            <div class="quick-list">
              <button class="btn ghost sm" type="button" data-ask="谁还没确认？">@管家 谁还没确认？</button>
              <button class="btn ghost sm" type="button" data-ask="查一下提交">@管家 查一下提交</button>
              <button class="btn ghost sm" type="button" data-ask="离截止还有多久？">@管家 还有多久截止</button>
              <button class="btn ghost sm" type="button" data-ask="每份任务谁负责？">@管家 谁负责哪份</button>
            </div>
          </div>
        </aside>
      </div>
    </section>`;
}

function visibleChatMessages(snap) {
  const uid = store.user.id, gid = snap.group.id;
  chatSession.reconcile(uid, gid, snap.messages);
  const entries = chatSession.get(uid, gid).outbox;
  const result = snap.messages.map(message => ({ ...message,
    delivery: message.authorId === uid ? entries.find(entry => entry.clientMessageId === message.clientMessageId) : null
  }));
  for (const entry of entries) {
    if (result.some(message => message.authorId === uid &&
      (message.clientMessageId === entry.clientMessageId || message.id === entry.serverMessageId))) continue;
    result.push({ ...(entry.serverMessage || {}), id: entry.serverMessageId || `local_${entry.clientMessageId}`,
      authorId: uid, authorName: entry.authorName || store.user.name || '我', text: entry.text,
      at: entry.serverMessage?.at || entry.at, agent: false, delivery: entry });
  }
  return result.sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
}

/** Update only the log: incoming messages must not erase the compose draft or its focus. */
export function receiveChatMessages(groupId, messages, options = {}) {
  if (!store.user || store.snap?.group.id !== groupId || store.groupId !== groupId) return;
  const receiptsChanged = chatSession.reconcile(store.user.id, groupId, messages);
  const changed = mergeGroupMessages(groupId, messages, { prepend: Boolean(options.prependHistory) });
  if (changed || receiptsChanged) updateChatLog(options);
}

function captureChatAnchor(log) {
  if (!log.getBoundingClientRect || !log.querySelectorAll) return null;
  const top = log.getBoundingClientRect().top;
  const node = [...log.querySelectorAll('[data-message-id]')].find(item => item.getBoundingClientRect().bottom > top);
  return node ? { id: node.dataset.messageId, offset: node.getBoundingClientRect().top - top } : null;
}

function restoreChatAnchor(log, anchor) {
  if (!anchor || !log.querySelectorAll || !log.getBoundingClientRect) return false;
  const node = [...log.querySelectorAll('[data-message-id]')].find(item => item.dataset.messageId === anchor.id);
  if (!node) return false;
  log.scrollTop += node.getBoundingClientRect().top - log.getBoundingClientRect().top - anchor.offset;
  return true;
}

export function updateChatLog({ scrollToBottom = false, prependHistory = false } = {}) {
  if (store.route !== 'workspace' || store.view !== 'chat' || !store.snap || !store.user) return;
  const log = document.getElementById('chat-log');
  if (!log) return;
  const previousTop = log.scrollTop, previousHeight = log.scrollHeight;
  const nearBottom = log.scrollHeight - log.clientHeight - previousTop < 64;
  const anchor = prependHistory || !nearBottom ? captureChatAnchor(log) : null;
  const messages = visibleChatMessages(store.snap);
  log.innerHTML = messages.map(messageView).join('') || '<div class="empty">还没有消息。</div>';
  if (scrollToBottom || (nearBottom && !prependHistory)) log.scrollTop = log.scrollHeight;
  else if (!restoreChatAnchor(log, anchor)) {
    log.scrollTop = prependHistory ? previousTop + log.scrollHeight - previousHeight : previousTop;
  }
}

function historyControls(history) {
  if (!history?.hasMore) return '<span class="tiny faint" role="status">已到最早消息</span>';
  return `<button type="button" class="btn ghost sm" data-load-history ${history.loading ? 'disabled' : ''}>${history.loading ? '正在加载…' : history.error ? '重试加载更早消息' : '加载更早消息'}</button>
    <span class="tiny${history.error ? ' history-error' : ' faint'}" role="status">${esc(history.error || '')}</span>`;
}

export function updateHistoryControls() {
  if (store.route !== 'workspace' || store.view !== 'chat') return;
  const controls = document.getElementById('chat-history-controls');
  if (controls) controls.innerHTML = historyControls(store.snap?.messageHistory);
}

export function cancelChatHistory() {
  const request = historyRequest;
  historyRequest = null;
  if (!request) return;
  clearTimeout(request.timeout);
  request.controller.abort();
  request.history.loading = false;
  updateHistoryControls();
}

export async function loadOlderMessages() {
  const user = store.user, gid = store.groupId, version = store.workspaceVersion;
  const history = store.snap?.messageHistory;
  if (!user || store.route !== 'workspace' || store.view !== 'chat' ||
      store.snap?.group.id !== gid || !history?.hasMore || history.loading) return;
  cancelChatHistory();
  const request = { user, gid, history, controller: new AbortController() };
  historyRequest = request;
  const isCurrent = () => historyRequest === request && store.user === user &&
    store.groupId === gid && store.workspaceVersion === version &&
    store.snap?.messageHistory === history && store.route === 'workspace' && store.view === 'chat';
  history.loading = true; history.error = '';
  updateHistoryControls();
  request.timeout = setTimeout(() => request.controller.abort(), 15000);
  try {
    const page = await api.messageHistoryPage(gid, history.beforeId, request.controller.signal);
    if (!isCurrent()) return;
    if (!Array.isArray(page?.messages) || typeof page.hasMore !== 'boolean' ||
        (page.hasMore && (!page.previousCursor || page.previousCursor === history.beforeId))) {
      throw new Error('历史消息响应无效，请重试');
    }
    history.beforeId = page.previousCursor ?? history.beforeId;
    history.hasMore = page.hasMore;
    receiveChatMessages(gid, page.messages, { prependHistory: true });
  } catch (error) {
    if (isCurrent()) history.error = error.name === 'AbortError' ? '加载超时，请重试。'
      : error.code === 'invalid_cursor' ? '历史定位已失效，请刷新页面后重试。' : errText(error);
  } finally {
    clearTimeout(request.timeout);
    if (historyRequest === request) {
      historyRequest = null;
      history.loading = false;
      updateHistoryControls();
    }
  }
}

function updateDraftStatus() {
  const node = document.getElementById('chat-draft-status');
  if (node) node.textContent = chatSession.warning() || '草稿保存在当前浏览器，退出登录时清除。';
}

export function saveChatDraft() {
  const textarea = document.querySelector?.('.chat-compose textarea');
  const uid = textarea?.dataset?.chatUser, gid = textarea?.dataset?.chatGroup;
  // DOM identity, not current route: navigation may already have changed store.groupId.
  if (uid && gid && store.user?.id === uid) {
    chatSession.setDraft(uid, gid, textarea.value); updateDraftStatus();
  }
}

export function restoreChatCompose() {
  if (!store.user || store.route !== 'workspace' || store.view !== 'chat' || !store.snap) return;
  const textarea = document.querySelector?.('.chat-compose textarea');
  if (textarea) {
    textarea.value = chatSession.get(store.user.id, store.groupId).draft;
    if (textarea.dataset) {
      textarea.dataset.chatUser = store.user.id; textarea.dataset.chatGroup = store.groupId;
    }
  }
  updateDraftStatus();
}

export function clearChatSession(uid) {
  cancelChatHistory();
  chatDelivery.reset();
  return chatSession.clearUser(uid);
}

function messageView(m) {
  const mine = m.authorId === store.user?.id;
  const authorLabel = m.agent
    ? (m.authorName && m.authorName !== '管家' ? `<span class="bot-tag">管家</span><b>${esc(m.authorName)}</b>` : '<span class="bot-tag">管家</span><span class="bot-role">只读助手</span>')
    : `<b>${esc(m.authorName)}</b>`;
  return `
    <div class="msg ${m.agent ? 'agent' : ''} ${mine ? 'me' : ''}" data-message-id="${esc(m.id)}">
      ${m.agent ? '' : `<span class="avatar" aria-hidden="true">${esc((m.authorName || '?').slice(0, 1))}</span>`}
      <div class="bubble">
        <div class="meta">${authorLabel}<span>${esc(timeAgo(m.at))}</span></div>
        <div class="body">${linkify(esc(m.text))}</div>
        ${mine ? deliveryView(m.delivery) : ''}
      </div>
    </div>`;
}

function deliveryView(entry) {
  if (!entry) return '<div class="delivery-state">已发送</div>';
  const id = esc(entry.clientMessageId);
  if (entry.status === 'sending') return `<div class="delivery-state" role="status">${entry.serverMessageId ? '消息已发送，正在核对结果…' : '发送中…'}</div>`;
  if (entry.status === 'failed') return `<div class="delivery-state failed" role="status">${esc(entry.error || '发送失败，内容已保留。')}
    ${entry.retryable === false ? '' : `<button type="button" class="btn ghost sm" data-retry-chat="${id}">重试发送</button>`}
    <button type="button" class="btn ghost sm" data-copy-chat="${id}">复制内容</button></div>`;
  const agent = entry.agentStatus === 'failed' ? ` · 管家回答失败：${esc(entry.agentError || '请稍后重新提问；原消息已保存。')}`
    : entry.agentStatus === 'pending' ? ' · 管家回答中…'
    : entry.agentStatus === 'unknown' ? ' · 管家回复状态尚未确认，可等待同步或稍后查看' : '';
  return `<div class="delivery-state${entry.agentStatus === 'failed' ? ' failed' : ''}">已发送${agent}</div>`;
}

function linkify(text) {
  const codeSpans = [];
  let html = text.replace(/`([^`\n]+)`/g, (_, code) => {
    const idx = codeSpans.length;
    codeSpans.push(`<code>${code}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  html = html
    .replace(/^#{1,3}\s+(.+)$/gm, '<strong class="md-h">$1</strong>')
    .replace(/^\s*[-*]\s+/gm, '• ')
    .replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>')
    .replace(/@(管家|[\u4e00-\u9fa5A-Za-z0-9_]+)/g, '<b class="mention">@$1</b>')
    .replace(/\n/g, '<br>');
  return html.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeSpans[Number(idx)] || '');
}

/* ── task editor modal ─────────────────────────────────────── */

export function openTaskEditor(snap, task) {
  const owner = taskOwner(snap, task);
  const published = snap.project.status === 'published';
  const canEdit = !published && snap.me.isLeader;
  const body = `
    <div class="field"><label for="task-edit-title">任务标题</label><input id="task-edit-title" class="input" data-f="title" value="${esc(task.title)}" ${canEdit ? '' : 'disabled'} /></div>
    <div class="field"><label for="task-edit-goal">要做什么</label><textarea id="task-edit-goal" class="textarea" data-f="goal" rows="3" ${canEdit ? '' : 'disabled'}>${esc(task.goal)}</textarea></div>
    <div class="field"><label for="task-edit-owner">负责人</label>
      <select id="task-edit-owner" class="select" data-f="ownerId" ${canEdit ? '' : 'disabled'}>
        <option value="" ${task.ownerId ? '' : 'selected'}>未认领</option>
        ${snap.members.map(m => `<option value="${esc(m.id)}" ${m.id === task.ownerId ? 'selected' : ''}>${esc(m.name)}${m.id === snap.me.id ? '（我）' : ''}</option>`).join('')}
      </select>
    </div>
    <div class="field"><label for="task-edit-files">文件边界 <span class="hint">一行一个</span></label><textarea id="task-edit-files" class="textarea" data-f="files" rows="4" ${canEdit ? '' : 'disabled'}>${esc((task.files || []).join('\n'))}</textarea></div>
    <div class="field"><label for="task-edit-acceptance">验收清单 <span class="hint">一行一条</span></label><textarea id="task-edit-acceptance" class="textarea" data-f="acceptance" rows="4" ${canEdit ? '' : 'disabled'}>${esc((task.acceptance || []).join('\n'))}</textarea></div>
    ${published ? '<p class="tiny faint">已发布，任务锁定。要做下一份作业时，让组长在「小组」页点「开始新一轮」。</p>' : ''}
  `;
  const { dialog, close } = openModal({
    title: task.title,
    sub: published ? '已发布 · 只读' : `负责人：${owner?.name || '未认领'}`,
    body,
    actions: canEdit
      ? [
          { label: '取消', onClick: ({ close: c }) => c() },
          {
            label: '保存',
            kind: 'primary',
            onClick: async ({ close: c }) => {
              const get = f => dialog.querySelector(`[data-f="${f}"]`)?.value ?? '';
              const files = get('files').split('\n').map(s => s.trim()).filter(Boolean);
              const acceptance = get('acceptance').split('\n').map(s => s.trim()).filter(Boolean);
              const payload = {
                title: get('title').trim(),
                goal: get('goal').trim(),
                files,
                acceptance
              };
              if (snap.me.isLeader) {
                const nextOwner = get('ownerId');
                payload.ownerId = nextOwner || null;
              }
              const res = await run(() => api.patchTask(snap.group.id, task.id, payload), { success: '已保存' });
              if (res) {
                c();
                await refreshSnapshot();
              }
            }
          }
        ]
      : [{ label: '关闭', onClick: ({ close: c }) => c() }]
  });
  return { dialog, close };
}

/* ── snapshot + state orchestration ───────────────────────── */

function snapshotCoreKey(snap) {
  if (!snap) return '';
  return JSON.stringify({
    group: snap.group,
    project: snap.project,
    me: snap.me,
    members: snap.members,
    tasks: snap.tasks,
    stats: snap.stats,
    canPublish: snap.canPublish,
    reminder: snap.reminder
  });
}

export async function refreshSnapshot({ onlyIfChanged = false, beforeApply = null } = {}) {
  const gid = store.groupId, version = store.workspaceVersion, user = store.user;
  if (!gid || !user) return;
  const snap = await api.snapshot(gid);
  if (store.groupId !== gid || store.workspaceVersion !== version || store.user !== user) return;
  if (onlyIfChanged && store.snap?.group?.id === snap.group?.id) {
    if (snapshotCoreKey(store.snap) === snapshotCoreKey(snap)) {
      receiveChatMessages(gid, snap.messages || []);
      return snap;
    }
  }
  const restore = typeof beforeApply === 'function' ? beforeApply() : null;
  try {
    store.repo = store.repo || snap.project.repo || '';
    setSnap(snap);
  } finally {
    if (typeof restore === 'function') restore();
  }
  return snap;
}

export async function refreshSubmissions() {
  const gid = store.groupId, version = store.workspaceVersion, user = store.user;
  if (!gid || !user) return;
  try {
    const data = await api.submissions(gid);
    if (store.groupId !== gid || store.workspaceVersion !== version || store.user !== user) return;
    set({ submissions: data.submissions || [], repo: data.repo || store.repo });
    if (store.view !== 'chat') rerender();
  } catch (err) {
    if (!(err instanceof ApiError) || err.status !== 401) console.warn(err);
  }
}

function applyApprovalUpdate(snap, data) {
  snap.stats.approvals = data.approvals;
  const allAssigned = snap.tasks.length > 0 && snap.tasks.every(t => Boolean(t.ownerId));
  if (snap.project.status !== 'published') {
    snap.project.status = data.status || (data.approvals.ready && allAssigned ? 'confirmed' : 'planning');
  }
  snap.canPublish = data.approvals.ready && snap.project.status !== 'published' && allAssigned;
  setSnap(snap);
  rerender();
}

/* ── delegated events ──────────────────────────────────────── */

export function bindWorkspace(root) {
  root.addEventListener('click', async e => {
    const go = e.target.closest('[data-go]');
    if (go) { location.hash = `#/g/${store.groupId}/${go.dataset.go}`; return; }
    const sort = e.target.closest('[data-sort]');
    if (sort) { set({ taskSort: sort.dataset.sort }); rerender(); return; }
    const taskHead = e.target.closest('[data-task] .task-head');
    if (taskHead) { toggleTask(taskHead.closest('[data-task]').dataset.task); rerender(); return; }

    const approve = e.target.closest('[data-approve]');
    if (approve && !approve.disabled) {
      const snap = store.snap;
      const isSigned = snap.stats.approvals.signed.includes(snap.me.id);
      const data = await run(() => api.sign(snap.group.id, isSigned ? 'revoke' : 'sign'), { success: isSigned ? '已撤回' : '已确认' });
      if (data?.approvals) applyApprovalUpdate(snap, data);
      else { await refreshSnapshot(); rerender(); }
      return;
    }

    const action = e.target.closest('[data-action]')?.dataset.action;
    if (!action) return;
    await handleAction(action, e);
  });

  root.addEventListener('submit', async e => {
    const form = e.target.closest('form[data-form]');
    if (!form) return;
    e.preventDefault();
    const kind = form.dataset.form;
    const fd = new FormData(form);
    if (kind === 'add-member') {
      const payload = { name: String(fd.get('name') || '').trim(), role: String(fd.get('role') || '').trim(), email: String(fd.get('email') || '').trim() };
      if (!payload.name) return toast('填一下名字', 'bad');
      const res = await run(() => api.addMember(store.groupId, payload), { success: '已添加成员' });
      if (res) { form.reset(); await refreshSnapshot(); }
    }
    if (kind === 'project') {
      const deadline = fd.get('deadline') ? new Date(String(fd.get('deadline'))).toISOString() : null;
      const res = await run(() => api.patchGroup(store.groupId, {
        name: String(fd.get('name') || '').trim() || undefined,
        repo: String(fd.get('repo') || '').trim(),
        deadline
      }), { success: '设置已保存' });
      if (res) await refreshSnapshot();
    }
    if (kind === 'submit') {
      const payload = { taskId: String(fd.get('taskId') || ''), branch: String(fd.get('branch') || '').trim() };
      if (!payload.taskId) return toast('先选一份任务', 'bad');
      const btn = form.querySelector('button[type="submit"]');
      btn.disabled = true;
      btn.textContent = '检查中…';
      const res = await run(() => api.submit(store.groupId, payload), { success: '检查完成' });
      btn.disabled = false;
      btn.textContent = '检查这次提交';
      if (res) { await refreshSubmissions(); await refreshSnapshot(); }
      else { btn.disabled = false; }
    }
    if (kind === 'chat') {
      const text = String(fd.get('text') || '').trim();
      if (!text) return;
      await sendChat(text, { clearCompose: true });
    }
  });

  root.addEventListener('input', e => {
    if (e.target.matches?.('.chat-compose textarea')) saveChatDraft();
  });

  root.addEventListener('keydown', e => {
    if (!e.target.matches?.('.chat-compose textarea')) return;
    if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    const text = String(e.target.value || '').trim();
    if (!text) return;
    void sendChat(text, { clearCompose: true });
  });

  root.addEventListener('click', async e => {
    if (e.target.closest('[data-load-history]')) { await loadOlderMessages(); return; }
    const retry = e.target.closest('[data-retry-chat]');
    const copyFailed = e.target.closest('[data-copy-chat]');
    if ((retry || copyFailed) && store.user) {
      const id = retry?.dataset.retryChat || copyFailed.dataset.copyChat;
      const item = chatSession.get(store.user.id, store.groupId).outbox.find(entry => entry.clientMessageId === id);
      if (item && copyFailed) copy(item.text);
      if (item && retry && item.status === 'failed' && item.retryable !== false) {
        await chatDelivery.send(store.user.id, store.groupId, item, store.workspaceVersion);
      }
      return;
    }
    const ask = e.target.closest('[data-ask]');
    if (ask) { await sendChat(`@管家 ${ask.dataset.ask}`); return; }
    const act = e.target.closest('[data-action="mention-agent"]');
    if (act) {
      const ta = document.querySelector('.chat-compose textarea');
      if (ta) { ta.value = (ta.value ? ta.value + ' ' : '') + '@管家 '; ta.focus(); saveChatDraft(); }
    }
  });
}

async function handleAction(action, e) {
  const snap = store.snap;
  const gid = store.groupId;
  switch (action) {
    case 'copy-invite':
      return copy(snap.group.inviteCode);
    case 'start-round': {
      openModal({
        title: '开始新一轮',
        sub: '当前任务和提交会归档。成员和群聊还在。',
        body: `
          <div class="field"><label>新仓库 <span class="hint">owner/repo，可以先留空</span></label><input class="input mono" data-f="repo" placeholder="owner/repo" /></div>
          <div class="field"><label>新作业要求 <span class="hint">至少 20 个字</span></label><textarea class="textarea" data-f="brief" rows="5"></textarea></div>
          <div class="field"><label>新截止时间 <span class="hint">可以先不填</span></label><input class="input" data-f="deadline" type="datetime-local" /></div>`,
        actions: [
          { label: '取消', onClick: ({ close }) => close() },
          {
            label: '开始',
            kind: 'primary',
            onClick: async ({ dialog, close }) => {
              const repo = dialog.querySelector('[data-f="repo"]')?.value.trim() || '';
              const brief = dialog.querySelector('[data-f="brief"]')?.value.trim() || '';
              const rawDeadline = dialog.querySelector('[data-f="deadline"]')?.value || '';
              const payload = { repo, brief };
              if (rawDeadline) payload.deadline = new Date(rawDeadline).toISOString();
              const res = await run(() => api.startRound(gid, payload), { success: '新一轮已开始' });
              if (!res) return;
              close();
              roundsCache = res.rounds || [];
              roundsCacheGroupId = gid;
              if (res.snapshot) setSnap(res.snapshot);
              else await refreshSnapshot();
            }
          }
        ]
      });
      return;
    }
    case 'resplit': {
      const res = await run(() => api.split(gid), { success: '已重新拆分' });
      if (res) { setSnap(res); rerender(); }
      return;
    }
    case 'remove-member': {
      const mid = e.target.closest('[data-member-id]').dataset.memberId;
      const ok = await confirmModal({ title: '移除成员', message: '移除后这位成员的任务会转给组长。确定吗？', confirmLabel: '移除', danger: true });
      if (!ok) return;
      const res = await run(() => api.removeMember(gid, mid), { success: '已移除' });
      if (res) { await refreshSnapshot(); rerender(); }
      return;
    }
    case 'toggle-my-sign': {
      const isSigned = snap.stats.approvals.signed.includes(snap.me.id);
      const data = await run(() => api.sign(gid, isSigned ? 'revoke' : 'sign'), { success: isSigned ? '已撤回' : '已确认' });
      if (data?.approvals) applyApprovalUpdate(snap, data);
      else { await refreshSnapshot(); rerender(); }
      return;
    }
    case 'publish': {
      const ok = await confirmModal({ title: '发布分工', message: '发布后任务锁定，每份任务会生成成员提示词。确定发布吗？', confirmLabel: '发布' });
      if (!ok) return;
      const res = await run(() => api.publish(gid), { success: '已发布' });
      if (res) {
        setSnap(res.snapshot); rerender();
        showPromptModal(res.prompts, res.protocol, res.version);
      }
      return;
    }
    case 'copy-prompt': {
      const tid = e.target.closest('[data-task-id]').dataset.taskId;
      const data = await run(() => api.prompts(gid), { quiet: true });
      const prompt = data?.prompts?.find(p => p.taskId === tid);
      if (prompt) copy(prompt.text); else toast('提示词还没生成', 'bad');
      return;
    }
    case 'all-prompts': {
      const data = await run(() => api.prompts(gid), { quiet: true });
      if (!data) return;
      showPromptModal(data.prompts, data.protocol, data.version);
      return;
    }
    case 'claim-task': {
      const tid = e.target.closest('[data-task-id]')?.dataset.taskId;
      if (!tid) return;
      const res = await run(() => api.claimTask(gid, tid), { success: '已认领' });
      if (res?.snapshot) setSnap(res.snapshot);
      else if (res) await refreshSnapshot();
      return;
    }
    case 'release-task': {
      const tid = e.target.closest('[data-task-id]')?.dataset.taskId;
      if (!tid) return;
      const res = await run(() => api.releaseTask(gid, tid), { success: '已放开' });
      if (res?.snapshot) setSnap(res.snapshot);
      else if (res) await refreshSnapshot();
      return;
    }
    case 'edit-task': {
      const tid = e.target.closest('[data-task-id]').dataset.taskId;
      const task = snap.tasks.find(t => t.id === tid);
      if (task) openTaskEditor(snap, task);
      return;
    }
    case 'delete-task': {
      const tid = e.target.closest('[data-task-id]').dataset.taskId;
      const ok = await confirmModal({ title: '删除任务', message: '删除后这份任务不再出现在分工里。确定吗？', confirmLabel: '删除', danger: true });
      if (!ok) return;
      const res = await run(() => api.deleteTask(gid, tid), { success: '已删除' });
      if (res) { await refreshSnapshot(); rerender(); }
      return;
    }
    case 'go-submissions':
      location.hash = `#/g/${gid}/submissions`;
      return;
    case 'save-repo': {
      const value = document.getElementById('repo-input')?.value.trim() || '';
      const res = await run(() => api.setRepo(gid, value), { success: '仓库已保存' });
      if (res) { set({ repo: value }); await refreshSnapshot(); }
      return;
    }
    case 'load-repo': {
      const status = document.getElementById('repo-status');
      if (status) status.textContent = '校验中…';
      const res = await run(() => api.repo(gid), { quiet: true });
      if (!res) return;
      if (res.repo) {
        set({ repoInfo: res.repo, repo: res.repo.owner + '/' + res.repo.repo });
        const live = document.getElementById('repo-status');
        if (live) live.textContent = `已连接 ${res.repo.owner}/${res.repo.repo} · 默认分支 ${res.repo.defaultBranch}${res.repo.private ? ' · 私有仓库不可用' : ''}`;
        toast('仓库可读');
      } else {
        const live = document.getElementById('repo-status');
        if (live) live.textContent = res.error || '仓库不可读';
        toast(res.error || '仓库不可读', 'bad');
      }
      return;
    }
    case 'recheck': {
      const sid = e.target.closest('[data-sub-id]').dataset.subId;
      const res = await run(() => api.recheck(gid, sid), { success: '已重新检查' });
      if (res) { await refreshSubmissions(); await refreshSnapshot(); }
      return;
    }
  }
}

export function showPromptModal(prompts, protocol, version) {
  const list = prompts.map(p => `
    <div style="border-top:1px solid var(--hair);padding:12px 0">
      <div class="row" style="margin-bottom:6px">
        <b class="small">${esc(p.ownerName)}</b>
        <span class="tiny faint">T${esc((p.taskId || '').slice(-4))} · ${esc(version || '')}</span>
        <span class="grow"></span>
        <button class="btn sm" type="button" data-copy-p="${esc(p.taskId)}">${icon('copy', 12)}复制</button>
      </div>
      <pre class="tiny" style="margin:0;white-space:pre-wrap;max-height:150px;overflow:auto;color:var(--ink-2);font-family:var(--mono);line-height:1.7">${esc(p.text.slice(0, 700))}${p.text.length > 700 ? '\n…' : ''}</pre>
    </div>`).join('');
  const body = `
    <p class="small muted" style="margin-bottom:10px">每份任务对应一段提示词，发给成员粘进各自用的 AI。最后是合并说明。</p>
    ${list}
    <div style="border-top:1px solid var(--hair);padding-top:12px;margin-top:6px">
      <div class="row" style="margin-bottom:6px"><b class="small">合并说明</b><span class="grow"></span>
        <button class="btn sm" type="button" data-copy-protocol>${icon('copy', 12)}复制</button></div>
      <pre class="tiny" style="margin:0;white-space:pre-wrap;max-height:170px;overflow:auto;color:var(--ink-2);font-family:var(--mono);line-height:1.7">${esc(protocol || '')}</pre>
    </div>`;
  const { dialog } = openModal({ title: '成员提示词', sub: version ? `版本 ${version}` : '', body, actions: [{ label: '关闭', kind: 'primary', onClick: ({ close }) => close() }] });
  dialog.addEventListener('click', e => {
    const b = e.target.closest('[data-copy-p]');
    if (b) {
      const p = prompts.find(x => x.taskId === b.dataset.copyP);
      if (p) copy(p.text);
    }
    if (e.target.closest('[data-copy-protocol]')) copy(protocol || '');
  });
}

async function sendChat(text, { clearCompose = false } = {}) {
  const gid = store.groupId, version = store.workspaceVersion, user = store.user;
  if (!user || !gid || store.snap?.group.id !== gid || store.route !== 'workspace') return;
  text = text.trim();
  if (!text) return;
  if (text.length > 2000) return toast('消息最多 2000 字，内容仍保留在输入框中。', 'bad');
  try {
    const textarea = document.querySelector?.('.chat-compose textarea');
    const consumeDraft = clearCompose && textarea?.value.trim() === text;
    // Move draft + outbox in one localStorage write, avoiding duplicate restored drafts.
    const item = chatSession.enqueue(user.id, gid, text, store.snap.me?.name || user.name || '我', { consumeDraft });
    if (consumeDraft) textarea.value = '';
    updateDraftStatus();
    updateChatLog({ scrollToBottom: true });
    await chatDelivery.send(user.id, gid, item, version);
  } catch (err) {
    toast(errText(err), 'bad');
  }
}

export { errText };
