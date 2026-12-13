import { requireUser } from '../auth.js';
import { groupOf } from '../model.js';
import { ackReminder, reminderView } from '../reminders.js';
import { readJson, sendJson, bad } from '../lib/http.js';

export async function getReminders(req, res, groupId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  const approvals = (await import('../model.js')).approvalView(group);
  const submissions = (await import('../db.js')).db.submissionsOf(group.id);
  const stats = { approvals, failing: submissions.filter(s => s.status === 'fail').length };
  sendJson(res, 200, reminderView(group, stats));
}

export async function ack(req, res, groupId) {
  const user = requireUser(req);
  const { group } = groupOf(user, groupId);
  const body = await readJson(req);
  const key = String(body.key || '');
  if (!key.startsWith(group.id + ':')) throw bad('提醒不属于这个小组');
  const entry = await ackReminder(group.id, key);
  sendJson(res, 200, { ok: true, entry });
}
