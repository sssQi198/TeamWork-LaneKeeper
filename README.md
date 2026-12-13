# TeamWork LaneKeeper

小组作业管家。把一份作业要求拆成每个人负责的子任务，全员确认后发布，每份任务带文件边界与一段可直接粘贴给 AI 的提示词；成员提交到公开仓库后自动核对缺口，临近截止时提醒。

这是一个**能直接上线运行的完整网页**：自带账号、小组、分工、确认、发布、对话、提交检查、截止提醒，数据保存在服务器本地。需要接外部能力时（真 LLM、GitHub 只读令牌），按 `.env.example` 填三项配置即可。

---

## 一、启动

需要 Node.js 18.17 或更高版本（不需要 npm install，没有任何第三方依赖）。

**Windows**：双击 `start.cmd`，或在文件夹里执行：

```bash
start.cmd
```

**macOS / Linux**：

```bash
node server/index.js
```

看到下面的输出就成功了：

```
TeamWork LaneKeeper
地址        http://127.0.0.1:8787
数据目录    .../data
内置管家    规则引擎（未配置模型）
GitHub      公开仓库匿名读取
```

浏览器打开 `http://127.0.0.1:8787`，注册第一个账号，新建小组 —— **第一个注册并登录小组的人就是组长**。

停止：`Ctrl + C`（会把内存里的数据写回 `data/`）。

---

## 二、第一次使用（组长）

1. 打开首页 → 注册 → 「新建小组」。填小组名、粘贴作业要求、选截止时间、填计划人数。
2. 进入「小组」页，把邀请码发给组员；组员注册时选「加入小组」并填邀请码。
   - 也可以由组长直接代填成员名字与邮箱（邮箱可留空），先占位。
3. 人数齐了，点「按 N 人重新拆分」。系统按作业要求里的能力域（界面 / 接口 / 管家 / 提交检查 / 合并文档）生成对应数量的子任务，每份都有负责人、文件边界和验收清单。
4. 每个人打开「分工板」，点开自己那份核对，点「我确认这份分工」。
5. 全员确认后，组长点「发布分工」。任务锁定，系统生成每人一份提示词。
6. 成员点「复制提示词」，粘到自己用的 AI 里开工。
7. 成员把分支推到组长的公开仓库；在「提交」页选任务、填分支名，系统读取提交并核对。
8. 顶部倒计时会显示截止；管理员在 `.env` 里配置 `GITHUB_TOKEN` 可提高 GitHub 读取频率上限。

> 只有组长能发布、改负责人、删任务、重新拆分。组员只能改自己那份，只能确认自己。

---

## 三、目录结构

```
TeamWork-LaneKeeper/
├── start.cmd                  Windows 一键启动
├── package.json               无依赖，只有 scripts
├── .env.example               所有可选配置
├── server/
│   ├── index.js               HTTP 入口、路由表、静态文件、错误处理
│   ├── config.js              读 .env、生成会话密钥
│   ├── db.js                  JSON 集合存储
│   ├── auth.js                会话与登录态
│   ├── model.js               视图模型、校验、快照
│   ├── splitter.js            拆分算法（可替换）
│   ├── prompts.js             成员提示词与合并说明
│   ├── agent.js               管家：规则引擎 + 可选 LLM
│   ├── github.js              读公开仓库、检查任务
│   ├── reminders.js           截止提醒（阈值 + 已发送记录）
│   ├── lib/                   crypto / http / store / extras
│   └── routes/                auth / groups / tasks / approvals / chat / submissions / reminders
├── public/
│   ├── index.html             单页外壳
│   ├── css/app.css            设计系统（细线 + 留白）
│   └── js/                    api / store / ui / views / main
├── docs/
│   ├── API.md                 全部接口与错误码
│   ├── INTEGRATION.md         接 LLM / GitHub / 反向代理 / 备份
│   └── TEAM.md                给组员的交接：谁改哪里、怎么合并
├── scripts/
│   ├── test.mjs               端到端接口测试（31 项）
│   └── demo-shot.mjs          造一份示例小组，用于截图（开发用）
└── data/                      运行后生成，保存所有数据
```

---

## 四、配置（都可选）

复制 `.env.example` 为 `.env`，按需填写。最常用的三项：

| 变量 | 作用 |
| --- | --- |
| `PORT` / `HOST` | 监听端口与地址，默认 `8787` / `127.0.0.1` |
| `LLM_API_KEY` + `LLM_BASE_URL` + `LLM_MODEL` | 让管家用真模型回答；不填则使用基于真实数据的规则引擎，同样能答分工、提交、截止 |
| `GITHUB_TOKEN` | 只读细粒度令牌，提高公开仓库读取频率上限；不填也能匿名读公开库 |

部署到公网时设置 `PUBLIC_ORIGIN=https://你的域名`，会话 Cookie 会自动加 `Secure`。

---

## 五、自检

```bash
node scripts/test.mjs http://127.0.0.1:8787
```

覆盖：注册 / 登录 / 越权拒绝 / 建组 / 邀请码加入 / 拆分 / 未齐不能发布 / 全员确认 / 发布 / 提示词 / 任务锁定 / 对话与管家回复 / 提醒 / 提交列表。

---

## 六、数据与备份

- 所有数据是 `data/` 下的 JSON 文件：`users.json`、`groups.json`、`tasks.json`、`approvals.json`、`submissions.json`、`messages.json`、`sessions.json`、`reminders.json`。
- 备份 = 复制 `data/` 目录。恢复 = 停服后覆盖回去再启动。
- 密码使用 scrypt 加盐哈希，不保存明文；会话是 HMAC 签名的 HttpOnly Cookie。
- 单进程部署即可（个人/小组规模）。要多人同时高并发写入，把 `server/db.js` 换成 SQLite/Postgres 即可，接口层不用动。

---

## 七、接入与扩展

- **换拆分算法**：只改 `server/splitter.js` 的 `splitBrief()`，返回结构保持 `{ title, goal, ownerId, files, acceptance, order }`。
- **换提示词模板**：只改 `server/prompts.js`。
- **换管家**：`server/agent.js` 里 `agentReply()`；已内置 OpenAI 兼容接口调用与规则兜底。
- **提交检查**：`server/github.js` 的 `checkTask()` 决定检查项，改成你们的规则即可。
- 详见 `docs/INTEGRATION.md` 与 `docs/TEAM.md`。
