/** Small DOM + format helpers. No framework, no build step. */

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

/** Tagged template that escapes interpolated values unless marked raw(). */
export function html(strings, ...values) {
  return strings.reduce((out, str, i) => {
    if (i === 0) return str;
    const v = values[i - 1];
    const rendered = v == null ? '' : v.__raw ? v.value : Array.isArray(v) ? v.map(x => x?.__raw ? x.value : esc(x)).join('') : esc(v);
    return out + rendered + str;
  }, '');
}
export const raw = value => ({ __raw: true, value: String(value) });

export function icon(name, size = 14) {
  return `<svg aria-hidden="true" class="ico" style="width:${size}px;height:${size}px;flex:0 0 ${size}px"><use href="#i-${name}"/></svg>`;
}

export function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') node.className = v;
    else if (k === 'html') node.innerHTML = v;
    else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
    else if (v !== false && v != null) node.setAttribute(k, v === true ? '' : v);
  }
  for (const c of [].concat(children)) {
    if (c == null) continue;
    node.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return node;
}

export function fmtDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

export function fmtDateTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return `${fmtDate(iso)} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

export function timeAgo(iso) {
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return '';
  const diff = Date.now() - t;
  if (diff < 60e3) return '刚刚';
  if (diff < 3600e3) return `${Math.floor(diff / 60e3)} 分钟前`;
  if (diff < 86400e3) return `${Math.floor(diff / 3600e3)} 小时前`;
  return `${Math.floor(diff / 86400e3)} 天前`;
}

export function toLocalInput(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const pad = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function initials(name) {
  return String(name || '?').trim().slice(0, 1).toUpperCase();
}

export function debounce(fn, ms = 350) {
  let t;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
}

export function toast(message, kind = 'ok') {
  const box = document.getElementById('toasts');
  if (!box) return;
  const node = document.createElement('div');
  node.className = `toast ${kind === 'bad' ? 'bad' : ''}`;
  node.innerHTML = `${kind === 'bad' ? '' : '<svg aria-hidden="true"><use href="#i-check"/></svg>'}<span>${esc(message)}</span>`;
  box.append(node);
  setTimeout(() => node.remove(), 2600);
}

export async function copy(text) {
  // HTTP（非安全上下文）里 clipboard API 会失败。必须在这次点击的同步阶段完成
  // execCommand，不能先 await 再回退，否则用户激活已经结束，复制会被浏览器拒绝。
  if (!window.isSecureContext) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.cssText = 'position:fixed;top:0;left:-9999px';
    document.body.append(ta);
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, ta.value.length);
    let ok = false;
    try { ok = document.execCommand('copy'); } catch {}
    ta.remove();
    toast(ok ? '已复制' : '复制失败，请手动选择', ok ? 'ok' : 'bad');
    return ok;
  }
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制');
    return true;
  } catch {
    toast('复制失败，请手动选择', 'bad');
    return false;
  }
}

export function openModal({ title, sub = '', body, actions = [], onClose }) {
  const root = document.getElementById('modal-root');
  const dialog = document.createElement('dialog');
  dialog.className = 'modal';
  dialog.innerHTML = `
    <div class="modal-head">
      <div>
        <h2>${esc(title)}</h2>
        ${sub ? `<div class="sub">${esc(sub)}</div>` : ''}
      </div>
      <button class="btn ghost close" type="button" data-close aria-label="关闭">
        <svg aria-hidden="true"><use href="#i-x"/></svg>
      </button>
    </div>
    <div class="modal-body"></div>
    <div class="modal-foot"></div>`;
  const bodyEl = dialog.querySelector('.modal-body');
  if (typeof body === 'string') bodyEl.innerHTML = body;
  else if (body) bodyEl.append(body);
  const foot = dialog.querySelector('.modal-foot');
  for (const a of actions) {
    const b = document.createElement('button');
    b.className = `btn ${a.kind || ''}`;
    b.type = 'button';
    b.textContent = a.label;
    b.addEventListener('click', () => a.onClick?.({ dialog, close }));
    foot.append(b);
  }
  const close = () => {
    dialog.close();
    dialog.remove();
    onClose?.();
  };
  dialog.querySelector('[data-close]').addEventListener('click', close);
  dialog.addEventListener('cancel', e => { e.preventDefault(); close(); });
  root.append(dialog);
  dialog.showModal();
  return { dialog, close, body: bodyEl };
}

export function confirmModal({ title, message, confirmLabel = '确定', danger = false }) {
  return new Promise(resolve => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    openModal({
      title,
      body: `<p style="font-size:12.5px;line-height:1.75;color:var(--ink-2)">${esc(message)}</p>`,
      actions: [
        { label: '取消', onClick: ({ close }) => { finish(false); close(); } },
        { label: confirmLabel, kind: danger ? 'danger' : 'primary', onClick: ({ close }) => { finish(true); close(); } }
      ],
      onClose: () => finish(false)
    });
  });
}
