// node scripts/chat-reliability-api.test.mjs
// Real HTTP server, deterministic local AI, injected IO faults, isolated temp data.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, writeFile, readFile, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { signSession } from '../server/lib/crypto.js';

const root = fileURLToPath(new URL('../', import.meta.url));
const secret = 'chat-reliability-isolated-session-secret';
const moduleUrl = name => new URL(`../server/${name}.js`, import.meta.url).href;

test('chat reliability: durable idempotency, concurrency and partial success', { timeout: 45000 }, async t => {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'lanekeeper-reliability-test-'));
  let child, exited, base;
  const ready = path.join(dir, 'ready.json');
  const control = path.join(dir, 'fault.txt');
  const callsFile = path.join(dir, 'agent-calls.txt');
  async function stop() {
    if (child && child.exitCode === null && child.signalCode === null) child.kill();
    if (exited) await exited;
    child = null;
  }
  t.after(async () => {
    await stop();
    // Only remove the absolute unique directory allocated above, never real data.
    await rm(dir, { recursive: true, force: true });
  });
  const collections = {
    users: ['member', 'peer'].map(id => ({ id, name: id })),
    sessions: Object.fromEntries(['member', 'peer'].map(id => [id, { userId: id, expiresAt: '2099-01-01T00:00:00.000Z' }])),
    groups: ['main', 'other'].map(id => ({ id, leaderId: 'member', name: id })),
    memberships: ['main', 'other'].flatMap(groupId => ['member', 'peer'].map(userId => ({
      id: `${groupId}-${userId}`, groupId, userId, name: userId
    }))),
    messages: []
  };
  await Promise.all(Object.entries(collections).map(([name, value]) => writeFile(path.join(dir, `${name}.json`), JSON.stringify(value))));
  await writeFile(control, '');
  await writeFile(callsFile, '');

  async function start() {
    await rm(ready, { force: true }); // verified path is a file inside our temp directory
    const bootstrap = `
      import fs from 'node:fs';
      import path from 'node:path';
      import { once } from 'node:events';
      import { setTimeout as delay } from 'node:timers/promises';
      const control = ${JSON.stringify(control)};
      const mode = () => fs.readFileSync(control, 'utf8');
      const rename = fs.promises.rename;
      fs.promises.rename = async (from, to) => {
        if (path.basename(to) === 'messages.json') {
          const last = JSON.parse(fs.readFileSync(from, 'utf8')).at(-1);
          if (mode() === 'user-write' || (mode() === 'reply-write' && last?.replyToMessageId)) {
            throw Object.assign(new Error('injected storage denial'), { code: 'EACCES' });
          }
        }
        return rename(from, to);
      };
      const { config } = await import(${JSON.stringify(moduleUrl('config'))});
      config.llm.apiKey = 'local-test-only';
      globalThis.fetch = async () => {
        await delay(120);
        return new Response(JSON.stringify({ choices: [{ message: { content: 'isolated AI reply' } }] }), { status: 200 });
      };
      const { db } = await import(${JSON.stringify(moduleUrl('db'))});
      const tasksOf = db.tasksOf.bind(db);
      db.tasksOf = (...args) => {
        fs.appendFileSync(${JSON.stringify(callsFile)}, 'call\\n');
        if (mode() === 'generation') throw new Error('injected generation failure');
        return tasksOf(...args);
      };
      const { server } = await import(${JSON.stringify(moduleUrl('index'))});
      if (!server.listening) await once(server, 'listening');
      await fs.promises.writeFile(${JSON.stringify(ready)}, JSON.stringify(server.address()));
    `;
    child = spawn(process.execPath, ['--input-type=module', '-e', bootstrap], {
      cwd: root, stdio: ['ignore', 'ignore', 'inherit'],
      env: { ...process.env, DATA_DIR: dir, SESSION_SECRET: secret, PORT: '0', HOST: '127.0.0.1' }
    });
    let spawnError;
    child.on('error', err => { spawnError = err; });
    exited = once(child, 'close');
    base = undefined;
    for (let i = 0; i < 100; i++) {
      if (spawnError) throw spawnError;
      if (child.exitCode !== null || child.signalCode !== null) throw new Error(`server exited: ${child.exitCode}`);
      try {
        const { port } = JSON.parse(await readFile(ready, 'utf8'));
        base = `http://127.0.0.1:${port}`;
        if ((await fetch(`${base}/api/health`)).ok) return;
      } catch {}
      await delay(30);
    }
    throw new Error('isolated server did not start');
  }
  async function request(method, body, user = 'member', group = 'main') {
    const response = await fetch(`${base}/api/groups/${group}/messages`, {
      method, headers: { cookie: `lk_session=${signSession(user, secret)}`, 'content-type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }), signal: AbortSignal.timeout(5000)
    });
    return { status: response.status, body: await response.json() };
  }
  const post = (text, clientMessageId, user, group) => request('POST', { text, ...(clientMessageId === undefined ? {} : { clientMessageId }) }, user, group);
  const countCalls = async () => (await readFile(callsFile, 'utf8')).split('\n').filter(Boolean).length;
  const diskMessages = async () => JSON.parse(await readFile(path.join(dir, 'messages.json'), 'utf8'));
  await start();

  await t.test('optional legacy id; strict invalid keys; conditional view fields', async () => {
    for (const id of ['', 'short', 'a'.repeat(129), 'invalid id', 'invalid/ID', '中文标识12345678', 12345678, null, {}, []]) {
      const result = await post('invalid', id);
      assert.equal(result.status, 400); assert.equal(result.body.code, 'invalid_client_message_id');
    }
    const legacy = await post('legacy');
    assert.equal(legacy.status, 201);
    assert.equal(legacy.body.agentStatus, 'not_requested');
    assert.equal(legacy.body.reply, null);
    assert.equal(Object.hasOwn(legacy.body.message, 'clientMessageId'), false);
    assert.equal(Object.hasOwn(legacy.body.message, 'replyToMessageId'), false);
    assert.equal(Object.hasOwn(legacy.body, 'agentError'), false);
    assert.notEqual((await post('legacy')).body.message.id, legacy.body.message.id);
    assert.equal((await post('max id', 'a'.repeat(128))).status, 201);
  });

  let original;
  await t.test('concurrent same key shares user and in-flight AI; conflicts return 409', async () => {
    const before = await countCalls();
    const pending = Array.from({ length: 8 }, () => post('@agent same key', 'same-key_123'));
    const results = await Promise.all(pending);
    original = results[0].body;
    for (const result of results) { assert.equal(result.status, 201); assert.deepEqual(result.body, original); }
    assert.equal(original.agentStatus, 'completed');
    assert.equal(original.message.clientMessageId, 'same-key_123');
    assert.equal(original.reply.replyToMessageId, original.message.id);
    assert.equal(await countCalls(), before + 1);
    assert.deepEqual((await post('  @agent same key  ', 'same-key_123')).body, original);
    const conflict = await post('different', 'same-key_123');
    assert.equal(conflict.status, 409); assert.equal(conflict.body.code, 'idempotency_conflict');
    const concurrent = await Promise.all([post('@agent active', 'active-key_123'), post('conflicting active', 'active-key_123')]);
    assert.deepEqual(concurrent.map(r => r.status), [201, 409]);
  });

  await t.test('different keys and legacy sends do not lose concurrent appends; key scoped per user/group', async () => {
    const before = (await diskMessages()).length;
    const results = await Promise.all(Array.from({ length: 18 }, (_, i) => post(`parallel ${i}`, i < 12 ? `parallel_${i}` : undefined)));
    assert.ok(results.every(r => r.status === 201));
    assert.equal(new Set(results.map(r => r.body.message.id)).size, 18);
    assert.equal((await diskMessages()).length, before + 18);
    const aiResults = await Promise.all(Array.from({ length: 4 }, (_, i) => post(`@agent parallel AI ${i}`, `parallel_ai_${i}`)));
    assert.ok(aiResults.every(r => r.status === 201 && r.body.agentStatus === 'completed'));
    assert.equal((await diskMessages()).length, before + 26);
    const stored = await diskMessages();
    for (const result of aiResults) {
      assert.equal(stored.filter(m => m.replyToMessageId === result.body.message.id).length, 1);
    }
    const scoped = await Promise.all([post('other user', 'same-key_123', 'peer'), post('other group', 'same-key_123', 'member', 'other')]);
    assert.ok(scoped.every(r => r.status === 201));
    assert.notEqual(scoped[0].body.message.id, scoped[1].body.message.id);
  });

  await t.test('real server restart returns original reply without another AI call', async () => {
    const before = await countCalls();
    await stop(); await start();
    assert.deepEqual((await post('@agent same key', 'same-key_123')).body, original);
    assert.equal(await countCalls(), before);
    const conflict = await post('restart conflict', 'same-key_123');
    assert.equal(conflict.status, 409);
  });

  await t.test('failed user persistence yields 503, no GET/cache ghost; same-key retry recovers', async () => {
    const before = await diskMessages();
    await writeFile(control, 'user-write');
    const failed = await post('@agent not yet sent', 'recover-key_123');
    assert.equal(failed.status, 503); assert.equal(failed.body.code, 'storage_error');
    assert.deepEqual(await diskMessages(), before);
    assert.equal((await request('GET')).body.messages.some(m => m.clientMessageId === 'recover-key_123'), false);
    await writeFile(control, '');
    const recovered = await post('@agent not yet sent', 'recover-key_123');
    assert.equal(recovered.status, 201); assert.equal(recovered.body.agentStatus, 'completed');
    assert.deepEqual((await post('@agent not yet sent', 'recover-key_123')).body, recovered.body);
  });

  for (const fault of ['reply-write', 'generation']) {
    await t.test(`${fault}: user remains successful, retries/restart never repeat user or AI`, async () => {
      const key = `failure_${fault}`;
      const before = (await diskMessages()).length;
      const calls = await countCalls();
      await writeFile(control, fault);
      const result = await post('@agent partial success', key);
      assert.equal(result.status, 201);
      assert.equal(result.body.agentStatus, 'failed'); assert.equal(result.body.reply, null);
      assert.equal(result.body.agentError.code, fault === 'reply-write' ? 'storage_error' : 'agent_failed');
      assert.equal((await diskMessages()).length, before + 1);
      assert.equal((await request('GET')).body.messages.filter(m => m.clientMessageId === key).length, 1);
      await writeFile(control, '');
      const duplicate = await post('@agent partial success', key);
      assert.deepEqual(duplicate.body.message, result.body.message);
      assert.equal(duplicate.body.agentStatus, 'failed');
      await stop(); await start();
      const restarted = await post('@agent partial success', key);
      assert.deepEqual(restarted.body.message, result.body.message);
      assert.equal(restarted.body.agentStatus, 'failed'); assert.equal(restarted.body.reply, null);
      assert.equal((await diskMessages()).length, before + 1);
      assert.equal(await countCalls(), calls + 1);
    });
  }

  await t.test('corrupt message JSON returns storage_error on GET and POST, never overwritten', async () => {
    await stop();
    await writeFile(path.join(dir, 'messages.json'), '{corrupt');
    await start();
    for (const result of [await request('GET'), await post('must not overwrite', 'corrupt_123')]) {
      assert.equal(result.status, 503); assert.equal(result.body.code, 'storage_error');
    }
    assert.equal(await readFile(path.join(dir, 'messages.json'), 'utf8'), '{corrupt');
  });
});
