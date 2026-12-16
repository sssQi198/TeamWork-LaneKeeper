import { config } from './config.js';

/**
 * GitHub submission checking.
 *
 * Reads a public repository's branches/commits/PRs. Whether this submission
 * touched a file comes from the compare against the default branch, not from
 * the whole tree. It never edits content; it only reports what is missing.
 * Works without a token for public repos; a read-only token raises rate limits
 * and enables PR text checks.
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
 * `files` is still every blob path on the branch. `changed` is only the
 * compare against the default branch (base...head). `sizes` maps those blob
 * paths to byte sizes from the tree listing.
 * @returns {Promise<{sha, branch, files, commitMessage, author, pr, changed, sizes}>}
 */
export async function branchSnapshot({ repo, branch }) {
  const info = await repoInfo(repo);
  const base = `/repos/${info.owner}/${info.repo}`;
  const defaultBranch = info.defaultBranch;
  if (!defaultBranch) throw new GitHubError(502, '仓库没有默认分支，无法对比这次提交');

  let branchInfo;
  if (!branch) {
    const commits = await gh(`${base}/commits?sha=${encodeURIComponent(defaultBranch)}&per_page=1`);
    branchInfo = { name: defaultBranch, commit: commits[0] };
  } else {
    const found = await gh(`${base}/branches/${encodeURIComponent(branch)}`);
    branchInfo = { name: branch, commit: found.commit };
  }

  const sha = branchInfo?.commit?.sha;
  if (!sha) throw new GitHubError(404, '找不到这个分支的提交');

  const [detail, tree, pr, changed] = await Promise.all([
    gh(`${base}/commits/${sha}`),
    gh(`${base}/git/trees/${sha}?recursive=1`),
    loadPull(base, sha),
    changedAgainstDefault(base, defaultBranch, sha)
  ]);

  const files = [];
  const sizes = {};
  for (const node of tree.tree || []) {
    if (node.type !== 'blob') continue;
    files.push(node.path);
    if (typeof node.size === 'number') sizes[node.path] = node.size;
  }

  return {
    sha,
    branch: branchInfo.name,
    files,
    commitMessage: detail?.commit?.message || '',
    author: detail?.author?.login || detail?.commit?.author?.name || '',
    pr,
    changed,
    sizes
  };
}

async function loadPull(base, sha) {
  try {
    const prs = await gh(`${base}/commits/${sha}/pulls`);
    if (Array.isArray(prs) && prs.length) {
      const p = prs[0];
      return { number: p.number, title: p.title, body: p.body || '', state: p.state, htmlUrl: p.html_url };
    }
  } catch { /* optional */ }
  return null;
}

/** Diff of head against the default branch. Never substitutes the full tree. */
async function changedAgainstDefault(base, defaultBranch, sha) {
  const spec = `${encodeURIComponent(defaultBranch)}...${encodeURIComponent(sha)}`;
  let data;
  try {
    data = await gh(`${base}/compare/${spec}`);
  } catch (err) {
    const status = err instanceof GitHubError ? err.status : 502;
    const reason = err instanceof Error ? err.message : '对比接口失败';
    throw new GitHubError(status, `无法获取相对默认分支 ${defaultBranch} 的改动：${reason}`);
  }
  if (!Array.isArray(data?.files)) {
    throw new GitHubError(502, `无法获取相对默认分支 ${defaultBranch} 的改动：对比结果没有文件列表`);
  }
  const changed = data.files.map(file => {
    const item = { path: file.filename, status: file.status };
    if (file.previous_filename) item.previousPath = file.previous_filename;
    return item;
  }).filter(item => item.path && item.status);
  if (data.files.length > 0 && changed.length === 0) {
    throw new GitHubError(502, `无法获取相对默认分支 ${defaultBranch} 的改动：对比结果没有可用的文件路径`);
  }
  return changed;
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

/** Path equality, or scope + "/" as a prefix. Substring includes never counts. */
function pathHits(file, scopePath) {
  if (!file || !scopePath) return false;
  if (file === scopePath) return true;
  const prefix = scopePath.endsWith('/') ? scopePath : `${scopePath}/`;
  return file.startsWith(prefix);
}

function isPresentChange(change) {
  return !!(change && change.path && change.status !== 'removed');
}

function uniqueChangedPaths(changes) {
  const out = [];
  const seen = new Set();
  for (const change of changes) {
    if (!change || !change.path || seen.has(change.path)) continue;
    seen.add(change.path);
    out.push(change.path);
  }
  return out;
}

function byteSize(sizes, file) {
  if (!sizes || !Object.prototype.hasOwnProperty.call(sizes, file)) return null;
  const size = sizes[file];
  return typeof size === 'number' && Number.isFinite(size) ? size : null;
}

/**
 * Compare a branch snapshot with a task.
 * File and type checks use snapshot.changed (the diff), not the whole tree.
 * Checks are data, so the UI can show them one by one.
 */
export function checkTask({ task, snapshot, expectedFiles }) {
  const checks = [];
  const wanted = (expectedFiles && expectedFiles.length ? expectedFiles : task.files || []).filter(Boolean);
  const changed = Array.isArray(snapshot.changed) ? snapshot.changed : null;

  if (!wanted.length) {
    checks.push({ id: 'files', status: 'warn', title: '这份任务没写文件范围', detail: '在任务详情里补充后才能精确检查' });
  } else if (changed) {
    const missing = wanted.filter(w => !changed.some(c => isPresentChange(c) && pathHits(c.path, w)));
    checks.push(missing.length
      ? { id: 'files', status: 'fail', title: `缺少 ${missing.length} 个约定文件`, detail: missing.join('、') }
      : { id: 'files', status: 'pass', title: '约定文件齐全', detail: wanted.join('、') });

    const outside = uniqueChangedPaths(changed).filter(file => !wanted.some(w => pathHits(file, w)));
    if (outside.length) {
      checks.push({
        id: 'boundary',
        status: 'fail',
        title: '改到了任务范围外的文件',
        detail: outside.join('、')
      });
    }
  }

  if (!changed) {
    checks.push({
      id: 'changed',
      status: 'warn',
      title: '没拿到分支相对默认分支的改动，无法核对这次提交',
      detail: ''
    });
  } else {
    const paths = uniqueChangedPaths(changed);
    const kinds = new Set(paths.map(fileKind));
    const badTypes = paths.filter(f => fileKind(f) === 'other');
    if (!paths.length) {
      checks.push({ id: 'types', status: 'fail', title: '这次提交没有文件改动', detail: '提交是空的' });
    } else if (badTypes.length) {
      checks.push({ id: 'types', status: 'warn', title: '有无法识别的文件类型', detail: badTypes.slice(0, 5).join('、') });
    } else {
      checks.push({ id: 'types', status: 'pass', title: '文件类型正常', detail: [...kinds].join(' / ') });
    }

    const tiny = [];
    const seenTiny = new Set();
    for (const change of changed) {
      if (!isPresentChange(change)) continue;
      const kind = fileKind(change.path);
      if (kind !== 'code' && kind !== 'doc') continue;
      const size = byteSize(snapshot.sizes, change.path);
      if (size === null || size >= 20 || seenTiny.has(change.path)) continue;
      seenTiny.add(change.path);
      tiny.push(change.path);
    }
    checks.push(tiny.length
      ? { id: 'placeholder', status: 'warn', title: '有文件字节数过小，像占位', detail: tiny.join('、') }
      : { id: 'placeholder', status: 'pass', title: '没有明显的占位文件', detail: '' });
  }

  // Acceptance still comes from the PR body and the commit message.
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
