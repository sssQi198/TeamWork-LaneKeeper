import { api, ApiError } from './api.js';
import { esc, icon, toast, copy } from './ui.js';
import { store, set, parseRoute, setSnap, loadView, setRerender } from './store.js';
import {
  boardView, teamView, submissionsView, chatView, chatAsideStatsHtml,
  bindWorkspace, refreshSnapshot, refreshSubmissions, errText, receiveChatMessages,
  saveChatDraft, restoreChatCompose, clearChatSession, cancelChatHistory,
  updateChatLog, updateHistoryControls
} from './views.js';
import { createMessagePoller } from './chat-sync.js';

const app = document.getElementById('app');
let routeVersion = 0;
let deadlineNotice = null;
let deadlineReminderTicket = 0;
let syncStatus = 'connecting';
const syncLabels = {
  connecting: '正在连接消息同步…',
  connected: '消息自动同步中 · 约每 3 秒检查',
  retrying: '连接暂时中断，正在自动重试…',
  unavailable: '无法同步消息，请重新登录或检查小组权限'
};
const chatPoller = createMessagePoller({
  fetchPage: (gid, cursor, signal) => api.messagePage(gid, cursor, signal),
  onMessages: receiveChatMessages,
  onStatus(status) {
    syncStatus = status;
    updateSyncStatus();
  }
});

function updateSyncStatus() {
  const status = document.getElementById('chat-sync-status');
  if (status) status.textContent = syncLabels[syncStatus];
}

function syncChatLifecycle() {
  if (store.user && store.route === 'workspace' && store.view === 'chat' &&
      store.snap?.group.id === store.groupId && document.visibilityState !== 'hidden') {
    chatPoller.start(store.groupId, store.snap.messageCursor);
    updateSyncStatus();
  } else {
    chatPoller.stop();
  }
}

function clearSession({ broadcast = true } = {}) {
  if (!store.user) return;
  const uid = store.user.id;
  const cleared = clearChatSession(uid);
  chatPoller.reset();
  stopPolling();
  deadlineNotice = null;
  deadlineReminderTicket++;
  store.workspaceVersion++;
  store.user = null; store.groups = []; store.snap = null; store.groupId = null;
  store.authTab = 'login'; store.route = 'auth';
  if (location.hash) {
    if (typeof history !== 'undefined' && typeof history.replaceState === 'function') {
      history.replaceState(null, '', (location.pathname || '/') + (location.search || ''));
    } else {
      location.hash = '';
    }
  }
  render();
  if (broadcast) {
    try {
      // Signal other tabs without retaining any message content or account marker.
      localStorage.setItem('lanekeeper:chat:logout', JSON.stringify({ userId: uid, at: Date.now() }));
      localStorage.removeItem('lanekeeper:chat:logout');
    } catch { /* Local cleanup result is reported below. */ }
  }
  if (!cleared) toast('已退出，但浏览器拒绝清理本地草稿，请在浏览器中清除此站点的数据。', 'bad');
}

window.addEventListener('focus', () => { syncChatLifecycle(); chatPoller.refresh(); });
window.addEventListener('online', () => { syncChatLifecycle(); chatPoller.refresh(); });
document.addEventListener('visibilitychange', () => { if (document.hidden) saveChatDraft(); syncChatLifecycle(); if (!document.hidden) chatPoller.refresh(); });
app.addEventListener('click', event => {
  const button = event.target.closest('[data-ack-reminder]');
  if (!button || button.disabled) return;
  void ackDeadlineReminder(button.dataset.ackReminder);
});
window.addEventListener('pagehide', () => { saveChatDraft(); cancelChatHistory(); chatPoller.stop(); stopPolling(); });
window.addEventListener('pageshow', () => { syncChatLifecycle(); syncPolling(); });
window.addEventListener('storage', event => {
  if (event.key !== 'lanekeeper:chat:logout' || !event.newValue || !store.user) return;
  try {
    if (JSON.parse(event.newValue).userId === store.user.id) clearSession({ broadcast: false });
  } catch { /* Ignore unrelated/malformed storage events. */ }
});

/** 用户主动切换：点「切换小组」后置位，只活在这次页面进程里。 */
let userAskedGroups = false;

/* ── boot ──────────────────────────────────────────────────── */

async function boot() {
  app.innerHTML = '<div class="loading">正在打开…</div>';
  try {
    const me = await api.me();
    store.user = me.user;
    store.groups = me.groups || [];
  } catch (err) {
    if (!(err instanceof ApiError) || err.status !== 401) console.error(err);
    store.user = null;
  }
  setRerender(render);
  window.addEventListener('hashchange', route);
  document.addEventListener('visibilitychange', onVisibility);
  await route();
}

async function refreshGroupsList(version) {
  const user = store.user;
  if (!user) return;
  try {
    const me = await api.me();
    if (version !== routeVersion || store.user !== user || store.route !== 'groups') return;
    const next = me.groups || [];
    const changed = JSON.stringify(next) !== JSON.stringify(store.groups);
    store.user = me.user || store.user;
    store.groups = next;
    if (changed) render();
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) clearSession({ broadcast: false });
  }
}

async function route() {
  saveChatDraft();
  cancelChatHistory();
  const version = ++routeVersion;
  chatPoller.stop();
  const r = parseRoute();
  if (!store.user) {
    store.route = 'auth';
    return render();
  }
  if (!r.groupId) {
    // 用户主动切换：这次去 #/groups 是按钮点的，不要自动跳回唯一小组。
    if (userAskedGroups) {
      userAskedGroups = false;
      store.route = 'groups';
      render();
      void refreshGroupsList(version);
      return;
    }
    // First arrival only. 切换小组 sets #/groups after route is already "workspace".
    // Login still has route "auth", so a single group still opens directly.
    if (store.groups.length === 1 && (store.route === 'loading' || store.route === 'auth')) {
      return (location.hash = `#/g/${store.groups[0].id}/board`);
    }
    store.route = 'groups';
    render();
    void refreshGroupsList(version);
    return;
  }
  if (store.groupId === r.groupId && store.snap) {
    const entering = store.route !== 'workspace';
    store.route = 'workspace';
    loadView(r.view);
    render();
    if (entering) void refreshDeadlineReminder();
    return;
  }
  store.workspaceVersion++;
  store.groupId = r.groupId;
  if (deadlineNotice && deadlineNotice.gid !== r.groupId) deadlineNotice = null;
  store.snap = null;
  store.repo = ''; store.repoInfo = null;
  store.view = r.view || 'board';
  store.expanded = new Set();
  store.submissions = [];
  store.route = 'workspace';
  render();
  try {
    const snap = await refreshSnapshot();
    if (version !== routeVersion) return;
    if (!snap) throw new Error('无法读取这个小组');
    render();
    void refreshDeadlineReminder();
    await Promise.all([refreshSubmissions().catch(() => {}), loadRepo().catch(() => {})]);
    if (version !== routeVersion) return;
    if (store.view !== 'chat') render();
  } catch (err) {
    if (version !== routeVersion) return;
    toast(errText(err), 'bad');
    location.hash = '#/groups';
  }
}

async function loadRepo() {
  const gid = store.groupId, version = store.workspaceVersion, user = store.user;
  try {
    const r = await api.repo(gid);
    if (store.groupId !== gid || store.workspaceVersion !== version || store.user !== user) return;
    store.repoInfo = r.repo;
    if (r.repo && !store.repo) store.repo = `${r.repo.owner}/${r.repo.repo}`;
  } catch { /* repo validation is optional */ }
}

/* ── workspace poll ────────────────────────────────────────── */

const POLL_MS = 5000;
let pollTimer = null;
let pollFlight = null;
const TEXT_SKIP = new Set(['hidden', 'button', 'submit', 'reset', 'checkbox', 'radio', 'file', 'image']);

function stopPolling() {
  if (!pollTimer) return;
  clearTimeout(pollTimer);
  pollTimer = null;
}

function syncPolling() {
  const on = !document.hidden && store.route === 'workspace' && !!store.groupId;
  if (!on) {
    stopPolling();
    return;
  }
  if (!pollTimer) {
    pollTimer = setTimeout(() => {
      pollTimer = null;
      void pollOnce().finally(() => { syncPolling(); });
    }, POLL_MS);
  }
}

function onVisibility() {
  if (document.hidden) {
    stopPolling();
    return;
  }
  syncPolling();
  if (store.route === 'workspace' && store.groupId) {
    void pollOnce({ fresh: true });
    void refreshDeadlineReminder();
  }
}

function pollOnce({ fresh = false } = {}) {
  if (document.hidden || store.route !== 'workspace' || !store.groupId) {
    stopPolling();
    return Promise.resolve();
  }
  if (pollFlight && !fresh) return pollFlight;
  const run = refreshSnapshot({
    onlyIfChanged: true,
    beforeApply() {
      const focus = captureFocus();
      const chat = captureChat();
      const scrollX = window.scrollX;
      const scrollY = window.scrollY;
      return () => {
        restoreFocus(focus);
        restoreChat(chat);
        if (typeof window.scrollTo === 'function' && (window.scrollX !== scrollX || window.scrollY !== scrollY)) {
          window.scrollTo(scrollX, scrollY);
        }
      };
    }
  }).catch(err => {
    if (err instanceof ApiError && err.status === 401) location.reload();
    else console.warn(err);
  }).finally(() => {
    if (pollFlight === run) pollFlight = null;
  });
  pollFlight = run;
  return run;
}

function isTextField(el) {
  if (!el) return false;
  if (typeof app.contains === 'function' && !app.contains(el)) return false;
  if (el.tagName === 'TEXTAREA') return true;
  if (el.tagName !== 'INPUT') return false;
  const type = (el.getAttribute?.('type') || 'text').toLowerCase();
  return !TEXT_SKIP.has(type);
}

function fieldSelector(el) {
  if (el.id) return `#${CSS.escape(el.id)}`;
  const name = el.getAttribute('name');
  const dataF = el.getAttribute('data-f');
  const form = el.closest('form');
  let scope = '';
  if (form?.dataset.form) scope = `form[data-form="${CSS.escape(form.dataset.form)}"] `;
  else if (form?.dataset.authForm) scope = `form[data-auth-form="${CSS.escape(form.dataset.authForm)}"] `;
  else if (form?.dataset.pickForm) scope = `form[data-pick-form="${CSS.escape(form.dataset.pickForm)}"] `;
  if (name) return `${scope}${el.tagName.toLowerCase()}[name="${CSS.escape(name)}"]`;
  if (dataF) return `${scope}[data-f="${CSS.escape(dataF)}"]`;
  return null;
}

function captureFocus() {
  const el = document.activeElement;
  if (!isTextField(el)) return null;
  const selector = fieldSelector(el);
  if (!selector) return null;
  return {
    selector,
    value: el.value,
    start: typeof el.selectionStart === 'number' ? el.selectionStart : null,
    end: typeof el.selectionEnd === 'number' ? el.selectionEnd : null
  };
}

function restoreFocus(saved) {
  if (!saved) return;
  const el = typeof app.querySelector === 'function' ? app.querySelector(saved.selector) : null;
  if (!isTextField(el)) return;
  if (document.activeElement === el) return;
  el.value = saved.value;
  el.focus({ preventScroll: true });
  if (saved.start != null && typeof el.setSelectionRange === 'function') {
    try { el.setSelectionRange(saved.start, saved.end ?? saved.start); } catch { /* datetime-local 等不支持选区 */ }
  }
}

function captureChat() {
  const log = document.getElementById('chat-log');
  if (!log) return null;
  const gap = log.scrollHeight - log.scrollTop - log.clientHeight;
  return { atBottom: gap <= 8, scrollTop: log.scrollTop };
}

function restoreChat(saved) {
  if (!saved) return;
  const apply = () => {
    const log = document.getElementById('chat-log');
    if (!log) return;
    log.scrollTop = saved.atBottom ? log.scrollHeight : saved.scrollTop;
  };
  apply();
  if (saved.atBottom) requestAnimationFrame(apply);
}

/* ── render ────────────────────────────────────────────────── */

function hasLiveChatCompose(snap) {
  if (store.route !== 'workspace' || store.view !== 'chat' || !snap || !store.user) return false;
  const root = document.getElementById('view-root');
  if (!root) return false;
  const ta = root.querySelector?.('form.chat-compose textarea[name="text"]')
    || document.querySelector?.('.chat-compose textarea');
  if (!ta) return false;
  return ta.dataset?.chatUser === String(store.user.id)
    && ta.dataset?.chatGroup === String(snap.group.id);
}

function roleBadgeHtml(isLeader) {
  return isLeader
    ? '<span class="role-badge leader">★ 组长</span>'
    : '<span class="role-badge member">○ 组员</span>';
}

function railStatusText(project) {
  if (project.status === 'published') return `已发布 ${esc(project.promptVersion || '')}`;
  if (project.status === 'confirmed') return '待发布';
  return '草拟中';
}

function topStatusPillHtml(project, stats) {
  if (project.status === 'published') {
    return '<span class="status-pill ok"><span class="sym">✓</span><span>已发布</span></span>';
  }
  const signed = stats.approvals.signed.length;
  const required = stats.approvals.required;
  if (project.status === 'confirmed') {
    return `<span class="status-pill ok"><span class="sym">✓</span><span>待发布 · ${signed}/${required}</span></span>`;
  }
  return `<span class="status-pill warn"><span class="sym">◷</span><span>确认 ${signed}/${required}</span></span>`;
}

function updateChatWorkspaceInPlace(snap) {
  const { group, project, me, stats, reminder } = snap;
  const level = reminder?.level || '';
  const navCounts = { board: snap.tasks.length, team: snap.members.length, submissions: stats.submissions };
  for (const [view, count] of Object.entries(navCounts)) {
    const badge = app.querySelector?.(`[data-nav="${view}"] .count`);
    if (badge) badge.textContent = String(count);
  }
  const railGroup = app.querySelector?.('.rail-group-name');
  if (railGroup) railGroup.textContent = group.name;
  const railMeta = app.querySelector?.('.rail-meta');
  if (railMeta) {
    railMeta.innerHTML = `${railStatusText(project)}<br />${esc(store.groups.find(g => g.id === group.id)?.role || me.role || '')}`;
  }
  const topTitle = app.querySelector?.('.topbar .t-title');
  if (topTitle) {
    topTitle.innerHTML = `<b>${esc(project.name || group.name)}</b>${roleBadgeHtml(me.isLeader)}<span class="t-sub">${snap.members.length} 人 · ${snap.tasks.length} 份任务</span>`;
  }
  const topActions = app.querySelector?.('.topbar .top-actions');
  if (topActions) {
    topActions.innerHTML = `
      ${reminder?.label ? `<span class="deadline ${esc(level)}" title="截止时间">${icon('clock', 13)}<span>截止</span><b>${esc(reminder.label)}</b></span>` : ''}
      ${topStatusPillHtml(project, stats)}`;
  }
  applyDeadlineNotice();
  const asideKv = document.getElementById('chat-aside-kv');
  if (asideKv) asideKv.innerHTML = chatAsideStatsHtml(snap);
  updateHistoryControls();
  updateChatLog({ scrollToBottom: false });
  updateSyncStatus();
}

function render() {
  if (hasLiveChatCompose(store.snap)) {
    syncChatLifecycle();
    updateChatWorkspaceInPlace(store.snap);
    syncPolling();
    return;
  }
  saveChatDraft();
  syncChatLifecycle();
  if (store.route === 'auth') return renderAuth();
  if (store.route === 'groups') return renderGroups();
  if (!store.snap) {
    app.innerHTML = '<div class="loading">读取小组…</div>';
    syncPolling();
    return;
  }
  renderWorkspace();
  afterRender();
  syncPolling();
}


/* auth screen */
function renderAuth() {
  const signup = store.authTab !== 'login';
  app.innerHTML = `
    <div class="auth">
      <aside class="auth-side">
        <div class="auth-brandline">
          <span class="auth-brandword">TEAMWORK</span>
          <span class="auth-brandrule"></span>
          <span class="auth-brandcode">LANEKEEPER / 01</span>
        </div>
        <div class="auth-art" aria-hidden="true">
          <svg class="auth-scene" viewBox="0 0 760 900" preserveAspectRatio="xMidYMid slice" focusable="false">
            <g class="auth-orbit auth-orbit-back">
              <path d="M-80 684C116 474 260 452 392 552s244 90 470-112" />
              <path d="M-92 728C112 526 253 507 388 602s254 89 478-116" />
            </g>
            <g class="auth-orbit auth-orbit-main">
              <path d="M-58 654C82 514 226 426 372 478c132 47 206 204 446 22" />
              <path d="M-42 698C102 558 240 472 380 522c139 50 210 202 456 12" />
            </g>
            <g class="auth-signal">
              <path d="M64 84h130l24 24h116" /><path d="M492 116h104l26-26h74" />
              <path d="M38 264h80l27-27h72" /><path d="M558 332h96l28 28h78" />
            </g>
            <g class="auth-points"><circle cx="194" cy="84" r="4"/><circle cx="492" cy="116" r="4"/><circle cx="558" cy="332" r="4"/><circle cx="380" cy="522" r="5"/></g>
            <path class="auth-vertical" d="M380 0v428" />
          </svg>
        </div>
        <div class="auth-copy">
          <p class="auth-kicker">A CLEARER WAY TO WORK TOGETHER</p>
          <h1>把分工理清，<br />让协作往前走。</h1>
          <p class="auth-description">拆任务、对进度、收提交，<br />让每个人都知道下一步。</p>
        </div>
        <div class="auth-meta" aria-hidden="true">
          <span class="auth-meta-dot"></span>
          <span>ONE TEAM · ONE FLOW</span>
        </div>
        <svg class="auth-side-mark" aria-hidden="true"><use href="#i-lk-mark"/></svg>
      </aside>
      <main class="auth-main">
        <div class="auth-card">
          <h2>${signup ? '注册' : '登录'}</h2>
          <p class="sub">${signup ? '组员注册后用邀请码加入；新建小组的人自动成为组长。' : '用邮箱登录。第一次使用先注册。'}</p>
          <div class="tabs" role="tablist">
            <button type="button" data-auth-tab="login" class="${!signup ? 'on' : ''}">登录</button>
            <button type="button" data-auth-tab="register" class="${signup ? 'on' : ''}">注册</button>
          </div>
          <form class="auth-form ${!signup ? 'on' : ''}" data-auth-form="login">
            <div class="field"><label>邮箱</label><input class="input" name="email" type="email" autocomplete="username" required /></div>
            <div class="field"><label>密码</label><input class="input" name="password" type="password" autocomplete="current-password" required minlength="8" /></div>
            <div class="error-text" hidden></div>
            <button class="btn action auth-submit" type="submit">登录</button>
          </form>
          <form class="auth-form ${signup ? 'on' : ''}" data-auth-form="register">
            <div class="field"><label>名字</label><input class="input" name="name" required maxlength="24" autocomplete="name" /></div>
            <div class="field"><label>邮箱</label><input class="input" name="email" type="email" autocomplete="username" required /></div>
            <div class="field"><label>分工 <span class="hint">选填</span></label><input class="input" name="role" maxlength="24" placeholder="例：前端 / UI" /></div>
            <div class="field"><label>密码 <span class="hint">至少 8 位</span></label><input class="input" name="password" type="password" autocomplete="new-password" required minlength="8" /></div>
            <div class="error-text" hidden></div>
            <button class="btn action auth-submit" type="submit">注册</button>
          </form>
          <p class="auth-legal">继续即表示你同意只在这个小组内使用彼此的数据。密码只保存哈希，不保存明文。</p>
        </div>
      </main>
    </div>`;

  app.querySelectorAll('[data-auth-tab]').forEach(b => b.addEventListener('click', () => {
    store.authTab = b.dataset.authTab;
    renderAuth();
  }));
  app.querySelectorAll('[data-auth-form]').forEach(form => form.addEventListener('submit', async e => {
    e.preventDefault();
    const kind = form.dataset.authForm;
    const fd = new FormData(form);
    const errBox = form.querySelector('.error-text');
    errBox.hidden = true;
    const btn = form.querySelector('button[type="submit"]');
    btn.disabled = true;
    try {
      const res = kind === 'login'
        ? await api.login({ email: fd.get('email'), password: fd.get('password') })
        : await api.register({ name: fd.get('name'), email: fd.get('email'), role: fd.get('role'), password: fd.get('password') });
      store.user = res.user;
      const me = await api.me();
      store.groups = me.groups || [];
      await route();
    } catch (err) {
      errBox.textContent = errText(err);
      errBox.hidden = false;
    } finally {
      btn.disabled = false;
    }
  }));
  syncPolling();
}

/* group picker */
function renderGroups() {
  const groups = store.groups;
  const groupStatePill = g => g.status === 'published'
    ? '<span class="status-pill ok"><span class="sym">✓</span><span>已发布</span></span>'
    : g.status === 'confirmed'
      ? '<span class="status-pill warn"><span class="sym">◷</span><span>待发布</span></span>'
      : '<span class="status-pill draft"><span class="sym">◌</span><span>草拟中</span></span>';
  app.innerHTML = `
    <div class="picker-shell">
      <header class="picker-top">
        <div class="brand">
          <span class="mark">${icon('lanes', 14)}</span>
          <span class="names"><b>TeamWork LaneKeeper</b></span>
        </div>
        <div class="picker-user">
          <b>${esc(store.user.name)}</b>
          <span>${esc(store.user.email)}</span>
          <button class="btn ghost sm" type="button" data-logout>${icon('logout', 12)}退出</button>
        </div>
      </header>
      <div class="picker">
        <h1>选择小组</h1>
        <p class="sub">你已经在这些小组里。也可以新建一个，或凭邀请码加入别的小组。</p>
        ${groups.length ? `<div class="group-list">
          ${groups.map(g => `
            <button class="group-item" type="button" data-group="${esc(g.id)}">
              <span class="avatar ${g.leader ? 'leader' : ''}" aria-hidden="true">${esc(g.name.slice(0, 1))}</span>
              <span class="gi-main">
                <b>${esc(g.name)}</b>
                ${roleBadgeHtml(g.leader)}
                ${g.role ? `<span class="gi-role">${esc(g.role)}</span>` : ''}
              </span>
              <span class="gi-right">
                ${groupStatePill(g)}
                <span class="gi-enter">进入 ${icon('arrow', 14)}</span>
              </span>
            </button>`).join('')}
        </div>` : '<div class="lk-block empty" style="margin-bottom:24px">还没有小组，可以在下方新建或加入。</div>'}

        <div class="picker-card">
          <div class="tabs">
            <button type="button" class="${store.pickTab !== 'join' ? 'on' : ''}" data-pick-tab="create">新建小组</button>
            <button type="button" class="${store.pickTab === 'join' ? 'on' : ''}" data-pick-tab="join">加入小组</button>
          </div>
          <div class="picker-card-body">
            <form class="${store.pickTab === 'join' ? 'auth-form' : 'auth-form on'}" data-pick-form="create">
              <div class="field"><label>小组名称</label><input class="input" name="name" required maxlength="40" placeholder="例：第 5 组 · 作业管家" /></div>
              <div class="field"><label>作业要求 <span class="hint">粘贴原始要求，至少 20 字</span></label><textarea class="textarea" name="brief" rows="5" required placeholder="把老师给的作业要求整段粘贴进来…"></textarea></div>
              <div class="row">
                <div class="field grow"><label>截止时间</label><input class="input" type="datetime-local" name="deadline" /></div>
                <div class="field" style="width:120px"><label>计划人数</label><input class="input mono" type="number" min="1" max="12" name="planSize" value="5" /></div>
              </div>
              <div class="field"><label>公开仓库 <span class="hint">选填，之后也能填</span></label><input class="input mono" name="repo" placeholder="owner/repo" /></div>
              <div class="error-text" hidden></div>
              <button class="btn action wide" type="submit">创建小组</button>
            </form>
            <form class="${store.pickTab === 'join' ? 'auth-form on' : 'auth-form'}" data-pick-form="join">
              <div class="field"><label>邀请码</label><input class="input mono" name="code" required maxlength="6" placeholder="6 位邀请码" style="letter-spacing:.2em;text-transform:uppercase" /></div>
              <div class="error-text" hidden></div>
              <button class="btn action wide" type="submit">加入小组</button>
            </form>
          </div>
        </div>
      </div>
    </div>`;

  app.querySelectorAll('[data-group]').forEach(b => b.addEventListener('click', () => {
    location.hash = `#/g/${b.dataset.group}/board`;
  }));
  app.querySelectorAll('[data-pick-tab]').forEach(b => b.addEventListener('click', () => {
    store.pickTab = b.dataset.pickTab;
    renderGroups();
  }));
  const logout = app.querySelector('[data-logout]');
  if (logout) logout.addEventListener('click', async () => {
    await api.logout().catch(() => {});
    clearSession();
  });
  app.querySelectorAll('[data-pick-form]').forEach(form => form.addEventListener('submit', async e => {
    e.preventDefault();
    const kind = form.dataset.pickForm;
    const fd = new FormData(form);
    const errBox = form.querySelector('.error-text');
    errBox.hidden = true;
    try {
      let groupId;
      if (kind === 'create') {
        const payload = {
          name: String(fd.get('name') || '').trim(),
          brief: String(fd.get('brief') || '').trim(),
          deadline: fd.get('deadline') ? new Date(String(fd.get('deadline'))).toISOString() : null,
          planSize: Number(fd.get('planSize')) || 5,
          repo: String(fd.get('repo') || '').trim()
        };
        const res = await api.createGroup(payload);
        groupId = res.group.id;
      } else {
        const res = await api.joinGroup({ code: String(fd.get('code') || '').trim() });
        groupId = res.group.id;
      }
      const me = await api.me();
      store.user = me.user;
      store.groups = me.groups || [];
      location.hash = `#/g/${groupId}/board`;
      if (store.groupId === groupId) await route();
    } catch (err) {
      errBox.textContent = errText(err);
      errBox.hidden = false;
    }
  }));
  syncPolling();
}

/* ── 截止提醒 ──────────────────────────────────────────────── */
/* 进入小组工作区，以及标签页从隐藏变为可见时各查一次。不挂在聊天轮询上。
   关闭请求成功才从界面拿掉；失败则留着并提示。 */

function projectDeadline() {
  return store.snap?.project?.deadline || '';
}

function deadlineNoticeHtml() {
  const notice = deadlineNotice;
  if (!notice || notice.gid !== store.groupId || !projectDeadline()) return '';
  return `
    <div class="note deadline-note" data-deadline-reminder>
      <div class="n-head">
        ${icon('clock', 12)}
        <span class="chip">截止提醒</span>
        <span class="grow"></span>
        <button class="btn ghost sm" type="button" data-ack-reminder="${esc(notice.key)}" ${notice.acking ? 'disabled' : ''}>${notice.acking ? '正在关闭…' : '关闭'}</button>
      </div>
      <p>${esc(notice.text)}</p>
    </div>`;
}

function applyDeadlineNotice() {
  if (store.route !== 'workspace' || !store.snap) return;
  const main = app.querySelector('.main');
  if (!main) return;
  const existing = [...main.children].find(el => el.hasAttribute('data-deadline-reminder'));
  const html = deadlineNoticeHtml();
  if (!html) {
    existing?.remove();
    return;
  }
  const tpl = document.createElement('template');
  tpl.innerHTML = html.trim();
  const node = tpl.content.firstElementChild;
  if (!node) return;
  if (existing) existing.replaceWith(node);
  else {
    const topbar = [...main.children].find(el => el.classList.contains('topbar'));
    if (topbar) topbar.insertAdjacentElement('afterend', node);
    else main.prepend(node);
  }
}

function sameDeadlineNotice(a, b) {
  if (!a && !b) return true;
  if (!a || !b) return false;
  return a.gid === b.gid && a.key === b.key && a.text === b.text && !!a.acking === !!b.acking;
}

async function refreshDeadlineReminder() {
  const gid = store.groupId;
  const version = store.workspaceVersion;
  const user = store.user;
  if (!user || store.route !== 'workspace' || !gid || !store.snap) return;
  if (!projectDeadline()) {
    if (deadlineNotice) {
      deadlineNotice = null;
      applyDeadlineNotice();
    }
    return;
  }
  const ticket = ++deadlineReminderTicket;
  try {
    const data = await api.reminders(gid);
    if (ticket !== deadlineReminderTicket) return;
    if (store.user !== user || store.groupId !== gid || store.workspaceVersion !== version) return;
    if (store.route !== 'workspace' || store.snap?.group?.id !== gid || !projectDeadline()) {
      deadlineNotice = null;
      applyDeadlineNotice();
      return;
    }
    const pending = Array.isArray(data?.pending) ? data.pending : [];
    const item = pending.find(entry => entry && entry.key);
    const next = item ? {
      gid,
      key: String(item.key),
      text: item.text == null ? '' : String(item.text),
      acking: !!(deadlineNotice?.gid === gid && deadlineNotice.key === String(item.key) && deadlineNotice.acking)
    } : null;
    if (sameDeadlineNotice(deadlineNotice, next)) return;
    deadlineNotice = next;
    applyDeadlineNotice();
  } catch (err) {
    if (ticket !== deadlineReminderTicket) return;
    console.warn(err);
  }
}

async function ackDeadlineReminder(key) {
  const gid = store.groupId;
  const notice = deadlineNotice;
  if (!gid || !notice || notice.gid !== gid || notice.key !== key || notice.acking) return;
  notice.acking = true;
  const button = app.querySelector('[data-ack-reminder]');
  if (button) {
    button.disabled = true;
    button.textContent = '正在关闭…';
  }
  try {
    await api.ackReminder(gid, key);
    if (deadlineNotice?.gid === gid && deadlineNotice.key === key) {
      deadlineNotice = null;
      applyDeadlineNotice();
    }
  } catch (err) {
    if (deadlineNotice?.gid === gid && deadlineNotice.key === key) {
      deadlineNotice.acking = false;
      const again = app.querySelector('[data-ack-reminder]');
      if (again) {
        again.disabled = false;
        again.textContent = '关闭';
      }
    }
    toast(`关闭失败，这条提醒还在。${errText(err)}`, 'bad');
  }
}

/* workspace shell */
function renderWorkspace() {
  const snap = store.snap;
  const { group, project, me, stats, reminder } = snap;
  const views = [
    ['board', '分工板', 'board', snap.tasks.length],
    ['team', '小组', 'team', snap.members.length],
    ['submissions', '提交', 'commit', stats.submissions],
    ['chat', '对话', 'chat', null]
  ];
  const level = reminder?.level || '';
  app.innerHTML = `
    <div class="app-shell">
      <aside class="rail">
        <div class="rail-head">
          <div class="brand">
            <span class="mark">${icon('lanes', 14)}</span>
            <span class="names"><b>LaneKeeper</b></span>
          </div>
          <div class="rail-group-name">${esc(group.name)}</div>
        </div>
        <nav class="rail-nav" aria-label="主导航">
          <div class="label">工作台</div>
          ${views.map(([view, label, ic, count]) => `
            <a href="#/g/${esc(group.id)}/${view}" data-nav="${view}" ${store.view === view ? 'aria-current="page"' : ''}>
              ${icon(ic, 15)}${label}${count != null ? `<span class="count">${count}</span>` : ''}
            </a>`).join('')}
        </nav>
        <div class="rail-foot">
          <div class="rail-meta">${railStatusText(project)}<br />${esc(store.groups.find(g => g.id === group.id)?.role || me.role || '')}</div>
          <div class="rail-user">
            <span class="avatar ${me.isLeader ? 'leader' : ''}" aria-hidden="true">${esc(me.name.slice(0, 1))}</span>
            <span class="who"><b>${esc(me.name)}${me.isLeader ? ' · 组长' : ''}</b><span>${esc(store.user?.email || '')}</span></span>
          </div>
          <div class="rail-actions">
            <button class="btn ghost sm grow" type="button" data-shell="switch">${icon('board', 12)}切换小组</button>
            <button class="btn ghost sm" type="button" data-shell="logout" title="退出登录">${icon('logout', 12)}退出</button>
          </div>
        </div>
      </aside>

      <div class="main">
        <header class="topbar">
          <div class="t-title">
            <b>${esc(project.name || group.name)}</b>
            ${roleBadgeHtml(me.isLeader)}
            <span class="t-sub">${snap.members.length} 人 · ${snap.tasks.length} 份任务</span>
          </div>
          <div class="top-actions">
            ${reminder?.label ? `<span class="deadline ${esc(level)}" title="截止时间">${icon('clock', 13)}<span>截止</span><b>${esc(reminder.label)}</b></span>` : ''}
            ${topStatusPillHtml(project, stats)}
          </div>
        </header>
        ${deadlineNoticeHtml()}
        <div class="content" id="view-root"></div>
      </div>
    </div>`;

  const root = document.getElementById('view-root');
  const viewHtml = store.view === 'team' ? teamView(snap)
    : store.view === 'submissions' ? submissionsView(snap)
    : store.view === 'chat' ? chatView(snap)
    : boardView(snap);
  root.innerHTML = viewHtml;

  if (!root.dataset.bound) {
    root.dataset.bound = '1';
    bindWorkspace(root);
  }
  root.querySelectorAll('[data-nav]').forEach(a => a.addEventListener('click', () => {
    store.expanded = new Set();
    loadView(a.dataset.nav);
  }));
  app.querySelectorAll('[data-shell="switch"]').forEach(b => b.addEventListener('click', () => {
    userAskedGroups = true;
    if (location.hash === '#/groups') route();
    else location.hash = '#/groups';
  }));
  app.querySelectorAll('[data-shell="logout"]').forEach(b => b.addEventListener('click', async () => {
    await api.logout().catch(() => {});
    clearSession();
  }));
}

function afterRender() {
  restoreChatCompose();
  updateSyncStatus();
  if (store.view === 'chat') {
    const log = document.getElementById('chat-log');
    if (log) log.scrollTop = log.scrollHeight;
  }
  const repoStatus = document.getElementById('repo-status');
  if (repoStatus && store.repoInfo) {
    const info = store.repoInfo;
    repoStatus.textContent = `已连接 ${info.owner}/${info.repo} · 默认分支 ${info.defaultBranch}${info.private ? ' · 私有仓库不可用' : ''}`;
  }
}

boot();
