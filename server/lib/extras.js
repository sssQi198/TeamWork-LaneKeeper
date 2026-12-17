/**
 * Read-only extras derived from a group snapshot: reminder state and whether
 * the publish button should be enabled. Kept dependency-free so it can be
 * called from anywhere without import cycles.
 */
export function extras(group, { approvals, submissions, tasks }) {
  const failing = submissions.filter(s => s.status === 'fail').length;
  const warning = submissions.filter(s => s.status === 'warn').length;
  const unchecked = submissions.filter(s => !s.checkedAt).length;
  const leftMs = group.deadline ? Date.parse(group.deadline) - Date.now() : null;

  let reminderLevel = null;
  let reminderLabel = null;
  if (leftMs !== null) {
    if (leftMs <= 0) { reminderLevel = 'past'; reminderLabel = '已截止'; }
    else if (leftMs <= 6 * 3600e3) { reminderLevel = 'critical'; }
    else if (leftMs <= 24 * 3600e3) { reminderLevel = 'soon'; }
    else reminderLevel = 'normal';

    if (!reminderLabel) {
      const d = Math.floor(leftMs / 86400e3), h = Math.floor((leftMs % 86400e3) / 3600e3), m = Math.floor((leftMs % 3600e3) / 60e3);
      reminderLabel = d ? `${d} 天 ${h} 小时` : h ? `${h} 小时 ${m} 分` : `${m} 分`;
    }
  }

  const unassigned = tasks.filter(t => !t.ownerId).length;
  return {
    canPublish: approvals.ready && group.status !== 'published' && tasks.length > 0 && unassigned === 0,
    counts: { failing, warning, unchecked, unassigned },
    reminder: { level: reminderLevel, label: reminderLabel, deadline: group.deadline || null }
  };
}
