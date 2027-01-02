// 问答结果卡片：处理中 / 一句话答案 / 聊天记录 / 文件 / 选择联系人 / 无结果 / 需要接入 agent / 出错
import { esc, ic, el, toast, fmtSize, fmtElapsed } from './util.js';
import { api, qs, friendly } from './api.js';
import { transcript, mergeMsgs, avatarHtml, extOf } from './bubbles.js';

const FILTERS = [['all', '全部'], ['text', '文字'], ['image', '图片'], ['file', '文件'], ['video', '视频'], ['voice', '语音'], ['link', '链接']];
const SOURCE_ERRORS = new Set(['not_configured', 'data_dir', 'key_file', 'bad_key', 'missing_db', 'no_shard', 'index_failed', 'copy_corrupt', 'io']);
const BY_NAME = { builtin: '内置问答', openclaw: 'agent', hermes: 'agent', poll: 'agent' };
const isAgent = by => by === 'openclaw' || by === 'hermes' || by === 'poll';

const STEPS = {
  builtin: [
    ['理解问题', '识别联系人、时间范围和意图'],
    ['检索聊天记录', '在数据库里查找匹配的消息'],
    ['整理结果', '按时间排序、归纳答案'],
  ],
  openclaw: [
    ['把问题交给 agent', 'agent 会先理解你想查什么'],
    ['agent 调用工具查记录', '通过本机接口检索聊天记录，通常需要一两分钟'],
    ['取回聊天原文', '结论里引用的消息由服务在这台电脑上查出'],
    ['整理结果', '按时间排序、呈现答案'],
  ],
  poll: [
    ['等待 agent 领取问题', 'agent 通过轮询接口领走这个问题'],
    ['agent 调用工具查记录', '通过本机接口检索聊天记录'],
    ['取回聊天原文', '结论里引用的消息由服务在这台电脑上查出'],
    ['整理结果', '按时间排序、呈现答案'],
  ],
};

STEPS.hermes = STEPS.openclaw;  // Hermes 和 OpenClaw 一样是本机的 agent：流程相同

// 处理中的卡片：后端不报进度，所以前面的步骤依次点亮，最后一步一直转圈直到结果返回
export function workingCard(by = 'builtin') {
  const steps = STEPS[by] || STEPS.builtin;
  const box = el('div', 'card work', steps.map((s, i) =>
    `<div class="step" data-i="${i}"><span class="s-ic"></span><div><div class="s-t">${esc(s[0])}</div><div class="s-d"></div></div></div>`).join('') +
    '<div class="w-elapsed">已用时 0 秒</div>');
  const nodes = Array.from(box.querySelectorAll('.step'));
  const elapsed = box.querySelector('.w-elapsed');
  const started = Date.now();
  let i = 0, timer = 0, ticker = 0, stopped = false;
  function tick() {
    if (stopped) return;
    if (i > 0) {
      const p = nodes[i - 1];
      p.className = 'step done';
      p.querySelector('.s-ic').innerHTML = ic('check');
      p.querySelector('.s-d').textContent = steps[i - 1][1];
    }
    if (i >= nodes.length) return;
    nodes[i].className = 'step on';
    nodes[i].querySelector('.s-ic').innerHTML = '<span class="spin"></span>';
    i++;
    if (i < nodes.length) timer = setTimeout(tick, isAgent(by) ? 1300 : 620);
  }
  function count() {
    if (stopped) return;
    elapsed.textContent = '已用时 ' + Math.round((Date.now() - started) / 1000) + ' 秒';
    ticker = setTimeout(count, 1000);
  }
  tick();
  count();
  return { el: box, stop() { stopped = true; clearTimeout(timer); clearTimeout(ticker); } };
}

const byTag = by => `<span class="by-tag${isAgent(by) ? ' agent' : ''}">${esc(BY_NAME[by] || by)}</span>`;

// 答案正文：先转义，再做最轻量的排版（**加粗**、`代码`）；短句里把日期和数字标绿
function rich(text) {
  const raw = String(text == null ? '' : text);
  let s = esc(raw);
  if (raw.length < 160 && raw.indexOf('\n') < 0 && !/[&<>"']/.test(raw)) {
    s = s.replace(/(\d{4}[-年]\d{1,2}[-月]\d{1,2}日?(?:\s?\d{1,2}:\d{2})?|\d[\d,\.]*)/g, '<mark>$1</mark>');
  }
  return s.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>').replace(/`([^`\n]+)`/g, '<code>$1</code>');
}

const pager = dir => `<div class="pager" data-dir="${dir}"><button class="btn" data-act="${dir}"></button></div>`;
const MORE = { older: '加载更早的消息', newer: '加载后续的消息' };
const NO_MORE = { older: '前面没有更早的消息了', newer: '后面没有更多的消息了' };

/* ------------------------------------------------------------ 各类卡片 */
function buildAnswer(card) {
  const st = card._st, res = st.res;
  const th = res.thread || {};
  st.msgs = (res.first || []).slice();
  st.around = th.around_ts;
  const facts = (res.facts || []).filter(f => Array.isArray(f) && f.length === 2);
  const main = String(res.main || '');
  const long = main.length > 60 || main.indexOf('\n') >= 0;
  card.innerHTML = `
    <div class="card-hd">${ic('check', 'ok-ic')}<div class="ch-t">查询结果</div>${byTag(st.by)}<span class="meta">耗时 ${esc(fmtElapsed(res.elapsed))}</span></div>
    <div class="ans">
      <div class="ans-main${long ? ' long' : ''}">${rich(main) || '（没有给出结论）'}</div>
      ${res.sub ? `<div class="ans-sub">${rich(res.sub)}</div>` : ''}
      ${facts.length ? `<div class="facts">${facts.map(f => res.clickable
        ? `<button class="fact" data-ask="${esc(f[1])}"><b>${esc(f[0])}</b><span>${esc(f[1])}</span></button>`
        : `<div class="fact"><b>${esc(f[0])}</b><span>${esc(f[1])}</span></div>`).join('')}</div>` : ''}
    </div>
    ${th.username ? `<div class="twrap"><div class="sec-hd">${isAgent(st.by) ? '相关消息' : '聊天记录'}</div>${pager('older')}<div class="tl-host"></div>${pager('newer')}</div>` : ''}
    ${th.username ? `<div class="card-ft"><button class="btn" data-act="open">${ic('chat')}在聊天记录中打开</button><span class="sp"></span><span class="hide-s cnt-line"></span></div>` : ''}`;
  repaint(card);
}

function buildMessages(card) {
  const st = card._st, res = st.res, c = res.contact || {};
  const th = res.thread || {};
  st.msgs = (res.messages || []).slice();
  // 带时间范围的结果，服务端的“还有更多”只在范围之内算数；这里保留游标，是否到头由真正翻页时决定
  const ranged = th.from_ts != null || th.until_ts != null;
  st.older = res.older && res.older.cursor ? { cursor: res.older.cursor, has_more: ranged ? true : !!res.older.has_more } : { has_more: false };
  st.newer = res.newer && res.newer.cursor ? { cursor: res.newer.cursor, has_more: ranged ? true : !!res.newer.has_more } : { has_more: false };
  const counts = {};
  st.msgs.forEach(m => { counts[m.type] = (counts[m.type] || 0) + 1; });
  const chipItems = FILTERS.filter(f => f[0] === 'all' || counts[f[0]]);
  const chips = chipItems.map(f =>
    `<button class="chip fchip${f[0] === 'all' ? ' on' : ''}" data-type="${f[0]}">${f[1]}<span class="cnt">${f[0] === 'all' ? st.msgs.length : counts[f[0]]}</span></button>`).join('');
  card.innerHTML = `
    <div class="card-hd">${avatarHtml(c.username, c.name, 'sm')}<div class="ch-t">${esc(c.name)}${c.is_group ? '<span class="c-badge">群聊</span>' : ''}<span class="ch-sub">${esc(res.range || '')}</span></div>${byTag(st.by)}</div>
    ${res.summary ? `<div class="sum">${ic('info')}<span><b>小结</b>${esc(res.summary)}</span></div>` : ''}
    ${chipItems.length > 2 ? `<div class="filters">${chips}</div>` : ''}
    <div class="twrap">${pager('older')}<div class="tl-host"></div>${pager('newer')}</div>
    <div class="card-ft"><button class="btn" data-act="open">${ic('chat')}在聊天记录中打开</button><span class="sp"></span><span class="hide-s cnt-line"></span></div>`;
  repaint(card);
}

function fileMeta(f) {
  const parts = [];
  if (f.file && f.file.size) parts.push(fmtSize(f.file.size));
  if (f.time) parts.push(f.time.slice(0, 16));
  parts.push(f.me ? '我发送的' : '来自 ' + (f.sender || '对方'));
  return parts.join(' · ');
}

function buildFiles(card) {
  const st = card._st, res = st.res, c = res.contact || {};
  const files = res.files || [];
  st.msgs = [];
  st.around = files.reduce((m, f) => Math.max(m, Number(f.ts) || 0), 0);
  st.username = (res.thread && res.thread.username) || c.username || '';
  const rows = files.map(f => {
    const name = (f.file && f.file.name) || f.title || '文件';
    const [cls, icon] = extOf(name);
    return `<button class="frow" data-act="locate" data-ts="${Number(f.ts) || 0}"><span class="f-ic x-${cls}">${ic(icon)}</span>` +
      `<span class="f-main"><span class="f-name" title="${esc(name)}">${esc(name)}</span><span class="f-meta">${esc(fileMeta(f))}</span></span>${ic('right')}</button>`;
  }).join('');
  card.innerHTML = `
    <div class="card-hd">${ic('doc')}<div class="ch-t">${esc(res.title || '文件')}<span class="ch-sub">${[res.scope].filter(Boolean).map(esc).join(' · ')}${res.scope ? ' · ' : ''}${files.length} 个</span></div>${byTag(st.by)}</div>
    ${files.length ? `<div class="fl">${rows}</div>` : '<div class="empty-line">这个范围内没有找到文件。</div>'}
    <div class="twrap" hidden><div class="sec-hd">聊天记录</div>${pager('older')}<div class="tl-host"></div>${pager('newer')}</div>
    <div class="card-ft">${files.length && st.username ? `<button class="btn pri" data-act="newer">${ic('down')}${MORE.newer}</button>` : ''}<span class="sp"></span>${st.username ? `<button class="btn" data-act="open">${ic('chat')}打开聊天记录</button>` : ''}</div>`;
}

function buildChoice(card) {
  const st = card._st, res = st.res;
  const child = st.hooks.childOf && st.hooks.childOf(st.qid);
  if (child) {
    const picked = (res.options || []).find(o => o.id === (child.context || {}).username);
    card.innerHTML = `<div class="picked-card">${ic('check')}已选择：${esc(picked ? picked.label : '')}</div>`;
    return;
  }
  card.innerHTML = `
    <div class="card-hd">${ic('user')}<div class="ch-t">需要你选一下</div></div>
    <div class="choice"><div class="c-q">${esc(res.title || '你问的是哪一位？')}</div>
      <div class="c-opts">${(res.options || []).map(o => `<button class="c-opt" data-choice="${esc(o.id)}">${avatarHtml(o.id, o.label, 'sm')}<span>${esc(o.label)}${o.sub ? `<small> · ${esc(o.sub)}</small>` : ''}</span>${ic('right')}</button>`).join('')}</div>
    </div>`;
}

function actsHtml(res) {
  let acts = (Array.isArray(res.acts) ? res.acts : []).map(a => Array.isArray(a) ? { label: a[0], text: a[1] } : a);
  if (!acts.length) {
    const n = (res.contact && res.contact.name) || '';
    if (n) acts = [{ label: '看看 TA 发过的文件', text: n + '发过的文件' }, { label: '最近一个月的聊天记录', text: '最近一个月和' + n + '的聊天记录' }];
  }
  // 服务端给了 null 也不让整张卡片报错（L-18）
  return acts.filter(a => a && typeof a === 'object').map(a => a.text === '__connect__'
    ? `<button class="chip" data-act="connect">${ic('bot')}${esc(a.label)}</button>`
    : `<button class="chip" data-ask="${esc(a.text)}">${esc(a.label)}</button>`).join('');
}

function buildEmpty(card) {
  const st = card._st, res = st.res, c = res.contact || {}, th = res.thread || {};
  let title = res.title || '没有找到', detail = res.detail || '';
  if (st.fromMessages) {
    title = '没有找到匹配的消息';
    detail = th.q
      ? `${res.range ? '「' + res.range + '」内' : '全部记录里'}，没有找到和「${c.name || ''}」提到“${th.q}”的消息。`
      : `${res.range ? '「' + res.range + '」' : '这段时间'}没有消息。`;
  }
  card.innerHTML = `
    <div class="card-hd">${ic('search')}<div class="ch-t">没有匹配的结果</div></div>
    <div class="note warn"><span class="n-ic">${ic('search')}</span><div><div class="n-t">${esc(title)}</div>
      <div class="n-d">${esc(detail || '换个说法，或者把时间范围放宽试试。')}</div>
      <div class="acts">${actsHtml(res)}</div></div></div>`;
}

function buildNeedAgent(card) {
  const st = card._st, res = st.res;
  const on = st.hooks.agentOn && st.hooks.agentOn();
  card.innerHTML = `
    <div class="card-hd">${ic('bot')}<div class="ch-t">需要 AI agent 帮忙</div></div>
    <div class="note bot"><span class="n-ic">${ic('bot')}</span><div><div class="n-t">${esc(res.title)}</div>
      <div class="n-d">${esc(res.detail || '')}</div>
      <div class="acts">${on
        ? `<button class="btn pri" data-act="retry">${ic('refresh')}用 agent 重新回答</button>`
        : `<button class="btn pri" data-act="connect">${ic('bot')}去接入 agent</button><button class="chip" data-ask="帮助">我能直接回答的问法</button>`}</div></div></div>`;
}

function buildError(card) {
  const st = card._st, res = st.res;
  card.innerHTML = `
    <div class="card-hd">${ic('warn')}<div class="ch-t">查询没成功</div></div>
    <div class="note err"><span class="n-ic">${ic('warn')}</span><div><div class="n-t">${esc(res.title || '出了点问题')}</div>
      <div class="n-d">${esc(res.detail || '')}</div>
      <div class="acts"><button class="btn pri" data-act="retry">重试</button>${SOURCE_ERRORS.has(res.code) ? `<button class="btn" data-act="settings">${ic('gear')}去设置</button>` : ''}</div></div></div>`;
}

const BUILDERS = { answer: buildAnswer, messages: buildMessages, files: buildFiles, choice: buildChoice, empty: buildEmpty, need_agent: buildNeedAgent, error: buildError };

// 生成一张结果卡片。rec 是 /api/queries/:id 的完整记录；hooks 由 app.js 提供：
// ask(text) / retry(text) / openChat(username, {around_ts}) / openSettings(section) / chose(state, nextRecord, label)
// agentOn() / childOf(qid) / me()
export function resultCard(rec, hooks) {
  const res = (rec && rec.result) || { type: 'error', title: '结果没有保存下来', detail: '请重新问一次。' };
  const card = el('div', 'card');
  card.id = 'card-' + rec.id;
  let type = Object.prototype.hasOwnProperty.call(BUILDERS, res.type) ? res.type : 'answer';
  const fromMessages = type === 'messages';
  if (type === 'messages' && !(res.messages || []).length) type = 'empty';
  card.dataset.type = type;
  card._st = {
    qid: rec.id, text: rec.text || '', res, by: rec.by || res.by || 'builtin', filter: 'all', msgs: [],
    older: null, newer: null, busy: '', around: null, username: '', fromMessages,
    hooks: hooks || {},
  };
  BUILDERS[type](card);
  card.addEventListener('click', onCardClick);
  return card;
}

/* ------------------------------------------------------------ 翻页与重绘 */
function mayMore(st, dir) {
  if (st.busy === dir) return 'busy';
  const c = st[dir];
  return !c || c.has_more;
}

function paintPager(card) {
  const st = card._st;
  Array.from(card.querySelectorAll('[data-act="older"], [data-act="newer"]')).forEach(b => {
    const dir = b.dataset.act, m = mayMore(st, dir);
    const p = b.closest('.pager');
    if (p) p.hidden = m === false;
    b.disabled = m !== true;
    const label = m === 'busy' ? '加载中…' : MORE[dir];
    b.innerHTML = m === 'busy' ? '<span class="spin sm"></span>' + label : ic(dir === 'older' ? 'up' : 'down') + label;
  });
}

function repaint(card, dir) {
  const st = card._st, host = card.querySelector('.tl-host');
  if (!host) return;
  const wrap = host.parentNode;
  const scroller = card.closest('.thread') || card.closest('.chat-body');
  const msgs = st.filter === 'all' ? st.msgs : st.msgs.filter(m => m.type === st.filter);
  const h0 = host.offsetHeight, s0 = scroller ? scroller.scrollTop : 0;
  host.innerHTML = transcript(msgs, optsOf(st));
  wrap.hidden = !msgs.length;
  if (dir === 'older' && scroller) scroller.scrollTop = s0 + (host.offsetHeight - h0);
  const line = card.querySelector('.cnt-line');
  if (line) {
    line.textContent = st.filter === 'all'
      ? ('已显示 ' + st.msgs.length + ' 条')
      : ('当前筛选 ' + msgs.length + ' / 共 ' + st.msgs.length + ' 条');
  }
  const fbar = card.querySelector('.filters');
  if (fbar) {
    const counts = {};
    st.msgs.forEach(m => { counts[m.type] = (counts[m.type] || 0) + 1; });
    const chipItems = FILTERS.filter(f => f[0] === 'all' || counts[f[0]]);
    fbar.innerHTML = chipItems.map(f =>
      `<button class="chip fchip${st.filter === f[0] ? ' on' : ''}" data-type="${f[0]}">${f[1]}<span class="cnt">${f[0] === 'all' ? st.msgs.length : counts[f[0]]}</span></button>`).join('');
  }
  paintPager(card);
}

function optsOf(st) {
  const c = st.res.contact || {};
  const th = st.res.thread || {};
  return { contact: c, group: !!c.is_group, me: st.hooks.me ? st.hooks.me() : '', q: th.q || '' };
}

// 还没有游标时（一句话答案、文件列表）：按起点位置取一页，顺便拿到两个方向的游标
async function fetchAround(st) {
  const th = st.res.thread || {};
  const username = th.username || st.username;
  const data = await api.get('/api/messages' + qs({
    username, around_ts: st.around != null ? st.around : th.around_ts, limit: 50,
  }));
  st.older = data.older || { has_more: false };
  st.newer = data.newer || { has_more: false };
  return mergeMsgs(st.msgs, data.messages || []);
}

// 加载更早 / 后续的消息：直接按游标翻页，不带原问题的时间范围，所以“查某一天的记录”也能接着往前、往后看。
// 每次点击只加载一页；没有新增就说明到头了。
async function loadMore(card, dir) {
  const st = card._st, th = st.res.thread || {};
  const username = th.username || st.username;
  if (!username || st.busy) return;
  st.busy = dir;
  paintPager(card);
  try {
    let added = 0;
    if (!st.older || !st.newer) {
      added += await fetchAround(st);
      if (dir === 'newer' && added) {
        showTranscript(card);
        repaint(card, dir);
        return;
      }
    }
    const cur = st[dir];
    if (cur && cur.has_more && cur.cursor) {
      const data = await api.get('/api/messages' + qs({
        username, cursor: cur.cursor, direction: dir, limit: 50, types: th.types, q: th.q,
      }));
      // 只更新翻的那一侧：另一侧的游标以它那边最早/最新的一条为准，没有变
      st[dir] = data[dir] || { has_more: false };
      added += mergeMsgs(st.msgs, data.messages || []);
      if (!(data.messages || []).length) st[dir] = { cursor: cur.cursor, has_more: false };
    }
    if (added > 0) {
      showTranscript(card);
      repaint(card, dir);
    } else {
      if (cur) st[dir] = { cursor: cur.cursor, has_more: false };
      paintPager(card);
      toast(NO_MORE[dir]);
    }
  } catch (e) {
    toast(friendly(e));
  } finally {
    st.busy = '';
    paintPager(card);
  }
}

function showTranscript(card) {
  const wrap = card.querySelector('.twrap');
  if (!wrap) return;
  wrap.hidden = false;
  // 记录区展开后，卡片底部那个“加载后续的消息”就多余了，由记录区自己的翻页按钮接手
  const foot = card.querySelector('.card-ft [data-act="newer"]');
  if (foot) foot.hidden = true;
  const first = card._st.res.first || [];
  const head = wrap.querySelector('.sec-hd');
  if (head && first.length && card._st.msgs.length > first.length) head.textContent = '聊天记录';
}

/* ------------------------------------------------------------ 点击 */
async function onCardClick(e) {
  const card = e.currentTarget, st = card._st, h = st.hooks;
  const t = e.target.closest('[data-act],[data-choice],[data-ask],[data-type]');
  if (!t || st.picking) return;
  if (t.dataset.type !== undefined) {
    st.filter = t.dataset.type;
    card.querySelectorAll('.fchip').forEach(b => b.classList.toggle('on', b.dataset.type === st.filter));
    repaint(card);
    return;
  }
  if (t.dataset.ask !== undefined) return h.ask && h.ask(t.dataset.ask);
  const act = t.dataset.act;
  if (act === 'older' || act === 'newer') return loadMore(card, act);
  if (act === 'retry') return h.retry && h.retry(st.text);
  if (act === 'connect') return h.openSettings && h.openSettings('agent');
  if (act === 'settings') return h.openSettings && h.openSettings('data');
  const username = (st.res.thread && st.res.thread.username) || st.username;
  if (act === 'open' && username) return h.openChat && h.openChat(username, st.around != null ? { around_ts: st.around } : {});
  if (act === 'locate' && username) return h.openChat && h.openChat(username, { around_ts: Number(t.dataset.ts) });
  if (t.dataset.choice !== undefined && h.chose) {
    const id = t.dataset.choice;
    st.picking = true;
    card.querySelectorAll('.c-opt').forEach(b => { b.disabled = true; });
    t.classList.add('on');
    try {
      const next = await api.post(`/api/queries/${st.qid}/choose`, { id });
      h.chose(st, next, ((st.res.options || []).find(o => o.id === id) || {}).label || id);
    } catch (err) {
      toast(err.message);
      st.picking = false;
      card.querySelectorAll('.c-opt').forEach(b => { b.disabled = false; });
      t.classList.remove('on');
    }
  }
}
