import { api, ApiError } from './api.js';
import { esc, icon, raw, toast, copy, openModal, confirmModal } from './ui.js';
import { store, set, setSnap, toggleTask, rerender } from './store.js';

/* ── helpers ───────────────────────────────────────────────── */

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

/* ── board ─────────────────────────────────────────────────── */

export function boardView(snap) {
  const { project, tasks, members, stats, me, group, reminder } = snap;
  const published = project.status === 'published';
  const missing = stats.approvals.required - stats.approvals.signed.length;
  const mine = tasks.filter(t => t.ownerId === me.id);
  const sorted = store.taskSort === 'owner'
    ? [...tasks].sort((a, b) => a.ownerId.localeCompare(b.ownerId) || a.order - b.order)
    : [...tasks].sort((a, b) => a.order - b.order);

  const onboard = !published && stats.approvals.signed.length === 0
    ? `<div class="onboard">
        <div class="ob-body">
          <b>先看一眼分工，再让每个人确认</b>
          <ol>
            <li>组长在「小组」页把成员补到计划人数，然后重新拆分。</li>
            <li>每个人打开自己那份，确认要做什么、改哪些文件。</li>
            <li>${missing} 人全部确认后，组长点「发布分工」，任务锁定并生成每人的提示词。</li>
          </ol>
        </div>
        <button class="btn sm" data-go="team">去补成员</button>
      </div>`
    : '';

  return `
    <section class="board">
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
            ${stats.failing ? `<span class="stat chip warn">${stats.failing} 份提交有缺口</span>` : ''}
          </div>
        </div>
        <aside class="note">
          <div class="n-head">${icon('lanes', 12)}管家</div>
          <p>${published
            ? '分工锁定后，改任务需要组长重新打开一轮。现在可以复制每人的提示词开工。'
            : `还差 ${missing} 人确认。确认只代表“我看过并同意这份分工”，不代表已经做完。`}</p>
          ${reminder?.label ? `<div class="tiny faint">距离截止 ${esc(reminder.label)}</div>` : ''}
        </aside>
      </div>

      ${onboard}

      <details class="brief">
        <summary>${icon('doc', 13)}<span class="brief-title">原始要求</span><span class="chev">${esc(project.brief.length)} 字 · 展开</span></summary>
        <div class="brief-body"><pre>${esc(project.brief)}</pre></div>
      </details>

      <div class="section-head">
        <h2>子任务</h2>
        <div class="right">
          <div class="seg" role="group" aria-label="排序">
            <button type="button" class="${store.taskSort === 'order' ? 'on' : ''}" data-sort="order">按顺序</button>
            <button type="button" class="${store.taskSort === 'owner' ? 'on' : ''}" data-sort="owner">按成员</button>
          </div>
          ${published ? `<button class="btn sm" data-action="all-prompts">${icon('copy', 12)}全部提示词</button>` : ''}
        </div>
      </div>

      <div class="tasks">
        ${sorted.map(t => taskView(snap, t, { published })).join('') || '<div class="empty">还没有子任务。组长可以在「小组」页补成员后重新拆分。</div>'}
      </div>

      ${approvalView(snap)}
    </section>`;
}

function taskView(snap, task, { published }) {
  const owner = taskOwner(snap, task);
  const open = store.expanded.has(task.id);
  const isMine = owner?.id === snap.me.id;
  const deps = (task.dependencyIds || [])
    .map(id => memberOf(snap, id)?.name)
    .filter(Boolean);
  return `
    <article class="task ${open ? 'open' : ''}" data-task="${esc(task.id)}">
      <div class="task-head">
        <div class="task-index">${String(task.order + 1).padStart(2, '0')}</div>
        <div class="task-main">
          <div class="task-title">
            ${esc(task.title)}
            ${isMine ? '<span class="mine">我</span>' : ''}
          </div>
          <p class="task-goal">${esc(task.goal || '还没有写目标')}</p>
          ${task.drift ? `<div class="task-flag">${icon('alert', 11)}这份用了旧版做法，发布前需要先对齐</div>` : ''}
          <div class="task-meta">
            ${(task.files || []).slice(0, 4).map(f => `<span class="chip">${esc(f)}</span>`).join('')}
            ${(task.files || []).length > 4 ? `<span class="chip">+${task.files.length - 4}</span>` : ''}
            ${deps.length ? `<span class="chip">依赖 ${esc(deps.join('、'))}</span>` : ''}
          </div>
        </div>
        <div class="task-owner">
          <span class="avatar" aria-hidden="true">${esc((owner?.name || '?').slice(0, 1))}</span>
          <span class="who"><b>${esc(owner?.name || '未分配')}</b><span>${esc(owner?.role || '')}</span></span>
        </div>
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
            ${published ? `<h4 style="margin-top:14px">提示词版本</h4><div class="small muted">${esc(snap.project.promptVersion || 'v1')} · 发布后锁定</div>` : ''}
          </div>
        </div>
        <div class="actions">
          ${published
            ? `<button class="btn sm" data-action="copy-prompt" data-task-id="${esc(task.id)}">${icon('copy', 12)}复制提示词</button>`
            : `<button class="btn sm" data-action="edit-task" data-task-id="${esc(task.id)}">${isMine || snap.me.isLeader ? '编辑这份' : '查看这份'}</button>`}
          ${!published && snap.me.isLeader && tasksCount(snap) > 1
            ? `<button class="btn sm danger" data-action="delete-task" data-task-id="${esc(task.id)}">删除</button>`
            : ''}
          ${published && snap.project.repo
            ? `<a class="btn sm" href="https://github.com/${esc(snap.project.repo)}" target="_blank" rel="noreferrer noopener">${icon('github', 12)}打开仓库</a>`
            : ''}
        </div>
      </div>
    </article>`;
}

const tasksCount = snap => snap.tasks.length;

function approvalView(snap) {
  const { stats, canPublish, me } = snap;
  const published = snap.project.status === 'published';
  if (published) {
    return `<div class="approval">
      <span class="state">分工已发布 <b>${esc(snap.project.promptVersion || 'v1')}</b>，任务锁定</span>
      <div class="cta">
        <button class="btn sm" data-action="go-submissions">${icon('commit', 12)}看提交检查</button>
      </div>
    </div>`;
  }
  const signedSet = new Set(stats.approvals.signed);
  const mySigned = signedSet.has(me.id);
  return `<div class="approval">
    <span class="state"><b>${stats.approvals.signed.length}/${stats.approvals.required}</b> 已确认${stats.approvals.ready ? '，可以发布' : ''}</span>
    <div class="seals">
      ${snap.members.map(m => `<button class="seal ${signedSet.has(m.id) ? 'ok' : ''}" type="button" data-approve="${esc(m.id)}" ${m.id !== me.id ? 'disabled title="只能确认自己"' : ''}>
        ${signedSet.has(m.id) ? icon('check', 11) : ''}${esc(m.name)}
      </button>`).join('')}
    </div>
    <div class="cta">
      <button class="btn sm" data-action="toggle-my-sign">${mySigned ? '撤回我的确认' : '我确认这份分工'}</button>
      ${me.isLeader
        ? `<button class="btn primary sm" data-action="publish" ${canPublish ? '' : 'disabled'} title="${canPublish ? '' : '全员确认后才能发布'}">${icon('arrow', 12)}发布分工</button>`
        : `<span class="tiny faint">等组长发布</span>`}
    </div>
  </div>`;
}

/* ── team ──────────────────────────────────────────────────── */

export function teamView(snap) {
  const { members, me, group, project, stats } = snap;
  const lead = members.find(m => m.userId === group.leaderId);
  return `
    <section>
      <div class="page-head">
        <h1>小组</h1>
        <p>成员、邀请码与拆分。第一个注册并登录小组的人是组长；组员用邀请码加入。</p>
      </div>

      <div class="panel">
        <div class="panel-head"><h2>邀请成员</h2><span class="tiny faint">把邀请码发给他们，注册时选择“加入小组”</span></div>
        <div class="invite">
          <code id="invite-code">${esc(group.inviteCode)}</code>
          <button class="btn" type="button" data-action="copy-invite">${icon('copy', 12)}复制</button>
        </div>
        <div class="hr"></div>
        <div class="panel-head"><h2>成员</h2><span class="tiny faint">${members.length} 人 · 计划 ${project.planSize || members.length} 人</span></div>
        <div class="member-list">
          ${members.map(m => `
            <div class="member">
              <span class="avatar" aria-hidden="true">${esc(m.name.slice(0, 1))}</span>
              <div class="m-main">
                <b>${esc(m.name)}${m.id === group.leaderId ? ' <span class="tag">组长</span>' : ''}${m.id === me.id ? ' <span class="tag">我</span>' : ''}${m.placeholder ? ' <span class="tag">未注册</span>' : ''}</b>
                <span>${esc(m.role)}${m.userId ? '' : ' · 还没有账号'}</span>
              </div>
              <div class="m-side">
                ${stats.approvals.signed.includes(m.id) ? '已确认' : '待确认'}
                ${me.isLeader && m.id !== me.id && project.status !== 'published'
                  ? `<button class="btn ghost sm" type="button" data-action="remove-member" data-member-id="${esc(m.id)}" title="移除成员">移除</button>`
                  : ''}
              </div>
            </div>`).join('')}
        </div>
        ${me.isLeader && project.status !== 'published' ? `
          <form class="add-member" data-form="add-member">
            <div class="field" style="margin:0"><label>名字</label><input class="input" name="name" required maxlength="24" /></div>
            <div class="field" style="margin:0"><label>分工</label><input class="input" name="role" placeholder="例：前端" maxlength="24" /></div>
            <div class="field" style="margin:0"><label>邮箱 <span class="hint">选填，用于绑定账号</span></label><input class="input" name="email" type="email" /></div>
            <button class="btn" type="submit">${icon('plus', 12)}添加</button>
          </form>` : ''}
      </div>

      <div class="panel">
        <div class="panel-head">
          <h2>拆分</h2>
          <span class="tiny faint">按当前人数重新拆一次；会清空已有的确认</span>
          <div class="right">
            <button class="btn sm" type="button" data-action="resplit" ${project.status !== 'planning' ? 'disabled' : ''}>${icon('lanes', 12)}按 ${members.length} 人重新拆分</button>
          </div>
        </div>
        <p class="small muted" style="line-height:1.75">拆分依据是作业要求里的能力域：界面、接口、管家、提交检查、合并文档。每份任务都会带上文件边界和验收清单，发布后会生成对应的成员提示词。</p>
      </div>

      <div class="panel">
        <div class="panel-head"><h2>项目设置</h2>${me.isLeader ? '' : '<span class="tiny faint">只有组长可以修改</span>'}</div>
        <form data-form="project">
          <div class="field"><label>项目名称</label><input class="input" name="name" value="${esc(project.name)}" ${me.isLeader ? '' : 'disabled'} /></div>
          <div class="field"><label>公开仓库 <span class="hint">owner/repo，用于提交检查</span></label><input class="input mono" name="repo" value="${esc(project.repo)}" placeholder="owner/repo" ${me.isLeader ? '' : 'disabled'} /></div>
          <div class="field"><label>截止时间</label><input class="input" name="deadline" type="datetime-local" value="${esc(toLocal(project.deadline))}" ${me.isLeader ? '' : 'disabled'} /></div>
          ${me.isLeader ? '<button class="btn primary" type="submit">保存设置</button>' : ''}
        </form>
      </div>
    </section>`;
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
        <div class="repo-bar">
          ${icon('github', 14)}
          <input class="input" id="repo-input" value="${esc(store.repo || project.repo || '')}" placeholder="owner/repo" ${me.isLeader ? '' : 'disabled'} />
          ${me.isLeader ? '<button class="btn sm" type="button" data-action="save-repo">保存仓库</button>' : ''}
          <button class="btn sm" type="button" data-action="load-repo">${icon('refresh', 12)}校验</button>
        </div>
        <div id="repo-status" class="small faint"></div>
      </div>

      ${published ? `
        <div class="panel">
          <div class="panel-head"><h2>提交我的任务</h2><span class="tiny faint">读取仓库里的分支，不必输入提交号</span></div>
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
            <button class="btn primary" type="submit" ${myTasks.length ? '' : 'disabled'}>${icon('commit', 12)}检查这次提交</button>
          </form>
        </div>` : `<div class="onboard"><div class="ob-body"><b>分工还没发布</b><p class="small muted">发布后成员才能提交。先回到分工板确认并发布。</p></div><button class="btn sm" data-go="board">去分工板</button></div>`}

      <div class="section-head"><h2>最近的提交</h2><div class="right tiny faint">只保留每份任务的最新一次</div></div>
      <div class="sub-list">
        ${store.submissions.length ? store.submissions.map(s => submissionRow(snap, s)).join('') : '<div class="empty">还没有提交。发布分工后，让成员提交分支并在这里检查。</div>'}
      </div>
    </section>`;
}

function submissionRow(snap, s) {
  const label = s.status === 'pass' ? '通过' : s.status === 'warn' ? '要补' : s.status === 'fail' ? '缺文件' : '待检查';
  return `
    <div class="sub-row">
      <div class="s-head">
        <b>${esc(s.taskTitle)}</b>
        <span class="who">${esc(s.memberName)} · ${esc(s.branch || '默认分支')}</span>
        <span class="status ${esc(s.status)}">${label}</span>
        <span class="when">${esc(timeAgo(s.checkedAt || s.createdAt))}</span>
        ${snap.me.isLeader ? `<button class="btn ghost sm" type="button" data-action="recheck" data-sub-id="${esc(s.id)}">重查</button>` : ''}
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

/* ── chat ──────────────────────────────────────────────────── */

export function chatView(snap) {
  const { messages, stats, project, tasks } = snap;
  return `
    <section>
      <div class="page-head">
        <h1>对话</h1>
        <p>组内讨论。提到 <b>@管家</b>，它会读当前分工、确认与提交状态再回答；回答只依据真实数据。</p>
      </div>
      <div class="chat">
        <div class="chat-main">
          <div class="chat-log" id="chat-log">
            ${messages.map(messageView).join('') || '<div class="empty">还没有消息。可以问管家：“谁还没确认？”</div>'}
          </div>
          <form class="chat-compose" data-form="chat">
            <textarea name="text" rows="2" placeholder="说点什么，或 @管家 提问" aria-label="消息"></textarea>
            <div class="chat-actions">
              <button class="btn ghost sm" type="button" data-action="mention-agent">${icon('at', 12)}管家</button>
              <button class="btn primary sm" type="submit">发送</button>
            </div>
          </form>
        </div>
        <aside class="chat-aside">
          <div>
            <h3>当前状态</h3>
            <div class="kv">
              <div><span>确认</span><b>${stats.approvals.signed.length}/${stats.approvals.required}</b></div>
              <div><span>发布</span><b>${project.status === 'published' ? esc(project.promptVersion || '已发布') : '未发布'}</b></div>
              <div><span>提交</span><b>${stats.submissions} 份</b></div>
              <div><span>缺口</span><b>${stats.failing + stats.warning} 份</b></div>
            </div>
          </div>
          <div>
            <h3>可以这样问</h3>
            <div class="kv">
              <div><button class="btn ghost sm" type="button" data-ask="谁还没确认？">谁还没确认？</button></div>
              <div><button class="btn ghost sm" type="button" data-ask="查一下提交">查一下提交</button></div>
              <div><button class="btn ghost sm" type="button" data-ask="离截止还有多久？">还有多久截止</button></div>
              <div><button class="btn ghost sm" type="button" data-ask="每份任务谁负责？">谁负责哪份</button></div>
            </div>
          </div>
        </aside>
      </div>
    </section>`;
}

function messageView(m) {
  const mine = m.authorId === store.user?.id;
  return `
    <div class="msg ${m.agent ? 'agent' : ''} ${mine ? 'me' : ''}">
      ${m.agent ? `<span class="avatar" aria-hidden="true">${icon('lanes', 12)}</span>` : `<span class="avatar" aria-hidden="true">${esc((m.authorName || '?').slice(0, 1))}</span>`}
      <div class="bubble">
        <div class="meta"><b>${esc(m.authorName)}</b>${m.agent ? '<span>· 管家</span>' : ''}<span>${esc(timeAgo(m.at))}</span></div>
        <div class="body">${linkify(esc(m.text))}</div>
      </div>
    </div>`;
}

function linkify(text) {
  return text
    .replace(/@(管家|[\u4e00-\u9fa5A-Za-z0-9_]+)/g, '<b style="color:var(--action)">@$1</b>')
    .replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/\n/g, '<br>');
}

/* ── task editor modal ─────────────────────────────────────── */

export function openTaskEditor(snap, task) {
  const owner = taskOwner(snap, task);
  const canEdit = snap.me.isLeader || owner?.id === snap.me.id;
  const published = snap.project.status === 'published';
  const body = `
    <div class="field"><label>任务标题</label><input class="input" data-f="title" value="${esc(task.title)}" ${canEdit && !published ? '' : 'disabled'} /></div>
    <div class="field"><label>要做什么</label><textarea class="textarea" data-f="goal" rows="3" ${canEdit && !published ? '' : 'disabled'}>${esc(task.goal)}</textarea></div>
    <div class="field"><label>负责人</label>
      <select class="select" data-f="ownerId" ${snap.me.isLeader && !published ? '' : 'disabled'}>
        ${snap.members.map(m => `<option value="${esc(m.id)}" ${m.id === task.ownerId ? 'selected' : ''}>${esc(m.name)}${m.id === snap.me.id ? '（我）' : ''}</option>`).join('')}
      </select>
    </div>
    <div class="field"><label>文件边界 <span class="hint">一行一个</span></label><textarea class="textarea" data-f="files" rows="4" ${canEdit && !published ? '' : 'disabled'}>${esc((task.files || []).join('\n'))}</textarea></div>
    <div class="field"><label>验收清单 <span class="hint">一行一条</span></label><textarea class="textarea" data-f="acceptance" rows="4" ${canEdit && !published ? '' : 'disabled'}>${esc((task.acceptance || []).join('\n'))}</textarea></div>
    ${published ? '<p class="tiny faint">已发布，任务锁定。需要修改时让组长在「小组」页重新打开一轮。</p>' : ''}
  `;
  const { dialog, close } = openModal({
    title: task.title,
    sub: published ? '已发布 · 只读' : `负责人：${owner?.name || '未分配'}`,
    body,
    actions: published
      ? [{ label: '关闭', onClick: ({ close: c }) => c() }]
      : [
          { label: '取消', onClick: ({ close: c }) => c() },
          {
            label: '保存',
            kind: 'primary',
            onClick: async ({ close: c }) => {
              const get = f => dialog.querySelector(`[data-f="${f}"]`)?.value ?? '';
              const files = get('files').split('\n').map(s => s.trim()).filter(Boolean);
              const acceptance = get('acceptance').split('\n').map(s => s.trim()).filter(Boolean);
              const res = await run(() => api.patchTask(snap.group.id, task.id, {
                title: get('title').trim(),
                goal: get('goal').trim(),
                ownerId: get('ownerId'),
                files,
                acceptance
              }), { success: '已保存' });
              if (res) {
                c();
                await refreshSnapshot();
              }
            }
          }
        ]
  });
  return { dialog, close };
}

/* ── snapshot + state orchestration ───────────────────────── */

export async function refreshSnapshot() {
  if (!store.groupId) return;
  const snap = await api.snapshot(store.groupId);
  setSnap(snap);
  store.repo = store.repo || snap.project.repo || '';
  return snap;
}

export async function refreshSubmissions() {
  if (!store.groupId) return;
  try {
    const data = await api.submissions(store.groupId);
    set({ submissions: data.submissions || [], repo: data.repo || store.repo }); rerender();
  } catch (err) {
    if (!(err instanceof ApiError) || err.status !== 401) console.warn(err);
  }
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
      if (data?.approvals) {
        snap.stats.approvals = data.approvals;
        snap.canPublish = data.approvals.ready && snap.project.status !== 'published';
        setSnap(snap); rerender();
      } else { await refreshSnapshot(); rerender(); }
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
      form.reset();
      await sendChat(text);
    }
  });

  root.addEventListener('click', async e => {
    const ask = e.target.closest('[data-ask]');
    if (ask) { await sendChat(`@管家 ${ask.dataset.ask}`); return; }
    const act = e.target.closest('[data-action="mention-agent"]');
    if (act) {
      const ta = document.querySelector('.chat-compose textarea');
      if (ta) { ta.value = (ta.value ? ta.value + ' ' : '') + '@管家 '; ta.focus(); }
    }
  });
}

async function handleAction(action, e) {
  const snap = store.snap;
  const gid = store.groupId;
  switch (action) {
    case 'copy-invite':
      return copy(snap.group.inviteCode);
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
      if (data?.approvals) {
        snap.stats.approvals = data.approvals;
        snap.canPublish = data.approvals.ready && snap.project.status !== 'published';
        setSnap(snap); rerender();
      } else { await refreshSnapshot(); rerender(); }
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
        if (status) status.textContent = `已连接 ${res.repo.owner}/${res.repo.repo} · 默认分支 ${res.repo.defaultBranch}${res.repo.private ? ' · 私有仓库不可用' : ''}`;
        toast('仓库可读');
      } else {
        if (status) status.textContent = res.error || '仓库不可读';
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

async function sendChat(text) {
  const gid = store.groupId;
  const snap = store.snap;
  if (!gid) return;
  try {
    const res = await api.sendMessage(gid, text);
    const msgs = [...snap.messages];
    if (res.message) msgs.push(res.message);
    if (res.reply) msgs.push(res.reply);
    snap.messages = msgs;
    setSnap(snap); rerender();
    requestAnimationFrame(() => {
      const log = document.getElementById('chat-log');
      if (log) log.scrollTop = log.scrollHeight;
    });
  } catch (err) {
    toast(errText(err), 'bad');
  }
}

export { errText };
