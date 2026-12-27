'use strict';
const SAMPLE = null;
window.YunduBoot?.init();
const $ = (s) => document.querySelector(s);
const icons = {
  home: 'M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z',
  user: 'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M4 21v-2a5 5 0 0 1 5-5h6a5 5 0 0 1 5 5v2',
  add: 'M15 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M3 21v-2a5 5 0 0 1 5-5h5 M18 13v8 M14 17h8',
  chart: 'M4 4v16h17 M8 16v-3 M13 16V6 M18 16v-6',
  link: 'M9 15l6-6 M8 9l-3 3a5 5 0 0 0 7 7l3-3 M9 8l3-3a5 5 0 0 1 7 7l-3 3',
  shield: 'M12 2 3 6v6q1 6 9 10 8-4 9-10V6z M8 12l3 3 5-6',
  refresh: 'M20 10a8 8 0 1 0-1 7 M21 4v7h-7',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v5l4 2',
  check: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M8 12l3 3 5-6',
  wave: 'M2 12h5l3-8 4 16 3-8h5',
  right: 'M9 5l7 7-7 7',
  x: 'M6 6l12 12 M18 6 6 18',
  copy: 'M8 8h12v13H8z M4 16V4h12',
  jump: 'M10 4H4v16h16v-6 M12 12l8-8 M13 4h7v7',
  info: 'M12 16v-4 M12 8v.3 M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0',
};
const ico = (name) =>
  `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[name]}"/></svg>`;
const esc = (s) =>
  String(s ?? '').replace(
    /[&<>"']/g,
    (x) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[x],
  );
const count = (x) =>
  x == null
    ? '—'
    : x >= 1e9
      ? (x / 1e8).toFixed(1) + '亿'
    : x >= 1e6
      ? (x / 1e6).toFixed(1) + 'M'
      : x >= 10000
        ? (x / 1000).toFixed(1) + 'k'
        : x.toLocaleString('zh-CN');
const delay = (x) => (x == null ? '—' : x < 1000 ? x + 'ms' : (x / 1000).toFixed(2) + 's');
const pct = (x) => (x == null ? '—' : Number(x.toFixed(1)) + '%');
const time = (at) =>
  new Date(at).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
const pill = (s, c = '') => `<span class="tag ${c}"><i class="dot"></i>${esc(s)}</span>`;
const button = (id, label, icon, style = 'primary') =>
  `<button data-do="${id}" class="${style}">${icon ? ico(icon) : ''}${esc(label)}</button>`;
const item = (icon, title, description, end = '', style = '') =>
  `<div class="line"><div class="item"><span class="symbol ${style}">${ico(icon)}</span><div><strong>${esc(title)}</strong><small>${esc(description)}</small></div></div>${end}</div>`;
const heading = (title, desc) => `<div class="page"><h1>${title}</h1><p>${desc}</p></div>`;
const section = (title, extra = '') => `<div class="section"><h2>${title}</h2>${extra}</div>`;
const stats = (arr) =>
  `<div class="stats">${arr.map(([icon, label, val]) => `<div><small>${ico(icon)}${label}</small><b>${val}</b></div>`).join('')}</div>`;
const empty = (text) => `<div class="blank">${ico('info')}${esc(text)}</div>`;
const url = SAMPLE ? 'https://relay.example.com:8443/v1' : location.origin + '/v1';
const nav = [
  ['home', '概览'],
  ['user', '账号'],
  ['key', '密钥'],
  ['flow', '调度'],
  ['me', '我的'],
];
const stateNames = {
  ready: '就绪',
  disabled: '停用',
  cooldown: '冷却中',
  auth_required: '需登录',
  restricted: '受限',
  verify: '需验证',
  unknown: '未知',
  busy: '忙碌',
};
const stepNames = {
  login: '等待 Google 验证',
  reading: '正在读取账号',
  checking: '正在检查资格',
  saving: '服务器正在保存',
  verify: '等待验证',
  verifying: '确认验证结果',
};
const accountState = (a) =>
  a.syncing ? '同步中' : a.catalog_error ? '目录异常' : stateNames[a.state] || '未知';
const healthy = (a) => a.state === 'ready' && !a.syncing && !a.catalog_error;
const notify = (a) =>
  !a.syncing &&
  (!!a.catalog_error || ['verify', 'restricted', 'auth_required', 'unknown'].includes(a.state));
const main = $('#main'),
  pop = $('#pop');
let data = null,
  tab = 0,
  filter = '',
  search = '',
  limit = 15,
  usage = null,
  updated = 0,
  ledgerAt = 0,
  pending = false,
  timer,
  toastTimer,
  locked = false,
  err = '',
  sequence = 0;
$('#reload').innerHTML = ico('refresh');
const toast = (msg) => {
  clearTimeout(toastTimer);
  $('#toast').textContent = msg;
  toastTimer = setTimeout(() => ($('#toast').textContent = ''), 3100);
};
function network(label, tone = '') {
  $('#network').textContent = label;
  $('#network').className = tone;
}
function menu() {
  $('nav').innerHTML = nav
    .map(
      ([id, title], index) => {
        const i = index === 2 ? 8 : index;
        return `<button data-do="tab${i}" aria-current="${tab === i || ([2,5,6,7,9].includes(tab) && i === 4) ? 'page' : 'false'}">${ico(id)}${title}</button>`;
      },
    )
    .join('');
  $('nav').hidden = !data;
}
function chart() {
  if (!usage?.ok || !Array.isArray(usage.trend) || usage.trend.length < 2)
    return `<div class="card" id="plot">${section('请求趋势')}${empty('暂时无法读取用量，稍后刷新')}</div>`;
  const a = usage.trend;
  const peak = Math.max(...a), top = Math.max(1, peak);
  const points = a.map((n,i) => [+(520 * i / (a.length-1)).toFixed(2), +(124 - 106*n/top).toFixed(2)]);
  const path = points.map(([x,y],i) => {
    if (!i) return 'M' + x + ' ' + y;
    const [prevX,prevY] = points[i-1];
    const mid = (x + prevX) / 2;
    return `C${mid} ${prevY} ${mid} ${y} ${x} ${y}`;
  }).join('');
  const hr = (i) => new Date(ledgerAt - (a.length-1-i) * 3600000).getHours();
  return `<section class="card" id="plot">${section('请求趋势', tab === 0 ? '<button data-do="tab6">用量详情' + ico('right') + '</button>' : '<small>按小时</small>')}
    <div class="legend"><span><i></i>近 24 小时</span><span id="reading" aria-live="polite">每小时最高 ${count(peak)} 次</span></div>
    <svg class="chart" viewBox="0 0 520 136" preserveAspectRatio="none" aria-hidden="true">
      <defs>
       <linearGradient id="fade" x1="0" x2="0" y1="0" y2="1"><stop stop-color="#a096ff" stop-opacity=".45"/><stop offset=".8" stop-color="#786af2" stop-opacity=".07"/><stop offset="1" stop-color="#7667ff" stop-opacity="0"/></linearGradient>
       <linearGradient id="wash"><stop stop-color="#75d9f0"/><stop offset=".45" stop-color="#aaafff"/><stop offset=".78" stop-color="#ddb0ff"/><stop offset="1" stop-color="#ffcccd"/></linearGradient>
      </defs>
      <path d="M0 18H520 M0 53H520 M0 89H520 M0 124H520" fill="none" stroke="#b6bcff" opacity=".19" stroke-dasharray="3 4"/>
      <path d="${path} L520 132 H0 Z" fill="url(#fade)"/>
      <path d="${path}" stroke="url(#wash)" fill="none" stroke-linecap="round" vector-effect="non-scaling-stroke" stroke-width="2.5"/>
      ${points.map(([x,y],i) => `<g class="point${i===a.length-1?' now':''}">
       <path d="M${x} 4V126" stroke="#ffe0b7" stroke-dasharray="3 4"/>
       <circle cx="${x}" cy="${y}" r="9" fill="#ffd5df" opacity=".2"/>
       <circle cx="${x}" cy="${y}" r="4" fill="#ffefdb" stroke="#e299b7"/>
      </g>`).join('')}
    </svg>
    <input id="hour" type="range" min="0" max="${a.length-1}" value="${a.length-1}" aria-label="拖动查看每小时请求数" aria-valuetext="${hr(a.length-1)} 时，${count(a.at(-1))} 次">
    <div class="axis">${[0,6,12,18,a.length-1].map(i=>`<span>${i===a.length-1 ? '本小时' : String(hr(i)).padStart(2,'0')+':00'}</span>`).join('')}</div>
  </section>`;
}
function readHour(node) {
  if (!usage?.ok || !node) return;
  const a = usage.trend, i=Number(node.value);
  const label = new Date(ledgerAt - (a.length-1-i)*3600000).getHours()+' 时 · '+count(a[i])+' 次';
  node.setAttribute('aria-valuetext',label);
  $('#reading').textContent = label;
  document.querySelectorAll('#plot .point').forEach((g,j)=>g.classList.toggle('now',i===j));
}
document.addEventListener('pointermove', (e) => {
  if (e.target.id!=='hour' || e.pointerType!=='mouse') return;
  const el=e.target, rect=el.getBoundingClientRect();
  el.value=Math.round((e.clientX-rect.left)/rect.width*Number(el.max));
  readHour(el);
});
document.addEventListener('input', (e) => { if (e.target.id==='hour') readHour(e.target); });
document.addEventListener('click', (e) => { if (e.target.id==='hour') readHour(e.target); });
// Only a signed-in console requests housekeeping. No admin cookie is held
// by a new background service. The server re-checks every candidate.
let watchingLogin = null, pruningFailed = false, pruneRetry = 0;
async function pruneFailures(snapshot) {
  if (SAMPLE || !snapshot.failed_logins || pruningFailed || document.hidden ||
      Date.now() < pruneRetry) return;
  pruningFailed = true;
  try {
    const result = await op('task_prune_failed');
    if (result?.ok !== true) throw Error('cleanup');
    pruneRetry = 0;
    if (data === snapshot && !document.hidden && !locked && !pending) {
      // One new snapshot acknowledges the deletion. Remaining batches are
      // handled on later polls to avoid retry loops on stale upstream replies.
      await syncNow();
    }
  } catch {
    pruneRetry = Date.now() + 15000;
    if (data === snapshot && !locked) toast('清理失败记录暂未完成，稍后会自动重试。');
  } finally { pruningFailed = false; }
}
function observeLogin(snapshot) {
  const open = window.YunduView?.active();
  const tracked = watchingLogin;
  if (open && !snapshot.tasks.some(t => t.view === open && t.state === 'running'))
    window.YunduView.close();
  if (tracked) {
    const task = snapshot.tasks.find(t => (tracked.ticket && t.ticket === tracked.ticket) ||
      (t.state === 'running' && t.view === tracked.view));
    if (task?.state === 'running') {
      if (task.ticket) tracked.ticket = task.ticket;
    } else {
      watchingLogin = null;
      if (task?.state === 'done') {
        if (staged && staged.ticket === task.ticket) {
          staged.verified = true;
          if (!pop.open && snapshot.accounts.some(a => !staged.before.includes(a.ref))) confirmIdentity();
          else toast('验证已结束，请在账号页核对。');
        } else toast('验证已结束，请核对账号状态。');
      } else {
        if (staged && !staged.verified) staged = null;
        toast(task?.state === 'failed' ? '登录未完成，请检查网络出口后重试。' : '授权任务已结束，请核对账号列表。');
      }
    }
  }
  void pruneFailures(snapshot);
}

function taskPanel() {
  const visibleTasks = data.tasks.filter(t => t.state !== 'failed');
  if (!visibleTasks.length) return '';
  return `<div class="card taskShelf">${section('登录任务') }${visibleTasks.slice(0, tab === 0 ? 1 : 4).map(t => {
    const running = t.state === 'running', done = t.state === 'done';
    const label = running ? stepNames[t.step] || '准备登录' : done ? '验证结束' : '登录未完成';
    const detail = running ? (t.view ? '可随时收起并继续' : '暂时没有可用画面') : done ? '请核对账号状态' : '请检查授权状态后再试';
    const actions = running ? `<div class="inlineTools">${t.view ? button('resume:'+t.id,'继续',null,'chip') : ''}${t.id ? button('cancelTask:'+t.id,'取消',null,'link') : ''}</div>` : pill(done?'完成':'异常',done?'good':'warn');
    return item(done?'check':'clock', label, (t.at ? longDate(t.at)+' · ' : '')+detail, actions);
  }).join('')}</div>`;
}

Object.assign(icons, {
  net: 'M3 9Q12 1 21 9 M6 13Q12 7 18 13 M9 17Q12 14 15 17 M12 20h.1',
  flow: 'M3 4h6v5H3z M15 15h6v5h-6z M9 6h6q3 0 3 4v2 M15 18H9q-3 0-3-4v-2 M15 10l3 2 3-2 M3 14l3-2 3 2',
  me: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M15 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0M6 18Q12 11 18 18',
  token: 'M12 2 3 7v10l9 5 9-5V7L12 2 M3 7l9 5 9-5 M12 12v10 M7.5 4.5l9 5',
  bell: 'M5 15V9a7 7 0 0 1 14 0v6l2 2H3z M10 20Q12 23 14 20',
  eye: 'M9 3H4v5 M15 3h5v5 M4 16v5h5 M20 16v5h-5 M3 12Q12 2 21 12Q12 22 3 12 M14 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0',
  cpu: 'M5 5h14v14H5z M9 9h6v6H9z M8 2v3 M16 2v3 M8 19v3 M16 19v3 M2 8h3 M2 16h3 M19 8h3 M19 16h3',
  key: 'M13 11a5 5 0 1 0-1-4l-9 9v5h5v-3h3v-3h2z M17 7h.1',
  arrow: 'M4 12h16 M14 6l6 6-6 6',
  more: 'M5 12h.3 M12 12h.3 M19 12h.3',
  back: 'M14 6l-6 6 6 6',
  play: 'M6 4v16l14-8z',
  pause: 'M8 5v14 M16 5v14',
});
let story = null,
  traceFilter = 'all',
  peekCount = 12,
  historyPage = 0,
  prior = 0,
  notifyIDs = new Set(),
  staged = null,
  scene = 0;
const qlabel = {
  manual: '已手动暂停',
  studio_401: '授权失效',
  studio_403: '上游拒绝',
  studio_429: '账号限流',
  errors: '连续请求失败',
  account: '账号异常',
};
const liveName = (a) => a?.nick || a?.name || '未绑定';
const active = () => data.accounts.find((a) => a.ref === data.binding);
const news = () => data?.events?.filter((a) => a.active && !a.acknowledged) || [];
const longDate = (v) =>
  new Date(typeof v === 'number' ? 1000 * v : v).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
const field = (id, text, val = '', m = 24, ph = '') =>
  `<label class="field"><span>${text}</span><input id="${id}" maxlength="${m}" value="${esc(val)}" placeholder="${esc(ph)}" autocomplete="off"></label>`;
const opts = (arr, v = '') =>
  arr
    .map(
      ([k, x]) =>
        `<option value="${esc(k)}" ${String(k) === String(v) ? 'selected' : ''}>${esc(x)}</option>`,
    )
    .join('');
const select = (id, title, arr, v) =>
  `<label class="field"><span>${title}</span><select id="${id}">${opts(arr, v)}</select></label>`;
const nameVal = (name, value) =>
  `<div class="line"><span class="sub">${esc(name)}</span><b>${esc(value)}</b></div>`;
const jump = (id, icon, title, desc = '', mark = '') =>
  `<button class="jump" data-do="${esc(id)}"><span class="symbol">${ico(icon)}</span><span><strong>${esc(title)}</strong>${desc ? `<small>${esc(desc)}</small>` : ''}</span>${mark}${ico('right')}</button>`;
const rate = (b) =>
  b == null
    ? '—'
    : b < 1024
      ? b + ' B/s'
      : b < 1048576
        ? (b / 1024).toFixed(1) + ' KB/s'
        : (b / 1048576).toFixed(1) + ' MB/s';
function gauge(n, title) {
  const tone = n == null ? '#8691aa' : n >= 85 ? '#ff9897' : n >= 75 ? '#ffce84' :
     ({CPU:'#84e6df', '内存':'#c6adff','磁盘':'#ffc4cf'})[title];
  return `<div class="gauge" role="img" aria-label="${title} ${pct(n)}"><svg viewBox="0 0 64 64" aria-hidden="true"><circle cx="32" cy="32" r="25" fill="none" stroke="#353853" stroke-width="4"/><circle cx="32" cy="32" r="25" pathLength="100" fill="none" stroke="${tone}" stroke-width="4" stroke-dasharray="${n ?? 0} 100" stroke-linecap="round" transform="rotate(-90 32 32)"/><text x="32" y="36" text-anchor="middle" fill="#e5eff8" font-size="13">${n == null ? '—' : Math.round(n) + '%'}</text></svg><small>${title}</small></div>`;
}
function machine() {
  const m = data.metrics;
  return `<div class="card machine">${section('服务器资源', pill(m.source === 'host' ? '宿主机' : m.source === 'mixed' ? '混合采样' : '运行环境'))}
 <div class="meters">${gauge(m.cpu, 'CPU')}${gauge(m.memory, '内存')}${gauge(m.disk, '磁盘')}</div>
 <div class="duplex"><span>↓　${rate(m.rx_bps)}</span><span>↑　${rate(m.tx_bps)}</span></div>
 ${m.protected ? '<p class="warn tips">内存保护已启动，暂缓新对话。</p>' : ''}
 ${m.source === 'host' ? '' : `<small>来自运行环境的采样可能与宿主机不同。</small>`}</div>`;
}
const standalone = () => !!navigator.standalone || window.matchMedia('(display-mode: standalone)').matches;
const masthead = '<div class="eyebrow"><i></i> YUNDU &nbsp; / &nbsp; PRIVATE CONSOLE</div><h1>Gemini <span>中转站</span></h1>';
const allRoutes = () => Array.isArray(data?.egress?.routes) ? data.egress.routes : [];
const liveRoutes = () => allRoutes().filter(r => r.active && r.configured);
const routeFor = a => allRoutes().find(r => r.id === a?.route);
const routeTitle = r => r?.label || (r?.id === 'default' ? '默认线路' : r ? '住宅线路 ' + r.id : '待核对线路');
const routeName = r => routeTitle(r) + (r?.expected_ip ? ' · ' + r.expected_ip : '');
const routeOK = a => allRoutes().length ? !!(routeFor(a)?.active && a?.route_state === 'ready') : !data.egress || data.egress.active;
const needsRoute = () => allRoutes().length ? !liveRoutes().length : data.egress && !data.egress.active;
function routeSelect(id, text, owner) {
  const rows = liveRoutes().map(r => [r.id, routeName(r)]);
  if (!rows.length) return '';
  if (owner && !rows.some(([i]) => i === owner.route)) rows.unshift(['','请选择新的出口线路']);
  if (!owner && rows.length > 1) rows.unshift(['','请选择本次授权线路']);
  return select(id, text, rows, owner?.route || rows[0][0]);
}
function routeEditor(a) {
  if (!allRoutes().length) return '';
  const r = routeFor(a);
  return `<section class="yd-route">
    <div class="row"><b>${ico('shield')}住宅 IP 锁定</b>${pill(routeOK(a) ? '线路就绪' : '需检查', routeOK(a)?'good':'warn')}</div>
    <p>当前 · ${esc(routeName(r))}</p>
    ${routeSelect('accountRoute','账号授权与模型调用出口',a)}
    <div class="inlineTools">${liveRoutes().length ? button('bindRoute:'+a.ref,'确认更换','check','secondary') : ''}${button('tab9','管理线路','net','link')}</div>
    <small>更换后，重新登录、刷新和调用将使用新线路。不会变更密钥页的转发账号。</small>
  </section>`;
}
function forwarding() {
  if (needsRoute()) return [data.egress.configured ? '出口已暂停' : '出口待设置', 'warn'];
  if (data.metrics.protected) return ['内存保护', 'warn'];
  if (data.queue.paused) return ['转发已暂停', 'warn'];
  if (!data.binding) return ['未绑定', ''];
  if (!routeOK(active())) return ['绑定出口需检查', 'warn'];
  if (!active()?.selectable) return ['绑定需检查', 'warn'];
  if (!data.running || !data.online) return ['服务未就绪', 'warn'];
  return ['已绑定', 'good'];
}
function overview() {
  const ok = data.accounts.filter(healthy).length, u = usage?.ok ? usage : null, q = data.queue;
  const [route, tone] = forwarding();
  const needsProxy = needsRoute() || (active() && !routeOK(active()));
  const ready = !needsProxy && data.running && data.online && ok>0;
  const status = needsProxy ? '请检查 Gemini 出口' : !data.running ? '服务未启动' : !data.online ? '服务准备中' : !data.accounts.length ? '请先登录 Gemini' : ok + ' / ' + data.accounts.length + ' 个账号就绪';
  const v = [
    ['wave','24h 请求',count(u?.requests)],
    ['check','成功率',pct(u?.success_rate)],
    ['clock','首事件耗时',delay(u?.first_ms)],
    ['token','Token 用量',count(u?.tokens)],
  ];
  const runningTask = data.tasks.some((t) => t.state === 'running');
  return `<div class="hero">${masthead}
    <div class="statusRow"><span class="withDot ${ready?'ready':'caution'}">${esc(status)}</span><span>${data.active ? '处理中的请求 ' + count(data.active) : '当前空闲'}</span></div>
    <button class="binding ${tone}" data-do="tab8">中转 · ${route}${ico('right')}</button>
    <div class="flex heroButtons">${needsProxy ? button('tab9','设置出口','net') : runningTask || !data.accounts.length ? button('connect', runningTask ? '继续登录' : '添加账号', 'add') : !data.running ? button('serviceStart','启动服务','play') : button('tab8', 'API 密钥', 'key')}${button('tab7', '请求透视', 'eye', 'spectral')}</div>
  </div>
  <div class="summaryStrip">${v.map(([icon,label,value])=>`<button data-do="tab6" class="kpi" aria-label="${label} ${value}，查看用量"><span class="orbit">${ico(icon)}</span><span><small>${label}</small><b>${value}</b></span></button>`).join('')}</div>
  ${news().length ? `<button class="ticker" data-do="tab5">${ico('bell')}<b>${news().length} 条提醒</b><span>${esc(news()[0].title)}</span>${ico('right')}</button>` : ''}
  ${taskPanel()}
  ${needsRoute() ? egressLink() : ''}
  <div class="grid dashboard">${chart()}${machine()}</div>
  <div class="card list shortcuts">
    ${jump('tab1','user','账号管理',data.accounts.filter(notify).length + ' 个账号需要关注')}
    ${jump('tab2','net','网络监控',data.net.enabled ? data.net.profiles.length + ' 条监测线路' : '未开启外部诊断')}
    ${jump('tab3','flow','任务调度',q.paused ? '当前暂停' : `等待 ${q.waiting} · 正在执行 ${q.active}`)}
    ${jump('tab8','key','密钥与接入',tone==='good' ? liveName(active()) : route)}
  </div>
  <p class="tips sub footnote">统计来自整个实例。账号就绪仅表示授权状态，实际扣费来源尚未核实。</p>`;
}
function accountList() {
  const list = data.accounts.filter(
    (a) =>
      (filter === 'alert'
        ? notify(a)
        : filter === 'good'
          ? healthy(a)
          : !filter || a.state === filter) &&
      [a.name, a.nick, a.group, a.tier, a.ref.slice(0, 5)]
        .join(' ')
        .toLowerCase()
        .includes(search.trim().toLowerCase()),
  );
  return `<div class="card list">${
    list
      .slice(0, limit)
      .map((a) =>
        jump(
          'account:' + a.ref,
          'user',
          liveName(a) + (a.ref === data.binding ? ' · 绑定' : ''),
          [a.group, a.tier, a.models + ' 个模型', allRoutes().length ? routeTitle(routeFor(a)) + (routeOK(a)?'':'（需检查）') : null, a.temporary ? '短期会话' : null]
            .filter(Boolean)
            .join(' · '),
          pill(accountState(a), healthy(a) ? 'good' : notify(a) ? 'warn' : ''),
        ),
      )
      .join('') || empty('没有符合条件的账号')
  }
   ${limit < list.length ? button('more', '再看 ' + Math.min(15, list.length - limit) + ' 个', null, 'link wide') : ''}</div>`;
}
function accountDetail(ref) {
  const a = data.accounts.find((x) => x.ref === ref);
  if (!a) return toast('账号已更新');
  modal(
    '账号资料',
    `<div class="row"><b>${esc(a.name)}</b>${pill(accountState(a), healthy(a) ? 'good' : 'warn')}</div>
 ${routeEditor(a)}
 ${field('nick', '备注名称', a.nick, 24, '例如 小说主线')}${field('group', '分组', a.group, 16, '例如 写作')}
 <div>${nameVal('上游权益标签', a.tier)}${nameVal('模型目录', a.models + ' 个')}${nameVal('正在处理', a.active + ' 个请求')}${nameVal('授权提示', a.temporary ? '短期会话，可能需要再次验证' : '留意 Google 验证通知')}</div>
 ${button('save:' + ref, '保存资料', 'check', 'primary wide')}${a.selectable && data.binding !== ref ? button('choose:'+ref, '绑定此账号', 'link', 'secondary wide') : ''}
 <div class="flex">${button('refreshAccount:'+ref, '刷新账号','refresh','secondary')}${button('reauth:'+ref,'重新授权','user','secondary')}</div>
 ${a.state === 'verify' ? button('verify:'+ref,'验证账号','shield','secondary wide') : ''}
 ${catalog(a)}
 ${data.binding === ref ? button('tab8','管理当前绑定','key','link wide') : button('removeAccount:'+ref,'移除账号',null,'danger wide')}`,
  );
}
function egressLink() {
  const g=data.egress;
  if (allRoutes().length) {
    const available = liveRoutes().length;
    const selected = active();
    const hint = selected ? '转发账号 · ' + routeName(routeFor(selected)) + (routeOK(selected)?'':' · 需检查') :
      available ? '在账号资料中更换独立线路' : '添加住宅线路，锁定出口 IP';
    return '<div class="card list">'+jump('tab9','net','Gemini 网络出口',hint,
      pill(available+' 条就绪',available?'good':'warn'))+'</div>';
  }
  return '<div class="card list">'+jump('tab9','net','Gemini 网络出口',
    g?.active ? (g.kind.toUpperCase()+' · '+g.exit_ip) :
    g?.status==='offline' ? '服务离线，点击查看' : g?.configured ? '已暂停，请重新检测' : '设置登录与模型共用的代理',
    pill(g?.active?'已启用':g?.configured?'已暂停':'待设置',g?.active?'good':'warn'))+'</div>';
}
function accounts() {
  return (
    heading('账号', '共 ' + data.accounts.length + ' 个账号，轻点查看详情。') + egressLink() +
    `<div class="flex">${button('connect',data.tasks.some(t => t.state === 'running')?'继续登录':'添加账号','add')}${button('reload','同步状态','refresh','secondary')}</div>
 <div class="card serviceStrip">${item('wave',data.running ? (data.online?'服务运行中':'服务准备中'):'服务已停止',data.binding ? '当前绑定 · '+liveName(active()) : '尚未选择转发账号',data.running ? button('serviceStop','停止服务','pause','chip') : button('serviceStart','启动服务','play','chip'))}</div>
 ${taskPanel()}<div class="filters"><input id="search" placeholder="搜索账号、分组或等级" aria-label="查找账号" value="${esc(search)}"><select aria-label="筛选账号" id="filter">${opts(
   [
     ['', '全部状态'],
     ['good', '就绪'],
     ['alert', '需关注'],
     ['cooldown', '冷却中'],
     ['disabled', '停用'],
   ],
   filter,
 )}</select></div>
 <div id="accountList">${accountList()}</div><p class="tips">轻点账号可刷新授权、查看模型和管理绑定。登录完成后，前往「密钥」创建客户端 Key。</p>`
  );
}
function ledger() {
  const u = usage;
  return (
    heading('请求用量', '统计整个中转站近 24 小时的请求，包含其他客户端。') +
    (!u?.ok
      ? empty('用量数据暂不可用，请检查版本或刷新')
      : `${stats([
          ['wave', '请求', count(u.requests)],
          ['check', '成功', count(u.succeeded)],
          ['clock', '平均耗时', delay(u.latency_ms)],
        ])}
 <div class="grid"><div>${chart()}<div class="card">${section('按模型查看', '<small>最多 12 项</small>')}
 ${u.models.map((m) => item('wave', m.name, pct(m.success_rate) + ' 成功 · ' + delay(m.latency_ms) + ' 平均', `<b>${count(m.requests)} 次</b>`)).join('') || empty('尚无请求')}</div></div>
 <div><div class="card">${section('统计详情')}${[
   ['失败次数', u.failed],
   ['已取消', u.canceled],
   ['限流记录', u.rate_limited],
   ['Token 总计', u.tokens],
   ['首事件平均耗时', delay(u.first_ms)],
 ]
   .map(([n, v]) => `<div class="line"><span>${n}</span><b>${v.toLocaleString()}</b></div>`)
   .join('')}</div>
 <div class="card">${section('最近活跃时段')}${u.events.map((e) => `<div class="line"><b>${time(e.at)}</b><span class="sub">${e.requests} 次 · ${e.failed} 失败 · ${e.rate_limited} 限流</span></div>`).join('') || empty('没有活跃记录')}</div></div></div>
 <p class="tips">成功率按全部请求计算。首事件包含非正文事件。折线图包含本小时，统计卡片按滚动 24 小时计算。调用量无法推算 Google 的剩余额度。</p>`)
  );
}
function catalog(account) {
  const models = account?.model_ids || [];
  return models.length ? `<details class="modelList"><summary>上游模型 · ${models.length}</summary><p class="tips">此处显示原始 ID。客户端使用的名称和授权范围请查看「密钥」。</p>${models.map(m=>button('model:'+esc(m),m, 'copy','link')).join('')}</details>` : '';
}

// Only stable upstream IDs are persisted in a Key's permissions. Keep the
// dialog's catalog and revision together even if a background refresh finishes.
const upstreamID = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}(?:\([a-zA-Z0-9_-]{1,20}\))?$/;
const publicModelID = /^[a-zA-Z0-9\u4e00-\u9fff][a-zA-Z0-9._\u4e00-\u9fff-]{0,63}$/;
const secretPrefix = /^(sk-|ghp_|github_pat_)/i;
const modelLimit = 256;
function modelRows(extra = []) {
  const saved = data.model_policy?.models || [], current = new Set(active()?.model_ids || []);
  const rows = new Map(saved.map(m => [m.id, m]));
  return [...new Set([...current, ...rows.keys(), ...extra])].map(id => ({
    id, alias:'', enabled: !saved.length, ...rows.get(id), synced:current.has(id),
  }));
}
const effortNames = Object.freeze({client:'跟随客户端',auto:'模型默认',minimal:'极低',low:'低',medium:'中',high:'高',xhigh:'极高',max:'最大'});
function effortOptions(value, inherit=false) {
  const options = inherit ? {'':'跟随全局',...effortNames} : effortNames;
  return Object.entries(options).map(([key,label]) => `<option value="${key}" ${key===value?'selected':''}>${label}</option>`).join('');
}
function conversationLink() {
  const g=data.generation;
  if (!g) return '';
  return jump('conversationSettings','wave','上下文与思考',
    `思考 · ${effortNames[g.default]}　单聊续接 · ${g.single.length} 个 Key`,
    Object.keys(g.models).length?pill('按模型'): '');
}
function conversationSettings() {
  const g=data.generation;
  if (!g) return;
  if (data.chat_mode!=='native') {
    modal('上下文与思考','<p>当前站点没有启用原生多协议转发。请先核对站点的 YUNDU_CHAT_MODE 设置，切换到 native 后重新部署控制台。</p>');
    return;
  }
  const keys = data.keys || [];
  const rows = modelRows(Object.keys(g.models));
  modal('上下文与思考',`<div class="ydGen" id="ydGen" data-revision="${g.revision}">
    <div class="ydGenHead"><span class="symbol">${ico('wave')}</span><div><b>思考深度</b><small>应用于新的模型请求</small></div>
    ${button('genMax','全部最大',null,'chip')}</div>
    <label class="ydGenDefault"><span>全局档位</span><select id="ydEffort">${effortOptions(g.default)}</select></label>
    <p class="tips" id="ydEffortTip" aria-live="polite"></p>
    <details class="ydGenModels"><summary>按模型设置 <small id="ydGenCount"></small></summary>
    ${rows.map(m=>`<label class="ydGenModel"><span>${esc(m.alias||m.id)}${m.alias?'<small>'+esc(m.id)+'</small>':''}</span><select data-model-id="${esc(m.id)}">${effortOptions(g.models[m.id]||'',true)}</select></label>`).join('') || '<p class="tips">绑定账号并同步模型后可单独设置。</p>'}
    </details>
    <p class="tips">单独设置优先于全局。已带上游档位后缀的模型沿用原档。请求透视会显示网关交给上游的设置。</p>
    <div class="ydGenHead"><span class="symbol">${ico('flow')}</span><div><b>单聊续接</b><small>适用于只发送最新一句的 Tavo 对话</small></div></div>
    <p class="tips">客户端已发送完整历史时直接使用。只在一个 Key 专供一段聊天时勾选，共用可能导致串聊。换聊天前请清空记录或换 Key。</p>
    ${keys.map(k=>`<div class="ydGenKey"><label><input type="checkbox" data-single="${esc(k.id)}" ${g.single.includes(k.id)?'checked':''}><span>${esc(k.name)}<small>•••• ${esc(k.last4)}${k.enabled?'':' · 已停用'}</small></span></label>
    ${button('genClear:'+esc(k.id),'清空记录',null,'link')}</div>`).join('')||'<p class="tips">请先创建专用 Key。</p>'}
    <p class="tips">只续接 OpenAI Chat Completions 的纯文本对话。记录在服务器内存中加密保留 30 分钟，重启或容量不足时会清除。关闭单聊续接将清除该 Key 的缓存。</p>
    <details class="ydGenModels"><summary>一个 Key 有多段聊天？</summary>
      <p class="tips">保持单聊续接关闭，客户端发送完整历史。也可为每个聊天使用独立的随机 ID，通过请求头 X-Yundu-Conversation 或请求体 yundu_conversation_id 传入。使用 16 至 128 位字母、数字、点、冒号、下划线或短横线。</p>
      <p class="tips">X-Yundu-Context 设为 reset 开启新聊天，continue 要求已有记录，next 追加相同问题。不要使用密钥、手机号或邮箱作 ID。</p>
    </details>
    <div class="ydSave"><span id="ydGenSummary"></span>${button('genSave','保存设置','check','primary')}</div>
  </div>`);
  $('#ydGen').addEventListener('change',reviewGeneration);
  reviewGeneration();
}
function reviewGeneration() {
  const settings=$('#ydGen');
  const mode=$('#ydEffort').value;
  $('#ydEffortTip').textContent = mode==='client'?'保留客户端传入的参数，不指定时由上游选择。':
    mode==='auto'?'清除已有思考档位和预算，由模型按默认策略处理。':
    (mode==='max'?'请求该模型支持的最高档位或最大预算。':'请求「'+effortNames[mode]+'」档，缺少该档时使用可用档位。')+'实际深度受模型和上游限制，可能增加首字等待和用量。';
  const models=Object.fromEntries([...settings.querySelectorAll('[data-model-id]')].filter(e=>e.value).map(e=>[e.dataset.modelId,e.value]));
  const single=[...settings.querySelectorAll('[data-single]:checked')].map(e=>e.dataset.single);
  $('#ydGenCount').textContent=Object.keys(models).length+' 个例外';
  $('#ydGenSummary').textContent=effortNames[mode]+' · '+single.length+' 个单聊';
  return {revision:Number(settings.dataset.revision),default:mode,models,single};
}
function modelShelf(account) {
  if (!data.model_policy) return catalog(account);
  const configured = !!data.model_policy.models.length;
  const rows = modelRows().filter(m=>m.enabled && m.synced);
  const note = configured ? '仅开放指定模型，新模型默认关闭' : '跟随上游，自动开放新模型';
  return `<div class="ydModels">
    ${jump('modelCatalog','token','模型管理',note,pill(configured?'已自定义':'跟随上游',configured?'good':''))}
    <details class="modelList"><summary>客户端模型 ID · ${rows.length} 个已同步</summary>
      <p class="tips">轻点复制客户端使用的名称。每个 Key 可在下方单独设置模型权限。</p>
      ${rows.map(m=>button('model:'+esc(m.alias || m.id),m.alias || m.id,'copy','link')).join('')}
      ${rows.length ? '' : '<small>请核对绑定账号、模型同步状态与开放范围。</small>'}
    </details></div>`;
}
function firstModelName() {
  const model = modelRows().find(m=>m.synced && m.enabled);
  return model && (model.alias || model.id);
}
function modelLimitLink(act,subject) {
  if (!data.model_policy) return '';
  const ids = data.model_policy.limits[subject];
  const text = !ids ? '跟随全局' : ids.length ? '指定 '+ids.length+' 个' : '禁止调用';
  return `<button data-do="${esc(act)}" class="ydScopeLink">${ico('token')}模型权限<span>${text}</span>${ico('right')}</button>`;
}
function showModelPreview(names,hint) {
  const box=pop.querySelector('.ydPreview');
  box.querySelector('summary').textContent='客户端预览 · '+names.length+' 个已同步';
  if (box.open) box.querySelector('div').innerHTML = names.map(name=>
    `<div class="urlBox"><code>${esc(name)}</code>${button('apiCopy','复制','copy','chip')}</div>`).join('') ||
    `<small>${esc(hint)}</small>`;
}
function editModelRow(m) {
  return `<div class="ydEditRow" data-id="${esc(m.id)}" data-synced="${m.synced}">
    <div class="ydID"><code>${esc(m.id)}</code>
      <label class="ydEnabled"><input type="checkbox" role="switch" ${m.enabled?'checked':''} aria-label="开放 ${esc(m.id)}"><span></span></label></div>
    ${m.synced?'':`<div class="ydUnlisted"><small>当前账号尚未同步此模型</small>${button('modelRemove','移出目录',null,'redlink')}</div>`}
    <div class="ydAlias"><input type="text" maxlength="64" autocomplete="off" autocapitalize="none" spellcheck="false"
      placeholder="客户端名称，留空用原名" aria-label="${esc(m.id)} 的客户端名称" value="${esc(m.alias)}">
      ${button('modelOriginal','原名',null,'link')}</div>
    <small class="ydRowMsg" role="status"></small>
  </div>`;
}
function openModelCatalog() {
  const policy = data.model_policy;
  modal('模型管理',`<div class="ydPolicy" id="ydCatalog" data-revision="${esc(policy.revision)}">
    <p>开启后，客户端能看到并调用该模型。改名后请刷新模型列表，原 ID 将不再接受调用。</p>
    <p class="tips">名称最多 64 字，支持中文、英文、数字、点、下划线和短横线。首字用汉字、字母或数字。</p>
    <details class="ydManual"><summary>手动添加上游模型</summary>
      <div class="ydAlias"><input id="ydUpstream" placeholder="上游原始 ID" aria-label="上游原始 ID" autocomplete="off" autocapitalize="none" spellcheck="false" maxlength="150">
      ${button('modelAdd','添加',null,'chip')}</div>
    </details>
    <input type="search" id="ydFindModel" autocomplete="off" placeholder="搜索原 ID 或客户端名称" aria-label="搜索模型">
    <div id="ydModelRows">${modelRows().map(editModelRow).join('')}</div>
    <small id="ydNoRows">暂无匹配的模型，可手动添加上游 ID。</small>
    <details class="ydPreview"><summary></summary><div></div></details>
    <p class="tips">保存后只开放勾选的模型。今后新增的模型默认关闭，各 Key 仍受各自的权限限制。</p>
    ${policy.models.length ? `<details class="ydManual"><summary>恢复跟随上游</summary><p class="tips">清除所有改名和全局开关，现有和新增模型将按上游原名开放。各 Key 的限制仍保留。</p>${button('modelReset','确认恢复跟随上游',null,'secondary wide')}</details>` : ''}
    <div class="ydSave"><span id="ydCount"></span>${button('modelSave','保存目录','check','primary')}</div>
  </div>`);
  reviewCatalog();
}
function reviewCatalog() {
  const elements = [...pop.querySelectorAll('.ydEditRow')];
  const query = $('#ydFindModel').value.toLowerCase().trim();
  const raw = new Map(), names = new Map();
  const rows = elements.map((row,i) => {
    const id = row.dataset.id, alias = row.querySelector('input[type=text]').value.trim();
    const enabled = row.querySelector('input[type=checkbox]').checked;
    raw.set(id.toLowerCase(),i);
    const name = (alias || id).toLowerCase();
    names.set(name,1+(names.get(name)||0));
    return {id,alias:alias===id?'':alias,enabled};
  });
  let invalid = null;
  rows.forEach(({id,alias,enabled},i)=>{
    const row = elements[i], input = row.querySelector('input[type=text]');
    const name = (alias || id).toLowerCase();
    let error = '';
    if (alias && (!publicModelID.test(alias) || secretPrefix.test(alias))) error = '请检查名称格式，不能使用密钥前缀。';
    else if (names.get(name)>1 || (raw.has(name) && raw.get(name)!==i)) error = '此名称与其他模型的名称或原 ID 重复。';
    if (input.getAttribute('aria-invalid')!==String(!!error)) input.setAttribute('aria-invalid',String(!!error));
    if (error && !invalid) invalid = input;
    const msg = row.querySelector('.ydRowMsg'), state = row.querySelector('.ydEnabled span');
    if (msg.textContent!==error) msg.textContent = error;
    const label = enabled ? '开放' : '关闭';
    if (state.textContent!==label) state.textContent = label;
    const hidden = !!query && !id.toLowerCase().includes(query) && !name.includes(query) && document.activeElement!==input;
    if (row.hidden!==hidden) row.hidden = hidden;
  });
  $('#ydNoRows').hidden = elements.some(row=>!row.hidden);
  $('#ydCount').textContent = '已开放 '+rows.filter(m=>m.enabled).length+' / '+rows.length;
  const visible = rows.filter((m,i)=>m.enabled && elements[i].dataset.synced==='true');
  showModelPreview(invalid?[]:visible.map(m=>m.alias || m.id),invalid?'请先修正模型名称。':'暂时没有已同步并开放的模型。');
  return {rows,invalid};
}
function addModelRow() {
  const field = $('#ydUpstream'), id = field.value.trim();
  if (!upstreamID.test(id) || secretPrefix.test(id)) throw Error('model_source');
  if (pop.querySelectorAll('.ydEditRow').length>=modelLimit) throw Error('model_limit');
  if ([...pop.querySelectorAll('.ydEditRow')].some(el=>el.dataset.id.toLowerCase()===id.toLowerCase())) throw Error('model_exists');
  $('#ydFindModel').value = '';
  $('#ydModelRows').insertAdjacentHTML('afterbegin',editModelRow({id,alias:'',enabled:true,synced:false}));
  field.value='';
  $('#result').textContent='';
  reviewCatalog();
  $('#ydModelRows input[type=text]').focus();
}
function scopeEditor(subject = '') {
  const policy = data.model_policy;
  if (!policy) return '';
  const allowed = policy.limits[subject];
  const mode = !allowed ? 'all' : allowed.length ? 'some' : 'none';
  const rows = modelRows(allowed || []);
  const options = [['all','跟随全局开放范围'],['some','仅限指定模型'],['none','不开放任何模型']];
  return `<div class="ydPolicy" id="ydScope" data-subject="${esc(subject)}" data-revision="${esc(policy.revision)}">
    ${select('ydScopeMode','模型权限',options,mode)}
    <div id="ydScopePick">
      <p class="tips">权限绑定原 ID，改名不会丢失授权。全局关闭的模型需重新开放后才能使用。</p>
      <div class="ydChoices">${rows.map(m=>`<label class="ydChoice" data-enabled="${m.enabled}" data-synced="${m.synced}">
        <input type="checkbox" value="${esc(m.id)}" ${allowed?.includes(m.id)?'checked':''}>
        <span><strong>${esc(m.alias || m.id)}</strong>${m.alias ? `<code>${esc(m.id)}</code>` : ''}</span>
        ${!m.enabled ? pill('全局关闭') : !m.synced ? pill('未同步','warn') : ''}
      </label>`).join('') || empty('请先同步账号模型或在模型管理中添加上游 ID。')}</div>
    </div>
    <details class="ydPreview" ${subject ? 'open' : ''}><summary></summary><div></div></details>
  </div>`;
}
function reviewScope() {
  const mode = $('#ydScopeMode').value;
  $('#ydScopePick').hidden = mode!=='some';
  const items = [...pop.querySelectorAll('.ydChoice')];
  const picked = items.filter(el=>mode==='all' || (mode==='some' && el.querySelector('input').checked));
  const shown = picked.filter(el=>el.dataset.enabled==='true' && el.dataset.synced==='true');
  showModelPreview(shown.map(el=>el.querySelector('strong').textContent),
    mode==='none'?'此 Key 不会返回模型，也不能调用模型。':'当前没有已同步且符合范围的模型。');
  return mode==='all' ? null : picked.map(el=>el.querySelector('input').value);
}
function openScope(subject, title, status='') {
  modal('模型权限',`<div class="ydSubject">${esc(title)}</div>
    ${status?`<small class="warn">${esc(status)}</small>`:''}
    ${scopeEditor(subject)}
    ${button('modelAccessSave','保存权限','check','primary wide')}`);
  reviewScope();
}
function readScope() {
  const allowed=reviewScope();
  if ($('#ydScopeMode').value==='some' && !allowed.length) throw Error('model_select');
  if (allowed && allowed.length>modelLimit) throw Error('model_select_limit');
  return {allowed,revision:Number($('#ydScope').dataset.revision)};
}
pop.addEventListener('input',e=>{
  if (e.target.closest('#ydCatalog')) reviewCatalog();
  if (e.target.closest('#ydScope')) reviewScope();
});
pop.addEventListener('toggle',e=>{
  if (e.target.open && e.target.matches('.ydPreview')) {
    if (e.target.closest('#ydCatalog')) reviewCatalog();
    if (e.target.closest('#ydScope')) reviewScope();
  }
},true);
function apiKeyRow(k) {
  const expired = !!k.expires && k.expires*1000<=Date.now();
  const state = expired ? '已过期' : k.enabled ? '启用中' : '已停用';
  const date = k.expires ? new Date(k.expires*1000).toLocaleDateString('zh-CN')+' 到期' : '长期有效';
  const toggle = expired ? '' : button((k.enabled?'keyOff:':'keyOn:')+k.id,k.enabled?'停用':'启用',null,'chip');
  return `<article class="keyRow">
    <div class="keyIdentity"><div><strong>${esc(k.name)}</strong>${pill(state,expired?'warn':k.enabled?'good':'')}</div>
      <code>sk-yd3-••••${esc(k.last4)}</code></div>
    <div class="keyDates"><span>${esc(date)}</span><small>${k.last_used ? '最近使用 '+longDate(k.last_used) : '尚未使用'}</small></div>
    <div class="keyCount"><span>${count(k.success)} 成功</span><small>${count(k.failed)} 失败</small></div>
    <div class="inlineTools">${toggle}${button('keyRevoke:'+k.id,'撤销',null,'redlink')}</div>
    ${modelLimitLink('modelKey:'+k.id,'key:'+k.id)}
  </article>`;
}
function protocolGuide() {
  const base = url.slice(0, -3);
  const name = firstModelName();
  const model = name && encodeURIComponent(name);
  const apiLine = (label,value) => `<strong>${esc(label)}</strong><div class="urlBox"><code>${esc(value)}</code>${button('apiCopy','复制','copy','chip')}</div>`;
  const group = (name, hint, body, open='') => `<details class="yd-protocol" ${open}><summary>${esc(name)}</summary><p>${esc(hint)}</p>${body}</details>`;
  modal('原生多协议接入', `<p>先在「账号」选择线路并完成授权，再到「密钥」绑定转发账号、创建 Key。每次仅使用当前绑定账号。</p>
    ${group('OpenAI · Chat 与 Responses','Tavo 选择 OpenAI 兼容，填入基础地址和云渡 Key。手动调用请用 Authorization 请求头和 Bearer 认证。',
      apiLine('基础地址',url)+apiLine('Chat Completions',url+'/chat/completions')+apiLine('Responses',url+'/responses')+
      '<p>Responses 不保存会话，不支持 previous_response_id。多轮对话请携带完整历史。</p>','open')}
    ${group('Anthropic · Messages','用 x-api-key 请求头传递云渡 Key。会自动拼接 /v1/messages 的客户端只填站点地址。',
      apiLine('站点地址',base)+apiLine('Messages',url+'/messages'))}
    ${group('Gemini · GenerateContent','用 x-goog-api-key 请求头传递云渡 Key。若客户端自动拼接 /v1beta，请只填站点地址。',
      apiLine('站点地址',base)+apiLine('基础地址',base+'/v1beta')+
      (model ? '<p>下方示例使用全局开放的第一个模型，请确认当前 Key 已获授权。</p>'+
       apiLine('生成 · '+name,base+'/v1beta/models/'+model+':generateContent')+
       apiLine('流式 · '+name,base+'/v1beta/models/'+model+':streamGenerateContent?alt=sse') :
      '<p>绑定就绪的账号并同步模型后可复制完整调用地址。</p>'))}
    <p class="tips">各协议共用云渡 Key。请勿将 Key 写入网址。单次请求含内联媒体合计不超过 2 MiB，每次生成一份回复。支持客户端函数，不支持外链文件、托管工具或后台任务。</p>`);
}
function access() {
  const p = active(), [route,tone] = forwarding(), keys = data.keys || [];
  const enabled = keys.filter(k=>k.enabled && (!k.expires || k.expires*1000>Date.now())).length;
  const next = needsRoute() ? button('tab9','检查出口','net','chip') : p && !routeOK(p) ? button('account:'+p.ref,'核对出口','net','chip') : !data.accounts.length ? button('connect','添加账号','add','chip') : !data.running ? button('serviceStart','启动服务','play','chip') : data.queue.paused ? button('tab3','检查调度','flow','chip') : !data.binding ? button('choose','选择账号','user','chip') : !p?.selectable ? button('tab1','核对账号','user','chip') : button('choose','更换账号','user','chip');
  return `<div class="keyHeader">${heading('API 密钥', '共 '+keys.length+' 个普通 Key，'+enabled+' 个已启用')}</div>
  <div class="card routeCard">
    ${section('接入地址',pill(route,tone))}
    <div class="urlBox"><code>${esc(url)}</code>${button('copy','复制','copy','chip')}</div>
    <div class="routeLine"><div><b>${esc(p ? liveName(p) : data.binding?'账号待检查':'待绑定账号')}</b><small>${!data.running ? '服务已停止' : data.online ? '服务在线' : '服务准备中'} · ${data.chat_mode === 'native' ? '多协议透传' : 'OpenAI 兼容'}</small></div>
    <div class="inlineTools">${next}${data.binding ? button('unbind','解绑',null,'redlink') : ''}</div></div>
    ${data.chat_mode === 'native' ? button('guide','多协议接入地址','link','secondary wide') : ''}
    ${conversationLink()}
    ${modelShelf(p)}
  </div>
  <div class="card keyShelf">${section('我的密钥',button('keyNew','创建 Key','key'))}
   ${keys.length ? keys.map(apiKeyRow).join('') : `<div class="keyEmpty">${ico('key')}<b>还没有密钥</b><p>点击「创建 Key」，选择名称和有效期。</p></div>`}
   <p class="tips">普通 Key 共用当前绑定账号。更换绑定后，所有普通 Key 随之切换。计数包含模型列表和聊天请求。</p>
  </div>
 <div class="card stack">${section('固定账号的会话 Key', pill(data.queue.sessions.length + ' 个专用 Key'))}
 <p>给一段长对话签发单独的 Key。若主账号发生变化，旧 Key 会拒绝转发，避免历史记录跟随到其他账号。</p>
 ${data.queue.sessions.map(s=>`<div class="ydSession">${item('key',s.name,s.ref===data.binding?'当前绑定可用':'已锁定',button('revoke:'+esc(s.id),'撤销',null,'chip'))}${modelLimitLink('modelSession:'+s.id,'session:'+s.id)}</div>`).join('')}
 ${button('issue', '新建会话 Key', 'add', 'secondary wide')}</div>
  <div class="card list">
    ${jump('guide','info','接入 Tavo 或其他客户端','复制基础地址和 Key，查看模型与请求格式')}
    ${jump('tab3','flow','任务调度','查看转发状态和等待队列')}
    ${data.model_policy ? jump('modelMaster','token','旧版密钥的模型权限','设置旧版接入密钥可以查看和调用的模型') : ''}
    ${jump('legacy','shield','旧版接入密钥',data.legacy_enabled ? '仍可使用，迁移客户端后建议关闭' : '已关闭，内部服务不受影响',pill(data.legacy_enabled?'兼容中':'已关闭',data.legacy_enabled?'warn':''))}
  </div>`;
}
function keyNew() {
  modal('创建 API Key', `${field('keyName','密钥名称','',24,'例如　Tavo 手机端')}
    ${select('keyDays','有效期',[[7,'7 天'],[30,'30 天'],[90,'90 天'],[365,'365 天'],[0,'长期有效']],30)}
    ${scopeEditor()}
    <p>${SAMPLE?'演示仅生成无效示例。':'完整 Key 只显示一次，请立即保存。'}${!data.binding?'可先创建，绑定账号后才能调用。':'使用当前绑定，不能登录管理页面。'}</p>
    ${button('keyIssue','生成 Key','key','primary wide')}`);
  if ($('#ydScope')) reviewScope();
}
function confirmAction(title, message, action, label, danger=true) {
  modal(title, `<p>${esc(message)}</p>${button(action,label,null,(danger?'danger':'primary')+' wide')}${button('close','取消',null,'secondary wide')}`);
}

function networkPage() {
  const a = data.net;
  return (
    heading('网络', '上方设置 Gemini 出口。下方监测列表只用于线路诊断。') + egressLink() +
    `<div class="card stack">${section('定时检测', pill(a.enabled ? '每 5 分钟' : '已关闭', a.enabled ? 'good' : ''))}
 <p>通过 Cloudflare HTTPS 检测出口与耗时，显示诊断站点观察到的 IP 和地区代码。上游实际出口可能不同。</p>
 <div class="flex">${button('nettoggle', a.enabled ? '暂停检测' : '开启检测', a.enabled ? 'pause' : 'play', a.enabled ? 'secondary' : 'primary')}${button('newnet', '新增监测', 'add', 'secondary')}</div></div>
 <div class="linesGrid">${a.profiles.map(linkCard).join('')}</div>
 <p class="tips">过去 24 小时按小时汇总。蓝绿色为连通，金色代表该时段有失败，空缺为未采样。耗时包含完整 HTTPS 检测过程。</p>`
  );
}
function spark(h) {
  const times = Array(24).fill(null),
    now = Date.now() / 1000;
  h.forEach((a) => {
    const i = 23 - Math.floor((now - a.at) / 3600);
    if (i >= 0 && i < 24) times[i] = a;
  });
  const max = Math.max(1, ...h.map((a) => a.ms || 0));
  return `<svg class="spark" viewBox="0 0 312 39" aria-label="24 小时监测耗时">${times
    .map((a, i) => {
      const height = a ? (a.ms ? Math.round((a.ms / max) * 25) + 7 : 16) : 3;
      return `<rect x="${i * 13 + 2}" y="${35 - height}" width="8" height="${height}" rx="2" fill="${a ? (a.ok ? '#7fdacc' : '#ffc695') : '#355069'}"/>`;
    })
    .join('')}</svg>`;
}
function linkCard(n) {
  let status = !data.net.enabled
    ? '监测暂停'
    : n.busy
      ? '检测中'
      : n.ok == null
        ? '待检测'
        : n.ok
          ? n.ms > 1200
            ? '较慢'
            : '连通'
          : '故障';
  return `<div class="card lineCard">
 ${section(esc(n.name), pill(status, !data.net.enabled ? '' : status === '连通' ? 'good' : n.ok === false ? 'fault' : 'warn'))}
 <div class="row"><small>${esc(n.kind)} · ${n.at ? longDate(n.at) : '尚未采样'}</small><b>${n.ms == null ? '—' : n.ms + ' ms'}</b></div>
 <code>${esc(n.ip || '暂无出口信息')} ${esc(n.region)}</code>
 ${n.error ? `<p class="warn">${esc(n.error)}</p>` : ''}
 ${spark(n.history)}
 <div class="row">${button('probe:' + n.id, '立即检查', 'refresh', 'link')}${n.id !== 'direct' ? button('rename:' + n.id, '编辑监测', 'more', 'chip') : '<small>云渡容器</small>'}</div></div>`;
}
function editLink(n) {
  if (!n && !data.net.choices.length)
    return modal(
      '登记运维线路',
      '<p>暂无可添加的已批准线路。在服务器安装目录查看 deploy/NETWORK.md，由管理员先登记获准连接，再从手机选择。不要在页面中输入代理密码。</p>' +
        button('close', '知道了', null, 'primary wide'),
    );
  modal(
    n ? '编辑监测' : '新增监测',
    `${
      n
        ? ''
        : select(
            'netid',
            '已登记的线路',
            data.net.choices.map((x) => [x.id, x.id + ' · ' + x.kind]),
          )
    }
 ${field('netname', '显示名称', n?.name, 32, '例  办公网络')}<p>只保存到监测列表，登录和聊天的连接设置保持原样。</p>
 ${button('setnet:' + (n?.id || ''), '保存', 'check', 'primary wide')}
 ${n ? button('delnet:' + n.id, '移除监测', null, 'danger wide') : ''}`,
  );
}
function scheduler() {
  const q = data.queue;
  return (
    heading('调度', '真实请求沿用指定账号。轮询实验使用独立的模拟数据。') +
    `<div class="card stack">${section('真实聊天队列', pill(...forwarding()))}
 <div class="lane"><span><b>${q.active}</b> 生成中</span><i></i>${Array.from({ length: 6 }, (_, i) => `<em class="${i < q.waiting ? 'lit' : ''}"></em>`).join('')}<span>${q.waiting} 等待</span></div>
 <p>${esc(qlabel[q.paused] || (data.binding ? '已指定 ' + liveName(active()) : '转发默认关闭'))}。最多 1 个请求生成，6 个排队等待，超过 30 秒返回错误，失败后不会自动重发。</p>
 <div class="flex">${button('tab8', '管理接入', 'link')}${button('pause', q.paused ? '检查并恢复' : '暂停转发', q.paused ? 'play' : 'pause', 'secondary')}</div></div>
 <div class="card list">${jump('tab8', 'key', '会话 Key', q.sessions.length+' 个会话 · 在密钥页管理')}</div>
 <div class="card stack">${section('轮询实验', pill('仅模拟', 'warn'))}
 <p>分配新会话时依次选择下一位模拟成员。后续每轮都留在同一成员，不会向 Google 发送内容。</p>
 <div class="flex">${select(
   'lsize',
   '成员数',
   [2, 3, 4, 5, 6].map((n) => [n, n + ' 个']),
   6,
 )}${select(
   'ljobs',
   '会话数',
   [5, 6, 11, 12, 24, 36].map((n) => [n, n + ' 个']),
   12,
 )}${select(
   'lturns',
   '每段轮数',
   [1, 2, 3, 4, 5, 6].map((n) => [n, n + ' 轮']),
   2,
 )}</div>
 ${button('trial', '运行轮询测试', 'play', 'primary wide')}</div>
 <div class="card list">${jump('tab7', 'eye', '请求透视', '检查消息角色、顺序与未发送原因')}</div>`
  );
}
function trialView(r) {
  const max = Math.max(...r.workers.map((x) => x.count));
  modal(
    '模拟轮询结果',
    `<p>${r.records.length} 个模拟请求 · ${r.workers.length} 个成员 · 外部请求 0 次</p>
 <div class="labChart">${r.workers.map((x) => `<div><code>${esc(x.name)}</code><svg viewBox="0 0 100 6"><rect width="100" height="6" fill="#233d51" rx="2"/><rect rx="2" width="${(100 * x.count) / max}" height="6" fill="#8de1d6"/></svg><b>${x.count}</b></div>`).join('')}</div>
 <div class="labRows">${r.records
   .filter((x) => x.turn === 1)
   .map(
     (x) =>
       `<div class="line"><span>会话 ${x.job}</span><small>${r.records.filter((n) => n.job === x.job).length} 轮</small><code>${esc(x.target)}</code></div>`,
   )
   .join('')}</div>
 ${button('close', '完成', null, 'primary wide')}`,
  );
}
// YunDu / Duck DNS. The wizard formats addresses locally and never accepts provider tokens.
function openDuckWizard() {
  const suffix = '.duckdns.org';
  const here = location.hostname.toLowerCase();
  const known = !SAMPLE && location.protocol === 'https:';
  const port = known ? location.port : '8443';
  const supported = !port || port === '8443';
  const entry = known && /^\d{1,3}(?:\.\d{1,3}){3}$/.test(here) ? here : '';
  const current = known && here.endsWith(suffix) ? here.slice(0, -suffix.length) : '';
  modal('免费子域名', `
    <div id="ydHost">
      <p class="ydDnsLead">在 Duck DNS 免费领一个名字，无需自有域名。</p>
      <label for="ydLabel">选择前缀</label>
      <div class="ydDnsName"><input id="ydLabel" aria-describedby="ydNameNote" placeholder="例如 yundu-demo"
        autocomplete="off" spellcheck="false" autocapitalize="off" autocorrect="off" inputmode="url"><span>.duckdns.org</span></div>
      <p class="ydDnsNote" id="ydNameNote" role="status"></p>
      <div id="ydPreview" hidden>
        <p class="ydDnsTag" id="ydDnsFlag"></p>
        <dl>
          <dt>网页控制台</dt><dd id="ydWeb"></dd>
          <dt>Tavo Base URL</dt><dd id="ydAPI"></dd>
        </dl>
      </div>
      <div id="ydSteps">
        <p><b>1</b> 登录 <a rel="noopener noreferrer" target="_blank" href="https://www.duckdns.org/">Duck DNS 官网 ↗</a>，填写前缀并点 <strong>add domain</strong>。若被占用，请换个名字。</p>
        <p><b>2</b> 在 <strong>current ip</strong> 填服务器公网 IPv4，点 <strong>update ip</strong>。不要填手机或代理 IP。</p>
        <p id="ydServerIP" class="ydDnsNote"></p>
        <p><b>3</b> 让服务器 Codex 执行指令。等 HTTPS 验收通过后再换网址。无需提供 Token。</p>
        <label class="ydOwn"><input type="checkbox" id="ydOwn" disabled><span>我已领取这个子域名，并核对过它指向我的服务器。</span></label>
        <button class="primary wide" type="button" id="ydCopy" disabled>复制服务器 Codex 指令</button>
        <p id="ydCopyState" class="ydDnsNote" role="status"></p>
        <details id="ydPlan" hidden><summary>查看指令或长按复制</summary>
          <textarea aria-label="服务器 Codex 指令" rows="7" readonly id="ydCommand"></textarea>
        </details>
      </div>
    </div>`);
  const input = $('#ydLabel'), own = $('#ydOwn'), copy = $('#ydCopy'), plan = $('#ydPlan');
  const command = $('#ydCommand'), result = $('#ydCopyState');
  $('#ydServerIP').textContent = entry ?
    '当前入口 IP 为 ' + entry + '，请与腾讯云实例详情核对。' :
    '可在腾讯云「实例详情」查看公网 IPv4。';
  function makePlan(host) {
    const target = 'https://' + host + (port ? ':' + port : '');
    return [
      '请在现有云渡统一站执行免费子域名迁移，目标是 ' + target + '。我已领取 ' + host + '。沿用现有端口、账号数据、Key 和代理设置，不更改其他域名或 DNS，不索取 Duck DNS Token。',
      '1. 先定位实际运行的 Compose 实例，核对对外端口、证书挂载和自定义配置。与入口不符则先说明。确认有可用回滚路径，保留旧入口、旧证书及独立续期机制直至验收。禁止打印密钥、环境变量、账户或日志正文。',
      '2. 核对权威和公网 A 记录只指向此服务器实际公网 IPv4，检查 AAAA，排除手机 IP 及代理出口。若有 deploy/domain.py，运行 dns 子命令并显式指定 --domain ' + host + ' 及 --ip 实际公网IPv4，不使用示例默认值。未就绪就保留原站。',
      '3. 优先复用匹配的有效证书。否则核对签发授权与 ACME 账户，使用独立的证书名称和续期钩子。HTTP-01 仅经 TCP 80，优先用已有 webroot，空闲才能 standalone，先 dry-run。缺少授权先说明。严格校验证书链、域名和私钥匹配，禁止关闭 TLS 校验。不要覆盖 IP 证书。',
      '4. 按当前版本部署说明先备份并生成隔离候选。domain.py 的 cert 和 stage 均显式传 --domain ' + host + '，stage 使用 --port ' + (port || '443') + '。保留现场定制与限流，精确同步 Host、ORIGIN、CSP、WSS、登录和证书挂载，无跨域通配。不允许两个管理入口并行。确认没有活动生成与登录任务后，只切换必要服务，保留全部持久卷。',
      '5. 验收 Nginx 语法、可信 HTTPS、/nebula/、匿名管理和 /v1 鉴权、授权窗口同源检查、自动续期及证书部署重载。失败恢复原配置并验证旧入口，确认保留升级后的粘贴功能。成功再报告 ' + target + '/nebula/ 和 ' + target + '/v1。列明手机端待验事项，不得以本机回环冒充公网验收。'
    ].join('\n');
  }
  function update() {
    const name = input.value.trim().toLowerCase().replace(/\.duckdns\.org\.?$/, '');
    const ok = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(name);
    const host = name + suffix;
    if (ok && input.value.trim().toLowerCase().replace(/\.$/, '') === host)
      input.value = name;
    const active = ok && known && here === host;
    const target = 'https://' + host + (port ? ':' + port : '');
    $('#ydNameNote').textContent = !supported ? '当前端口需要单独核对，请先保留原入口。' :
      !input.value.trim() ? '只填前缀，也可以粘贴完整的 Duck DNS 域名。' :
      !ok ? '请填 1 至 63 位英文、数字或中间的短横线，不含协议、端口或路径。' :
      active ? '当前浏览器正通过这个地址访问云渡。' : '可用性以 Duck DNS 官网为准。预览不会修改服务器。';
    input.setAttribute('aria-invalid',String(!!input.value.trim() && !ok));
    $('#ydPreview').hidden = !ok;
    $('#ydDnsFlag').textContent = active ? '当前访问地址' : '地址预览 · 尚未切换';
    $('#ydWeb').textContent = ok ? target + '/nebula/' : '';
    $('#ydAPI').textContent = ok ? target + '/v1' : '';
    $('#ydSteps').hidden = active;
    own.checked = false;
    own.disabled = !ok || !known || !supported || active;
    copy.disabled = true;
    plan.hidden = true;
    plan.open = false;
    command.value = '';
    result.textContent = !known ? '离线预览不会生成部署指令。' : '';
  }
  input.addEventListener('input',update);
  own.onchange = () => {
    const name = input.value.trim().toLowerCase().replace(/\.duckdns\.org\.?$/, '');
    if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(name)) return update();
    const confirmed = own.checked && !own.disabled;
    plan.hidden = copy.disabled = !confirmed;
    command.value = confirmed ? makePlan(name + suffix) : '';
    result.textContent = '';
  };
  copy.onclick = async event => {
    event.stopPropagation();
    if (!own.checked || !command.value || copy.disabled) return;
    const text = command.value;
    try {
      await navigator.clipboard.writeText(text);
      if (command.value === text) result.textContent = '已复制。请到服务器 Codex 执行。';
    } catch {
      if (command.value !== text) return;
      plan.open = true;
      command.focus();
      command.select();
      result.textContent = '请长按下方文字复制。';
    }
  };
  input.value = current;
  update();
}

function my() {
  return (
    heading('我的', '云渡 V3.3.0　·　私人控制台') + egressLink() +
    `<div class="card list">${jump('tab8', 'key', '密钥与接入', data.binding ? '已指定 ' + liveName(active()) : '当前未绑定')}
 ${jump('tab7', 'eye', '请求透视', data.traces.length + ' 条结构记录')}
 ${jump('tab6', 'chart', '用量统计', '过去 24 小时的请求与耗时')}
 ${jump('tab5', 'bell', '消息中心', '系统、账号和连接异常', news().length ? pill(news().length + ' 条', 'warn') : '')}</div>
 <div class="card list">${jump('duckWizard','link','免费子域名','用 Duck DNS 设置云渡与 Tavo 地址')}
 ${jump('devices', 'home', '网页与主屏幕', '查看地址、添加到主屏幕与同步说明')}
 ${jump('tab2','net','网络监控','检查线路状态与过去 24 小时的记录')}
 ${jump('replayDawn','play','重播启动动画','星海渡舟')}
 ${jump('privacy', 'shield', '数据与隐私', '采样范围、存储和清除')}
 ${jump('logout', 'me', '退出管理员', '不影响已保存的 Google 账号和绑定')}</div>
 <p class="tips">生成服务版本　${esc(data.version || '未报告')}<br>云渡服务　${esc(data.release || "未报告")}<br>控制台　3.3.0</p>`
  );
}
function alerts() {
  const m = data.mail;
  return (
    heading('消息中心', '故障发生时记录一次，恢复后保留记录。标为已读不会解除异常。') +
    `<div class="card list">${jump('notify', 'bell', '浏览器提醒', SAMPLE ? '离线预览不申请权限' : notificationState())}
 ${jump('mail', 'shield', '邮件告警', m.status === 'invalid' ? '配置异常' : m.enabled ? { ready: '已启用', sent: '已发送', error: '发送异常', invalid: '配置异常' }[m.status] || '待检查' : '未启用')}</div>
 <div class="card">${section('最近事件', button('read:0', '全部已读', 'check', 'link'))}
 ${
   data.events
     .map(
       (e) => `<div class="incident"><div class="row"><strong>${esc(e.title)}</strong>
 ${pill(e.active ? (e.severity === 'critical' ? '严重' : '提醒') : '已恢复', e.active ? (e.severity === 'critical' ? 'fault' : 'warn') : 'good')}</div>
 <p>${esc(e.detail)}</p><div class="row"><small>${longDate(e.at)}${e.recovered_at ? ' · 已恢复 ' + longDate(e.recovered_at) : ''}</small>
 ${e.acknowledged ? '<small>已读</small>' : button('read:' + e.id, '标为已读', null, 'chip')}</div></div>`,
     )
     .join('') || empty('没有新的异常记录')
 }</div>`
  );
}
function wantsNotifications() {
  try {
    return localStorage.getItem('yd.notify') === 'yes';
  } catch {
    return false;
  }
}
function notificationState() {
  if (!('Notification' in window)) return '浏览器暂不支持';
  return Notification.permission === 'granted' && wantsNotifications()
    ? '已启用 · 页面运行时有效'
    : Notification.permission === 'denied'
      ? '系统已禁止，请检查浏览器设置'
      : '未启用 · 轻点申请';
}
function tell() {
  if (SAMPLE || !data) return;
  for (const item of news()) {
    const ident = item.id + item.at;
    if (notifyIDs.has(ident)) continue;
    notifyIDs.add(ident);
    if (wantsNotifications() && window.Notification?.permission === 'granted') {
      try {
        new Notification('云渡 · 新的异常提醒', { body: '请在消息中心查看详情。', tag: 'yundu-health' });
      } catch {
        toast('此浏览器仅能显示站内提醒');
      }
    }
  }
}

const why = {
  ok: '完成',
  message_order: '消息顺序不受支持',
  user_must_be_last: '末条为助手预填',
  unsupported_parameter: '包含不支持的参数',
  plain_text_only: '正文不是纯文本或含边界空白',
  message_fields: '消息字段超出范围',
  paused: '调度暂停',
  stream_incomplete: '流缺少结束标记',
  stream_error: '流式连接中断',
  timeout: '上游响应超时',
  upstream_busy: '上游繁忙',
  upstream_headers_timeout: '等待上游响应头超时',
  stream_idle_timeout: '上游数据长时间中断',
  first_text_timeout: '等待首段正文超时',
  client_disconnect: '客户端断开',
  queued_timeout: '排队超时',
  binding_changed: '绑定已变更',
  duplicate: '重复提交已拦截',
  pending: '处理中',
  invalid_model: '模型标识不受支持',
  model_forbidden: '此密钥未获授权或模型已改名，请刷新模型列表。',
  model_stale: '模型或思考配置已更改，请刷新后重试。',
  context_id: '会话标识缺失、重复或格式无效。',context_limit: '上下文超限，请携带压缩后的历史。',
  context_changed: '对话已更新或清空，请刷新后重试。',context_missing: '续接记录已失效，请携带完整历史。',
  memory_protection: '内存保护',
  queue_full: '队列已满',
};
const statusText = (t) =>
  !t.status ? '处理中' : t.status === 200 ? '完成' : t.sent ? '未完成' : '未发出';
const roles = ['system', 'user', 'assistant', 'developer', 'tool', 'other'];
function traceHint(t) {
  if (t.sent && /^studio_[0-9]+$/.test(t.reason)) return '上游返回 ' + t.status + '，请求已通过云渡检查。';
  if (t.status >= 400 && t.status !== 422 && why[t.reason]) return why[t.reason];
  if (t.reason === 'unsupported_parameter' && !t.parameter_note)
    return '此记录未保存字段信息。请确认已启用 Tavo 兼容，再检查一条新请求。';
  if (!t.sent && t.status !== 422 && t.status) return why[t.reason] || t.reason;
  return t.parameter_note || t.flags.slice(0, 3).join(' · ') || why[t.reason] || t.reason;
}
const phaseNames = {
  check:'检查请求', queue:'排队中', egress:'核对住宅出口', upstream:'等待上游响应',
  body:'接收普通响应', first:'等待首段正文', stream:'接收回复', done:'已完成', error:'未完成',
};
const phaseName = key => typeof phaseNames[key] === 'string' ? phaseNames[key] : '处理中';
const natural = v => Number.isSafeInteger(v) && v >= 0 ? v : null;
function phaseReport(t, brief = false) {
  const p = t.progress;
  if (t.local || !p || typeof p !== 'object') return '';
  const live = !t.status, label = p.stage === 'first' && !t.stream ? '接收普通响应' : phaseName(p.stage);
  const ms = key => delay(natural(p[key]));
  const parts = natural(p.parts) ?? 0;
  const slow = live && (parts ? natural(p.stale_ms) : natural(p.elapsed_ms)) >= 15000;
  const busy = p.stage === 'stream' && parts > 0 ? '已发出 ' + parts + ' 段正文' : label;
  const state = live ? busy : t.status === 422 && !t.sent ? '请求校验失败'
    : p.failed_at ? '中断于' + phaseName(p.failed_at) : label;
  const tag = slow ? 'warn' : t.status >= 400 ? 'fault' : 'good';
  if (brief) return live
    ? `<small>${esc(state)}${t.stream ? ' · 心跳 ' + (natural(p.beats) ?? 0) + ' 次' : ''}</small>`
    : '';
  let tip = '';
  if (slow) {
    tip = {
      queue:'等待上一条请求结束。可在「调度」查看正在生成的任务。',
      egress:'仍在核对出口。可查看绑定线路的检测状态，勿重复提交。',
      upstream:'上游尚未返回响应头。请等待，避免重复消耗额度。',
      body:'上游返回了普通响应，回复可能在生成结束后一次显示。',
      first:t.stream ? '上游已建立响应。思考、工具事件和心跳均不计为正文。' : '软件发出的是普通请求，回复可能在生成结束后一次显示。',
      stream:'上游数据已停顿，请等待此请求结束再决定是否重试。',
    }[p.stage] || '请求仍在进行，请勿重复提交。';
  } else if (!live) {
    tip = {
      upstream_headers_timeout:'查看上游服务和绑定线路是否可用。请求可能已到达模型，请核对用量。',
      stream_idle_timeout:'上游未继续发送数据。已收到的部分可能不完整，请核对后再决定是否重试。',
      first_text_timeout:'未及时收到正文。请用短对话对照，检查上游的思考和整段回复设置。',
      queued_timeout:'请求等待超过 30 秒。待前一条任务结束后再发送。',
    }[t.reason] || '';
  }
  const probe = p.cached === true ? '出口复检 · 复用' : p.cached === false ? '出口复检 · 实测' : '核对出口';
  return `<div class="row"><b>${live ? '实时进度' : '耗时明细'}</b>${pill(state,tag)}</div>
    ${tip ? '<p class="warn">'+esc(tip)+'</p>' : ''}
    <div class="traceBox">
      ${nameVal(live?'已用时间':'总用时',ms('elapsed_ms'))}
      ${live ? nameVal('当前阶段',ms('stage_ms')) : ''}
      ${nameVal('排队',ms('queue_ms'))}
      ${nameVal(probe,ms('egress_ms'))}
      ${nameVal('上游响应头',ms('header_ms'))}
      ${t.stream ? nameVal('上游首个事件',ms('event_ms'))+nameVal('上游首段正文',ms('text_ms')) : ''}
      ${live && t.stream ? nameVal('首段正文发出',ms('first_ms'))+nameVal('事件 / 正文段',(natural(p.events)??0)+' / '+parts) : ''}
      ${t.stream ? nameVal('云渡心跳',(natural(p.beats)??0)+' 次') : ''}
    </div>
    <p class="tips">上游耗时都从云渡转发时算起，互不相加。${t.stream ? '心跳仅用于保持连接。' : ''}${live ? '页面会自动更新。' : ''}</p>`;
}
function streamReport(t, brief = false) {
  const d = t.delivery;
  if (t.local || !d || typeof d !== 'object') return '';
  const label = ({sse:'SSE',array:'JSON 数组',json:'JSON'})[d.format];
  const format = typeof label === 'string' ? label : '未确认';
  const states = {
    no_stream:['未请求流式','在软件端打开流式输出。若用了多个预设或插件，请确认最终请求仍开启流式。'],
    json_reply:['返回普通 JSON','请求已开启流式，上游却返回了普通 JSON。请核对接口和上游配置。'],
    no_text:['未见正文','思考、工具调用和结束信号不计入正文段数。'],
    single:['仅一段正文','云渡只识别到一段正文。若长回复也如此，请检查上游是否整段返回。'],
    burst:['多段集中发出','首末段间隔不足 100 毫秒。若长回复反复如此，请检查上游是否集中交付数据。'],
    incremental:['分段发出','若软件仍整段显示，请先运行流式自测，再检查客户端的解析和显示设置。'],
    error:['传输未完成','请查看下方的处理结果，确认请求是否中断。'],
  };
  const [state, hint] = Object.prototype.hasOwnProperty.call(states,d.state) ? states[d.state] : ['尚无结论','暂时没有足够的传输数据。'];
  const parts = natural(d.parts);
  if (brief) return `<small>${esc(state)} · ${esc(format)}${parts == null ? '' : ' · 正文 ' + parts + ' 段'}</small>`;
  const gap = parts > 1 && natural(d.first_ms) != null && natural(d.last_ms) != null ? natural(d.last_ms-d.first_ms) : null;
  const next = d.state === 'incremental' && gap >= 1000 && natural(d.first_ms) >= 15000
    ? '首段等待较久，之后正文持续发出。请比较排队、出口和上游首段耗时。'
    : d.state === 'incremental' && gap >= 1000
      ? '云渡已分段发出。若 Tavo 最后才显示，请做流式自测，再用无插件新对话对照。'
      : hint;
  return `<div class="row"><b>流式诊断</b>${pill(state,d.state === 'incremental' ? 'good' : 'warn')}</div>
    <div class="traceBox">
      ${nameVal('客户端请求', d.requested === true ? '流式' : d.requested === false ? '普通' : '未确认')}
      ${nameVal('上游响应',format)}
      ${nameVal('数据事件 / 正文段', (natural(d.events) ?? '—')+' / '+(parts ?? '—'))}
      ${nameVal('首段正文发出',delay(natural(d.first_ms)))}
      ${nameVal('末段正文发出',delay(natural(d.last_ms)))}
      ${gap != null ? nameVal('首末段间隔',delay(gap)) : ''}
    </div><p class="tips">${esc(next)} 首末段时间从云渡收到请求算起，不代表手机收到的时间。</p>`;
}

let activeProbe = null;
function stopProbe() {
  activeProbe?.abort();
  activeProbe = null;
}
async function streamProbe() {
  if (SAMPLE) return toast('演示模式不发送测试请求。');
  modal('流式自测', `<p>云渡每隔约半秒发送一段测试数据，共 5 段。只测云渡到当前浏览器，不调用模型，也不测试聊天软件。</p>
    <div class="row"><b>浏览器收到时间</b><span id="probeCount">${pill('连接中')}</span></div>
    <div class="traceBox" id="probeRows">${[1,2,3,4,5].map(i=>nameVal('第 '+i+' 段','等待中')).join('')}</div>
    <p class="tips" role="status" id="probeStatus">从点击开始计时，请保持此页打开。</p>
    <div id="probeActions">${button('close','取消自测',null,'secondary wide')}</div>`);
  const ctrl = activeProbe = new AbortController();
  const timeout = setTimeout(() => ctrl.abort(), 10000);
  const times = [], started = performance.now(), decoder = new TextDecoder();
  const alive = () => activeProbe === ctrl && pop.open && $('#probeStatus');
  function finish(text, state, tone) {
    if (!alive()) return;
    $('#probeStatus').textContent = text;
    $('#probeCount').innerHTML = pill(state, tone);
    $('#probeActions').innerHTML = button('streamTest','重新测试','refresh','secondary wide');
  }
  let reader;
  try {
    const response = await fetch('/api/nebula/stream-test', {
      method:'GET', credentials:'same-origin', cache:'no-store', redirect:'error',
      headers:{'X-Yundu':'1', Accept:'text/event-stream'}, signal:ctrl.signal,
    });
    if (!response.ok) throw Error(String(response.status));
    if (response.headers.get('content-type')?.split(';')[0].trim() !== 'text/event-stream' ||
        !response.body?.getReader) throw Error('format');
    reader = response.body.getReader();
    let pending = '', total = 0;
    while (alive()) {
      const {done, value} = await reader.read();
      if (!alive()) return;
      if (done || (total += value.byteLength) > 8192) throw Error('format');
      const now = Math.round(performance.now() - started);
      const blocks = (pending + decoder.decode(value,{stream:true})).split(/\r?\n\r?\n/);
      pending = blocks.pop();
      for (const block of blocks) {
        const line = block.split(/\r?\n/).find(s => s.startsWith('data:'));
        if (!line) continue;
        const raw = line.slice(5).trim();
        if (raw === '[DONE]') {
          if (times.length !== 5) throw Error('format');
          const span = times[4] - times[0];
          const groups = times.filter((t,i) => !i || t-times[i-1] >= 100).length;
          const headline = '首末段相隔 '+delay(span)+'。';
          if (groups === 5) finish(headline+'浏览器分段收到了数据。请对照实际请求的流式诊断。','逐段到达','good');
          else if (groups === 1) finish(headline+'数据集中到达，请检查反代缓冲、压缩和网络环境。','集中到达','warn');
          else finish(headline+'部分数据一起到达。请保持浏览器在前台，换网络复测。','部分集中','warn');
          return;
        }
        if (times.length >= 5 || JSON.parse(raw)?.i !== times.length + 1) throw Error('format');
        times.push(now);
        $('#probeRows').querySelectorAll('b')[times.length-1].textContent = delay(now);
        $('#probeCount').innerHTML = pill(times.length+' / 5','good');
      }
    }
  } catch (exc) {
    const message = ctrl.signal.aborted ? '自测超过 10 秒，请检查连接后再试。' :
      exc.message === '401' ? '登录已过期，请重新登录。' :
      exc.message === '404' ? '未找到自测接口，请确认网关已更新。' :
      '未收到完整测试数据，请检查连接、网关和反向代理配置。';
    finish(message,'未完成','warn');
  } finally {
    clearTimeout(timeout);
    if (activeProbe === ctrl) activeProbe = null;
    ctrl.abort();
    reader?.cancel().catch(()=>{});
  }
}
function traceItems() {
  const list = data.traces.filter(
    (t) =>
      traceFilter === 'all' ||
      (traceFilter === 'bad' && t.status >= 400) ||
      (traceFilter === 'exact' && t.exact) ||
      (traceFilter === 'risk' && t.flags.length),
  );
  return `<div class="card list">${
   list
     .slice(0, peekCount)
     .map(
       (t) => `<button class="trace" data-do="trace:${esc(t.id)}">
 <div class="row"><b>${t.total} 条消息 · ${t.stream ? '流式' : '普通'}</b>${pill((t.status || '…') + ' ' + statusText(t), t.status === 200 ? 'good' : t.status ? 'warn' : '')}</div>
 <small>${longDate(t.at)}　${t.chars.toLocaleString()} 字符　${delay(t.status ? t.elapsed_ms : natural(t.progress?.elapsed_ms))}</small>
 ${phaseReport(t, true)}${streamReport(t, true)}
 <div class="route"><span>S　${t.counts.system}</span><span>U　${t.counts.user}</span><span>A　${t.counts.assistant}</span>${ico('right')}</div>
 <span class="${t.status >= 400 || t.flags.length ? 'warn' : 'sub'}">${esc(!t.status && natural(t.progress?.elapsed_ms)>=15000 && !t.progress?.parts ? '已等待 15 秒以上，轻点查看耗时' : traceHint(t))}</span></button>`,
     )
     .join('') || empty('当前筛选条件下没有记录')
 }
 ${list.length > peekCount ? button('moretrace', '显示更多', null, 'link wide') : ''}</div>
 <p class="tips">S 为系统，U 为用户，A 为助手。字节检查比较云渡接收和交给上游服务 HTTP 客户端的正文，无法确认 Google 最终收到的结构。</p>
 ${data.traces.length ? button('clear', '清空透视记录', null, 'link wide') : ''}`;
}
function tracePage() {
  return (
    heading('请求透视', (data.chat_mode === 'native' ? '原生多协议已启用 · 3.3.0' : data.chat_mode === 'tavo' ? 'Tavo 兼容已启用 · R3' : data.chat_mode === 'strict' ? '严格模式 · R3' : '当前网关未报告兼容模式') + '。保留最近 120 条请求结构。正文、密钥和回复不会写入透视记录。') +
    `<div class="card inspectIntro"><div class="row"><b>${ico('eye')} 结构自检</b>${pill('离线运行', 'good')}</div><p>用一段 Tavo 请求检查系统指令、助手预填和停止词。内容只在当前页面分析。</p><div class="flex">${button('example', '看注入示例', 'wave', 'secondary')}${button('analyze', '检查 JSON', 'eye')}</div></div>
 <div class="card list">${jump('streamTest','wave','流式自测','看 5 段测试数据能否逐段到达浏览器')}</div>
 <div class="filters">${[
   ['all', '全部'],
   ['bad', '异常'],
   ['risk', '风险标记'],
   ['exact', '字节一致'],
 ]
   .map(([k, n]) => button('filt:' + k, n, null, 'chip ' + (k === traceFilter ? 'chosen' : '')))
   .join('')}</div>
 <small class="sub" id="traceNotice"></small>
 <div id="traceItems">${traceItems()}</div>`
  );
}
// Separate, read-only telemetry. Do not fetch Studio accounts or usage at this cadence.
let traceTimer, traceRequest;
function stopTraceWatch() {
  clearTimeout(traceTimer);
  traceRequest?.abort();
  traceRequest = null;
}
function inspectorVisible() {
  return !SAMPLE && !document.hidden && tab === 7 && !!data && !locked;
}
function watchTraces(wait) {
  clearTimeout(traceTimer);
  if (!inspectorVisible() || pending || traceRequest) return;
  const active = data.traces.some(t => !t.status && t.progress);
  traceTimer = setTimeout(pollTraces, wait ?? (active ? 2000 : 5000));
}
function updateTraceModal(notice = '') {
  const box = $('#traceSummary');
  if (!pop.open || !box) return;
  const row = data.traces.find(t => t.id === box.dataset.id);
  if (!row) {
    box.textContent = '记录已清除或移出最近列表。';
    return;
  }
  if (box.dataset.finished === '1') return;
  box.innerHTML = (notice ? '<p class="warn">'+esc(notice)+'</p>' : '') + traceSummary(row);
  if (row.status) box.dataset.finished = '1';
}
function updateTraceRows() {
  const box = $('#traceItems'), next = document.createElement('template');
  if (!box) return;
  next.innerHTML = traceItems();
  const oldRows = box.querySelectorAll('button');
  const newRows = next.content.querySelectorAll('button');
  if (oldRows.length !== newRows.length || Array.from(oldRows).some((row,i) =>
       row.dataset.do !== newRows[i].dataset.do)) {
    box.replaceChildren(next.content);
    return;
  }
  // Updating a timer must not unmount the button being touched or focused.
  oldRows.forEach((row,i) => {
    if (row.innerHTML !== newRows[i].innerHTML) row.replaceChildren(...newRows[i].childNodes);
  });
}
async function pollTraces() {
  if (!inspectorVisible() || pending || traceRequest) return;
  const ctrl = traceRequest = new AbortController();
  let retry;
  try {
    const snapshot = await request('/api/nebula/summary?traces=1',undefined,ctrl);
    if (ctrl !== traceRequest || !inspectorVisible()) return;
    if (!Array.isArray(snapshot.traces)) throw Error('schema');
    data.traces = snapshot.traces;
    $('#traceNotice').textContent = '';
    updateTraceRows();
    updateTraceModal();
  } catch (e) {
    if (ctrl !== traceRequest || !inspectorVisible()) return;
    if (e.message === '401' || e.message === '403') {
      clearTimeout(timer);
      wipe();
      locked = true;
      network('待登录','warn');
      render();
      return;
    }
    const notice = '进度更新延迟，暂时保留上次结果。';
    $('#traceNotice').textContent = notice;
    updateTraceModal(notice);
    retry = 5000;
  } finally {
    if (ctrl === traceRequest) {
      traceRequest = null;
      watchTraces(retry);
    }
  }
}
function traceSummary(t) {
  const local = t.local;
  const traceAccount = local ? '' : data.accounts.find((a) => a.ref === t.account);
  const metadata = local
    ? nameVal('格式预检', t.flags.length ? '请检查下方标记' : '未见常见问题')
    : nameVal('请求编号', t.id) +
      nameVal(
        '指定账号',
        traceAccount
          ? liveName(traceAccount) + ' · ' + traceAccount.ref.slice(0, 5).toUpperCase()
          : '未关联',
      ) +
      nameVal('接收时间', longDate(t.at)) +
      nameVal('处理用时', t.status ? delay(t.elapsed_ms) : '处理中');
  return ` ${!local && t.sent && /^studio_[0-9]+$/.test(t.reason) ? `<p class="warn">${esc(traceHint(t))}</p>` : ''}
 ${phaseReport(t)}
 ${streamReport(t)}
 <div class="traceBox">${nameVal('入口顺序', t.total + ' 条 · ' + (local ? '本机输入' : t.bytes + ' B'))}
 ${local ? '' : nameVal('云渡发出前', t.exact === true ? '原字节一致' : t.exact === false ? '存在变化' : '未发送') + nameVal('处理结果', (t.status || '…') + ' · ' + (why[t.reason] || t.reason))}
 ${nameVal('Google 最终请求', local || !t.sent ? '无可核对数据' : '上游不可见')}${metadata}</div>
`;
}
function detail(t) {
  const local = t.local;
  let prev = 0;
  const cards = t.messages
    .map((m) => {
      const gap = m.index > prev + 1 ? `<p class="sub">中间省略 ${m.index - prev - 1} 条</p>` : '';
      prev = m.index;
      return (
        gap +
        `<div class="message ${m.role}"><div class="row"><b><small>#${m.index}</small> ${esc(m.role)}</b><small>${m.parts} 段 · ${m.chars} 字符</small></div>
   ${m.flags.length ? `<span class="warn">${esc(m.flags.join(' · '))}</span>` : ''}</div>`
      );
    })
    .join('');
  modal(
    local ? '本机结构分析' : '请求明细',
    `<div class="row">${pill(t.total + ' 条消息', 'good')}${pill(t.chars + ' 字符')}${pill(t.stop_count + ' 个停止词', t.stop_count ? 'warn' : '')}</div>
 ${!local && (t.parameter_note || t.reason === 'unsupported_parameter') ? `<p class="${t.status === 422 && !t.sent ? 'warn' : 'sub'}"><b>${t.status === 422 && !t.sent ? '入口拦截' : '参数处理'}</b>　${esc(t.parameter_note || traceHint(t))}</p>` : ''}
 ${local ? traceSummary(t) : `<div class="stack" id="traceSummary" data-id="${esc(t.id)}" data-finished="${t.status ? 1 : 0}">${traceSummary(t)}</div>`}
 ${t.flags.length ? `<p class="warn">${esc(t.flags.join(' · '))}</p>` : ''}
 <div class="traceRows">${cards || empty('没有可解析的 messages')}</div>
 ${t.predictions.length ? `<h3>上游适配风险推测</h3><p class="sub">根据字段推测，未经实际抓取验证。</p>${t.predictions.map((x) => `<p>· ${esc(x)}</p>`).join('')}` : '<p class="tips">没有观察到特定结构风险，不保证上游逐条保留。</p>'}
 ${button('close', '完成', null, 'primary wide')}`,
  );
}
const fixture = {
  model: 'gemini-demo',
  stream: true,
  messages: [
    { role: 'system', content: '沿用原有叙事视角。' },
    { role: 'system', content: '世界书 · 山间渡口' },
    { role: 'user', content: '过桥。' },
    { role: 'assistant', content: '桥上升起薄雾。' },
    { role: 'system', content: '第 50 楼记忆摘要' },
    { role: 'user', content: '推开小屋的门。' },
    { role: 'assistant', content: '<正文>' },
  ],
  stop: ['</正文>'],
};
function localReport(obj) {
  if (!obj || !Array.isArray(obj.messages)) throw Error('shape');
  const a = obj.messages,
    flags = new Set(),
    predictions = new Set(),
    counts = Object.fromEntries(roles.map((k) => [k, 0]));
  let chars = 0,
    prefix = true;
  const stop_count = typeof obj.stop === 'string' ? 1 : Array.isArray(obj.stop) ? obj.stop.length : 0;
  if ('stop' in obj) {
    if (stop_count) flags.add('停止词');
    else if (obj.stop != null && !Array.isArray(obj.stop)) flags.add('无效停止参数');
    if (stop_count) predictions.add('停止词可能使闭合标签和后续内容缺失。');
  }
  if (!a.length) flags.add('缺少消息');
  const model = typeof obj.model==='string' ? obj.model.replace(/^models\//,'') : '';
  if (data.model_policy?.models.length) {
    if (!data.model_policy.models.some(m=>m.enabled && (m.alias || m.id)===model)) flags.add('模型未开放或已改名');
  } else if (!(data.chat_mode==='native'?upstreamID:/^gemini-[a-z0-9.-]{1,80}$/).test(model)) {
    flags.add('模型标识不受支持');
  }
  if ('stream' in obj && typeof obj.stream !== 'boolean') flags.add('流式参数格式异常');
  if ('n' in obj && obj.n !== 1) flags.add('仅支持单个候选');
  if ('max_tokens' in obj && 'max_completion_tokens' in obj) flags.add(data.chat_mode === 'native' ? '两种上限将交给上游处理' : data.chat_mode === 'tavo' ? '优先使用 max_completion_tokens' : '重复设置输出上限');
  if (
    ['max_tokens', 'max_completion_tokens'].some(
      (k) => k in obj && (!Number.isInteger(obj[k]) || obj[k] <= 0 || obj[k] > 2147483647),
    )
  )
    flags.add('输出上限无效');
  if (
    ['temperature', 'top_p'].some(
      (k) => k in obj && (typeof obj[k] !== 'number' || obj[k] < 0 || obj[k] > (k === 'top_p' ? 1 : 2)),
    )
  )
    flags.add('采样参数异常');
  if (['tools', 'tool_choice', 'functions', 'function_call'].some((k) => k in obj))
    flags.add('工具参数');
  if (
    Object.keys(obj).some(
      (k) =>
        ![
          'model',
          'messages',
          'temperature',
          'top_p',
          'max_tokens',
          'max_completion_tokens',
          'stream',
          'n',
          'stop', 'stream_options', 'top_k', 'seed', 'parallel_tool_calls',
          'tools', 'tool_choice', 'functions', 'function_call', 'response_format',
          'reasoning', 'reasoning_effort', 'extra_body', 'modalities',
          'frequency_penalty', 'presence_penalty', 'logprobs', 'logit_bias', 'top_logprobs',
        ].includes(k),
    )
  )
    flags.add(data.chat_mode !== 'strict' ? '含扩展字段，处理结果见新请求' : '额外请求参数');
  const messages = [];
  let prev = '';
  a.forEach((m, i) => {
    const role = roles.includes(m?.role) ? m.role : 'other',
      arr = Array.isArray(m?.content) ? m.content : typeof m?.content === 'string' ? [m.content] : [];
    const segments = arr.map((p) =>
      typeof p === 'string'
        ? p
        : ['text', 'input_text', 'output_text'].includes(p?.type) && typeof p?.text === 'string'
          ? p.text
          : null,
    );
    const len = segments.reduce((n, part) => n + [...(part ?? '')].length, 0);
    const f = [];
    if (['system', 'developer'].includes(role)) {
      if (!prefix) {
        f.push('中途系统指令');
        predictions.add('中途系统指令可能转入用户消息。');
      } else if (i) {
        f.push('多条开头指令');
        predictions.add('开头的多条系统指令可能被合并。');
      }
      if (i === a.length - 1) f.push('末尾系统指令');
    } else {
      if (prefix && role === 'assistant') f.push('缺少前置用户消息');
      prefix = false;
    }
    if (role === 'assistant' && i === a.length - 1) {
      f.push('助手预填');
      predictions.add('助手预填可能被转换为续写提示。');
    }
    if (prev === role && ['user', 'assistant'].includes(role)) f.push('同角色相邻');
    if (['other', 'developer', 'tool'].includes(role)) f.push('扩展角色或未知角色');
    if (typeof m?.content !== 'string') f.push('非纯文本');
    if (segments.includes(null)) f.push('非文本或未知分段');
    if (segments.some((t) => t !== null && !t.trim())) f.push('空白文本');
    if (segments.some((t) => t?.trim() && t.trim() !== t)) f.push('首尾空白');
    if (segments.some((t) => t !== null && /[\uD800-\uDFFF]/u.test(t))) f.push('异常字符');
    if (
      m &&
      typeof m === 'object' &&
      Object.keys(m).some((k) => !['role', 'content', 'name'].includes(k))
    )
      f.push('额外消息字段');
    if (m?.tool_calls !== undefined || m?.function_call !== undefined) f.push('工具调用');
    if (m?.name !== undefined) f.push('名称字段');
    prev = role;
    counts[role]++;
    chars += len;
    f.forEach((x) => flags.add(x));
    if (i < 120 || i >= a.length - 120)
      messages.push({ index: i + 1, role, flags: f, parts: arr.length, chars: len });
  });
  return {
    local: true,
    counts,
    total: a.length,
    chars,
    messages,
    stop_count,
    flags: [...flags],
    predictions: [...predictions],
  };
}
function accountLogin() {
  if (data.tasks.some((t) => t.state === 'running')) return resumeLogin();
  if (needsRoute()) {
    go(9); toast('请先配置并检测 Gemini 网络出口。'); return;
  }
  modal(
    '添加 Gemini 账号',
    `<p>${SAMPLE ? '当前为离线演示，所有步骤仅使用模拟数据。' : '云渡将在本页显示服务器上的 Google 登录画面。请核对登录来源和 Google 授权范围。'}</p>
 <div class="flex">${field('newnick', '账号备注', '', 24, '可选')}${field('newgroup', '分组', '', 16, '可选')}</div>
 ${routeSelect('launchRoute','本次授权和后续调用线路')}
 <p class="warn">已有账号请在账号资料点击「重新授权」。在新增窗口登录已存在的邮箱可能覆盖原绑定。</p>
 <div class="traceBox"><div class="row"><b>登录前检查</b>${pill(data.metrics.protected ? '内存保护' : '管理员已登录', data.metrics.protected ? 'warn' : 'good')}</div>
 <p class="tips">${allRoutes().length ? '开始授权前复检所选线路，出口异常时停止授权。' : data.egress?.active ? 'Gemini 登录和调用共用 '+esc(data.egress.kind.toUpperCase())+' 代理，最近诊断出口 '+esc(data.egress.exit_ip)+'。' : '开始时核对管理服务、内存与账号列表。'}下方运维诊断独立运行。</p>
 ${
   data.net.enabled && data.net.profiles.length > 1
     ? select(
         'beforeId',
         '仅查看最近诊断',
         data.net.profiles.map((p) => [p.id, p.name]),
         'direct',
       )
     : ''
 }
 ${button('before', '查看网络状态', 'net', 'link')}</div>
 <ol class="steps"><li>开始授权<small>停留在本页，等待画面加载。</small></li><li>完成 Google 验证<small>远程画面和输入经你的服务器处理。请审核可能的 Drive 权限。</small></li><li>确认新账号<small>备注只在你确认目标后保存。</small></li></ol>
 ${button('launch', SAMPLE ? '演示验证成功' : '开始站内授权', 'shield', 'primary wide')}`,
  );
}
function confirmIdentity() {
  if (!staged || !data || (!SAMPLE && !staged.verified)) return;
  const fresh = data.accounts.filter((a) => !staged.before.includes(a.ref));
  const all = SAMPLE && !fresh.length ? data.accounts : fresh;
  if (!all.length) return toast('请等待账号同步后再次确认');
  modal(
    '确认资料归属',
    `<p>请核对登录结果，再决定将备注和分组保存到哪个账号。不会自动开启中转。</p>
 ${select(
   'newref',
   '确认账号',
   all.map((a) => [a.ref, liveName(a) + ' · ' + a.tier]),
 )}
 ${field('nick', '账号备注', staged.nick)}${field('group', '分组', staged.group, 16)}
 ${button('applynick', '保存资料', 'check', 'primary wide')}${button('discard', '放弃备注', null, 'secondary wide')}`,
  );
}
function render(forceEgress = false) {
  if (data && tab === 9 && !forceEgress && window.YunduEgress.busy()) return;
  document.body.dataset.page = data ? String(tab) : 'gate';
  menu();
  $('#notice').textContent = err;
  $('#bell').hidden = !data;
  $('#bell').innerHTML = ico('bell') + (news().length ? '<i></i>' : '');
  if (!data) {
    if (locked && $('#adminForm')) return;
    main.innerHTML = `<div class="hero portal">${masthead}
      ${locked ? `<form id="adminForm">
        <label><span>管理员账号</span><input id="adminUser" autocomplete="username" autocorrect="off" autocapitalize="none" spellcheck="false" required maxlength="160" placeholder="请输入账号"></label>
        <label><span>管理密码</span><input id="adminPass" type="password" autocomplete="current-password" required maxlength="512" placeholder="请输入管理密码"></label>
        <button class="primary wide" data-do="signin" type="submit">${ico('shield')}登录云渡</button>
        <div role="alert" id="loginError"></div></form>` : `<div class="statusRow"><span class="withDot caution">${err ? '暂时无法连接' : '正在检查管理会话'}</span></div>${button('reload','重新连接','refresh')}`}
    </div>
    <div class="card onboarding">
      <div>${section('添加账号')}<p>先在「我的」设置 Gemini 网络出口，再到「账号」完成 Google 验证。</p></div>
      <div>${section('创建密钥')}<p>在「密钥」选择转发账号，创建 Key 并复制接入地址，即可配置客户端。</p></div>
      <div>${section('随时访问')}<p>手机和电脑打开同一地址。iPhone 可用 Safari 的分享菜单添加到主屏幕。</p></div>
    </div>`;
    $('#updated').textContent = '云渡 3.3.0 · 私人控制台';
    return;
  }
  if (tab === 1 && $('#accountList') && document.activeElement === $('#search')) {
    $('#accountList').innerHTML = accountList();
    main.querySelector('.taskShelf')?.remove();
    main.querySelector('.filters')?.insertAdjacentHTML('beforebegin',taskPanel());
    const connect = main.querySelector('[data-do="connect"]');
    if (connect) connect.innerHTML = ico('add') + (data.tasks.some(t => t.state==='running') ? '继续登录' : '添加账号');
  } else {
    const pos = tab === 3 ? ['lsize', 'ljobs', 'lturns'].map((k) => $('#' + k)?.value) : [];
    main.innerHTML =
      ([2,5,6,7,9].includes(tab) ? button('back', '返回', 'back', 'link') : '') +
      (staged && (SAMPLE || staged.verified) && [0, 1].includes(tab)
        ? button('confirmIdentity', '已完成验证？核对账号备注', 'user', 'chip wide')
        : '') +
      [overview, accounts, networkPage, scheduler, my, alerts, ledger, tracePage, access, () => window.YunduEgress.render(data.egress, data.accounts)][tab]();
    pos.forEach((v, i) => {
      if (v) $('#' + ['lsize', 'ljobs', 'lturns'][i]).value = v;
    });
  }
  $('#updated').textContent = SAMPLE
    ? '云渡 3.3.0 · 演示数据 · 不连接真实服务'
    : `${time(updated)} 已同步 · ${usage?.ok ? '用量 ' + time(ledgerAt) : '用量暂不可用'} · 云渡 3.3.0`;
}
function modal(title, body) {
  stopProbe();
  $('#panel').innerHTML =
    `<div class="section"><h2 id="title">${esc(title)}</h2><button id="close" data-do="close" aria-label="关闭">${ico('x')}</button></div><div class="stack dialog-content">${body}</div><div id="result" role="alert"></div>`;
  if (!pop.open) pop.showModal();
  pop.scrollTop = 0;
}

function resumeLogin(id) {
  const t = data.tasks.find(t => t.state==='running' && (!id || id===t.id));
  if (t?.view && window.YunduView?.open(t.view)) {
    watchingLogin = {view:t.view, ticket:t.ticket};
    if (pop.open) pop.close();
    return;
  }
  go(1);
  toast('任务暂时没有可用画面，请同步状态或取消后再试。');
}
let authStarting = false;
async function startView(name, body) {
  if (authStarting) return;
  if (data.tasks.some(t=>t.state==='running')) return resumeLogin();
  if (SAMPLE) return change(name, body, '已模拟完成验证');
  if (location.protocol !== 'https:' || !window.YunduView) throw Error('https');
  authStarting = true;
  try {
    const r = await op(name, body);
    if (!data || locked) return;
    sequence++;
    pending = false;
    if (pop.open) pop.close();
    go(1);
    watchingLogin = {view:r.view, ticket:r.ticket};
    if (staged && name === 'account_add') staged.ticket = r.ticket;
    if (!window.YunduView.open(r.view)) throw Error('view_unavailable');
    await syncNow(true);
  } catch (ex) {
    if (!watchingLogin && name === 'account_add') staged = null;
    if (ex.message === '401') throw ex;
    if (pop.open) pop.close();
    if (data) go(1);
    await syncNow(true);
    if (data?.tasks.some(t=>t.state==='running')) toast('发现进行中的任务，请点「继续」。');
    else throw ex;
  } finally {
    authStarting = false;
  }
}
async function launch() {
  const nick = $('#newnick').value.trim(),
    group = $('#newgroup').value.trim();
  if ([nick, group].some((x) => !/^[\p{L}\p{N} .·（）()_-]*$/u.test(x))) throw Error('name');
  if (data.metrics.protected) throw Error('protected');
  const route = $('#launchRoute')?.value;
  if (allRoutes().length && !liveRoutes().some(r => r.id === route)) throw Error('route_missing');
  staged = nick || group ? { nick, group, before: data.accounts.map((a) => a.ref) } : null;
  if (SAMPLE) {
    if (!data.accounts.some((a) => a.ref === 'demo1'))
      data.accounts.unshift({
        name: '演示账号 · 09A3B',
        ref: 'demo1', route, route_state:'ready',
        state: 'ready',
        tier: 'Pro',
        active: 0,
        models: 2, model_ids:['gemini-demo-pro','gemini-demo-flash'],
        selectable: true,
      });
    data.tasks = [{ kind: 'login', state: 'done', at: new Date().toISOString() }];
    pop.close();
    go(1);
    if (staged) confirmIdentity();
    else toast('已模拟完成，未登录真实账号');
    return;
  }
  await startView('account_add', route ? {route} : {});
}
function choose(target = data.binding) {
  const choices = data.accounts.filter((a) => a.selectable);
  if (!choices.length)
    return modal(
      '没有可绑定的账号',
      `<p>需要状态就绪且具有模型目录的邮箱账号。登录后请等待同步完成。</p>${button('close', '知道了', null, 'primary wide')}`,
    );
  modal(
    '选择唯一的转发账号',
    `<select id="choice" aria-label="转发账号">${choices.map((a) => `<option value="${esc(a.ref)}" ${a.ref === target ? 'selected' : ''}>${esc(liveName(a) + ' · ' + a.tier)}</option>`).join('')}</select>
 <p>每次请求只指定这个账号。额度不足、出错或登录过期时，云渡不会换号重试。</p>
 <div class="alert">Google 没有为此渠道提供可核实的扣费归属。若要求完全不产生额外费用，请取消。</div>
 ${button('bind', SAMPLE ? '演示绑定' : '我理解费用风险，启用转发', null, 'primary wide')}${button('close', '取消', null, 'secondary wide')}`,
  );
}
async function bind(disable) {
  const ref = disable ? '' : $('#choice').value;
  if (!SAMPLE) await request('/api/nebula/binding', disable ? { disable: true } : { ref, ack: true });
  sequence++;
  pending = false;
  if (data) data.binding = ref;
  pop.close();
  render();
  syncNow(true);
  toast((SAMPLE ? '演示 · ' : '') + (disable ? '接口已关闭' : '已绑定选定账号'));
}
async function request(path, body, ctrl = new AbortController()) {
  if (SAMPLE) throw Error('offline');
  const end = setTimeout(() => ctrl.abort(), /\/ops\/(egress_|account_|service_start)/.test(path) ? 60000 : 16000);
  try {
    const headers = { 'X-Yundu': '1', Accept: 'application/json' };
    if (body) headers['Content-Type'] = 'application/json';
    const response = await fetch(path, {
      method: body ? 'POST' : 'GET',
      headers,
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'same-origin',
      redirect: 'error',
      cache: 'no-store',
      signal: ctrl.signal,
    });
    if (!response.ok) {
      const codes = ['key_expired','too_many_keys','key_fields','login_pending','busy','view_unavailable','memory_protection','bound','model_conflict','model_config','model_stale','generation_settings','model_missing'];
      let reason;
      if (response.status !== 401) {
        try { reason = (await response.json())?.error?.code; } catch {}
      }
      if (/^(?:egress_[a-z_]+|route_[a-z_]+|proxy_[a-z_]+|probe_failed)$/.test(reason || '')) throw Error(reason);
      throw Error(codes.includes(reason) ? reason : String(response.status));
    }
    if (response.status === 204 || path === '/api/auth/logout') return {};
    return await response.json();
  } finally {
    clearTimeout(end);
  }
}
function wipe() {
  stopTraceWatch();
  window.YunduEgress.reset();
  window.YunduView?.close();
  data = null;
  usage = null;
  staged = null;
  watchingLogin = null;
  updated = ledgerAt = 0;
  search = filter = '';
  tab = 0;
  if (pop.open) pop.close();
}
async function syncNow(force = false, forceEgress = false) {
  if (SAMPLE) {
    data = SAMPLE;
    data.generation ??= {revision:0,default:'client',single:[],models:{},capabilities:0};
    data.chat_mode ??= 'native';
    data.model_policy ??= {revision:0,models:[],limits:{}};
    usage = data.usage;
    updated = ledgerAt = Date.now();
    network('演示数据', 'warn');
    render(forceEgress);
    window.YunduBoot?.finish('离线演示 · 轻触跳过',true);
    return;
  }
  if (pending || document.hidden) return;
  stopTraceWatch();
  const id = ++sequence;
  clearTimeout(timer);
  pending = true;
  $('#reload').disabled = true;
  window.YunduBoot?.text('正在连接控制台');
  network('同步中');
  try {
    const withUsage = force || !usage || Date.now() - ledgerAt >= 60000;
    const snapshot = await request('/api/nebula/summary' + (withUsage ? '?usage=1' : ''));
    if (id !== sequence) return;
    if (!Array.isArray(snapshot.accounts) || !Array.isArray(snapshot.tasks)) throw Error('schema');
    if (withUsage) {
      usage = snapshot.usage;
      ledgerAt = Date.now();
    }
    if (!Array.isArray(snapshot.keys) || typeof snapshot.legacy_enabled !== 'boolean') throw Error('version');
    data = snapshot;
    observeLogin(snapshot);
    tell();
    locked = false;
    updated = Date.now();
    err = '';
    network('已连接');
  } catch (e) {
    if (id !== sequence) return;
    // A transient poll failure should leave unsaved edits in the dialog. Auth
    // failures still close the editor, and writes check the original revision.
    if (data && pop.open && pop.querySelector('.ydPolicy,.ydGen') &&
        (e.name==='TypeError' || e.name==='AbortError' || /^(408|429|5\d\d)$/.test(e.message))) {
      network('同步延迟','warn');
      return;
    }
    wipe();
    locked = e.message === '401';
    err = locked ? '' : e.message==='version' ? '网关尚未升级至云渡 3.3.0，请检查部署。' : '暂时无法读取上游状态，请检查服务、HTTPS 地址和版本。';
    network(locked ? '待登录' : '连接异常', 'warn');
  } finally {
    if (id === sequence) {
      pending = false;
      $('#reload').disabled = false;
      render(forceEgress);
      if (inspectorVisible()) { updateTraceModal(); watchTraces(); }
      window.YunduBoot?.finish(locked ? '请登录云渡' : data ? '控制台已就绪' : '连接未完成',false,!!err);
      if (!locked) timer = setTimeout(
        () => syncNow(),
        data?.tasks?.some((t) => t.state === 'running') ? 4000 : 15000,
      );
    }
  }
}

function mockAction(name, o) {
  if (name.startsWith('egress_')) {
    const meta={ok:true,exit_ip:'203.0.113.22',checked_at:Math.floor(Date.now()/1000)};
    if (name==='egress_clear') data.egress={configured:false,active:false,status:'empty',revision:'demo'};
    if (name==='egress_save') data.egress={configured:true,active:true,status:'ready',revision:'demo',
      kind:o.kind,ip:o.ip,port:o.port,tls_name:o.tls_name,has_auth:!!o.username,tunnels:{login:0,google:0,assets:0},denied:0,...meta};
    if (name==='egress_check') Object.assign(data.egress,meta);
    return meta;
  }
  const q = data.queue,
    net = data.net,
    r = net.profiles.find((a) => a.id === o.id);
  switch (name) {
    case 'generation_settings':
      data.generation={...o,revision:o.revision+1,capabilities:0};
      break;
    case 'context_clear': return {count:0};
    case 'model_catalog':
      data.model_policy.models=o.models;
      data.model_policy.revision++;
      break;
    case 'model_access':
      if (o.allowed===null) delete data.model_policy.limits[o.subject];
      else data.model_policy.limits[o.subject]=o.allowed;
      data.model_policy.revision++;
      break;
    case 'key_create': {
      const at=Math.floor(Date.now()/1000), id='mock'+Date.now();
      data.keys.unshift({id,name:o.name,last4:'DEMO',at,expires:o.days ? at+o.days*86400 : 0,enabled:true,last_used:0,success:0,failed:0});
      if (o.allowed) {
        data.model_policy.limits['key:'+id]=o.allowed;
        data.model_policy.revision++;
      }
      return {token:'DEMO-仅供演示-无法调用-DEMO',id};
    }
    case 'key_revoke': data.keys = data.keys.filter(k=>k.id!==o.id); delete data.model_policy.limits['key:'+o.id]; break;
    case 'key_toggle': data.keys.find(k=>k.id===o.id).enabled=o.enabled; break;
    case 'key_legacy': data.legacy_enabled=o.enabled; break;
    case 'service_start': data.running=data.online=true; break;
    case 'service_stop': data.running=data.online=false; break;
    case 'account_route': {
      const a = data.accounts.find(v => v.ref===o.ref);
      if (a) Object.assign(a, {route:o.route,route_state:'ready'});
      break;
    }
    case 'account_delete': data.accounts=data.accounts.filter(a=>a.ref!==o.ref); break;
    case 'account_verify':
    case 'account_reauth': {
      const a=data.accounts.find(a=>a.ref===o.ref);
      Object.assign(a,{state:'ready',selectable:true,models:a.models||2,model_ids:['gemini-demo-pro','gemini-demo-flash']}); break;
    }
    case 'detail':
      return SAMPLE.details.find((t) => t.id === o.id);
    case 'clear':
      data.traces = [];
      break;
    case 'profile':
      Object.assign(
        data.accounts.find((x) => x.ref === o.ref),
        { nick: o.nick, group: o.group },
      );
      break;
    case 'alerts':
      data.events.filter((e) => !o.id || o.id === e.id).forEach((e) => (e.acknowledged = true));
      break;
    case 'pause':
      q.paused = o.pause ? 'manual' : '';
      break;
    case 'issue':
      q.sessions.push({ ref: o.ref, id: 'sample' + Date.now(), name: o.title, at: Date.now() / 1000 });
      return { token: '演示环境 · 不生成真实密钥' };
    case 'revoke':
      q.sessions = q.sessions.filter((x) => x.id !== o.id);
      delete data.model_policy.limits['session:'+o.id];
      break;
    case 'monitor':
      net.enabled = o.enabled;
      break;
    case 'network':
      if (o.op === 'rename') r.name = o.name;
      if (o.op === 'delete') {
        net.choices.push({ id: r.id, kind: r.kind });
        net.profiles = net.profiles.filter((a) => a.id !== r.id);
      }
      if (o.op === 'add') {
        net.profiles.push({
          ...net.choices.find((a) => a.id === o.id),
          name: o.name,
          ok: null,
          ms: null,
          ip: '',
          region: '',
          at: 0,
          history: [],
        });
        net.choices = net.choices.filter((x) => x.id !== o.id);
      }
      break;
    case 'probe':
      Object.assign(r, {
        ok: true,
        ip: r.ip || '192.0.2.38',
        region: r.region || 'JP',
        ms: r.ms === 79 ? 85 : 79,
        at: Date.now() / 1000,
        error: '',
      });
      r.history.push({ at: r.at, ms: r.ms, ok: true });
      r.history = r.history.slice(-24);
      data.events
        .filter((e) => e.key === 'net.' + r.id)
        .forEach((e) => {
          e.active = false;
          e.recovered_at = new Date().toISOString();
        });
      return r;
    case 'trial': {
      const workers = Array.from({ length: o.size }, (_, i) => ({ name: 'LAB-0' + (i + 1), count: 0 })),
        records = [];
      for (let t = 1; t <= o.turns; t++)
        for (let j = 1; j <= o.jobs; j++) {
          const a = workers[(j - 1) % o.size];
          a.count++;
          records.push({ job: j, turn: t, target: a.name });
        }
      return { simulated: true, workers, records };
    }
  }
  return { ok: true };
}
async function op(name, body = {}) {
  return SAMPLE ? mockAction(name, body) : request('/api/nebula/ops/' + name, body);
}
async function change(name, body, msg) {
  const result = await op(name, body);
  if (pop.open) pop.close();
  sequence++;
  pending = false;
  await syncNow();
  if (msg) toast((SAMPLE ? '演示 · ' : '') + msg);
  return result;
}
function go(id) {
  stopTraceWatch();
  if (pop.open) pop.close();
  if ([2,5,6,7,9].includes(id) && [0,1,3,4,8].includes(tab)) prior = tab;
  if (tab === 9) window.YunduEgress.reset();
  tab = id;
  render();
  if (id === 7) watchTraces(200);
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches && main.animate) {
    main.animate([{ opacity:.62, transform:'translateY(6px)' },{ opacity:1, transform:'translateY(0)' }], {duration:220,easing:'ease-out'});
  }
  window.scrollTo(0, 0);
}
document.addEventListener('input', (e) => {
  if (e.target.id === 'search' || e.target.id === 'filter') {
    if (e.target.id === 'search') search = e.target.value;
    else filter = e.target.value;
    limit = 15;
    $('#accountList').innerHTML = accountList();
  }
});
document.addEventListener('submit', async e => {
  if (e.target.id!=='adminForm') return;
  e.preventDefault();
  const f=e.target, btn=f.querySelector('button'), msg=$('#loginError');
  if (SAMPLE || btn.disabled) return;
  const username=$('#adminUser').value.trim(), password=$('#adminPass').value;
  if (!username || !password) {msg.textContent='请输入账号和管理密码。';return;}
  btn.disabled=true;
  msg.textContent='正在验证…';
  try {
    const session = await request('/api/auth/login', {username,password,remember:false});
    if (!session.authenticated) throw Error('401');
    f.reset();
    locked=false;
    sequence++; pending=false;
    await syncNow(true);
    if (locked && $('#loginError')) $('#loginError').textContent='会话未建立，请允许本站使用 Cookie。';
  } catch (ex) {
    f.querySelector('#adminPass').value='';
    msg.textContent=ex.message==='429'?'尝试过多，请稍后再试。':['400','401','403'].includes(ex.message)?'登录失败，请核对管理员账号和密码。':'无法登录，请检查服务器连接。';
  } finally {btn.disabled=false;}
});
document.addEventListener('click', async (e) => {
  const b = e.target.closest('button');
  if (!b || b.disabled || !b.closest('.shell,#pop') || b.closest('#adminForm,[data-eg]')) return;
  const [act, arg] = (b.dataset.do || b.id).split(':');
  if (/^tab[0-9]$/.test(act)) return go(Number(act.slice(-1)));
  b.disabled = true;
  try {
    switch (act) {
      case 'duckWizard':
        openDuckWizard();
        break;
      case 'replayDawn':
        window.YunduBoot?.replay();
        break;
      case 'back':
        go(prior);
        break;
      case 'reload':
        await syncNow(true);
        if (SAMPLE) toast('演示数据已刷新');
        break;
      case 'close':
        pop.close();
        $('#panel').replaceChildren();
        break;
      case 'connect':
        accountLogin();
        break;
      case 'resume':
        resumeLogin(arg);
        break;
      case 'cancelTask':
        confirmAction('取消本次授权','当前登录窗口将关闭，已保存的账号不会删除。','cancelNow:'+arg,'确认取消');
        break;
      case 'cancelNow':
        await change('task_cancel',{id:arg},'已取消登录任务');
        staged=null;render();
        break;
      case 'serviceStart':
        await change('service_start',{},'已提交启动请求');
        break;
      case 'serviceStop':
        confirmAction('停止服务','所有客户端都将暂停生成。账号、绑定和密钥会保留。','serviceStopNow','停止服务');
        break;
      case 'serviceStopNow':
        await change('service_stop',{confirm:true},'服务已停止');
        break;
      case 'bindRoute': {
        const route = $('#accountRoute').value;
        const owner = data.accounts.find(a => a.ref === arg);
        if (!owner || !route || !liveRoutes().some(r => r.id === route)) throw Error('route_missing');
        if (owner.route === route && routeOK(owner)) throw Error('route_same');
        await change('account_route',{ref:arg,route},'账号出口已更新');
        break;
      }
      case 'refreshAccount':
        await change('account_refresh',{ref:arg},'已请求刷新');
        break;
      case 'reauth':
      case 'verify':
        confirmAction(act==='reauth'?'重新登录':'验证账号','将在本页显示服务器上的登录画面。请核对来源并亲自完成 Google 验证。',(act==='reauth'?'authNow:':'verifyNow:')+arg,'开始授权',false);
        break;
      case 'authNow':
      case 'verifyNow':
        staged=null;
        await startView(act==='authNow'?'account_reauth':'account_verify',{ref:arg});
        break;
      case 'removeAccount':
        confirmAction('移除账号', '将从中转站移除 '+liveName(data.accounts.find(a=>a.ref===arg))+' 的登录资料，重新使用需要再次授权。','removeNow:'+arg,'确认移除');
        break;
      case 'removeNow':
        await change('account_delete',{ref:arg,confirm:true},'已移除账号');
        break;
      case 'model':
        try { await navigator.clipboard.writeText(arg); toast('模型 ID 已复制'); }
        catch { toast('请长按模型 ID 复制'); }
        break;
      case 'apiCopy': {
        const endpoint = b.closest('.urlBox')?.querySelector('code');
        if (!endpoint) break;
        const msg = $('#result');
        try { await navigator.clipboard.writeText(endpoint.textContent); msg.textContent=''; b.textContent='已复制'; setTimeout(()=>{b.textContent='复制'},1600); }
        catch { msg.textContent='请长按要复制的地址。'; endpoint.scrollIntoView({block:'nearest'}); }
        break;
      }
      case 'guide':
        if (data.chat_mode === 'native') {
          protocolGuide();
          break;
        }
        modal('接入客户端', `<ol class="steps"><li>添加并绑定账号<small>到「账号」完成授权、启动服务，回到此页选择就绪的账号。</small></li><li>创建 Key<small>为每个客户端单独创建，复制并妥善保存。</small></li><li>配置 Tavo<small>选择 OpenAI 兼容接口，填入下面的基础地址和刚创建的 Key，拉取模型后选择该 Key 已授权的模型。</small></li></ol>
        <code class="key">${esc(url)}</code>${button('copy','复制基础地址','copy','secondary wide')}
        <p class="tips">${data.chat_mode === 'tavo' ? 'Tavo 兼容已启用 · R3。支持文本、流式、停止词、助手预填和客户端函数。部分扩展参数会被忽略，处理结果见「我的 → 请求透视」。' : '按严格格式发送纯文本。可选一条开头的 system，随后 user 与 assistant 交替，末条为 user。关闭额外参数。'}</p>`);
        break;
      case 'conversationSettings':
        conversationSettings();
        break;
      case 'genMax':
        $('#ydEffort').value='max';
        pop.querySelectorAll('[data-model-id]').forEach(e=>e.value='');
        reviewGeneration();
        break;
      case 'genSave': {
        const settings=reviewGeneration();
        const receipt=await change('generation_settings',settings,'');
        const asking = [settings.default,...Object.values(settings.models)].some(m=>!['client','auto'].includes(m));
        toast(asking && !receipt.capabilities?'设置已保存，未取得能力目录，实际档位由上游决定':'对话设置已保存');
        break;
      }
      case 'genClear':
        if (!b.dataset.confirm) {
          b.dataset.confirm='1'; b.textContent='确认清空';
          setTimeout(()=>{delete b.dataset.confirm; b.textContent='清空记录';},5500);
        } else {
          const receipt=await op('context_clear',{id:arg});
          delete b.dataset.confirm; b.textContent='清空记录';
          toast('已清空 '+receipt.count+' 段会话');
        }
        break;
      case 'modelCatalog':
        openModelCatalog();
        break;
      case 'modelAdd':
        addModelRow();
        break;
      case 'modelRemove':
        b.closest('.ydEditRow').remove();
        reviewCatalog();
        break;
      case 'modelOriginal': {
        const field = b.closest('.ydEditRow').querySelector('input[type=text]');
        field.value='';
        field.focus();
        reviewCatalog();
        break;
      }
      case 'modelReset':
      case 'modelSave': {
        const reset = act==='modelReset';
        const revision = Number($('#ydCatalog').dataset.revision);
        const {rows,invalid} = reviewCatalog();
        if (!reset && invalid) {
          $('#ydFindModel').value='';
          reviewCatalog();
          invalid.focus();
          invalid.scrollIntoView({block:'center'});
          break;
        }
        if (!reset && !rows.length) throw Error('model_empty');
        if (!reset && rows.length>modelLimit) throw Error('model_limit');
        if (!reset && $('#ydUpstream').value.trim()) throw Error('model_unadded');
        await change('model_catalog',{revision,models:reset?[]:rows},
          reset?'已恢复原名，请刷新客户端模型列表':'目录已保存，请在客户端刷新模型列表');
        break;
      }
      case 'modelKey': {
        const entry = data.keys.find(k=>k.id===arg);
        if (!entry) throw Error('model_missing');
        const inactive = !entry.enabled || (entry.expires && entry.expires*1000<=Date.now());
        openScope('key:'+arg,entry.name+' · ••••'+entry.last4,inactive?'此 Key 已停用或过期，下面仅预览权限。':'');
        break;
      }
      case 'modelSession': {
        const entry = data.queue.sessions.find(k=>k.id===arg);
        if (!entry) throw Error('model_missing');
        openScope('session:'+arg,'会话 Key · '+entry.name,entry.ref===data.binding?'':'当前绑定账号与此会话不符，仅预览权限。');
        break;
      }
      case 'modelMaster':
        openScope('master','旧版接入密钥',data.legacy_enabled?'':'旧版接入已关闭，仅预览权限。');
        break;
      case 'modelAccessSave': {
        const subject=$('#ydScope').dataset.subject;
        await change('model_access',{subject,...readScope()},'模型权限已保存，请刷新客户端模型列表');
        break;
      }
      case 'keyNew':
        keyNew();
        break;
      case 'keyIssue': {
        const input=$('#keyName');
        const name=input.value.trim(), days=Number($('#keyDays').value);
        if (!/^[\p{L}\p{N} .·（）()_-]{1,24}$/u.test(name)) throw Error('name');
        const scope=$('#ydScope') ? readScope() : null;
        const r=await op('key_create',{name,days,...(scope && scope.allowed!==null ? scope : {})});
        if (!data || document.hidden || !pop.open || input!==$('#keyName')) {
          if (data) { await syncNow(); toast('Key 已创建。若未保存请撤销并重新创建。'); }
          return;
        }
        modal('请立即保存 Key',`<p>${esc(name)} · ${days?days+' 天有效':'长期有效'}</p>
          <div class="alert">${SAMPLE?'离线演示，以下内容无法调用。':'仅显示这一次。关闭窗口或切到后台后将无法再查看。'}</div>
          <input class="mono" id="issued" readonly autocomplete="off" spellcheck="false" aria-label="新建的 API Key">
          ${SAMPLE?'':button('copyKey','复制 Key','copy','primary wide')}
          ${button('close','我已保存','check','secondary wide')}`);
        $('#issued').value=r.token;
        sequence++;pending=false;
        await syncNow();
        break;
      }
      case 'keyOff':
      case 'keyOn':
        await change('key_toggle',{id:arg,enabled:act==='keyOn'},act==='keyOn'?'已启用':'已停用');
        break;
      case 'keyRevoke': {
        const k=data.keys.find(x=>x.id===arg);
        if (!k) return toast('密钥已更新');
        confirmAction('撤销密钥','确定撤销「'+k.name+'」尾号 '+k.last4+'？撤销后不能恢复，已发出的请求可能继续完成。','keyDestroy:'+arg,'确认撤销');
        break;
      }
      case 'keyDestroy':
        await change('key_revoke',{id:arg},'已撤销密钥');
        break;
      case 'legacy':
        confirmAction('旧版接入密钥',data.legacy_enabled?'关闭后，仍在使用旧版安装密钥的客户端会失去访问权限。请先换用新建的 Key。':'开启后，旧版安装密钥可重新用于外部调用。仅在需要兼容旧客户端时启用。',data.legacy_enabled?'legacyOff':'legacyOn',data.legacy_enabled?'关闭旧 Key':'允许旧 Key');
        break;
      case 'legacyOn':
      case 'legacyOff':
        await change('key_legacy',{enabled:act==='legacyOn'},'兼容设置已保存');
        break;
      case 'devices':
        modal('网页与主屏幕', `<p>${SAMPLE ? '当前为离线演示。部署后请使用服务器的 HTTPS 控制台网址。' : '本机入口 · ' + (standalone()?'主屏幕应用':'网页浏览器')}</p>
        ${SAMPLE?'':'<code class="key">'+esc(location.origin+'/nebula/')+'</code>'}
        <p>电脑和手机打开同一地址，各自登录。iPhone 请在 Safari 打开网页，轻点分享，选择「添加到主屏幕」。</p>
        <p>前台通常每 15 秒刷新状态，登录任务运行时每 4 秒刷新。用量约每分钟更新。切回前台会请求最新数据，也可以轻点右上角刷新。</p>
        <p>这里只显示管理网址。Tavo 请使用「密钥与接入」里的基础地址。</p>`);
        break;
      case 'launch':
        await launch();
        break;
      case 'before': {
        const n = data.net.profiles.find((x) => x.id === ($('#beforeId')?.value || 'direct'));
        $('#result').textContent =
          data.net.enabled && n?.at
            ? n.name +
              ' · ' +
              (n.ok ? n.ms + ' ms，' + n.region : '未连通或数据过期') +
              '。未改变账号连接。'
            : '暂无有效检测。可在「网络」页启用诊断。';
        break;
      }
      case 'done':
        pop.close();
        await syncNow(true);
        go(data ? 1 : 0);
        if (staged) confirmIdentity();
        break;
      case 'discard':
        staged = null;
        pop.close();
        render();
        break;
      case 'confirmIdentity':
        confirmIdentity();
        break;
      case 'more':
        limit += 15;
        $('#accountList').innerHTML = accountList();
        break;
      case 'account':
        accountDetail(arg);
        break;
      case 'save':
      case 'applynick': {
        const nick = $('#nick').value.trim(),
          group = $('#group').value.trim();
        if ([nick, group].some((x) => !/^[\p{L}\p{N} .·（）()_-]*$/u.test(x))) throw Error('name');
        await change('profile', { ref: arg || $('#newref').value, nick, group }, '资料已保存');
        if (act === 'applynick') {
          staged = null;
          render();
        }
        break;
      }
      case 'choose':
        choose(arg);
        break;
      case 'bind':
        await bind(false);
        break;
      case 'unbind':
        modal(
          '解除账号绑定',
          `<p>停止接收新请求，已经发出的请求仍可能完成。</p>${button('disable', '确认关闭', null, 'danger wide')}`,
        );
        break;
      case 'disable':
        await bind(true);
        break;
      case 'copy':
        try {
          await navigator.clipboard.writeText(url);
          toast('地址已复制');
        } catch {
          modal('请长按复制', `<p class="mono">${esc(url)}</p>`);
        }
        break;
      case 'logout':
        if (SAMPLE) return toast('离线预览没有登录会话');
        await request('/api/auth/logout', {});
        sequence++;
        pending = false;
        wipe();
        locked = true;
        render();
        await syncNow();
        break;
      case 'notify': {
        if (SAMPLE) return toast('预览不获取通知权限');
        if (!('Notification' in window)) return toast('当前浏览器仅支持站内提醒');
        let on = wantsNotifications() && Notification.permission === 'granted';
        if (!on && (await Notification.requestPermission()) !== 'granted')
          return toast('未获得通知权限');
        localStorage.setItem('yd.notify', on ? 'no' : 'yes');
        render();
        toast(on ? '已关闭浏览器提醒' : '已开启，需保持页面运行');
        break;
      }
      case 'mail':
        modal(
          '邮件告警',
          `<p>服务端可通过 TLS 邮件服务器把新增的警告和严重事件数量发给指定收件人。默认关闭，不含账号和请求正文。服务器网络或整机中断时可能无法投递。</p>
     ${nameVal('当前状态', SAMPLE ? '未启用（示例）' : data.mail.status)}${nameVal('上次成功', data.mail.last_at ? longDate(data.mail.last_at) : '—')}<p>配置方式见源码内 deploy/MAIL.md。</p>`,
        );
        break;
      case 'read':
        await change('alerts', { id: Number(arg) }, '已确认消息');
        break;
      case 'privacy':
        modal(
          '存储与清除',
          `<p>服务器保存账号备注、分组、绑定、会话密钥摘要、诊断采样、告警和请求结构。真实账号凭据由上游服务管理。代理配置在服务器加密保存，只有服务器能解密。启用后约每 5 分钟通过 ipify 核对出口。</p><p>请求透视保留最近 120 条，记录消息结构、处理状态、响应格式、正文段数和发出时间，不保存对话正文。清空后无法在本页恢复。网络监控记录 24 小时。</p>${button('tab7', '打开请求透视', 'eye', 'primary wide')}`,
        );
        break;
      case 'nettoggle': {
        if (data.net.enabled) await change('monitor', { enabled: false }, '已停止新的定时检测');
        else
          modal(
            '启用网络诊断',
            `<p>每 5 分钟请求 Cloudflare 的 HTTPS 诊断地址。该站点将看到连接来源 IP。监测不会发出模型请求，也不会切换账号网络。</p>${button('enablemon', '确认启用', 'check', 'primary wide')}`,
          );
        break;
      }
      case 'enablemon':
        await change('monitor', { enabled: true }, '已启用监测');
        break;
      case 'newnet':
        editLink();
        break;
      case 'rename':
        editLink(data.net.profiles.find((x) => x.id === arg));
        break;
      case 'setnet': {
        const name = $('#netname').value.trim();
        if (!name) throw Error('name');
        await change(
          'network',
          { op: arg ? 'rename' : 'add', name, id: arg || $('#netid').value },
          '监测已保存',
        );
        break;
      }
      case 'delnet':
        modal(
          '移除监测',
          `<p>移除此线路的诊断记录。服务器的线路登记仍然保留。</p>${button('dropnet:' + arg, '确认移除', null, 'danger wide')}`,
        );
        break;
      case 'dropnet':
        await change('network', { op: 'delete', id: arg }, '已移除监测');
        break;
      case 'probe': {
        if (!data.net.enabled) return toast('请先启用网络诊断');
        b.textContent = '正在检查…';
        const z = await change('probe', { id: arg }, '');
        toast(z.ok ? '检测成功 · ' + z.ms + ' ms' : z.error || '暂不可用');
        break;
      }
      case 'trial':
        trialView(
          await op('trial', {
            size: +$('#lsize').value,
            jobs: +$('#ljobs').value,
            turns: +$('#lturns').value,
          }),
        );
        break;
      case 'pause': {
        const pausing = !data.queue.paused;
        modal(
          pausing ? '暂停新对话' : '恢复前核对',
          `<p>${pausing ? '已开始的生成可以完成。排队和新对话会被拒绝。' : '请确认权限、限流和服务异常已由你本人处理。恢复时检查账号状态，不会发送测试对话。'}</p>
     ${button('confirmPause:' + (pausing ? 'stop' : 'go'), pausing ? '确认暂停' : '检查并继续', null, 'primary wide')}`,
        );
        break;
      }
      case 'confirmPause':
        await change('pause', { pause: arg === 'stop' }, '调度状态已更新');
        break;
      case 'issue': {
        if (!data.binding || !active()?.selectable)
          return modal(
            '先绑定可用的主账号',
            `<p>会话 Key 将锁定签发时的主账号。请先在密钥页阅读费用提示并选择。</p>${button('tab8', '查看接入', 'key', 'primary wide')}`,
          );
        modal(
          '签发会话 Key',
          `<p>当前账号　${esc(liveName(active()))}</p>${field('stitle', '对话备注', '', 24, '例  渡口第 1 章')}<p>请仅给这一段聊天使用。签发后完整 Key 只展示一次，请妥善保管。</p>
     ${button('issueNow:' + data.binding, '确认签发', 'key', 'primary wide')}`,
        );
        break;
      }
      case 'issueNow': {
        const input=$('#stitle');
        const title = input.value.trim();
        if (!title) throw Error('name');
        const r = await op('issue', { ref: arg, title });
        if (!data || document.hidden || !pop.open || input!==$('#stitle')) {
          if (data) { await syncNow(); toast('会话 Key 已创建。若未保存请撤销并重新创建。'); }
          return;
        }
        modal(
          '请立即保存',
          `<p>关闭后无法再次查看。请勿截图或转发。</p><code class="key" id="issued">${esc(r.token)}</code>${SAMPLE ? '' : button('copyKey', '复制到剪贴板', 'copy', 'secondary wide')}${button('close', '我已保存', 'check', 'primary wide')}`,
        );
        await syncNow();
        break;
      }
      case 'copyKey':
        try {
          await navigator.clipboard.writeText($('#issued').value || $('#issued').textContent);
          b.textContent = '已复制';
        } catch {
          $('#issued')?.select?.();
          if ($('#result')) $('#result').textContent='请长按密钥复制。';
        }
        break;
      case 'revoke':
        modal(
          '撤销会话 Key',
          `<p>此 Key 随即失效，已发出的请求仍可能完成。</p>${button('kill:' + arg, '确认撤销', null, 'danger wide')}`,
        );
        break;
      case 'kill':
        await change('revoke', { id: arg }, '会话 Key 已撤销');
        break;
      case 'filt':
        traceFilter = arg;
        peekCount = 12;
        render();
        break;
      case 'moretrace':
        peekCount += 12;
        render();
        break;
      case 'trace':
        {
          const origin = data, record = await op('detail', { id: arg });
          if (!data || tab !== 7 || locked || pop.open ||
              (data !== origin && !data.traces.some(t => t.id === record.id))) break;
          detail(record);
          if (!record.status) watchTraces(250);
        }
        break;
      case 'streamTest':
        await streamProbe();
        break;
      case 'clear':
        modal(
          '清空透视记录',
          `<p>仅删除本地透视记录。上游服务的用量账本保留。</p>${button('confirmClear', '确认清空', null, 'danger wide')}`,
        );
        break;
      case 'confirmClear':
        await change('clear', { confirm: true }, '已清空');
        break;
      case 'example':
        detail(localReport(fixture));
        break;
      case 'analyze':
        modal(
          '本机 JSON 检查',
          `<p>只读分析，不发往服务器。不要粘贴密钥或完整请求头。</p>
       <textarea id="payload" maxlength="524288" rows="9" spellcheck="false" autocomplete="off" aria-label="请求 JSON" placeholder='{"messages":[...]}'></textarea>
       ${button('fill', '填入第 50 楼示例', null, 'link')}${button('runAnalyze', '开始检查', 'eye', 'primary wide')}`,
        );
        break;
      case 'fill':
        $('#payload').value = JSON.stringify({...fixture,model:firstModelName() || fixture.model}, null, 2);
        break;
      case 'runAnalyze': {
        let report;
        try {
          report = localReport(JSON.parse($('#payload').value));
        } catch {
          throw Error('shape');
        }
        $('#payload').value = '';
        detail(report);
        break;
      }
    }
  } catch (ex) {
    const msg =
      {
        name: '请用中英文、数字或简单符号填写名称。',
        shape: '请提供有效的 JSON 对象，且包含 messages 数组。',
        protected: '内存处于保护状态，请先释放资源。',
        model_select:'请选择至少一个模型，或选择「不开放任何模型」。',
        model_select_limit:'每个 Key 最多可指定 256 个模型。',
        model_limit:'目录最多保存 256 个模型，请移出不再使用的未同步模型。',
        model_empty:'请先添加上游模型 ID，或同步绑定账号。',
        model_source:'请填写有效的上游模型 ID，不要输入网址或密钥。',
        model_unadded:'输入的上游 ID 还未添加，请点「添加」或清空再保存。',
        model_exists:'这个上游 ID 已在目录中，可直接搜索编辑。',
        model_config:'请核对模型 ID、客户端名称和授权范围。',
        model_conflict:'名称与其他模型冲突，请检查重复的名称或原 ID。',
        generation_settings:'请检查模型档位和 Key 列表，并确认网关开启原生多协议。',
        model_stale:'设置已更新。请关闭此窗口，刷新后再编辑。',
        model_missing:'对应的模型或密钥已变化，请刷新后重新选择。',
        key_fields:'请核对密钥名称与有效期。',
        key_expired:'密钥已到期，请创建新 Key。',
        too_many_keys:'最多保留 100 个 Key，请先撤销不再使用的密钥。',
        route_same:'已经使用这条线路。',
        route_mismatch:'账号线路或出口 IP 与锁定信息不符，请检查后再试。',
        route_missing:'请选择已就绪的住宅线路。',
        route_busy:'线路正在使用，请等待当前任务结束。',
        route_in_use:'线路仍有账号使用，请先更换绑定。',
        route_limit:'请先整理未使用的线路。',
        route_unknown:'无法确认账号出口，请在账号资料中重新绑定。',
        route_metadata:'账号资料不完整，无法安全更换线路。请检查账号语言、时区和启用状态。',
        proxy_changed:'出口 IP 已变化，已阻断此线路。',
        egress_busy:'有登录或生成任务进行中，请稍后再试。',
        egress_empty:'请先在「我的」设置 Gemini 网络出口。',
        egress_offline:'出口服务不可用，已暂停登录和模型请求。',
        probe_failed:'出口检测未通过，请到「我的」重新检测。',
        busy:'服务或账号正在使用，请稍后重试。',
        login_pending:'已有登录任务，请继续当前授权。',
        view_unavailable:'尚未收到授权画面，请同步账号状态。',
        memory_protection:'内存保护中，请等待资源释放。',
        bound:'请先在密钥页解绑此账号。',
        https:'请通过正式 HTTPS 入口访问云渡。',
        429:'操作频繁，请稍后再试。',
        400: '请检查输入格式和重复名称。',
        409: '当前状态不允许此操作，请刷新或稍后再试。',
        401: '管理员登录已过期，请重新登录。',
        404: '记录已失效，请刷新。',
        503: '服务暂不可用，请检查实例和资源状态。',
      }[ex.message] || '操作未确认，请刷新后核对。';
    if (ex.message === '401' && !SAMPLE) {
      sequence++;
      pending = false;
      clearTimeout(timer);
      wipe();
      locked = true;
      err = '';
      network('待登录','warn');
      $('#reload').disabled = false;
      render();
      toast(msg);
    } else if (pop.open) {
      $('#result').textContent = msg;
      $('#result').scrollIntoView({ block: 'nearest' });
    } else toast(msg);
  } finally {
    b.disabled = false;
  }
});
window.addEventListener('pagehide', () => {
  stopProbe();
  stopTraceWatch();
  window.YunduEgress.hide();
  if ($('#issued')) { pop.close(); $('#panel').replaceChildren(); }
  if ($('#adminPass')) $('#adminPass').value='';
});
pop.addEventListener('cancel', () => { if ($('#issued')) $('#panel').replaceChildren(); });
pop.addEventListener('close', () => {
  if (!pop.open) stopProbe();
  if (!pop.open) $('#panel').replaceChildren();
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden && activeProbe) { stopProbe(); pop.close(); }
  if (document.hidden) window.YunduEgress.hide();
  if (!document.hidden) { if (!locked) syncNow(true); }
  else {
    stopTraceWatch();
    clearTimeout(timer);
    if ($('#issued')) { pop.close(); $('#panel').replaceChildren(); }
  }
});
window.addEventListener('focus', () => {
  if (!SAMPLE && !locked && Date.now() - updated > 900) syncNow(true);
});
window.addEventListener('pageshow', (e) => {
  if (e.persisted) syncNow(true);
});
window.YunduEgress.setup({op, toast, sample:!!SAMPLE, refresh:async () => {
  sequence++; pending=false;
  await syncNow(true,true);
}});
if (!SAMPLE) {
  render();
  network('连接中');
}
syncNow(true);
