// 聊天气泡：把接口返回的消息渲染成对话
import { esc, ic, fmtSize, fmtDur, hashColor, ME_COLOR, TYPE_LABEL, dateLabel } from './util.js';

// 确认没有头像的用户名：避免每次渲染都重复请求
const noAvatar = new Set();

export function avatarHtml(username, name, cls = '', color) {
  const label = (String(name || '?').trim().charAt(0)) || '?';
  color = color || hashColor(username || name || '');
  if (username && !noAvatar.has(username)) {
    return `<img class="av av-img ${cls}" src="/api/avatar/${encodeURIComponent(username)}" alt="" decoding="async" loading="lazy" data-u="${esc(username)}" data-fb="${esc(label)}" data-c="${color}">`;
  }
  return `<span class="av ${cls}" style="background:${color}">${esc(label)}</span>`;
}

// 图片加载失败（没有头像或聊天图片不存在）时降级为占位
document.addEventListener('error', e => {
  const t = e.target;
  if (!(t instanceof HTMLImageElement) || !t.dataset) return;
  if (t.dataset.u !== undefined) {
    noAvatar.add(t.dataset.u);
    const s = document.createElement('span');
    s.className = t.className.replace('av-img', '').trim();
    s.style.background = t.dataset.c;
    s.textContent = t.dataset.fb;
    if (t.parentNode) t.replaceWith(s);
    return;
  }
  if (t.dataset.imgFb !== undefined) {
    const box = t.closest('.b.img-photo');
    if (box) {
      box.classList.remove('img-photo');
      box.removeAttribute('data-full');
      box.innerHTML = `${ic('image')}<span>${esc(t.dataset.imgFb)}</span>`;
    }
  }
}, true);

// 点击聊天图片查看大图（lightbox）
let _lightboxEl = null;
function closeLightbox() {
  if (_lightboxEl) {
    _lightboxEl.remove();
    _lightboxEl = null;
  }
}
function openLightbox(fullUrl, thumbUrl) {
  closeLightbox();
  const wrap = document.createElement('div');
  wrap.className = 'lightbox';
  wrap.innerHTML = `<button class="lightbox-close" type="button" aria-label="关闭">${ic('x')}</button><img alt="图片">`;
  const img = wrap.querySelector('img');
  let fellBack = false;
  img.addEventListener('error', () => {
    if (!fellBack && thumbUrl && img.src !== thumbUrl) {
      fellBack = true;
      img.src = thumbUrl;
    }
  });
  img.src = fullUrl || thumbUrl || '';
  wrap.addEventListener('click', e => {
    if (e.target === wrap || e.target.closest('.lightbox-close')) closeLightbox();
  });
  document.body.appendChild(wrap);
  _lightboxEl = wrap;
}
document.addEventListener('click', e => {
  const box = e.target.closest && e.target.closest('.b.img-photo');
  if (!box) return;
  const img = box.querySelector('img.chat-img');
  openLightbox(box.dataset.full || '', img ? img.currentSrc || img.src : '');
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && _lightboxEl) closeLightbox();
});

const EXT = {
  pdf: ['pdf', 'doc'], xls: ['xls', 'xls'], xlsx: ['xls', 'xls'], csv: ['xls', 'xls'],
  doc: ['doc', 'doc'], docx: ['doc', 'doc'], ppt: ['ppt', 'ppt'], pptx: ['ppt', 'ppt'], key: ['ppt', 'ppt'],
  zip: ['zip', 'zip'], rar: ['zip', 'zip'], '7z': ['zip', 'zip'], gz: ['zip', 'zip'],
  mp4: ['video', 'play'], mov: ['video', 'play'], avi: ['video', 'play'], mkv: ['video', 'play'],
  jpg: ['img', 'image'], jpeg: ['img', 'image'], png: ['img', 'image'], gif: ['img', 'image'], heic: ['img', 'image'], webp: ['img', 'image'],
  mp3: ['aud', 'mic'], m4a: ['aud', 'mic'], wav: ['aud', 'mic'],
};
export function extOf(name) {
  const m = /\.([a-z0-9]+)$/i.exec(String(name || ''));
  return EXT[(m ? m[1] : '').toLowerCase()] || ['gen', 'doc'];
}

function linkHtml(m) {
  const l = m.link || {};
  const url = /^https?:\/\//i.test(l.url || '') ? l.url : '';
  return `<div class="b link"><b>${esc(l.title || m.title || '链接')}</b>` +
    (l.source ? `<small>${esc(l.source)}</small>` : '') +
    `<small class="ln-url">${url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(l.url)}</a>` : esc(l.url || '')}</small>` +
    (l.desc ? `<small class="ln-desc">${esc(l.desc)}</small>` : '') + `</div>`;
}

export function bubbleBody(m) {
  switch (m.type) {
    case 'image':
      if (m.image && (m.image.thumb || m.image.url)) {
        return `<div class="b img img-photo" data-full="${esc(m.image.url || m.image.thumb)}"><img class="chat-img" src="${esc(m.image.thumb || m.image.url)}" alt="图片" decoding="async" loading="lazy" data-img-fb="${esc(m.title || '图片')}"></div>`;
      }
      return `<div class="b img">${ic('image')}<span>${esc(m.title || '图片')}</span></div>`;
    case 'sticker':
      return `<div class="b img">${ic('image')}<span>${esc(m.title || '表情')}</span></div>`;
    case 'video':
      return `<div class="b video">${ic('play')}<span>${esc(m.title || '视频')}${m.duration ? ' · ' + esc(fmtDur(m.duration)) : ''}</span></div>`;
    case 'voice':
      return `<div class="b voice">${ic('mic')}<span class="wave">${'<i></i>'.repeat(14)}</span><span>${m.duration ? esc(fmtDur(m.duration)) : '语音'}</span></div>`;
    case 'file': {
      const f = m.file || {};
      const name = f.name || m.title || '文件';
      const [c, i] = extOf(name);
      return `<div class="b file"><span class="ft-ic x-${c}">${ic(i)}</span><span class="ft-tx"><b title="${esc(name)}">${esc(name)}</b>${f.size ? `<small>${esc(fmtSize(f.size))}</small>` : ''}</span></div>`;
    }
    case 'link':
      return linkHtml(m);
    case 'quote': {
      const q = m.quote;
      const qt = typeof q === 'string' ? q : (q && (q.text || q.title)) || '';
      const who = q && typeof q === 'object' && q.name ? `<b>${esc(q.name)}：</b>` : '';
      return (qt ? `<div class="qt">${who}${esc(qt)}</div>` : '') + `<div class="b">${esc(m.text || '')}</div>`;
    }
    default: {
      const icons = { location: 'location', card: 'card', redpacket: 'spark', transfer: 'spark', miniprogram: 'doc', forward: 'chat', channels: 'play', music: 'play', call: 'mic' };
      const body = m.text || '';
      const clean = body.replace(/^\[[^\]]{1,6}\]\s*/, '');
      return icons[m.type]
        ? `<div class="b other">${ic(icons[m.type])}<span>${esc(clean || body || TYPE_LABEL[m.type] || '消息')}</span></div>`
        : `<div class="b">${esc(body)}</div>`;
    }
  }
}

// o: { contact, group }
export function bubble(m, o) {
  if (m.type === 'system' || m.sender === 'system' && !m.me) return `<div class="sys" data-mid="${esc(m.id)}">${esc(m.text || '')}</div>`;
  const me = !!m.me;
  const c = (o && o.contact) || {};
  const name = me ? '我' : (m.sender || c.name || '');
  const u = me ? (o && o.me) : (m.sender_username || c.username || '');
  const showName = !me && o && o.group && name;
  return `<div class="row ${me ? 'me' : 'them'}" data-mid="${esc(m.id)}">` +
    avatarHtml(u, name, '', me ? ME_COLOR : undefined) +
    `<div class="bwrap">${showName ? `<div class="gname" style="color:${hashColor(u || name)}">${esc(name)}</div>` : ''}${bubbleBody(m)}</div></div>`;
}

// 按时间正序的消息列表 → 带日期分隔和时间标签的对话。o.mark：在这条消息前插一个“跳到这里”的标记
export function transcript(msgs, o) {
  let out = '', prevDay = '', prevTs = -1e9;
  const mark = o && o.mark;
  for (const m of msgs || []) {
    const day = m.date || String(m.time || '').slice(0, 10);
    if (day !== prevDay) {
      out += `<div class="date-sep" data-day="${esc(day)}">${esc(dateLabel(day))}</div>`;
      prevDay = day;
      prevTs = -1e9;
    }
    if (mark && m.id === mark) out += '<div class="jump-mark">跳到这里</div>';
    if (Number(m.ts) - prevTs >= 300) out += `<div class="tlabel">${esc(String(m.time || '').slice(11, 16))}</div>`;
    prevTs = Number(m.ts);
    out += bubble(m, o);
  }
  return `<div class="tl">${out}</div>`;
}

// 合并两页消息：按 id 去重，按时间排序（同一秒内按分片和编号）
const coll = new Intl.Collator('en', { numeric: true });
function cmpMsg(a, b) {
  return (a.ts - b.ts) || coll.compare(String(a.id), String(b.id));
}
export function mergeMsgs(list, incoming) {
  const seen = new Set(list.map(m => m.id));
  let added = 0;
  for (const m of incoming || []) {
    if (!m || seen.has(m.id)) continue;
    seen.add(m.id);
    list.push(m);
    added++;
  }
  list.sort(cmpMsg);
  return added;
}

export function sortMsgs(list) {
  list.sort(cmpMsg);
  return list;
}
