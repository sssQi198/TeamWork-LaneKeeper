// node scripts/store.test.mjs — all collections live in unique temporary directories.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Store } from '../server/lib/store.js';
import { Db } from '../server/db.js';

const storageError = e => e.status === 503 && e.code === 'storage_error';
async function fixture(t) {
  const dir = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'lanekeeper-store-test-'));
  t.after(async () => {
    // Verified target: only the unique absolute directory created by this fixture.
    await fs.promises.rm(dir, { recursive: true, force: true });
  });
  return { dir, store: new Store(dir) };
}

test('store: isolated committed snapshots and queued transactions', async t => {
  const { dir, store } = await fixture(t);
  const fallback = [];
  const first = store.read('messages', fallback);
  first.push({ id: 'not-saved' }); fallback.push({ id: 'fallback-mutated' });
  assert.deepEqual(store.read('messages', []), []);
  const input = [{ id: 'committed', nested: { value: 1 } }];
  await store.write('messages', input);
  input[0].nested.value = 2;
  const snapshot = store.read('messages', []);
  snapshot[0].nested.value = 3;
  assert.equal(store.read('messages', [])[0].nested.value, 1);

  let release, entered;
  const started = new Promise(resolve => { entered = resolve; });
  const gate = new Promise(resolve => { release = resolve; });
  const transaction = store.update('messages', [], async draft => {
    draft.push({ id: 'pending' }); entered(); await gate; return draft.at(-1);
  });
  await started;
  assert.equal(store.read('messages', []).length, 1, 'pending draft is invisible');
  release();
  const result = await transaction;
  result.id = 'mutated-result';
  assert.equal(store.read('messages', []).at(-1).id, 'pending');
  await Promise.all(Array.from({ length: 40 }, (_, i) =>
    store.update('messages', [], all => { all.push({ id: `parallel-${i}` }); })));
  assert.equal(store.read('messages', []).length, 42);
  assert.equal(JSON.parse(await fs.promises.readFile(path.join(dir, 'messages.json'))).length, 42);
  await store.flush();
});

test('store: write failure rejects, preserves cache/disk, and later queue work recovers', async t => {
  const { dir, store } = await fixture(t);
  await store.write('messages', [{ id: 'saved' }]);
  const rename = fs.promises.rename;
  let failures = 2;
  fs.promises.rename = async (...args) => {
    if (args[1] === store.file('messages') && failures-- > 0) {
      throw Object.assign(new Error('injected rename denial'), { code: 'EACCES' });
    }
    return rename(...args);
  };
  try {
    await assert.rejects(store.write('messages', [{ id: 'ghost' }]), storageError);
    await assert.rejects(store.flush(), storageError);
    await assert.rejects(store.update('messages', [], all => { all.push({ id: 'ghost2' }); }), storageError);
    assert.deepEqual(store.read('messages', []), [{ id: 'saved' }]);
    assert.deepEqual(JSON.parse(await fs.promises.readFile(store.file('messages'))), [{ id: 'saved' }]);
    await store.update('messages', [], all => { all.push({ id: 'recovered' }); });
    assert.deepEqual(store.read('messages', []).map(m => m.id), ['saved', 'recovered']);
    assert.equal((await fs.promises.readdir(dir)).filter(name => name.endsWith('.tmp')).length, 0);
    await store.flush();
  } finally { fs.promises.rename = rename; }
});

test('db: legacy append snapshots cannot overwrite concurrent chat transactions', async t => {
  const { dir } = await fixture(t);
  const db = new Db(dir);
  await db.saveMessages([{ id: 'existing', text: 'original' }]);
  const staleA = db.messages();
  const staleB = db.messages();
  staleA.push({ id: 'system-A' });
  staleB.push({ id: 'system-B' });
  await Promise.all([
    db.updateMessages(all => { all.push({ id: 'chat' }); }),
    db.saveMessages(staleA),
    db.saveMessages(staleB)
  ]);
  assert.deepEqual(db.messages().map(m => m.id), ['existing', 'chat', 'system-A', 'system-B']);
  assert.equal(new Db(dir).messages().length, 4);
});

test('store: only ENOENT defaults empty; corrupt JSON and read denial propagate and recover', async t => {
  const { dir, store } = await fixture(t);
  assert.deepEqual(store.read('absent', []), []);
  await fs.promises.writeFile(path.join(dir, 'broken.json'), '{invalid');
  assert.throws(() => store.read('broken', []), storageError);
  await assert.rejects(store.update('broken', [], all => { all.push('must not overwrite'); }), storageError);
  assert.equal(await fs.promises.readFile(path.join(dir, 'broken.json'), 'utf8'), '{invalid');
  await fs.promises.writeFile(path.join(dir, 'broken.json'), '["repaired"]');
  assert.deepEqual(store.read('broken', []), ['repaired']);
  const read = fs.readFileSync;
  fs.readFileSync = function (file, ...args) {
    if (file === store.file('denied')) throw Object.assign(new Error('injected read denial'), { code: 'EACCES' });
    return read.call(this, file, ...args);
  };
  try { assert.throws(() => store.read('denied', []), storageError); }
  finally { fs.readFileSync = read; }
  assert.deepEqual(store.read('denied', []), []);
  await store.update('ok', [], all => { all.push('queue recovered'); });
  assert.deepEqual(store.read('ok', []), ['queue recovered']);
});
