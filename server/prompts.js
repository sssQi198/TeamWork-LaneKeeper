/**
 * The per-member task prompt. This is the product's contract: it tells a
 * member's AI agent exactly what to build, what not to touch, how to report
 * back, and how the piece will be merged. Keep it plain text so it can be
 * pasted into any agent.
 */

export const CONTRACT_VERSION = '1.0';

export function taskPrompt({ task, project, group, owner, members }) {
  const teammateList = members
    .filter(m => m.id !== owner.id)
    .map(m => `${m.name}（${m.role || '组员'}）`)
    .join('、') || '无';

  const deps = (task.dependencyIds || [])
    .map(id => members.find(m => m.id === id)?.name)
    .filter(Boolean);

  return `# 任务：${task.title}
项目：${project.name}
组：${group.name}
负责人：${owner.name}（${owner.role || '组员'}）
其他成员：${teammateList}

## 目标
${task.goal || '按项目要求完成这一部分，并在群内说明如何合并。'}

## 边界
只改这些文件或目录：
${(task.files || []).map(f => `- ${f}`).join('\n') || '- （负责人自行补充）'}

不要改其他成员负责的部分。需要改别人的文件时，先在群里说，由对方自己改。
不要引入新依赖；确需引入先说明理由并等确认。${deps.length ? `\n依赖：先等 ${deps.join('、')} 的部分稳定，再对接。` : ''}

## 接口
- 对外提供或对接的接口以项目现有实现为准，字段名、函数名、路由名不要自行改名。
- 需要新字段时，先在群里说明，再同时改调用方与实现方。

## 验收
${(task.acceptance || []).map(a => `- [ ] ${a}`).join('\n') || '- [ ] 按项目要求完成'}

## 提交与收尾
完成后在群里贴回这段：
任务：${task.title}
负责人：${owner.name}
改动：<列出实际改动的文件>
接口：<新增或改动的接口名>
自检：<逐条对照上面的验收>
未完成：<没有就写“无”>

## 合并约定
1. 每一份只改自己的边界，合并时才不会互相覆盖。
2. 接口先对齐再写实现；改接口要同时通知使用方。
3. 提交前自检：文件齐全、类型正确、导出名一致、能跑起来。
4. 截止前把分支推到组长的公开仓库，并在群里说明。

<!-- lanekeeper prompt v${CONTRACT_VERSION} -->
`;
}

export function mergeProtocol({ project, tasks, members }) {
  const rows = tasks.map(t => {
    const owner = members.find(m => m.id === t.ownerId);
    return `${String(t.order + 1).padStart(2, '0')}. ${t.title} — ${owner ? owner.name : '未分配'} — ${(t.files || []).join('、') || '待定'}`;
  });
  return `# 合并说明 · ${project.name}

## 各部分
${rows.join('\n')}

## 合并顺序
1. 先合接口与存储（其他部分依赖它）。
2. 再合界面与交互。
3. 管家、提交检查并行合入。
4. 最后合文档，跑一遍完整流程。

## 检查
- 每个人的交接说明都回来了吗？
- 接口名、字段名在调用方与实现方一致吗？
- 主分支能直接启动并走完注册 → 分工 → 确认 → 发布 → 提交检查吗？

## 生成时间
${new Date().toISOString()}
`;
}
