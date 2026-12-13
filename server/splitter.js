/**
 * Split a brief into one task per person.
 *
 * Deterministic and inspectable: the brief is scanned for work areas, every
 * task gets an owner, a file boundary and a written acceptance list, and the
 * split is stable for the same brief + member set. This is what makes the later
 * merge possible without people stepping on each other.
 */

const AREAS = [
  {
    key: 'shell', label: '界面与交互',
    match: /界面|页面|前端|样式|UI|交互|布局|响应式|手机|组件|表单|看板|视觉|首页/i,
    title: '界面与交互',
    goal: '把主要页面、状态与交互做出来，数据从接口读，不在页面里写死。',
    files: ['public/index.html', 'public/js/views.js', 'public/css/app.css'],
    acceptance: ['主要页面在桌面和手机都能用', '加载、空、错误三种状态都有', '交互完成后状态立刻更新']
  },
  {
    key: 'api', label: '接口与存储',
    match: /接口|后端|服务端|存储|数据库|登录|注册|账号|权限|会话|API|数据|部署/i,
    title: '接口与存储',
    goal: '提供页面需要的读写接口，保存数据，做权限校验。',
    files: ['server/index.js', 'server/db.js'],
    acceptance: ['未登录的请求被拒绝', '写入后重启不丢数据', '错误统一返回状态码和说明']
  },
  {
    key: 'agent', label: '内置管家',
    match: /管家|agent|AI|对话|聊天|提示词|智能|模型|回复/i,
    title: '内置管家',
    goal: '让管家能回答分工、提交、截止的问题，只依据真实数据。',
    files: ['server/agent.js', 'server/prompts.js'],
    acceptance: ['只引用真实存在的数据', '回答里说明依据', '没有模型密钥时也能用规则回答']
  },
  {
    key: 'github', label: '提交与提醒',
    match: /提交|仓库|GitHub|检查|文件|PR|分支|截止|提醒|deadline|作业/i,
    title: '提交检查与提醒',
    goal: '读公开仓库的提交，按任务要求核对缺口，临近截止时提醒。',
    files: ['server/github.js', 'server/reminders.js'],
    acceptance: ['不要求成员提供访问令牌', '只报缺口，不改写内容', '同一次提交只提醒一次']
  },
  {
    key: 'docs', label: '合并与文档',
    match: /合并|文档|README|说明|部署|测试|验收|交付|报告|演示/i,
    title: '合并与文档',
    goal: '收齐各部分，按接口清单合并，跑通构建，写清怎么用。',
    files: ['README.md', 'docs/MERGE.md'],
    acceptance: ['每部分的交接说明齐全', '主分支能直接跑起来', 'README 写清启动方式与分工']
  }
];

function detectAreas(brief) {
  const text = String(brief || '');
  const scored = AREAS.map(area => ({
    area,
    hits: (text.match(new RegExp(area.match.source, 'gi')) || []).length
  }));
  const used = scored.filter(x => x.hits > 0);
  if (used.length >= 3) return used.sort((a, b) => b.hits - a.hits).map(x => x.area);
  return AREAS.slice();
}

function collectRequirements(brief) {
  return String(brief || '')
    .split(/\r?\n/)
    .map(line => line.replace(/^[\s\-*•·>]+/, '').replace(/^\d+[.、)]\s*/, '').trim())
    .filter(line => line.length >= 6 && line.length <= 160)
    .filter(line => !/^(一|二|三|四|五|六|七|八|九|十)、/.test(line))
    .filter(line => !/^(交付|说明|备注|截止|deadline)[:：]?$/i.test(line));
}

function requirementsFor(area, requirements) {
  return requirements.filter(r => area.match.test(r)).slice(0, 3);
}

export function splitBrief({ brief, members, projectName = '小组作业', slots }) {
  if (!Array.isArray(members) || members.length === 0) throw new Error('members required');
  const areas = detectAreas(brief);
  const requirements = collectRequirements(brief);
  const count = Math.max(1, Math.min(12, Number(slots) || members.length));

  const ordered = members.slice().sort((a, b) => (a.leader ? -1 : b.leader ? 1 : 0));
  // Put the interface work on the leader's first task: it is the piece every
  // other member's work plugs into, so it belongs with whoever runs the group.
  const shellIndex = areas.findIndex(a => a.key === 'shell');
  const orderedAreas = shellIndex > 0 ? [areas[shellIndex], ...areas.filter((_, i) => i !== shellIndex)] : areas;

  const tasks = [];
  for (let i = 0; i < count; i++) {
    const area = orderedAreas[i % orderedAreas.length];
    const round = Math.floor(i / orderedAreas.length);
    const member = ordered[i % ordered.length];
    const extra = requirementsFor(area, requirements);
    const title = round === 0 ? area.title : `${area.title} · 补充 ${round}`;
    const goalParts = [area.goal];
    if (extra.length) goalParts.push('要求里点名：' + extra.join('；'));
    tasks.push({
      title,
      area: area.key,
      goal: goalParts.join(' '),
      ownerId: member.id,
      files: area.files.slice(),
      acceptance: area.acceptance.slice(),
      dependencyIds: [],
      order: i,
      criteria: extra
    });
  }

  const shell = tasks.find(t => t.area === 'shell');
  const api = tasks.find(t => t.area === 'api');
  const docs = tasks.find(t => t.area === 'docs');
  if (shell && api) shell.dependencyIds.push(api.ownerId);
  if (docs) for (const t of tasks) if (t !== docs) docs.dependencyIds.push(t.ownerId);

  return {
    projectName,
    tasks,
    meta: {
      areas: [...new Set(tasks.map(t => t.area))],
      requirementCount: requirements.length,
      strategy: '按能力域拆分：界面 / 接口 / 管家 / 提交检查 / 合并文档'
    }
  };
}

export const AREA_LABELS = Object.fromEntries(AREAS.map(a => [a.key, a.label]));
