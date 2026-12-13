import { config } from './config.js';

/**
 * GitHub submission checking.
 *
 * Reads a public repository's branches/commits/PRs and compares them with a
 * task's expected file list and acceptance criteria. It never edits content;
 * it only reports what is missing. Works without a token for public repos;
 * a read-only token raises rate limits and enables PR text checks.
 */

const API = 'https://api.github.com';

export class GitHubError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function headers() {
  const h = {
    accept: 'application/vnd.github+json',
    'user-agent': 'TeamWork-LaneKeeper/1.0',
    'x-github-api-version': '2022-11-28'
  };
  if (config.github.token) h.authorization = `Bearer ${config.github.token}`;
  return h;
}

async function gh(path) {
  const res = await fetch(`${API}${path}`, { headers: headers() });
  if (res.status === 404) throw new GitHubError(404, '仓库或分支不存在，确认它是公开仓库');
  if (res.status === 403 || res.status === 429) throw new GitHubError(403, 'GitHub 访问受限，请稍后再试或配置 GITHUB_TOKEN');
  if (!res.ok) throw new GitHubError(res.status, `GitHub 返回 ${res.status}`);
  return res.json();
}

export function parseRepo(value) {
  const m = String(value || '').trim().match(/^(?:https?:\/\/github\.com\/)?([\w.-]+)\/([\w.-]+?)(?:\.git)?\/?$/i);
  if (!m) return null;
  return { owner: m[1], repo: m[2] };
}

export async function repoInfo(repo) {
  const parsed = parseRepo(repo);
  if (!parsed) throw new GitHubError(400, '仓库地址格式应为 owner/repo');
  const data = await gh(`/repos/${parsed.owner}/${parsed.repo}`);
  return {
    owner: parsed.owner,
    repo: parsed.repo,
    defaultBranch: data.default_branch,
    private: !!data.private,
    htmlUrl: data.html_url,
    pushedAt: data.pushed_at
  };
}

/**
 * Inspect one member's branch.
 * @returns {Promise<{sha, branch, files, commitMessage, pr?: object}>}
 */
export async function branchSnapshot({ repo, branch }) {
  const parsed = parseRepo(repo);
  if (!parsed) throw new GitHubError(400, '仓库地址格式应为 owner/repo');
  const base = `/repos/${parsed.owner}/${parsed.repo}`;

  let branchInfo;
  if (!branch) {
    // fall back to the default branch
    const info = await gh(base);
    branchInfo = { name: info.default_branch, commit: { sha: info.default_branch } };
    const commits = await gh(`${base}/commits?sha=${encodeURIComponent(info.default_branch)}&per_page=1`);
    branchInfo = { name: info.default_branch, commit: commits[0] };
  } else {
    const branches = await gh(`${base}/branches/${encodeURIComponent(branch)}`);
    branchInfo = { name: branch, commit: branches.commit };
  }

  const sha = branchInfo?.commit?.sha;
  if (!sha) throw new GitHubError(404, '找不到这个分支的提交');

  const detail = await gh(`${base}/commits/${sha}`);
  const tree = await gh(`${base}/git/trees/${sha}?recursive=1`);
  const files = (tree.tree || []).filter(n => n.type === 'blob').map(n => n.path);

  let pr = null;
  try {
    const prs = await gh(`${base}/commits/${sha}/pulls`);
    if (Array.isArray(prs) && prs.length) {
      const p = prs[0];
      pr = { number: p.number, title: p.title, body: p.body || '', state: p.state, htmlUrl: p.html_url };
    }
  } catch { /* optional */ }

  return {
    sha,
    branch: branchInfo.name,
    files,
    commitMessage: detail?.commit?.message || '',
    author: detail?.author?.login || detail?.commit?.author?.name || '',
    pr
  };
}

const TYPE_RULES = {
  code: ['.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx', '.vue', '.svelte', '.py', '.go', '.rs', '.java', '.kt', '.html', '.css', '.scss', '.sql', '.sh'],
  doc: ['.md', '.mdx', '.txt', '.pdf', '.docx', '.pptx', '.xlsx'],
  config: ['.json', '.yml', '.yaml', '.toml', '.env.example', '.lock']
};

function extOf(file) { const i = file.lastIndexOf('.'); return i >= 0 ? file.slice(i).toLowerCase() : ''; }

function fileKind(file) {
  const ext = extOf(file);
  for (const [kind, list] of Object.entries(TYPE_RULES)) if (list.includes(ext)) return kind;
  return 'other';
}

/**
 * Compare a branch snapshot with a task.
 * Checks are data, so the UI can show them one by one.
 */
export function checkTask({ task, snapshot, expectedFiles }) {
  const checks = [];
  const files = snapshot.files || [];
  const wanted = (expectedFiles && expectedFiles.length ? expectedFiles : task.files || []).filter(Boolean);

  // 1. expected files present (path may be under a folder prefix)
  if (wanted.length) {
    const missing = wanted.filter(w => !files.some(f => f === w || f.endsWith('/' + w) || f.includes(w)));
    checks.push(missing.length
      ? { id: 'files', status: 'fail', title: `缺少 ${missing.length} 个约定文件`, detail: missing.join('、') }
      : { id: 'files', status: 'pass', title: '约定文件齐全', detail: wanted.join('、') });
  } else {
    checks.push({ id: 'files', status: 'warn', title: '这份任务没写文件范围', detail: '在任务详情里补充后才能精确检查' });
  }

  // 2. file types look sane (no binaries for a code task)
  const kinds = new Set(files.map(fileKind));
  const badTypes = files.filter(f => fileKind(f) === 'other');
  if (!files.length) {
    checks.push({ id: 'types', status: 'fail', title: '分支里没有文件', detail: '提交是空的' });
  } else if (badTypes.length) {
    checks.push({ id: 'types', status: 'warn', title: '有无法识别的文件类型', detail: badTypes.slice(0, 5).join('、') });
  } else {
    checks.push({ id: 'types', status: 'pass', title: '文件类型正常', detail: [...kinds].join(' / ') });
  }

  // 3. empty / placeholder files
  const tiny = files.filter(f => /\.(js|ts|tsx|jsx|css|html|md)$/i.test(f) && f.length < 6);
  checks.push(tiny.length
    ? { id: 'placeholder', status: 'warn', title: '有文件名像占位', detail: tiny.join('、') }
    : { id: 'placeholder', status: 'pass', title: '没有明显的占位文件', detail: '' });

  // 4. acceptance criteria coverage, when the PR body exists
  if (task.acceptance && task.acceptance.length) {
    const body = `${snapshot.pr?.body || ''}\n${snapshot.commitMessage || ''}`;
    if (!snapshot.pr) {
      checks.push({ id: 'acceptance', status: 'warn', title: '没有找到 PR，验收项无法核对', detail: '开一个 PR 并在描述里逐条回应验收项' });
    } else {
      const missing = task.acceptance.filter(item => {
        const key = String(item).replace(/[<>\s]/g, '').slice(0, 8);
        return key && !body.replace(/\s/g, '').includes(key);
      });
      checks.push(missing.length
        ? { id: 'acceptance', status: 'warn', title: `有 ${missing.length} 条验收项没在 PR 里回应`, detail: missing.join('；') }
        : { id: 'acceptance', status: 'pass', title: '验收项都在 PR 里回应了', detail: '' });
    }
  }

  const status = checks.some(c => c.status === 'fail') ? 'fail' : checks.some(c => c.status === 'warn') ? 'warn' : 'pass';
  return { checks, status };
}
