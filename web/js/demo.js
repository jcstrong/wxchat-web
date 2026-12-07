// 只在演示模式且地址带 #demo=… 时才会被加载：自动摆出某个界面状态，用于截图和自检
const SCENARIOS = {
  home: () => {},
  answer: a => a.ask('我和张三最早一次聊天是什么时候'),
  messages: a => a.ask('查 2026-09-10 和张三的聊天记录'),
  group: a => a.ask('上周五产品讨论组聊了什么'),
  choice: a => a.ask('小李上周发我的文件'),
  empty: a => a.ask('张三提到报销的消息'),
  help: a => a.ask('帮助'),
  need: a => a.ask('帮我总结上周和老板聊了什么'),
  working: a => { a.hold(); return a.ask('查 2026-09-10 和张三的聊天记录'); },
  chat: a => a.openChat('wxid_zhang001', {}),
  chatgroup: a => a.openChat('88888888@chatroom', {}),
  settings: a => a.openSettings(),
  agent: a => a.openSettings('agent'),
  access: a => a.openSettings('access'),
  nav: () => { document.getElementById('menu').click(); },
};

const wait = ms => new Promise(r => setTimeout(r, ms));

// 问一个问题，然后点结果卡上的某个按钮，等它加载完
async function askThenClick(a, question, act, choice) {
  const rec = await a.ask(question);
  await wait(300);
  if (choice) {
    const c = rec && document.querySelector('#card-' + rec.id + ' [data-choice]');
    if (c) { c.click(); await wait(1200); }
  }
  const card = document.querySelector('.turn:last-of-type .card');
  const b = card && card.querySelector('[data-act="' + act + '"]');
  if (!b) { console.error('没有找到按钮：' + act); return; }
  b.click();
  await wait(1500);
}

export async function run(a, name) {
  if (name === 'diag') {
    const rec = await a.ask('查 2026-09-10 和张三的聊天记录');
    await wait(300);
    const card = document.querySelector('#card-' + rec.id);
    const b = card.querySelector('[data-act="newer"]');
    const before = { msgs: card._st.msgs.length, older: card._st.older, newer: card._st.newer, btn: b && b.outerHTML.slice(0, 120) };
    b.click();
    await wait(2500);
    document.title = JSON.stringify({ before, after: { msgs: card._st.msgs.length, older: card._st.older, newer: card._st.newer, busy: card._st.busy, toast: document.getElementById('toast').textContent } });
    return;
  }
  if (name === 'files') return askThenClick(a, '小李上周发我的文件', null, true);
  if (name === 'newer') return askThenClick(a, '查 2026-09-10 和张三的聊天记录', 'newer');
  if (name === 'older') return askThenClick(a, '查 2026-09-10 和张三的聊天记录', 'older');
  if (name === 'answernewer') return askThenClick(a, '我和张三最早一次聊天是什么时候', 'newer');
  if (name === 'filesnewer') return askThenClick(a, '小李上周发我的文件', 'newer', true);
  if (SCENARIOS[name]) await SCENARIOS[name](a);
}
