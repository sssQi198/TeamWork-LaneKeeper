import http from 'node:http';
import path from 'node:path';
import fs from 'node:fs';
import { config, hasLlm } from './config.js';
import { db } from './db.js';
import { sendJson, sendText, readJson, parseQuery, serveStatic, HttpError, notFound, forbidden, clientIp } from './lib/http.js';
import { register, login, logout, me, patchMe } from './routes/auth.js';
import {
  createGroup, joinGroup, getSnapshot, patchGroup, addMember, removeMember, resplit
} from './routes/groups.js';
import { patchTask, createTask, deleteTask, getPrompt, claimTask, releaseTask } from './routes/tasks.js';
import { signApproval, publish, listPrompts } from './routes/approvals.js';
import { listMessages, postMessage, askAgent } from './routes/chat.js';
import { listSubmissions, submitWork, recheck, getRepo, setRepo } from './routes/submissions.js';
import { getReminders, ack } from './routes/reminders.js';
import { startRound, listRounds } from './routes/rounds.js';
import { startSubmissionPolling } from './poll.js';

const JSON_LIMIT = 1_000_000;

/* ── tiny route table ─────────────────────────────────────── */
// pattern: /api/groups/:gid/tasks/:tid
const routes = [];
function add(method, pattern, handler) {
  const keys = [];
  const regex = new RegExp('^' + pattern.replace(/:([A-Za-z0-9_]+)/g, (_, k) => {
    keys.push(k);
    return '([^/]+)';
  }) + '$');
  routes.push({ method, regex, keys, handler });
}

/* auth */
add('POST', '/api/auth/register', register);
add('POST', '/api/auth/login', login);
add('POST', '/api/auth/logout', logout);
add('GET', '/api/auth/me', me);
add('PATCH', '/api/auth/me', patchMe);

/* groups */
add('POST', '/api/groups', createGroup);
add('POST', '/api/groups/join', joinGroup);
add('GET', '/api/groups/:gid', getSnapshot);
add('PATCH', '/api/groups/:gid', patchGroup);
add('POST', '/api/groups/:gid/members', addMember);
add('DELETE', '/api/groups/:gid/members/:mid', removeMember);
add('POST', '/api/groups/:gid/split', resplit);

/* tasks */
add('POST', '/api/groups/:gid/tasks', createTask);
add('PATCH', '/api/groups/:gid/tasks/:tid', patchTask);
add('DELETE', '/api/groups/:gid/tasks/:tid', deleteTask);
add('POST', '/api/groups/:gid/tasks/:tid/claim', claimTask);
add('POST', '/api/groups/:gid/tasks/:tid/release', releaseTask);
add('GET', '/api/groups/:gid/tasks/:tid/prompt', getPrompt);

/* approvals + publishing */
add('POST', '/api/groups/:gid/approvals', signApproval);
add('POST', '/api/groups/:gid/publish', publish);
add('GET', '/api/groups/:gid/prompts', listPrompts);

/* chat + agent */
add('GET', '/api/groups/:gid/messages', listMessages);
add('POST', '/api/groups/:gid/messages', postMessage);
add('POST', '/api/groups/:gid/agent', askAgent);

/* submissions + repo */
add('GET', '/api/groups/:gid/submissions', listSubmissions);
add('POST', '/api/groups/:gid/submissions', submitWork);
add('POST', '/api/groups/:gid/submissions/:sid/check', recheck);
add('GET', '/api/groups/:gid/repo', getRepo);
add('PATCH', '/api/groups/:gid/repo', setRepo);

/* rounds */
add('POST', '/api/groups/:gid/rounds', startRound);
add('GET', '/api/groups/:gid/rounds', listRounds);

/* reminders */
add('GET', '/api/groups/:gid/reminders', getReminders);
add('POST', '/api/groups/:gid/reminders/ack', ack);

/* meta */
add('GET', '/api/health', async (req, res) => {
  sendJson(res, 200, {
    ok: true,
    name: 'TeamWork LaneKeeper',
    version: '1.0.0',
    agent: hasLlm() ? 'llm' : 'rules',
    github: Boolean(config.github.token) ? 'token' : 'public',
    time: new Date().toISOString()
  });
});

/* ── request pipeline ─────────────────────────────────────── */
const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

async function handleApi(req, res, pathname) {
  const method = req.method;

  // CSRF guard: browser requests that mutate state must be JSON and same-origin.
  if (!SAFE_METHODS.has(method)) {
    const origin = req.headers.origin;
    if (origin && !sameOrigin(origin, req.headers.host)) throw forbidden('跨站请求被拒绝');
    const site = req.headers['sec-fetch-site'];
    if (site && site !== 'same-origin' && site !== 'none') throw forbidden('跨站请求被拒绝');
  }

  for (const route of routes) {
    if (route.method !== method) continue;
    const m = route.regex.exec(pathname);
    if (!m) continue;
    const params = {};
    route.keys.forEach((k, i) => { params[k] = decodeURIComponent(m[i + 1]); });
    req.params = params;
    await route.handler(req, res, params.gid, params.tid || params.mid || params.sid);
    return true;
  }
  return false;
}

function sameOrigin(origin, requestHost) {
  try {
    const host = new URL(origin).host.toLowerCase();
    const expected = config.publicOrigin ? new URL(config.publicOrigin).host.toLowerCase() : "";
    const request = String(requestHost || "").trim().toLowerCase();
    return host === expected
      || (request !== "" && host === request)
      || host === `127.0.0.1:${config.port}`
      || host === `localhost:${config.port}`;
  } catch { return false; }
}

const server = http.createServer(async (req, res) => {
  const started = Date.now();
  res.on('finish', () => {
    if (req.url?.startsWith('/api/')) {
      console.log(`${req.method} ${req.url} ${res.statusCode} ${Date.now() - started}ms ${clientIp(req)}`);
    }
  });

  const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
  const pathname = url.pathname;

  try {
    if (pathname.startsWith('/api/')) {
      const handled = await handleApi(req, res, pathname);
      if (!handled) throw notFound('接口不存在');
      return;
    }
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      throw notFound();
    }
    const served = serveStatic(req, res, config.publicDir, pathname);
    if (!served) {
      // SPA fallback for hash-free routes like /group/xxx (kept for future)
      if (!path.extname(pathname)) {
        serveStatic(req, res, config.publicDir, '/index.html');
        return;
      }
      throw notFound('文件不存在');
    }
  } catch (err) {
    if (res.headersSent) { res.end(); return; }
    if (err instanceof HttpError) {
      sendJson(res, err.status, {
        error: err.message,
        code: err.code,
        details: err.details ?? undefined
      });
    } else {
      console.error('[error]', req.method, req.url, err);
      sendJson(res, 500, { error: '服务器出错了，请稍后再试', code: 'internal' });
    }
  }
});

/* ── boot ─────────────────────────────────────────────────── */
function boot() {
  const dataDir = config.dataDir;
  fs.mkdirSync(dataDir, { recursive: true });
  startSubmissionPolling();
  server.listen(config.port, config.host, () => {
    const url = `http://${config.host}:${config.port}`;
    console.log('');
    console.log('  TeamWork LaneKeeper');
    console.log('  ───────────────────────────────────────────');
    console.log(`  地址        ${url}`);
    console.log(`  数据目录    ${dataDir}`);
    console.log(`  内置管家    ${hasLlm() ? `LLM · ${config.llm.model}` : '规则引擎（未配置模型）'}`);
    console.log(`  GitHub      ${config.github.token ? '已配置只读令牌' : '公开仓库匿名读取'}`);
    console.log('  ───────────────────────────────────────────');
    console.log('  首次使用：打开地址 → 注册 → 新建小组');
    console.log('');
  });
  server.on('error', err => {
    if (err.code === 'EADDRINUSE') {
      console.error(`端口 ${config.port} 已被占用。改 PORT 或关掉占用它的程序。`);
    } else {
      console.error(err);
    }
    process.exit(1);
  });
}

async function shutdown(signal) {
  console.log(`\n收到 ${signal}，正在保存数据…`);
  try { await db.flush(); } catch {}
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 3000).unref();
}

process.on('SIGINT', () => shutdown('SIGINT'));
process.on('SIGTERM', () => shutdown('SIGTERM'));

boot();

export { server };
