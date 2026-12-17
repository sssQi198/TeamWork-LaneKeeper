# Harness 接口说明

这份文档描述当前代码留给外部的全部接口，以路由为准。

本文按当前服务的行为编写，给前端对接用。基础地址是服务监听的主机和端口，本地默认 `http://127.0.0.1:8000`。除文件上传、下载和小组导出外，请求和响应都是 JSON，编码 UTF-8。

自动生成的 `GET /docs`、`GET /docs/oauth2-redirect`、`GET /redoc`、`GET /openapi.json` 不需要登录，同时接受 `HEAD`。它们只是路由摘要。字段和错误代码以本文为准。

## 1. 通用约定

### 认证

需要登录的接口使用请求头：

```http
Authorization: Bearer <token>
```

`Bearer` 不区分大小写。令牌两边的空白会被去掉。令牌只在注册和登录的响应里出现一次，之后接口不再返回它。会话默认 30 天后过期，到期时间是 `expires_at`。库里只存令牌的哈希。

令牌缺失、格式不对、过长（超过 512 个字符）、不存在或已过期：`401`，`unauthorized`。过期的会话会被删掉。账号被禁用时，旧令牌仍然对得上会话，但请求返回 `401`，`account_disabled`，说明是「账号已被禁用」。

### 错误体

失败时响应体一律是：

```json
{"error": {"code": "错误代码", "message": "给人看的说明"}}
```

`message` 是中文，不包含口令、令牌、密钥或异常堆栈。常见状态：

| 状态 | 含义 |
|---|---|
| 401 | 未登录、登录失效，或账号被禁用 |
| 403 | 已登录但无权做这件事 |
| 404 | 资源不存在。小组 id 对不上时也是 404，即使这个调用者本来也无权访问 |
| 405 | 方法不被允许 |
| 413 | 请求头 `Content-Length` 超过上限 |
| 422 | 参数不合法，或业务冲突（用户名重复、已经是成员等） |
| 429 | 登录太频繁，或本组当天的模型用量用尽 |
| 500 | 服务器内部错误。说明固定为「服务器内部错误」或少数明确的中文句子 |
| 503 | 网站账号还没接上，或暂时连不上 |

路径不存在时，`code` 是 `not_found`，说明是「资源不存在」。某个具体对象不存在时，说明会写成「小组不存在」「任务不存在」等，`code` 仍是 `not_found`。

JSON 解析失败、类型不对、有多余字段、缺必填字段，或查询参数过不了基本校验时，返回 `422`，`validation_error`。说明会点出字段名，不回显提交的值。布尔值用 JSON 的 `true` / `false`。请求体里的整数写成 JSON 数字。

### 请求体大小和响应头

整个 HTTP 请求按请求头 `Content-Length` 限制，默认 25MB（`HARNESS_REQUEST_MAX_BYTES`，允许设到 110MB）。超过时返回 `413`，`payload_too_large`，说明类似「请求体超过大小上限（25MB）」。服务只看这个头，不会先把请求体读进内存再判断。多个 `Content-Length` 里只要有一个数值超过上限就拒绝。没有这个头，或者头不是非负整数时，不按这条规则拒绝。前导零会按数值比较；去掉前导零后超过 18 位数字，也视为超过上限。

单个上传文件另有上限，默认 20MB（`HARNESS_FILE_MAX_BYTES`）。文件超限是 `422`，`file_too_large`，发生在读取文件内容时。请求上限应大于文件上限，给 multipart 的边界留出余量。

每个 HTTP 响应，以及 WebSocket 握手，都带：

| 头 | 值 |
|---|---|
| `X-Content-Type-Options` | `nosniff` |
| `Referrer-Policy` | `no-referrer` |
| `X-Frame-Options` | `DENY` |

下载接口自己也会设置 `nosniff`，响应里仍然只有这一条。

登录、注册、三个 GitHub 接口、读取和修改模型接口（`GET /api/admin/llm`、`PATCH /api/admin/llm`）、小组导出、测试页，以及全部错误 JSON，带 `Cache-Control: no-store`。其余成功响应不带这个头。

### 时间和字符串

时间在响应里是 UTC 的 ISO 8601，带 `Z`，不带小数，例如 `2026-12-02T09:45:00Z`。请求里的时间必须带时区偏移，例如 `2026-12-02T17:45:00+08:00`，并且不超过 64 个字符。形状不对、不带偏移或超长时，HTTP 返回 `422` `validation_error`，说明会点出字段名。报告接口里，结束不晚于开始，或跨度超过 120 天，是 `invalid_period`。

显示给别人看的名称（显示名、小组名、任务标题、文件名）不能包含控制字符或文字方向控制字符，并且至少要有一个可见字符。空字符会被拒绝。字符串都有长度上限，超长时多半是 `422` `validation_error`（还没进入业务校验）或下面列出的专用代码。

### 角色

`admin`、`teacher`、`ta` 是教职角色，`student` 是学生。只有学生能成为小组成员。教职账号即使库里留有旧的成员行，也按教职权限判断，不按组员判断。把学生改成教职角色时，他的成员关系会被删掉。

| 资源 | 本组学生 | 教职角色 | 其他学生 |
|---|---|---|---|
| 小组基本信息、成员列表 | 读 | 读 | 403 |
| 聊天 | 读和写 | 403 | 403 |
| 任务 | 读，改状态 | 只读 | 403 |
| 报告 | 读，可触发生成 | 只读 | 403 |
| 文件 | 读和写 | 403 | 403 |
| GitHub 配置和动态 | 读和写配置，读动态 | 只读，响应里没有令牌 | 403 |
| 总览 | 403 | 读 | 403 |
| 邀请码 | 读，可重置本组邀请码 | 读全部，可重置 | 403 |
| 改名、归档、移出其他成员 | 403 | `admin`、`teacher`、`ta` 都可以 | 403 |
| 退出小组 | 可以 | 403 | 403 |
| 用户管理、限额、用量、导出、删除小组 | 403 | 仅 `admin` | 403 |

组员直接增删改任务还要打开 `HARNESS_ALLOW_MEMBER_TASK_EDIT`。关闭时本组学生得到 `403` `member_task_edit_disabled`。教职角色在开关打开后仍然不能改任务。

归档只阻止新的注册和加入。已经在组里的学生，聊天、任务、文件等权限不变。最后一名成员退出时，小组会被归档，数据库和文件都保留。

学生和教职都可以创建小组。学生创建后成为成员，教职不会。

小组 id 是服务端生成的 16 位小写字母或数字。客户端传来的其他字符串会得到 `404`，不会被拿去拼磁盘路径。

### 登录限速

`POST /api/auth/login` 按登录账号和连接的直接来源地址计数。用户名登录用用户名，会先去掉首尾空白并按大小写折叠。邮箱登录用去掉首尾空白并转成小写后的邮箱。10 分钟内失败 5 次后返回 `429`，`rate_limited`，说明是「登录失败次数过多，请稍后再试」。成功登录会清掉这一对的计数。口令正确，或邮箱已被网站认可，但账号已禁用时返回 `account_disabled`，不记一次失败，也不清掉已有失败。网站连不上不记一次失败。计数在进程内存里，最多保留 4096 个键，过期会清掉。已经满了时，新的账号和地址组合也会直接被拒绝，不会为了腾位置删掉已有记录。不读取 `X-Forwarded-For`。

## 2. 对象形状

下面这些对象会被多个接口复用。没有列出的字段不会出现。

### 用户 `user`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 整数 | |
| `username` | 字符串 | 小写 |
| `email` | 字符串或 null | 经网站登录或注册保存的小写邮箱。只用用户名注册的账号是 null |
| `display_name` | 字符串 | |
| `role` | 字符串 | `admin`、`teacher`、`ta`、`student` |
| `github_login` | 字符串或 null | |
| `disabled` | 布尔 | |
| `created_at` | 字符串 | UTC 时间 |

没有口令、口令哈希或会话令牌。

### 小组

列表和注册响应里的小组：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 字符串 | 16 位 |
| `name` | 字符串 | |
| `archived` | 布尔 | |
| `daily_token_limit` | 整数或 null | 本组覆盖值。null 表示用进程默认值 `HARNESS_DAILY_TOKEN_LIMIT`，响应里不另给折算后的数字 |
| `created_by` | 整数 | 创建者的用户 id |
| `created_at` | 字符串 | |

`GET /api/me` 的 `groups` 里多一个 `joined_at`。详情接口多一个 `members` 数组。`invite_code` 对本组学生和全部教职角色出现。其他学生读不到该小组，因此也看不到邀请码。

### 成员 `members[]`

| 字段 | 类型 | 说明 |
|---|---|---|
| `user_id` | 整数 | |
| `username` | 字符串 | |
| `display_name` | 字符串 | |
| `role` | 字符串 | 正常情况下是 `student` |
| `github_login` | 字符串或 null | |
| `disabled` | 布尔 | |
| `joined_at` | 字符串 | |

### 消息

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 整数 | 自增，用来翻页 |
| `sender.kind` | 字符串 | `user`、`assistant`、`system` |
| `sender.user_id` | 整数或 null | 助手和系统消息为 null |
| `sender.display_name` | 字符串或 null | 用户是其显示名；助手是 `HARNESS_ASSISTANT_NAME`（默认「助手」）；系统固定为「系统」 |
| `content` | 字符串 | |
| `mentions` | 整数数组 | 被点名的用户 id，去重后保留第一次出现的顺序 |
| `mention_assistant` | 布尔 | |
| `created_at` | 字符串 | |

### 任务

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 整数 | |
| `title` | 字符串 | |
| `description` | 字符串 | 可以是空字符串 |
| `status` | 字符串 | `todo`、`doing`、`done` |
| `assignee_id` | 整数或 null | 负责人，必须是本组学生；null 表示未指定 |
| `due_at` | 字符串或 null | |
| `created_by.kind` | 字符串 | `user`、`assistant`、`system` |
| `created_by.user_id` | 整数或 null | 助手和系统为 null |
| `created_at` | 字符串 | |
| `updated_at` | 字符串 | |
| `completed_at` | 字符串或 null | 进入 `done` 时写入，离开 `done` 时清空 |

`GET /api/groups/{gid}/tasks/{tid}` 额外有 `activity`，按时间从早到晚：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 整数 | |
| `task_id` | 整数 | |
| `actor.kind` | 字符串 | `user`、`assistant`、`system` |
| `actor.user_id` | 整数或 null | |
| `action` | 字符串 | `created`、`updated`、`status_changed`、`deleted`、`github_linked` |
| `detail` | 对象 | 见下 |
| `created_at` | 字符串 | |

`detail` 的形状：

- `created`：当时保存的 `title`、`description`、`status`、`assignee_id`、`due_at`、`completed_at`
- `updated`：每个变化的字段是 `{ "from": ..., "to": ... }`。状态和其他字段一起变时，状态也在这里
- `status_changed`：只有状态，以及确实变化了的 `completed_at`，每项仍是 `{ "from", "to" }`
- `deleted`：被删任务的 `id`、`title`、`status`
- `github_linked`：`external_id`、`kind`（`commit` 或 `pull`）、`title`、`url`（可以是 null）。由系统写入

列表、创建、修改、删除和 WebSocket 里的任务对象都不带 `activity`。内容没有变化时，修改接口仍返回任务，但不记一条变更，也不广播。

### 报告

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 整数 | |
| `kind` | 字符串 | `weekly`、`minutes`、`progress` |
| `period_start` | 字符串 | UTC |
| `period_end` | 字符串 | UTC |
| `content` | 字符串 | 最长 12000 个字符。更长时保留前 11999 个，并加上省略号「…」 |
| `created_by.kind` | 字符串 | `user` 或 `assistant` |
| `created_by.user_id` | 整数或 null | 助手为 null |
| `created_at` | 字符串 | |

### 文件

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 整数 | |
| `original_name` | 字符串 | 上传时的文件名，不是磁盘上的名字 |
| `size` | 整数 | 字节 |
| `mime` | 字符串 | 按内容和扩展名判定，不是客户端声明的类型 |
| `uploader_id` | 整数 | |
| `text_status` | 字符串 | `ok` 全文已保存；`truncated` 只保存了开头；`no_text` 没有可复制的文字（例如扫描版 PDF）；`failed` 提取失败 |
| `text_chars` | 整数 | 实际保存的字符数 |
| `created_at` | 字符串 | |

响应里没有磁盘文件名，也没有提取出的正文。

### GitHub 动态

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 整数 | |
| `kind` | 字符串 | `commit`、`pull`、`issue` |
| `external_id` | 字符串 | 提交是小写 SHA；PR 和 Issue 是编号 |
| `title` | 字符串 | 提交取说明的第一行。最长约 240 字 |
| `url` | 字符串或 null | |
| `author` | 字符串或 null | |
| `occurred_at` | 字符串 | |
| `task_id` | 整数或 null | 见 GitHub 一节 |
| `created_at` | 字符串 | |

### 用量记录

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 整数 | |
| `group_id` | 字符串 | |
| `kind` | 字符串 | `reply`、`summary`、`report` |
| `model` | 字符串或 null | 模型名，不是密钥 |
| `prompt_tokens` | 整数 | |
| `completion_tokens` | 整数 | |
| `created_at` | 字符串 | |

## 3. 账号

### `POST /api/auth/register`

任何人。创建学生账号。`201`。`invite_code` 可以不传，或传空字符串；这时只建账号，不加入小组，响应里没有 `group`。传了邀请码则加入对应小组。

没有 `email` 时不访问网站。本地用户名、口令哈希、邀请码和响应形状都与原来一样。

带了 `email` 时，先把邮箱去掉首尾空白并转成小写，再请求网站 `POST /api/auth/register`。JSON 是 `name`（用这里的 `display_name`）、`email`、`password`、`role`。`role` 固定为「组员」。网站返回 201，或者返回 409 并且用同一口令再登录成功时，按下一节邮箱登录的规则建立或沿用本地学生，然后发放本服务的 Bearer 令牌，不把网站的 Cookie 交给客户端。请求体里的 `username` 仍然要传，但不作为本地用户名。409 且口令不对时返回 `401`，不建立本地用户。`HARNESS_SITE_ORIGIN` 为空，或网站连不上，状态码与邮箱登录相同。

请求：

| 字段 | 类型 | 说明 |
|---|---|---|
| `username` | 字符串 | 3 到 32 位字母、数字或下划线，会转成小写 |
| `password` | 字符串 | 只写不读。8 到 128 位，不能含空字符 |
| `display_name` | 字符串 | 1 到 64 位 |
| `invite_code` | 字符串，可省略 | 8 到 32 位字母或数字，不区分大小写。省略或空字符串表示不加入小组 |
| `email` | 字符串，可省略 | 去掉首尾空白并转成小写。省略或空白时不访问网站 |

响应：`token`、`expires_at`、`user`。加入了小组时还有 `group`。这里的 `group` 没有 `members`，也没有 `invite_code`。邀请码要到小组列表、详情或 `GET /api/me` 里看。

| 状态 | code | 说明 |
|---|---|---|
| 422 | `invalid_username` | 用户名不合法 |
| 422 | `password_too_short` | 短于 8 位 |
| 422 | `invalid_password` | 含空字符或长于 128 位 |
| 422 | `invalid_display_name` | 显示名不合法 |
| 422 | `invalid_invite_code` | 邀请码格式不对，或没有这个码 |
| 422 | `group_archived` | 小组已归档，无法加入 |
| 422 | `username_taken` | 用户名已被使用 |
| 401 | `invalid_credentials` | 网站上这个邮箱已经注册，但口令不对。说明是「邮箱或口令不正确」，不建立本地用户 |
| 401 | `account_disabled` | 本地这个邮箱已禁用。网站认可也不会登录 |
| 503 | `site_unconfigured` | 还没有接上网站账号 |
| 503 | `site_unavailable` | 网站账号暂时连不上 |

### `POST /api/auth/login`

任何人。`200`。

`password` 必填，只写不读。`username` 和 `email` 至少要有一个。去掉首尾空白后两个都没有：`422`，`validation_error`，说明是「需要提供用户名或邮箱」。

只提供 `username` 时，不访问网站，只查本地库。用户名会按小写查找，口令与本地哈希比对。这和原来的用户名登录一样。

提供了 `email` 时（这时即使同时带了 `username` 也不查本地口令），先把邮箱去掉首尾空白并转成小写，再向 `HARNESS_SITE_ORIGIN` 的 `POST /api/auth/login` 提交 JSON `{email, password}`。超时 5 秒，不跟随重定向。网站返回的 Cookie 不会写进本服务的响应，日志里也不记口令和 Cookie。网站认可之后，本服务仍只发放自己的 Bearer 令牌。

`HARNESS_SITE_ORIGIN` 是网站的源地址，例如 `http://127.0.0.1:3000`。配置里会去掉末尾斜杠，默认是空字符串。为空时邮箱登录返回 `503`，`site_unconfigured`，说明是「还没有接上网站账号」。

网站返回 200 时，按这个小写邮箱找本地用户：

- 没有就创建一个 `role` 为 `student` 的用户。显示名用网站返回的 `user.name`（去掉空白）；空的话用邮箱。邮箱比 64 位还长时，显示名只用前 64 位。网站那个自由文字职业，哪怕是「管理员」，也不会写成 harness 的 `admin`、`teacher` 或 `ta`。
- 本地用户名取邮箱 `@` 前面的一段：转成小写，字母、数字、下划线以外的字符改成下划线，最长 24 位；不足 3 位就用 `user`。和已有用户名冲突时依次加 `_2`、`_3`，总长度不超过 32，并且仍然符合 `^[a-z0-9_]{3,32}$`。
- `password_hash` 是随机口令的哈希，不保存网站口令。以后每次邮箱登录都会再问网站。
- 这个邮箱在本地已经禁用：`401`，`account_disabled`。网站认可了也不能登录，也不会另建一个用户。

响应：`token`、`expires_at`、`user`。

| 状态 | code | 说明 |
|---|---|---|
| 401 | `invalid_credentials` | 只查本地时，说明是「用户名或口令不正确」。问网站时，网站返回 401，说明是「邮箱或口令不正确」，并且不创建本地用户 |
| 401 | `account_disabled` | 账号已被禁用 |
| 429 | `rate_limited` | 登录失败次数过多，请稍后再试 |
| 503 | `site_unconfigured` | 还没有接上网站账号 |
| 503 | `site_unavailable` | 网站连不上、超时、返回的不是 JSON，或 HTTP 状态不是 200 和 401。说明是「网站账号暂时连不上」 |

邮箱登录的失败次数按规范化后的邮箱和来源地址计算，规则见「登录限速」。网站连不上不记一次失败。网站返回 401 会计一次。

### `POST /api/auth/logout`

已登录用户。`200`，响应 `{ "ok": true }`。当前令牌作废，并用这个令牌连着的 WebSocket 关掉。

### `GET /api/me`

已登录用户。`200`。

响应：`user`，以及 `groups`。学生看到自己加入的小组；没有加入任何小组时 `groups` 是空数组。教职账号通常是空数组，因为他们不是成员。学生的小组对象带 `invite_code`。每项带 `joined_at`。

### `PATCH /api/me`

已登录用户。只改自己的显示名、GitHub 用户名或口令。`200`，响应是用户对象。

请求字段都可选，但至少要有一个。没出现的字段保持原样。

| 字段 | 类型 | 说明 |
|---|---|---|
| `display_name` | 字符串 | 1 到 64 位 |
| `github_login` | 字符串或 null | 合法的 GitHub 用户名，最长 39。null 或空字符串表示清空 |
| `password` | 字符串 | 只写不读。新口令 |
| `current_password` | 字符串 | 只写不读。改口令时必填 |

改口令会保留当前会话，并使其余会话失效。那些 WebSocket 会在下次会话检查时关掉。

| 状态 | code | 说明 |
|---|---|---|
| 422 | `validation_error` | 没有可更新的字段 |
| 422 | `invalid_display_name` | 显示名不合法 |
| 422 | `invalid_github_login` | GitHub 用户名不正确 |
| 422 | `current_password_required` | 修改口令需要提供当前口令 |
| 422 | `invalid_current_password` | 当前口令不正确 |
| 422 | `password_too_short` | 新口令不足 8 位，或传了 null |

## 4. 小组

邀请码由服务端生成，是 10 位，避开了容易看混的字符。校验时接受 8 到 32 位字母或数字。

### `POST /api/groups`

已登录的学生或教职（`admin`、`teacher`、`ta`）。`201`。

请求：`name`，1 到 80 位。

响应：小组详情，带 `members` 和 `invite_code`。学生创建后，`members` 里只有自己。教职创建后 `members` 是空数组，创建者不会成为成员。

| 状态 | code | 说明 |
|---|---|---|
| 422 | `invalid_group_name` | 名称不合法 |

### `GET /api/groups`

已登录用户。`200`，响应 `{ "groups": [ ... ] }`，没有 `members`。

教职角色看到全部小组，按创建时间排序，每项带 `invite_code`。学生只看到自己加入的，每项也带 `invite_code`。

### `POST /api/groups/join`

已登录的学生。`200`。教职角色是 `403` `forbidden`，说明「只有学生可以加入小组」。

请求：`invite_code`。

响应：小组详情，带 `members` 和 `invite_code`。调用方这时已经是成员。

| 状态 | code | 说明 |
|---|---|---|
| 422 | `invalid_invite_code` | 邀请码不正确 |
| 422 | `group_archived` | 该小组已归档，无法加入 |
| 422 | `already_member` | 已经是该小组成员 |

### `GET /api/groups/{gid}`

能读该组信息的人：本组学生，或任意教职角色。`200`，小组详情，带 `members` 和 `invite_code`。

其他学生：`403` `forbidden`，说明「无权访问该小组」。小组不存在：`404` `not_found`，说明「小组不存在」。

### `PATCH /api/groups/{gid}`

`admin`、`teacher` 或 `ta`。`200`，小组详情，带 `members` 和 `invite_code`。

请求字段可选，至少要有一个：

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | 字符串 | 新名称 |
| `archived` | 布尔 | 是否归档 |

学生：`403` `forbidden`，说明「无权修改该小组」。

| 状态 | code | 说明 |
|---|---|---|
| 404 | `not_found` | 小组不存在 |
| 422 | `validation_error` | 没有可更新的字段，或 `archived` 不是布尔值 |
| 422 | `invalid_group_name` | 名称不合法 |

这里不能改每日 token 上限。那是 `PATCH /api/admin/groups/{gid}`。

### `POST /api/groups/{gid}/invite-code/regenerate`

本组学生，或 `admin`、`teacher`、`ta`。`200`，响应 `{ "invite_code": "..." }`。旧码立即失效。

小组不存在是 `404`。其他学生是 `403`，说明「无权修改该小组」。

### `DELETE /api/groups/{gid}/members/{user_id}`

`admin`、`teacher` 或 `ta`。学生是 `403` `forbidden`，说明「无权修改该小组」。`200`，响应 `{ "ok": true }`。该用户在这个小组上的 WebSocket 会被关掉。

`user_id` 不是整数时是 `422` `validation_error`。对方不是这个组的成员：`404` `not_found`，说明「该用户不是此小组成员」。

### `POST /api/groups/{gid}/leave`

本组学生。`200`，响应 `{ "ok": true }`。只删除自己的成员关系，并关掉自己在这个小组上的 WebSocket。

组里还有其他学生时，小组保持原状。如果这是最后一名成员，小组改为归档，数据库和文件都保留。归档后不能再加入。

教职角色，以及不是本组学生的人：`403` `forbidden`，说明「只有本组学生可以退出小组」。小组不存在：`404` `not_found`，说明「小组不存在」。

## 5. 群聊

只有本组学生能读和写。教职角色和其他学生都是 `403` `forbidden`，说明「无权访问该小组」。发消息只走 HTTP。实时通知走第 13 节的 WebSocket。

### `GET /api/groups/{gid}/messages`

本组学生。`200`，响应 `{ "messages": [ ... ] }`。每页按 `id` 从旧到新。

| 查询参数 | 说明 |
|---|---|
| `limit` | 默认 50，最大 200，最小 1 |
| `before_id` | 取这个 id 之前的一页。最小 1 |
| `after_id` | 取这个 id 之后的一页，用于断线补拉。可以是 0，表示从第一条开始 |

两个游标不能同时出现：`422` `conflicting_cursors`，说明「before_id 和 after_id 不能同时使用」。不带游标时返回最新的一页。

### `POST /api/groups/{gid}/messages`

本组学生。`201`，响应就是这条消息。写入成功后向该组广播 `message.created`。若 `mention_assistant` 为 true，会接着安排一次助手运行，本接口不等待助手回复。

| 字段 | 类型 | 说明 |
|---|---|---|
| `content` | 字符串 | 必填。去掉首尾空白后 1 到 4000 个字符。原文最长 4096。保留内部换行。不能含空字符 |
| `mentions` | 整数数组 | 必填，可以是空数组。最多 100 个。每个 id 必须是本组学生。重复的只留第一次 |
| `mention_assistant` | 布尔 | 必填 |

正文里出现 `@` 加当前助手名（默认 `@助手`）时，即使这个字段传了 `false`，保存的 `mention_assistant` 也是 `true`。

| 状态 | code | 说明 |
|---|---|---|
| 422 | `invalid_content` | 为空、含空字符，或长于 4000 |
| 422 | `invalid_mention` | 提及的用户必须是本组学生，或一次超过 100 个 |

模型没配好时，这个接口仍然成功。助手稍后会在群里发一条固定说明：「助手还没有接上模型，暂时不能回答。」

## 6. 任务

本组学生和教职角色可以读。只有本组学生可以改状态。其他学生 `403`。

### `GET /api/groups/{gid}/tasks`

`200`，响应 `{ "tasks": [ ... ] }`，按 id 从早到晚，不含变更记录。

查询参数 `status` 可选，只能是 `todo`、`doing`、`done`。不合法时 `422` `invalid_status`，说明「状态必须是 todo、doing 或 done」。

### `GET /api/groups/{gid}/tasks/{tid}`

`200`，任务对象加 `activity`。任务不存在：`404` `not_found`，说明「任务不存在」。`tid` 不是整数时是 `422` `validation_error`。

### `PATCH /api/groups/{gid}/tasks/{tid}/status`

本组学生。`200`，任务对象，不含 `activity`。

请求：`status`，`todo`、`doing` 或 `done`。

状态确实变化时写入变更记录，并广播 `task.updated`。已经是这个状态时返回原任务，不广播。

| 状态 | code | 说明 |
|---|---|---|
| 403 | `forbidden` | 教职角色或其他学生 |
| 404 | `not_found` | 任务不存在 |
| 422 | `invalid_status` | 状态不合法 |

### `POST /api/groups/{gid}/tasks`

仅当 `HARNESS_ALLOW_MEMBER_TASK_EDIT=true` 时，本组学生可以调用。`201`，任务对象。始终广播 `task.created`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `title` | 字符串 | 去掉空白后 1 到 200 字。JSON 原文最长 256，再长是 `validation_error` |
| `description` | 字符串 | 可选，默认空。去掉空白后最长 4000。JSON 原文最长 4096，再长是 `validation_error` |
| `status` | 字符串 | 可选，默认 `todo` |
| `assignee_id` | 整数或 null | 可选。必须是本组学生 |
| `due_at` | 字符串或 null | 可选。必须带时区偏移 |

关闭开关时，本组学生得到 `403` `member_task_edit_disabled`，说明「当前不允许组员直接增删改任务」。教职角色始终是 `403` `forbidden`，说明「无权访问该小组」，和开关无关。

| 状态 | code | 说明 |
|---|---|---|
| 422 | `invalid_title` | 标题不合法 |
| 422 | `invalid_description` | 说明不合法 |
| 422 | `invalid_status` | 状态不合法 |
| 422 | `invalid_assignee` | 负责人必须是本组学生 |
| 422 | `validation_error` | `due_at` 不是带时区的时间，或长于 64 个字符 |

### `PATCH /api/groups/{gid}/tasks/{tid}`

和创建同一个开关、同一类调用者。`200`，任务对象。不能用这个接口改状态；请求里出现 `status` 会因多余字段变成 `422` `validation_error`。改状态用上面的专用接口。

字段都可选，至少要有一个：`title`、`description`、`assignee_id`、`due_at`。传 `assignee_id: null` 或 `due_at: null` 表示清空。没变化则不广播。有变化时广播 `task.updated`。

没有可更新的字段：`422` `validation_error`。任务不存在：`404`。字段错误和创建接口相同。

### `DELETE /api/groups/{gid}/tasks/{tid}`

和创建同一个开关、同一类调用者。`200`，响应是删除前的任务对象，不含 `activity`。变更记录会留下。广播 `task.deleted`。任务不存在：`404`。

## 7. 报告

本组学生可以读，也可以触发生成。教职角色只读。其他学生 `403`。

### `GET /api/groups/{gid}/reports`

`200`，响应 `{ "reports": [ ... ] }`。按 id 从新到旧，最多 200 条，每条都带正文。

### `GET /api/groups/{gid}/reports/{report_id}`

`200`，一份报告。不存在：`404` `not_found`，说明「报告不存在」。

### `POST /api/groups/{gid}/reports`

本组学生。`201`，新报告。接口会等到生成结束才返回，所以依赖已经配好的模型。成功后广播 `report.created`。这个 HTTP 接口本身不另发一条聊天消息。定时任务生成的周报会再发一条 `message.created`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | 字符串 | `weekly`、`minutes` 或 `progress` |
| `period_start` | 字符串 | 带时区偏移的开始时间 |
| `period_end` | 字符串 | 带时区偏移的结束时间，必须晚于开始，跨度不超过 120 天 |

| 状态 | code | 说明 |
|---|---|---|
| 403 | `forbidden` | 教职角色或其他学生。说明是「无权访问该小组」 |
| 422 | `invalid_report_kind` | 报告类型必须是 weekly、minutes 或 progress |
| 422 | `validation_error` | `period_start` 或 `period_end` 不是带时区的时间，或长于 64 个字符 |
| 422 | `invalid_period` | 结束时间不晚于开始，或跨度超过 120 天。说明分别是「结束时间必须晚于开始时间」和「时间范围不能超过 120 天」 |
| 422 | `model_not_configured` | 助手还没有接上模型，暂时不能生成报告。 |
| 422 | `weekly_report_exists` | 这一周的周报已经有了。指同一组里起止时间完全相同的周报。纪要和进度总结可以重复生成 |
| 422 | `report_failed` | 报告这次没有生成，请稍后再试。 |
| 429 | `quota_exceeded` | 本组今天的助手用量已经达到上限，暂时不能生成报告。 |

## 8. 文件

只有本组学生可以列出、上传、下载和删除。教职角色和其他学生在读到文件之前就会被拒绝：`403` `forbidden`，说明「无权访问该小组」。

### `GET /api/groups/{gid}/files`

`200`，响应 `{ "files": [ ... ] }`，按 id 从早到晚，最多 1000 条。更多的不会出现，响应里也没有截断标记。

### `POST /api/groups/{gid}/files`

本组学生。`201`，文件对象。请求是 `multipart/form-data`，字段名 `file`。这不是 JSON。

允许的扩展名是 `.pdf`、`.docx`、`.md`、`.markdown`、`.txt`。服务会对照文件头，不接受只改了扩展名的文件。文件名不能是路径，最长 200 个字符。单个文件默认不超过 20MB。

成功后该组会多一条系统消息，内容是「某某人 上传了文件「原文件名」」。WebSocket 先收到 `message.created`，再收到 `file.uploaded`。两条的 `data` 分别是消息对象和文件对象。

| 状态 | code | 说明 |
|---|---|---|
| 413 | `payload_too_large` | 整个请求的 `Content-Length` 超过请求上限 |
| 422 | `validation_error` | 没有 `file` 字段 |
| 422 | `file_too_large` | 文件超过大小上限 |
| 422 | `unsupported_file_type` | 只支持 PDF、Word、Markdown 和纯文本 |
| 422 | `file_type_mismatch` | 文件内容和扩展名不一致 |
| 422 | `invalid_filename` | 文件名为空、含路径，或含不允许的字符 |

### `GET /api/groups/{gid}/files/{file_id}`

本组学生。成功时正文是文件字节，不是 JSON。`Content-Disposition` 为附件，文件名来自原来的名字（去掉路径和控制字符）。PDF 和 Word 使用识别出的媒体类型；Markdown 是 `text/markdown; charset=utf-8`；纯文本是 `text/plain; charset=utf-8`。响应带 `X-Content-Type-Options: nosniff`。

文件不存在，或磁盘上的副本已经没了：`404` `not_found`，说明「文件不存在」，这时响应是 JSON。

### `DELETE /api/groups/{gid}/files/{file_id}`

本组学生。`200`，响应是被删掉的那个文件对象。广播 `file.deleted`，不另发聊天消息。不存在则 `404`。

## 9. GitHub

本组学生可以读写配置、读动态。教职角色只读。其他学生 `403`。三个接口都带 `Cache-Control: no-store`。任何响应里都没有令牌明文，只有 `token_set`。

查询由进程内的定时循环完成，默认每 15 分钟一轮，各组错开。只访问 `api.github.com`。本组令牌优先于 `HARNESS_GITHUB_TOKEN`。

### `GET /api/groups/{gid}/github`

`200`。还没保存过配置时也是 `200`，各字段为 null / false。

| 字段 | 类型 | 说明 |
|---|---|---|
| `repo` | 字符串或 null | `owner/name` |
| `token_set` | 布尔 | 本组是否保存了自己的令牌 |
| `last_polled_at` | 字符串或 null | 上次实际查询的时间 |
| `status` | 字符串或 null | 见下 |
| `status_message` | 字符串或 null | 给人看的短句，不含令牌 |

`status` 的取值：

| 值 | 含义 |
|---|---|
| null | 没有仓库；或者有可用令牌，但这次保存之后还没完成下一次查询。成功保存会把先前的 `ok`、`error` 等状态清掉 |
| `no_token` | 有仓库，但本组令牌和全局令牌都没有 |
| `ok` | 这次查询写入了新动态 |
| `not_modified` | 查询成功，没有新动态 |
| `rate_limited` | 接近 GitHub 的次数上限，本次跳过或只保存了部分 |
| `error` | 查询没有完成。令牌无效、仓库不可访问也记在这里 |

`status_message` 在这些情况下是固定短句：未配置令牌是「未配置 GitHub 令牌，已跳过查询」；有新动态是「已更新」；没有新动态是「没有新的动态」；接近次数上限且这次没有写入动态是「GitHub 查询次数接近上限，本次已跳过，稍后会再试」；接近上限但已经保存了一部分是「已保存本次结果。GitHub 查询次数接近上限，剩余查询已跳过，稍后会再试」；令牌被 GitHub 拒绝是「GitHub 令牌无效，已跳过查询」；仓库不存在或令牌无权访问是「仓库不存在或当前令牌无权访问」；其他失败是「GitHub 查询没有完成，请稍后再试」。

### `PUT /api/groups/{gid}/github`

本组学生。`200`，响应和 GET 相同。

| 字段 | 类型 | 说明 |
|---|---|---|
| `repo` | 字符串或 null | 可选。不传或 null 表示保留原仓库。不能把已有仓库清空，只能改成另一个 `owner/name` |
| `token` | 字符串或 null | 只写不读。可选。不传或 null 表示保留原令牌。8 到 255 位，只含字母、数字、`_`、`-`，不能有首尾空白。响应里只有 `token_set` |
| `clear_token` | 布尔 | 可选，默认 false。true 时删掉本组令牌 |

三者都没提供（没有仓库、没有令牌、也没有 `clear_token: true`）时：`422` `invalid_github_config`，说明「请提供仓库名或令牌」。同时给出 `token` 和 `clear_token: true`：`422` `invalid_github_token`，说明「不能同时设置和清除令牌」。

仓库名必须是单个 `owner/name`，不能带空格、协议、主机名或第二道斜线。不合法：`422` `invalid_repo`，说明「仓库名必须是 owner/name，例如 octocat/Hello-World」。令牌形状不对：`422` `invalid_github_token`，说明「GitHub 令牌不正确」。

每次成功保存都会按当前令牌重写 `status` 和 `status_message`。有本组令牌或全局令牌时写成 null；有仓库但两种令牌都没有时写成 `no_token`。改仓库会删掉已保存的动态、条件请求用的 ETag、`last_polled_at` 和保存的剩余次数。已经写进任务变更记录的 `github_linked` 会留下。只改令牌不会删动态，也不会清 `last_polled_at`，但会清掉保存的剩余次数。仓库和令牌都没有变化时，只重写 `status` 和 `status_message`。还没有任何配置时，只发 `clear_token: true` 不会创建记录，返回空配置。

### `GET /api/groups/{gid}/github/events`

本组学生或教职角色。`200`，响应 `{ "events": [ ... ] }`，按发生时间从新到旧。

查询参数 `limit` 默认 50，范围 1 到 100。

`task_id` 来自提交说明或 PR 标题前 8000 个字符里的 `T-<任务号>`，并且该任务要在本组存在。Issue 的标题不参与关联。一条动态只记下第一个对得上的任务号；每个对得上的任务都会多一条 `github_linked` 变更。关联发生在定时查询里，不是在这个 GET 里。查询写完后，调度器会对每个被关联的任务广播 `task.updated`，`data` 仍是不含 `activity` 的任务对象。没有单独的 GitHub 事件名。

## 10. 总览

### `GET /api/overview`

`admin`、`teacher`、`ta`。`200`。学生是 `403` `forbidden`，说明「无权执行此操作」。

响应 `{ "groups": [ ... ] }`，含已归档的小组，按创建时间排序。这里没有聊天正文、报告正文、文件名、文件内容、邀请码或任何密钥。

每个小组：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 字符串 | |
| `name` | 字符串 | |
| `archived` | 布尔 | |
| `member_count` | 整数 | |
| `tasks` | 对象 | `todo`、`doing`、`done` 三个计数 |
| `overdue_count` | 整数 | 未完成、有截止时间，且截止时间不晚于当前时刻的任务数 |
| `last_activity_at` | 字符串或 null | 聊天、任务、变更、报告、文件里最晚的时间。GitHub 动态不计入 |
| `latest_weekly_report` | 对象或 null | 只有最新周报的 `id` 和 `created_at` |
| `github` | 对象 | `repo`、`latest_event_at`、`recent_events`。最近最多 5 条，每条是 `kind`、`title`、`occurred_at`、`task_id`。标题最长 120 个字符，更长时保留前 119 个并加上省略号 |
| `daily_token_limit` | 整数或 null | 保存的覆盖值，不是折算后的默认值 |
| `usage_today` | 整数 | 业务时区今天的 prompt 与 completion 之和 |
| `usage_total` | 整数 | 累计 |

## 11. 管理

以下接口仅 `admin`。其他人是 `403` `forbidden`，说明「无权执行此操作」。学生注册不走这里。

### `POST /api/admin/users`

`201`，响应 `{ "user": { ... } }`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `username` | 字符串 | 同注册 |
| `password` | 字符串 | 只写不读。规则同注册 |
| `display_name` | 字符串 | 同注册 |
| `role` | 字符串 | 只能是 `admin`、`teacher`、`ta` |

| 状态 | code | 说明 |
|---|---|---|
| 422 | `invalid_username` | 用户名不合法 |
| 422 | `password_too_short` / `invalid_password` | 口令不合法 |
| 422 | `invalid_display_name` | 显示名不合法 |
| 422 | `invalid_role` | 角色不对。传 `student` 时说明是「只能创建教职账号（admin、teacher、ta）」 |
| 422 | `username_taken` | 用户名已被使用 |

### `GET /api/admin/users`

`200`，响应 `{ "users": [ ... ] }`，按 id 升序，没有分页。

### `PATCH /api/admin/users/{id}`

`200`，响应 `{ "user": { ... } }`。字段都可选，至少要有一个：`disabled`（布尔）、`role`（四种角色之一，这里可以把人改成 `student`）、`password`（只写不读。重置口令，不需要当前口令）、`display_name`。

禁用账号后，旧会话还在，但 HTTP 会返回 `account_disabled`，WebSocket 会在检查时以「账号已被禁用」关掉。重新启用，或重置口令，会删掉该用户的全部会话。把学生改成教职角色会删掉他的全部小组成员关系，对应的 WebSocket 会因「已不在该小组」关掉。

| 状态 | code | 说明 |
|---|---|---|
| 404 | `not_found` | 用户不存在 |
| 422 | `validation_error` | 没有可更新的字段，或 `disabled` 不是布尔值 |
| 422 | `cannot_disable_self` | 不能禁用自己的账号 |
| 422 | `cannot_change_own_role` | 不能修改自己的角色 |
| 422 | `last_admin` | 必须保留至少一个可用的管理员 |
| 422 | `invalid_role` | 角色必须是 admin、teacher、ta 或 student 之一 |
| 422 | `invalid_display_name` | 显示名不合法 |
| 422 | `password_too_short` | 口令至少需要 8 位 |

### `PATCH /api/admin/groups/{gid}`

`200`，小组详情，带 `members` 和 `invite_code`。这不是改名或归档的接口。

请求必须带 `daily_token_limit`：正整数，最大 2000000000；或 `null`，表示改回进程默认值。响应里的这个字段是保存的覆盖值。

| 状态 | code | 说明 |
|---|---|---|
| 404 | `not_found` | 小组不存在 |
| 422 | `validation_error` | 缺少字段，或值不是正整数或 null |

### `GET /api/admin/llm`

`200`。读取当前生效的模型接口。密钥不会出现在响应里。响应带 `Cache-Control: no-store`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `base_url` | 字符串 | 已保存的接口地址。空字符串表示未设置 |
| `model` | 字符串 | 已保存的模型名。空字符串表示未设置 |
| `provider` | 字符串 | 提供方。空字符串表示不套用内置默认。目前只接受空字符串或 `deepseek` |
| `api_key_set` | 布尔 | 是否已经保存密钥。响应里没有密钥本身 |
| `configured` | 布尔 | 能否调用模型。密钥必须已经设置。地址和模型名要么已经设置，要么能由 `deepseek` 的默认值补上。没有密钥时为 false |

`provider` 为 `deepseek` 且 `base_url`、`model` 为空时，实际请求使用 `https://api.deepseek.com` 和 `deepseek-chat`（支持工具调用）。不要改用 `deepseek-reasoner`。显式填写的地址和模型名优先于这两个默认值。响应仍返回保存下来的空字符串，不把默认值写回这两个字段。密钥没有默认值，要从 DeepSeek 控制台创建后写入 `HARNESS_LLM_API_KEY`，或用下面的 `PATCH` 保存。

管理员保存过的值（含 `provider`）会盖过环境变量，并在重启后仍然生效。`check-llm` 也会先读这些保存值。整站备份的 `common.db` 里包含密钥；小组导出的压缩包里没有。

### `PATCH /api/admin/llm`

`200`，响应和 `GET` 相同。只提交要改的字段。

| 字段 | 类型 | 说明 |
|---|---|---|
| `base_url` | 字符串或省略 | 以 `http://` 或 `https://` 开头。空字符串表示清除地址 |
| `model` | 字符串或省略 | 模型名。空字符串表示清除 |
| `provider` | 字符串或省略 | 空字符串或 `deepseek`。空字符串表示清除提供方。省略则不改 |
| `api_key` | 字符串或省略 | 只写不读。新密钥。省略则保留原来的密钥。响应里只有 `api_key_set` |
| `clear_api_key` | 布尔 | `true` 时清除密钥。不能和 `api_key` 一起提交 |

| 状态 | code | 说明 |
|---|---|---|
| 422 | `validation_error` | 没有可更新的字段，或同时提交了新密钥和清除 |
| 422 | `invalid_base_url` | 接口地址不正确 |
| 422 | `invalid_model` | 模型名不正确 |
| 422 | `invalid_provider` | 提供方不是空字符串或 `deepseek` |
| 422 | `invalid_api_key` | 密钥为空或含空白 |

老师、助教和学生调用这两个接口都是 `403` `forbidden`。

### `GET /api/admin/usage`

`200`。

| 查询参数 | 说明 |
|---|---|
| `group_id` | 可选。不传则返回全部小组。空字符串是 `422` `validation_error`。小组不存在是 `404` |

响应：

| 字段 | 类型 | 说明 |
|---|---|---|
| `records` | 数组 | 用量记录，从新到旧，最多 5000 条 |
| `usage_today` | 整数 | 业务时区今天的合计。不受 5000 条截断影响 |
| `usage_total` | 整数 | 全部合计 |

### `GET /api/admin/groups/{gid}/export`

`200` 时正文是 ZIP，不是 JSON。媒体类型 `application/zip`，附件名为 `{group_id}.zip`，带 `Cache-Control: no-store` 和 `nosniff`。

包内是该组的 `group.db` 和 `files/` 下的磁盘文件名。不含公共库，因此没有口令哈希和会话。导出前会清掉小组 GitHub 令牌。小组不存在：`404`，JSON。

### `DELETE /api/admin/groups/{gid}`

`200`，响应 `{ "ok": true }`。删掉小组行、成员关系、用量记录和该组目录，并关掉成员的 WebSocket。小组不存在：`404`。磁盘清理失败时可能是 `500` `internal_error`，说明「删除小组文件失败」。这时小组行已经不在了。

## 12. 其他 HTTP

### `GET /api/health`

任何人。`200`，响应 `{ "status": "ok" }`。不检查数据库，也不要求登录。

### `GET /dev`

任何人。返回测试页的 HTML，带 `Cache-Control: no-store`。页面用来登录、选组、看聊天和任务。它不是课程前端，本服务也不托管前端的构建产物。

### `GET /docs`、`GET /docs/oauth2-redirect`、`GET /redoc`、`GET /openapi.json`

任何人。这四个地址同时接受 `HEAD`。`/docs` 是 Swagger 页面，`/docs/oauth2-redirect` 是它的 OAuth 跳转页，`/redoc` 是另一份说明页，`/openapi.json` 是自动生成的路由摘要。不检查登录。字段和错误代码以本文为准。

## 13. WebSocket

地址：`/ws/groups/{gid}`。

令牌不放在 URL 里。查询参数会被忽略。连接接受之后，客户端要在 10 秒内发送第一条文本消息：

```json
{"type": "auth", "token": "<登录或注册得到的令牌>"}
```

这条文本最长 4096 字节。令牌是非空字符串，最长 512。只有本组学生能通过。教职角色即使用户令牌有效，也会被拒绝，因为他们不能读聊天。

成功时，服务端发出的第一条消息是：

```json
{"type": "ready", "last_message_id": 0}
```

`last_message_id` 是当时最后一条消息的 id；组里还没有消息时是 `0`。之后才是事件。断线期间可以用 HTTP `GET /api/groups/{gid}/messages?after_id=<已看到的id>` 补拉。`after_id=0` 表示从第一条开始。

之后客户端可以发：

```json
{"type": "ping"}
```

服务端先再检查一遍会话和成员身份，通过后回复：

```json
{"type": "pong"}
```

`pong` 没有 `data`。认证之后，除了 `ping` 以外的 JSON 都会被忽略，包括再发一次 `auth`，以及 JSON 数组、字符串和数字。非文本帧、超过 4096 字节的文本、以及不是 JSON 的文本，都会关掉连接。发消息、改任务不要走这条套接字。

事件只发给已经通过该小组认证的连接，形状是：

```json
{"type": "<事件名>", "data": {}}
```

| 事件名 | `data` | 何时出现 |
|---|---|---|
| `message.created` | 消息对象 | 用户发言、助手或系统发言、上传文件时的那条系统消息、定时提醒、定时周报附带的消息 |
| `task.created` | 任务对象，无 `activity` | 任务被创建，且调用方选择了广播 |
| `task.updated` | 任务对象，无 `activity` | 任务内容或状态确实变了。GitHub 查询把提交或 PR 关联到任务时也会发；那时任务字段可能没变，新的 `github_linked` 要重新 GET 任务才能看到 |
| `task.deleted` | 删除前的任务对象，无 `activity` | 任务被删除 |
| `file.uploaded` | 文件对象 | 上传成功。同一时刻的系统消息是前一条 `message.created` |
| `file.deleted` | 被删除的文件对象 | 删除成功。没有配套的聊天消息 |
| `report.created` | 报告对象 | 有人触发生成，或定时周报写好了 |
| `assistant.status` | `{ "phase": "started" \| "finished" \| "failed" }` | 一次助手运行开始，以及结束。没配模型、或当天用量用尽时，阶段仍是 `finished`，并另有一条聊天消息。运行失败或超时是 `failed`，并有一条系统消息：「助手这次没有完成回复，请稍后再试。」用量用尽的那条是：「本组今天的助手用量已经达到上限，请明天再试。」 |
| `member.joined` | 当前不会发送 | 名字保留着。加入小组不会推这个事件。移出成员或成员自己退出会直接关掉他的连接 |

一个连接的发送队列最多 256 条。塞满后服务端会关掉这条慢连接，客户端应重连并用 `after_id` 补拉。

服务端默认每 5 秒再查一次会话，发 `ping` 时也会查。会话没了、过期了、账号被禁用，或用户不再是该组学生时，连接会被关掉。退出登录会立刻关掉使用该令牌的连接。定时复查如果抛错，只记日志，不断开。发 `ping` 时复查抛错，才会以 1011 关掉。

关闭码：

| 码 | 说明 | 何时 |
|---|---|---|
| 4401 | 未登录或登录已失效 | 令牌无效、认证消息不是 `auth`、令牌为空或过长、认证 JSON 无法解析。初次认证时账号已禁用也用这句 |
| 4401 | 认证超时 | 10 秒内没有发出认证消息 |
| 4401 | 登录已失效 | 退出登录、会话被删、会话过期 |
| 4401 | 账号已被禁用 | 连接建立之后账号被禁用 |
| 4403 | 无权访问该小组的聊天 | 认证时不是该组学生，包括教职角色 |
| 4403 | 已不在该小组 | 被移出、自己退出、成员关系没了，或角色不再能读聊天 |
| 4404 | 小组不存在 | `gid` 没有对应小组 |
| 4400 | 认证消息不正确 | 认证帧不是文本，或长于 4096 字节 |
| 4400 | 无法识别的消息 | 认证之后收到非文本帧 |
| 4400 | 消息过长 | 认证之后的文本长于 4096 字节 |
| 4400 | 消息不是 JSON | 认证之后的文本不是 JSON |
| 1001 | 服务器正在关闭 | 进程正在退出 |
| 1013 | 连接发送过慢 | 待发送队列已满 |
| 1011 | 服务器内部错误 | 认证过程出错，或客户端发 `ping` 时复查会话出错。定时复查抛错不断开 |

客户端自己断开时，服务端不再发关闭帧。

## 14. 错误代码

下表是 HTTP 接口会返回的 `code`。WebSocket 用第 13 节的关闭码，没有 JSON 错误体。命令行不返回这张表里的 JSON，失败时把中文说明写到标准错误，见第 15 节。同一代码在不同接口上的说明，以该接口一节为准。

| code | 状态 | 何时 |
|---|---|---|
| `unauthorized` | 401 | 未登录或登录已失效 |
| `invalid_credentials` | 401 | 用户名或口令不正确；邮箱登录时是「邮箱或口令不正确」 |
| `account_disabled` | 401 | 账号已被禁用 |
| `site_unconfigured` | 503 | 还没有接上网站账号（`HARNESS_SITE_ORIGIN` 为空） |
| `site_unavailable` | 503 | 网站账号暂时连不上 |
| `forbidden` | 403 | 无权执行此操作、无权访问该小组、无权修改该小组、只有学生可以加入小组，或只有本组学生可以退出小组 |
| `member_task_edit_disabled` | 403 | 当前不允许组员直接增删改任务 |
| `not_found` | 404 | 路径或具体资源不存在 |
| `method_not_allowed` | 405 | 请求方法不被允许 |
| `payload_too_large` | 413 | `Content-Length` 超过请求上限 |
| `validation_error` | 422 | 参数形状不对，或没有可更新的字段 |
| `invalid_username` | 422 | 用户名不合法 |
| `password_too_short` | 422 | 口令至少需要 8 位 |
| `invalid_password` | 422 | 口令含空字符或过长 |
| `invalid_display_name` | 422 | 显示名不合法 |
| `invalid_github_login` | 422 | GitHub 用户名不正确 |
| `invalid_role` | 422 | 角色不合法 |
| `username_taken` | 422 | 用户名已被使用 |
| `invalid_invite_code` | 422 | 邀请码不正确 |
| `group_archived` | 422 | 小组已归档，无法加入 |
| `already_member` | 422 | 已经是该小组成员 |
| `invalid_group_name` | 422 | 小组名称不合法 |
| `current_password_required` | 422 | 修改口令需要提供当前口令 |
| `invalid_current_password` | 422 | 当前口令不正确 |
| `cannot_disable_self` | 422 | 不能禁用自己的账号 |
| `cannot_change_own_role` | 422 | 不能修改自己的角色 |
| `last_admin` | 422 | 必须保留至少一个可用的管理员 |
| `conflicting_cursors` | 422 | `before_id` 和 `after_id` 不能同时使用 |
| `invalid_content` | 422 | 消息内容不合法 |
| `invalid_mention` | 422 | 提及的用户不合法 |
| `invalid_title` | 422 | 任务标题不合法 |
| `invalid_description` | 422 | 任务说明不合法 |
| `invalid_status` | 422 | 状态必须是 todo、doing 或 done |
| `invalid_assignee` | 422 | 负责人必须是本组学生 |
| `invalid_filename` | 422 | 文件名不合法 |
| `unsupported_file_type` | 422 | 扩展名不在白名单 |
| `file_type_mismatch` | 422 | 文件内容和扩展名不一致 |
| `file_too_large` | 422 | 文件超过大小上限 |
| `invalid_report_kind` | 422 | 报告类型不合法 |
| `invalid_period` | 422 | 结束时间不晚于开始，或跨度超过 120 天。时间字符串本身不合法时是 `validation_error` |
| `model_not_configured` | 422 | 还没配好模型，不能生成报告 |
| `invalid_provider` | 422 | 模型提供方不是空字符串或 `deepseek` |
| `weekly_report_exists` | 422 | 这一周的周报已经有了 |
| `report_failed` | 422 | 报告这次没有生成 |
| `invalid_repo` | 422 | 仓库名必须是 owner/name |
| `invalid_github_token` | 422 | 令牌不合法，或同时设置和清除 |
| `invalid_github_config` | 422 | 没有提供仓库名或令牌 |
| `rate_limited` | 429 | 登录失败次数过多 |
| `quota_exceeded` | 429 | 本组今天的模型用量已经达到上限 |
| `internal_error` | 500 | 服务器内部错误 |
| `http_error` | 其他 | 没有单独对应的 HTTP 状态 |

## 15. 命令行

入口是 `python -m harness`。子命令只有 `serve`、`create-admin`、`check-llm`、`backup`。`-h` 打印用法。未知子命令退出码是 2。四个命令都会先读环境变量和当前目录的 `.env`。配置无效时退出码是 1，标准错误以「配置无效：」开头，不打印密钥。

### `serve`

```text
python -m harness serve [--host HOST] [--port PORT]
```

启动 HTTP 和 WebSocket，直到进程结束。`--host` 和 `--port` 省略时用配置，默认 `127.0.0.1` 和 `8000`（`HARNESS_HOST`、`HARNESS_PORT`）。`--host` 去掉空白后不能为空，否则退出码 1，说明是「监听地址不能为空」。`--port` 必须在 1 到 65535 之间，否则退出码 1，说明是「端口必须在 1 到 65535 之间」。SQLite 线程安全级别不是 3 时，启动前退出码 1，说明写到标准错误。进程正常停下时退出码是 0。

### `create-admin`

```text
python -m harness create-admin [--username USERNAME] [--password PASSWORD] [--display-name DISPLAY_NAME]
```

创建一个角色固定为 `admin` 的账号。不能用来创建学生。

| 输入 | 来源 |
|---|---|
| 用户名 | `--username`，否则 `HARNESS_ADMIN_USERNAME`。都没有则退出码 1 |
| 口令 | `--password`，否则 `HARNESS_ADMIN_PASSWORD`。都没有则在终端提示「口令:」，不回显。提示被中断或得到空口令时退出码 1 |
| 显示名 | `--display-name`，否则 `HARNESS_ADMIN_DISPLAY_NAME`。都没有则用用户名 |

口令只作为输入，不会打印。用户名、口令、显示名的校验和注册接口相同。成功时标准输出是「已创建管理员 {username}」，退出码 0。用户名已存在或其他校验失败时，退出码 1，标准错误是对应的中文说明。

### `check-llm`

```text
python -m harness check-llm
```

先套用 `common.db` 的 `runtime_config`（盖过环境变量和 `.env`），再在提供方为 `deepseek` 且地址或模型名为空时补上 `https://api.deepseek.com` 和 `deepseek-chat`，然后检查还缺什么。密钥不会被默认补上，也不会打印。还缺配置时不会访问网络。数据库文件还不存在时，当作没有保存过配置。`HARNESS_LLM_PROVIDER` 不是空也不是 `deepseek` 时，启动配置阶段就失败，退出码 1，标准错误以「配置无效：」开头。

| 结果 | 退出码 | 输出 |
|---|---|---|
| 有效地址、密钥、模型名都有，并且模型发起了工具调用 | 0 | 「模型接口可用。」、实际使用的接口地址、模型名、「工具调用：已确认」 |
| 还缺配置 | 1 | 标准错误列出缺少的 `HARNESS_LLM_BASE_URL`、`HARNESS_LLM_API_KEY` 或 `HARNESS_LLM_MODEL`。`deepseek` 已经补上的地址和模型名不会被列成缺少 |
| 调用失败 | 1 | 「模型调用失败。请检查接口地址、密钥和模型名。」能看出 HTTP 状态时写成「模型调用失败（HTTP {状态}）。…」 |
| 模型没有发起工具调用 | 1 | 「模型没有发起工具调用。请确认这个模型支持工具调用。」 |

### `backup`

```text
python -m harness backup <target>
```

把公共库、每个小组库和上传文件备份到 `target`。相对路径按当前工作目录解析。目标必须是空目录，或者还不存在、但其上级目录存在。不能是数据目录本身，也不能位于数据目录里面。

成功时退出码 0，标准输出是「已备份 {小组数} 个小组到 {目录}」。目录内容：

| 路径 | 内容 |
|---|---|
| `common.db` | 公共库快照。含口令哈希、会话哈希，以及已保存的模型密钥。命令不打印这些值 |
| `groups/<小组 id>/group.db` | 该组数据库。小组 GitHub 令牌会留下。这和 `GET /api/admin/groups/{gid}/export` 不同，那个压缩包会清掉令牌，也不含公共库 |
| `groups/<小组 id>/files/` | 该组上传的普通文件。不复制以点开头的文件，也不复制符号链接 |

失败时退出码 1，说明写到标准错误。目标为空、不是目录、不是空的、上级不存在，或位于数据目录内时，说明分别是「请提供目标目录」「目标路径已存在但不是目录」「目标目录不是空的，已取消备份」「目标目录的上级不存在」「不能把备份写进数据目录」。数据库复制失败时是「数据库备份失败」或「数据库备份未通过完整性检查」。无法写目录时是「备份失败：无法写入目标目录」。写入中途失败会尽量把目标恢复成调用前的样子：这次新建的目录会删掉，原先的空目录会再清空。

