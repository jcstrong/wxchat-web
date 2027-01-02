// 主程序：启动时决定显示哪一页（首次设置 / 登录 / 主界面），管理问答流程、会话列表和两个视图
import { $, $$, esc, ic, el, toast, shortTime, clockOf, pad, debounce } from './util.js';
import { api, qs, friendly, setUnauthorizedHandler } from './api.js';
import { resultCard, workingCard } from './cards.js';
import { avatarHtml, isLightboxOpen, closeLightbox } from './bubbles.js';
import { ChatView } from './chatview.js';
import { showSetup, showLogin, showOffline } from './gate.js';
import { openSettings, closeSettings, isSettingsOpen } from './settings.js';

const st = {
  status: null, engine: null, all: [], convs: [], convTotal: 0, convQ: '', convKind: '', convOffset: 0, convHasMore: false, convLoading: false,
  me: '', agentMode: 'off',
  queries: [], byId: new Map(), childOf: new Map(), running: new Set(), view: 'ask', demoGate: false, hold: false,
  histCollapsed: false, histExpanded: false, activeQid: '', scope: null,
  pin: null, pinScroll: 0,   // 要保持位置不变的那一问（刚出结果的、或正在处理的）
};
const CONV_PAGE = 120;
const HIST_COLLAPSED_KEY = 'wxweb_hist_collapsed';
const TYPE_ICON = { answer: 'clock', messages: 'chat', files: 'doc', choice: 'user', empty: 'search', error: 'warn', need_agent: 'bot' };
let chat = null;
let io = null;

const ssGet = () => { try { return sessionStorage.getItem('wxweb_gate'); } catch (e) { return null; } };
const ssSet = v => { try { sessionStorage.setItem('wxweb_gate', v); } catch (e) { /* 隐私模式下可能不可用，不影响使用 */ } };
const lsGet = k => { try { return localStorage.getItem(k); } catch (e) { return null; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* 隐私模式下可能不可用 */ } };

init();

async function init() {
  bind();
  setUnauthorizedHandler(() => toLogin());
  try {
    st.status = await api.get('/api/status');
  } catch (e) {
    return showOffline($('#gate'), e.message, () => location.reload());
  }
  st.demoGate = !!st.status.demo && ssGet() === '1';
  if (!st.status.setup) return showSetup($('#gate'), st.status, enterApp);
  if (!st.status.authenticated) return toLogin();
  enterApp();
}

function toLogin() {
  if (io) io.disconnect();
  $('#app').hidden = true;
  $('#app').classList.remove('nav-open');
  document.body.classList.remove('sheet-open');
  showLogin($('#gate'), () => {
    if (st.status.demo) ssSet('1');
    st.demoGate = !!st.status.demo;
    enterApp();
  });
}

async function enterApp() {
  $('#gate').hidden = true;
  $('#gate').innerHTML = '';
  $('#app').hidden = false;
  try { st.status = await api.get('/api/status'); } catch (e) { /* 沿用已有的状态 */ }
  st.agentMode = st.status.agent_mode || 'off';
  st.histCollapsed = lsGet(HIST_COLLAPSED_KEY) === '1';
  const demo = !!st.status.demo;
  $('#brand-sub').textContent = demo ? '演示模式 · 虚构数据' : '只在本机处理';
  $('#nav-ask-sub').textContent = st.agentMode === 'off' ? '本机检索' : 'Agent';
  updatePlaceholder();
  setHint();
  syncHistToggle();
  $('#thread-in').innerHTML = '<div class="card lazy"><span class="spin sm"></span>正在读取…</div>';
  await Promise.all([loadEngine(), loadConversations()]);
  if ($('#app').hidden) return;
  await loadHistory();
  if ($('#app').hidden) return;
  renderExamples();
  renderPills();
  demoHook();
}

function setHint() {
  const h = $('#hint');
  if (st.agentMode === 'off') {
    h.innerHTML = '可按联系人 / 日期 / 关键词 / 文件类型提问 · Enter 发送，Shift + Enter 换行 · <button class="linklike" id="hint-agent">接入 agent 后可以自由提问</button>';
    const b = $('#hint-agent');
    if (b) b.addEventListener('click', () => openSettings(settingsHooks(), 'agent'));
  } else {
    h.textContent = '已接入 agent，可以自由提问 · Enter 发送，Shift + Enter 换行';
  }
}

/* ------------------------------------------------------------ 状态与列表 */
async function loadEngine() {
  try { st.engine = await api.get('/api/engine/status'); } catch (e) { st.engine = null; }
  const my = st.engine && st.engine.engine && st.engine.engine.my_username;
  if (my) st.me = my;
}

function indexBuilding() {
  const idx = (st.engine && st.engine.engine && st.engine.engine.index) || {};
  return !!idx.building;
}

function updatePlaceholder() {
  const ta = $('#ta');
  if (!ta) return;
  if (st.scope) {
    ta.placeholder = st.agentMode === 'off'
      ? `问关于「${st.scope.name}」的聊天，例如：最早一次聊天、发过的文件`
      : `问关于「${st.scope.name}」的任何问题，例如：总结最近一周聊了什么`;
  } else {
    ta.placeholder = st.agentMode === 'off'
      ? '用一句话描述要查的聊天，例如：我和某人最早一次聊天是什么时候'
      : '想查什么直接问，例如：总结一下我最近一周和某人聊了什么';
  }
}

function setScope(info) {
  st.scope = info && info.username ? { username: info.username, name: info.name || info.username } : null;
  const bar = $('#scope-bar');
  if (bar) {
    if (st.scope) {
      bar.hidden = false;
      bar.innerHTML = `<span class="scope-chip">${ic('user')}<span>针对会话：<b>${esc(st.scope.name)}</b></span><button class="scope-x" id="scope-clear" type="button" aria-label="取消限定">${ic('x')}</button></span>`;
      const x = $('#scope-clear');
      if (x) x.addEventListener('click', () => setScope(null));
    } else {
      bar.hidden = true;
      bar.innerHTML = '';
    }
  }
  updatePlaceholder();
  renderExamples();
}

function syncHistToggle() {
  const wrap = $('#hist-wrap'), btn = $('#hist-toggle'), box = $('#hist');
  if (!wrap || !btn || !box) return;
  wrap.hidden = !!st.convQ;
  wrap.classList.toggle('collapsed', st.histCollapsed);
  btn.setAttribute('aria-expanded', st.histCollapsed ? 'false' : 'true');
  box.hidden = st.histCollapsed;
}

async function loadConversations(opts) {
  const append = !!(opts && opts.append);
  if (append && (st.convLoading || !st.convHasMore)) return;
  st.convLoading = true;
  const offset = append ? st.convOffset : 0;
  try {
    const r = await api.get('/api/conversations' + qs({
      q: st.convQ || undefined,
      kind: st.convKind || 'chat',
      limit: CONV_PAGE,
      offset: offset || undefined,
    }));
    const items = (r && r.items) || [];
    st.convs = append ? st.convs.concat(items) : items;
    st.convTotal = (r && r.total) || st.convs.length;
    st.convOffset = offset + items.length;
    st.convHasMore = Boolean(r && r.has_more);
  } catch (e) {
    if (e.status === 401) { st.convLoading = false; return; }
    if (!append) { st.convs = []; st.convTotal = 0; st.convOffset = 0; st.convHasMore = false; }
  } finally {
    st.convLoading = false;
  }
  if (!st.convQ && !st.convKind && !append) {
    st.all = st.convs;
    const me = st.convs.find(c => c.is_me);
    if (me) st.me = me.username;
  }
  if (!$('#app').hidden) renderConvs();
}

function searchConvs(q) {
  st.convQ = q;
  syncHistToggle();
  const clr = $('#conv-q-clear'), kbd = $('#conv-q-kbd');
  if (clr) clr.hidden = !q;
  if (kbd) kbd.hidden = !!q;
  loadConversations({ append: false });
}

function renderConvs() {
  const box = $('#convs'), more = $('#conv-more');
  $('#conv-count').textContent = st.convTotal ? String(st.convTotal) : '';
  if (more) more.hidden = !st.convHasMore;
  if (!st.convs.length) {
    const emptyText = st.convQ ? '没有匹配的联系人或群聊'
      : st.convKind ? '这个分类下没有会话'
      : (st.engine && st.engine.error ? '数据源有问题，请到设置里检查' : (indexBuilding() ? '正在读取聊天记录…' : '还没有读到聊天记录'));
    box.innerHTML = `<div class="side-empty">${emptyText}</div>`;
    return;
  }
  box.innerHTML = st.convs.map(c => {
    const on = st.view === 'chat' && chat && chat.username === c.username;
    const badge = c.is_group ? '<span class="c-badge">群聊</span>' : c.kind === 'official' ? '<span class="c-badge">公众号</span>' : c.is_me ? '<span class="c-badge">我</span>' : '';
    return `<button class="conv${on ? ' on' : ''}" type="button" data-u="${esc(c.username)}">${avatarHtml(c.username, c.name)}` +
      `<span class="c-main"><span class="c-name"><span class="nm">${esc(c.name || c.username)}</span>${badge}</span><span class="c-sum">${esc(c.summary || '')}</span></span>` +
      `<span class="c-time">${esc(shortTime(c.last_ts))}</span></button>`;
  }).join('');
}

function nameOf(username) {
  const c = (st.all || []).find(x => x.username === username);
  return c ? c.name : '';
}

async function loadHistory() {
  let list = [];
  try {
    const r = await api.get('/api/queries?limit=60');
    list = (r && r.queries) || [];
  } catch (e) { /* 读不到历史不影响提问 */ }
  st.queries = list;
  st.byId = new Map(list.map(r => [r.id, r]));
  st.childOf = new Map(list.filter(r => r.context && r.context.parent).map(r => [r.context.parent, r]));
  if ($('#app').hidden) return;
  renderHist();
  renderThread();
}

function histMeta(r) {
  if (r.status === 'working') return '处理中…';
  if (r.type === 'choice') return st.childOf.has(r.id) ? '已选择' : '等你选择';
  if (r.type === 'error' || r.type === 'need_agent') return r.type === 'error' ? '没成功' : '需要 agent';
  const s = String(r.summary || '').replace(/\s+/g, ' ').trim();
  return s ? s.slice(0, 48) : clockOf(r.created_at);
}

function histTag(r) {
  if (r.status === 'working') return '<span class="hi-tag">处理中</span>';
  if (r.type === 'choice' && !st.childOf.has(r.id)) return '<span class="hi-tag warn">待选</span>';
  if (r.type === 'error' || r.type === 'need_agent') return '<span class="hi-tag err">失败</span>';
  return '';
}

function renderHist() {
  const box = $('#hist'), cnt = $('#hist-count');
  $('#hist-clear').hidden = !st.queries.length;
  if (cnt) cnt.textContent = st.queries.length ? String(st.queries.length) : '';
  syncHistToggle();
  if (!st.queries.length) {
    box.innerHTML = '<div class="side-empty">还没有提问</div>';
    return;
  }
  const limit = st.histExpanded ? st.queries.length : 4;
  const shown = st.queries.slice(0, limit);
  const more = st.queries.length - shown.length;
  box.innerHTML = shown.map(r => {
    const meta = histMeta(r);
    const tip = meta ? `${r.text}\n${meta}` : r.text;
    return `<div class="hist-row">` +
      `<button class="hist-item${st.activeQid === r.id ? ' on' : ''}" type="button" data-q="${esc(r.id)}" title="${esc(tip)}">` +
      `<span class="hi-ic">${r.status === 'working' ? '<span class="spin sm"></span>' : ic(TYPE_ICON[r.type] || 'chat')}</span>` +
      `<span class="hi-q">${esc(r.text)}</span>${histTag(r)}</button>` +
      `<button class="hi-del" type="button" data-del="${esc(r.id)}" title="删除这条历史" aria-label="删除">${ic('x')}</button></div>`;
  }).join('') +
    (st.queries.length > 4 ? `<button class="hist-more" type="button" id="hist-more">${more > 0 ? `展开其余 ${more} 条` : '收起历史'}</button>` : '');
}

/* ------------------------------------------------------------ 问答 */
const modeOf = () => (st.agentMode === 'off' ? 'builtin' : st.agentMode);

function pickTag(rec) {
  const u = rec.context && rec.context.username;
  return u ? '选了：' + (nameOf(u) || u) : '';
}

function newTurn(rec) {
  const turn = el('div', 'turn');
  if (rec.id) {
    turn.id = 'turn-' + rec.id;
    turn.dataset.qid = rec.id;
  }
  const tag = pickTag(rec);
  turn.innerHTML = `<div class="q-row">${tag ? `<span class="ctx-tag">${ic('user')}${esc(tag)}</span>` : ''}<div class="q">${esc(rec.text || '')}</div></div><div class="slot"></div>`;
  return turn;
}

function renderThread() {
  const tin = $('#thread-in');
  if (io) io.disconnect();
  st.pin = null;
  tin.innerHTML = '';
  if (!st.queries.length) {
    tin.appendChild(hero());
    return;
  }
  io = new IntersectionObserver(entries => {
    for (const en of entries) {
      if (!en.isIntersecting) continue;
      io.unobserve(en.target);
      hydrate(en.target);
    }
  }, { root: $('#thread'), rootMargin: '900px 0px' });
  for (const rec of st.queries.slice().reverse()) {   // 旧的在上
    const turn = newTurn(rec);
    tin.appendChild(turn);
    if (rec.status === 'working') hydrate(turn);
    else {
      turn.querySelector('.slot').appendChild(el('div', 'card lazy', '<span class="spin sm"></span>加载结果…'));
      io.observe(turn);
    }
  }
  const th = $('#thread');
  th.scrollTop = th.scrollHeight;
}

// 把某一问对齐到滚动区的顶部或底部，并记住它：之后上方的内容有增减，都保持它不动
function pin(turn, where) {
  const th = $('#thread');
  const t = turn.getBoundingClientRect(), c = th.getBoundingClientRect();
  th.scrollTop += where === 'start' ? (t.top - c.top - 12) : (t.bottom - c.bottom + 12);
  st.pin = turn;
  st.pinScroll = th.scrollTop;
}

// 在 keepPin 里改动页面：如果用户没有手动滚动过，就抵消掉这次改动造成的位移
function keepPin(change) {
  const p = st.pin;
  const valid = p && document.body.contains(p);
  const th = $('#thread');
  const top0 = valid ? p.getBoundingClientRect().top : 0;
  change();
  if (!valid || Math.abs(th.scrollTop - st.pinScroll) > 4) return;   // 用户已经滚动过：不干预
  const dy = p.getBoundingClientRect().top - top0;
  if (dy) {
    th.scrollTop += dy;
    st.pinScroll = th.scrollTop;
  }
}

function removeHero() {
  const h = $('#thread-in .hero');
  if (h) h.remove();
}

function hero() {
  const ex = exampleList().slice(0, 4);
  const icons = ['clock', 'chat', 'doc', 'users'];
  const demo = !!st.status.demo;
  return el('div', 'hero', `<div class="h-ic">${ic('chat')}</div>
    <h1>用一句话，查任意一段聊天记录</h1>
    <p>像平时说话一样提问：某天和某人的对话、第一次聊天的时间、对方发过的文件。左边是可以直接翻看的聊天。</p>
    <div class="ex-grid">${ex.map((q, i) => `<button class="ex" data-ask="${esc(q)}"><span class="e-ic">${ic(icons[i % icons.length])}</span><span>${esc(q)}</span></button>`).join('')}</div>
    <div class="hero-note">${ic('shield')}${demo ? '演示模式：这里的联系人和聊天内容都是虚构的' : '聊天记录只在这台电脑上解密和检索'}</div>`);
}

function exampleList() {
  if (st.scope) {
    const n = st.scope.name;
    return st.agentMode === 'off'
      ? [
        `我和${n}最早一次聊天是什么时候`,
        `我和${n}一共聊了多少条`,
        `${n}发过的文件`,
        `最近一个月和${n}的聊天记录`,
      ]
      : [
        `总结一下我最近一周和${n}聊了什么`,
        `我和${n}最早一次聊天是什么时候`,
        `${n}最近发过什么文件或重要信息`,
        `我和${n}一共聊了多少条`,
      ];
  }
  const all = st.all || [];
  const clean = all.filter(c => c.kind === 'friend' && !c.is_me && !/[（(]/.test(c.name || ''));
  const a = clean[0], b = clean[1] || a;
  const g = all.find(c => c.is_group);
  const day = c => String((c && c.last_time) || '').slice(0, 10);
  if (!a) return ['帮助'];
  if (st.agentMode === 'off') {
    return [
      `我和${a.name}最早一次聊天是什么时候`,
      `查 ${day(a)} 和${a.name}的聊天记录`,
      g ? `上周五${g.name}聊了什么` : `上周五和${b.name}聊了什么`,
      `${a.name}发过的文件`,
    ];
  }
  return [
    `总结一下我最近一周和${a.name}聊了什么`,
    `${a.name}最近在找我要什么`,
    g ? `上周${g.name}聊了什么，帮我列个要点` : `对比一下我最近分别和${a.name}、${b.name}聊了什么`,
    `帮我找找最近一个月里有人提到“报销”的消息`,
  ];
}

function renderExamples() {
  $('#exrow').innerHTML = exampleList().map(q => `<button class="ex-chip" data-ask="${esc(q)}">${esc(q)}</button>`).join('');
}

function hooks() {
  return {
    ask: text => ask(text),
    retry: text => ask(text),
    openChat: (u, o) => openChat(u, o),
    openSettings: sec => openSettings(settingsHooks(), sec),
    chose: onChose,
    agentOn: () => st.agentMode !== 'off',
    childOf: qid => st.childOf.get(qid),
    me: () => st.me,
  };
}

function settingsHooks() {
  return {
    onAgentChange(mode) {
      st.agentMode = mode;
      $('#nav-ask-sub').textContent = mode === 'off' ? '本机检索' : 'Agent';
      updatePlaceholder();
      renderPills();
      renderExamples();
      setHint();
    },
    onEngineChanged() { loadEngine().then(renderPills); loadConversations(); },
    onDataChanged() { loadConversations(); },
    onLogout() { toLogin(); },
  };
}

async function ask(text) {
  text = String(text || '').trim();
  if (!text) return null;
  closeNav();
  switchView('ask');
  removeHero();
  const tin = $('#thread-in'), ta = $('#ta');
  ta.value = '';
  ta.style.height = '';
  const wk = workingCard(modeOf());
  if (st.hold) {   // 只摆出“处理中”的界面（演示和截图用）
    const turn = el('div', 'turn', `<div class="q-row"><div class="q">${esc(text)}</div></div>`);
    turn.querySelector('.q-row').after(wk.el);
    tin.appendChild(turn);
    pin(turn, 'end');
    return null;
  }
  let rec;
  try {
    const payload = st.scope ? { text, context: { username: st.scope.username } } : { text };
    rec = await api.post('/api/queries', payload);
  } catch (e) {
    wk.stop();
    const turn = el('div', 'turn', `<div class="q-row"><div class="q">${esc(text)}</div></div><div class="slot"></div>`);
    turn.querySelector('.slot').appendChild(resultCard({ text, result: { type: 'error', title: '问题没有提交成功', detail: friendly(e), code: e.code } }, hooks()));
    tin.appendChild(turn);
    return null;
  }
  const turn = newTurn(rec);
  turn.querySelector('.slot').appendChild(wk.el);
  tin.appendChild(turn);
  st.queries.unshift(rec);
  st.byId.set(rec.id, rec);
  renderHist();
  pin(turn, 'end');
  return runQuery(rec.id, turn, { wk, reveal: true, text });
}

// 向服务端轮询一个问题的结果，直到完成；wk 是已经在显示的“处理中”卡片
async function runQuery(qid, turn, o) {
  o = o || {};
  if (st.running.has(qid)) return st.byId.get(qid);
  st.running.add(qid);
  const slot = turn.querySelector('.slot');
  let wk = o.wk || null;
  try {
    let rec;
    for (;;) {
      // 短轮询：每次请求立即返回，不占着连接。浏览器对同一地址只开有限的连接，
      // 如果每个处理中的问题都挂一条长连接，同时问几个问题就会把连接占满、整页卡住。
      rec = await api.get('/api/queries/' + qid);
      if (!document.body.contains(slot)) return rec;   // 页面已经重绘
      if (rec.status !== 'working') break;
      if (!wk) {
        wk = workingCard(modeOf());
        slot.innerHTML = '';
        slot.appendChild(wk.el);
      }
      await new Promise(r => setTimeout(r, document.hidden ? 6000 : 1500));
    }
    keepPin(() => {
      if (wk) { wk.stop(); wk.el.remove(); }
      slot.innerHTML = '';
      slot.appendChild(resultCard(rec, hooks()));
    });
    st.byId.set(qid, rec);
    const i = st.queries.findIndex(x => x.id === qid);
    if (i >= 0) st.queries[i] = rec;
    renderHist();
    if (o.reveal) reveal(turn);
    return rec;
  } catch (e) {
    if (!document.body.contains(slot)) return null;
    const known = st.byId.get(qid) || {};
    keepPin(() => {
      if (wk) { wk.stop(); wk.el.remove(); }
      slot.innerHTML = '';
      slot.appendChild(resultCard({ id: qid, text: o.text || known.text || '', result: { type: 'error', title: '没拿到结果', detail: friendly(e), code: e.code } }, hooks()));
    });
    return null;
  } finally {
    st.running.delete(qid);
  }
}

function hydrate(turn) {
  const id = turn.dataset.qid;
  if (!id) return Promise.resolve(null);
  return runQuery(id, turn, { text: (st.byId.get(id) || {}).text });
}

// 结果比可视区高时停在结果的开头，方便从头读；否则整张卡片贴底显示
function reveal(turn) {
  const th = $('#thread'), card = turn.querySelector('.card');
  pin(turn, card && card.offsetHeight > th.clientHeight - 24 ? 'start' : 'end');
}

function onChose(state, next, label) {
  const old = $('#card-' + state.qid);
  if (old) old.replaceWith(el('div', 'card picked-card', `${ic('check')}已选择：${esc(label)}`));
  st.childOf.set(state.qid, next);
  st.queries.unshift(next);
  st.byId.set(next.id, next);
  renderHist();
  const turn = newTurn(next);
  const wk = workingCard(modeOf());
  turn.querySelector('.slot').appendChild(wk.el);
  $('#thread-in').appendChild(turn);
  pin(turn, 'end');
  runQuery(next.id, turn, { wk, reveal: true, text: next.text });
}

async function gotoQuery(id) {
  const rec = st.byId.get(id);
  st.activeQid = id;
  renderHist();
  switchView('ask');
  closeNav();
  let turn = document.getElementById('turn-' + id);
  if (!turn) {
    if (!rec) return;
    turn = newTurn(rec);
    turn.querySelector('.slot').appendChild(el('div', 'card lazy', '<span class="spin sm"></span>加载结果…'));
    insertTurn(turn, rec.created_at);
    hydrate(turn);
  }
  turn.scrollIntoView({ behavior: 'smooth', block: 'start' });
  const card = turn.querySelector('.card:not(.lazy):not(.work)');
  if (card) {
    card.classList.remove('flash');
    void card.offsetWidth;
    card.classList.add('flash');
  }
}

async function deleteQuery(id) {
  try {
    await api.del('/api/queries/' + id);
    st.queries = st.queries.filter(r => r.id !== id);
    st.byId.delete(id);
    if (st.activeQid === id) st.activeQid = '';
    const turn = document.getElementById('turn-' + id);
    if (turn) turn.remove();
    if (!st.queries.length) renderThread();
    renderHist();
  } catch (e) { toast(friendly(e)); }
}

// 把较早的一条问答插到线程里正确的位置
function insertTurn(turn, createdAt) {
  const tin = $('#thread-in');
  const others = $$('.turn', tin).filter(n => Number((st.byId.get(n.dataset.qid) || {}).created_at) > Number(createdAt));
  if (others.length) tin.insertBefore(turn, others[0]);
  else tin.appendChild(turn);
}

async function clearHistory() {
  if (!st.queries.length) return;
  if (!window.confirm('清空全部问答历史？聊天记录本身不受影响。')) return;
  try {
    await api.post('/api/queries/clear', {});
    st.queries = [];
    st.byId = new Map();
    st.childOf = new Map();
    renderHist();
    renderThread();
  } catch (e) { toast(friendly(e)); }
}

/* ------------------------------------------------------------ 视图切换 */
function closeNav() { $('#app').classList.remove('nav-open'); }

function switchView(v) {
  st.view = v;
  $('#app').classList.toggle('in-chat', v === 'chat');
  $('#view-ask').hidden = v !== 'ask';
  $('#view-chat').hidden = v !== 'chat';
  $('#back').hidden = v !== 'chat';
  $('#nav-ask').classList.toggle('on', v === 'ask');
  $('#t-title').textContent = v === 'ask' ? 'AI 问答' : ($('#t-title').dataset.chat || '聊天记录');
  $$('.conv').forEach(b => b.classList.toggle('on', v === 'chat' && chat && b.dataset.u === chat.username));
}

function openChat(username, opts) {
  switchView('ask');
  closeNav();
  if (!chat) {
    chat = new ChatView($('#view-chat'), {
      me: () => st.me,
      openSettings: sec => openSettings(settingsHooks(), sec),
      onTitle: name => { $('#t-title').dataset.chat = name; if (st.view === 'chat') $('#t-title').textContent = name; },
      askInChat: info => {
        setScope(info);
        switchView('ask');
        setTimeout(() => { const ta = $('#ta'); if (ta) ta.focus(); }, 30);
      },
    });
  }
  chat.open(username, opts || {});
  switchView('chat');
}

function renderPills() {
  const e = st.engine || {};
  const idx = (e.engine || {}).index || {};
  let eng;
  if (e.error) eng = `<button class="pill err" data-go="data">${ic('warn')}数据源有问题</button>`;
  else if (idx.building) eng = `<span class="pill"><span class="spin sm"></span>索引 ${esc(idx.done || 0)}/${esc(idx.total || '?')}</span>`;
  else eng = '<span class="pill ok"><span class="dot"></span>数据源就绪</span>';
  const ag = st.agentMode === 'off'
    ? `<button class="pill" data-go="agent" title="到设置里接入">${ic('bot')}未接入 agent</button>`
    : `<button class="pill ok" data-go="agent">${ic('bot')}agent 已接入</button>`;
  $('#pills').innerHTML = (st.status.demo ? '<span class="pill demo">演示模式 · 虚构数据</span>' : '') + eng + ag;
}

/* ------------------------------------------------------------ 事件 */
function autosize() {
  const ta = $('#ta');
  ta.style.height = 'auto';
  ta.style.height = Math.min(ta.scrollHeight, 140) + 'px';
}

function bind() {
  $('#menu').addEventListener('click', () => $('#app').classList.toggle('nav-open'));
  $('#scrim').addEventListener('click', closeNav);
  $('#nav-x').addEventListener('click', closeNav);
  $('#nav-ask').addEventListener('click', () => {
    closeNav();
    switchView('ask');
    setTimeout(() => { const ta = $('#ta'); if (ta) ta.focus(); }, 30);
  });
  $('#back').addEventListener('click', () => switchView('ask'));
  $('#gear').addEventListener('click', () => openSettings(settingsHooks()));
  $('#pills').addEventListener('click', e => { const b = e.target.closest('[data-go]'); if (b) openSettings(settingsHooks(), b.dataset.go); });
  $('#hist-toggle').addEventListener('click', () => {
    st.histCollapsed = !st.histCollapsed;
    lsSet(HIST_COLLAPSED_KEY, st.histCollapsed ? '1' : '0');
    syncHistToggle();
  });
  $('#hist').addEventListener('click', e => {
    const del = e.target.closest('[data-del]');
    if (del) { e.stopPropagation(); return deleteQuery(del.dataset.del); }
    const more = e.target.closest('#hist-more');
    if (more) { st.histExpanded = !st.histExpanded; return renderHist(); }
    const b = e.target.closest('[data-q]');
    if (b) gotoQuery(b.dataset.q);
  });
  $('#hist-clear').addEventListener('click', clearHistory);
  $('#conv-tabs').addEventListener('click', e => {
    const b = e.target.closest('[data-kind]');
    if (!b) return;
    const kind = b.dataset.kind || '';
    if (kind === st.convKind) return;
    st.convKind = kind;
    $$('#conv-tabs .side-tab').forEach(x => {
      const on = x === b;
      x.classList.toggle('on', on);
      x.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    loadConversations({ append: false });
  });
  $('#conv-more-btn').addEventListener('click', () => loadConversations({ append: true }));
  $('#side-scroll').addEventListener('scroll', () => {
    const sc = $('#side-scroll');
    if (!st.convHasMore || st.convLoading) return;
    if (sc.scrollHeight - sc.scrollTop - sc.clientHeight < 180) loadConversations({ append: true });
  }, { passive: true });
  $('#convs').addEventListener('click', e => { const b = e.target.closest('[data-u]'); if (b) openChat(b.dataset.u, {}); });
  document.addEventListener('click', e => {
    const t = e.target.closest('[data-ask]');
    if (t && !t.closest('.card')) ask(t.dataset.ask);
  });
  const ta = $('#ta'), sq = $('#conv-q');
  $('#send').addEventListener('click', () => ask(ta.value));
  ta.addEventListener('input', autosize);
  ta.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); ask(ta.value); }
  });
  sq.addEventListener('input', debounce(() => searchConvs(sq.value.trim()), 200));
  sq.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.isComposing) {
      e.preventDefault();
      const q = sq.value.trim();
      if (q !== st.convQ) searchConvs(q);
      else if (q && st.convs.length) openChat(st.convs[0].username, {});
    }
  });
  $('#conv-q-clear').addEventListener('click', () => {
    sq.value = '';
    searchConvs('');
    sq.focus();
  });
  document.addEventListener('keydown', e => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
      if ($('#app').hidden || isSettingsOpen() || isLightboxOpen()) return;
      e.preventDefault();
      if (window.innerWidth <= 860) $('#app').classList.add('nav-open');
      sq.focus();
      sq.select();
      return;
    }
    if (e.key !== 'Escape') return;
    if (isLightboxOpen()) closeLightbox();
    else if (isSettingsOpen()) closeSettings();
    else if (document.activeElement === sq && sq.value) { sq.value = ''; searchConvs(''); }
    else closeNav();
  });
}

/* ------------------------------------------------------------ 演示入口（仅演示模式） */
function demoHook() {
  const name = (location.hash.match(/^#demo=([a-z_]+)/) || [])[1];
  if (!name || !st.status.demo) return;
  document.body.classList.add('no-anim');
  import('./demo.js').then(m => m.run({ ask, openChat, openSettings: sec => openSettings(settingsHooks(), sec), hold: () => { st.hold = true; } }, name))
    .catch(e => console.error(e));
}
