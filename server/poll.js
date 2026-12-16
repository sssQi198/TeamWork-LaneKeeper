import { config } from './config.js';
import { db } from './db.js';
import { branchSnapshot, checkTask } from './github.js';

/**
 * Background submission re-checking.
 *
 * When GITHUB_POLL_SECONDS is set to a positive value, this re-checks the
 * existing submission records of published groups on that interval, reusing
 * the same branchSnapshot + checkTask pipeline as the manual recheck route.
 * Failures are logged and ignored so a transient GitHub error never kills the
 * server. A value of 0 (the default) keeps polling off.
 */

let timer = null;
let running = false;

async function recheckSubmission(submission, task) {
  const snapshot = await branchSnapshot({ repo: submission.repo, branch: submission.branch });
  const { checks, status } = checkTask({ task, snapshot });
  await db.updateSubmissions(all => {
    const found = all.find(x => x.id === submission.id);
    if (!found) return;
    found.checks = checks;
    found.status = status;
    found.checkedAt = new Date().toISOString();
    found.files = snapshot.files;
    found.sha = snapshot.sha;
  });
}

async function pollOnce() {
  const groups = db.groups().filter(g => g.status === 'published');
  for (const group of groups) {
    const submissions = db.submissionsOf(group.id);
    for (const submission of submissions) {
      const task = db.taskById(submission.taskId);
      if (!task || task.groupId !== group.id) continue;
      try {
        await recheckSubmission(submission, task);
      } catch (err) {
        console.warn('[github-poll] 重新检查提交失败:', submission.id, err && err.message ? err.message : err);
      }
    }
  }
}

export function startSubmissionPolling() {
  const seconds = config.github.pollSeconds;
  if (!seconds || seconds <= 0 || timer) return;
  timer = setInterval(() => {
    if (running) return;
    running = true;
    pollOnce()
      .catch(err => console.warn('[github-poll] 轮询失败:', err && err.message ? err.message : err))
      .finally(() => { running = false; });
  }, seconds * 1000);
  timer.unref();
}
