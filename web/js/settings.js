// 设置面板：数据来源、访问方式、访问密码、AI agent 接入、关于
import { $, esc, ic, toast, fmtSize, copyText } from './util.js';
import { api } from './api.js';
import { listenRadios, bindRadios, readListen, lockoutNote, accessUrl, restartCard } from './gate.js';

const THINK = { off: '关', minimal: '最低', low: '低', medium: '中', high: '高' };
let hooks = {};
let d = null;          // 当前读到的设置
let shownToken = false;

export const isSettingsOpen = () => !$('#sheet').hidden;

export function openSettings(h, section) {
  hooks = h || {};
  const sheet = $('#sheet');
  sheet.hidden = false;
  document.body.classList.add('sheet-open');
  sheet.innerHTML = `<div class="sheet-bg" data-close></div>
    <div class="sheet-in"><div class="sheet-hd">${ic('gear')}<h2>设置</h2><span class="sp"></span><button class="icon-btn" data-close aria-label="关闭">${ic('x')}</button></div>
    <div class="sheet-body" id="sheet-body"><div class="card lazy"><span class="spin sm"></span>正在读取设置…</div></div></div>`;
  sheet.onclick = e => { if (e.target.closest('[data-close]')) closeSettings(); };
  load(section);
}

export function closeSettings() {
  const sheet = $('#sheet');
  sheet.hidden = true;
  sheet.innerHTML = '';
  sheet.onclick = null;
  document.body.classList.remove('sheet-open');
}

async function load(section) {
  const body = $('#sheet-body');
  try {
    const [settings, agent, engine] = await Promise.all([api.get('/api/settings'), api.get('/api/settings/agent'), api.get('/api/engine/status')]);
    d = { s: settings.settings, token: settings.agent_token || '', agent, engine, demo: !!engine.demo, supervised: !!engine.supervised, ts: null, found: null };
  } catch (e) {
    if (e.status !== 401 && isSettingsOpen()) body.innerHTML = `<div class="note-box err">${esc(e.message)}</div>`;
    return;
  }
  if (!isSettingsOpen()) return;
  body.innerHTML = dataSection() + accessSection() + (d.demo ? '' : passwordSection()) + agentSection() + aboutSection();
  bindData();
  bindAccess();
  if (!d.demo) bindPassword();
  bindAgent();
  if (section) {
    const n = body.querySelector('#sec-' + section);
    if (n) { n.scrollIntoView({ block: 'start' }); n.classList.add('flash'); }
  }
  // 检测 Tailscale 要起子进程，放在最后做
  api.post('/api/settings/detect', {}).then(r => {
    d.ts = (r && r.tailscale) || null;
    d.found = r;
    if (!isSettingsOpen() || !$('#a-radios')) return;
    const ts = $('#a-ts');
    if (ts) ts.textContent = d.ts && d.ts.ip ? (d.ts.ip + (d.ts.host ? '  ·  ' + d.ts.host : '')) : '没有检测到';
    showCands('#s-cands', r.data_dirs, 'dir');
    showCands('#s-cands-k', r.key_files, 'key');
    if (!d.hostTouched) {
      $('#a-radios').innerHTML = listenRadios(d.s.listen_host, d.ts, port());
      bindRadios($('#a-radios'), () => { d.hostTouched = true; accessNote(); });
      accessNote();
    }
  }).catch(() => { if (isSettingsOpen() && $('#a-ts')) $('#a-ts').textContent = '没有检测到'; });
}

/* ------------------------------------------------------------ 数据来源 */
function engineLine() {
  const engine = d.engine || {}, e = engine.engine || {}, idx = e.index || {};
  if (engine.error) return `<span class="bad">${ic('warn')} ${esc(engine.error)}</span>`;
  if (idx.building) return `<span class="spin sm"></span> 正在建立消息索引 ${esc(idx.done || 0)} / ${esc(idx.total || '?')}`;
  const parts = [];
  if (e.shards) parts.push(e.shards + ' 个消息分片');
  if (e.cache_files) parts.push('解密副本 ' + e.cache_files + ' 个文件' + (e.cache_bytes ? '（' + fmtSize(e.cache_bytes) + '）' : ''));
  const m = d.s.cache_idle_minutes;
  parts.push(m ? '闲置 ' + m + ' 分钟后自动清除' : '解密副本不会自动清除');
  return esc(parts.join(' · '));
}

function dataSection() {
  if (d.demo) {
    return `<div class="sec" id="sec-data"><h3>${ic('db')}数据来源</h3><div class="sec-b"><p class="sec-p" style="margin:0">演示模式用的是虚构数据，不需要数据目录和密钥。正式使用时，在第一次打开页面的设置向导里填写微信数据目录和密钥文件的位置。</p></div></div>`;
  }
  const s = d.s;
  return `<div class="sec" id="sec-data"><h3>${ic('db')}数据来源</h3>
    <div class="sec-b">
      <div class="field"><label>微信数据目录<small>里面要有 db_storage 文件夹</small></label>
        <div class="in-row"><input class="in mono" id="s-dir" spellcheck="false" autocomplete="off"><button class="btn" id="s-find">${ic('search')}自动检测</button></div>
        <div class="cands" id="s-cands"></div></div>
      <div class="field"><label>密钥文件</label><input class="in mono" id="s-key" spellcheck="false" autocomplete="off">
        <small class="hint">密钥只在这台电脑上读取，不会显示在页面上，也不会离开这台电脑。</small>
        <div class="cands" id="s-cands-k"></div></div>
      <details class="adv"><summary>高级选项</summary>
        <div class="row2">
          <div class="field"><label>我的微信 ID<small>通常不用填</small></label><input class="in mono" id="s-me" spellcheck="false" autocomplete="off"><small class="hint">群聊里区分谁发的消息时用到。留空则按账号目录名推断。</small></div>
          <div class="field"><label>解密副本保留<small>分钟</small></label><input class="in" id="s-cache" type="number" min="0" max="1440"><small class="hint">填 0 表示不自动清除。</small></div>
        </div>
      </details>
      <div id="s-msg"></div>
    </div>
    <div class="sec-ft"><span class="stat-line" id="s-eng">${engineLine()}</span><span class="sp"></span><button class="btn" id="s-reload">${ic('refresh')}重新加载</button><button class="btn pri" id="s-save">保存</button></div>
  </div>`;
}

function showCands(id, list, kind) {
  const n = $(id);
  if (!n) return;
  n.innerHTML = (list || []).map(p => `<button type="button" class="cand" data-p="${esc(p)}">${ic(kind === 'key' ? 'key' : 'folder')}<span class="cand-tag">${kind === 'key' ? '密钥' : '数据'}</span>${esc(p)}</button>`).join('');
}

async function refreshEngine() {
  try { d.engine = await api.get('/api/engine/status'); } catch (e) { return; }
  const n = $('#s-eng');
  if (n) n.innerHTML = engineLine();
  if (hooks.onEngineChanged) hooks.onEngineChanged();
}

function bindData() {
  if (d.demo) return;
  const s = d.s;
  $('#s-dir').value = s.data_dir || '';
  $('#s-key').value = s.key_file || '';
  $('#s-me').value = s.my_username || '';
  $('#s-cache').value = s.cache_idle_minutes != null ? s.cache_idle_minutes : 30;
  const msg = (k, t) => { const n = $('#s-msg'); if (n) n.innerHTML = t ? `<div class="note-box ${k}">${esc(t)}</div>` : ''; };
  // 点一个检测到的候选路径就填进输入框
  $('#sheet-body').addEventListener('click', e => {
    const c = e.target.closest('.cand');
    if (!c) return;
    const isKey = c.parentNode.id === 's-cands-k';
    $(isKey ? '#s-key' : '#s-dir').value = c.dataset.p;
  });
  $('#s-find').addEventListener('click', async () => {
    const b = $('#s-find');
    b.disabled = true;
    msg('', '');
    try {
      const r = await api.post('/api/settings/detect', {});
      d.found = r;
      d.ts = (r && r.tailscale) || d.ts;
      showCands('#s-cands', r.data_dirs, 'dir');
      showCands('#s-cands-k', r.key_files, 'key');
      if (!(r.data_dirs || []).length && !(r.key_files || []).length) msg('warn', '在本机的常见位置没有找到。请手动填写路径。');
    } catch (e) { msg('err', e.message); } finally { b.disabled = false; }
  });
  $('#s-save').addEventListener('click', async () => {
    const body = {
      data_dir: $('#s-dir').value.trim(), key_file: $('#s-key').value.trim(),
      my_username: $('#s-me').value.trim(), cache_idle_minutes: Number($('#s-cache').value) || 0,
    };
    const b = $('#s-save');
    b.disabled = true;
    b.textContent = '正在验证…';
    msg('', '');
    try {
      await api.put('/api/settings', body);
      Object.assign(d.s, body);
      await refreshEngine();
      msg('ok', d.engine && d.engine.error ? '已保存，但数据没能加载，请检查上面的提示。' : '已保存，数据已重新加载。');
      toast('已保存');
      if (hooks.onDataChanged) hooks.onDataChanged();
    } catch (e) { msg('err', e.message); } finally { b.disabled = false; b.textContent = '保存'; }
  });
  $('#s-reload').addEventListener('click', async () => {
    const b = $('#s-reload');
    b.disabled = true;
    try {
      const r = await api.post('/api/engine/reload', {});
      await refreshEngine();
      toast(r.ok ? '已重新加载' : (r.error || '加载失败'));
      if (hooks.onDataChanged) hooks.onDataChanged();
    } catch (e) { msg('err', e.message); } finally { b.disabled = false; }
  });
}

/* ------------------------------------------------------------ 访问方式 */
const port = () => Number(($('#a-port') || {}).value) || (d && d.s.port) || 8797;

function accessSection() {
  const s = d.s;
  return `<div class="sec" id="sec-access"><h3>${ic('globe')}访问方式</h3>
    <div class="sec-b">
      <div class="kv"><b>现在用的地址</b><span class="mono">${esc(location.origin + '/')}</span></div>
      <div class="kv"><b>Tailscale</b><span class="mono" id="a-ts">检测中…</span></div>
      <div class="field" style="margin-top:10px"><label>允许从哪里打开</label><div class="radios" id="a-radios">${listenRadios(s.listen_host, null, s.port)}</div><div id="a-note"></div></div>
      <div class="row2">
        <div class="field"><label>端口</label><input class="in" id="a-port" type="number" min="1024" max="65535" value="${Number(s.port) || 8797}"></div>
        ${Array.isArray(s.allowed_hosts) ? `<div class="field"><label>额外允许的主机名<small>可选</small></label><textarea class="in mono" id="a-hosts" rows="2" spellcheck="false" placeholder="每行一个，例如 nas.local"></textarea></div>` : ''}
      </div>
      ${Array.isArray(s.allowed_hosts) ? '<small class="hint" style="display:block;margin:-6px 0 2px">用别的域名访问时要把它填在这里，否则会被拒绝（防止恶意网页冒充本机地址）。IP 地址、localhost 和 Tailscale 的主机名不用填。</small>' : ''}
      <div id="a-msg"></div>
    </div>
    <div class="sec-ft"><span id="a-hint"></span><span class="sp"></span><button class="btn pri" id="a-save">保存</button></div>
  </div>`;
}

function accessNote() {
  const n1 = $('#a-note'), n2 = $('#a-hint');
  if (!n1 || !n2) return;
  const host = readListen($('#a-radios')), p = port();
  n1.innerHTML = lockoutNote(host);
  n2.textContent = (host !== d.s.listen_host || p !== d.s.port)
    ? (d.supervised ? '保存后服务会自动重启，页面会跳到新地址。' : '地址或端口变了，保存后需要重新启动一次服务才生效（在终端里重新运行启动命令）。')
    : '';
}

function bindAccess() {
  const s = d.s, msg = (k, t) => { const n = $('#a-msg'); if (n) n.innerHTML = t ? `<div class="note-box ${k}">${esc(t)}</div>` : ''; };
  const hosts = $('#a-hosts');
  if (hosts) hosts.value = (s.allowed_hosts || []).join('\n');
  bindRadios($('#a-radios'), () => { d.hostTouched = true; accessNote(); });
  $('#a-port').addEventListener('input', accessNote);
  accessNote();
  $('#a-save').addEventListener('click', async () => {
    const host = readListen($('#a-radios')), p = port();
    if (!Number.isInteger(p) || p < 1024 || p > 65535) return msg('err', '端口需要在 1024 到 65535 之间');
    const body = { listen_host: host, port: p };
    if (hosts) body.allowed_hosts = hosts.value.split(/[\n,，]+/).map(x => x.trim()).filter(Boolean).slice(0, 20);
    const b = $('#a-save');
    b.disabled = true;
    b.textContent = '保存中…';
    msg('', '');
    try {
      const r = await api.put('/api/settings', body);
      if (r.restart_required) {
        const sheet = $('#sheet');
        sheet.onclick = null;
        sheet.innerHTML = '';
        sheet.appendChild(restartCard(accessUrl(host, p), { supervised: d.supervised, title: '访问方式已保存' }));
        return;
      }
      Object.assign(s, body);
      toast('已保存');
      msg('ok', '访问方式已保存。');
      accessNote();
    } catch (e) { msg('err', e.message); } finally { b.disabled = false; b.textContent = '保存'; }
  });
}

/* ------------------------------------------------------------ 访问密码 */
function passwordSection() {
  return `<div class="sec" id="sec-password"><h3>${ic('lock')}访问密码</h3>
    <div class="sec-b"><div class="row2">
      <div class="field"><label>现在的密码</label><input class="in" id="p-old" type="password" autocomplete="current-password"></div>
      <div class="field"><label>新密码<small>至少 8 位</small></label><input class="in" id="p-new" type="password" autocomplete="new-password"></div>
    </div><div id="p-msg"></div></div>
    <div class="sec-ft"><button class="btn" id="p-save">修改密码</button><span>修改后，其他设备上的登录会失效。</span><span class="sp"></span><button class="btn danger" id="p-logout">${ic('logout')}退出登录</button></div>
  </div>`;
}

function bindPassword() {
  const msg = (k, t) => { const n = $('#p-msg'); if (n) n.innerHTML = t ? `<div class="note-box ${k}">${esc(t)}</div>` : ''; };
  $('#p-save').addEventListener('click', async () => {
    const old = $('#p-old').value, nw = $('#p-new').value;
    $('#p-new').classList.toggle('bad', nw.length < 8);
    if (!old) return msg('err', '请输入现在的密码。');
    if (nw.length < 8) return msg('err', '新密码至少 8 位。');
    const b = $('#p-save');
    b.disabled = true;
    try {
      await api.post('/api/settings/password', { old_password: old, new_password: nw });
      $('#p-old').value = '';
      $('#p-new').value = '';
      toast('密码已修改');
      msg('ok', '密码已修改。其他设备上需要重新登录。');
    } catch (e) { msg('err', e.message); } finally { b.disabled = false; }
  });
  $('#p-logout').addEventListener('click', async () => {
    try {
      await api.post('/api/auth/logout', {});
      closeSettings();
      if (hooks.onLogout) hooks.onLogout();
    } catch (e) { toast(e.message); }
  });
}

/* ------------------------------------------------------------ AI agent */
/* 本机的 agent 有两种：OpenClaw（mode=openclaw）和 Hermes（mode=hermes）。下拉框的选项值写成 "方式:名字"，连接时拆开。 */
function agentGroups() {
  const a = d.agent || {}, oc = a.openclaw || {}, hm = a.hermes || {}, groups = [];
  if (oc.ok && (oc.agents || []).length) groups.push(['openclaw', 'OpenClaw', oc.agents]);
  if (hm.ok && (hm.agents || []).length) groups.push(['hermes', 'Hermes', hm.agents]);
  return groups;
}
function agentChoice() {
  const a = d.agent || {}, groups = agentGroups(), flat = [];
  for (const g of groups) for (const x of g[2]) flat.push(g[0] + ':' + x);
  const saved = a.agent_id ? (a.mode + ':' + a.agent_id) : '';
  if (saved && flat.includes(saved)) return saved;
  for (const g of groups) {  // 没存过，或存的那个已经不在了：用检测结果里的默认项
    const det = g[0] === 'hermes' ? (a.hermes || {}) : (a.openclaw || {});
    if (det.agent_id && g[2].includes(det.agent_id)) return g[0] + ':' + det.agent_id;
  }
  return flat[0] || '';
}
function agentStateHtml() {
  const a = d.agent || {}, oc = a.openclaw || {}, hm = a.hermes || {}, mode = a.mode || 'off';
  let title, desc;
  if (mode === 'openclaw') { title = '已接入 · ' + (a.agent_id || ''); desc = 'OpenClaw · 思考强度 ' + (THINK[a.thinking] || a.thinking || '低') + ' · 最长等待 ' + (a.timeout || 600) + ' 秒'; }
  else if (mode === 'hermes') { title = '已接入 · Hermes / ' + (a.agent_id || ''); desc = 'Hermes · 推理强度 ' + (THINK[a.thinking] || a.thinking || '低') + ' · 最长等待 ' + (a.timeout || 600) + ' 秒'; }
  else if (mode === 'poll') { title = '已接入 · 通用轮询协议'; desc = 'agent 通过轮询接口领取问题、提交结论。'; }
  else {
    const parts = agentGroups().map(g => g[1] + '：' + g[2].join('、'));
    title = '还没接入';
    desc = parts.length ? '检测到 ' + parts.join('；') : '没有检测到可用的 OpenClaw 或 Hermes，可以改用通用轮询协议。';
  }
  return `<div class="agent-big${mode !== 'off' ? ' on' : ''}"><span class="a-ic">${ic('bot')}</span><div><div class="a-t">${esc(title)}</div><div class="a-d">${esc(desc)}</div></div></div>`;
}

function agentFootHtml() {
  const a = d.agent || {}, mode = a.mode || 'off';
  const hasAgents = agentGroups().length > 0;
  return (hasAgents ? `<button class="btn big${mode === 'openclaw' || mode === 'hermes' ? '' : ' pri'}" id="ag-connect">${ic('bot')}${mode === 'openclaw' || mode === 'hermes' ? '重新连接' : '让 agent 接入'}</button>` : '') +
    (mode !== 'poll' ? `<button class="btn big" id="ag-poll">${ic('link')}用通用协议接入</button>` : '') +
    (mode !== 'off' ? `<button class="btn big danger" id="ag-off">${ic('x')}断开</button>` : '');
}

function pollInfo() {
  const a = d.agent || {}, url = (a.poll && a.poll.url) || '';
  const token = d.token || (a.poll && a.poll.token) || '';
  return `<div class="field" style="margin-top:12px"><label>轮询地址</label><div class="in-row"><input class="in mono" readonly value="${esc(url)}"><button class="btn" data-copy="${esc(url)}">${ic('copy')}复制</button></div></div>
    <div class="field"><label>令牌<small>agent 调用接口时要用</small></label><div class="in-row"><input class="in mono" id="ag-token" readonly type="${shownToken ? 'text' : 'password'}" value="${esc(token)}"><button class="btn" id="ag-show">${shownToken ? '隐藏' : '显示'}</button><button class="btn" data-copy="${esc(token)}">${ic('copy')}复制</button><button class="btn" id="ag-rotate" title="重新生成令牌">${ic('refresh')}换一个</button></div><small class="hint">令牌相当于只读权限，不要发到群里或贴到别处。</small></div>
    <div class="field"><label>协议说明<small>交给你的 agent</small></label><div class="code tall" id="ag-proto">${esc(a.protocol || '')}</div><div class="acts" style="margin-top:8px"><button class="btn" id="ag-copy-proto">${ic('copy')}复制全文</button></div></div>`;
}

function agentSection() {
  const a = d.agent || {}, mode = a.mode || 'off';
  const groups = agentGroups(), chosen = agentChoice();
  const options = groups.map(g => `<optgroup label="${esc(g[1])}">${g[2].map(x => `<option value="${g[0]}:${esc(x)}"${g[0] + ':' + x === chosen ? ' selected' : ''}>${esc(x)}</option>`).join('')}</optgroup>`).join('');
  const form = groups.length ? `
    <div class="ag-form">
      <div class="field"><label>用哪个 agent</label><select class="in" id="ag-id">${options}</select></div>
      <div class="field"><label>思考强度</label><select class="in" id="ag-think">${Object.keys(THINK).map(x => `<option value="${x}"${x === (a.thinking || 'low') ? ' selected' : ''}>${THINK[x]}</option>`).join('')}</select></div>
      <div class="field"><label>最长等待<small>秒</small></label><input class="in" id="ag-timeout" type="number" min="30" max="3600" step="30" value="${Number(a.timeout) || 600}"></div>
    </div>
    <small class="hint">只开放这里的查询工具，不开执行命令和发消息的权限：OpenClaw 建议为它单独准备一个 agent；Hermes 建议单独建一个 profile，这样提问产生的会话也不会混进日常用的那个里。</small>` : '';
  const remote = typeof a.remote === 'boolean' ? `
    <label class="radio${a.remote ? ' on' : ''}" style="margin-top:12px"><input type="checkbox" id="ag-remote"${a.remote ? ' checked' : ''}><span style="min-width:0"><b>允许其他设备上的 agent 调用</b><small>本机的 OpenClaw / Hermes 不需要打开。打开后，持有令牌的设备都能读取聊天记录。</small></span></label>` : '';
  return `<div class="sec" id="sec-agent"><h3>${ic('bot')}AI agent</h3>
    <div class="sec-b">
      ${agentStateHtml()}
      <p class="sec-p" style="margin-top:12px">不接 agent 时，只能回答几种固定问法（最早聊天、某天的记录、关键词、文件）。接入后可以自由提问，比如总结、归纳、跨联系人查找。</p>
      <div class="note-box warn">${ic('info')} 接入后，agent 读到的聊天内容会交给你的模型服务商（取决于你的 agent 配置）。不想让聊天内容离开这台电脑，就不要接入。</div>
      ${form}${remote}
      <div id="ag-msg"></div>
      <div id="ag-pollinfo"${mode === 'poll' ? '' : ' hidden'}>${pollInfo()}</div>
    </div>
    <div class="sec-ft">${agentFootHtml()}</div>
  </div>`;
}

async function refreshAgent() {
  try { d.agent = await api.get('/api/settings/agent'); } catch (e) { return; }
  const sec = $('#sec-agent');
  if (!sec || !isSettingsOpen()) return;
  const box = sec.querySelector('.agent-big'), ft = sec.querySelector('.sec-ft'), info = $('#ag-pollinfo');
  if (box) box.outerHTML = agentStateHtml();
  if (ft) ft.innerHTML = agentFootHtml();
  if (info) info.outerHTML = `<div id="ag-pollinfo"${d.agent.mode === 'poll' ? '' : ' hidden'}>${pollInfo()}</div>`;
}
async function onAgentClick(t, msg) {
  if (t.id === 'ag-show') {
    shownToken = !shownToken;
    const tok = $('#ag-token');
    tok.type = shownToken ? 'text' : 'password';
    t.textContent = shownToken ? '隐藏' : '显示';
    return;
  }
  if (t.id === 'ag-rotate') {
    t.disabled = true;
    try {
      const r = await api.post('/api/settings/agent/rotate', {});
      d.token = r.token;
      if (d.agent.poll) d.agent.poll.token = r.token;
      const info = $('#ag-pollinfo');
      if (info) info.innerHTML = pollInfo();
      toast('令牌已重新生成，旧令牌立即失效');
    } catch (e) { msg('err', e.message); } finally { t.disabled = false; }
    return;
  }
  if (t.id === 'ag-connect') {
    t.disabled = true;
    t.innerHTML = '<span class="spin sm"></span>正在连接…';
    msg('', '');
    try {
      const v = $('#ag-id').value, i = v.indexOf(':'), kind = v.slice(0, i), who = v.slice(i + 1);  // "方式:名字"
      const r = await api.post('/api/settings/agent/connect', {
        mode: kind, agent_id: who, thinking: $('#ag-think').value,
        timeout: Math.max(30, Math.min(3600, Number($('#ag-timeout').value) || 600)),
      });
      if (r.ok) {
        msg('ok', '已接入 ' + (kind === 'hermes' ? 'Hermes / ' : '') + r.agent_id + (r.reply ? '，它回应：“' + r.reply + '”' : '') + '。现在可以回到问答页自由提问了。');
        toast('agent 已接入');
      } else {
        msg('err', '接入设置已保存，但没能确认 agent 可用：' + (r.error || '没有收到回应') + (r.hint ? '。' + r.hint : ''));
      }
      if (hooks.onAgentChange) hooks.onAgentChange(kind);
      await refreshAgent();
    } catch (e) { msg('err', e.message); } finally { t.disabled = false; t.innerHTML = ic('bot') + '让 agent 接入'; }
    return;
  }
  if (t.id === 'ag-poll') {
    t.disabled = true;
    try {
      await api.post('/api/settings/agent/connect', { mode: 'poll' });
      msg('ok', '已切换为通用轮询协议。把下面的协议说明交给你的 agent，让它按说明轮询即可。');
      if (hooks.onAgentChange) hooks.onAgentChange('poll');
      await refreshAgent();
      const info = $('#ag-pollinfo');
      if (info) info.hidden = false;
    } catch (e) { msg('err', e.message); } finally { t.disabled = false; }
    return;
  }
  if (t.id === 'ag-off') {
    t.disabled = true;
    try {
      await api.post('/api/settings/agent/disconnect', {});
      msg('', '');
      toast('已断开 agent');
      if (hooks.onAgentChange) hooks.onAgentChange('off');
      await refreshAgent();
    } catch (e) { msg('err', e.message); } finally { t.disabled = false; }
  }
}

function bindAgent() {
  const msg = (k, text) => { const n = $('#ag-msg'); if (n) n.innerHTML = text ? `<div class="note-box ${k}">${esc(text)}</div>` : ''; };
  // 面板里的按钮会被重新渲染，所以用统一的委托处理
  $('#sheet-body').addEventListener('click', async e => {
    const cp = e.target.closest('[data-copy]');
    if (cp) return copyText(cp.dataset.copy);
    if (e.target.closest('#ag-copy-proto')) { const n = $('#ag-proto'); return n ? copyText(n.textContent) : undefined; }
    const t = e.target.closest('#ag-connect,#ag-poll,#ag-off,#ag-show,#ag-rotate');
    if (t && !t.disabled) await onAgentClick(t, msg);
  });
  const remote = $('#ag-remote');
  if (remote) remote.addEventListener('change', async () => {
    remote.disabled = true;
    const want = remote.checked;
    try {
      await api.put('/api/settings', { agent_remote: want });
      d.agent.remote = want;
      remote.closest('.radio').classList.toggle('on', want);
      toast(want ? '已允许其他设备的 agent 调用' : '已禁止其他设备的 agent 调用');
    } catch (e) { remote.checked = !want; msg('err', e.message); } finally { remote.disabled = false; }
  });
}

/* ------------------------------------------------------------ 关于 */
function aboutSection() {
  return `<div class="sec" id="sec-about"><h3>${ic('info')}关于</h3><div class="sec-b">
    <div class="kv"><b>版本</b><span>v${esc((d.engine || {}).version || '')}${d.demo ? ' · 演示模式' : ''}</span></div>
    <p class="sec-p" style="margin:8px 0 0">聊天记录只在这台电脑上解密和检索。解密后的副本放在本机的运行目录里，闲置后自动清除（可以在“数据来源”里调整）；问答历史（问题和结论摘要）也保存在本机。</p>
  </div></div>`;
}
