import { db } from './db.js';

/**
 * Deadline reminders.
 *
 * Reminders are derived, not queued: on read we determine the current threshold
 * (72h / 24h / 6h / 1h / past) and return it only if it has not been delivered
 * yet. `ack` records delivery, keyed by groupId+threshold, so each threshold
 * fires once per group.
 */

export const THRESHOLDS = [72, 24, 6, 1];

export function currentThreshold(hoursLeft) {
  if (hoursLeft <= 0) return 'past';
  if (hoursLeft <= 1) return 1;
  if (hoursLeft <= 6) return 6;
  if (hoursLeft <= 24) return 24;
  if (hoursLeft <= 72) return 72;
  return null;
}

export function dueReminders(group, now = Date.now()) {
  if (!group.deadline) return [];
  const hoursLeft = (Date.parse(group.deadline) - now) / 3600e3;
  const threshold = currentThreshold(hoursLeft);
  if (threshold === null) return [];
  const key = `${group.id}:${threshold}`;
  if (db.reminders()[key]) return [];
  return [{ threshold, hoursLeft: Math.max(0, hoursLeft), key }];
}

export function humanLeft(ms) {
  if (ms <= 0) return '已截止';
  const d = Math.floor(ms / 86400e3), h = Math.floor((ms % 86400e3) / 3600e3), m = Math.floor((ms % 3600e3) / 60e3);
  if (d) return `${d} 天 ${h} 小时`;
  if (h) return `${h} 小时 ${m} 分`;
  return `${m} 分`;
}

export function reminderText(group, stats, leftMs) {
  const human = humanLeft(leftMs);
  if (group.status !== 'published') {
    const missing = stats.approvals.missing.length;
    return `距离截止还有 ${human}。${missing ? `还有 ${missing} 人没确认分工，确认后才能发布。` : '全员已确认，可以发布分工了。'}`;
  }
  const bad = stats.failing;
  return `距离截止还有 ${human}。${bad ? `有 ${bad} 份提交还有缺口，打开提交检查看一下。` : '提交暂时没有发现缺口。'}`;
}

export async function ackReminder(groupId, key) {
  return db.updateReminders(all => {
    const entry = { groupId, sentAt: new Date().toISOString() };
    all[key] = entry;
    return entry;
  });
}

export function pendingReminders(group, stats, now = Date.now()) {
  const leftMs = group.deadline ? Date.parse(group.deadline) - now : 0;
  return dueReminders(group, now).map(r => ({
    threshold: r.threshold,
    key: r.key,
    hoursLeft: Math.floor(r.hoursLeft),
    text: reminderText(group, stats, leftMs)
  }));
}

export function reminderView(group, stats) {
  const now = Date.now();
  const leftMs = group.deadline ? Date.parse(group.deadline) - now : null;
  const delivered = Object.keys(db.reminders()).filter(k => k.startsWith(group.id + ':')).length;
  return {
    deadline: group.deadline || null,
    hoursLeft: leftMs === null ? null : Math.max(0, leftMs / 3600e3),
    label: leftMs === null ? null : humanLeft(leftMs),
    level: leftMs === null ? null : leftMs <= 0 ? 'past' : leftMs <= 6 * 3600e3 ? 'critical' : leftMs <= 24 * 3600e3 ? 'soon' : 'normal',
    pending: pendingReminders(group, stats, now),
    delivered
  };
}
