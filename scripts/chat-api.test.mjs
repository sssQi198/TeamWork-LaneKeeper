// Standalone integration tests: node scripts/chat-api.test.mjs
// Also supports node --test; direct execution avoids test-runner pipes in sandboxes.
// Uses only Node built-ins; all data and the short-lived server belong to this test.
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
import { createMessagePoller, mergeMessages } from '../public/js/chat-sync.js';

const root = fileURLToPath(new URL('../', import.meta.url));
const serverUrl = new URL('../server/index.js', import.meta.url).href;
const secret = 'chat-api-test-session-secret-isolated-123456';
const timestamp = '2025-01-01T00:00:00.000Z';
const messages = Array.from({ length: 451 }, (_, i) => ({
  // Deliberately not lexicographically sorted; every message has the same timestamp.
  id: `msg_${String(451 - i).padStart(4, '0')}`,
  groupId: 'main', userId: 'member', authorName: 'Member',
  text: `message ${i}`, createdAt: timestamp
}));
const foreign = {
  id: 'foreign-secret-id', groupId: 'private', userId: 'outsider',
  authorName: 'Private', text: 'private secret text', createdAt: timestamp
};
const ids = list => list.map(m => m.id);

async function startServer(t) {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'lanekeeper-chat-test-'));
  let child;
  let exited;
  t.after(async () => {
    if (child && child.exitCode === null && child.signalCode === null) child.kill();
    if (exited) await exited;
    // dir is the absolute, unique directory created above; never touch application data.
    await rm(dir, { recursive: true, force: true });
  });
  const sessions = Object.fromEntries(['member', 'peer', 'outsider'].map(userId => [userId, {
    userId, createdAt: timestamp, expiresAt: '2099-01-01T00:00:00.000Z'
  }]));
  const collections = {
    users: [{ id: 'member', name: 'Member' }, { id: 'peer', name: 'Peer' }, { id: 'outsider', name: 'Outsider' }],
    sessions,
    groups: ['main', 'private', 'empty', 'exact', 'legacy'].map(id => ({ id, leaderId: 'member' })),
    memberships: ['main', 'empty', 'exact', 'legacy'].map(groupId => ({
      id: `membership-${groupId}`, groupId, userId: 'member', name: 'Member'
    })).concat(
      { id: 'main-peer', groupId: 'main', userId: 'peer', name: 'Peer' },
      { id: 'private-membership', groupId: 'private', userId: 'outsider', name: 'Outsider' }
    ),
    // Interleave another group's records to exercise group-local storage ordering.
    messages: [...messages.slice(0, 30), foreign, ...messages.slice(30),
      ...Array.from({ length: 200 }, (_, i) => ({ ...messages[i], id: `exact-${i}`, groupId: 'exact' })),
      ...Array.from({ length: 205 }, (_, i) => ({
        ...messages[i], id: `legacy-${i}`, groupId: 'legacy',
        // Newer timestamps outside the tail must not reappear via the legacy filter.
        createdAt: i < 5 ? '2026-01-01T00:00:00.000Z' : timestamp
      }))]
  };
  await Promise.all(Object.entries(collections).map(([name, data]) =>
    writeFile(path.join(dir, `${name}.json`), JSON.stringify(data))));

  const ready = path.join(dir, 'ready.json');
  // PORT=0 lets the OS allocate a port. Read server.address(), not index.js's URL log.
  // No child stdio pipes: compatible with Windows confined-process environments.
  const bootstrap = `
    import { once } from 'node:events';
    import { writeFile } from 'node:fs/promises';
    const { config } = await import(${JSON.stringify(new URL('../server/config.js', import.meta.url).href)});
    config.llm.apiKey = ''; // Never contact an external model from regression tests.
    const { server } = await import(${JSON.stringify(serverUrl)});
    if (!server.listening) await once(server, 'listening');
    await writeFile(process.env.CHAT_TEST_READY, JSON.stringify(server.address()));
  `;
  child = spawn(process.execPath, ['--input-type=module', '-e', bootstrap], {
    cwd: root,
    stdio: ['ignore', 'ignore', 'inherit'],
    env: { ...process.env, DATA_DIR: dir, SESSION_SECRET: secret, PORT: '0', HOST: '127.0.0.1', CHAT_TEST_READY: ready, ALLOW_PUBLIC_REGISTER: 'true' }
  });
  let spawnError;
  child.on('error', error => { spawnError = error; });
  exited = once(child, 'close');
  let base;
  for (let attempt = 0; attempt < 100; attempt++) {
    if (spawnError) throw spawnError;
    if (child.exitCode !== null || child.signalCode !== null) throw new Error(`Test server exited: ${child.exitCode}`);
    try {
      const { port } = JSON.parse(await readFile(ready, 'utf8'));
      base = `http://127.0.0.1:${port}`;
      const response = await fetch(`${base}/api/health`, { signal: AbortSignal.timeout(1000) });
      if (response.ok && (await response.json()).ok) break;
      base = undefined;
    } catch { base = undefined; }
    await delay(50);
  }
  assert.ok(base, 'isolated server becomes healthy within the startup deadline');
  async function get(groupId = 'main', query = '', userId = 'member') {
    const headers = userId ? { cookie: `lk_session=${signSession(userId, secret)}` } : {};
    const response = await fetch(`${base}/api/groups/${groupId}/messages${query}`, {
      headers, signal: AbortSignal.timeout(5000)
    });
    return { status: response.status, body: await response.json() };
  }
  get.post = async (text, userId = 'peer') => {
    const response = await fetch(`${base}/api/groups/main/messages`, {
      method: 'POST',
      headers: { cookie: `lk_session=${signSession(userId, secret)}`, 'content-type': 'application/json' },
      body: JSON.stringify({ text }), signal: AbortSignal.timeout(5000)
    });
    return { status: response.status, body: await response.json() };
  };
  get.base = base;
  return get;
}

function checkPage(result, expected, hasMore, emptyCursor = null) {
  assert.equal(result.status, 200);
  assert.deepEqual(ids(result.body.messages), ids(expected));
  assert.equal(result.body.nextCursor, expected.length ? expected.at(-1).id : emptyCursor);
  assert.equal(result.body.hasMore, hasMore);
}

test('chat messages API: reliable cursors and legacy compatibility', { timeout: 30000 }, async t => {
  const get = await startServer(t);

  await t.test('explicit empty cursor starts at first message, ahead of legacy after', async () => {
    const result = await get('main', '?afterId=&after=2099-01-01T00:00:00Z');
    checkPage(result, messages.slice(0, 200), true);
    assert.deepEqual(result.body.messages[0], {
      id: messages[0].id, authorId: 'member', authorName: 'Member',
      text: 'message 0', at: timestamp, agent: false
    });
  });

  await t.test('pages over 200 same-millisecond messages without gaps, duplicates or sorting', async () => {
    let cursor = '';
    const collected = [];
    const sizes = [];
    for (let page = 0; page < 4; page++) {
      const result = await get('main', `?afterId=${encodeURIComponent(cursor)}`);
      assert.equal(result.status, 200);
      sizes.push(result.body.messages.length);
      collected.push(...result.body.messages);
      cursor = result.body.nextCursor;
      if (!result.body.hasMore) break;
    }
    assert.deepEqual(sizes, [200, 200, 51]);
    assert.deepEqual(ids(collected), ids(messages));
    assert.equal(new Set(ids(collected)).size, messages.length);
    checkPage(await get('main', `?afterId=${cursor}`), [], false, cursor);
  });

  await t.test('cursor before the latest 200 still returns the immediate successor', async () => {
    checkPage(await get('main', `?afterId=${messages[0].id}&after=2099-01-01`), messages.slice(1, 201), true);
  });

  await t.test('exactly 200 messages and empty groups report no more pages', async () => {
    const exact = await get('exact', '?afterId=');
    assert.equal(exact.status, 200);
    assert.equal(exact.body.messages.length, 200);
    assert.equal(exact.body.nextCursor, 'exact-199');
    assert.equal(exact.body.hasMore, false);
    checkPage(await get('empty', '?afterId='), [], false);
    checkPage(await get('empty'), [], false);
  });

  await t.test('unknown, whitespace and foreign-group cursors fail identically without leaking records', async () => {
    let unknown;
    for (const cursor of ['missing-id', foreign.id, ' ']) {
      const result = await get('main', `?afterId=${encodeURIComponent(cursor)}`);
      assert.equal(result.status, 400);
      assert.equal(result.body.code, 'invalid_cursor');
      assert.equal(result.body.messages, undefined);
      if (unknown) assert.deepEqual(result.body, unknown);
      unknown = result.body;
    }
    assert.equal((await get('empty', '?afterId=missing')).status, 400);
  });

  await t.test('authentication and group membership are checked before cursor validation', async () => {
    for (const query of ['', '?afterId=', '?afterId=missing-id', `?afterId=${foreign.id}`]) {
      const anonymous = await get('main', query, null);
      assert.equal(anonymous.status, 401);
      assert.equal(anonymous.body.code, 'unauthorized');
      const forbidden = await get('main', query, 'outsider');
      assert.equal(forbidden.status, 403);
      assert.equal(forbidden.body.code, 'forbidden');
      assert.equal(forbidden.body.messages, undefined);
    }
    assert.equal((await get('private', '?afterId=')).status, 403);
    assert.equal((await get('nonexistent', '?afterId=missing')).status, 404);
  });

  await t.test('no afterId preserves latest-200 behavior and ignores invalid legacy dates', async () => {
    for (const query of ['', '?after=', '?after=not-a-date', '?after=2024-12-31T23:59:59.999Z']) {
      checkPage(await get('main', query), messages.slice(-200), false);
    }
  });

  await t.test('legacy after retains strict timestamp comparison after taking latest 200', async () => {
    checkPage(await get('main', `?after=${encodeURIComponent(timestamp)}`), [], false);
    checkPage(await get('main', '?after=2099-01-01T00:00:00.000Z'), [], false);
    checkPage(await get('legacy', '?after=2025-06-01T00:00:00.000Z'), [], false);
  });

  await t.test('two real clients automatically receive group and agent messages without refreshing', async () => {
    const received = { member: [], peer: [] }, failures = [];
    const pollers = ['member', 'peer'].map(userId => {
      const poller = createMessagePoller({
        intervalMs: 20,
        fetchPage: async (gid, cursor) => {
          const result = await get(gid, `?afterId=${encodeURIComponent(cursor)}`, userId);
          if (result.status !== 200) throw Object.assign(new Error('HTTP error'), { status: result.status, code: result.body.code });
          return result.body;
        },
        onMessages: (_gid, list) => { received[userId] = mergeMessages(received[userId], list); },
        onStatus: status => { if (['retrying', 'unavailable'].includes(status)) failures.push(status); }
      });
      poller.start('main', messages.at(-1).id);
      return poller;
    });
    try {
      const first = await get.post('来自另一位组员的消息');
      assert.equal(first.status, 201);
      const second = await get.post('@管家 离截止还有多久？', 'member');
      assert.equal(second.status, 201); assert.ok(second.body.reply?.agent);
      const expected = [first.body.message.id, second.body.message.id, second.body.reply.id];
      for (let i = 0; i < 100; i++) {
        if (Object.values(received).every(list => expected.every(id => list.some(m => m.id === id)))) break;
        await delay(20);
      }
      for (const list of Object.values(received)) {
        assert.deepEqual(new Set(ids(list)), new Set(expected));
        assert.equal(list.length, expected.length);
      }
      assert.deepEqual(failures, []);
    } finally { for (const poller of pollers) poller.stop(); }
  });

  await t.test('existing application smoke suite still passes using isolated data', async () => {
    const child = spawn(process.execPath, ['scripts/test.mjs', get.base], { cwd: root, stdio: 'inherit' });
    t.after(() => { if (child.exitCode === null && child.signalCode === null) child.kill(); });
    const [code] = await once(child, 'close');
    assert.equal(code, 0);
  });
});
