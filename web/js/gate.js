// 首次设置向导、登录页，以及“服务重启中”的等待页
import { $, esc, ic, toast } from './util.js';
import { api } from './api.js';

const DEFAULT_PORT = 8797;  // 实际以服务端报告的为准（status.port）
const portOf = status => Number(status && status.port) || DEFAULT_PORT;
const IPV4 = /^(\d{1,3}\.){3}\d{1,3}$/;  // 监听地址和跳转地址里的主机只认 IPv4 字面量

/* ------------------------------------------------------------ 监听范围 */
export function listenOptions(ts, port) {
  // 探测到的 Tailscale 地址不是 IPv4 字面量（命令输出异常）时，当作没检测到，不把它做成能选、能跳转的地址（L-14）
  const raw = (ts && ts.ip) || '', ip = IPV4.test(raw) ? raw : '', host = (ts && ts.host) || '';
  const opts = [{ v: '127.0.0.1', t: '仅本机', d: '只能在这台电脑的浏览器里打开。' }];
  if (ip) {
    const urls = ['http://' + ip + ':' + port + '/'].concat(host ? ['http://' + host + ':' + port + '/'] : []);
    opts.push({ v: ip, t: 'Tailscale 远程访问', d: '装了 Tailscale 的手机、电脑在任何网络下都能打开：<span class="url">' + urls.map(esc).join('</span><br><span class="url">') + '</span>', rec: true });
  } else {
    opts.push({ v: '', t: 'Tailscale 远程访问', d: '没有检测到 Tailscale。装好并登录后重新打开这个页面，就能选这一项。', dis: true });
  }
  opts.push({ v: '0.0.0.0', t: '局域网', d: '同一个 Wi-Fi 下的设备都能打开。请把访问密码设得复杂一些。' });
  return opts;
}

export function defaultListen(ts) {
  const rec = listenOptions(ts, DEFAULT_PORT).find(o => o.rec);
  return rec ? rec.v : '127.0.0.1';
}

export function listenRadios(value, ts, port) {
  const opts = listenOptions(ts, port);
  let chosen = value;
  if (!opts.some(o => o.v === chosen && !o.dis)) chosen = defaultListen(ts);
  return opts.map(o => `<label class="radio${o.v === chosen ? ' on' : ''}${o.dis ? ' dis' : ''}">` +
    `<input type="radio" name="listen" value="${esc(o.v)}"${o.v === chosen ? ' checked' : ''}${o.dis ? ' disabled' : ''}>` +
    `<span style="min-width:0"><b>${esc(o.t)}${o.rec ? ' · 推荐' : ''}</b><small>${o.d}</small></span></label>`).join('');
}

export function bindRadios(root, onChange) {
  root.querySelectorAll('input[name=listen]').forEach(r => r.addEventListener('change', () => {
    root.querySelectorAll('.radio').forEach(x => x.classList.toggle('on', x.querySelector('input').checked));
    if (onChange) onChange(r.value);
  }));
}

export const readListen = root => { const r = root.querySelector('input[name=listen]:checked'); return r ? r.value : '127.0.0.1'; };

const isLocal = () => /^(127\.|localhost$|\[::1\]$)/.test(location.hostname);

// 用户是从别的设备连进来的，却选了“仅本机”：提醒会把自己锁在外面
export function lockoutNote(host) {
  if (host !== '127.0.0.1' || isLocal()) return '';
  return `<div class="note-box warn">你现在是经由 <b>${esc(location.hostname)}</b> 访问的。改成「仅本机」后这个地址就打不开了，只能在这台电脑上用。</div>`;
}

export function accessUrl(host, port) {
  // 主机只接受 IPv4 地址，其余（没填、0.0.0.0、::）都用当前页面的主机名；再用 URL 解析一遍，确保得到的是一个 http 网页地址
  const h = IPV4.test(host || '') && host !== '0.0.0.0' ? host : location.hostname;
  try {
    const u = new URL('http://' + h + ':' + (parseInt(port, 10) || DEFAULT_PORT) + '/');
    return u.origin.indexOf('http://') === 0 ? u.href : '';
  } catch (e) {
    return '';  // 当前页面的主机名拼不出地址（几乎不会发生）：调用方按“没有地址”处理
  }
}

/* ------------------------------------------------------------ 重启等待页 */
export function restartCard(url, opts) {
  const o = opts || {};
  const card = document.createElement('div');
  card.className = 'g-card';
  card.innerHTML = `
    <div class="g-logo">${ic('refresh')}</div>
    <h1>${esc(o.title || '设置已保存')}</h1>
    <p class="g-sub">监听地址变了，服务需要重启一次才会生效。${o.supervised ? '几秒后会自动重启。' : '如果你是在终端里手动启动的服务，请回到终端重新运行一次启动命令。'}</p>
    <div class="kv" style="margin-bottom:14px"><b>新地址</b><span><a class="url" href="${esc(url)}" style="color:var(--green-ink);font-weight:600">${esc(url)}</a></span></div>
    <div class="wait"><span class="spin"></span><p id="rc-status">正在等待服务在新的地址上启动…</p></div>
    <div class="g-acts"><span class="sp"></span><button class="btn pri" id="rc-open">打开新地址</button></div>
    <div class="g-foot">打开后需要重新登录一次（不同的地址各有一份登录状态）。</div>`;
  const open = () => { location.href = url; };
  card.querySelector('#rc-open').addEventListener('click', open);
  let tries = 0;
  const tick = async () => {
    tries++;
    let ok = false;
    try { await fetch(url + 'api/status', { mode: 'no-cors', cache: 'no-store' }); ok = true; } catch (e) { ok = false; }
    if (ok) { setTimeout(open, 1200); return; }
    if (tries >= 45) {
      const spin = card.querySelector('.spin'), p = card.querySelector('#rc-status');
      if (spin) spin.remove();
      if (p) p.textContent = '还没有连上。请确认服务已经重新启动（稍等片刻，或在终端里重新运行启动命令），然后点「打开新地址」。';
      return;
    }
    setTimeout(tick, 2000);
  };
  setTimeout(tick, 2500);
  return card;
}

/* ------------------------------------------------------------ 首次设置 */
const logo = `<div class="g-logo">${ic('chat')}</div>`;
const shield = `${ic('shield')}聊天记录只在这台电脑上解密和检索，不会上传到任何云端`;

export function showSetup(root, status, done) {
  const PORT = portOf(status);
  root.hidden = false;
  const needCode = !!status.setup_code_required;
  const st = { dir: '', key: '', code: '', ts: null, host: null, touched: false, foundDirs: [], foundKeys: [], detected: false };
  // 只在演示模式的首次设置流程里生效：允许用地址参数 ?code=… 预填设置码，方便演示和自动化截图。正式模式忽略它。
  if (/[?&]noanim=1/.test(location.search)) document.body.classList.add('no-anim');  // 截图自检用：关掉入场动画
  if (status.demo) {
    const m = /[?&]code=([^&]+)/.exec(location.search);
    const go = /[?&]go=1/.test(location.search);  // 再带 go=1：设置码验证通过后直接进入第二步
    if (m) st.code = (new URLSearchParams(location.search).get('code') || '').trim();  // 地址里的 % 序列残缺时 URLSearchParams 不会抛异常（L-18）
    if (m && go) st.autoGo = true;
  }
  const box = document.createElement('div');
  box.className = 'g-card wide';
  root.innerHTML = '';
  root.appendChild(box);

  const msg = (kind, text) => { const n = box.querySelector('#g-msg'); if (n) n.innerHTML = text ? `<div class="note-box ${kind}">${esc(text)}</div>` : ''; };
  const bad = (sel, on) => { const n = box.querySelector(sel); if (n) n.classList.toggle('bad', !!on); };
  const cands = (sel, list, kind) => {
    const n = box.querySelector(sel);
    if (!n) return;
    n.innerHTML = (list || []).map(p => `<button type="button" class="cand" data-p="${esc(p)}">${ic(kind === 'key' ? 'key' : 'folder')}<span class="cand-tag">${kind === 'key' ? '密钥' : '数据'}</span>${esc(p)}</button>`).join('');
  };
  const keepInputs = () => {
    const d = box.querySelector('#f-dir'), k = box.querySelector('#f-key'), c = box.querySelector('#f-code');
    if (d) st.dir = d.value.trim();
    if (k) st.key = k.value.trim();
    if (c) st.code = c.value.trim();
  };

  // 在本机找数据目录和密钥文件；需要设置码时，这一步同时验证设置码
  async function find() {
    const b = box.querySelector('#b-find');
    if (b) { b.disabled = true; b.innerHTML = '<span class="spin sm"></span>查找中'; }
    try {
      const r = await api.post('/api/setup/detect', needCode ? { setup_code: st.code } : {});
      st.ts = (r && r.tailscale) || null;
      st.foundDirs = (r && r.data_dirs) || [];
      st.foundKeys = (r && r.key_files) || [];
      st.detected = true;
      if (!st.dir && st.foundDirs.length) { st.dir = st.foundDirs[0]; const d = box.querySelector('#f-dir'); if (d) d.value = st.dir; }
      if (!st.key && st.foundKeys.length) { st.key = st.foundKeys[0]; const k = box.querySelector('#f-key'); if (k) k.value = st.key; }
      cands('#c-dir', st.foundDirs, 'dir');
      cands('#c-key', st.foundKeys, 'key');
      bindCands();
      bad('#f-code', false);
      return true;
    } catch (e) {
      if (e.code === 'bad_setup_code') { bad('#f-code', true); msg('err', '设置码不对。请对照终端或日志里「设置码：」后面的那一串重新输入。'); }
      else msg('err', e.message);
      return false;
    } finally {
      if (b) { b.disabled = false; b.innerHTML = ic('search') + '自动检测'; }
    }
  }

  function bindCands() {
    box.querySelectorAll('.cand').forEach(b => b.addEventListener('click', () => {
      const isKey = b.parentNode.id === 'c-key';
      if (isKey) st.key = b.dataset.p; else st.dir = b.dataset.p;
      box.querySelector(isKey ? '#f-key' : '#f-dir').value = b.dataset.p;
    }));
  }

  function step1() {
    box.innerHTML = `${logo}<h1>欢迎使用</h1>
      <p class="g-sub">先做两步设置：告诉我在哪里读微信数据，再设一个访问密码。之后就可以在手机或别的电脑上打开这个页面查聊天记录。</p>
      <div class="g-steps"><i class="on"></i><i></i></div>
      ${needCode ? `<div class="field"><label>设置码<small>在启动服务的终端里</small></label>
        <input class="in mono" id="f-code" spellcheck="false" autocapitalize="off" autocomplete="off" placeholder="终端里「设置码：」后面的一串">
        <small class="hint">启动服务的那个终端窗口（或日志文件）里，有一行以「设置码：」开头，把它后面的字符填进来。有了它，别人就算能打开这个页面，也抢不走这次设置。</small></div>` : ''}
      <div class="field"><label>微信数据目录<small>里面要有 db_storage 文件夹</small></label>
        <div class="in-row"><input class="in mono" id="f-dir" spellcheck="false" autocapitalize="off" autocomplete="off" placeholder="~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/你的微信ID"><button type="button" class="btn" id="b-find">${ic('search')}自动检测</button></div>
        <small class="hint">微信 4.x 默认把它放在「文稿」里的 xwechat_files 下，文件夹名是你的微信 ID。</small>
        <div class="cands" id="c-dir"></div></div>
      <div class="field"><label>密钥文件<small>只在这台电脑上读取</small></label>
        <input class="in mono" id="f-key" spellcheck="false" autocapitalize="off" autocomplete="off" placeholder="~/.wxchat-web/wechat-passphrase.json">
        <small class="hint">存放微信数据库密钥的文件：wechat-passphrase.json，或者内容是 64 位十六进制的文本文件。密钥不会显示在页面上，也不会离开这台电脑。</small>
        <div class="cands" id="c-key"></div></div>
      ${status.demo ? '<div class="note-box warn">演示模式：数据目录和密钥文件随便填一个路径就行，不会真的去读微信数据。</div>' : ''}
      <div id="g-msg"></div>
      <div class="g-acts"><span class="sp"></span><button class="btn pri" id="b-next" style="min-width:120px">下一步${ic('right')}</button></div>
      <div class="g-foot">${shield}</div>`;
    const d = box.querySelector('#f-dir'), k = box.querySelector('#f-key'), c = box.querySelector('#f-code');
    d.value = st.dir;
    k.value = st.key;
    if (c) c.value = st.code;
    cands('#c-dir', st.foundDirs, 'dir');
    cands('#c-key', st.foundKeys, 'key');
    bindCands();
    ['#f-dir', '#f-key', '#f-code'].forEach(sel => {
      const n = box.querySelector(sel);
      if (n) n.addEventListener('input', () => { n.classList.remove('bad'); msg('', ''); });
    });
    if (c) c.addEventListener('change', () => { keepInputs(); if (st.code) find(); });
    box.querySelector('#b-find').addEventListener('click', async () => {
      keepInputs();
      msg('', '');
      if (needCode && !st.code) { bad('#f-code', true); msg('err', '请先填写设置码，再点自动检测。'); c.focus(); return; }
      const ok = await find();
      if (ok && !st.foundDirs.length && !st.foundKeys.length) msg('warn', '在本机的常见位置没有找到，请手动填写路径。');
    });
    box.querySelector('#b-next').addEventListener('click', async () => {
      keepInputs();
      msg('', '');
      let miss = false;
      if (needCode && !st.code) { bad('#f-code', true); miss = true; }
      if (!st.dir) { bad('#f-dir', true); miss = true; }
      if (!st.key) { bad('#f-key', true); miss = true; }
      if (miss) return msg('err', needCode ? '请填写设置码、数据目录和密钥文件。' : '请填写数据目录和密钥文件。不确定在哪的话，点「自动检测」。');
      const b = box.querySelector('#b-next');
      b.disabled = true;
      b.innerHTML = '<span class="spin sm"></span>请稍候';
      // 先在本机找一遍（需要设置码时也是在这一步验证它），并拿到 Tailscale 信息
      if (!st.detected && !(await find())) { b.disabled = false; b.innerHTML = '下一步' + ic('right'); return; }
      if (!st.dir) { bad('#f-dir', true); b.disabled = false; b.innerHTML = '下一步' + ic('right'); return msg('err', '请填写微信数据目录。'); }
      if (!st.key) { bad('#f-key', true); b.disabled = false; b.innerHTML = '下一步' + ic('right'); return msg('err', '请填写密钥文件。'); }
      step2();
    });
    box.onkeydown = e => {
      if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229 && e.target.tagName === 'INPUT') { e.preventDefault(); keepInputs(); if (needCode && e.target.id === 'f-code' && st.code && !st.detected) find(); else box.querySelector('#b-next').click(); }
    };
  }

  function step2() {
    box.innerHTML = `${logo}<h1>设置访问方式</h1>
      <p class="g-sub">设一个访问密码，再决定允许从哪里打开这个页面。</p>
      <div class="g-steps"><i class="on"></i><i class="on"></i></div>
      <div class="row2">
        <div class="field"><label>访问密码</label><input class="in" id="f-pw" type="password" autocomplete="new-password" placeholder="至少 8 位"></div>
        <div class="field"><label>再输一次</label><input class="in" id="f-pw2" type="password" autocomplete="new-password" placeholder="确认密码"></div>
      </div>
      <div class="field"><label>允许从哪里访问<small>之后可以在设置里改</small></label><div class="radios" id="l-radios">${listenRadios(st.touched ? st.host : null, st.ts, PORT)}</div><div id="l-note">${st.touched ? lockoutNote(readListen(box)) : ''}</div></div>
      <div class="field" style="max-width:200px;margin-bottom:4px"><label>端口</label><input class="in" id="f-port" type="number" min="1024" max="65535" value="${PORT}"></div>
      <div id="g-msg"></div>
      <div class="g-acts"><button class="btn" id="b-back">${ic('left')}上一步</button><span class="sp"></span><button class="btn pri" id="b-done" style="min-width:150px">完成设置</button></div>
      <div class="g-foot">远程查看需要这台电脑保持开机、不休眠。</div>`;
    if (!st.touched) st.host = defaultListen(st.ts);
    bindRadios(box, v => { st.touched = true; st.host = v; const n = box.querySelector('#l-note'); if (n) n.innerHTML = lockoutNote(v); });
    box.onkeydown = e => {
      if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229 && e.target.tagName === 'INPUT') { e.preventDefault(); submit(); }
    };
    box.querySelector('#b-back').addEventListener('click', step1);
    box.querySelector('#b-done').addEventListener('click', submit);
    box.querySelector('#f-pw').focus();

    async function submit() {
      const pw = box.querySelector('#f-pw').value, pw2 = box.querySelector('#f-pw2').value;
      const p = Number(box.querySelector('#f-port').value) || PORT;
      box.querySelector('#f-pw').classList.toggle('bad', pw.length < 8);
      box.querySelector('#f-pw2').classList.toggle('bad', pw !== pw2);
      msg('', '');
      if (pw.length < 8) return msg('err', '访问密码至少 8 位。');
      if (pw !== pw2) return msg('err', '两次输入的密码不一样。');
      const b = box.querySelector('#b-done');
      b.disabled = true;
      b.innerHTML = '<span class="spin sm"></span>正在验证…';
      try {
        const body = { data_dir: st.dir, key_file: st.key, password: pw, listen_host: st.host, port: p };
        if (needCode) body.setup_code = st.code;
        const r = await api.post('/api/setup', body);
        if (r.restart_required) {
          root.innerHTML = '';
          root.appendChild(restartCard(accessUrl(st.host, p), { supervised: !!status.supervised, title: '设置已保存' }));
          return;
        }
        done();
      } catch (e) {
        const where = { data_dir: '#f-dir', missing_db: '#f-dir', io: '#f-dir', key_file: '#f-key', bad_key: '#f-key', bad_setup_code: '#f-code' }[e.code];
        if (where) { step1(); bad(where, true); }
        msg('err', e.message);
      }
    }
  }

  step1();
  if (!needCode || st.code) {
    find().then(ok => {
      if (ok && st.autoGo) box.querySelector('#b-next').click();
    });
  }
}

/* ------------------------------------------------------------ 登录 / 连不上 */
export function showLogin(root, done) {
  root.hidden = false;
  if (/[?&]noanim=1/.test(location.search)) document.body.classList.add('no-anim');
  root.innerHTML = `<div class="g-card" style="max-width:400px">${logo}<h1>请登录</h1><p class="g-sub">输入你设置的访问密码</p>
    <div class="field"><input class="in" id="f-pw" type="password" autocomplete="current-password" placeholder="访问密码" style="text-align:center;font-size:16px;letter-spacing:2px"></div>
    <div id="g-msg"></div><button class="btn pri big block" id="b-login">登录</button><div class="g-foot">${shield}</div></div>`;
  const pw = root.querySelector('#f-pw');
  const go = async () => {
    const b = root.querySelector('#b-login');
    if (!pw.value) { pw.focus(); return; }
    b.disabled = true;
    b.innerHTML = '<span class="spin sm"></span>登录中';
    try {
      await api.post('/api/auth/login', { password: pw.value });
      done();
    } catch (e) {
      pw.classList.add('bad');
      pw.value = '';
      pw.focus();
      const card = root.querySelector('.g-card');
      card.classList.remove('shake');
      void card.offsetWidth;
      card.classList.add('shake');
      root.querySelector('#g-msg').innerHTML = `<div class="note-box err">${esc(e.message)}</div>`;
      b.disabled = false;
      b.textContent = '登录';
    }
  };
  root.querySelector('#b-login').addEventListener('click', go);
  pw.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); go(); } });
  setTimeout(() => pw.focus(), 50);
}

export function showOffline(root, message, retry) {
  root.hidden = false;
  root.innerHTML = `<div class="g-card" style="max-width:440px"><div class="g-logo" style="background:linear-gradient(135deg,#8b929c,#b3b9c1);box-shadow:none">${ic('warn')}</div>
    <h1>连不上服务</h1><p class="g-sub">${esc(message || '')}</p>
    <div class="g-foot" style="margin-top:0">如果服务是在终端里启动的，请确认那个窗口还在运行；如果是装成开机自启的服务，稍等片刻再试。</div>
    <div class="g-acts"><span class="sp"></span><button class="btn pri" id="b-retry" style="min-width:120px">重试</button></div></div>`;
  root.querySelector('#b-retry').addEventListener('click', retry);
}
