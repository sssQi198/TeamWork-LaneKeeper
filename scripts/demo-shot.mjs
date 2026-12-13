// Create a demo group + capture page (screenshot only; no effect on real data).
const BASE = process.argv[2] || 'http://127.0.0.1:8787';
const out = process.argv[3] || 'public/_capture.html';

class Client {
  constructor() { this.cookie = ''; }
  async call(method, path, body) {
    const headers = { accept: 'application/json' };
    if (this.cookie) headers.cookie = this.cookie;
    if (body !== undefined) headers['content-type'] = 'application/json';
    const res = await fetch(BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    for (const c of (res.headers.getSetCookie?.() || [])) {
      const pair = c.split(';')[0];
      if (pair.startsWith('lk_session=')) this.cookie = pair;
    }
    const data = await res.json();
    if (!res.ok) throw new Error(`${method} ${path} ${res.status} ${JSON.stringify(data)}`);
    return data;
  }
  get(p) { return this.call('GET', p); }
  post(p, b = {}) { return this.call('POST', p, b); }
}

const tag = Date.now().toString(36).slice(-5);
const leader = new Client();
await leader.post('/api/auth/register', { name: '知雨', email: `lead-${tag}@lk.local`, password: 'lane-pass-1', role: 'UI / 前端' });

const brief = `【小组作业 · 网页】做一个小组作业管家

一、目标
五个人用 AI 协作完成一个网页应用：把作业要求拆成子任务，并陪小组走到提交截止。

二、要求
1. 输入作业要求，按人数拆成子任务。
2. 每个成员可以修改自己的子任务。
3. 全员确认后才允许发布分工。
4. 每份任务留出统一接口，并以提示词形式发给成员。
5. 页面里有聊天窗口，成员可以 @管家 提问。
6. 提交到组长的公开仓库后，管家检查要点与文件类型。
7. 临近截止发提醒。

三、交付
单页网页，桌面与手机可用；README 写清部署方式。`;

const deadline = new Date(Date.now() + 26 * 3600e3).toISOString();
const created = await leader.post('/api/groups', { name: '第 5 组 · 作业管家', brief, deadline, planSize: 5, repo: '' });
const gid = created.group.id;
const invite = created.group.inviteCode;
const names = ['陈默', '林一', '周可', '音'];
const members = [];
for (let i = 0; i < names.length; i++) {
  const c = new Client();
  await c.post('/api/auth/register', { name: names[i], email: `m${i}-${tag}@lk.local`, password: 'member-pass-1', role: ['后端与存储', '内置管家', '提交与提醒', '合并与文档'][i] });
  await c.post('/api/groups/join', { code: invite });
  members.push(c);
}
await leader.post(`/api/groups/${gid}/split`);
for (const c of members) await c.post(`/api/groups/${gid}/approvals`, { action: 'sign' });
await leader.post(`/api/groups/${gid}/approvals`, { action: 'sign' });
await leader.post(`/api/groups/${gid}/publish`);
await members[0].post(`/api/groups/${gid}/messages`, { text: '@管家 谁还没确认？' });
await members[1].post(`/api/groups/${gid}/messages`, { text: '第 2 项我今晚补完。' });

const fs = await import('node:fs');
const html = fs.readFileSync('public/index.html', 'utf8');
const injected = html
  .replace('<head>', `<head>\n<script>document.cookie='lk_session=${encodeURIComponent(leader.cookie.split('=')[1])}; path=/'</script>`)
  .replace('</body>', `<script>location.hash='#/g/${gid}/board';</script>\n</body>`);
fs.writeFileSync(out, injected, 'utf8');
console.log(JSON.stringify({ gid, invite }, null, 2));
