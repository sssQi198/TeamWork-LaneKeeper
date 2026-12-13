/**
 * End-to-end smoke test against a running instance.
 * Usage: node scripts/test.mjs http://127.0.0.1:8787
 */
const BASE = process.argv[2] || process.env.BASE_URL || 'http://127.0.0.1:8787';

let passed = 0;
let failed = 0;

function ok(name, condition, extra = '') {
  if (condition) { passed++; console.log('  ✓', name); }
  else { failed++; console.log('  ✗', name, extra); }
}

class Client {
  constructor() { this.cookie = ''; }
  async call(method, path, body) {
    const headers = { accept: 'application/json' };
    if (this.cookie) headers.cookie = this.cookie;
    if (body !== undefined) headers['content-type'] = 'application/json';
    const res = await fetch(BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    const set = res.headers.getSetCookie ? res.headers.getSetCookie() : [];
    for (const c of set) {
      const pair = c.split(';')[0];
      if (pair.startsWith('lk_session=')) this.cookie = pair;
    }
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    return { status: res.status, data, headers: res.headers };
  }
  get(p) { return this.call('GET', p); }
  post(p, b) { return this.call('POST', p, b ?? {}); }
  patch(p, b) { return this.call('PATCH', p, b ?? {}); }
  del(p) { return this.call('DELETE', p); }
}

function email(tag) {
  return `${tag}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 5)}@test.local`;
}

async function main() {
  console.log(`\nTeamWork LaneKeeper · smoke test against ${BASE}\n`);

  const health = await new Client().get('/api/health');
  ok('health endpoint', health.status === 200 && health.data?.ok === true);

  const anon = new Client();
  const anonSnap = await anon.get('/api/groups/nope');
  ok('unauthorised snapshot rejected', anonSnap.status === 401, `got ${anonSnap.status}`);

  // leader
  const leader = new Client();
  const leaderEmail = email('leader');
  const reg = await leader.post('/api/auth/register', { name: '组长甲', email: leaderEmail, password: 'leader-pass-1', role: '组长' });
  ok('register leader', reg.status === 201 && reg.data?.user?.email === leaderEmail, JSON.stringify(reg.data));

  const me = await leader.get('/api/auth/me');
  ok('me returns user', me.status === 200 && me.data?.user?.name === '组长甲');

  const brief = `做一个小组作业管家网页。
要求：界面要有看板与任务详情；后端需要登录注册与数据存储；内置一个管家可以对话；提交到 GitHub 后能检查文件；README 写清部署方式。`;
  const deadline = new Date(Date.now() + 36 * 3600e3).toISOString();
  const created = await leader.post('/api/groups', { name: '测试小组', brief, deadline, planSize: 3, repo: '' });
  ok('create group', created.status === 201 && created.data?.group?.inviteCode?.length === 6, JSON.stringify(created.data));
  const gid = created.data?.group?.id;
  const invite = created.data?.group?.inviteCode;

  const snap0 = created.data?.snapshot;
  ok('initial snapshot has a plan of 3 tasks', snap0?.tasks?.length === 3, `tasks=${snap0?.tasks?.length}`);
  ok('leader is marked leader', snap0?.me?.isLeader === true);
  ok('invite code present', typeof invite === 'string' && invite.length === 6);

  // members
  for (const [i, name] of [[1, '成员乙'], [2, '成员丙']]) {
    const c = new Client();
    const e = email('m' + i);
    const r = await c.post('/api/auth/register', { name, email: e, password: 'member-pass-1', role: '组员' });
    ok(`register ${name}`, r.status === 201);
    const j = await c.post('/api/groups/join', { code: invite });
    ok(`${name} joins`, j.status === 200, JSON.stringify(j.data));
    // attach for later
    if (i === 1) main.memberB = c;
    if (i === 2) main.memberC = c;
  }

  const resplit = await leader.post(`/api/groups/${gid}/split`);
  ok('resplit returns a snapshot', resplit.status === 200 && resplit.data?.tasks?.length === 3);

  const beforePublish = await leader.post(`/api/groups/${gid}/publish`);
  ok('publish blocked before all confirm', beforePublish.status === 409, `got ${beforePublish.status}`);

  // Each member confirms; the leader's own membership is separate.
  const snapAfterJoin = await leader.get(`/api/groups/${gid}`);
  const leaderMember = snapAfterJoin.data.members.find(m => m.userId === snapAfterJoin.data.me.userId);
  ok('leader membership found', !!leaderMember);

  const signLeader = await leader.post(`/api/groups/${gid}/approvals`, { action: 'sign' });
  ok('leader confirms', signLeader.status === 200 && signLeader.data.approvals.signed.length === 1);

  const signB = await main.memberB.post(`/api/groups/${gid}/approvals`, { action: 'sign' });
  ok('member B confirms', signB.status === 200 && signB.data.approvals.signed.length === 2);

  const noPublishYet = await leader.post(`/api/groups/${gid}/publish`);
  ok('publish blocked with one missing', noPublishYet.status === 409 && noPublishYet.data?.error?.includes('1 人'), JSON.stringify(noPublishYet.data));

  const signC = await main.memberC.post(`/api/groups/${gid}/approvals`, { action: 'sign' });
  ok('member C confirms', signC.status === 200 && signC.data.approvals.ready === true);

  const publish = await leader.post(`/api/groups/${gid}/publish`);
  ok('publish succeeds when ready', publish.status === 200 && publish.data?.prompts?.length === 3);
  ok('prompt version present', typeof publish.data?.version === 'string' && publish.data.version.startsWith('v'));
  ok('prompts are per member', new Set(publish.data.prompts.map(p => p.ownerName)).size >= 2);

  const prompts = await leader.get(`/api/groups/${gid}/prompts`);
  ok('published prompts readable', prompts.status === 200 && prompts.data.prompts.length === 3);
  ok('protocol mentions merge', /合并/.test(prompts.data.protocol || ''));

  const editAfterPublish = await leader.patch(`/api/groups/${gid}/tasks/${snapAfterJoin.data.tasks[0].id}`, { title: '改不了' });
  ok('tasks locked after publish', editAfterPublish.status === 409, `got ${editAfterPublish.status}`);

  // chat + agent
  const msg = await main.memberB.post(`/api/groups/${gid}/messages`, { text: '@管家 谁还没确认？' });
  ok('chat message posted', msg.status === 201 && msg.data?.message?.text?.includes('谁还没确认'));
  ok('agent replies to mention', msg.status === 201 && !!msg.data?.reply && msg.data.reply.authorId === 'agent');

  const ask = await main.memberB.post(`/api/groups/${gid}/agent`, { text: '离截止还有多久' });
  ok('agent answers direct question', ask.status === 200 && /截止/.test(ask.data.answer));

  const rem = await leader.get(`/api/groups/${gid}/reminders`);
  ok('reminders endpoint', rem.status === 200 && rem.data?.label, JSON.stringify(rem.data));

  const subs = await leader.get(`/api/groups/${gid}/submissions`);
  ok('submissions endpoint', subs.status === 200 && Array.isArray(subs.data?.submissions));

  const leaked = await main.memberC.get(`/api/groups/${gid}/tasks/nope/prompt`);
  ok('missing prompt is 404', leaked.status === 404);

  console.log(`\n${passed} passed, ${failed} failed\n`);
  process.exit(failed ? 1 : 0);
}

main().catch(err => { console.error(err); process.exit(1); });
