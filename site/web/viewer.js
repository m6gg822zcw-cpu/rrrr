/* Same-origin interactive task window. It has no storage or telemetry. */
(() => {
  'use strict';
  let current = null;
  const mount = (view) => {
    if (location.protocol !== 'https:' || typeof view !== 'string' ||
        !/^[a-zA-Z0-9_-]{1,128}$/.test(view)) return false;
    if (current?.id === view) return true;
    current?.close();
    const box = document.createElement('dialog');
    box.className = 'ydv';
    box.dataset.viewer = '3.2.1';
    box.setAttribute('aria-labelledby', 'ydvTitle');
    box.innerHTML = `
      <div class="ydvTop">
        <h2 id="ydvTitle">账号授权</h2>
        <span role="status" class="ydvStatus"></span>
        <button type="button" class="ydvRetry">重连</button>
        <button type="button" class="ydvExit" aria-label="收起授权窗口">收起</button>
      </div>
      <p class="ydvSource"></p>
      <div class="ydvAssist">
        <div class="ydvGuide">
          <p class="ydvHelp" role="status"></p>
          <button type="button" class="ydvBirthConfirm" hidden>这是生日页</button>
          <button type="button" class="ydvPrevMonth" aria-label="上一个月" hidden>↑</button>
          <button type="button" class="ydvNextMonth" aria-label="下一个月" hidden>↓</button>
          <button type="button" class="ydvPaste" disabled>
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <rect x="8" y="2" width="8" height="5" rx="1.6"/><path d="M8 4.5H6a2 2 0 0 0-2 2V20a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V6.5a2 2 0 0 0-2-2h-2M9 12h6m-6 4h4"/>
            </svg>粘贴
          </button>
        </div>
        <div class="ydvPastePanel" role="group" aria-label="粘贴到 Google 登录框" hidden>
          <p class="ydvPasteNote" id="ydvHint" role="status"></p>
          <div class="ydvPasteRow">
            <input type="password" class="ydvClip" aria-label="待填入的单行内容" aria-describedby="ydvHint"
              placeholder="在这里长按粘贴" autocomplete="off" autocapitalize="off" autocorrect="off"
              spellcheck="false" enterkeyhint="done" data-1p-ignore data-lpignore="true">
            <button type="button" class="ydvAbort">取消</button>
            <button type="button" class="ydvFill" disabled>填入</button>
          </div>
        </div>
      </div>
      <div class="ydvFrame">
        <div class="ydvScroll" data-size="1">
          <canvas class="ydvCanvas" hidden aria-label="授权任务的实时画面"></canvas>
        </div>
        <div class="ydvWait"></div>
        <div class="ydvHandoff" hidden>
          <div>
            <i aria-hidden="true"></i>
            <strong role="status">正在等待 Google 跳转</strong>
            <p>无需再次输入密码。回到 AI Studio 后，云渡会检查账号状态。</p>
            <button type="button" class="ydvOriginal">查看原画面</button>
            <button type="button" class="ydvFold">收起查看任务</button>
          </div>
        </div>
        <div class="ydvPrompt" hidden>
          <div><h3>远程页面提示</h3><p></p><button type="button">取消</button><button type="button">确认</button></div>
        </div>
      </div>
      <div class="ydvControls">
        <button type="button" class="ydvZoom" aria-label="切换画面缩放">1×</button>
        <button type="button" class="ydvPan" aria-pressed="false">滚动网页</button>
        <button type="button" class="ydvType">键盘</button>
        <button type="button" data-ydkey="Backspace" aria-label="退格">⌫</button>
        <button type="button" data-ydkey="Tab">Tab</button>
        <button type="button" data-ydkey="Enter">回车</button>
        <textarea class="ydvIME" rows="1" aria-label="远程键盘" autocapitalize="off" autocomplete="off" autocorrect="off" spellcheck="false" enterkeyhint="enter"></textarea>
      </div>`;
    const el = (cls) => box.querySelector('.ydv' + cls);
    const canvas = el('Canvas'), ctx = canvas.getContext('2d', {alpha: false});
    const pad = el('Scroll'), ime = el('IME'), prompt = el('Prompt');
    const status = el('Status'), source = el('Source'), wait = el('Wait');
    let channel = null, displayed = null, pointer = null, zoom = 1, pan = false;
    let watchdog = 0, disposed = false;
    const setStatus = (line) => { status.textContent = line; };
    const originOf = (url) => {
      try {
        const u = new URL(url);
        if (u.protocol === 'https:' && !u.username && !u.password) return u.origin;
      } catch {}
      return '';
    };
    const google = origin => /^https:\/\/(?:[a-z0-9-]+\.)*google\.com$/.test(origin);
    // The upstream frame can carry a private URL, title and query. Only keep
    // an origin, a local path and a narrow page classification in memory.
    const myAccount = 'https://myaccount.google.com';
    function birthdayPage(origin, path, title) {
      if (origin !== myAccount) return '';
      const local = path.replace(/^\/u\/[0-9]+\//, '/');
      if (/^\/(?:interstitials\/)?(?:birthday|birthdate|date-of-birth|addbirthday)\/?$/.test(local))
        return 'birthday';
      // Some deployments send only an origin. Do not guess from a query
      // parameter or allow the account security/settings pages.
      if (!/^\/(?:interstitials\/?)?$/.test(local)) return '';
      const caption = typeof title === 'string' ? title.trim().slice(0, 200) : '';
      if (/^(?:add (?:your )?(?:birthday|date of birth)|birthday|(?:请)?(?:添加|填写|補充|填寫|新增)(?:您的|你的)?(?:生日|出生日期)|生年月日を追加)(?:\s+[-–—|].*)?$/i.test(caption)) return 'birthday';
      return !caption || /^(?:google account|google 账号|google 帳戶)$/i.test(caption) ? 'confirm' : '';
    }
    // These regional hosts are for display only, never trusted for input.
    const handoffOrigins = new Set((
      "ad ae al am as at az ba be bf bg bi bj bs bt by ca cat cd cf cg ch ci cl " +
      "cm cn co.ao co.bw co.ck co.cr co.id co.il co.in co.jp co.ke co.kr co.ls co.ma co.mz co.nz co.th co.tz co.ug co.uk co.uz co.ve co.vi co.za " +
      "co.zm co.zw com.af com.ag com.ar com.au com.bd com.bh com.bn com.bo com.br com.bz com.co com.cu com.cy com.do com.ec com.eg com.et com.fj com.gh com.gi com.gt com.hk " +
      "com.jm com.kh com.kw com.lb com.ly com.mm com.mt com.mx com.my com.na com.ng com.ni com.np com.om com.pa com.pe com.pg com.ph com.pk com.pr com.py com.qa com.sa com.sb " +
      "com.sg com.sl com.sv com.tj com.tr com.tw com.ua com.uy com.vc com.vn cv cz de dj dk dm dz ee es fi fm fr ga ge " +
      "gg gl gm gr gy hn hr ht hu ie im iq is it je jo kg ki kz la li lk lt lu " +
      "lv md me mg mk ml mn mu mv mw ne nl no nr nu pl pn ps pt ro rs ru rw sc " +
      "se sh si sk sm sn so sr st td tg tl tm tn to tt vu ws"
    ).split(" ").map(tld => "https://accounts.google." + tld));
    const allowed = () => !!(displayed?.trusted && channel?.ws.readyState === WebSocket.OPEN &&
                                 channel.status !== 'saving' && displayed.target === channel.target &&
                                 box.open && !document.hidden);
    const send = (data) => {
      if (!allowed() || (!prompt.hidden && data.type !== 'dialog') || draft) return false;
      if (displayed.birth) {
        if (data.type === 'text' && !/^[0-9]{1,4}$/.test(data.text)) return false;
        if (data.type === 'key' && !['ArrowUp','ArrowDown','ArrowLeft','ArrowRight',
             'Tab','Enter','Backspace','Delete','Escape'].includes(data.key)) return false;
        if (!['pointer','wheel','key','text','dialog'].includes(data.type)) return false;
      }
      channel.ws.send(JSON.stringify({...data, context: displayed.context}));
      return true;
    };
    // A draft lives only in the masked input. Never infer which field has focus in a bitmap.
    const paste = el('Paste'), panel = el('PastePanel'), clip = el('Clip'), fill = el('Fill');
    const guide = el('Guide'), note = el('PasteNote'), help = el('Help'), controls = el('Controls');
    const hint = '先点画面里的输入框，再点粘贴。内容经你的服务器传递。';
    const manual = '请长按下方输入框，选择「粘贴」。';
    const targetOK = () => allowed() && prompt.hidden && channel.status !== 'saving' &&
      displayed.origin === 'https://accounts.google.com' && !!displayed.target &&
      displayed.target === channel.target;
    let draft = null, expiry = 0;
    function discard(message = hint) {
      clearTimeout(expiry);
      draft = null;
      clip.value = '';
      clip.blur();
      note.textContent = '';
      fill.disabled = panel.hidden = true;
      controls.inert = pad.inert = guide.hidden = false;
      help.textContent = message;
      paste.disabled = !targetOK();
      updateAccess();
    }
    function refreshPaste() {
      paste.disabled = !targetOK();
      if (draft && (paste.disabled || draft.target !== displayed.target))
        discard('登录页面已变化。请重新选择输入框。');
    }
    // The remote keyboard treats control characters and WebDriver key codes as keystrokes.
    const valid = s => typeof s === 'string' && s.length > 0 && s.length <= 4096 &&
      !/[\u0000-\u001f\u007f-\u009f\u2028\u2029\ue000-\ue05d]/u.test(s);
    function stage(value) {
      if (!draft || !targetOK() || draft.target !== displayed.target) {
        clip.value = '';
        fill.disabled = true;
        return;
      }
      draft.reading = false;
      fill.disabled = !valid(value);
      if (fill.disabled) {
        clip.value = '';
        note.textContent = value ? '仅支持单行，最多 4096 字符。请分开复制各项。' : manual;
        return;
      }
      if (clip.value !== value) clip.value = value;
      note.textContent = '已遮挡 ' + Array.from(value).length + ' 个字符。核对远程光标后再填入。';
    }
    function beginPaste() {
      if (draft || !targetOK()) return false;
      ime.blur();
      pointer = null;
      controls.inert = pad.inert = guide.hidden = true;
      panel.hidden = false;
      clip.value = '';
      note.textContent = manual;
      draft = {target:displayed.target, reading:false, until:Date.now()+45000};
      expiry = setTimeout(() => discard('待填内容已清空，请重新粘贴。'), 45000);
      return true;
    }
    paste.onclick = async e => {
      if (!e.isTrusted || !beginPaste()) return;
      const d = draft;
      d.reading = true;
      try {
        if (!navigator.clipboard?.readText) return;
        note.textContent = '允许粘贴，或在下方长按粘贴。';
        const value = await navigator.clipboard.readText();
        if (d === draft && d.reading) stage(value);
      } catch {
        if (d === draft && d.reading) note.textContent = manual;
      } finally {
        d.reading = false;
      }
    };
    // Native paste works even if clipboard.readText is denied. Validate before the input
    // element can silently remove line endings. Treat each paste as one complete field.
    box.addEventListener('paste', e => {
      e.preventDefault();
      if (!draft && !beginPaste()) return;
      stage(e.clipboardData?.getData('text/plain') || '');
      if (!fill.disabled) clip.blur();
    });
    clip.onbeforeinput = e => {
      if (e.inputType?.startsWith('insertFrom') || (e.data && !valid(e.data))) {
        e.preventDefault();
        stage(e.data || '');
      }
    };
    clip.oninput = () => stage(clip.value);
    clip.ondrop = e => e.preventDefault();
    clip.onkeydown = e => {
      if (e.key === 'Enter') { e.preventDefault(); clip.blur(); }
    };
    el('Abort').onclick = () => discard();
    fill.onclick = e => {
      if (!e.isTrusted || !draft) return;
      if (!targetOK() || draft.target !== displayed.target || draft.until <= Date.now())
        return discard('登录状态已变化，请重新粘贴。');
      if (!valid(clip.value)) return stage(clip.value);
      const value = clip.value;
      discard();
      try {
        if (targetOK() && send({type:'text', text:value})) {
          help.textContent = '已发送，请核对远程输入框。下一项请单独粘贴。';
          return;
        }
      } catch {}
      help.textContent = '发送未完成。请先查看远程窗口，再决定是否重试。';
    };
    const key = (k) => {
      send({ type:'key', action:'down', key:k });
      send({ type:'key', action:'up', key:k });
    };
    const confirmBirth = el('BirthConfirm'), prev = el('PrevMonth'), next = el('NextMonth');
    const type = el('Type');
    const navKeys = controls.querySelectorAll('[data-ydkey]');
    function updateAccess() {
      const match = displayed && channel && displayed.target === channel.target;
      const saving = channel?.status === 'saving';
      const ready = !!match && !saving && prompt.hidden && !draft;
      const enabled = ready && allowed();
      const birth = !!displayed?.birth;
      const offered = ready && !birth && displayed.target.kind === 'confirm';
      type.disabled = !enabled;
      for (const b of navKeys) b.disabled = !enabled;
      confirmBirth.hidden = !offered;
      prev.hidden = next.hidden = !birth;
      prev.disabled = next.disabled = !enabled;
      paste.hidden = birth || offered;
      const mode = birth ? 'numeric' : 'text';
      if (ime.inputMode !== mode) ime.inputMode = mode;
      type.textContent = birth ? '数字键盘' : '键盘';
      if (!displayed) return;
      const origin = displayed.origin;
      source.textContent = (origin || '来源待确认') + (displayed.trusted ? '' : ' · 仅查看');
      source.classList.toggle('trusted', enabled);
      if (!match || saving) {
        setStatus(saving ? '正在保存' : '页面切换中');
        if (origin === myAccount) help.textContent = '等待新画面，暂不接收输入。';
      } else if (birth) {
        setStatus('填写生日');
        help.textContent = '轻点月份，必要时用 ↑ ↓ 和回车选择。点日期或年份后用数字键盘，核对后亲自点 Save。';
      } else if (offered) {
        setStatus('核对页面');
        help.textContent = '仅当画面要求添加本人生日时确认。此模式不接收密码或粘贴。';
      } else if (handoffOrigins.has(origin)) {
        setStatus('等待跳转');
      } else if (!displayed.trusted) {
        setStatus('只读');
        help.textContent = origin === myAccount
          ? '未识别到生日表单。请在 Google 账号的个人信息中补充生日，再重新授权。'
          : '当前页面只读，请勿输入账号或密码。';
      } else setStatus('等待本人操作');
    }
    confirmBirth.onclick = e => {
      if (!e.isTrusted || confirmBirth.hidden || !displayed || !channel ||
          channel.target !== displayed.target || displayed.origin !== myAccount ||
          displayed.target.kind !== 'confirm' || channel.status === 'saving' ||
          !prompt.hidden || document.hidden || !box.open) return;
      displayed.target.confirmed = true;
      displayed.trusted = displayed.birth = true;
      updateAccess();
    };
    prev.onclick = () => { if (displayed?.birth && !prev.disabled) key('ArrowUp'); };
    next.onclick = () => { if (displayed?.birth && !next.disabled) key('ArrowDown'); };
    const handoff = el('Handoff');
    let handoffTimer = 0;
    el('Original').onclick = () => { handoff.hidden = true; };
    el('Fold').onclick = close;
    function showHandoff(active) {
      if (!active) {
        clearTimeout(handoffTimer);
        if (handoffTimer) help.textContent = hint;
        handoffTimer = 0;
        handoff.hidden = true;
        return;
      }
      if (handoffTimer) return;
      handoff.hidden = false;
      handoff.classList.remove('slow');
      handoff.querySelector('strong').textContent = '正在等待 Google 跳转';
      handoff.querySelector('p').textContent = '无需再次输入密码。回到 AI Studio 后，云渡会检查账号状态。';
      help.textContent = '此页仅用于跳转。请勿输入任何凭据。';
      handoffTimer = setTimeout(() => {
        handoff.classList.add('slow');
        handoff.querySelector('strong').textContent = '跳转仍未完成';
        handoff.querySelector('p').textContent = '请收起窗口，检查登录任务和网络出口。收起不会取消任务。';
        help.textContent = '跳转已超过 25 秒。请收起查看登录任务。';
      }, 25000);
    }
    function clearFrame() {
      showHandoff(false);
      ime.value = '';
      ime.blur();
      canvas.width = canvas.height = 1;
      canvas.hidden = true;
      prompt.hidden = true;
      prompt.querySelector('p').textContent = '';
      pointer = displayed = null;
      source.textContent = '等待页面来源';
      source.classList.remove('trusted');
      el('Type').disabled = true;
      discard();
      updateAccess();
    }
    function stop(note) {
      clearTimeout(watchdog);
      if (channel) {
        const c = channel;
        channel = null;
        c.latest = c.meta = null;
        c.ws.onopen = c.ws.onclose = c.ws.onmessage = c.ws.onerror = null;
        c.ws.close();
      }
      clearFrame();
      setStatus('未连接');
      wait.textContent = note;
      wait.hidden = false;
      el('Retry').disabled = false;
    }
    function close() {
      if (disposed) return;
      disposed = true;
      document.removeEventListener('visibilitychange', visibility);
      window.removeEventListener('pagehide', close);
      stop('');
      current = null;
      if (box.open) box.close();
      box.remove();
    }
    function visibility() {
      if (document.hidden) stop('画面已清除。返回后点「重连」继续当前任务。');
    }
    // Decode only the current frame and a single pending replacement, even on slow phones.
    async function paint(c) {
      if (c.busy) return;
      c.busy = true;
      try {
        while (channel === c && c.latest) {
          const {meta, jpeg} = c.latest;
          c.latest = null;
          const image = new Image(), src = URL.createObjectURL(jpeg);
          try {
            image.src = src;
            await image.decode();
            if (channel !== c || !box.open || document.hidden) return;
            const origin = originOf(meta.url), regional = handoffOrigins.has(origin);
            if (!meta.target || meta.target !== c.target) continue;
            const birth = origin === myAccount && (meta.target.kind === 'birthday' ||
              (meta.target.kind === 'confirm' && meta.target.confirmed === true));
            const trusted = origin === myAccount ? birth : (!regional && google(origin));
            if (displayed?.target !== meta.target && !draft) help.textContent = hint;
            if (image.naturalWidth * image.naturalHeight > 16777216) throw Error();
            if (!trusted || (displayed && (displayed.context !== meta.context || displayed.origin !== origin))) {
              ime.blur(); ime.value = ''; pointer = null;
            }
            if (canvas.width !== image.naturalWidth || canvas.height !== image.naturalHeight) {
              canvas.width = image.naturalWidth;
              canvas.height = image.naturalHeight;
            }
            ctx.drawImage(image,0,0);
            canvas.hidden = false;
            wait.hidden = true;
            clearTimeout(watchdog);
            displayed = {context:meta.context, width:meta.width, height:meta.height, origin, trusted, birth, target:meta.target};
            refreshPaste();
            showHandoff(regional && c.status !== 'saving');
            updateAccess();
          } finally {
            URL.revokeObjectURL(src);
          }
        }
      } catch {
        if (channel === c) stop('无法显示当前画面，请重连。');
      } finally {
        c.busy = false;
      }
    }
    function receive(c, payload) {
      if (c !== channel || document.hidden) return;
      if (typeof payload !== 'string') {
        const meta = c.meta;
        c.meta = null;
        if (!meta || !(payload instanceof Blob) || payload.size > 12 * 1024 * 1024) return;
        c.latest = { meta, jpeg:payload.slice(0, payload.size, 'image/jpeg') };
        void paint(c);
        return;
      }
      let msg;
      if (payload.length > 256 * 1024) return;
      try { msg = JSON.parse(payload); } catch { return; }
      if (msg?.type === 'frame') {
        c.meta = null;
        if ([msg.width,msg.height].every(n => Number.isFinite(n) && n > 0 && n <= 16384) &&
            typeof msg.context === 'string' && msg.context && typeof msg.url === 'string') {
          const url = originOf(msg.url);
          // Invalidate pending reads before the next JPEG finishes decoding.
          const path = url ? new URL(msg.url).pathname : '';
          const kind = birthdayPage(url, path, msg.title);
          if (c.target?.context !== msg.context || c.target.origin !== url ||
              c.target.path !== path || c.target.kind !== kind)
            c.target = {context:msg.context, origin:url, path, kind};
          c.meta = {width:msg.width, height:msg.height, context:msg.context, url, target:c.target};
        } else c.target = null;
        if (displayed && displayed.target !== c.target) {
          pointer = null; ime.value = ''; ime.blur();
          updateAccess();
        }
        refreshPaste();
      } else if (msg?.type === 'status') {
        c.status = msg.status;
        if (c.status === 'saving' && displayed?.target?.confirmed) {
          displayed.target.confirmed = false;
          displayed.trusted = displayed.birth = false;
        }
        if (!allowed()) { ime.value=''; ime.blur(); pointer=null; }
        el('Type').disabled = !allowed();
        refreshPaste();
        showHandoff(c.status !== 'saving' && handoffOrigins.has(displayed?.origin));
        if (displayed) updateAccess();
        else setStatus(msg.status === 'saving' ? '正在保存' : msg.status === 'waiting' ? '等待验证' : '准备中');
      } else if (msg?.type === 'dialog') {
        ime.blur();
        prompt.hidden = !msg.dialog;
        refreshPaste();
        updateAccess();
        prompt.querySelector('p').textContent = String(msg.dialog?.message || '').slice(0, 1400);
      }
    }
    function connect() {
      if (disposed || document.hidden) return;
      stop('正在连接现有任务…');
      setStatus('连接中');
      el('Retry').disabled = true;
      let ws;
      try { ws = new WebSocket('wss://' + location.host + '/api/login-view/' + view); }
      catch { stop('无法连接授权服务。'); return; }
      const c = channel = {ws, busy:false, latest:null, meta:null};
      ws.onopen = () => {
        if (channel !== c) return;
        setStatus('已连接');
        wait.textContent = '正在等待服务器画面…';
        el('Retry').disabled = false;
      };
      ws.onmessage = e => receive(c,e.data);
      ws.onclose = ws.onerror = () => {
        if (channel === c) stop('连接已关闭。可重连，或收起窗口检查任务状态。');
      };
      watchdog = setTimeout(() => {
        if (channel === c && !displayed) stop('等待画面超时，请检查任务状态或重连。');
      }, 30000);
    }

    function setPan(value) {
      pan = value && zoom > 1;
      el('Pan').textContent = pan ? '移动画面' : '滚动网页';
      el('Pan').setAttribute('aria-pressed', String(pan));
      el('Pan').disabled = zoom === 1;
      pad.classList.toggle('move', pan);
    }
    el('Zoom').onclick = () => {
      zoom = zoom % 3 + 1;
      pad.dataset.size = String(zoom);
      el('Zoom').textContent = zoom + '×';
      setPan(zoom > 1);
      pad.scrollLeft = (pad.scrollWidth-pad.clientWidth)/2;
      pad.scrollTop = (pad.scrollHeight-pad.clientHeight)/2;
    };
    el('Pan').onclick = () => setPan(!pan);
    setPan(false);
    function point(e) {
      const b = canvas.getBoundingClientRect();
      const slot = (x, max) => Math.max(0, Math.min(max-1, Math.round(x * max)));
      return {x:slot((e.clientX-b.left)/b.width, displayed.width),
              y:slot((e.clientY-b.top)/b.height, displayed.height)};
    }
    canvas.onpointerdown = (e) => {
      if (!allowed() || !e.isPrimary || e.button !== 0 || !prompt.hidden || draft) return;
      canvas.setPointerCapture(e.pointerId);
      pointer = {id:e.pointerId, x:e.clientX, y:e.clientY, ctx:displayed.context, moved:false};
    };
    canvas.onpointermove = (e) => {
      const p = pointer;
      if (!p || p.id !== e.pointerId || !allowed() || displayed.context !== p.ctx) return;
      const dx=p.x-e.clientX, dy=p.y-e.clientY;
      if (!p.moved && Math.hypot(dx,dy) < (e.pointerType === 'touch' ? 10 : 6)) return;
      p.moved = true;
      p.x=e.clientX; p.y=e.clientY;
      if (pan) {
        pad.scrollBy(dx,dy);
      } else {
        send({type:'wheel', ...point(e), dx:dx*displayed.width/canvas.clientWidth,
              dy:dy*displayed.height/canvas.clientHeight});
      }
    };
    canvas.onpointerup = (e) => {
      const p = pointer;
      pointer = null;
      if (!p || p.moved || p.id !== e.pointerId || !allowed() || displayed.context !== p.ctx) return;
      for (const action of ['move','down','up'])
        send({type:'pointer', action, button:0, ...point(e)});
    };
    canvas.onpointercancel = () => { pointer = null; };
    canvas.oncontextmenu = e => e.preventDefault();
    canvas.addEventListener('wheel', e => {
      if (!allowed() || e.ctrlKey || pan) return;
      e.preventDefault();
      const multiplier = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? displayed.height : 1;
      send({type:'wheel',...point(e), dx:e.deltaX*multiplier, dy:e.deltaY*multiplier});
    }, {passive:false});

    // Only the explicitly focused remote keyboard forwards OS text events.
    el('Type').onclick = () => {
      if (allowed()) ime.focus({preventScroll:true});
    };
    ime.onkeydown = e => {
      if (e.isComposing) return;
      if (['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Backspace','Delete','Enter','Tab'].includes(e.key) || (displayed?.birth && e.key === 'Escape')) {
        e.preventDefault(); key(e.key);
      }
    };
    ime.onbeforeinput = e => {
      if (e.inputType?.startsWith('insertFrom')) {
        e.preventDefault();
        if (draft || beginPaste()) stage(e.dataTransfer?.getData('text/plain') || e.data || '');
        return;
      }
      if (!e.cancelable || e.isComposing) return;
      if (e.inputType === 'deleteContentBackward') { e.preventDefault(); key('Backspace'); }
      else if (['insertLineBreak','insertParagraph'].includes(e.inputType)) { e.preventDefault(); key('Enter'); }
    };
    ime.oninput = e => {
      if (e.isComposing) return;
      if (e.inputType?.startsWith('insertFrom')) {
        const value = ime.value;
        ime.value = '';
        if (draft || beginPaste()) stage(value);
        return;
      }
      if (ime.value) send({type:'text',text:ime.value});
      ime.value='';
    };
    ime.oncompositionend = () => {
      if (ime.value) send({type:'text',text:ime.value});
      ime.value='';
    };
    ime.onblur = () => { ime.value=''; };
    for (const button of box.querySelectorAll('[data-ydkey]')) {
      button.addEventListener('mousedown',e=>e.preventDefault());
      button.onclick = () => key(button.dataset.ydkey);
    }
    prompt.querySelectorAll('button').forEach((b,i) => b.onclick = () =>
      send({type:'dialog', accept:i === 1, text:''}));
    el('Exit').onclick = close;
    el('Retry').onclick = connect;
    box.addEventListener('click', e => e.stopPropagation());
    box.addEventListener('close', close);
    box.addEventListener('cancel', e => { e.preventDefault(); if (draft) discard(); else close(); });
    document.body.append(box);
    current = {id:view,close};
    document.addEventListener('visibilitychange', visibility);
    window.addEventListener('pagehide', close);
    box.showModal();
    connect();
    return true;
  };
  window.YunduView = Object.freeze({
    version: '3.2.1',
    open: mount,
    close: () => current?.close(),
    active: () => current?.id || '',
  });
})();
