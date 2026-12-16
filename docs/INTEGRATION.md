# 接入与部署

这个应用在没有任何外部服务时就能完整运行。下面三项是可选增强，按需开启。

---

## 1. 让管家使用真模型

不配置也能用：`server/agent.js` 有一个基于真实项目数据（确认状态、任务、提交、截止）的规则引擎，回答同样可靠。

配置后，管家会先把「项目数据」作为系统消息发给模型，再让模型回答；模型失败时自动回落到规则引擎。

要启用 DeepSeek，设置 `LLM_PROVIDER=deepseek` 和 `LLM_API_KEY`，地址和模型可留空。留空时地址为 `https://api.deepseek.com/v1`，模型为 `deepseek-chat`。显式填写了 `LLM_BASE_URL` 或 `LLM_MODEL` 时，使用填写值，不会被默认值覆盖。`LLM_PROVIDER` 只接受空或 `deepseek`。

```env
LLM_PROVIDER=deepseek
LLM_API_KEY=sk-...
LLM_TIMEOUT_MS=20000
```

也可以接任何 **OpenAI 兼容**的 `/chat/completions` 接口（自建 vLLM、OneAPI、Moonshot…）。此时不要设置 `LLM_PROVIDER`，并写上地址和模型。地址需要已经包含 `/v1`，请求会发到 `${baseUrl}/chat/completions`。

```env
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=sk-...
LLM_MODEL=gpt-4o-mini
LLM_TIMEOUT_MS=20000
```

- 系统提示词在 `server/agent.js` 的 `SYSTEM` 常量里，核心约束是：只能引用给定数据、不编造提交、不修改数据。
- 每次回答附带的 `evidence` 会记录确认数、提交数、缺谁，便于排查。

安全建议：给模型单独一把 Key，只放在服务器 `.env` 里，不要提交到仓库，也不要写进日志。

---

## 2. 真正读取 GitHub

```env
GITHUB_TOKEN=github_pat_xxx
```

- 不填令牌时，匿名读取公开仓库（每分钟 60 次，单人够用）。
- 填只读细粒度令牌后，上限提升到 5000 次/小时，并能读到 Actions、PR 详情等。
- 令牌只需要 **Public repositories → Contents: Read, Pull requests: Read**。

检查逻辑在 `server/github.js`：

```
branchSnapshot()  取分支最新提交、文件树、关联 PR
checkTask()       对比文件范围与验收项，产出 checks[]
```

要改成你们的规则，只改 `checkTask()` 即可，返回结构保持：

```js
{ checks: [{ id, status: 'pass'|'warn'|'fail', title, detail }], status }
```

---

## 3. 部署到公网

### 直接跑

```bash
PUBLIC_ORIGIN=https://lane.example.com PORT=8787 node server/index.js
```

放在 nginx / Caddy 后面时，反代到 `127.0.0.1:8787`，并把 `Host` 与 `X-Forwarded-For` 传过来。设置 `PUBLIC_ORIGIN` 后，会话 Cookie 会自动加 `Secure`。

### 用 systemd 常驻（Linux）

```ini
[Unit]
Description=TeamWork LaneKeeper
After=network.target

[Service]
WorkingDirectory=/srv/lanekeeper
ExecStart=/usr/bin/node server/index.js
Restart=always
EnvironmentFile=/srv/lanekeeper/.env

[Install]
WantedBy=multi-user.target
```

### 用 pm2（Windows/Linux 都行）

```bash
npm i -g pm2
pm2 start server/index.js --name lanekeeper
pm2 save
```

### 反向代理里要注意

- 允许 `Cookie` 转发（默认允许）。
- 请求体上限 ≥ 1 MB（应用自己限制 1 MB）。
- 只开 HTTPS；`SameSite=Lax` 的 Cookie 在 HTTPS 下才能稳定带上。

---

## 4. 备份与迁移

- 所有数据在 `data/`，一个目录就是一份完整备份。
- 停机 → 复制 `data/` → 换机器 → 放回去 → 启动。
- `data/secret.key` 是会话签名密钥。迁移后旧登录态依然有效；如果删掉它，所有人需要重新登录（数据不丢）。

---

## 5. 扩展到多实例

当前存储是「单进程 + JSON 文件」，适合一个小组、几十个人。需要多实例时：

1. 把 `server/db.js` 换成 SQLite（`better-sqlite3`）或 Postgres，保持方法签名；
2. 会话表改到共享存储；
3. 提醒的幂等键已经在 `data/reminders.json`，迁到数据库唯一索引即可。

路由层与前端不需要改，因为它们只依赖 `db` 的这几个方法：`users() groups() memberships() tasks() approvals() submissions() messages() reminders()`。

---

## 6. 想换拆分算法或提示词

- 拆分：`server/splitter.js → splitBrief({ brief, members, slots })`，返回 `{ tasks: [{ title, goal, area, ownerId, files, acceptance, dependencyIds, order }] }`。
- 提示词：`server/prompts.js → taskPrompt()` 与 `mergeProtocol()`，纯文本模板。
- 这两处都是独立模块，改完重启即可生效。
