/* 云渡 3.2.3 · 账号线路 · Gemini 网络出口 */
(() => {
  'use strict';
  const protocols = ['http', 'https', 'socks5'];
  const messages = {
    route_mismatch: '检测结果与锁定地址不一致，请核对预期出口 IP 和供应商线路。',
    route_missing: '这条线路已不存在，请重新选择。',
    route_busy: '线路正在使用，请等待登录或生成结束。',
    route_unknown: '无法确认线路，请刷新后重新绑定。',
    route_in_use: '还有账号使用这条线路，请先到账号资料更换出口。',
    route_limit: '线路数量已到上限，请整理未使用的线路。',
    proxy_fields: '请核对代理协议、地址、端口和认证信息。',
    proxy_target: '请填供应商接入域名或公网 IPv4，域名须仅解析到公网 IPv4。',
    proxy_refused: 'P01 · 接入端口拒绝连接。请核对供应商接入 IP、端口、服务是否启用和来源限制。',
    proxy_route: 'P02 · 到代理的网络不可达。请检查出口容器网络与服务器出站路由。',
    proxy_policy: 'P03 · 系统拒绝发起连接。请检查服务器和容器的出站权限。',
    proxy_dial_timeout: 'P04 · 连接代理超时。请核对入口、线路和白名单。HTTPS 建连还包含 TLS 握手。',
    proxy_tls_closed: 'P05 · 建立 HTTPS 代理连接时对方断开。请确认端口支持到代理的 TLS，并检查来源限制。',
    proxy_closed: 'P06 · 对方重置或中断了连接。请核对协议、端口、来源限制和服务状态。',
    proxy_timeout: 'P07 · 已连接到代理，但等待协议或认证回复超时。请检查对应协议端口。',
    proxy_tls_mismatch: 'P08 · 端口回复与 TLS 不匹配。请确认供应商给的是 HTTPS 代理，还是支持 CONNECT 的 HTTP 代理。',
    proxy_tls: 'P09 · 代理证书校验失败。请核对供应商证书域名、证书链和有效期。',
    proxy_tls_handshake: 'P10 · 代理 TLS 握手失败。请核对协议、端口和证书域名。不会自动降级。',
    proxy_auth: 'P11 · 代理认证失败。请核对代理账号、密码、认证方式和来源限制。',
    proxy_denied: 'P12 · 代理未能建立到检测站的隧道。请核对目标访问权限和套餐状态。',
    proxy_protocol: 'P13 · 代理协议响应无效或提前结束。请核对协议对应的端口。',
    probe_failed: 'P14 · 未能验证诊断出口。请检查代理到 api.ipify.org 的 HTTPS 连接。',
    proxy_resources: 'P15 · 服务器连接资源不足。请检查文件描述符、内存和可用源端口。',
    proxy_internal: 'P16 · 出口程序发生内部错误。请核对容器版本和已安装的补丁。',
    proxy_connect: 'P17 · 未分类的网络错误。请在服务器核对出口容器与供应商的连通性。',
    proxy_changed: '检测到出口 IP 变化，转发已阻断。请核对地址后重测或重新保存。',
    egress_changed: '其他管理员已更新出口。请核对最新配置后重新编辑。',
    egress_offline: '出口服务离线，请检查服务器上的出口服务。',
    egress_empty: '尚无保存的配置，请先填写代理信息。',
    egress_busy: '有登录或模型请求正在进行，请等它结束后重试。',
    401: '登录已过期，请重新登录。',
    403: '没有操作权限，请刷新页面后重试。',
    429: '操作过于频繁，请稍后重试。',
  };
  const esc = value => String(value ?? '').replace(/[&<>"']/g,
    char => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'})[char]);
  const root = () => document.querySelector('main .egress');
  const field = id => root()?.querySelector('#eg-' + id);
  const label = kind => kind.toUpperCase();
  const protocol = value => protocols.includes(value) ? value : 'https';
  const bytes = value => new TextEncoder().encode(value).length;
  const button = (action, title, style = 'secondary') =>
    `<button class="${style}" type="button" data-eg="${action}">${title}</button>`;

  // Only public metadata survives a render. Credentials live in the inputs until submitted.
  let api, current = {}, editing = false, confirming = false, pending = false, generation = 0;

  let routes = [], selected = 'default', accounts = [];
  const isMulti = () => routes.length > 0;
  const title = r => r.label || (r.id === 'default' ? '默认线路' : '线路 ' + r.id);
  const usersOf = id => accounts.filter(a => a.route === id);
  function picker() {
    if (!isMulti()) return '';
    const choices = routes.map(r => `<option value="${esc(r.id)}" ${r.id === selected ? 'selected' : ''}>${esc(title(r))} · ${r.active ? '已接管' : r.configured ? '已阻断' : '待配置'}</option>`);
    if (selected === 'new') choices.push('<option value="new" selected>新建独立线路</option>');
    return `<div class="eg-picker"><select id="eg-route" aria-label="选择住宅线路">${choices.join('')}</select>${button('new','＋ 新增线路','secondary')}</div>`;
  }
  const stamp = v => Number(v) > 0 ? new Date(v*1000).toLocaleString('zh-CN', {hour12:false}) : '暂无记录';
  function lockPanel(s) {
    if (!isMulti()) return '';
    const list=usersOf(selected).map(a => esc(a.nick || a.name || '已绑定账号')).join('、');
    return `<div class="eg-lock">
      <div class="eg-lock-title"><b>住宅 IP 锁定</b><span>${s.expected_ip ? esc(s.expected_ip) : '保存后启用'}</span></div>
      <dl class="eg-list">${row('登录前复检',stamp(s.last_login))}${row('调用前实测',stamp(s.last_model))}</dl>
      <p class="eg-detail">${list ? '绑定账号 · '+list : '未绑定账号。可在「账号」页添加账号或为已有账号切换线路。'}</p>
    </div>`;
  }
  function hide() {
    if (field('password')?.value) {
      field('password').value = '';
      if (!pending) feedback('页面切换后已清空代理密码，请重新输入。');
    }
  }
  function reset() {
    generation++;
    if (field('username')) field('username').value = '';
    if (field('password')) field('password').value = '';
    current = {};
    routes = []; accounts = []; selected = 'default';
    editing = confirming = pending = false;
  }

  function state() {
    if (current.status === 'offline') return ['服务离线', 'fault'];
    if (['failed','blocked'].includes(current.status)) return ['已阻断', 'fault'];
    if (!current.configured) return ['待配置', 'warn'];
    if (!current.active) return ['未接管', 'warn'];
    return ['已接管', 'good'];
  }

  function securityNote(kind) {
    if (kind === 'https') return '仅当供应商明确支持到代理的 TLS 时选择 HTTPS。若入口以 http:// 开头，请选 HTTP。';
    const hint = kind === 'http' ? 'HTTP CONNECT 可访问 HTTPS 网站。' : '请使用供应商的 SOCKS5 端口。';
    return hint + label(kind) + ' 的代理认证本身不加密，账号和密码可能在网络中暴露。';
  }

  function editor() {
    const kind = protocol(current.kind);
    const auth = current.configured && current.has_auth;
    const attrs = 'autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"';
    return `<div class="section">
        <h2>${current.configured ? '修改代理' : '设置代理'}</h2>
        ${button('cancel', current.configured || selected === 'new' ? '取消修改' : '重填', 'link')}
      </div>
      ${isMulti() ? `<label class="field eg-route-name">线路名称<input id="eg-label" ${attrs} maxlength="24" value="${esc(current.label)}" placeholder="例如 东京一号"></label>` : ''}
      <div class="eg-protocol" role="group" aria-label="代理协议">
        ${protocols.map(p => `<button type="button" data-eg="${p}" aria-pressed="${kind === p}">${label(p)}</button>`).join('')}
      </div>
      <p id="eg-security" class="${kind === 'https' ? '' : 'warn'}">${securityNote(kind)}</p>
      <div class="eg-pair eg-address">
        <label class="field">代理接入域名或 IPv4
          <input id="eg-ip" ${attrs} inputmode="url" maxlength="253" placeholder="proxy.example.com" value="${esc(current.ip)}" required></label>
        <label class="field">端口
          <input id="eg-port" ${attrs} inputmode="numeric" maxlength="5" placeholder="1–65535" value="${esc(current.port || '')}" required></label>
      </div>
      <label class="field" id="eg-tls" ${kind === 'https' ? '' : 'hidden'}>证书域名（可选）
        <input id="eg-tlsname" ${attrs} inputmode="url" maxlength="253" placeholder="proxy.example.com" value="${esc(current.tls_name)}"></label>
      <div class="eg-pair eg-auth">
        <label class="field">代理账号
          <input id="eg-username" ${attrs} maxlength="255" placeholder="${auth ? '重新输入账号' : '供应商提供的账号'}"></label>
        <label class="field">代理密码
          <input id="eg-password" type="password" autocomplete="new-password" maxlength="255" placeholder="${auth ? '重新输入密码' : '供应商提供的密码'}"></label>
      </div>
      <p class="eg-detail">${auth ? '原凭据不会回填。请重新输入账号和密码，或切换到来源 IP 白名单。' : '使用来源 IP 白名单时，请填服务器的实际出站 IP 到供应商后台，本站账号和密码留空。请勿填写 Google 密码。'}</p>
      ${auth ? '<label id="eg-noauth" hidden><input id="eg-ack" type="checkbox">我已配置来源 IP 白名单，允许移除原凭据</label>' : ''}
      ${isMulti() ? `<label class="field eg-pin">预期住宅出口 IPv4<input id="eg-expected" ${attrs} inputmode="decimal" maxlength="15" value="${esc(current.expected_ip)}" placeholder="留空按保存时的检测结果锁定"></label>
      <p class="eg-detail">接入域名请填供应商网关。这里可填购买的固定出口 IP，检测不符时无法保存。${usersOf(selected).length ? '修改后将影响这一线路绑定的全部账号。' : ''}</p>` : ''}
      <div class="eg-actions">
        ${button('test','测试连接')}${button('save','检测并保存','primary')}
      </div>
      <p class="eg-detail">测试仅验证连接。保存时会再次检测，通过后才替换配置。</p>`;
  }

  const row = (title, value) => `<div><dt>${title}</dt><dd>${esc(value)}</dd></div>`;

  function saved() {
    const s = current;
    return `<div class="section"><h2>当前代理</h2>
      ${!confirming ? button('edit', '修改配置', 'link') : ''}</div>
      <dl class="eg-list">
      ${row('协议', label(protocol(s.kind)))}
      ${row('代理地址', `${s.ip}:${s.port}`)}
      ${s.pinned_ip && s.pinned_ip !== s.ip ? row('固定接入 IP', s.pinned_ip) : ''}
      ${s.kind === 'https' ? row('证书校验', s.tls_name || s.ip) : ''}
      ${row('代理认证', s.has_auth ? '账号和密码' : '无账号密码')}
      </dl>
      ${s.kind !== 'https' ? `<p class="eg-detail warn">${securityNote(protocol(s.kind))}</p>` : ''}
      ${confirming ? `<div class="eg-prompt" role="alert">
        <strong>确认停用并清除代理？</strong>
        <p>将清除此线路的地址和凭据。请先为使用它的账号更换线路。</p>
        <div class="eg-actions">${button('keep','保留配置')}${button('clear','确认清除','danger')}</div>
      </div>` : `<div class="eg-actions">${button('confirm','停用并清除','eg-remove')}${button('check','重新检测','primary')}</div>`}`;
  }

  // An ornament for the diagnostic panel. No remote font, image or third-party script.
  const constellation = `<svg class="eg-stars" aria-hidden="true" viewBox="0 0 152 92" fill="none">
    <g stroke="currentColor" opacity=".55">
      <ellipse cx="76" cy="46" rx="67" ry="17" transform="rotate(-22 76 46)"/>
      <circle cx="76" cy="46" r="33" stroke-dasharray="2 4"/>
      <circle cx="76" cy="46" r="26"/>
    </g>
    <path fill="currentColor" d="M76 25Q78 44 93 46Q78 48 76 67Q74 48 59 46Q74 44 76 25ZM119 9l2 6 6 2-6 2-2 6-2-6-6-2 6-2ZM27 64l2 5 5 2-5 2-2 5-2-5-5-2 5-2Z"/>
    <circle cx="108" cy="51" r="2.5" fill="#cdbbff"/>
  </svg>`;
  function counters(s) {
    if (!s.configured || !s.tunnels) return '';
    const count = n => Number.isSafeInteger(n) && n >= 0 ? n.toLocaleString('zh-CN') : '—';
    return `<div class="eg-counts">
      <h3>新建隧道</h3>
      <dl>
        ${row('账号域名', count(s.tunnels.login))}
        ${row('其他 Google', count(s.tunnels.google))}
        ${row('辅助资源', count(s.tunnels.assets))}
      </dl>
      <small>同一隧道可承载多个请求。保存或重启后重新计数。已拒绝 ${count(s.denied)} 次连接。</small>
    </div>`;
  }
  function diagnostic() {
    const s = current, [text,tone] = state();
    const reuse = s.modelTtl > 0
      ? '同账号、同线路可复用最近 ' + s.modelTtl + ' 秒内的实测结果。复用期间出口变化可能延后发现。'
      : '每次调用都会实测出口。';
    const date = Number(s.checked_at) > 0 ?
      new Date(s.checked_at * 1000).toLocaleString('zh-CN', {hour12:false}) : '尚未检测';
    return `<aside class="eg-diagnostic card">
      <div class="section"><h2>出口状态</h2><span class="tag ${tone}"><i class="dot"></i>${text}</span></div>
      <div class="eg-display">${constellation}
        <span>诊断出口 IP</span>
        <strong>${esc(s.exit_ip || '—')}</strong><small>${esc(date)}</small>
        ${!isMulti() && s.expected_ip && s.expected_ip !== s.exit_ip ?
          `<p class="warn">保存时的出口 IP 为 ${esc(s.expected_ip)}</p>` : ''}
      </div>
      ${lockPanel(s)}
      ${counters(s)}
      <p>${isMulti() ? '登录前通过 ipify 实测出口。'+reuse+'检测失败或 IP 不符时阻断本线路，恢复后请手动重测。' : '启用后约每 5 分钟通过 ipify 检测出口。检测失败或 IP 变化会阻断流量，需手动重新检测。'}</p>
      <p>代理接入地址、诊断出口与 Google 看到的 IP 可能不同。登录仍可能需要本人验证。</p>
    </aside>`;
  }
  function content() {
    const s = current;
    return `<div class="page"><h1>Gemini 网络出口</h1><p>按账号选择住宅线路。登录、刷新和模型调用沿用账号绑定的出口。</p></div>
      ${picker()}
      ${api.sample ? '<div class="alert">离线演示 · 仅填虚构值。连接和检测结果均为模拟数据。</div>' : ''}
      ${s.status === 'offline' ? '<div class="alert">出口服务离线，请先恢复服务并刷新页面。</div>' :
        ['failed','blocked'].includes(s.status) ? '<div class="alert">此线路检测异常，相关流量已阻断。请核对代理后重新检测。</div>' :
        !s.configured ? '<div class="alert">本线路尚未配置，登录和模型请求已阻断。</div>' :
        !s.active ? '<div class="alert">已保存配置，出口服务尚未接管流量。请检查服务器部署状态。</div>' : ''}
      <div class="eg-layout">
        <section class="eg-settings card">
          ${s.status === 'offline' && !s.configured ?
            '<h2>暂时无法读取配置</h2><p>请检查出口服务的运行状态。</p>' :
            (editing || !s.configured ? editor() : saved())}
          <div id="eg-result" aria-live="polite" role="status"></div>
        </section>
        ${diagnostic()}
      </div>`;
  }
  function render(snapshot, roster = []) {
    routes = Array.isArray(snapshot?.routes) ? snapshot.routes : [];
    accounts = roster;
    if (selected !== 'new' && !routes.some(r => r.id === selected)) selected = 'default';
    let s = snapshot || {status:'offline'};
    if (isMulti()) s = selected === 'new' ? {status:'empty', label:''} : routes.find(r => r.id === selected) || routes[0];
    current = {configured:!!s.configured, kind:s.kind, ip:s.ip, port:s.port,
      modelTtl:Number.isInteger(snapshot?.model_ttl_s) && snapshot.model_ttl_s >= 0 && snapshot.model_ttl_s <= 10 ? snapshot.model_ttl_s : 0,
      has_auth:!!s.has_auth, tls_name:s.tls_name, exit_ip:s.exit_ip, checked_at:s.checked_at,
      label:selected === 'new' ? '' : (s.label || (isMulti() ? title(s) : '')), last_login:s.last_login, last_model:s.last_model,
      expected_ip:s.expected_ip, pinned_ip:s.pinned_ip, tunnels:s.tunnels, denied:s.denied,
      status:s.status, active:!!s.active, revision:s.revision || ''};
    return `<div class="egress">${content()}</div>`;
  }

  function feedback(text, tone = '') {
    const result = field('result');
    if (!result) return;
    result.textContent = text;
    result.className = tone;
    if (text && !document.hidden) result.scrollIntoView({block:'nearest'});
  }
  function enterEditor() {
    editing = true;
    field('result').textContent = '';
    if (field('ack')) field('noauth').hidden = !!(field('username').value || field('password').value);
  }
  function select(kind) {
    enterEditor();
    for (const b of root().querySelectorAll('[aria-pressed]')) b.setAttribute('aria-pressed', b.dataset.eg === kind);
    field('tls').hidden = kind !== 'https';
    field('security').textContent = securityNote(kind);
    field('security').className = kind === 'https' ? '' : 'warn';
  }

  function values(action) {
    const kind = root().querySelector('[aria-pressed=true]').dataset.eg;
    const ip = field('ip').value.trim(), port = field('port').value.trim();
    const username = field('username').value, password = field('password').value;
    const tls_name = kind === 'https' ? field('tlsname').value.trim() : '';
    const fail = (id, text) => {
      field(id).focus();
      field(id).setAttribute('aria-invalid','true');
      feedback(text, 'fault');
      return null;
    };
    const ipv4 = v => v.split('.').length === 4 && v.split('.').every(n => /^(0|[1-9]\d{0,2})$/.test(n) && Number(n) < 256);
    const domain = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/i;
    if (!ipv4(ip) && !domain.test(ip)) return fail('ip', '请填供应商接入域名或完整的 IPv4 地址，不要带协议或端口。');
    if (!/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535)
      return fail('port', '端口应为 1 到 65535 的整数。');
    if (tls_name && !/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(tls_name))
      return fail('tlsname', '请只填写证书域名，如 proxy.example.com。');
    if (!!username !== !!password) return fail(username ? 'password' : 'username', '账号和密码需要同时填写，或同时留空。');
    if (kind !== 'socks5' && username.includes(':')) return fail('username','HTTP 和 HTTPS 代理账号不能含冒号。');
    for (const [key, value] of Object.entries({username,password})) {
      if (bytes(value) > 255 || /[\x00-\x1f\x7f]/.test(value))
        return fail(key, '每项凭据最长 255 个 UTF-8 字节，不能含控制字符。');
    }
    if (action === 'save' && !username && field('ack') && !field('ack').checked) {
      field('noauth').hidden = false;
      return fail('ack', '如需保留账号认证，请重新输入凭据。移除凭据需要勾选确认。');
    }
    const cfg={kind,ip,port:Number(port),username,password,tls_name};
    if (isMulti()) {
      cfg.label = field('label').value.trim() || (selected === 'new' ? '住宅线路 ' + routes.length : current.label);
      if (!/^[\u4e00-\u9fffA-Za-z0-9 ._-]{1,24}$/.test(cfg.label)) return fail('label','请输入中英文、数字、空格或 . _ -，最多 24 个字符。');
      cfg.expected_ip = field('expected').value.trim();
      if (cfg.expected_ip && !ipv4(cfg.expected_ip)) return fail('expected','请填写完整的住宅出口 IPv4，或留空。');
    }
    return cfg;
  }

  async function submit(action) {
    const payload = action === 'test' || action === 'save' ? values(action) : {};
    if (!payload) return;
    if (isMulti()) payload.route = selected;
    if (action === 'save' || action === 'clear') payload.revision = current.revision;
    if (action === 'clear') payload.confirm = true;
    const turn = generation, pane = root();
    pending = true;
    pane.setAttribute('aria-busy','true');
    const controls = pane.querySelectorAll('button,input,select');
    controls.forEach(control => control.disabled = true);
    feedback(action === 'clear' ? '正在清除…' : '正在连接代理并检测出口…');
    let refresh = false, notification = '';
    const prefix = api.sample ? '演示 · ' : '';
    try {
      const result = await api.op('egress_' + action, payload);
      if (generation !== turn) return;
      if (!result?.ok) throw Error(result?.error || 'unknown');
      if (action === 'test') {
        feedback(prefix + '连接成功，诊断出口 IP 为 ' + (result.exit_ip || '未知') + '。尚未保存。', 'good');
      } else {
        refresh = true;
        if (action === 'save' && result.route) selected = result.route;
        if (action === 'clear') selected = 'default';
        notification = action === 'clear' ? '已清除代理配置' :
          action === 'save' ? '检测通过，代理配置已保存' : '重新检测通过';
      }
    } catch (error) {
      if (generation !== turn) return;
      const code = String(error?.message);
      const text = Object.hasOwn(messages, code) ? messages[code] : '操作未完成，请核对网络连接并刷新状态。';
      if (['401','403','egress_changed','egress_empty'].includes(code) || action === 'check') {
        refresh = true;
        notification = text;
      } else feedback(prefix + text,'fault');
    } finally {
      if (generation === turn) {
        pending = false;
        pane.removeAttribute('aria-busy');
        controls.forEach(control => control.disabled = false);
      }
    }
    if (!refresh || generation !== turn) return;
    if (field('password')) field('password').value = '';
    if (field('username')) field('username').value = '';
    editing = confirming = false;
    pending = true;
    try {
      await api.refresh();
      if (generation === turn) api.toast(prefix + notification);
    } catch {
      if (generation === turn) feedback(prefix + notification + '。请刷新以核对最新状态。','warn');
    } finally {
      if (generation === turn) pending = false;
    }
  }
  function chooseRoute(id) {
    if (!isMulti() || pending || (id !== 'new' && !routes.some(r => r.id === id))) return;
    if (field('password')) field('password').value = '';
    if (field('username')) field('username').value = '';
    selected = id;
    editing = id === 'new';
    confirming = false;
    const target = root();
    if (target) target.outerHTML = render({routes}, accounts);
  }
  document.addEventListener('change', event => {
    if (event.target.matches('main .egress #eg-route')) chooseRoute(event.target.value);
  });
  document.addEventListener('input', event => {
    if (!event.target.matches('main .egress input') || pending) return;
    event.target.removeAttribute('aria-invalid');
    enterEditor();
  });
  document.addEventListener('focusin', event => {
    if (event.target.matches('main .egress input') && !pending) editing = true;
  });
  document.addEventListener('click', event => {
    const btn = event.target.closest('main .egress button[data-eg]');
    if (!btn || pending || btn.disabled || !api) return;
    const action = btn.dataset.eg;
    if (action === 'new') return chooseRoute('new');
    if (action === 'cancel' && selected === 'new') return chooseRoute('default');
    if (protocols.includes(action)) return select(action);
    if (['edit','cancel','confirm','keep'].includes(action)) {
      if (field('password')) field('password').value = '';
      editing = action === 'edit';
      confirming = action === 'confirm';
      root().innerHTML = content();
      if (confirming) root().querySelector('[data-eg=keep]').focus();
      return;
    }
    if (['test','save','check','clear'].includes(action) && (action !== 'clear' || confirming)) submit(action);
  });
  window.YunduEgress = Object.freeze({
    setup(options) { api = options; },
    render, busy:() => editing || confirming || pending, reset, hide,
  });
})();
