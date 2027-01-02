// 聊天查看：完整浏览一个会话的消息（翻页、按类型筛选、关键词搜索、跳到某天）
import { esc, ic, toast, dateToTs, setServerClock, copyText, TYPE_LABEL } from './util.js';
import { api, qs, friendly } from './api.js';
import { transcript, mergeMsgs, avatarHtml } from './bubbles.js';

const FILTERS = [['all', '全部'], ['text', '文字'], ['image', '图片'], ['video', '视频'], ['file', '文件'], ['link', '链接'], ['voice', '语音'], ['sticker', '表情']];
const SOURCE_ERRORS = new Set(['not_configured', 'data_dir', 'key_file', 'bad_key', 'missing_db', 'no_shard', 'index_failed', 'copy_corrupt', 'io']);
let SEQ = 0;

export class ChatView {
  constructor(root, hooks) {
    this.root = root;
    this.hooks = hooks || {};
    this.s = null;
  }

  get username() { return this.s ? this.s.username : ''; }

  // 打开会话；opts.around_ts：定位到这个时间附近；opts.highlight_id：高亮某条消息
  open(username, opts) {
    const s = {
      username, info: null, msgs: [], older: null, newer: null, types: 'all', q: '', busy: '',
      anchor: opts && opts.around_ts != null ? opts.around_ts : null,
      highlightId: (opts && opts.highlight_id) || null,
      body: null, reqId: 0,
    };
    this.s = s;
    this.renderShell();
    this.load({ reset: true, around_ts: s.anchor });
    api.get('/api/conversations/' + encodeURIComponent(username)).then(info => {
      if (this.s !== s) return;
      setServerClock(info.now);
      s.info = info;
      this.renderHeader();
      this.paintStatus();
    }).catch(e => { if (this.s === s) toast(e.message); });
  }

  renderShell() {
    const s = this.s, root = this.root;
    root.innerHTML = `
      <div class="chat-hd"></div>
      <div class="chat-tools">
        <div class="cv-search-wrap">
          ${ic('search', 's-pre')}
          <input class="in" id="cv-search" type="search" placeholder="在这个会话里搜索" autocomplete="off">
          <button class="s-clear" id="cv-search-clear" type="button" aria-label="清除搜索" hidden>${ic('x')}</button>
        </div>
        <div class="cv-filters">
          ${FILTERS.map(f => `<button class="cv-f${f[0] === 'all' ? ' on' : ''}" type="button" data-t="${f[0]}">${f[1]}</button>`).join('')}
        </div>
        <span class="sp"></span>
        <div class="cv-right">
          <div class="cv-date-wrap" id="cv-date-wrap" title="跳到某一天">
            <span class="cv-date-btn">${ic('calendar')}<span id="cv-date-label">按日期</span></span>
            <input class="cv-date-native" id="cv-date" type="date" aria-label="跳到某一天">
          </div>
          <button class="btn sm cv-reset" id="cv-reset" type="button" hidden>${ic('refresh')}重置</button>
          <span class="stat" id="cv-stat"></span>
        </div>
      </div>
      <div class="cv-banner" id="cv-banner" hidden></div>
      <div class="chat-body" id="cv-body">
        <div class="chat-pad" id="cv-sentinel"></div>
        <div class="pager" id="cv-top" hidden><button class="btn" type="button"></button></div>
        <div class="chat-empty"><span class="spin"></span><div style="margin-top:10px">正在读取聊天记录…</div></div>
      </div>
      <button class="to-latest" id="cv-latest" type="button" hidden>${ic('down')}回到最新</button>`;
    s.body = root.querySelector('#cv-body');

    let timer = 0;
    const search = root.querySelector('#cv-search');
    const clearBtn = root.querySelector('#cv-search-clear');
    const syncClear = () => { if (clearBtn) clearBtn.hidden = !search.value; };
    search.addEventListener('input', () => {
      syncClear();
      clearTimeout(timer);
      timer = setTimeout(() => { if (this.s === s) this.setQuery(search.value.trim()); }, 400);
    });
    search.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.isComposing) {
        e.preventDefault();
        clearTimeout(timer);
        if (this.s === s) this.setQuery(search.value.trim());
      } else if (e.key === 'Escape' && search.value) {
        e.stopPropagation();
        search.value = '';
        syncClear();
        clearTimeout(timer);
        if (this.s === s) this.setQuery('');
      }
    });
    clearBtn.addEventListener('click', () => {
      search.value = '';
      syncClear();
      clearTimeout(timer);
      if (this.s === s) this.setQuery('');
      search.focus();
    });
    root.querySelectorAll('.cv-f').forEach(b => b.addEventListener('click', () => {
      if (this.s !== s) return;
      root.querySelectorAll('.cv-f').forEach(x => x.classList.toggle('on', x === b));
      this.setTypes(b.dataset.t);
    }));
    root.querySelector('#cv-date').addEventListener('change', e => {
      if (this.s !== s) return;
      this.syncDateUi();
      if (!e.target.value) return;
      const ts = dateToTs(e.target.value);
      if (ts != null) {
        s.anchor = ts;
        s.highlightId = null;
        this.load({ reset: true, around_ts: ts });
      }
    });
    root.querySelector('#cv-reset').addEventListener('click', () => this.resetFilters());
    root.querySelector('#cv-banner').addEventListener('click', e => {
      if (e.target.closest('#cv-banner-clear')) this.resetFilters();
    });
    root.querySelector('#cv-latest').addEventListener('click', () => this.toLatest());
    root.querySelector('#cv-top button').addEventListener('click', () => this.loadMore('older'));
    s.body.addEventListener('scroll', () => this.onScroll(), { passive: true });
    s.body.addEventListener('click', e => {
      const act = e.target.closest('[data-act]');
      if (act) {
        if (act.dataset.act === 'copy') {
          copyText(act.dataset.copyText || '');
          return;
        }
        if (act.dataset.act === 'ctx') {
          this.jumpToContext(Number(act.dataset.ts) || 0, act.dataset.mid || '');
          return;
        }
      }
      if (e.target.closest('.b.file') && s.info) toast('这里只显示文件信息，暂不支持下载');
    });
  }

  renderHeader() {
    const s = this.s, c = s.info || {}, st = c.stats || {};
    const badge = c.is_group ? '<span class="c-badge">群聊</span>' : c.kind === 'official' ? '<span class="c-badge">公众号</span>' : '';
    const subParts = [];
    if (c.remark && c.nickname && c.nickname !== c.remark) subParts.push(`<span>昵称：${esc(c.nickname)}</span>`);
    if (c.alias) subParts.push(`<button class="copy-alias" type="button" data-alias="${esc(c.alias)}" title="点击复制微信号">微信号：${esc(c.alias)}</button>`);
    if (st.count) subParts.push(`<span>共 ${Number(st.count).toLocaleString('en-US')} 条${st.first_time ? ' · ' + esc(st.first_time.slice(0, 10)) + ' 起' : ''}</span>`);
    const hd = this.root.querySelector('.chat-hd');
    hd.innerHTML = avatarHtml(c.username, c.name) +
      `<div class="ch-main"><div class="ch-name"><span class="nm">${esc(c.name || s.username)}</span>${badge}</div>` +
      `<div class="ch-sub">${subParts.join('<span class="sep">·</span>')}</div></div>` +
      `<button class="btn sm ask-this" id="cv-ask-this" type="button" title="在 AI 问答里针对这个会话提问">${ic('spark')}<span>问这个会话</span></button>`;
    const copyAlias = hd.querySelector('.copy-alias');
    if (copyAlias) copyAlias.addEventListener('click', () => copyText(copyAlias.dataset.alias || ''));
    const askBtn = hd.querySelector('#cv-ask-this');
    if (askBtn) askBtn.addEventListener('click', () => this.hooks.askInChat && this.hooks.askInChat(c));
    if (this.hooks.onTitle) this.hooks.onTitle(c.name || s.username);
  }

  syncDateUi() {
    const date = this.root.querySelector('#cv-date');
    const wrap = this.root.querySelector('#cv-date-wrap');
    const label = this.root.querySelector('#cv-date-label');
    const val = date ? date.value : '';
    if (wrap) wrap.classList.toggle('on', Boolean(val));
    if (label) label.textContent = val || '按日期';
  }

  setTypes(t) { const s = this.s; s.types = t; s.anchor = null; s.highlightId = null; this.load({ reset: true }); }
  setQuery(q) { const s = this.s; s.q = q; s.anchor = null; s.highlightId = null; this.load({ reset: true }); }

  resetFilters() {
    const s = this.s;
    if (!s) return;
    s.q = '';
    s.types = 'all';
    s.anchor = null;
    s.highlightId = null;
    const search = this.root.querySelector('#cv-search');
    const clearBtn = this.root.querySelector('#cv-search-clear');
    const date = this.root.querySelector('#cv-date');
    if (search) search.value = '';
    if (clearBtn) clearBtn.hidden = true;
    if (date) date.value = '';
    this.syncDateUi();
    this.root.querySelectorAll('.cv-f').forEach(x => x.classList.toggle('on', x.dataset.t === 'all'));
    this.load({ reset: true });
  }

  jumpToContext(ts, mid) {
    const s = this.s;
    if (!s) return;
    s.q = '';
    s.types = 'all';
    s.anchor = ts;
    s.highlightId = mid || null;
    const search = this.root.querySelector('#cv-search');
    const clearBtn = this.root.querySelector('#cv-search-clear');
    const date = this.root.querySelector('#cv-date');
    if (search) search.value = '';
    if (clearBtn) clearBtn.hidden = true;
    if (date) date.value = '';
    this.syncDateUi();
    this.root.querySelectorAll('.cv-f').forEach(x => x.classList.toggle('on', x.dataset.t === 'all'));
    this.load({ reset: true, around_ts: ts });
  }

  loadMore(dir) {
    const s = this.s;
    if (!s || s.busy) return;
    const cur = s[dir];
    if (dir === 'older' && (!cur || !cur.has_more)) return;
    this.load({ direction: dir, cursor: cur ? cur.cursor : null });
  }

  toLatest() {
    const s = this.s;
    if (!s) return;
    if (s.q || s.types !== 'all') {
      this.resetFilters();
    } else if (s.msgs.length && s.newer && !s.newer.has_more) {
      s.body.scrollTo({ top: s.body.scrollHeight, behavior: 'smooth' });
    } else {
      s.anchor = null;
      s.highlightId = null;
      const date = this.root.querySelector('#cv-date');
      if (date) date.value = '';
      this.syncDateUi();
      this.load({ reset: true });
    }
  }

  // reset：取最新一页（或从 around_ts 开始）；否则按游标取更早 / 更新的一页
  async load(o) {
    const s = this.s;
    if (!s) return;
    if (!o.reset && s.busy) return;
    const req = ++s.reqId;
    s.busy = o.reset ? 'reset' : o.direction;
    this.paintStatus();
    try {
      const params = { username: s.username, limit: 50 };
      if (o.reset) { if (o.around_ts != null) params.around_ts = o.around_ts; }
      else { params.cursor = o.cursor; params.direction = o.direction; }
      if (s.types !== 'all') params.types = s.types;
      if (s.q) params.q = s.q;
      const data = await api.get('/api/messages' + qs(params));
      if (this.s !== s || s.reqId !== req) return;
      const incoming = data.messages || [];
      if (o.reset) {
        s.msgs = incoming.slice();
        s.older = data.older || { has_more: false };
        s.newer = data.newer || { has_more: false };
        this.paintBody(o.around_ts != null ? 'anchor' : 'bottom');
      } else {
        const added = mergeMsgs(s.msgs, incoming);
        // 只更新翻的那一侧：另一侧的游标以它那边的边缘消息为准，没有变
        s[o.direction] = incoming.length ? (data[o.direction] || { has_more: false }) : { cursor: o.cursor, has_more: false };
        this.paintBody(o.direction === 'older' ? 'keep' : 'stay');
        if (!added && o.direction === 'newer') toast('后面没有更多的消息了');
      }
    } catch (e) {
      if (this.s === s && s.reqId === req) this.paintError(e);
    } finally {
      if (this.s === s && s.reqId === req) { s.busy = ''; this.paintStatus(); this.autoFill(); }
    }
  }

  // 顶部还在可视区附近（内容不足一屏）且还有更早的消息：自动再取一页
  autoFill() {
    const s = this.s, body = s && s.body;
    if (!body || s.busy || !s.msgs.length || !s.older || !s.older.has_more) return;
    // 只看滚动位置：接近顶部（或内容不足一屏、根本滚不动）时才再取一页
    if (body.scrollTop < 300) setTimeout(() => { if (this.s === s && !s.busy) this.load({ direction: 'older', cursor: s.older.cursor }); }, 150);
  }

  paintStatus() {
    const s = this.s, root = this.root;
    if (!s) return;
    const stat = root.querySelector('#cv-stat');
    const filtered = Boolean(s.q || s.types !== 'all');
    if (stat) stat.textContent = s.busy ? '读取中…' : (filtered && s.msgs.length ? '找到 ' + s.msgs.length + ' 条' : '');
    const reset = root.querySelector('#cv-reset');
    if (reset) reset.hidden = !(filtered || s.anchor != null);
    const banner = root.querySelector('#cv-banner');
    if (banner) {
      if (filtered) {
        const desc = [];
        if (s.q) desc.push('包含“' + s.q + '”');
        if (s.types !== 'all') desc.push((TYPE_LABEL[s.types] || s.types) + '消息');
        banner.hidden = false;
        banner.innerHTML = `${ic('info')}<span>正在筛选：<b>${esc(desc.join(' · '))}</b>，悬停消息点「上下文」可回到完整对话</span><button class="linklike" id="cv-banner-clear" type="button">清除筛选</button>`;
      } else {
        banner.hidden = true;
        banner.innerHTML = '';
      }
    }
    const top = root.querySelector('#cv-top');
    if (top) {
      top.hidden = !(s.older && s.older.has_more && s.msgs.length) || !!s.busy;
      top.querySelector('button').innerHTML = ic('up') + '加载更早的消息';
    }
    this.updateLatestBtn();
  }

  updateLatestBtn() {
    const s = this.s, body = s && s.body;
    const latest = this.root.querySelector('#cv-latest');
    if (!latest || !body || !s) return;
    if (s.busy) { latest.hidden = true; return; }
    const dist = body.scrollHeight - body.scrollTop - body.clientHeight;
    latest.hidden = !(dist > 320 || (s.newer && s.newer.has_more && dist > 60));
  }

  paintBody(mode) {
    const s = this.s, body = s.body;
    if (!body) return;
    const info = s.info || {};
    const filtered = Boolean(s.q || s.types !== 'all');
    const o = { contact: info, group: !!info.is_group, me: this.hooks.me ? this.hooks.me() : '', q: s.q, actions: true, filtered };
    if (mode === 'anchor' && s.anchor != null) {
      const hit = (s.highlightId && s.msgs.find(m => m.id === s.highlightId)) ||
        s.msgs.find(m => Number(m.ts) >= Number(s.anchor)) || s.msgs[s.msgs.length - 1];
      o.mark = hit ? hit.id : null;
    }
    const h0 = body.scrollHeight, top0 = body.scrollTop;
    body.querySelectorAll('.tl,.chat-empty').forEach(n => n.remove());
    const html = s.msgs.length ? transcript(s.msgs, o)
      : `<div class="chat-empty">${esc(s.q ? '没有找到包含“' + s.q + '”的消息' : s.types === 'all' ? '这个会话里还没有消息' : '没有' + (TYPE_LABEL[s.types] || '这类') + '消息')}</div>`;
    body.insertAdjacentHTML('beforeend', html);
    if (mode === 'bottom') body.scrollTop = body.scrollHeight;
    else if (mode === 'anchor') {
      const target = (s.highlightId && body.querySelector(`[data-mid="${CSS.escape ? CSS.escape(s.highlightId) : s.highlightId.replace(/"/g, '\\"')}"]`)) || body.querySelector('.jump-mark');
      if (target) {
        body.scrollTop += target.getBoundingClientRect().top - body.getBoundingClientRect().top - 72;
        if (target.classList.contains('row')) {
          target.classList.remove('msg-flash');
          void target.offsetWidth;
          target.classList.add('msg-flash');
        }
      } else body.scrollTop = body.scrollHeight;
    } else if (mode === 'keep') body.scrollTop = top0 + (body.scrollHeight - h0);
    else body.scrollTop = top0;
    this.paintStatus();
  }

  paintError(e) {
    const s = this.s;
    if (!s.body) return;
    s.body.querySelectorAll('.tl,.chat-empty').forEach(n => n.remove());
    const src = SOURCE_ERRORS.has(e.code);
    s.body.insertAdjacentHTML('beforeend', `<div class="chat-empty"><div style="font-weight:600;color:var(--text)">${esc(friendly(e))}</div>` +
      `<div class="acts" style="justify-content:center;margin-top:12px"><button class="btn pri" id="cv-retry">重试</button>${src ? '<button class="btn" id="cv-set">去设置</button>' : ''}</div></div>`);
    s.body.querySelector('#cv-retry').addEventListener('click', () => this.load({ reset: true }));
    const g = s.body.querySelector('#cv-set');
    if (g) g.addEventListener('click', () => this.hooks.openSettings && this.hooks.openSettings('data'));
  }

  onScroll() {
    this.updateLatestBtn();
  }
}
