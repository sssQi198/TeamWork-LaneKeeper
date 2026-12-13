import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

/** Minimal .env reader: KEY=VALUE, # comments, no interpolation. */
function readEnvFile(file) {
  const out = {};
  try {
    const text = fs.readFileSync(file, 'utf8');
    for (const raw of text.split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line.startsWith('#')) continue;
      const eq = line.indexOf('=');
      if (eq < 1) continue;
      const key = line.slice(0, eq).trim();
      let val = line.slice(eq + 1).trim();
      if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
        val = val.slice(1, -1);
      }
      out[key] = val;
    }
  } catch { /* optional */ }
  return out;
}

const fileEnv = readEnvFile(path.join(ROOT, '.env'));

function env(key, fallback = '') {
  if (process.env[key] !== undefined && process.env[key] !== '') return process.env[key];
  if (fileEnv[key] !== undefined && fileEnv[key] !== '') return fileEnv[key];
  return fallback;
}

function intEnv(key, fallback) {
  const n = Number.parseInt(env(key, ''), 10);
  return Number.isFinite(n) ? n : fallback;
}

const dataDir = path.resolve(ROOT, env('DATA_DIR', 'data'));
fs.mkdirSync(dataDir, { recursive: true });

/** Persisted session secret so logins survive restarts. */
function loadSecret() {
  const configured = env('SESSION_SECRET', '');
  if (configured.length >= 32) return configured;
  const keyFile = path.join(dataDir, 'secret.key');
  try {
    const existing = fs.readFileSync(keyFile, 'utf8').trim();
    if (existing.length >= 32) return existing;
  } catch { /* create below */ }
  const generated = crypto.randomBytes(48).toString('base64url');
  fs.writeFileSync(keyFile, generated, { encoding: 'utf8', mode: 0o600 });
  return generated;
}

export const config = {
  root: ROOT,
  publicDir: path.join(ROOT, 'public'),
  dataDir,
  port: intEnv('PORT', 8787),
  host: env('HOST', '127.0.0.1'),
  publicOrigin: env('PUBLIC_ORIGIN', ''),
  sessionSecret: loadSecret(),
  sessionTtlDays: intEnv('SESSION_TTL_DAYS', 30),
  llm: {
    baseUrl: env('LLM_BASE_URL', ''),
    apiKey: env('LLM_API_KEY', ''),
    model: env('LLM_MODEL', ''),
    timeoutMs: intEnv('LLM_TIMEOUT_MS', 20000)
  },
  github: {
    token: env('GITHUB_TOKEN', ''),
    pollSeconds: intEnv('GITHUB_POLL_SECONDS', 0)
  }
};

export const hasLlm = () => Boolean(config.llm.baseUrl && config.llm.apiKey && config.llm.model);
