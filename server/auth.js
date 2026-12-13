import { db, newId } from './db.js';
import { config } from './config.js';
import { signSession, readSignedSession, randomToken } from './lib/crypto.js';
import { unauthorized } from './lib/http.js';
import { setCookie } from './lib/http.js';

const COOKIE = 'lk_session';

export async function createSession(res, userId) {
  const sessions = db.sessions();
  const id = randomToken(32);
  const now = Date.now();
  sessions[id] = {
    userId,
    createdAt: new Date(now).toISOString(),
    expiresAt: new Date(now + config.sessionTtlDays * 86400e3).toISOString()
  };
  // opportunistic cleanup
  for (const [k, v] of Object.entries(sessions)) {
    if (Date.parse(v.expiresAt) < now) delete sessions[k];
  }
  await db.saveSessions(sessions);
  setCookie(res, COOKIE, signSession(id, config.sessionSecret), {
    maxAge: config.sessionTtlDays * 86400,
    secure: /^https:/.test(config.publicOrigin)
  });
  return id;
}

export async function destroySession(req, res) {
  const raw = req.headers.cookie || '';
  const match = raw.split(';').map(s => s.trim()).find(s => s.startsWith(COOKIE + '='));
  if (match) {
    const value = decodeURIComponent(match.slice(COOKIE.length + 1));
    const id = readSignedSession(value, config.sessionSecret);
    if (id) {
      const sessions = db.sessions();
      delete sessions[id];
      await db.saveSessions(sessions);
    }
  }
  setCookie(res, COOKIE, '', { maxAge: 0 });
}

export function currentSession(req) {
  const raw = req.headers.cookie || '';
  const match = raw.split(';').map(s => s.trim()).find(s => s.startsWith(COOKIE + '='));
  if (!match) return null;
  const id = readSignedSession(decodeURIComponent(match.slice(COOKIE.length + 1)), config.sessionSecret);
  if (!id) return null;
  const session = db.sessions()[id];
  if (!session) return null;
  if (Date.parse(session.expiresAt) < Date.now()) return null;
  const user = db.userById(session.userId);
  if (!user) return null;
  return { sessionId: id, user };
}

export function requireUser(req) {
  const ctx = currentSession(req);
  if (!ctx) throw unauthorized();
  return ctx.user;
}

export function publicUser(u) {
  if (!u) return null;
  return { id: u.id, name: u.name, email: u.email, role: u.role, createdAt: u.createdAt };
}
