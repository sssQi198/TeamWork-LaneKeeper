// node scripts/chat-history-api.test.mjs (also supports node --test)
// Real HTTP with a unique temporary DATA_DIR; never opens application data.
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
const moduleUrl = name => new URL(`../server/${name}.js`, import.meta.url).href;
const secret = 'chat-history-isolated-session-secret';
const timestamp = '2025-01-01T00:00:00.000Z';
const messages = Array.from({ length: 451 }, (_, i) => ({
  id: `msg_${String(451 - i).padStart(4, '0')}`,
  groupId: 'main', userId: 'member', authorName: 'Member',
  text: `message ${i}`, createdAt: timestamp
}));
const foreign = { ...messages[0], id: 'foreign-secret-id', groupId: 'private', text: 'secret' };
const exact = messages.slice(0, 80).map((m, i) => ({ ...m, id: `exact-${i}`, groupId: 'exact' }));
const short = messages.slice(0, 17).map((m, i) => ({ ...m, id: `short-${i}`, groupId: 'short' }));
const ids = list => list.map(m => m.id);

async function startServer(t) {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'lanekeeper-history-test-'));
  let child, exited;
  t.after(async () => {
    if (child && child.exitCode === null && child.signalCode === null) child.kill();
    if (exited) await exited;
    // Verified absolute unique directory created above, not the real DATA_DIR.
    await rm(dir, { recursive: true, force: true });
  });
  const groups = ['main', 'private', 'empty', 'exact', 'short', 'single-read'];
  const collections = {
    users: ['member', 'outsider'].map(id => ({ id, name: id })),
    sessions: Object.fromEntries(['member', 'outsider'].map(userId => [userId, {
      userId, expiresAt: '2099-01-01T00:00:00.000Z'
    }])),
    groups: groups.map(id => ({ id, name: id, leaderId: 'member' })),
    memberships: groups.filter(id => id !== 'private').map(groupId => ({
      id: `membership-${groupId}`, groupId, userId: 'member', name: 'Member'
    })).concat({ id: 'private-member', groupId: 'private', userId: 'outsider', name: 'Outsider' }),
    messages: [...messages.slice(0, 30), foreign, ...messages.slice(30), ...exact, ...short,
      ...messages.slice(0, 81).map((m, i) => ({ ...m, id: `single-${i}`, groupId: 'single-read' }))]
  };
  await Promise.all(Object.entries(collections).map(([name, value]) =>
    writeFile(path.join(dir, `${name}.json`), JSON.stringify(value))));
  const ready = path.join(dir, 'ready.json');
  const bootstrap = `
    import { once } from 'node:events';
    import { writeFile } from 'node:fs/promises';
    const { config } = await import(${JSON.stringify(moduleUrl('config'))});
    config.llm.apiKey = '';
    const { db } = await import(${JSON.stringify(moduleUrl('db'))});
    const messages = db.messages.bind(db);
    // A second read drops this group's messages: detects split snapshot reads.
    let reads = 0;
    db.messages = () => {
      const all = messages();
      return ++reads % 2 === 0 ? all.filter(m => m.groupId !== 'single-read') : all;
    };
    const { server } = await import(${JSON.stringify(moduleUrl('index'))});
    if (!server.listening) await once(server, 'listening');
    await writeFile(${JSON.stringify(ready)}, JSON.stringify(server.address()));
  `;
  child = spawn(process.execPath, ['--input-type=module', '-e', bootstrap], {
    cwd: root, stdio: ['ignore', 'ignore', 'inherit'],
    env: { ...process.env, DATA_DIR: dir, SESSION_SECRET: secret, PORT: '0', HOST: '127.0.0.1' }
  });
  let spawnError;
  child.on('error', error => { spawnError = error; });
  exited = once(child, 'close');
  let base;
  for (let i = 0; i < 100; i++) {
    if (spawnError) throw spawnError;
    if (child.exitCode !== null || child.signalCode !== null) throw new Error(`server exited: ${child.exitCode}`);
    try {
      const { port } = JSON.parse(await readFile(ready, 'utf8'));
      base = `http://127.0.0.1:${port}`;
      if ((await fetch(`${base}/api/health`, { signal: AbortSignal.timeout(1000) })).ok) break;
      base = undefined;
    } catch { base = undefined; }
    await delay(30);
  }
  assert.ok(base, 'isolated HTTP server starts');
  async function request(group = 'main', query = '?beforeId=', user = 'member', snapshot = false, body) {
    const response = await fetch(`${base}/api/groups/${group}${snapshot ? '' : '/messages'}${query}`, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { ...(user ? { cookie: `lk_session=${signSession(user, secret)}` } : {}), 'content-type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }), signal: AbortSignal.timeout(5000)
    });
    return { status: response.status, body: await response.json() };
  }
  return request;
}

function checkPage(result, expected, hasMore, emptyCursor = null) {
  assert.equal(result.status, 200);
  assert.deepEqual(ids(result.body.messages), ids(expected));
  assert.deepEqual(Object.keys(result.body).sort(), ['hasMore', 'messages', 'previousCursor']);
  assert.equal(result.body.previousCursor, expected.length ? expected[0].id : emptyCursor);
  assert.equal(result.body.hasMore, hasMore);
}

test('chat history: insertion-order backwards pagination and snapshot metadata', { timeout: 30000 }, async t => {
  const request = await startServer(t);

  await t.test('snapshot messages and history metadata share exactly one read', async () => {
    // This is the first messages read; the next returns an empty single-read group.
    const first = await request('single-read', '', 'member', true);
    assert.equal(first.status, 200);
    assert.deepEqual(ids(first.body.messages), Array.from({ length: 80 }, (_, i) => `single-${i + 1}`));
    assert.deepEqual(first.body.messageHistory, { beforeId: 'single-1', hasMore: true });
    const second = await request('single-read', '', 'member', true);
    assert.deepEqual(second.body.messages, []);
    assert.deepEqual(second.body.messageHistory, { beforeId: '', hasMore: false });
  });

  await t.test('451 reverse-ID same-millisecond records page backwards without gaps or duplicates', async () => {
    let cursor = '', collected = [];
    const sizes = [];
    for (let page = 0; page < 7; page++) {
      const end = messages.length - collected.length;
      const result = await request('main', `?beforeId=${encodeURIComponent(cursor)}`);
      checkPage(result, messages.slice(Math.max(0, end - 80), end), end > 80);
      sizes.push(result.body.messages.length);
      collected = [...result.body.messages, ...collected];
      cursor = result.body.previousCursor;
      if (!result.body.hasMore) break;
    }
    assert.deepEqual(sizes, [80, 80, 80, 80, 80, 51]);
    assert.deepEqual(ids(collected), ids(messages));
    assert.equal(new Set(ids(collected)).size, 451);
    checkPage(await request('main', `?beforeId=${cursor}`), [], false, cursor);
  });

  await t.test('empty, exactly 80, fewer than 80 and earliest cursors', async () => {
    for (const [group, list] of [['empty', []], ['exact', exact], ['short', short]]) {
      checkPage(await request(group), list, false);
      if (list.length) {
        checkPage(await request(group, `?beforeId=${list[0].id}`), [], false, list[0].id);
        checkPage(await request(group, `?beforeId=${list.at(-1).id}`), list.slice(0, -1), false);
      }
    }
  });

  await t.test('snapshot latest 80 and metadata preserve group-local storage order', async () => {
    for (const [group, all] of [['main', messages], ['empty', []], ['exact', exact], ['short', short]]) {
      const result = await request(group, '', 'member', true);
      assert.equal(result.status, 200);
      assert.deepEqual(ids(result.body.messages), ids(all.slice(-80)));
      assert.deepEqual(result.body.messageHistory, { beforeId: all.slice(-80)[0]?.id || '', hasMore: all.length > 80 });
    }
  });

  await t.test('unknown and foreign cursors fail identically; no private content leaks', async () => {
    let error;
    for (const cursor of ['unknown', foreign.id, ' ']) {
      const result = await request('main', `?beforeId=${encodeURIComponent(cursor)}`);
      assert.equal(result.status, 400);
      assert.equal(result.body.code, 'invalid_cursor');
      assert.equal(result.body.messages, undefined);
      if (error) assert.deepEqual(result.body, error);
      error = result.body;
    }
    assert.equal((await request('empty', '?beforeId=unknown')).body.code, 'invalid_cursor');
  });

  const ambiguous = ['?beforeId=&afterId=', '?beforeId=&after=', '?beforeId=unknown&afterId=x', '?beforeId=unknown&after=invalid', '?afterId=&after=&beforeId='];
  await t.test('beforeId conflicts with either forward parameter by presence', async () => {
    for (const query of ambiguous) {
      const result = await request('main', query);
      assert.equal(result.status, 400);
      assert.equal(result.body.code, 'bad_request');
    }
  });

  await t.test('login and group access checks precede cursor and ambiguity validation', async () => {
    for (const query of ['?beforeId=', '?beforeId=unknown', `?beforeId=${foreign.id}`, ...ambiguous]) {
      for (const [user, status, code] of [[null, 401, 'unauthorized'], ['outsider', 403, 'forbidden']]) {
        const result = await request('main', query, user);
        assert.equal(result.status, status);
        assert.equal(result.body.code, code);
        assert.equal(result.body.messages, undefined);
      }
      assert.equal((await request('private', query)).status, 403);
      assert.equal((await request('nonexistent', query)).status, 404);
    }
  });

  await t.test('new appends do not move an anchored old page; forward and reliable send stay compatible', async () => {
    const cursor = messages[371].id;
    const before = await request('main', `?beforeId=${cursor}`);
    checkPage(before, messages.slice(291, 371), true);
    const payload = { text: 'appended while reading history', clientMessageId: 'history_append_123' };
    const sent = await request('main', '', 'member', false, payload);
    assert.equal(sent.status, 201);
    assert.equal(sent.body.agentStatus, 'not_requested');
    const retry = await request('main', '', 'member', false, payload);
    assert.deepEqual(retry, sent);
    assert.deepEqual(await request('main', `?beforeId=${cursor}`), before);
    const forward = await request('main', `?afterId=${messages.at(-1).id}`);
    assert.equal(forward.status, 200);
    assert.deepEqual(forward.body.messages, [sent.body.message]);
    assert.equal(forward.body.nextCursor, sent.body.message.id);
    assert.equal(forward.body.hasMore, false);
    const latest = await request();
    checkPage(latest, [...messages.slice(-79), sent.body.message], true);
    const snap = await request('main', '', 'member', true);
    assert.deepEqual(snap.body.messageHistory, { beforeId: messages.at(-79).id, hasMore: true });
    assert.deepEqual(snap.body.messages, latest.body.messages);
    // Legacy/default response remains the latest 200; afterId still takes priority over after.
    const legacy = await request('main', '');
    assert.deepEqual(ids(legacy.body.messages), [...ids(messages.slice(-199)), sent.body.message.id]);
    const forwardStart = await request('main', '?afterId=&after=2099-01-01');
    assert.deepEqual(ids(forwardStart.body.messages), ids(messages.slice(0, 200)));
    assert.equal(forwardStart.body.hasMore, true);
  });
});
