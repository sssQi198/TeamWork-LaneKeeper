import path from 'node:path';
import { Store } from './lib/store.js';
import { config } from './config.js';
import { randomId } from './lib/crypto.js';

/**
 * Collections
 *  users        { id, name, email, role, passwordHash, createdAt }
 *  sessions     { id, userId, expiresAt, createdAt }
 *  groups       { id, name, leaderId, inviteSalt, createdAt, project, brief, repo, deadline }
 *  memberships  { id, groupId, userId, name, role, joinedAt }
 *  tasks        { id, groupId, ownerId (membership id), title, goal, files[], acceptance[], dependencyIds[], order, drift, updatedAt }
 *  approvals    { groupId, signed: [membershipId], updatedAt }
 *  submissions  { id, groupId, taskId, membershipId, branch, sha, files[], prTitle, prBody, checkedAt, status, checks[], createdAt }
 *  messages     { id, groupId, userId | 'agent', authorName, text, createdAt }
 *  reminders    { key, groupId, leadHours, sentAt, channel }
 *  meta         counters / feature flags
 */

export class Db {
  constructor(dir) {
    this.store = new Store(dir);
  }

  users() { return this.store.read('users', []); }
  sessions() { return this.store.read('sessions', {}); }
  groups() { return this.store.read('groups', []); }
  memberships() { return this.store.read('memberships', []); }
  tasks() { return this.store.read('tasks', []); }
  approvals() { return this.store.read('approvals', {}); }
  submissions() { return this.store.read('submissions', []); }
  messages() { return this.store.read('messages', []); }
  reminders() { return this.store.read('reminders', {}); }

  saveUsers(v) { return this.store.write('users', v); }
  updateUsers(mutate) { return this.store.update('users', [], mutate); }
  saveSessions(v) { return this.store.write('sessions', v); }
  updateSessions(mutate) { return this.store.update('sessions', {}, mutate); }
  saveGroups(v) { return this.store.write('groups', v); }
  updateGroups(mutate) { return this.store.update('groups', [], mutate); }
  saveMemberships(v) { return this.store.write('memberships', v); }
  updateMemberships(mutate) { return this.store.update('memberships', [], mutate); }
  saveTasks(v) { return this.store.write('tasks', v); }
  updateTasks(mutate) { return this.store.update('tasks', [], mutate); }
  saveApprovals(v) { return this.store.write('approvals', v); }
  updateApprovals(mutate) { return this.store.update('approvals', {}, mutate); }
  saveSubmissions(v) { return this.store.write('submissions', v); }
  updateSubmissions(mutate) { return this.store.update('submissions', [], mutate); }
  // Existing routes append system messages using read()+saveMessages(). Merge by id
  // inside the queue so these appends cannot overwrite concurrent chat commits.
  saveMessages(v) {
    const incoming = structuredClone(v);
    return this.updateMessages(all => {
      const ids = new Set(all.map(m => m.id));
      for (const message of incoming) {
        if (!ids.has(message.id)) { all.push(message); ids.add(message.id); }
      }
    });
  }
  updateMessages(mutate) { return this.store.update('messages', [], mutate); }
  saveReminders(v) { return this.store.write('reminders', v); }
  updateReminders(mutate) { return this.store.update('reminders', {}, mutate); }

  userByEmail(email) {
    const needle = String(email || '').trim().toLowerCase();
    return this.users().find(u => u.email === needle) || null;
  }
  userById(id) { return this.users().find(u => u.id === id) || null; }
  groupById(id) { return this.groups().find(g => g.id === id) || null; }
  membershipOf(userId, groupId) {
    return this.memberships().find(m => m.userId === userId && m.groupId === groupId) || null;
  }
  membershipById(id) { return this.memberships().find(m => m.id === id) || null; }
  membersOf(groupId) { return this.memberships().filter(m => m.groupId === groupId); }
  tasksOf(groupId) { return this.tasks().filter(t => t.groupId === groupId).sort((a, b) => a.order - b.order); }
  taskById(id) { return this.tasks().find(t => t.id === id) || null; }
  submissionsOf(groupId) { return this.submissions().filter(s => s.groupId === groupId); }
  messagesOf(groupId, limit = 100) {
    return this.messages().filter(m => m.groupId === groupId).slice(-limit);
  }
  approvalOf(groupId) {
    return this.approvals()[groupId] || { signed: [], updatedAt: null };
  }
  saveApproval(groupId, signed) {
    const all = this.approvals();
    all[groupId] = { signed: [...new Set(signed)], updatedAt: new Date().toISOString() };
    return this.saveApprovals(all);
  }
  async flush() { await this.store.flush(); }
}

export const db = new Db(path.join(config.dataDir));

export function newId(prefix) { return randomId(prefix); }
