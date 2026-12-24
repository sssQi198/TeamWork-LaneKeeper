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
  ok('tasks start unclaimed', Array.isArray(snap0?.tasks) && snap0.tasks.every(t => t.ownerId == null));
  ok('split keeps file boundaries and acceptance', !!snap0?.tasks?.length && snap0.tasks.every(t => t.files?.length > 0 && t.acceptance?.length > 0));
  ok('split does not store member ids as dependencies', !!snap0?.tasks?.length && snap0.tasks.every(t => !(t.dependencyIds || []).length));
  ok('create message says tasks are unclaimed', !!snap0?.messages?.some(m => m.text.includes('还没有负责人')));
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
  ok('resplit leaves tasks unclaimed', Array.isArray(resplit.data?.tasks) && resplit.data.tasks.every(t => t.ownerId == null && !(t.dependencyIds || []).some(id => resplit.data.members.some(m => m.id === id))));
  ok('resplit message asks members to claim', !!resplit.data?.messages?.some(m => m.text.includes('还没有负责人')));

  const beforePublish = await leader.post(`/api/groups/${gid}/publish`);
  ok('publish blocked before all confirm', beforePublish.status === 409, `got ${beforePublish.status}`);

  const splitTasks = [...(resplit.data?.tasks || [])].sort((a, b) => a.order - b.order);
  const claimLeader = await leader.post(`/api/groups/${gid}/tasks/${splitTasks[0].id}/claim`);
  ok('leader claims a task', claimLeader.status === 200 && claimLeader.data?.task?.ownerId === resplit.data?.me?.id);

  const claimTaken = await main.memberB.post(`/api/groups/${gid}/tasks/${splitTasks[0].id}/claim`);
  ok('cannot claim a task held by someone else', claimTaken.status === 409);

  const claimB = await main.memberB.post(`/api/groups/${gid}/tasks/${splitTasks[1].id}/claim`);
  ok('member B claims a free task', claimB.status === 200 && claimB.data?.task?.ownerId === claimB.data?.snapshot?.me?.id);

  const leaderReleaseB = await leader.post(`/api/groups/${gid}/tasks/${splitTasks[1].id}/release`);
  ok('leader cannot release someone else', leaderReleaseB.status === 403);

  const releaseB = await main.memberB.post(`/api/groups/${gid}/tasks/${splitTasks[1].id}/release`);
  ok('claimer can release', releaseB.status === 200 && releaseB.data?.task?.ownerId == null);
  const reclaimB = await main.memberB.post(`/api/groups/${gid}/tasks/${splitTasks[1].id}/claim`);
  ok('member B claims again', reclaimB.status === 200 && reclaimB.data?.task?.ownerId === reclaimB.data?.snapshot?.me?.id);

  const claimC = await main.memberC.post(`/api/groups/${gid}/tasks/${splitTasks[2].id}/claim`);
  ok('member C claims a free task', claimC.status === 200 && claimC.data?.task?.ownerId === claimC.data?.snapshot?.me?.id);

  const editOwn = await main.memberB.patch(`/api/groups/${gid}/tasks/${splitTasks[1].id}`, {
    title: '成员乙认领的任务',
    goal: '把接口做完',
    files: ['server/index.js'],
    acceptance: ['写入后重启不丢数据']
  });
  ok('member cannot edit assignment content', editOwn.status === 403 && editOwn.data?.error === '只有组长能改分工内容', JSON.stringify(editOwn.data));
  const editLeader = await leader.patch(`/api/groups/${gid}/tasks/${splitTasks[1].id}`, {
    title: '组长改定的任务',
    goal: '把接口做完',
    files: ['server/index.js'],
    acceptance: ['写入后重启不丢数据']
  });
  ok('leader edits assignment content', editLeader.status === 200 && editLeader.data?.task?.title === '组长改定的任务' && editLeader.data?.task?.ownerId === reclaimB.data?.task?.ownerId);
  const editOther = await main.memberC.patch(`/api/groups/${gid}/tasks/${splitTasks[1].id}`, { title: '抢改' });
  ok('others cannot edit a claimed task', editOther.status === 403 && editOther.data?.error === '只有组长能改分工内容');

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
  ok('member C confirms and status becomes confirmed', signC.status === 200 && signC.data.approvals.ready === true && signC.data.status === 'confirmed', JSON.stringify(signC.data));

  const meConfirmed = await leader.get('/api/auth/me');
  const listedConfirmed = meConfirmed.data?.groups?.find(g => g.id === gid);
  ok('me list shows confirmed status before publish', meConfirmed.status === 200 && listedConfirmed?.status === 'confirmed', JSON.stringify(listedConfirmed));

  const publish = await leader.post(`/api/groups/${gid}/publish`);
  ok('publish succeeds when ready', publish.status === 200 && publish.data?.prompts?.length === 3);
  const mePublished = await leader.get('/api/auth/me');
  const listedPublished = mePublished.data?.groups?.find(g => g.id === gid);
  ok('me list shows published status after publish', mePublished.status === 200 && listedPublished?.status === 'published', JSON.stringify(listedPublished));
  ok('prompt version present', typeof publish.data?.version === 'string' && publish.data.version.startsWith('v'));
  ok('prompts are per member', new Set(publish.data.prompts.map(p => p.ownerName)).size >= 2);

  const prompts = await leader.get(`/api/groups/${gid}/prompts`);
  ok('published prompts readable', prompts.status === 200 && prompts.data.prompts.length === 3);
  ok('protocol mentions merge', /合并/.test(prompts.data.protocol || ''));

  const editAfterPublish = await leader.patch(`/api/groups/${gid}/tasks/${snapAfterJoin.data.tasks[0].id}`, { title: '改不了' });
  ok('tasks locked after publish', editAfterPublish.status === 409, `got ${editAfterPublish.status}`);

  const claimPublished = await leader.post(`/api/groups/${gid}/tasks/${splitTasks[0].id}/claim`);
  ok('published task cannot be claimed', claimPublished.status === 409);
  const releasePublished = await leader.post(`/api/groups/${gid}/tasks/${splitTasks[0].id}/release`);
  ok('published task cannot be released', releasePublished.status === 409);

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

  // Starting a new round archives round 1 and auto-splits tasks for current members (brief is optional)
  const round2 = await leader.post(`/api/groups/${gid}/rounds`, {
    repo: '',
    brief: '',
    deadline
  });
  ok(
    'startRound accepts empty brief and auto-splits unclaimed tasks matching member count',
    round2.status === 200
      && round2.data?.rounds?.length === 1
      && round2.data?.snapshot?.project?.status === 'planning'
      && round2.data?.snapshot?.tasks?.length === 3
      && round2.data.snapshot.tasks.every(t => t.ownerId === null),
    `tasks=${round2.data?.snapshot?.tasks?.length}, status=${round2.data?.snapshot?.project?.status}`
  );

  // Creating a group without brief succeeds and splits according to planSize
  const noBriefGroup = await leader.post('/api/groups', { name: '无文本要求小组', deadline, planSize: 3, repo: '' });
  ok(
    'createGroup succeeds without brief and splits 3 tasks',
    noBriefGroup.status === 201 && noBriefGroup.data?.snapshot?.tasks?.length === 3 && noBriefGroup.data?.snapshot?.project?.brief === '',
    `status=${noBriefGroup.status}, tasks=${noBriefGroup.data?.snapshot?.tasks?.length}`
  );

  // 4 members in a group originally created with planSize=3 must resplit into 4 tasks
  const created4 = await leader.post('/api/groups', { name: '四人小组', brief, deadline, planSize: 3, repo: '' });
  ok('create group with planSize 3', created4.status === 201 && created4.data?.snapshot?.tasks?.length === 3);
  const gid4 = created4.data?.group?.id;
  const invite4 = created4.data?.group?.inviteCode;
  for (const [idx, name] of [[1, '成员二'], [2, '成员三'], [3, '成员四']]) {
    const memberClient = new Client();
    const regM = await memberClient.post('/api/auth/register', { name, email: email('m4_' + idx), password: 'member-pass-1', role: '组员' });
    ok(`register 4-group ${name}`, regM.status === 201);
    const joinM = await memberClient.post('/api/groups/join', { code: invite4 });
    ok(`4-group ${name} joins`, joinM.status === 200);
  }
  const resplit4 = await leader.post(`/api/groups/${gid4}/split`);
  ok(
    'resplit matches 4 actual members even when planSize was 3',
    resplit4.status === 200 && resplit4.data?.members?.length === 4 && resplit4.data?.tasks?.length === 4,
    `members=${resplit4.data?.members?.length}, tasks=${resplit4.data?.tasks?.length}`
  );

  // canPublish and status stay planning when tasks are still unassigned, and leader can still claim or unassign
  const createdU = await leader.post('/api/groups', { name: '未认领校验组', brief, deadline, planSize: 3, repo: '' });
  const gidU = createdU.data?.group?.id;
  const firstTaskId = createdU.data?.snapshot?.tasks?.[0]?.id;
  const secondTaskId = createdU.data?.snapshot?.tasks?.[1]?.id;
  await leader.post(`/api/groups/${gidU}/tasks/${firstTaskId}/claim`);
  const signU = await leader.post(`/api/groups/${gidU}/approvals`, { action: 'sign' });
  ok('sign stays planning when unassigned tasks remain', signU.status === 200 && signU.data?.approvals?.ready === true && signU.data?.status === 'planning', JSON.stringify(signU.data));
  const snapU = await leader.get(`/api/groups/${gidU}`);
  ok('canPublish is false and project status is planning when unassigned tasks remain', snapU.status === 200 && snapU.data?.stats?.approvals?.ready === true && snapU.data?.canPublish === false && snapU.data?.project?.status === 'planning');
  const meU = await leader.get('/api/auth/me');
  const listedU = meU.data?.groups?.find(g => g.id === gidU);
  ok('me list matches planning status when unassigned tasks remain', meU.status === 200 && listedU?.status === 'planning', JSON.stringify(listedU));
  const claimSecondU = await leader.post(`/api/groups/${gidU}/tasks/${secondTaskId}/claim`);
  ok('leader can still claim remaining unassigned task', claimSecondU.status === 200);
  const unassign = await leader.patch(`/api/groups/${gidU}/tasks/${firstTaskId}`, { ownerId: null });
  ok('leader can unassign task via PATCH ownerId null', unassign.status === 200 && unassign.data?.task?.ownerId === null);

  console.log(`\n${passed} passed, ${failed} failed\n`);
  process.exit(failed ? 1 : 0);
}

main().catch(err => { console.error(err); process.exit(1); });
