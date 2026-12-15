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

### `GET /api/groups/:gid/messages?beforeId=<消息ID>`

历史消息向前分页。需要登录并属于目标小组，返回指定消息之前最近 **80 条**，页内保持服务器存储正序：

```json
{ "messages": [], "previousCursor": "msg_...", "hasMore": true }
```

- 显式 `?beforeId=` 表示读取最新 80 条；非空值表示从该消息之前读取，不包含游标消息。
- 将成功响应的 `previousCursor` 作为下一页的 `beforeId`；`hasMore=false` 表示已到最早消息。
- 空页保留请求游标；空组的 `previousCursor` 为 `null`。
- 非空未知或其他组的游标返回 `400 invalid_cursor`；权限校验先于游标校验。
- 不可与 `afterId` 或旧 `after` 参数同时使用，否则返回 `400 bad_request`。
- 小组快照额外返回 `messageHistory: { beforeId, hasMore }`，由与最近 80 条消息相同的一次读取生成。前端应使用该元数据，不要从按时间排序的界面或本地待发送记录推算历史游标。
- 向前历史游标与向后增量游标独立；加载历史不能推进自动收取的 `afterId`。

网页顶部提供“加载更早消息”；一次加载一页，加载中禁止重复点击，失败可重试。前插历史按可见消息锚点保留阅读位置，不重建输入框；切组、离开对话或退出时取消在途历史请求。已加载页保留在当前小组快照内，整页刷新或切换到其他组后重新从最近记录开始加载。

### `GET /api/groups/:gid/messages?afterId=<消息ID>`
需要登录且属于目标小组。按该组消息的存储顺序，返回指定消息之后最多 200 条：

```json
{ "messages": [], "nextCursor": "msg_...", "hasMore": false }
```

- 显式传入 `?afterId=` 表示从该组第一条消息开始。
- 将成功响应的 `nextCursor` 用于下一次请求；`hasMore=true` 时应立即继续补拉。
- 空页保留请求游标，空组的 `nextCursor` 为 `null`。
- 未知或其他小组的游标返回 `400 invalid_cursor`；权限检查先于游标检查。
- 游标与时间无关，因此同毫秒多条消息不会因时间筛选而遗漏。
- `POST` 返回的消息可用于立即显示，但不能直接推进收取游标，否则可能跳过尚未收到的其他消息。

兼容旧调用：不传 `afterId` 时返回最近 200 条；可使用 `?after=<ISO>` 在这 200 条里筛选严格晚于指定时间的消息，此模式 `hasMore=false`。同时传参时 `afterId` 优先。

网页对话页在前台约每 3 秒检查一次增量；进入对话、窗口恢复焦点和网络恢复时立即检查。隐藏页面、离开对话或退出登录后停止轮询；网络错误退避重试，最长间隔 30 秒。消息更新只刷新聊天记录，不清空正在输入的草稿。

### `POST /api/groups/:gid/messages`

```json
{ "text": "消息内容", "clientMessageId": "浏览器生成的UUID" }
```

- `text` 去除首尾空白后为 1–2000 个字符；`clientMessageId` 为 8–128 位字母、数字、`_` 或 `-`。
- 为兼容旧客户端，ID 可省略，但省略时不能保证重试去重。网页始终传入 ID，重试必须沿用原 ID 和原文本。
- 幂等范围为“小组 + 登录用户 + clientMessageId”。同键同内容返回原消息和回复，包括并发请求及服务重启后；同键不同内容返回 `409 idempotency_conflict`。非法 ID 返回 `400 invalid_client_message_id`。
- 只有用户消息成功落盘后才确认发送，成功/重复请求均返回 `201`：

```json
{
  "message": { "id": "msg_...", "clientMessageId": "...", "authorId": "...", "text": "...", "at": "..." },
  "reply": null,
  "agentStatus": "not_requested"
}
```

- `@管家` / `@agent` 会触发回复；`agentStatus` 为 `not_requested`、`completed` 或 `failed`。回复消息携带 `replyToMessageId` 关联原提问。
- 用户消息落盘失败返回 `503 storage_error`，不在缓存或查询接口中暴露未提交消息。可使用原 ID 手动重试。
- 用户消息已保存、但管家生成或回复保存失败时，仍返回 `201` 和原用户消息，同时返回 `agentStatus: "failed"`、`agentError: { code, message }`。不要把它作为用户消息发送失败或自动重新提问。
- 已保存的提问在重试时不会重新调用 AI；若服务中断后找不到回复，返回管家失败状态。AI 的重试/恢复任务需由后续 Harness 接入单独设计。
- 网络中断或超时只代表“结果尚未确认”，不能认定消息未保存；原 ID 重试可安全核对结果。GET 收到带同 ID 的本人消息也可确认已发送。

网页会先保留本地待发送记录，显示“发送中 / 已发送 / 发送失败”。失败由用户手动重试，不随网络恢复自动重发。草稿和待发送记录按账号、小组保存在当前浏览器，刷新或重开后可恢复；关闭时尚在发送的记录会变为待人工核对的失败记录，不自动发送。退出登录会清除该账号全部小组的本地草稿及待发送记录，并通知同源其他标签页清理。浏览器禁止保存时降级为本页内存并显示警告。

底层 JSON 存储只有原子替换成功后才发布缓存；仅文件不存在默认空集合，损坏 JSON 或读写权限错误返回 `503 storage_error`，不会静默覆盖为空数据。当前保证针对单 Node 进程与正常文件系统操作，不等同于多进程事务或断电级持久性。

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
