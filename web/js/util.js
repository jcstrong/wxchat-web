// 通用小工具：转义、图标、格式化、服务端时钟换算
export const $ = (s, r = document) => r.querySelector(s);
export const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
export const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export const ic = (n, c = '') => `<svg class="ic ${c}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
export const el = (tag, cls, html) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (html != null) n.innerHTML = html;
  return n;
};
export const pad = n => String(n).padStart(2, '0');

let toastTimer = 0;
export function toast(msg, ms = 2600) {
  const t = $('#toast');
  if (!t) return;
  t.textContent = msg == null ? '' : String(msg);
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), ms);
}

export const TYPE_LABEL = {
  text: '文字', image: '图片', video: '视频', voice: '语音', file: '文件', link: '链接', sticker: '表情',
  system: '系统消息', card: '名片', location: '位置', call: '通话', redpacket: '红包', transfer: '转账',
  miniprogram: '小程序', forward: '聊天记录', channels: '视频号', music: '音乐', quote: '消息', other: '消息',
};

export function fmtSize(n) {
  const v = Number(n);
  if (!v || !(v > 0)) return '';
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0, x = v;
  while (x >= 1024 && i < u.length - 1) { x /= 1024; i++; }
  return (i ? (x < 10 ? x.toFixed(1) : Math.round(x)) : x) + ' ' + u[i];
}

export function fmtDur(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  const m = Math.floor(s / 60);
  return m ? m + ':' + pad(s % 60) : s + '″';
}

export function fmtElapsed(sec) {
  const s = Number(sec) || 0;
  if (s < 0.05) return '即时';
  if (s < 60) return s < 10 ? s.toFixed(1) + ' 秒' : Math.round(s) + ' 秒';
  return Math.floor(s / 60) + ' 分 ' + Math.round(s % 60) + ' 秒';
}

export function dateLabel(day) {
  const m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(day || '');
  if (!m) return day || '';
  const y = +m[1], mo = +m[2], d = +m[3];
  return y + '年' + mo + '月' + d + '日 星期' + '日一二三四五六'[new Date(y, mo - 1, d).getDay()];
}

function sameDay(a, b) {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

// 会话列表里的时间：今天只显示时刻，昨天显示“昨天”，今年显示“月-日”
export function shortTime(ts) {
  const t = Number(ts);
  if (!t) return '';
  const d = new Date(t * 1000), now = new Date(), y = new Date(now);
  y.setDate(now.getDate() - 1);
  if (sameDay(d, now)) return pad(d.getHours()) + ':' + pad(d.getMinutes());
  if (sameDay(d, y)) return '昨天';
  if (d.getFullYear() === now.getFullYear()) return pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
}

export function clockOf(ts) {
  const d = new Date(Number(ts) * 1000);
  return pad(d.getHours()) + ':' + pad(d.getMinutes());
}

// 服务端所在时区：消息里的时间是按服务端的本地时区显示的，
// “跳到某天”要把用户选的日期换算成同一个时区下的时间戳。
let tzOffMs = 0;
export function setServerClock(now) {
  const m = now && /^(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)$/.exec(now.time || '');
  if (!m || !now.ts) return;
  tzOffMs = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]) - now.ts * 1000;
}

export function dateToTs(dateStr) {
  const m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(dateStr || '');
  if (!m) return null;
  return Math.floor((Date.UTC(+m[1], +m[2] - 1, +m[3]) - tzOffMs) / 1000);
}

const PALETTE = ['#4f7cf0', '#d97706', '#0ea5a4', '#db2777', '#8b5cf6', '#7c3aed', '#e5484d', '#0f9d58', '#c026d3', '#2563eb', '#0891b2', '#b45309'];
export function hashColor(s) {
  const str = String(s || '');
  let h = 0;
  for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) >>> 0;
  return PALETTE[h % PALETTE.length];
}
export const ME_COLOR = '#07c160';

export function debounce(fn, ms) {
  let t = 0;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制');
  } catch (e) {
    toast('复制失败，请长按或手动选中后复制');
  }
}
