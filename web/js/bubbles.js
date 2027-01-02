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
    return;
  }
  if (t.dataset.vidFb !== undefined) {
    const box = t.closest('.b.video-card');
    if (box) {
      box.classList.remove('video-card');
      box.innerHTML = `${ic('play')}<span>${esc(t.dataset.vidFb)}</span>`;
    }
  }
}, true);

// 点击聊天图片查看大图 / 点击聊天视频播放（lightbox）
let _lightboxEl = null;
let _lightboxBlobUrl = null;
let _lightboxAbort = null;
export function isLightboxOpen() { return !!_lightboxEl; }
export function closeLightbox() {
  if (_lightboxAbort) {
    try { _lightboxAbort.abort(); } catch (_) {}
    _lightboxAbort = null;
  }
  if (_lightboxBlobUrl) {
    try { URL.revokeObjectURL(_lightboxBlobUrl); } catch (_) {}
    _lightboxBlobUrl = null;
  }
  if (_lightboxEl) {
    const v = _lightboxEl.querySelector('video');
    if (v) {
      try { v.pause(); v.removeAttribute('src'); v.load(); } catch (_) {}
    }
    _lightboxEl.remove();
    _lightboxEl = null;
  }
}
function openLightbox(fullUrl, thumbUrl) {
  closeLightbox();
  const target = fullUrl || thumbUrl || '';
  const wrap = document.createElement('div');
  wrap.className = 'lightbox';
  wrap.innerHTML = `<button class="lightbox-close" type="button" aria-label="关闭">${ic('x')}</button><img alt="图片">` +
    `<div class="lightbox-bar">` +
    `<span class="lb-meta"></span>` +
    `<button class="lb-btn lb-reload" type="button" hidden>${ic('refresh')}<span>重新加载</span></button>` +
    `${target ? `<a class="lb-btn" href="${esc(target)}" target="_blank" rel="noopener noreferrer">${ic('ext')}<span>新标签页打开</span></a>` : ''}` +
    `<span class="lb-hint">按 ESC 或点击空白处关闭</span>` +
    `</div>`;
  const img = wrap.querySelector('img');
  const meta = wrap.querySelector('.lb-meta');
  const reloadBtn = wrap.querySelector('.lb-reload');
  let activeQuality = '';

  const setMeta = (text, warn = false) => {
    if (!meta) return;
    meta.textContent = text;
    meta.classList.toggle('warn', !!warn);
  };

  const applyQualityMeta = () => {
    const dims = (img.naturalWidth && img.naturalHeight) ? `${img.naturalWidth} × ${img.naturalHeight}` : '';
    if (activeQuality === 'thumb') {
      setMeta(`仅缩略图${dims ? ' ' + dims : ''} · 本地未缓存高清图（在 Mac 微信点开查看后可重新加载）`, true);
      if (reloadBtn) reloadBtn.hidden = false;
    } else if (dims) {
      setMeta(`${dims}${activeQuality === 'hd' ? ' · 原图' : ''}`, false);
      if (reloadBtn) reloadBtn.hidden = true;
    } else {
      setMeta('', false);
    }
  };

  if (thumbUrl) img.src = thumbUrl;

  const loadFull = async (refresh = false) => {
    if (!target) return;
    if (_lightboxAbort) {
      try { _lightboxAbort.abort(); } catch (_) {}
    }
    const ctrl = new AbortController();
    _lightboxAbort = ctrl;
    if (reloadBtn) reloadBtn.disabled = true;
    setMeta(refresh ? '正在重新加载…' : '正在加载高清图…', false);
    const reqUrl = refresh
      ? target + (target.includes('?') ? '&' : '?') + 'refresh=1&_=' + Date.now()
      : target;
    try {
      const res = await fetch(reqUrl, { cache: 'no-cache', signal: ctrl.signal });
      if (!wrap.isConnected || _lightboxAbort !== ctrl) return;
      if (!res.ok) {
        activeQuality = 'thumb';
        setMeta('仅缩略图（本地未缓存高清图，在 Mac 微信点开查看后可重新加载）', true);
        if (reloadBtn) reloadBtn.hidden = false;
        return;
      }
      activeQuality = (res.headers.get('X-Image-Quality') || '').toLowerCase();
      const blob = await res.blob();
      if (!wrap.isConnected || _lightboxAbort !== ctrl) return;
      const blobUrl = URL.createObjectURL(blob);
      const prevBlob = _lightboxBlobUrl;
      _lightboxBlobUrl = blobUrl;
      await new Promise((resolve, reject) => {
        img.addEventListener('load', resolve, { once: true });
        img.addEventListener('error', reject, { once: true });
        img.src = blobUrl;
      });
      if (prevBlob) {
        try { URL.revokeObjectURL(prevBlob); } catch (_) {}
      }
      if (!wrap.isConnected || _lightboxAbort !== ctrl) return;
      applyQualityMeta();
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (!wrap.isConnected) return;
      activeQuality = 'thumb';
      setMeta('加载失败（可点击重新加载重试）', true);
      if (reloadBtn) reloadBtn.hidden = false;
    } finally {
      if (_lightboxAbort === ctrl) _lightboxAbort = null;
      if (reloadBtn) reloadBtn.disabled = false;
    }
  };

  if (reloadBtn) reloadBtn.addEventListener('click', () => loadFull(true));
  wrap.addEventListener('click', e => {
    if (e.target === wrap || e.target.closest('.lightbox-close')) closeLightbox();
  });
  document.body.appendChild(wrap);
  _lightboxEl = wrap;
  loadFull(false);
}
function openVideoLightbox(videoUrl, posterUrl) {
  closeLightbox();
  const wrap = document.createElement('div');
  wrap.className = 'lightbox';
  wrap.innerHTML = `<button class="lightbox-close" type="button" aria-label="关闭">${ic('x')}</button>` +
    `<video class="lightbox-video" controls autoplay playsinline preload="metadata"></video>`;
  const v = wrap.querySelector('video');
  if (posterUrl) v.poster = posterUrl;
  v.src = videoUrl || '';
  v.addEventListener('error', () => {
    if (!wrap.isConnected) return;
    v.remove();
    const msg = document.createElement('div');
    msg.className = 'lightbox-msg';
    msg.innerHTML = `${posterUrl ? `<img class="lightbox-poster" src="${esc(posterUrl)}" alt="视频封面">` : ''}` +
      `<div class="lightbox-tip">本地没有这个视频文件（可能尚未在 Mac 微信里点开下载）。</div>`;
    wrap.appendChild(msg);
  });
  wrap.addEventListener('click', e => {
    if (e.target === wrap || e.target.closest('.lightbox-close')) closeLightbox();
  });
  document.body.appendChild(wrap);
  _lightboxEl = wrap;
}
document.addEventListener('click', e => {
  const vbox = e.target.closest && e.target.closest('.b.video[data-video]');
  if (vbox) {
    openVideoLightbox(vbox.dataset.video || '', vbox.dataset.poster || '');
    return;
  }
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

function highlightEsc(text, q) {
  const s = String(text == null ? '' : text);
  const kw = String(q || '').trim();
  if (!kw || !s) return esc(s);
  const re = new RegExp(kw.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
  let out = '', last = 0, m;
  while ((m = re.exec(s)) !== null) {
    if (m.index > last) out += esc(s.slice(last, m.index));
    out += `<mark class="hl">${esc(m[0])}</mark>`;
    last = m.index + m[0].length;
    if (m[0].length === 0) re.lastIndex++;
  }
  if (last < s.length) out += esc(s.slice(last));
  return out;
}

function hostOf(url) {
  try { return new URL(url).hostname.replace(/^www\./, ''); } catch (e) { return ''; }
}

function linkHtml(m, q) {
  const l = m.link || {};
  const url = /^https?:\/\//i.test(l.url || '') ? l.url : '';
  const title = l.title || m.title || '链接';
  const desc = l.desc && l.desc !== title ? l.desc : '';
  const foot = l.source || (url ? hostOf(url) : '');
  const inner = `<b class="ln-title">${highlightEsc(title, q)}</b>` +
    (desc ? `<small class="ln-desc">${highlightEsc(desc, q)}</small>` : '') +
    (foot ? `<span class="ln-foot">${ic('link')}<span>${esc(foot)}</span>${url ? ic('ext', 'ln-ext') : ''}</span>` : '');
  if (url) {
    return `<a class="b link link-clickable" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="${esc(url)}">${inner}</a>`;
  }
  return `<div class="b link${!desc && !foot ? ' link-empty' : ''}">${inner}</div>`;
}

export function bubbleBody(m, o) {
  const q = o && o.q ? o.q : '';
  switch (m.type) {
    case 'image':
      if (m.image && (m.image.thumb || m.image.url)) {
        return `<div class="b img img-photo" data-full="${esc(m.image.url || m.image.thumb)}"><img class="chat-img" src="${esc(m.image.thumb || m.image.url)}" alt="图片" decoding="async" loading="lazy" data-img-fb="${esc(m.title || '图片')}"></div>`;
      }
      return `<div class="b img">${ic('image')}<span>${esc(m.title || '图片')}</span></div>`;
    case 'sticker':
      return `<div class="b img">${ic('image')}<span>${esc(m.title || '表情')}</span></div>`;
    case 'video': {
      const label = (m.title || '视频') + (m.duration ? ' · ' + fmtDur(m.duration) : '');
      if (m.video && m.video.url) {
        const poster = m.video.thumb || '';
        const dur = m.duration ? `<span class="video-dur">${esc(fmtDur(m.duration))}</span>` : '';
        return `<div class="b video video-card" data-video="${esc(m.video.url)}" data-poster="${esc(poster)}" title="点击播放视频">` +
          (poster ? `<img class="video-thumb" src="${esc(poster)}" alt="视频" decoding="async" loading="lazy" data-vid-fb="${esc(label)}">` : '') +
          `<span class="video-play">${ic('play')}</span>${dur}</div>`;
      }
      return `<div class="b video">${ic('play')}<span>${esc(label)}</span></div>`;
    }
    case 'voice':
      return `<div class="b voice">${ic('mic')}<span class="wave">${'<i></i>'.repeat(14)}</span><span>${m.duration ? esc(fmtDur(m.duration)) : '语音'}</span></div>`;
    case 'file': {
      const f = m.file || {};
      const name = f.name || m.title || '文件';
      const [c, i] = extOf(name);
      return `<div class="b file"><span class="ft-ic x-${c}">${ic(i)}</span><span class="ft-tx"><b title="${esc(name)}">${highlightEsc(name, q)}</b>${f.size ? `<small>${esc(fmtSize(f.size))}</small>` : ''}</span></div>`;
    }
    case 'link':
      return linkHtml(m, q);
    case 'quote': {
      const qobj = m.quote;
      const qt = typeof qobj === 'string' ? qobj : (qobj && (qobj.text || qobj.title)) || '';
      const who = qobj && typeof qobj === 'object' && qobj.name ? `<b>${esc(qobj.name)}：</b>` : '';
      return (qt ? `<div class="qt">${who}${highlightEsc(qt, q)}</div>` : '') + `<div class="b">${highlightEsc(m.text || '', q)}</div>`;
    }
    default: {
      const icons = { location: 'location', card: 'card', redpacket: 'spark', transfer: 'spark', miniprogram: 'doc', forward: 'chat', channels: 'play', music: 'play', call: 'mic' };
      const body = m.text || '';
      const clean = body.replace(/^\[[^\]]{1,6}\]\s*/, '');
      return icons[m.type]
        ? `<div class="b other">${ic(icons[m.type])}<span>${highlightEsc(clean || body || TYPE_LABEL[m.type] || '消息', q)}</span></div>`
        : `<div class="b">${highlightEsc(body, q)}</div>`;
    }
  }
}

function copyPayload(m) {
  if (m.type === 'text' || m.type === 'quote') return m.text || '';
  if (m.type === 'link') {
    const l = m.link || {};
    return [l.title || m.title, l.url].filter(Boolean).join('\n');
  }
  return '';
}

function actionsHtml(m, o) {
  if (!o || !o.actions) return '';
  const btns = [];
  const cp = copyPayload(m);
  if (cp) btns.push(`<button class="b-act" type="button" data-act="copy" data-copy-text="${esc(cp)}" title="复制文字" aria-label="复制文字">${ic('copy')}</button>`);
  if (o.filtered) btns.push(`<button class="b-act b-act-ctx" type="button" data-act="ctx" data-ts="${Number(m.ts) || 0}" data-mid="${esc(m.id)}" title="定位到上下文">${ic('pin')}<span>上下文</span></button>`);
  return btns.length ? `<div class="b-acts">${btns.join('')}</div>` : '';
}

// o: { contact, group, me, q, actions, filtered }
export function bubble(m, o) {
  if (m.type === 'system' || m.sender === 'system' && !m.me) return `<div class="sys" data-mid="${esc(m.id)}">${esc(m.text || '')}</div>`;
  const me = !!m.me;
  const c = (o && o.contact) || {};
  const name = me ? '我' : (m.sender || c.name || '');
  const u = me ? (o && o.me) : (m.sender_username || c.username || '');
  const showName = !me && o && o.group && name;
  return `<div class="row ${me ? 'me' : 'them'}" data-mid="${esc(m.id)}" title="${esc(m.time || '')}">` +
    avatarHtml(u, name, '', me ? ME_COLOR : undefined) +
    `<div class="bwrap">${showName ? `<div class="gname" style="color:${hashColor(u || name)}">${esc(name)}</div>` : ''}${bubbleBody(m, o)}</div>` +
    actionsHtml(m, o) + `</div>`;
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
