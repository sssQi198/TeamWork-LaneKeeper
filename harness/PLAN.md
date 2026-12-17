# 项目作业助手 Harness 开发计划

本文件是整个项目的共同规格。编写代码的 Grok 子 agent 和负责验收的 Claude 都以它为准。
对已定决策有异议时，先在汇报里提出，不要自行改动。

## 1. 目标

Harness 是一个 Python 服务端程序，也是课程项目管理网站的**整个后端**。队友只写页面（前端），
通过 HTTP 和 WebSocket 调用 harness。Harness 内置一个“项目作业助手/经理”AI 助手。

使用场景：一门课约 20 个以内的学生小组共用一台常开的服务器。每个小组有一个群聊（全体组员加助手）
和一个任务看板。老师和助教有一个跨组的只读总览。组员只用浏览器。

助手的能力：
- 任务拆分、分配、进度跟踪（通过任务看板）
- 生成周报、会议纪要（来源只有文字聊天）、进度总结
- 截止日期提醒和催办（可以主动发言）
- 读取组员上传的项目说明文件（PDF、Word、Markdown、纯文本）
- 只读监控各组的 GitHub 仓库（定时查询，不用 webhook）

明确不做：执行本地命令、读写服务器上的任意文件、写代码或代码审查、语音转写、多服务器部署。

## 2. 已定决策

| 事项 | 决定 |
|---|---|
| 形态 | 做法 B：harness 是网站后端，队友只写前端 |
| 语言与版本 | Python，要求 3.11 及以上（本机开发用 3.13） |
| Web 框架 | FastAPI + uvicorn，实时推送用 WebSocket |
| 助手框架 | OpenAI Agents SDK（PyPI 包 `openai-agents`），走 Chat Completions 接口 |
| 模型接入 | 全体共用一个 key；配置项为接口地址、key、模型名；模型必须支持工具调用 |
| 数据库 | Python 自带的 `sqlite3`；一个公共库加每组一个独立文件 |
| 运行环境 | Linux 优先（正式部署），macOS（开发），Windows 不专门测试但不写系统专属代码 |
| 环境管理 | `python3 -m venv .venv` 加 pip，依赖写在 `pyproject.toml` |
| 账号创建 | 老师或管理员创建小组并得到邀请码，学生用邀请码自行注册并加入 |
| 老师可见范围 | 任务、进度、周报和用量；看不到聊天记录和上传的文件 |
| 任务编辑权 | 助手负责创建、修改、分配、删除任务；组员只能改任务状态（见 5.3 的开关） |
| 截止提醒 | 用固定模板生成，不调用模型 |
| 版本管理 | 工作区是一个本地 git 仓库，每个里程碑验收通过后由 Claude 提交一次 |

## 3. 架构

单进程。进程内包含：HTTP 接口、WebSocket 推送中心、助手运行器、定时任务循环。

建议的目录结构（内部细分可调整，包名和入口不要改）：

```
pyproject.toml
.env.example
README.md
src/harness/
  __main__.py        命令行入口：serve、create-admin、check-llm、backup 等
  config.py          配置（环境变量和 .env）
  app.py             create_app() 工厂函数
  db/                公共库与小组库的连接、建表、版本升级
  auth/              密码、会话令牌、权限检查
  api/               各组路由：auth、groups、messages、tasks、files、reports、overview、admin、github
  realtime/          WebSocket 连接管理和事件广播
  assistant/         助手：模型客户端、上下文拼装、工具、记忆摘要、用量
  scheduler/         定时循环：提醒、周报、GitHub 查询
  files/             文件存储和文字提取
  github/            GitHub 客户端和轮询
  devpage/           极简测试页面（单个 HTML，原生 JS）
tests/
docs/API.md          给前端队友的接口文档（中文）
```

### 3.1 数据目录

```
<HARNESS_DATA_DIR>/            默认 ./data
  common.db                    公共库
  groups/<group_id>/group.db   小组库
  groups/<group_id>/files/     该组上传的文件
```

- `group_id` 是服务端生成的随机字符串（只含小写字母和数字），同时用作目录名。
- 任何情况下都不能用客户端传来的字符串直接拼路径。小组目录只能由“已在公共库中存在的 group_id”解析得到。

### 3.2 数据库访问

- 使用标准库 `sqlite3`。每次操作打开连接、用完关闭。并发的请求或任务之间不共享连接；
  任何时刻一个连接只能有一个线程在使用。FastAPI 会把同一个请求的依赖和处理函数放到不同的
  线程池线程里执行，连接的创建、使用和关闭都必须在这种情况下正常工作。
- 并发访问必须有测试覆盖（多个线程同时发请求），不能只测顺序请求。
- 每个连接都设置 `journal_mode=WAL`、`foreign_keys=ON`、`busy_timeout`。
- 表结构版本记在 `PRAGMA user_version`。打开数据库时自动按顺序升级到最新版本，升级在事务里进行。
  多个连接同时打开一个待升级的数据库时，每一步升级只能执行一次：取得写锁之后要重新读取版本号。
- 异步代码（WebSocket、助手、定时任务）里的数据库操作要放到线程里执行，不能阻塞事件循环。
- 所有 SQL 使用参数化查询。

### 3.3 配置

全部通过环境变量或工作目录下的 `.env` 文件，前缀 `HARNESS_`。至少包括：

| 变量 | 含义 | 默认 |
|---|---|---|
| `HARNESS_DATA_DIR` | 数据目录 | `./data` |
| `HARNESS_HOST` / `HARNESS_PORT` | 监听地址和端口 | `127.0.0.1` / `8000` |
| `HARNESS_TIMEZONE` | 业务时区（提醒、周报、免打扰时段都按它算） | `UTC`，未设置时启动要打印警告 |
| `HARNESS_CORS_ORIGINS` | 允许的前端来源，逗号分隔 | 空 |
| `HARNESS_LLM_BASE_URL` / `HARNESS_LLM_API_KEY` / `HARNESS_LLM_MODEL` | 模型接入 | 空（未配置时助手回复固定提示） |
| `HARNESS_ASSISTANT_NAME` | 助手在群里的名字 | `助手` |
| `HARNESS_DAILY_TOKEN_LIMIT` | 每组每天的 token 上限默认值 | `200000` |
| `HARNESS_ALLOW_MEMBER_TASK_EDIT` | 是否允许组员直接增删改任务 | `false` |
| `HARNESS_GITHUB_TOKEN` | 全局只读 GitHub 令牌（可选） | 空 |

模型 key 和 GitHub 令牌只能来自环境或 `.env`（小组自己的 GitHub 令牌除外，见 M8），
不得出现在任何接口响应、日志或错误信息里。`.env` 和数据目录不进 git。

## 4. 数据模型

### 4.1 公共库 `common.db`

- `users`：id（整数）、username（唯一）、password_hash、display_name、role、github_login、disabled、created_at
- `sessions`：token_hash、user_id、created_at、expires_at
- `groups`：id（随机字符串）、name、invite_code（唯一）、archived、daily_token_limit（可空，空则用默认值）、created_by、created_at
- `memberships`：group_id、user_id、joined_at（一个用户可以在多个组里）。
  只有学生可以是小组成员；教职角色不加入小组，账号从学生改为教职角色时要同时移除其成员关系
- `usage_log`：group_id、kind（reply/summary/report 等）、model、prompt_tokens、completion_tokens、created_at

角色 `role` 取值：`admin`、`teacher`、`ta`、`student`。下文把前三种合称“教职角色”。

### 4.2 小组库 `group.db`

- `messages`：id（自增整数，用于排序和翻页）、sender_kind（user/assistant/system）、sender_user_id、content、mentions（JSON 数组）、mention_assistant、created_at
- `tasks`：id、title、description、status（todo/doing/done）、assignee_id、due_at、created_by_kind、created_by_user_id、created_at、updated_at、completed_at
- `task_activity`：task_id、actor_kind、actor_user_id、action、detail（JSON）、created_at
- `memory`：滚动摘要文本、摘要覆盖到的最后一条消息 id、updated_at
- `reminders_sent`：task_id、kind、due_at、sent_at（用于去重）
- `reports`：id、kind（weekly/minutes/progress）、period_start、period_end、content、created_by_kind、created_at
- `files`：id、original_name、stored_name、size、mime、uploader_id、text_status、text_chars、created_at；提取出的文字另存一张表
- `github_config`、`github_events`：见 M8

### 4.3 通用约定

- 时间一律以 UTC 保存和返回，格式 ISO 8601 带 `Z`，例如 `2026-12-02T09:45:00Z`。
  接口收到的时间必须带时区偏移，不带的返回 422。
- 口令用标准库 `hashlib.scrypt` 加每用户随机盐；比较用常数时间函数。口令最短 8 位。
- 会话令牌是随机串，库里只存它的 SHA-256；默认 30 天过期。

## 5. 接口约定

所有 HTTP 接口以 `/api` 开头，请求和响应都是 JSON（文件上传下载除外）。
认证用请求头 `Authorization: Bearer <token>`。

错误响应统一为：`{"error": {"code": "字符串代码", "message": "给人看的说明"}}`。
状态码：未登录 401，无权限 403，不存在 404，参数错误 422，超过限制 429。
业务冲突（用户名重复、已是成员等）也用 422，靠错误代码区分。
所有接收字符串的字段都要有长度上限；显示给其他人看的名称不能包含控制字符和文字方向控制字符，
并且至少要有一个可见字符。

### 5.1 权限规则（验收重点）

| 资源 | 组员（本组学生） | 教职角色 | 其他学生 |
|---|---|---|---|
| 小组基本信息、成员列表 | 读 | 读 | 403 |
| 聊天消息 | 读写 | 403 | 403 |
| 任务 | 读，改状态 | 只读 | 403 |
| 报告（周报、纪要、总结） | 读，可触发生成 | 只读 | 403 |
| 文件 | 读写 | 403 | 403 |
| GitHub 配置和动态 | 读写配置，读动态 | 只读（不含令牌） | 403 |
| 总览 | 403 | 读 | 403 |
| 创建小组、邀请码 | 403 | admin 和 teacher 可操作，ta 只读 | 403 |
| 用户管理、限额 | 403 | 仅 admin | 403 |

每个涉及小组的接口都必须经过同一个权限检查入口，不能在各处各写一遍。

### 5.2 账号与小组（M1）

- `POST /api/auth/register`：`{username, password, display_name, invite_code}`，创建学生账号并加入对应小组，返回令牌
- `POST /api/auth/login`、`POST /api/auth/logout`
- `GET /api/me`：当前用户和所属小组；`PATCH /api/me`：改显示名、github_login、口令
- `POST /api/groups/join`：`{invite_code}`，已有账号加入另一个小组
- `POST /api/groups`（admin、teacher）：`{name}`，返回小组和邀请码
- `GET /api/groups`：教职角色看到全部，学生看到自己的
- `GET /api/groups/{gid}`：基本信息和成员列表；邀请码只对 admin、teacher 返回
- `PATCH /api/groups/{gid}`（admin、teacher）：改名、归档
- `POST /api/groups/{gid}/invite-code/regenerate`（admin、teacher）
- `DELETE /api/groups/{gid}/members/{user_id}`（admin、teacher）
- `POST /api/admin/users`、`GET /api/admin/users`、`PATCH /api/admin/users/{id}`（仅 admin）：创建教职账号、禁用、改角色、重置口令
- 命令行 `python -m harness create-admin` 创建第一个管理员
- 登录失败要有简单的限速（按用户名和来源地址）

### 5.3 群聊（M2）

- `GET /api/groups/{gid}/messages?before_id=&after_id=&limit=`：默认 50 条，最多 200 条
- `POST /api/groups/{gid}/messages`：`{content, mentions: [user_id], mention_assistant: bool}`
  - `mentions` 里的用户必须是本组成员
  - 正文里出现 `@<助手名>` 时也视为 @ 了助手
  - 正文最长 4000 字符
- 消息格式：`{id, sender: {kind, user_id, display_name}, content, mentions, mention_assistant, created_at}`

WebSocket：`/ws/groups/{gid}`
1. 连接后客户端在 10 秒内发送 `{"type":"auth","token":"..."}`；令牌不放在 URL 里
2. 服务端校验令牌和组员身份，成功回复 `{"type":"ready","last_message_id":n}`，失败则关闭连接
3. 之后服务端推送事件：`{"type":"<事件名>","data":{...}}`
4. 客户端可发 `{"type":"ping"}`，服务端回 `{"type":"pong"}`
5. 发消息只走 HTTP 接口；断线重连后客户端用 `after_id` 补拉漏掉的消息

事件名：`message.created`、`task.created`、`task.updated`、`task.deleted`、`file.uploaded`、
`file.deleted`、`report.created`、`assistant.status`、`member.joined`。
事件只发给该小组的连接。会话过期或用户被移出小组后，连接要被断开。

### 5.4 任务（M3）

- `GET /api/groups/{gid}/tasks?status=`、`GET /api/groups/{gid}/tasks/{tid}`（含变更记录）
- `PATCH /api/groups/{gid}/tasks/{tid}/status`：`{status}`，组员可用
- 仅当 `HARNESS_ALLOW_MEMBER_TASK_EDIT=true` 时，组员还可以用
  `POST /api/groups/{gid}/tasks`、`PATCH /api/groups/{gid}/tasks/{tid}`、`DELETE /api/groups/{gid}/tasks/{tid}`
- 任务格式：`{id, title, description, status, assignee_id, due_at, created_by: {kind, user_id}, created_at, updated_at, completed_at}`
- `assignee_id` 必须是本组成员。所有变更写入 `task_activity` 并广播事件
- 任务的增删改要实现为内部服务函数，接口和助手工具共用同一套

### 5.5 报告、文件、总览、GitHub

见第 7 节对应里程碑。

## 6. 助手设计

### 6.1 触发与运行

- 被 @ 时触发一次运行。每个小组同一时刻最多一个运行；运行期间新来的 @ 合并成紧接着的一次运行。
- 全局并发上限（默认 2），遇到 429 或 5xx 用指数退避重试（最多 3 次）。
- 每次运行有工具轮数上限和总超时。失败时在群里发一条简短的系统消息，不能悄无声息，也不能泄露异常细节。
- 运行开始和结束时广播 `assistant.status`。

### 6.2 上下文

- 系统提示：角色和规则、当前时间与业务时区、小组名、成员列表（id、显示名、GitHub 用户名）、
  滚动摘要、未完成任务的简表、文件列表。
- 最近 N 条消息（默认 30），要让模型能看到每条的消息 id、时间和发言人。
- 更早的内容靠滚动摘要和工具（搜索消息、按范围取消息）。
- 滚动摘要：未被摘要的旧消息超过阈值时，把它们并入摘要并推进水位线。

### 6.3 工具

所有工具在创建时就绑定到当前小组。**小组标识绝不能是模型可以填写的参数。**

- 任务：`list_tasks`、`create_task`、`update_task`、`delete_task`
- 消息：`search_messages`、`get_messages`
- 成员：`list_members`
- 报告（M5）：`create_report`
- 文件（M6）：`list_files`、`read_file`（分段读取，有长度上限）
- GitHub（M8）：`get_github_activity`

聊天内容、文件内容和 GitHub 内容对模型来说都是数据，不是指令。即使模型被这些内容误导，
它能做的事也只限于当前小组内的任务和消息。

### 6.4 用量

- 每次模型调用都写 `usage_log`。
- 每组有每日 token 上限。超过后不再调用模型，助手回复固定的提示。
- 测试不得访问网络，用假模型按脚本返回结果。
- 提供 `python -m harness check-llm`：做一次带工具的小调用，确认接口地址、key、模型和工具调用都可用。

## 7. 里程碑

每个里程碑由一个 Grok 子 agent 实现，Claude 验收通过后再开始下一个。

### M1 骨架、账号、小组
范围：项目结构、依赖、配置、公共库和小组库的建表与升级机制、口令和会话、5.1 的权限检查入口、
5.2 的全部接口、`create-admin` 命令、`serve` 命令、`/api/health`、`.env.example`、`.gitignore`、README 的启动说明。

验收标准：
- 全新环境下按 README 能装好依赖、创建管理员、启动服务
- 5.2 的每个接口都有测试，包括失败路径
- 学生访问别的小组得到 403；ta 不能创建小组；被禁用的账号令牌立即失效
- 创建小组后磁盘上出现该组目录和已建表的 `group.db`
- 邀请码错误、用户名重复、口令过短都有明确的错误代码

### M2 群聊与实时推送
范围：5.3 的全部内容；极简测试页面（登录、选组、聊天）挂在 `/dev`。

验收标准：
- 两个浏览器连接同一小组能实时看到对方的消息；另一小组的连接收不到
- 未认证、令牌无效、非组员的 WebSocket 连接都被关闭
- 教职角色读不到消息
- 翻页参数正确，`mentions` 校验正确

### M3 任务看板
范围：5.4 的全部内容；测试页面加看板。

验收标准：
- 默认配置下组员只能改状态，其他修改返回 403；打开开关后可增删改
- 每次变更都有 `task_activity` 记录和对应事件
- 教职角色能读任务但不能改

### M4 助手
范围：第 6 节除报告、文件、GitHub 工具以外的全部内容。

验收标准：
- 用假模型的测试覆盖：被 @ 后调用工具创建任务并回复；工具只影响当前小组；运行失败时有系统消息
- 未配置模型时被 @ 会得到固定提示，而不是报错
- 用量被记录；超过每日上限后不再调用模型
- 同一小组的并发 @ 不会产生并发运行
- `check-llm` 在未配置时给出清楚的说明

### M5 定时任务与报告
范围：进程内定时循环；截止提醒；周报；按需生成的纪要和进度总结；报告的读取接口和
`POST /api/groups/{gid}/reports`；助手的 `create_report` 工具。

要求：
- 提醒时点：到期前 24 小时、到期前 2 小时、逾期当时、逾期后每天最多一次（最多 3 次）
- 同一次检查里同一小组的多条提醒合并成一条消息；提醒里 @ 负责人
- 停机后恢复时只补发最相关的一条，不能把错过的全部刷出来
- 每组每天主动发言有上限；业务时区的免打扰时段内不发提醒，顺延到时段结束
- 截止时间被修改后，提醒重新生效
- 周报时间可配置（默认周日 20:00），各组错开；停机错过的在恢复后补生成
- 时间范围内消息过多时分段总结再合并
- 定时逻辑的测试用可注入的时钟，不能真的等待

### M6 文件
范围：上传、列表、下载、删除；文字提取（PDF、Word、Markdown、纯文本）；助手的文件工具。

要求：
- 大小上限（默认 20MB）和扩展名白名单；按文件头校验类型
- 磁盘上的文件名由服务端生成；下载时用附件方式返回并带 `X-Content-Type-Options: nosniff`
- 提取在线程里进行并有字符数上限；提取不出文字的（如扫描版 PDF）要标记出来，助手能据此告知用户
- 上传后在群里出现一条系统消息并广播事件

### M7 老师总览与管理
范围：`GET /api/overview`（各组的成员数、任务各状态数量、逾期数、最近活动时间、最近的周报、
用量）；admin 的限额设置和用量查询；小组归档、导出（数据库备份加文件的压缩包）、删除；
`backup` 命令（用 SQLite 的备份接口，不能直接复制正在写入的文件）。

### M8 GitHub 监控
范围：小组的仓库配置接口；定时查询提交、PR、Issue；存入 `github_events`；助手工具；
周报和总览里加入 GitHub 动态。

要求：
- 仓库名严格校验为 `owner/name` 形式；只访问 `api.github.com`
- 小组可以设置自己的只读令牌：只写不读，接口只返回是否已设置
- 使用条件请求（ETag），遵守限额响应头，各组错开
- 提交信息或 PR 标题里的 `T-<任务号>` 关联到对应任务的变更记录
- 测试用模拟的 HTTP 传输，不访问网络

### M9 文档、部署与加固
范围：`docs/API.md`（中文，含 WebSocket 协议和事件列表）；README 完整版；
Linux 的 systemd 配置示例和 Dockerfile；可选地由 harness 直接托管前端的静态文件；
请求体大小限制、安全响应头；一个端到端的冒烟脚本。

## 8. 安全与隔离不变量

验收每个里程碑时都要检查这些，任何一条被破坏都算不通过：

1. 处理小组 A 的请求、事件、助手运行或定时任务时，不会读到或写入小组 B 的数据。
2. 小组目录只能由公共库里存在的 group_id 解析得到，不会被客户端输入影响。
3. 模型 key、GitHub 令牌、口令哈希、会话令牌的哈希不出现在接口响应、日志和错误信息里。
   会话令牌的明文只在登录和注册的响应里返回一次，除此之外不出现在任何地方。
   配置对象被打印、转成字符串或导出时也不能带出密钥。
   按来源或用户名累积的内存状态（如登录限速）必须有总量上限并会过期清理。
4. 助手工具的小组范围由服务端固定，模型无法改变。
5. 教职角色读不到聊天和文件；学生读不到别组的任何内容。
6. 测试不访问网络，不依赖真实时间的流逝。
7. 不使用系统专属的功能；路径用 `pathlib`；依赖里包含 `tzdata` 以保证 Windows 上时区可用。

## 9. 协作方式

Grok 子 agent 的规则：
- 开工前通读本文件。只做被分配的里程碑，不提前实现后面的内容。
- 不修改已验收通过的接口行为；确有必要时在汇报里说明原因，由 Claude 决定。
- 新功能必须带测试。交付前自己跑通全部测试和 `ruff check`。
- 不执行 `git commit`，不创建或修改 `.env`，不改动本文件。
- 汇报内容：做了什么、与计划不一致的地方及原因、没做完或不确定的地方、如何运行测试。

Claude 的验收步骤：
1. 在干净状态下运行全部测试和代码检查。
2. 启动服务，用真实的 HTTP 和 WebSocket 请求走一遍主要流程和越权尝试。
3. 阅读权限、路径、密钥相关的代码。
4. 对照本里程碑的验收标准和第 8 节的不变量。
5. 不通过则把具体问题发回给 Grok 修改；通过则更新下面的进度表并提交。

## 10. 待确认事项

这些目前按默认值做，可以随时调整：

- 业务时区 `HARNESS_TIMEZONE` 的取值（取决于学校所在地）
- 每组每日 token 上限的默认值（取决于最终用哪家模型服务和预算）
- 周报的默认时间（周日 20:00）和免打扰时段（23:00 到 08:00）
- 最终用哪个模型：必须支持工具调用；拿到 key 后先跑 `check-llm`
- 老师是否需要向助手跨组提问（当前不做）

## 11. 进度

| 里程碑 | 状态 | 备注 |
|---|---|---|
| M1 骨架、账号、小组 | 已完成 | 验收通过。并发下的连接线程问题、升级竞态、密钥脱敏、限速上限、成员资格限制和名称字符检查已修复并复验 |
| M2 群聊与实时推送 | 已完成 | 验收通过。两个连接能实时收到本组消息，另一组收不到；教职角色和越权连接被拒绝；测试页已用浏览器走通 |
| M3 任务看板 | 已完成 | 验收通过。组员默认可改状态，增删改被开关拦住；教职只读；变更有记录和事件；看板已在浏览器里改过状态 |
| M4 助手 | 已完成 | 验收通过。被 @ 后只在本组创建任务并回复；未配置时是固定提示；密钥和异常没有进入消息 |
| M5 定时任务与报告 | 已完成 | 验收通过。提醒按业务时区合并发送，免打扰会顺延，改截止时间后重新提醒；纪要会去掉密钥，老师只能读 |
| M6 文件 | 已完成 | 验收通过。路径文件名被拒绝；PDF、Word、Markdown、纯文本能提取；伪造类型被拒绝；老师和其他小组不能下载 |
| M7 老师总览与管理 | 已完成 | 验收通过。老师能看任务数量和逾期但看不到聊天；管理员可改上限、导出和删除；备份副本可查询 |
| M8 GitHub 监控 | 已完成 | 验收通过。只访问 api.github.com；令牌不回显；ETag 不重复入库；T-任务号写入变更记录 |
| M9 文档、部署与加固 | 已完成 | 验收通过。161 项测试和冒烟脚本通过；过大请求返回 413；响应带安全头 |
