# Harness

课程项目管理网站的后端。前端通过 HTTP 和 WebSocket 调用本服务，包含账号、小组、群聊、任务、项目助手、定时提醒、报告、文件、教职总览和 GitHub 监控。

接口的字段、权限、错误代码和 WebSocket 协议见 [docs/API.md](docs/API.md)。进程起来之后也可以打开 <http://127.0.0.1:8000/docs> 看自动生成的路由摘要。字段和错误代码以 `docs/API.md` 为准。

## 环境

需要 Python 3.11 或更高版本。在项目根目录执行（路径中有空格时请保留引号）：

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Windows 上把 `.venv/bin` 换成 `.venv\Scripts`。生产环境可以不装开发依赖：`.venv/bin/pip install .`

## 配置

复制示例配置后按需修改。`.env` 不会进入 git，也不要放进容器镜像。

```bash
cp .env.example .env
```

至少建议设置业务时区，例如 `HARNESS_TIMEZONE=Asia/Shanghai`。未设置时服务仍会启动，业务时区按 UTC 处理，并在启动时打印警告。

全部配置项都使用 `HARNESS_` 前缀。环境变量优先于 `.env`。模型密钥和 GitHub 令牌不会出现在接口响应里。模型密钥也可以由管理员接口写入数据库，那份保存会盖过环境变量。管理员口令不要写进 `.env`。

| 变量 | 含义 | 默认 |
|---|---|---|
| `HARNESS_DATA_DIR` | 数据目录 | `./data` |
| `HARNESS_HOST` | 监听地址 | `127.0.0.1` |
| `HARNESS_PORT` | 监听端口 | `8000` |
| `HARNESS_TIMEZONE` | 业务时区。提醒、周报、免打扰和“今天”的用量都按它计算 | `UTC`（未设置时启动会警告） |
| `HARNESS_CORS_ORIGINS` | 允许的前端来源，逗号分隔。空表示不启用跨域 | 空 |
| `HARNESS_LLM_PROVIDER` | 可选提供方。空或 `deepseek`。为 `deepseek` 且地址、模型名为空时，用 `https://api.deepseek.com` 和 `deepseek-chat` | 空 |
| `HARNESS_LLM_BASE_URL` | 模型的 Chat Completions 地址。DeepSeek 留空时用上面的默认地址 | 空 |
| `HARNESS_LLM_API_KEY` | 模型密钥。DeepSeek 的密钥从控制台创建，没有默认值 | 空 |
| `HARNESS_LLM_MODEL` | 模型名。DeepSeek 留空时用 `deepseek-chat` | 空 |
| `HARNESS_ASSISTANT_NAME` | 助手在群里的显示名，1 到 32 个字符 | `助手` |
| `HARNESS_DAILY_TOKEN_LIMIT` | 每组每天 token 上限的默认值 | `200000` |
| `HARNESS_ALLOW_MEMBER_TASK_EDIT` | 是否允许组员直接增删改任务 | `false` |
| `HARNESS_GITHUB_TOKEN` | 全局只读 GitHub 令牌 | 空 |
| `HARNESS_GITHUB_POLL_INTERVAL_MINUTES` | GitHub 查询间隔（分钟），各组会错开 | `15` |
| `HARNESS_QUIET_START` | 免打扰开始，`HH:MM`，按业务时区，包含该时刻 | `23:00` |
| `HARNESS_QUIET_END` | 免打扰结束，`HH:MM`，不包含该时刻 | `08:00` |
| `HARNESS_WEEKLY_WEEKDAY` | 周报星期，0 是周一，6 是周日 | `6` |
| `HARNESS_WEEKLY_TIME` | 周报时刻，`HH:MM` | `20:00` |
| `HARNESS_WEEKLY_STAGGER_MINUTES` | 各组周报错开的分钟数 | `15` |
| `HARNESS_PROACTIVE_DAILY_LIMIT` | 每组每个业务日的主动发言上限 | `10` |
| `HARNESS_REPORT_CHUNK_MESSAGES` | 报告分段的消息条数 | `40` |
| `HARNESS_SCHEDULER_INTERVAL_SECONDS` | 定时检查间隔（秒） | `60` |
| `HARNESS_FILE_MAX_BYTES` | 单个上传文件的字节上限，最大 100MB | `20971520`（20MB） |
| `HARNESS_REQUEST_MAX_BYTES` | 整个 HTTP 请求的 `Content-Length` 上限，最大 110MB | `26214400`（25MB） |
| `HARNESS_FILE_TEXT_MAX_CHARS` | 单个文件保存的文字上限 | `100000` |

`HARNESS_REQUEST_MAX_BYTES` 只根据请求头 `Content-Length` 拒绝过大的请求，不会先把请求体读进内存。它应大于 `HARNESS_FILE_MAX_BYTES`，否则一个仍在文件上限之内的上传，也可能因为 multipart 的额外字节返回 413。没有 `Content-Length`，或者这个头不是非负整数时，不按这条规则拒绝；文件本身仍按 `HARNESS_FILE_MAX_BYTES` 在读取过程中截断。

登录失败次数按连接的直接来源地址累计，不读取 `X-Forwarded-For`。服务放在反向代理后面时，限速看到的是代理的地址。

## 创建管理员

第一个管理员只能由命令行创建。口令可以交互输入，也可以用参数或环境变量传入（脚本和测试用后两种，避免把口令写进 `.env`）：

```bash
.venv/bin/python -m harness create-admin --username admin --display-name 管理员
```

```bash
HARNESS_ADMIN_PASSWORD='至少8位的口令' \
  .venv/bin/python -m harness create-admin \
  --username admin --display-name 管理员
```

用户名也可用环境变量 `HARNESS_ADMIN_USERNAME`，显示名可用 `HARNESS_ADMIN_DISPLAY_NAME`。省略显示名时与用户名相同。用户名是 3 到 32 位小写字母、数字或下划线；口令至少 8 位。

## 启动

```bash
.venv/bin/python -m harness serve
```

默认监听 `127.0.0.1:8000`。换端口可以写在 `.env` 的 `HARNESS_PORT`，或临时指定：

```bash
.venv/bin/python -m harness serve --host 127.0.0.1 --port 8765
```

数据目录默认是项目下的 `./data`（可用 `HARNESS_DATA_DIR` 修改）。健康检查是 `GET /api/health`，它只表示进程在应答，不检查数据库。

群聊和任务的测试页在 <http://127.0.0.1:8000/dev>。这个页面不依赖构建工具。本服务不托管课程前端的构建产物。

调用需要登录的接口时，在请求头加入 `Authorization: Bearer <登录得到的令牌>`。错误响应的格式是：

```json
{"error": {"code": "错误代码", "message": "说明"}}
```

每个 HTTP 响应，以及 WebSocket 握手，都会带上 `X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer` 和 `X-Frame-Options: DENY`。

## 数据目录

```
<HARNESS_DATA_DIR>/
  common.db
  groups/<group_id>/group.db
  groups/<group_id>/files/
```

`group_id` 由服务端生成，是 16 位小写字母或数字。公共库里有口令哈希和会话哈希，整个数据目录不要公开。升级或迁移时保留这个目录。

## 备份

把公共库、每个小组库和各组已上传的文件复制到一个空目录。数据库用 SQLite 的备份接口，避免在写入时直接复制数据库文件。目标目录必须是空的，或者还不存在，并且不能放在数据目录里面。

```bash
.venv/bin/python -m harness backup /path/to/empty-dir
```

备份结果的布局和数据目录相同，里面同样有口令哈希和会话哈希。管理员接口导出的是单个小组的压缩包，不含公共库，小组自己的 GitHub 令牌会从那份导出里去掉。详见 [docs/API.md](docs/API.md) 的导出接口。

## 助手

在群里发送 `@助手`，或在发消息时把 `mention_assistant` 设为 true，会让项目助手阅读最近的聊天，并可以维护本组任务。模型还没配好时，助手会回复一句固定说明，接口本身不会因此报错。

助手使用 OpenAI 兼容的 Chat Completions。可以自己填地址和模型名，也可以把 `HARNESS_LLM_PROVIDER` 设为 `deepseek`。提供方是 `deepseek` 且地址、模型名为空时，地址用 `https://api.deepseek.com`，模型用 `deepseek-chat`（支持工具调用）。不要把默认模型改成 `deepseek-reasoner`，这个助手要调用工具。密钥没有默认值，需要到 DeepSeek 控制台创建后写入 `HARNESS_LLM_API_KEY`，或由管理员调用 `PATCH /api/admin/llm` 保存。显式填写的地址和模型名优先于上述默认值。管理员保存的值会盖过环境变量，重启后仍然生效。确认配置时运行：

```bash
.venv/bin/python -m harness check-llm
```

这项检查会先读取 `common.db` 里已保存的模型配置，再补上 DeepSeek 的默认地址和模型名，然后才判断缺什么。配置完整时会访问模型地址。还没配齐时只列出缺少的项并以非 0 退出，不会发网络请求。测试和下面的冒烟脚本也不会访问模型。密钥可以放在环境变量、`.env`，或由管理员接口保存。接口响应和命令输出都不会出现密钥。

## 文件

组员可以上传 PDF、Word（.docx）、Markdown 和纯文本。默认单个文件不超过 20MB，用 `HARNESS_FILE_MAX_BYTES` 调整。教职角色不能查看或下载这些文件。整个请求另有 `HARNESS_REQUEST_MAX_BYTES`（默认 25MB）。

## 部署

### systemd

示例单元是 `deploy/harness.service`。它以系统用户 `harness` 运行，代码目录是 `/opt/harness`，监听 `127.0.0.1:8000`，数据目录是 `/var/lib/harness`。模型密钥和 GitHub 令牌写在 `/etc/harness/harness.env`（权限 `0640`），不要写进单元文件。那个文件里不要再设置单元里已经有的变量，避免和 systemd 的覆盖顺序搅在一起。

```bash
sudo useradd --system --home-dir /opt/harness --create-home harness
sudo install -d -o harness -g harness /var/lib/harness
sudo install -d -o root -g harness -m 0750 /etc/harness
sudo install -o root -g harness -m 0640 /dev/null /etc/harness/harness.env
```

把项目放到 `/opt/harness`，在该目录创建虚拟环境并执行 `.venv/bin/pip install .`。然后：

```bash
sudo cp deploy/harness.service /etc/systemd/system/harness.service
sudo systemctl daemon-reload
sudo systemctl enable --now harness
```

创建管理员时用同一数据目录：

```bash
sudo -u harness \
  env HARNESS_DATA_DIR=/var/lib/harness HARNESS_TIMEZONE=Asia/Shanghai \
  HARNESS_ADMIN_PASSWORD='至少8位的口令' \
  /opt/harness/.venv/bin/python -m harness create-admin \
  --username admin --display-name 管理员
```

前面加反向代理时，让代理把请求转到 `127.0.0.1:8000`，并把浏览器来源写进 `HARNESS_CORS_ORIGINS`。需要直接监听所有网卡时，再把单元里的 `HARNESS_HOST` 改成 `0.0.0.0`。

备份示例：

```bash
sudo -u harness env HARNESS_DATA_DIR=/var/lib/harness \
  /opt/harness/.venv/bin/python -m harness backup /var/backups/harness-empty
```

### Docker

镜像使用官方 `python:3.12-slim`，以用户 `harness`（uid `10001`）运行 `python -m harness serve`。构建上下文不要把 `.env`、密钥或数据目录打进镜像；仓库根目录的 `.dockerignore` 会排除它们。数据目录是卷 `/data`。容器内默认 `HARNESS_HOST=0.0.0.0`、`HARNESS_PORT=8000`，这样端口映射才能进来。在仓库根目录构建：

```bash
docker build -f deploy/Dockerfile -t harness .
```

```bash
docker volume create harness-data
docker run --rm -v harness-data:/data \
  -e HARNESS_TIMEZONE=Asia/Shanghai \
  -e HARNESS_ADMIN_PASSWORD='至少8位的口令' \
  harness python -m harness create-admin \
  --username admin --display-name 管理员
```

```bash
docker run --rm -p 8000:8000 -v harness-data:/data \
  -e HARNESS_TIMEZONE=Asia/Shanghai \
  -e HARNESS_LLM_BASE_URL='https://example.invalid/v1' \
  -e HARNESS_LLM_API_KEY='密钥' \
  -e HARNESS_LLM_MODEL='模型名' \
  harness
```

空的命名卷会沿用镜像里 `/data` 的所有者。如果改用宿主机目录，该目录需要对 uid `10001` 可写。模型密钥和 GitHub 令牌用运行环境传入。

备份到一个挂在容器外的空目录：

```bash
docker run --rm -v harness-data:/data -v /path/to/backup-parent:/backup \
  harness python -m harness backup /backup/empty-dir
```

`/backup/empty-dir` 必须是空的或不存在，并且不能放在 `/data` 里面。

检查模型（会访问模型地址）：

```bash
docker run --rm \
  -e HARNESS_LLM_BASE_URL='https://example.invalid/v1' \
  -e HARNESS_LLM_API_KEY='密钥' \
  -e HARNESS_LLM_MODEL='模型名' \
  harness python -m harness check-llm
```

## 测试

```bash
.venv/bin/python -m pytest
.venv/bin/ruff check .
.venv/bin/python scripts/smoke.py
```

测试和冒烟脚本使用临时目录，不访问外部网络，也不需要真实模型。冒烟脚本会创建管理员、登录、建组、用邀请码注册、发一条消息、读任务列表，并确认学生读总览被拒绝。任一步失败都以非 0 退出。
