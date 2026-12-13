# API

所有接口都在 `/api` 下，返回 JSON。除注册、登录、健康检查外都需要登录 Cookie（`lk_session`）。
写操作（POST / PATCH / DELETE）要求 `Content-Type: application/json`，并拒绝跨站来源。

错误格式统一：

```json
{ "error": "中文说明", "code": "machine_code", "details": { } }
```

| code | 含义 |
| --- | --- |
| `unauthorized` | 未登录或会话过期 |
| `forbidden` | 已登录但没有权限（非组长 / 非本人任务） |
| `not_found` | 小组、任务、提交不存在 |
| `conflict` | 状态冲突（已发布、未全员确认、重复加入…） |
| `bad_request` | 参数不合法 |
| `too_many_attempts` | 登录/注册尝试过于频繁（默认 30 次 / 10 分钟 / IP） |

---

## 认证

### `POST /api/auth/register`

```json
{ "name": "知雨", "email": "you@example.com", "password": "至少 8 位", "role": "UI / 前端" }
```

- 邮箱唯一；如果该邮箱曾被组长预填为成员，注册会认领那个席位。
- 成功后写入会话 Cookie，返回 `{ user }`。

### `POST /api/auth/login`
```json
{ "email": "...", "password": "..." }
```
### `POST /api/auth/logout`
### `GET /api/auth/me`
返回 `{ user, groups: [{ id, name, status, role, leader }] }`。

### `PATCH /api/auth/me`
`{ name?, role? }`，会同步到所有小组里的显示名。

---

## 小组

### `POST /api/groups`
```json
{
  "name": "第 5 组 · 作业管家",
  "brief": "作业要求全文（20–20000 字）",
  "deadline": "2026-12-20T23:59:00.000Z",
  "planSize": 5,
  "repo": "owner/repo"
}
```
创建者自动成为组长，返回 `{ group, snapshot }`，并立即按 `planSize` 生成一版分工。

### `POST /api/groups/join`
`{ code: "6 位邀请码" }` → `{ group, snapshot }`。已发布的小组暂停加入。

### `GET /api/groups/:gid`
工作台需要的所有数据：

```json
{
  "group": { "id", "name", "inviteCode", "leaderId", "createdAt" },
  "project": { "name", "brief", "repo", "deadline", "planSize", "status", "publishedAt", "promptVersion" },
  "me": { "id", "userId", "name", "role", "isLeader" },
  "members": [{ "id", "userId", "name", "role", "placeholder" }],
  "tasks": [{ "id", "title", "goal", "ownerId", "files", "acceptance", "dependencyIds", "order" }],
  "stats": { "approvals": { "signed": [], "required", "ready", "missing" }, "submissions", "failing", "warning", "unchecked" },
  "canPublish": true,
  "reminder": { "level", "label", "deadline" },
  "messages": []
}
```

### `PATCH /api/groups/:gid`（组长）
`{ name?, repo?, deadline?, planSize?, brief? }`。发布后不能改 `brief`。

### `POST /api/groups/:gid/members`（组长）
`{ name, role?, email? }`。带邮箱且邮箱未注册时，会创建一个待认领账号；不带邮箱则只是一个占位成员。

### `DELETE /api/groups/:gid/members/:mid`（组长）
移除成员，其任务转给组长。发布后禁止。

### `POST /api/groups/:gid/split`（组长，草拟阶段）
按当前成员与计划人数重新拆分，清空已有确认。

---

## 任务

### `POST /api/groups/:gid/tasks`（组长）
`{ title, goal?, ownerId?, files?, acceptance? }`

### `PATCH /api/groups/:gid/tasks/:tid`
允许组长或任务负责人；只允许改自己那份。字段：`title, goal, files[], acceptance[], ownerId`（改负责人仅组长）。
任何结构修改都会清空本轮确认。

### `DELETE /api/groups/:gid/tasks/:tid`（组长）

### `GET /api/groups/:gid/tasks/:tid/prompt`
发布后才能取。返回 `{ prompt, version }`。

---

## 确认与发布

### `POST /api/groups/:gid/approvals`
`{ action: "sign" | "revoke" }`，只能操作自己。没有分到任务的人不能确认。
返回 `{ approvals }`。

### `POST /api/groups/:gid/publish`（组长）
全员确认后成功。返回：

```json
{
  "version": "v2026-12-13-ab12cd",
  "publishedAt": "...",
  "prompts": [{ "taskId", "ownerId", "ownerName", "version", "text" }],
  "protocol": "合并说明（Markdown）",
  "snapshot": { }
}
```

发布后任务锁定，`PATCH task` 返回 409。

### `GET /api/groups/:gid/prompts`
再次获取全部提示词与合并说明。

---

## 对话与管家

### `GET /api/groups/:gid/messages?after=<ISO>`
最多返回最近 200 条。

### `POST /api/groups/:gid/messages`
`{ text }`。文本里出现 `@管家` / `@agent` 时，会追加一条管家回复（`reply`）。

### `POST /api/groups/:gid/agent`
`{ text }`，不写入聊天记录，直接返回 `{ answer, source, evidence }`。`source` 是 `llm` 或 `rules`。

---

## 提交检查

### `GET /api/groups/:gid/submissions`
`{ submissions: [...], repo }`，每份任务只保留最新一次提交。

### `POST /api/groups/:gid/submissions`
```json
{ "taskId": "t_...", "branch": "feat/my-part", "note": "选填" }
```
读取公开仓库该分支的最新提交，核对：

1. 约定文件是否齐全；
2. 文件类型是否合理、是否有占位文件；
3. PR 描述里是否逐条回应了验收项。

返回 `{ submission }`，`checks` 每项为 `{ id, status, title, detail }`，`status` 是 `pass | warn | fail`。
只有任务负责人或组长能提交；仓库必须是公开的。

### `POST /api/groups/:gid/submissions/:sid/check`（组长）
重新拉取并检查。

### `GET /api/groups/:gid/repo`
校验仓库可读性，返回 `{ repo?: { owner, repo, defaultBranch, htmlUrl }, error? }`。

### `PATCH /api/groups/:gid/repo`（组长）
`{ repo }`。

---

## 截止提醒

### `GET /api/groups/:gid/reminders`

```json
{
  "deadline": "...",
  "hoursLeft": 29.5,
  "label": "1 天 5 小时",
  "level": "normal | soon | critical | past",
  "pending": [{ "threshold": 24, "key": "g_...:24", "text": "..." }],
  "delivered": 0
}
```

### `POST /api/groups/:gid/reminders/ack`
`{ key }`，标记某个阈值已送达（幂等）。

阈值：72h / 24h / 6h / 1h / 已截止，每个阈值只返回一次。

---

## 健康检查

### `GET /api/health`
`{ ok, name, version, agent: "llm"|"rules", github: "token"|"public", time }`
