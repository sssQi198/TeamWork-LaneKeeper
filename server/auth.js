import { db, newId } from './db.js';
import { config } from './config.js';
import { signSession, readSignedSession, randomToken } from './lib/crypto.js';
import { unauthorized } from './lib/http.js';
import { setCookie } from './lib/http.js';

const COOKIE = 'lk_session';

function isHttpsRequest(req) {
  if (!req) return /^https:/.test(config.publicOrigin);
  if (req.socket?.encrypted) return true;
  const proto = String(req.headers?.['x-forwarded-proto'] || '').split(',')[0].trim().toLowerCase();
  if (proto === 'https') return true;
  const origin = String(req.headers?.origin || '').trim().toLowerCase();
  if (origin.startsWith('https://')) return true;
  return false;
}

export async function createSession(res, userId, req) {
  const id = randomToken(32);
  const now = Date.now();
  await db.updateSessions(sessions => {
    sessions[id] = {
      userId,
      createdAt: new Date(now).toISOString(),
      expiresAt: new Date(now + config.sessionTtlDays * 86400e3).toISOString()
    };
    // opportunistic cleanup
    for (const [k, v] of Object.entries(sessions)) {
      if (Date.parse(v.expiresAt) < now) delete sessions[k];
    }
  });
  setCookie(res, COOKIE, signSession(id, config.sessionSecret), {
    maxAge: config.sessionTtlDays * 86400,
    secure: isHttpsRequest(req)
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
      await db.updateSessions(sessions => { delete sessions[id]; });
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
