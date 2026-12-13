import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

/**
 * Tiny JSON collection store.
 * - one file per collection, atomic replace on write
 * - loaded into memory at boot, flushed after each mutation
 * - single-process safe (the intended deployment: one Node process)
 */
export class Store {
  constructor(dir) {
    this.dir = dir;
    this.cache = new Map();
    this.queue = Promise.resolve();
  }

  file(name) {
    return path.join(this.dir, `${name}.json`);
  }

  read(name, fallback) {
    if (this.cache.has(name)) return this.cache.get(name);
    try {
      const raw = fs.readFileSync(this.file(name), 'utf8');
      const parsed = JSON.parse(raw);
      this.cache.set(name, parsed);
      return parsed;
    } catch {
      this.cache.set(name, fallback);
      return fallback;
    }
  }

  write(name, value) {
    this.cache.set(name, value);
    const tmp = `${this.file(name)}.${process.pid}.${crypto.randomBytes(4).toString('hex')}.tmp`;
    const body = JSON.stringify(value, null, 2);
    this.queue = this.queue.then(async () => {
      await fs.promises.mkdir(this.dir, { recursive: true });
      await fs.promises.writeFile(tmp, body, 'utf8');
      await fs.promises.rename(tmp, this.file(name));
    }).catch(err => {
      console.error(`[store] failed to persist ${name}:`, err.message);
    });
    return this.queue;
  }

  async flush() {
    await this.queue;
  }
}
