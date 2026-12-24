import { db, newId } from '../db.js';
import { requireUser, createSession, destroySession, publicUser } from '../auth.js';
import { hashPassword, verifyPassword } from '../lib/crypto.js';
import { bad, conflict, forbidden, readJson, sendJson, clientIp, unauthorized } from '../lib/http.js';
import { config } from '../config.js';
import { effectiveGroupStatus } from '../model.js';

/* Simple in-memory throttling for auth endpoints: 10 attempts / 10 minutes / IP. */
const attempts = new Map();
const WINDOW = 10 * 60e3;
const MAX = Number(process.env.LK_AUTH_MAX || 30);

function throttle(ip) {
  const now = Date.now();
  const entry = attempts.get(ip);
  if (!entry || now - entry.start > WINDOW) {
    attempts.set(ip, { start: now, count: 1 });
    return;
  }
  entry.count += 1;
  if (entry.count > MAX) throw bad('尝试次数太多，请十分钟后再试', 'too_many_attempts');
}

function normalizeEmail(value) {
  return String(value || '').trim().toLowerCase();
}

function validateRegister(body) {
  const name = String(body.name || '').trim();
  const email = normalizeEmail(body.account ?? body.email);
  const password = String(body.password || '');
  const role = String(body.role || '').trim().slice(0, 24);
  if (name.length < 1) throw bad('填一下你的名字', 'name_required');
  if (name.length > 24) throw bad('名字最多 24 个字', 'name_too_long');
  if (email.length < 1 || email.length > 64 || /\s/.test(email)) throw bad('账号名格式不对', 'bad_email');
  if (password.length < 8) throw bad('密码至少 8 位', 'password_too_short');
  if (password.length > 200) throw bad('密码太长了', 'password_too_long');
  return { name, email, password, role };
}

export async function register(req, res) {
  if (!config.allowPublicRegister) throw forbidden('新用户注册已关闭，请联系管理员获取账号');
  throttle(clientIp(req));
  const body = await readJson(req);
  const { name, email, password, role } = validateRegister(body);

  const seen = db.users().find(u => u.email === email);
  if (seen && !seen.pending) throw conflict('这个账号名已经被使用，直接登录', 'email_taken');

  const passwordHash = await hashPassword(password);
  const user = await db.updateUsers(users => {
    const existing = users.find(u => u.email === email);
    if (existing && !existing.pending) throw conflict('这个账号名已经被使用，直接登录', 'email_taken');
    if (existing && existing.pending) {
      // claim an invited seat: keep the same id so group memberships stay valid
      existing.name = name;
      existing.passwordHash = passwordHash;
      existing.pending = false;
      existing.role = role || existing.role || '组员';
      return existing;
    }
    const created = {
      id: newId('u'),
      name,
      email,
      role: role || '组员',
      passwordHash,
      pending: false,
      createdAt: new Date().toISOString()
    };
    users.push(created);
    return created;
  });
  // A pending seat just became a real account: it now counts toward confirmation.
  // Reopen any confirmed groups so they don't stay confirmed without this person.
  // Published groups stay locked.
  const invitedGroupIds = db.memberships().filter(m => m.userId === user.id).map(m => m.groupId);
  if (invitedGroupIds.length) {
    await db.updateGroups(groups => {
      for (const g of groups) {
        if (g.status === 'confirmed' && invitedGroupIds.includes(g.id)) g.status = 'planning';
      }
    });
  }
  await createSession(res, user.id, req);
  sendJson(res, 201, { user: publicUser(user) });
}

export async function login(req, res) {
  throttle(clientIp(req));
  const body = await readJson(req);
  const email = normalizeEmail(body.account ?? body.email);
  const password = String(body.password || '');
  const user = db.users().find(u => u.email === email);
  if (!user || user.pending || !user.passwordHash) throw unauthorized('账号名或密码不对');
  const ok = await verifyPassword(password, user.passwordHash);
  if (!ok) throw unauthorized('账号名或密码不对');
  await createSession(res, user.id, req);
  sendJson(res, 200, { user: publicUser(user) });
}

export async function logout(req, res) {
  await destroySession(req, res);
  sendJson(res, 200, { ok: true });
}

export async function me(req, res) {
  const user = requireUser(req);
  const memberships = db.memberships().filter(m => m.userId === user.id);
  const groups = memberships
    .map(m => {
      const g = db.groupById(m.groupId);
      return g ? { id: g.id, name: g.name, status: effectiveGroupStatus(g), role: m.role, leader: g.leaderId === user.id } : null;
    })
    .filter(Boolean);
  sendJson(res, 200, { user: publicUser(user), groups });
}

export async function patchMe(req, res) {
  const user = requireUser(req);
  const body = await readJson(req);
  if (body.name !== undefined) {
    const name = String(body.name).trim();
    if (!name || name.length > 24) throw bad('名字长度不对');
  }
  const target = await db.updateUsers(users => {
    const found = users.find(u => u.id === user.id);
    if (body.name !== undefined) found.name = String(body.name).trim();
    if (body.role !== undefined) found.role = String(body.role).trim().slice(0, 24);
    return found;
  });
  // keep membership display names in sync
  await db.updateMemberships(memberships => {
    for (const m of memberships) if (m.userId === user.id) m.name = target.name;
  });
  sendJson(res, 200, { user: publicUser(target) });
}
