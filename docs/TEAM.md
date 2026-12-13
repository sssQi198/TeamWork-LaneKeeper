# 给组员的交接

这一版是能直接运行的成品。下面说明每个人接手哪一块、怎么改、怎么合并。

---

## 1. 先跑起来

```bash
node server/index.js
```

Windows 双击 `start.cmd`。第一次打开 → 注册 → 新建小组。**第一个注册并登录小组的人是组长。**

数据在 `data/`，删掉这个目录就是清空重来（注意先备份）。

---

## 2. 每个人改哪里

| 负责的部分 | 从这里入手 | 边界 |
| --- | --- | --- |
| 分工拆分 | `server/splitter.js` 的 `splitBrief()` | 返回结构不变：`{ title, goal, area, ownerId, files, acceptance, order }` |
| 成员提示词 | `server/prompts.js` 的 `taskPrompt()` / `mergeProtocol()` | 纯文本，保持标题与「收尾」段落，便于粘贴 |
| 内置管家 | `server/agent.js` 的 `agentReply()` | 必须只读真实数据；没有模型密钥时要能回落到规则 |
| 提交检查 | `server/github.js` 的 `checkTask()` | 返回 `{ checks: [{ id, status, title, detail }], status }` |
| 确认 / 发布 | `server/routes/approvals.js` | 发布前必须复核「全员确认」，不能只靠前端按钮 |
| 界面 | `public/js/views.js` + `public/css/app.css` | 所有接口都走 `public/js/api.js`，不要在视图里直接 fetch |
| 账号与权限 | `server/auth.js` + `server/routes/auth.js` | 只暴露必要字段；密码只存 scrypt 哈希 |
| 数据层 | `server/db.js` | 换成 SQLite/Postgres 时保持这些方法签名即可 |

---

## 3. 三条硬约定（合并前必须一致）

1. **任务边界**：每份任务只能改 `files` 里列出的文件或目录。跨边界先在群里说，由文件主自己改。
2. **接口形状**：`server/model.js` 的视图结构（`snapshot`、`task`、`submission`）是前后端共用的契约。要加字段可以，不能改名或删字段（前端会读不到）。
3. **发布是原子动作**：发布后任务锁定、提示词版本固定。要改分工，只能由组长在「小组」页重新拆一轮。

---

## 4. 合并顺序

1. 接口与存储（`server/*`）——其他人依赖它。
2. 界面（`public/*`）——只接 API，不自己造数据。
3. 管家与提交检查（`server/agent.js`、`server/github.js`）——并行。
4. 文档（`README.md`、`docs/*`）——最后统一。

合并后跑一遍：

```bash
node scripts/test.mjs http://127.0.0.1:8787
```

31 项都过，说明主流程没被改坏。

---

## 5. 提交与交接模板

每个人收尾时在群里贴：

```
任务：<哪一份>
负责人：<名字>
改动：<实际改的文件>
接口：<新增或改动的接口/字段>
自检：<逐条对照任务验收>
未完成：<没有就写“无”>
```

组长按 `docs/MERGE.md`（发布后会自动生成）核对合并。

---

## 6. 常见问题

- **端口被占用**：改 `.env` 里的 `PORT`，或关掉占用 8787 的程序。
- **登录后刷新变回登录页**：确认 `.env` 里的 `SESSION_SECRET` 没有被清空或换掉；`data/secret.key` 丢了会让旧会话失效。
- **GitHub 检查报错**：仓库必须是公开的；私有库读不到。检查频率受限时在 `.env` 配 `GITHUB_TOKEN`。
- **管家回答很模板化**：没配 `LLM_*` 时用的是规则引擎，这是预期行为；配上模型即可换成自然语言回答。
- **想清空演示数据**：停服，删除 `data/` 下的 JSON 文件（保留 `secret.key` 可让登录态继续有效），再启动。
