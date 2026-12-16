import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { HttpError } from './http.js';

const copy = value => structuredClone(value);
function storageError(cause) {
  const error = new HttpError(503, '数据存储暂时不可用，请稍后重试', 'storage_error');
  error.cause = cause;
  return error;
}

/** Single-process JSON store. Only committed snapshots are visible to readers. */
export class Store {
  constructor(dir) {
    this.dir = dir;
    this.cache = new Map();
    this.queue = Promise.resolve();
    this.lastOperation = this.queue;
  }

  file(name) { return path.join(this.dir, `${name}.json`); }

  read(name, fallback) {
    if (this.cache.has(name)) return copy(this.cache.get(name));
    let value;
    try {
      value = JSON.parse(fs.readFileSync(this.file(name), 'utf8'));
    } catch (err) {
      if (err.code !== 'ENOENT') throw storageError(err);
      value = copy(fallback);
    }
    this.cache.set(name, copy(value));
    return copy(value);
  }

  enqueue(operation) {
    const result = this.queue.then(operation);
    // Recover the scheduling tail, but return the original rejection to the caller.
    this.queue = result.catch(() => {});
    this.lastOperation = result;
    return result;
  }

  async commit(name, value) {
    const tmp = `${this.file(name)}.${process.pid}.${crypto.randomBytes(4).toString('hex')}.tmp`;
    let tmpHandle;
    let dirHandle;
    try {
      const body = JSON.stringify(value, null, 2);
      await fs.promises.mkdir(this.dir, { recursive: true });
      tmpHandle = await fs.promises.open(tmp, 'w');
      await tmpHandle.writeFile(body, 'utf8');
      await tmpHandle.sync();
      await tmpHandle.close();
      tmpHandle = null;
      await fs.promises.rename(tmp, this.file(name));
      dirHandle = await fs.promises.open(this.dir, 'r');
      await dirHandle.sync();
      await dirHandle.close();
      dirHandle = null;
      this.cache.set(name, copy(value));
    } catch (err) {
      // Best-effort cleanup must never hide the original write failure.
      if (tmpHandle) { try { await tmpHandle.close(); } catch {} }
      if (dirHandle) { try { await dirHandle.close(); } catch {} }
      try { await fs.promises.unlink(tmp); } catch {}
      throw storageError(err);
    }
  }

  write(name, value) {
    const snapshot = copy(value);
    return this.enqueue(() => this.commit(name, snapshot));
  }

  /** Run a mutation against the latest committed copy, inside the write queue. */
  update(name, fallback, mutate) {
    return this.enqueue(async () => {
      const draft = this.read(name, fallback);
      const result = await mutate(draft);
      await this.commit(name, draft);
      return copy(result);
    });
  }

  async flush() { await this.lastOperation; }
}
