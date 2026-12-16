/**
 * File-boundary overlap and dangling dependencies for one task.
 * Two paths overlap when they are equal, or one path plus "/" is a prefix of the other.
 * Empty paths are ignored. Pure: no storage, no clock.
 */

function pathsOf(task) {
  const files = task && Array.isArray(task.files) ? task.files : [];
  const paths = [];
  for (const file of files) {
    if (typeof file !== 'string') continue;
    const path = file.trim();
    if (!path) continue;
    paths.push(path);
  }
  return paths;
}

function pathsOverlap(a, b) {
  if (a === b) return true;
  if (b.startsWith(a + '/')) return true;
  if (a.startsWith(b + '/')) return true;
  return false;
}

function sameTask(task, other) {
  if (other === task) return true;
  if (!task || !other) return false;
  return task.id != null && other.id != null && task.id === other.id;
}

function pushUnique(list, value) {
  for (const item of list) if (item === value) return;
  list.push(value);
}

function hasTaskId(tasks, id) {
  for (const item of tasks) {
    if (item && item.id === id) return true;
  }
  return false;
}

function missingDependency(task, tasks) {
  const deps = task && Array.isArray(task.dependencyIds) ? task.dependencyIds : [];
  for (const id of deps) {
    if (id == null || id === '') continue;
    if (!hasTaskId(tasks, id)) return true;
  }
  return false;
}

export function taskDrift(task, tasks) {
  const list = Array.isArray(tasks) ? tasks : [];
  const mine = pathsOf(task);
  const titles = [];
  const paths = [];

  for (const other of list) {
    if (!other || sameTask(task, other)) continue;
    const theirs = pathsOf(other);
    const hit = [];
    for (const a of mine) {
      if (theirs.some(b => pathsOverlap(a, b))) pushUnique(hit, a);
    }
    for (const b of theirs) {
      if (mine.some(a => pathsOverlap(a, b))) pushUnique(hit, b);
    }
    if (!hit.length) continue;
    titles.push(other.title == null ? '' : String(other.title));
    for (const path of hit) pushUnique(paths, path);
  }

  const missing = missingDependency(task, list);
  if (!titles.length && !missing) return null;

  const parts = [];
  if (titles.length) {
    const names = titles.map(title => `「${title}」`).join('');
    parts.push(`和${names}的文件范围重叠：${paths.join('、')}`);
  }
  if (missing) parts.push('依赖了不存在的任务');
  return parts.join('。');
}
