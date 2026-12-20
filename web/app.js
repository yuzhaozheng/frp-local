/* FRP 隧道台 前端逻辑 */
(function () {
  'use strict';

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const ICONS = {
    refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    play: '<path d="M7 4.5v15l12-7.5z" fill="currentColor" stroke="none"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="1.5" fill="currentColor" stroke="none"/>',
    restart: '<path d="M3 12a9 9 0 0 1 15.5-6.2L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-15.5 6.2L3 16"/><path d="M3 21v-5h5"/>',
    log: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8M8 17h6"/>',
    edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z"/>',
    trash: '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6M14 11v6"/>',
    copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    close: '<path d="M18 6 6 18M6 6l12 12"/>',
    server: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01M11 7.5h6M11 16.5h6"/>',
    terminal: '<path d="m4 17 6-6-6-6"/><path d="M12 19h8"/>',
    alert: '<path d="M12 9v4M12 17h.01"/><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
    sliders: '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3"/><path d="M1 14h6M9 8h6M17 16h6"/>',
    logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/>',
    eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    eyeOff: '<path d="M9.9 4.24A9.1 9.1 0 0 1 12 4c6.5 0 10 8 10 8a18.5 18.5 0 0 1-2.16 3.19"/><path d="M6.61 6.61A18.4 18.4 0 0 0 2 12s3.5 8 10 8a9.7 9.7 0 0 0 5.39-1.61"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><path d="m2 2 20 20"/>',
    plug: '<path d="M9 2v6M15 2v6"/><path d="M6 8h12v3a6 6 0 0 1-6 6 6 6 0 0 1-6-6z"/><path d="M12 17v5"/>',
    link: '<circle cx="5" cy="6" r="2.5"/><circle cx="19" cy="18" r="2.5"/><path d="M7.5 6H15a4 4 0 0 1 4 4v5.5"/><path d="M16.5 18H9a4 4 0 0 1-4-4V8.5"/>',
    box: '<path d="M21 8l-9-5-9 5v8l9 5 9-5z"/><path d="M3 8l9 5 9-5"/><path d="M12 13v8"/>',
  };

  function icon(name) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (ICONS[name] || '') + '</svg>';
  }

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtTime(iso) {
    if (!iso) return '–';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, '0');
    return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
  }

  function fmtUptime(text) {
    if (!text) return '';
    const m = /^(?:(\d+)-)?(\d+):(\d+):(\d+)$/.exec(text.trim());
    if (!m) return text;
    const parts = [];
    if (m[1]) parts.push(parseInt(m[1], 10) + ' 天');
    const h = parseInt(m[2], 10), mi = parseInt(m[3], 10);
    if (h) parts.push(h + ' 小时');
    if (mi) parts.push(mi + ' 分');
    if (!parts.length) parts.push(parseInt(m[4], 10) + ' 秒');
    return parts.join(' ');
  }

  const state = {
    data: null,
    server: undefined,
    authenticated: false,
    loadingState: false,
    pendingReload: false,
    pendingServer: false,
    serverLoading: false,
    serverLoadedAt: 0,
    busy: new Set(),
    projectBusy: new Set(),
    dockerBusy: false,
    bulkBusy: false,
    modal: null,
    confirmResolve: null,
    logTimer: null,
    serverLogKeyword: '',
    serverLogLines: 200,
    view: 'tunnels',
    searchQuery: '',
    statusFilter: 'all',
  };

  // ------------------------------------------------------------------
  // 工作区切换：隧道链路 / 本机项目 / 服务器服务
  // ------------------------------------------------------------------

  const VIEWS = {
    tunnels: {
      title: '隧道链路',
      desc: '本机服务穿过 frps 服务器，暴露为公网入口',
      searchPlaceholder: '搜索隧道名称、端口或入口…',
      actionLabel: '新增隧道',
      unit: '条隧道',
      itemSelector: '#tunnel-list .tunnel-row',
    },
    projects: {
      title: '本机项目',
      desc: '统一管理本机程序的启动、自启与运行日志',
      searchPlaceholder: '搜索项目名称、命令、目录或端口…',
      actionLabel: '新增项目',
      unit: '个项目',
      itemSelector: '#project-list .project-row',
    },
    server: {
      title: '服务器服务',
      desc: '交换服务器 frps 状态与服务器上的 Docker 容器',
      searchPlaceholder: '搜索容器名称、镜像或端口…',
      actionLabel: '刷新服务器',
      unit: '个容器',
      itemSelector: '#docker-body .docker-card',
    },
  };

  function initialView() {
    const hash = String(window.location.hash || '').replace(/^#/, '');
    if (VIEWS[hash]) return hash;
    try {
      const saved = window.localStorage.getItem('frp-console-view');
      if (VIEWS[saved]) return saved;
    } catch (e) { /* 本地存储不可用时使用默认视图 */ }
    return 'tunnels';
  }

  function switchView(view, opts) {
    if (!VIEWS[view]) view = 'tunnels';
    opts = opts || {};
    state.view = view;
    const meta = VIEWS[view];

    $$('.nav-item[data-view]').forEach(function (item) {
      const active = item.dataset.view === view;
      item.classList.toggle('is-active', active);
      if (active) item.setAttribute('aria-current', 'page');
      else item.removeAttribute('aria-current');
    });

    $$('[data-view-panel]').forEach(function (panel) {
      const active = panel.dataset.viewPanel === view;
      panel.hidden = !active;
      panel.classList.remove('is-active');
      if (active) {
        // 重新触发入场动画
        void panel.offsetWidth;
        panel.classList.add('is-active');
      }
    });

    const eyebrow = $('#page-eyebrow');
    if (eyebrow) eyebrow.textContent = meta.title;
    const title = $('#page-title');
    if (title) title.textContent = meta.title;
    const desc = $('#page-desc');
    if (desc) desc.textContent = meta.desc;
    const search = $('#global-search');
    if (search) search.placeholder = meta.searchPlaceholder;
    const addBtn = $('#add-btn');
    if (addBtn) {
      addBtn.innerHTML = icon(view === 'server' ? 'refresh' : 'plus') + '<span>' + meta.actionLabel + '</span>';
      addBtn.title = meta.actionLabel;
    }

    if (!opts.silent) {
      try { window.localStorage.setItem('frp-console-view', view); } catch (e) { /* 忽略 */ }
      try { window.history.replaceState(null, '', '#' + view); } catch (e) { /* 忽略 */ }
      if (window.innerWidth <= 920) window.scrollTo({ top: 0, behavior: 'smooth' });
    }
    applyListFilter();
  }

  function setText(id, text) {
    const el = $(id);
    if (el) el.textContent = text;
  }


  function setNavMeta(view, countText, dotCls) {
    setText('#nav-count-' + view, countText);
    const dot = $('#nav-dot-' + view);
    if (dot) dot.className = 't-dot ' + dotCls;
  }

  // 左侧导航的计数、状态点与副标题（总览信息只在这里出现一次）
  function renderOverview() {
    const d = state.data;
    if (d && d.summary) {
      const sm = d.summary;
      const tunnels = d.tunnels || [];
      const projects = d.projects || [];
      const activeProjects = projects.filter(function (p) { return p.active; }).length;
      const autostartProjects = projects.filter(function (p) { return p.auto_start; }).length;
      const probeTotal = sm.total - (sm.public_warn || 0);
      const hasWarnTunnel = tunnels.some(function (t) { return statusBits(t).warn; });
      const hasWarnProject = projects.some(function (p) {
        return p.state === 'starting' || p.state === 'external' || p.state === 'waiting';
      });

      setNavMeta('tunnels', sm.running + '/' + sm.total,
        sm.total === 0 ? 'idle' : (hasWarnTunnel ? 'warn' : (sm.running > 0 ? 'ok' : 'idle')));
      setText('#nav-desc-tunnels', sm.total
        ? '本机 ' + sm.local_ok + '/' + sm.total + ' · 公网 ' +
          (probeTotal > 0 ? sm.public_ok + '/' + probeTotal : '不可探测') +
          (hasWarnTunnel ? ' · 需关注' : '')
        : '本机服务 → 公网入口');

      setNavMeta('projects', activeProjects + '/' + projects.length,
        projects.length === 0 ? 'idle' : (hasWarnProject ? 'warn' : (activeProjects > 0 ? 'ok' : 'idle')));
      setText('#nav-desc-projects', projects.length
        ? activeProjects + ' 运行中 · ' + autostartProjects + ' 已自启' + (hasWarnProject ? ' · 需关注' : '')
        : '程序启动 · 自启 · 日志');
    }

    const s = state.server;
    if (s === undefined || s === null) {
      setNavMeta('server', '–', 'idle');
      setText('#nav-desc-server', '正在查询 frps 与容器…');
    } else if (!s.ok) {
      setNavMeta('server', '–', 'bad');
      setText('#nav-desc-server', '服务器未连接 · 点击查看');
    } else {
      const docker = s.docker || {};
      const total = docker.total != null ? docker.total : ((docker.containers || []).length);
      const running = docker.running || 0;
      setText('#nav-desc-server', (s.active ? 'frps 运行中' : 'frps 未运行') +
        (s.connections != null ? ' · 连接 ' + s.connections : '') +
        (docker.available ? ' · Docker 容器' : ''));
      if (docker.available) {
        setNavMeta('server', running + '/' + total,
          !s.active ? 'bad' : (total > 0 && running < total ? 'warn' : 'ok'));
      } else {
        setNavMeta('server', s.active ? '在线' : '离线', s.active ? 'ok' : 'bad');
      }
    }
  }

  // 搜索 + 状态筛选（只作用于当前视图的清单）
  function applyListFilter() {
    const meta = VIEWS[state.view] || VIEWS.tunnels;
    const items = $$(meta.itemSelector);
    const query = state.searchQuery;
    const filter = state.statusFilter;
    let visible = 0;

    items.forEach(function (item) {
      let match = true;
      if (filter === 'running') match = item.classList.contains('running') || item.classList.contains('ok');
      else if (filter === 'warn') match = item.classList.contains('warn');
      else if (filter === 'stopped') match = item.classList.contains('stopped') || item.classList.contains('idle');
      if (match && query) {
        match = item.textContent.toLowerCase().replace(/\s+/g, ' ').indexOf(query) !== -1;
      }
      if (match) {
        item.removeAttribute('data-filter-hidden');
        visible += 1;
      } else {
        item.setAttribute('data-filter-hidden', '1');
      }
    });

    const unmanaged = $('.unmanaged-note');
    if (unmanaged) {
      if (query || filter !== 'all') unmanaged.setAttribute('data-filter-hidden', '1');
      else unmanaged.removeAttribute('data-filter-hidden');
    }

    const filtering = !!query || filter !== 'all';
    const empty = $('#filter-empty');
    if (empty) empty.hidden = !(filtering && items.length > 0 && visible === 0);
    setText('#filter-result', items.length
      ? (filtering ? '显示 ' + visible + ' / ' + items.length + ' ' + meta.unit : '共 ' + items.length + ' ' + meta.unit)
      : '');
  }

  function clearListFilter() {
    state.searchQuery = '';
    state.statusFilter = 'all';
    const search = $('#global-search');
    if (search) search.value = '';
    $$('[data-status-filter]').forEach(function (btn) {
      btn.classList.toggle('is-active', btn.dataset.statusFilter === 'all');
    });
    applyListFilter();
  }

  // ------------------------------------------------------------------
  // 网络
  // ------------------------------------------------------------------

  async function request(path, opts) {
    opts = opts || {};
    const init = { method: opts.method || 'GET', headers: {}, cache: 'no-store' };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch (e) {
      return { status: 0, json: { ok: false, code: 'network', error: '无法连接面板后端，请确认面板仍在运行', message: '无法连接面板后端，请确认面板仍在运行' } };
    }
    let json = null;
    try { json = await res.json(); } catch (e) { json = null; }
    if (!json) json = { ok: false, error: '服务返回了无法解析的内容（HTTP ' + res.status + '）' };
    return { status: res.status, json: json };
  }

  async function api(path, opts) {
    const r = await request(path, opts);
    if (r.status === 401 && path.indexOf('/api/auth/') !== 0) {
      handleSessionExpired();
    }
    if (r.status === 0 || r.json.ok === false) {
      const msg = r.json.error || r.json.message || ('请求失败（HTTP ' + r.status + '）');
      const err = new Error(msg);
      err.payload = r.json;
      err.status = r.status;
      throw err;
    }
    return r.json;
  }

  // ------------------------------------------------------------------
  // 登录 / 会话
  // ------------------------------------------------------------------

  function setLoginError(message) {
    const box = $('#login-error');
    if (!box) return;
    box.textContent = message || '';
    box.classList.toggle('show', !!message);
  }

  function showLogin(message) {
    state.authenticated = false;
    state.data = null;
    state.server = undefined;
    state.serverLoadedAt = 0;
    state.loadingState = false;
    state.pendingReload = false;
    state.pendingServer = false;
    state.serverLoading = false;
    closeModal();
    const app = $('#app-shell');
    const login = $('#login-screen');
    if (app) app.hidden = true;
    if (login) login.hidden = false;
    setLoginError(message || '');
    const input = $('#login-key');
    if (input) {
      input.value = '';
      setTimeout(function () { try { input.focus(); } catch (e) {} }, 40);
    }
  }

  function handleSessionExpired() {
    if (!state.authenticated) return;
    showLogin('登录已过期，请重新输入访问密钥');
  }

  async function checkAuth() {
    const r = await request('/api/auth/status');
    if (r.status === 0) {
      showLogin('无法连接面板后端，请确认面板仍在运行');
      return;
    }
    if (r.status === 404) {
      showLogin('面板后端版本较旧，请关闭并重新启动面板以启用访问密钥登录');
      return;
    }
    if (r.json && r.json.authenticated === true) {
      enterApp();
    } else {
      showLogin('');
    }
  }

  function enterApp() {
    state.authenticated = true;
    const login = $('#login-screen');
    const app = $('#app-shell');
    if (login) login.hidden = true;
    if (app) app.hidden = false;
    setLoginError('');
    loadState({ thenServer: true });
  }

  async function submitLogin(e) {
    if (e) e.preventDefault();
    const input = $('#login-key');
    const btn = $('#login-submit');
    const key = input ? input.value.trim() : '';
    if (!key) {
      setLoginError('请输入访问密钥');
      if (input) input.focus();
      return;
    }
    setLoginError('');
    if (btn) { btn.disabled = true; btn.textContent = '验证中…'; }
    try {
      await api('/api/auth/login', { method: 'POST', body: { key: key } });
      if (input) input.value = '';
      enterApp();
      toast('登录成功', 'ok', 1800);
    } catch (err) {
      setLoginError(err.message || '登录失败');
      if (input) { input.focus(); input.select(); }
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '进入控制台'; }
    }
  }

  async function logout() {
    try {
      await api('/api/auth/logout', { method: 'POST', body: {} });
    } catch (e) {
      // 即使网络失败也回到登录页
    }
    showLogin('');
    toast('已退出登录', 'ok', 1800);
  }

  function toggleLoginKeyVisibility() {
    const input = $('#login-key');
    const btn = $('#login-toggle');
    if (!input || !btn) return;
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    btn.innerHTML = icon(show ? 'eyeOff' : 'eye');
    btn.title = show ? '隐藏密钥' : '显示密钥';
  }

  // ------------------------------------------------------------------
  // Toast / 复制
  // ------------------------------------------------------------------

  function toast(message, kind, timeout) {
    kind = kind || 'ok';
    const root = $('#toast-root');
    const el = document.createElement('div');
    el.className = 'toast ' + kind;
    const ic = kind === 'error' || kind === 'warn' ? 'alert' : 'check';
    el.innerHTML = icon(ic) + '<span>' + esc(message) + '</span>';
    root.appendChild(el);
    const ttl = timeout || (kind === 'error' ? 5200 : 3600);
    setTimeout(function () {
      el.classList.add('leaving');
      setTimeout(function () { el.remove(); }, 230);
    }, ttl);
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      toast('已复制：' + text, 'ok', 1800);
    } catch (e) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
        toast('已复制：' + text, 'ok', 1800);
      } catch (err) {
        toast('复制失败，请手动选择复制', 'error');
      }
    }
  }

  // ------------------------------------------------------------------
  // 状态加载
  // ------------------------------------------------------------------

  async function loadState(opts) {
    opts = opts || {};
    if (!state.authenticated) return;
    if (state.loadingState) {
      state.pendingReload = true;
      if (opts.thenServer) state.pendingServer = true;
      return;
    }
    state.loadingState = true;
    try {
      const data = await api('/api/state');
      if (!state.authenticated) return;
      state.data = data;
      if (state.server === undefined && data.server) state.server = data.server;
      renderAll();
    } catch (e) {
      if (e && (e.status === 401 || (e.payload && e.payload.code === 'unauthorized'))) return;
      if (!state.data && state.authenticated) renderFatal(e.message);
    } finally {
      state.loadingState = false;
    }
    if (!state.authenticated) return;
    if (state.pendingReload) {
      const needServer = state.pendingServer;
      state.pendingReload = false;
      state.pendingServer = false;
      loadState({ thenServer: needServer });
    } else if (opts.thenServer) {
      loadServer(false);
    }
  }

  async function loadServer(force) {
    if (!state.authenticated || state.serverLoading) return;
    state.serverLoading = true;
    const btn = $('#server-refresh-btn');
    if (btn) btn.classList.add('spinning');
    try {
      const r = await request('/api/server/status' + (force ? '?force=1' : ''));
      if (r.status === 401) {
        handleSessionExpired();
        return;
      }
      if (!state.authenticated) return;
      state.server = r.json;
      state.serverLoadedAt = Date.now();
      renderServer();
      renderDocker();
      renderOverview();
      applyListFilter();
    } catch (e) {
      if (!state.authenticated) return;
      state.server = { ok: false, code: 'network', message: e.message || '无法获取服务器状态' };
      renderServer();
      renderDocker();
      renderOverview();
      applyListFilter();
    } finally {
      state.serverLoading = false;
      if (btn) btn.classList.remove('spinning');
    }
  }

  // ------------------------------------------------------------------
  // 渲染：总览
  // ------------------------------------------------------------------

  function renderFatal(message) {
    const list = $('#tunnel-list');
    list.innerHTML = '<div class="empty-state">' + icon('alert') + '<h3>面板暂时不可用</h3><p>' + esc(message) + '</p><button class="btn primary" data-act="retry-state">重新加载</button></div>';
  }

  function renderAll() {
    const d = state.data;
    if (!d) return;
    const s = d.settings;
    const sub = $('#brand-sub');
    sub.textContent = s.frpc_bin + '  →  ' + s.server_addr + ':' + s.server_port + '  ·  v' + d.app.version;
    sub.title = sub.textContent;

    renderTicker();
    renderAutostartChip();
    renderTunnels();
    renderProjects();
    renderEnv();
    if (state.server !== undefined) {
      renderServer();
      renderDocker();
    }
    renderOverview();
    applyListFilter();
  }

  function renderTicker() {
    const d = state.data;
    if (!d) return;
    const sm = d.summary;
    const set = (id, text, cls) => {
      const item = $(id).closest('.ticker-item');
      const dot = $('.t-dot', item);
      dot.className = 't-dot ' + cls;
      $(id).textContent = text;
    };
    const procCls = sm.total === 0 ? 'idle' : sm.running === sm.total ? 'ok' : sm.running === 0 ? 'bad' : 'warn';
    set('#tick-process', sm.running + '/' + sm.total, procCls);
    const localCls = sm.total === 0 ? 'idle' : sm.local_ok === sm.total ? 'ok' : sm.local_ok === 0 ? 'bad' : 'warn';
    set('#tick-local', sm.local_ok + '/' + sm.total, localCls);
    const probeTotal = sm.total - (sm.public_warn || 0);
    const pubCls = probeTotal <= 0 ? 'idle' : sm.public_ok === probeTotal ? 'ok' : sm.public_ok === 0 ? 'bad' : 'warn';
    set('#tick-public', probeTotal > 0 ? sm.public_ok + '/' + probeTotal : '–', pubCls);
  }

  function renderAutostartChip() {
    const chip = $('#autostart-chip');
    const a = state.data.autostart || {};
    chip.disabled = !a.supported;
    chip.classList.toggle('on', !!a.installed);
    $('#autostart-chip-text').textContent = a.supported ? ('开机自启 · ' + (a.installed ? '已开启' : '未开启')) : '开机自启不可用';
    chip.title = a.supported ? (a.installed ? '已开启（点击关闭）· ' + a.path : '未开启（点击开启）· 登录 Windows 后自动启动面板和自启隧道') : '仅支持 Windows';
  }

  function statusBits(t) {
    const running = !!t.running;
    const pub = t.public || {};
    const local = t.local || {};
    const log = t.log || {};
    const warn = running && (pub.ok === false || local.ok === false || log.log_state === 'error');
    return { running, pub, local, log, warn };
  }

  function endpointHtml(t) {
    const ep = t.public_endpoint || {};
    const display = ep.display || '未配置';
    const url = ep.url || '';
    const copyVal = display;
    const label = t.type === 'http' ? '公网入口' : (t.type === 'udp' ? '公网入口' : '公网端口');
    const addr = t.type === 'http' && url
      ? '<a class="ep-addr" href="' + esc(url) + '" target="_blank" rel="noreferrer" title="' + esc(url) + '">' + esc(display) + '</a>'
      : '<span class="ep-addr" title="' + esc(display) + '">' + esc(display) + '</span>';
    return '<span class="ep-label">' + label +
      '<button class="copy-link" type="button" data-copy="' + esc(copyVal) + '" title="复制公网入口" aria-label="复制公网入口">' + icon('copy') + '</button></span>' + addr;
  }

  function tunnelRow(t) {
    const bits = statusBits(t);
    const running = bits.running, pub = bits.pub, local = bits.local, log = bits.log;
    const busy = state.busy.has(t.id);
    const stateCls = running ? (bits.warn ? 'warn' : 'running') : 'stopped';

    const localCls = local.ok ? 'ok' : (running ? 'bad' : '');
    const localText = local.ok
      ? '本机服务 可连通' + (local.ms != null ? ' · ' + local.ms + 'ms' : '')
      : '本机服务 ' + (local.detail || '不可达');

    let pubCls = '', pubText = '';
    if (pub.ok === true) {
      pubCls = 'ok';
      pubText = '公网 ' + (pub.detail || '可连通') + (pub.ms != null ? ' · ' + pub.ms + 'ms' : '');
    } else if (pub.ok === null) {
      pubText = pub.detail || 'UDP 无法主动探测';
    } else {
      pubCls = running ? 'bad' : '';
      pubText = '公网 ' + (pub.detail || '不可达');
    }

    const cableCls = 'cable' + (running ? ' live' : '') + (bits.warn ? ' warn' : '');
    const ep = t.public_endpoint || {};

    let actionBtn;
    if (running) {
      actionBtn = '<button class="btn small ghost" type="button" data-act="stop" data-id="' + esc(t.id) + '"' + (busy ? ' disabled' : '') + ' title="停止这条隧道">' + icon('stop') + '停止</button>';
    } else {
      actionBtn = '<button class="btn small primary" type="button" data-act="start" data-id="' + esc(t.id) + '"' + (busy ? ' disabled' : '') + ' title="启动这条隧道">' + icon('play') + '启动</button>';
    }

    let metaExtra = '';
    if (running) {
      metaExtra += '<span class="pid-tag">PID ' + esc((t.pids || []).join(', ')) + '</span>';
      if (t.adopted) metaExtra += '<span class="adopt-tag" title="该进程由旧脚本或旧配置启动，面板已识别并接管；重启后会使用面板生成的配置">已接管旧进程</span>';
    } else {
      metaExtra += '<span class="pid-tag stopped-tag">未运行</span>';
    }
    if (log.log_state === 'error') {
      metaExtra += '<span class="adopt-tag error-tag" title="' + esc(log.last_error || '') + '">日志异常</span>';
    }
    if (busy) metaExtra += '<span class="adopt-tag">处理中…</span>';

    const note = t.note ? '<p class="tunnel-note" title="' + esc(t.note) + '">' + esc(t.note) + '</p>' : '<p class="tunnel-note">&nbsp;</p>';

    return '' +
      '<article class="tunnel-row ' + stateCls + '" data-row="' + esc(t.id) + '">' +
        '<div class="tunnel-id">' +
          '<div class="tunnel-title">' +
            '<span class="state-dot"></span>' +
            '<h3>' + esc(t.name) + '</h3>' +
            '<span class="type-chip ' + esc(t.type) + '">' + esc(String(t.type).toUpperCase()) + '</span>' +
          '</div>' +
          note +
          '<div class="tunnel-meta">' + metaExtra + '</div>' +
        '</div>' +
        '<div class="link">' +
          '<div class="endpoint local" title="本机目标服务">' +
            '<span class="ep-label">本机服务</span>' +
            '<span class="ep-addr">' + esc((t.local_ip || '127.0.0.1') + ':' + t.local_port) + '</span>' +
            '<span class="ep-state ' + localCls + '"><i class="ep-dot"></i>' + esc(localText) + '</span>' +
          '</div>' +
          '<div class="' + cableCls + '" aria-hidden="true"><i class="plug"></i><span class="wire"></span><i class="plug"></i></div>' +
          '<div class="endpoint remote" title="服务器公网入口">' +
            endpointHtml(t) +
            '<span class="ep-state ' + pubCls + '"><i class="ep-dot"></i>' + esc(pubText) + '</span>' +
          '</div>' +
        '</div>' +
        '<div class="row-actions">' +
          '<label class="switch" title="开机自启动：登录 Windows 后面板自动拉起该隧道，异常退出时自动重启">' +
            '<input type="checkbox" data-role="autostart" data-id="' + esc(t.id) + '"' + (t.auto_start ? ' checked' : '') + (busy ? ' disabled' : '') + '>' +
            '<span class="track"></span><span>自启</span>' +
          '</label>' +
          actionBtn +
          '<button class="icon-btn" type="button" data-act="restart" data-id="' + esc(t.id) + '" title="重启" aria-label="重启 ' + esc(t.name) + '"' + (busy ? ' disabled' : '') + '>' + icon('restart') + '</button>' +
          '<button class="icon-btn" type="button" data-act="log" data-id="' + esc(t.id) + '" title="查看日志" aria-label="查看日志 ' + esc(t.name) + '">' + icon('log') + '</button>' +
          '<button class="icon-btn" type="button" data-act="edit" data-id="' + esc(t.id) + '" title="编辑" aria-label="编辑 ' + esc(t.name) + '">' + icon('edit') + '</button>' +
          '<button class="icon-btn danger" type="button" data-act="delete" data-id="' + esc(t.id) + '" title="删除" aria-label="删除 ' + esc(t.name) + '">' + icon('trash') + '</button>' +
        '</div>' +
      '</article>';
  }

  function renderTunnels() {
    const list = $('#tunnel-list');
    const tunnels = (state.data && state.data.tunnels) || [];
    if (!tunnels.length) {
      list.innerHTML = '<div class="empty-state">' + icon('link') +
        '<h3>还没有隧道</h3>' +
        '<p>添加一条隧道，把本机端口映射到服务器公网入口。首次使用会自动从 frp 目录导入已有配置。</p>' +
        '<button class="btn primary" type="button" data-act="add-empty">' + icon('plus') + '新增第一条隧道</button></div>';
      applyListFilter();
      return;
    }
    list.innerHTML = tunnels.map(tunnelRow).join('') + unmanagedNoteHtml();
    applyListFilter();
  }

  function unmanagedNoteHtml() {
    const u = state.data && state.data.unmanaged;
    if (!u || !u.count) return '';
    const items = (u.processes || []).map(function (p) {
      return '<li>PID <strong>' + esc(p.pid) + '</strong> · <code>' + esc(p.config || p.cmdline || '无法读取命令行') + '</code></li>';
    }).join('');
    return '<div class="unmanaged-note">' + icon('alert') +
      '<div><strong>另外检测到 ' + esc(u.count) + ' 个未纳管的 frpc 进程</strong>' +
      '<p>它们没有对应到上面的隧道，可能是从其他目录启动的 frpc。为避免重复注册，请确认这些进程的用途：</p>' +
      '<ul>' + items + '</ul></div></div>';
  }

  // ------------------------------------------------------------------
  // 渲染：本机项目
  // ------------------------------------------------------------------

  function findProject(id) {
    if (!state.data) return null;
    return (state.data.projects || []).find(function (p) { return p.id === id; }) || null;
  }

  function projectRow(p) {
    const busy = state.projectBusy.has(p.id);
    const st = p.state || 'stopped';
    const waiting = st === 'waiting';
    const rowCls = st === 'running' ? 'running' : (st === 'starting' || st === 'external' || waiting ? 'warn' : 'stopped');
    const dotCls = st === 'running' ? 'ok' : (st === 'starting' || st === 'external' || waiting ? 'warn' : 'idle');
    let actionBtn;
    if (p.managed) {
      const stopTitle = p.adopted ? '停止已接管的外部进程（PID ' + p.pid + '）' : '停止由面板启动的进程';
      actionBtn = '<button class="btn small ghost" type="button" data-pact="stop" data-id="' + esc(p.id) + '"' + (busy ? ' disabled' : '') + ' title="' + esc(stopTitle) + '">' + icon('stop') + '停止</button>';
    } else if (p.external) {
      actionBtn = '<button class="btn small ghost" type="button" disabled title="端口被面板之外的程序占用，面板无法停止它">' + icon('alert') + '外部占用</button>';
    } else {
      const startTitle = p.requires_docker ? '启动这个项目（会先确保 Docker 就绪）' : '启动这个项目';
      actionBtn = '<button class="btn small primary" type="button" data-pact="start" data-id="' + esc(p.id) + '"' + (busy ? ' disabled' : '') + ' title="' + startTitle + '">' + icon('play') + '启动</button>';
    }
    const meta = [];
    if (p.pid) meta.push('<span class="pid-tag">PID ' + esc(p.pid) + '</span>');
    if (p.adopted) {
      const adoptedTip = '该进程由外部正常启动，面板已根据端口与命令行匹配接管；可直接停止或重启';
      meta.push('<span class="adopt-tag adopted-tag" title="' + esc(adoptedTip) + '">已接管 · ' + esc(p.process_name || '外部进程') + '</span>');
    }
    if (p.port) {
      meta.push('<span class="pid-tag ' + (p.port_ok ? '' : 'stopped-tag') + '" title="' + esc(p.port_detail || '') + '">端口 ' + esc(p.port) + ' · ' + (p.port_ok ? '可连通' : '未监听') + '</span>');
    } else {
      meta.push('<span class="pid-tag stopped-tag">未配置端口</span>');
    }
    (p.related_tunnels || []).forEach(function (t) {
      meta.push('<span class="adopt-tag" title="本机端口对应的隧道">→ ' + esc(t.name) + '</span>');
    });
    if (p.requires_docker) {
      const dockerTip = p.docker_ready ? '启动前会确认 Docker 已就绪' : (p.docker_message || '启动前会先拉起 Docker Desktop 并等待引擎就绪');
      meta.push('<span class="adopt-tag docker-dependency-tag' + (p.docker_ready ? '' : ' waiting') + '" title="' + esc(dockerTip) + '">依赖 Docker</span>');
    }
    if (p.managed && st === 'starting') meta.push('<span class="adopt-tag">等待端口就绪…</span>');
    if (p.external) meta.push('<span class="adopt-tag">端口被其他程序占用</span>');
    if (busy) meta.push('<span class="adopt-tag">处理中…</span>');
    return '' +
      '<article class="project-row ' + rowCls + '" data-project-row="' + esc(p.id) + '">' +
        '<div class="project-id">' +
          '<div class="project-title">' +
            '<span class="state-dot"></span>' +
            '<h3 title="' + esc(p.name) + '">' + esc(p.name) + '</h3>' +
            '<span class="project-chip ' + rowCls + '">' + esc(p.state_label || st) + '</span>' +
          '</div>' +
          (p.note ? '<p class="project-note" title="' + esc(p.note) + '">' + esc(p.note) + '</p>' : '<p class="project-note">&nbsp;</p>') +
          '<div class="project-meta">' + meta.join('') + '</div>' +
        '</div>' +
        '<div class="project-body">' +
          '<code class="project-cmd" title="' + esc(p.command) + '">' + esc(p.command) + '</code>' +
          '<span class="project-dir" title="' + esc(p.work_dir) + '">' + esc(p.work_dir) + '</span>' +
        '</div>' +
        '<div class="project-actions">' +
          '<label class="switch" title="开机自启：面板启动时自动拉起该项目，异常退出按退避间隔重试">' +
            '<input type="checkbox" data-prole="autostart" data-id="' + esc(p.id) + '"' + (p.auto_start ? ' checked' : '') + (busy ? ' disabled' : '') + '>' +
            '<span class="track"></span><span>自启</span>' +
          '</label>' +
          actionBtn +
          '<button class="icon-btn" type="button" data-pact="restart" data-id="' + esc(p.id) + '" title="重启" aria-label="重启 ' + esc(p.name) + '"' + ((!p.managed || busy) ? ' disabled' : '') + '>' + icon('restart') + '</button>' +
          '<button class="icon-btn" type="button" data-pact="log" data-id="' + esc(p.id) + '" title="查看日志" aria-label="查看日志 ' + esc(p.name) + '">' + icon('log') + '</button>' +
          '<button class="icon-btn" type="button" data-pact="edit" data-id="' + esc(p.id) + '" title="编辑" aria-label="编辑 ' + esc(p.name) + '"' + (busy ? ' disabled' : '') + '>' + icon('edit') + '</button>' +
          '<button class="icon-btn danger" type="button" data-pact="delete" data-id="' + esc(p.id) + '" title="删除" aria-label="删除 ' + esc(p.name) + '"' + (busy ? ' disabled' : '') + '>' + icon('trash') + '</button>' +
        '</div>' +
      '</article>';
  }

  function renderProjectDocker() {
    if (!state.data) return;
    const info = state.data.docker || {};
    const badge = $('#project-docker-status');
    const btn = $('#start-docker-btn');
    const active = state.dockerBusy || !!info.starting;
    let cls = 'idle';
    let label = 'Docker 未检测';
    if (active) {
      cls = 'warn';
      label = 'Docker 启动中…';
    } else if (info.ready) {
      cls = 'ok';
      label = 'Docker 已就绪';
    } else if (info.available) {
      cls = 'warn';
      label = 'Docker 未运行';
    } else {
      label = 'Docker 不可用';
    }
    if (badge) {
      badge.className = 'docker-status ' + cls;
      badge.textContent = label;
      badge.title = info.message || '本机 Docker Desktop 状态';
    }
    if (btn) {
      const canStart = !state.dockerBusy && !info.starting && !!info.available && !info.ready;
      btn.disabled = !canStart;
      btn.classList.toggle('spinning', active);
      const text = active ? '启动中…' : (info.ready ? '已就绪' : (info.available ? '启动 Docker' : '未找到 Docker'));
      btn.innerHTML = icon(active ? 'refresh' : (info.ready ? 'check' : 'play')) + '<span>' + text + '</span>';
      btn.title = info.ready ? 'Docker 引擎已就绪' : (info.message || '启动 Docker Desktop 并等待引擎就绪');
    }
  }

  function renderProjects() {
    const list = $('#project-list');
    if (!list || !state.data) return;
    renderProjectDocker();
    const projects = state.data.projects || [];
    const sub = $('#project-sub');
    const activeCount = projects.filter(function (p) { return p.active; }).length;
    if (sub) sub.textContent = projects.length ? ('已配置 ' + projects.length + ' 个项目 · 运行中 ' + activeCount) : '本机程序与服务的启动管理';
    if (!projects.length) {
      list.innerHTML = '<div class="empty-state project-empty">' + icon('box') +
        '<h3>还没有本机项目</h3>' +
        '<p>登记本机程序或服务（启动命令、工作目录、端口），面板即可帮你启动、停止和查看日志。</p>' +
        '<button class="btn primary" type="button" data-pact="add-empty">' + icon('plus') + '新增第一个项目</button></div>';
      applyListFilter();
      return;
    }
    list.innerHTML = projects.map(projectRow).join('');
    applyListFilter();
  }

  async function startDocker() {
    if (state.dockerBusy) return;
    state.dockerBusy = true;
    renderProjectDocker();
    try {
      const res = await api('/api/docker/start', { method: 'POST', body: {} });
      toast(res.message || 'Docker 已启动', 'ok', 4200);
    } catch (e) {
      toast(e.message || '启动 Docker 失败', 'error', 7000);
    } finally {
      state.dockerBusy = false;
      await loadState();
    }
  }

  async function runProjectAction(id, act) {
    if (state.projectBusy.has(id)) return;
    const p = findProject(id);
    if (!p) return;
    state.projectBusy.add(id);
    renderProjects();
    try {
      const res = await api('/api/projects/' + encodeURIComponent(id) + '/' + act, { method: 'POST', body: {} });
      toast(res.message || '操作完成', 'ok');
    } catch (e) {
      toast(e.message || '操作失败', 'error', 5600);
    } finally {
      state.projectBusy.delete(id);
      await loadState();
    }
  }

  async function toggleProjectAutostart(id, input) {
    const enabled = !!input.checked;
    input.disabled = true;
    try {
      const res = await api('/api/projects/' + encodeURIComponent(id) + '/autostart', { method: 'POST', body: { enabled: enabled } });
      toast(res.message || '已更新自启', 'ok', 2400);
      await loadState();
    } catch (e) {
      input.checked = !enabled;
      input.disabled = false;
      toast(e.message || '更新自启失败', 'error');
    }
  }

  async function deleteProject(p) {
    const ok = await confirmDialog({
      title: '删除项目「' + p.name + '」',
      message: '将停止由面板启动或已接管的该项目进程（若有）并删除项目记录；日志文件保留。此操作不可撤销。',
      confirmText: '删除项目',
      danger: true,
    });
    if (!ok) return;
    state.projectBusy.add(p.id);
    renderProjects();
    try {
      const res = await api('/api/projects/' + encodeURIComponent(p.id), { method: 'DELETE' });
      toast(res.message || '已删除', 'ok');
    } catch (e) {
      toast(e.message || '删除失败', 'error');
    } finally {
      state.projectBusy.delete(p.id);
      await loadState();
    }
  }

  function openProjectModal(p) {
    const isEdit = !!p;
    const html =
      '<div class="modal-head">' +
        '<div><h3 id="modal-title">' + (isEdit ? '编辑项目' : '新增项目') + '</h3><p>登记本机程序或服务，由面板负责启动、停止与日志</p></div>' +
        '<button class="icon-btn" type="button" data-close-modal aria-label="关闭">' + icon('close') + '</button>' +
      '</div>' +
      '<form id="project-form" autocomplete="off">' +
      '<div class="modal-body">' +
        '<div class="form-error" id="project-form-error"></div>' +
        '<div class="form-grid">' +
          '<div class="field"><label for="p-name">项目名称</label>' +
            '<input id="p-name" class="input" type="text" maxlength="64" value="' + esc(isEdit ? p.name : '') + '" placeholder="例如 WorkBuddy" required></div>' +
          '<div class="field"><label for="p-port">端口（可选）</label>' +
            '<input id="p-port" class="input mono" type="number" min="1" max="65535" value="' + esc(isEdit && p.port ? p.port : '') + '" placeholder="例如 8788">' +
            '<span class="hint">留空不检测端口；填写后用于判断是否就绪并关联对应隧道</span></div>' +
          '<div class="field full"><label for="p-work-dir">工作目录</label>' +
            '<input id="p-work-dir" class="input mono" type="text" value="' + esc(isEdit ? p.work_dir : '') + '" placeholder="例如 D:\\project\\vbcod\\frp" required>' +
            '<span class="hint">启动命令将在此目录下执行</span></div>' +
          '<div class="field full"><label for="p-command">启动命令</label>' +
            '<input id="p-command" class="input mono" type="text" value="' + esc(isEdit ? p.command : '') + '" placeholder="例如 python app.py" required>' +
            '<span class="hint">前台长期运行的命令（Windows 下通过 cmd /c 执行并隐藏窗口）；不要用 start 等立即返回的写法，否则只能靠端口判断状态</span></div>' +
          '<div class="field full"><label for="p-note">备注（可选）</label>' +
            '<input id="p-note" class="input" type="text" maxlength="200" value="' + esc(isEdit ? p.note : '') + '"></div>' +
          '<div class="field"><label class="check-row"><input type="checkbox" id="p-requires-docker"' + ((isEdit && p.requires_docker) ? ' checked' : '') + '><span>依赖 Docker<span class="hint">启动前确保 Docker Desktop 就绪；未运行会先拉起并等待引擎可用</span></span></label></div>' +
          '<div class="field"><label class="check-row"><input type="checkbox" id="p-autostart"' + ((isEdit && p.auto_start) ? ' checked' : '') + '><span>开机自启<span class="hint">面板启动时自动拉起该项目（失败按 3 / 10 / 30 / 60 / 120 秒退避重试）</span></span></label></div>' +
          '<div class="field"><label class="check-row"><input type="checkbox" id="p-after" checked><span>' + (isEdit && p.managed ? '保存后立即重启' : '保存后立即启动') + '</span></label></div>' +
        '</div>' +
      '</div>' +
      '<div class="modal-foot">' +
        '<button class="btn ghost" type="button" data-close-modal>取消</button>' +
        '<button class="btn primary" type="submit" id="project-save-btn">' + (isEdit ? '保存修改' : '创建项目') + '</button>' +
      '</div>' +
      '</form>';
    openModal(html, { name: 'project-form', size: 'wide' });

    const form = $('#project-form');
    if (!form) return;
    form.addEventListener('submit', async function (e) {
      e.preventDefault();
      const errBox = $('#project-form-error');
      errBox.classList.remove('show');
      const payload = {
        name: $('#p-name').value.trim(),
        work_dir: $('#p-work-dir').value.trim(),
        command: $('#p-command').value.trim(),
        port: $('#p-port').value.trim(),
        note: $('#p-note').value.trim(),
        requires_docker: $('#p-requires-docker').checked,
        auto_start: $('#p-autostart').checked,
      };
      const after = $('#p-after').checked;
      const btn = $('#project-save-btn');
      btn.disabled = true;
      const oldText = btn.textContent;
      btn.textContent = '保存中…';
      try {
        if (isEdit) {
          if (after && p.managed) payload.restart = true;
          const res = await api('/api/projects/' + encodeURIComponent(p.id), { method: 'PUT', body: payload });
          let message = res.message || '已保存';
          let kind = 'ok';
          if (after && !p.managed) {
            try {
              const startRes = await api('/api/projects/' + encodeURIComponent(p.id) + '/start', { method: 'POST', body: {} });
              message = startRes.message || ('已启动「' + payload.name + '」');
            } catch (startErr) {
              kind = 'warn';
              message = '配置已保存，但启动失败：' + startErr.message;
            }
          }
          closeModal();
          toast(message, kind, kind === 'ok' ? 3600 : 6000);
        } else {
          payload.start_now = after;
          const res = await api('/api/projects', { method: 'POST', body: payload });
          closeModal();
          if (res.start && res.start.ok === false) toast('项目已创建，但启动失败：' + res.start.error, 'error', 6500);
          else toast(res.message || '项目已创建', 'ok');
        }
        await loadState();
      } catch (err) {
        let msg = err.message || '保存失败';
        if (err.payload && Array.isArray(err.payload.errors) && err.payload.errors.length > 1) msg = err.payload.errors.join('\n');
        errBox.textContent = msg;
        errBox.classList.add('show');
        btn.disabled = false;
        btn.textContent = oldText;
      }
    });
  }

  function openProjectLogs(p) {
    const logDesc = p.adopted
      ? '该进程由外部启动，面板已接管；当前没有面板输出日志，重启后会由面板启动并记录'
      : '程序标准输出 / 错误输出，每 2.5 秒自动刷新';
    const html =
      '<div class="modal-head">' +
        '<div><h3 id="modal-title">项目日志 · ' + esc(p.name) + '</h3><p>' + esc(logDesc) + '</p></div>' +
        '<button class="icon-btn" type="button" data-close-modal aria-label="关闭">' + icon('close') + '</button>' +
      '</div>' +
      '<div class="modal-body">' +
        '<div class="log-meta">' +
          '<span class="log-path" id="project-log-path">' + esc(p.log_path || '') + '</span>' +
          '<span class="spacer"></span>' +
          '<select id="project-log-lines" class="input" style="width:auto;height:28px;font-size:12px;padding:0 6px">' +
            '<option value="100">最近 100 行</option><option value="200" selected>最近 200 行</option><option value="500">最近 500 行</option>' +
          '</select>' +
          '<button class="btn small ghost" type="button" id="project-log-refresh">' + icon('refresh') + '刷新</button>' +
        '</div>' +
        '<pre class="log-view" id="project-log-view"><span class="log-empty">正在读取日志…</span></pre>' +
      '</div>' +
      '<div class="modal-foot"><span class="server-checked" style="margin-right:auto" id="project-log-status"></span>' +
        '<button class="btn ghost" type="button" data-close-modal>关闭</button></div>';
    openModal(html, { name: 'project-log', size: 'wide' });

    let firstLoad = true;
    async function refreshLog() {
      const pre = $('#project-log-view');
      if (!pre) return;
      const sel = $('#project-log-lines');
      const n = sel ? sel.value : 200;
      const atBottom = firstLoad || (pre.scrollHeight - pre.scrollTop - pre.clientHeight < 70);
      try {
        const r = await request('/api/projects/' + encodeURIComponent(p.id) + '/log?lines=' + encodeURIComponent(n));
        if (!$('#project-log-view')) return;
        const json = r.json;
        if (!json.ok) {
          pre.innerHTML = '<span class="l-e">' + esc(json.error || json.message || '读取日志失败') + '</span>';
          return;
        }
        const pathEl = $('#project-log-path');
        if (pathEl && json.path) pathEl.textContent = json.path;
        const emptyText = json.exists === false
          ? '还没有日志文件，启动项目后输出会写入 ' + (json.path || 'data/logs/projects/')
          : '日志文件为空，等待程序输出…';
        pre.innerHTML = renderLogLines(json.lines || [], emptyText);
        if (atBottom) pre.scrollTop = pre.scrollHeight;
        const statusEl = $('#project-log-status');
        if (statusEl) statusEl.textContent = '更新于 ' + fmtTime(new Date().toISOString()) + ' · 共显示 ' + (json.lines || []).length + ' 行';
        firstLoad = false;
      } catch (e) {
        if ($('#project-log-view')) pre.innerHTML = '<span class="l-e">' + esc(e.message || '读取日志失败') + '</span>';
      }
    }
    const refreshBtn = $('#project-log-refresh');
    if (refreshBtn) refreshBtn.addEventListener('click', refreshLog);
    const linesSel = $('#project-log-lines');
    if (linesSel) linesSel.addEventListener('change', refreshLog);
    refreshLog();
    state.logTimer = setInterval(refreshLog, 2500);
  }

  function renderEnv() {
    const d = state.data;
    if (!d) return;
    const s = d.settings;
    const rows = [
      ['frp 目录', s.frp_dir || '–'],
      ['frpc 程序', s.frpc_exe || s.frpc_bin || '–'],
      ['服务器', (s.server_addr || '–') + ':' + s.server_port],
      ['数据目录', d.paths.data_dir],
      ['面板版本', 'v' + d.app.version + ' · Python ' + d.app.python],
      ['SSH 依赖', d.app.paramiko ? 'paramiko 已安装' : 'paramiko 未安装（无法观测服务器）'],
    ];
    $('#env-list').innerHTML = rows.map(function (r) {
      return '<div class="env-row"><dt>' + esc(r[0]) + '</dt><dd title="' + esc(r[1]) + '">' + esc(r[1]) + '</dd></div>';
    }).join('');
  }

  // ------------------------------------------------------------------
  // 渲染：服务器面板
  // ------------------------------------------------------------------

  function renderServer() {
    const body = $('#server-body');
    const sub = $('#server-sub');
    if (!body) return;
    const s = state.server;
    const hostFallback = state.data ? state.data.settings.ssh_host : '';
    if (s === undefined || s === null) {
      sub.textContent = 'frps 服务状态';
      body.innerHTML = '<div class="loading-state small"><span class="spinner"></span><p>正在查询服务器…</p></div>';
      return;
    }
    if (!s.ok) {
      sub.textContent = '未能读取服务器状态';
      const labels = {
        no_paramiko: '查看安装说明',
        no_credentials: '配置 SSH',
        auth_failed: '检查 SSH 设置',
        timeout: '检查 SSH 设置',
        refused: '检查 SSH 设置',
      };
      const code = s.code || 'ssh_error';
      body.innerHTML =
        '<div class="server-hero">' +
          '<div class="server-pulse idle">' + icon('server') + '</div>' +
          '<div class="server-hero-text"><strong>服务器状态未知</strong><span>' + esc(s.host || hostFallback || '未配置') + ' · SSH 观测</span></div>' +
        '</div>' +
        '<p class="server-message">' + esc(s.message || s.error || '无法获取服务器状态') + '</p>' +
        '<div class="server-actions">' +
          '<button class="btn small primary" type="button" data-server-act="fix">' + esc(labels[code] || '打开设置') + '</button>' +
          '<button class="btn small ghost" type="button" data-server-act="retry">' + icon('refresh') + '重试</button>' +
          '<button class="btn small ghost" type="button" data-server-act="test">' + icon('plug') + '测通</button>' +
        '</div>' +
        '<div class="server-checked">本机隧道状态仍然正常监测中</div>';
      return;
    }

    sub.textContent = (s.host || '') + ' · ' + (s.service || 'frps') + '.service';
    const active = !!s.active;
    const ports = (s.ports || []).map(function (p) { return '<span class="port-chip">' + esc(p) + '</span>'; }).join('');
    const stateText = s.state ? (s.state + (s.sub_state ? ' / ' + s.sub_state : '')) : '';
    body.innerHTML =
      '<div class="server-hero">' +
        '<div class="server-pulse ' + (active ? '' : 'bad') + '">' + icon('server') + '</div>' +
        '<div class="server-hero-text">' +
          '<strong>' + (active ? 'frps 运行中' : 'frps 未运行') + '</strong>' +
          '<span>' + esc(s.host || '') + ' · ' + esc(s.service || 'frps') + '.service' + (stateText ? ' · ' + esc(stateText) : '') + '</span>' +
        '</div>' +
      '</div>' +
      '<div class="server-stats">' +
        '<div class="stat-box"><span class="stat-label">进程 PID</span><span class="stat-value">' + esc(s.pid || '–') + '</span></div>' +
        '<div class="stat-box"><span class="stat-label">运行时长</span><span class="stat-value">' + esc(fmtUptime(s.uptime) || '–') + '</span></div>' +
        '<div class="stat-box"><span class="stat-label">内存占用</span><span class="stat-value">' + esc(s.memory_mb != null ? s.memory_mb + ' MB' : '–') + '</span></div>' +
        '<div class="stat-box"><span class="stat-label">当前连接数</span><span class="stat-value">' + esc(s.connections != null ? s.connections : '–') + '</span></div>' +
        '<div class="stat-box wide"><span class="stat-label">监听端口</span><div class="port-chips">' + (ports || '<span class="log-empty">无</span>') + '</div></div>' +
      '</div>' +
      '<div class="server-actions">' +
        '<button class="btn small primary" type="button" data-server-act="logs">' + icon('terminal') + '查看日志</button>' +
        '<button class="btn small ghost" type="button" data-server-act="restart">' + icon('restart') + '重启 frps</button>' +
        '<button class="btn small ghost" type="button" data-server-act="test">' + icon('plug') + '测通</button>' +
      '</div>' +
      '<div class="server-checked">检查于 ' + esc(fmtTime(s.checked_at)) + (s.cached ? '（缓存）' : '') + '</div>';
  }

  // ------------------------------------------------------------------
  // 渲染：服务器 Docker 容器
  // ------------------------------------------------------------------

  function renderDocker() {
    const body = $('#docker-body');
    const sub = $('#docker-sub');
    if (!body) return;
    const s = state.server;
    if (s === undefined || s === null) {
      if (sub) sub.textContent = 'Docker 容器';
      body.innerHTML = '<div class="loading-state small"><span class="spinner"></span><p>正在查询 Docker 容器…</p></div>';
      return;
    }
    if (!s.ok) {
      if (sub) sub.textContent = 'Docker 容器';
      body.innerHTML = '<div class="docker-empty">' + icon('info') + '<span>连上服务器 SSH 后可查看服务器上的 Docker 容器</span></div>';
      return;
    }
    const d = s.docker || { available: false, reason: 'unknown', message: '未获取到 Docker 信息', containers: [] };
    if (!d.available) {
      if (sub) sub.textContent = 'Docker 容器';
      body.innerHTML = '<div class="docker-empty">' + icon('info') + '<span>' + esc(d.message || '无法读取 Docker 容器') + '</span></div>';
      return;
    }
    const list = d.containers || [];
    const total = d.total != null ? d.total : list.length;
    if (sub) sub.textContent = 'Docker 容器 · 运行中 ' + (d.running || 0) + ' / 共 ' + total;
    if (!list.length) {
      body.innerHTML = '<div class="docker-empty">' + icon('box') + '<span>服务器上还没有 Docker 容器</span></div>';
      return;
    }
    const stateMap = {
      running: { cls: 'ok', label: '运行中' },
      restarting: { cls: 'warn', label: '重启中' },
      paused: { cls: 'warn', label: '已暂停' },
      exited: { cls: 'idle', label: '已退出' },
      created: { cls: 'idle', label: '已创建' },
      dead: { cls: 'idle', label: '异常' },
    };
    body.innerHTML = '<ul class="docker-grid">' + list.map(function (c) {
      const st = stateMap[String(c.state || '').toLowerCase()] || { cls: 'idle', label: c.state || '未知' };
      const ports = String(c.ports || '').split(',').map(function (p) { return p.trim(); }).filter(Boolean);
      const proj = c.project ? (c.project + (c.service ? ' / ' + c.service : '')) : '';
      return '<li class="docker-card ' + st.cls + '">' +
        '<div class="docker-card-head">' +
          '<span class="t-dot ' + st.cls + '"></span>' +
          '<strong class="docker-name" title="' + esc(c.name) + '">' + esc(c.name) + '</strong>' +
          '<span class="docker-pill">' + esc(st.label) + '</span>' +
        '</div>' +
        (c.status ? '<div class="docker-card-status" title="' + esc(c.status) + '">' + esc(c.status) + '</div>' : '') +
        '<div class="docker-image" title="' + esc(c.image) + '">' + esc(c.image) + '</div>' +
        (ports.length
          ? '<div class="docker-ports">' + ports.map(function (p) { return '<span class="docker-port-chip">' + esc(p) + '</span>'; }).join('') + '</div>'
          : '<div class="docker-no-ports">无端口映射</div>') +
        '<div class="docker-card-foot">' +
          (proj ? '<span class="docker-meta" title="' + esc(proj) + '">' + esc(proj) + '</span>' : '<span class="docker-meta"></span>') +
          '<button class="btn small ghost" type="button" data-docker-log="' + esc(c.name) + '">' + icon('terminal') + '日志</button>' +
        '</div>' +
      '</li>';
    }).join('') + '</ul>';
  }

  // ------------------------------------------------------------------
  // 链路测通结果渲染
  // ------------------------------------------------------------------

  function selftestStatusMeta(status) {
    if (status === 'ok') return { cls: 'ok', icon: 'check', label: '通过' };
    if (status === 'warn') return { cls: 'warn', icon: 'alert', label: '注意' };
    if (status === 'fail') return { cls: 'fail', icon: 'close', label: '未通过' };
    return { cls: 'skip', icon: 'info', label: '跳过' };
  }

  function selftestHtml(res) {
    if (!res || res.ok === false) {
      return '<div class="selftest-empty">' + esc((res && (res.message || res.error)) || '测通失败') + '</div>';
    }
    const checks = res.checks || [];
    const sm = res.summary || {};
    const overallCls = !res.passed ? 'fail' : (sm.warn ? 'warn' : 'ok');
    let html = '<div class="selftest-head ' + overallCls + '">' +
      '<div class="selftest-head-icon">' + icon(res.passed ? (sm.warn ? 'alert' : 'check') : 'close') + '</div>' +
      '<div class="selftest-head-main">' +
        '<strong>' + esc(res.message || (res.passed ? '测通完成' : '测通未通过')) + '</strong>' +
        '<span>' + esc(sm.pass || 0) + ' 项通过' +
          (sm.warn ? ' · ' + esc(sm.warn) + ' 项注意' : '') +
          (sm.fail ? ' · ' + esc(sm.fail) + ' 项未通过' : '') +
          (sm.skip ? ' · ' + esc(sm.skip) + ' 项跳过' : '') +
          ' · ' + esc(fmtTime(res.checked_at)) + '</span>' +
      '</div>' +
    '</div>';
    html += '<ul class="selftest-list">';
    checks.forEach(function (c) {
      const meta = selftestStatusMeta(c.status);
      html += '<li class="selftest-item ' + meta.cls + '">' +
        '<span class="selftest-item-icon">' + icon(meta.icon) + '</span>' +
        '<div class="selftest-item-main">' +
          '<div class="selftest-item-title">' + esc(c.title || '') + '<span class="selftest-badge ' + meta.cls + '">' + meta.label + '</span></div>' +
          (c.detail ? '<div class="selftest-item-detail">' + esc(c.detail) + '</div>' : '') +
          (c.hint ? '<div class="selftest-item-hint">' + esc(c.hint) + '</div>' : '') +
        '</div>' +
      '</li>';
    });
    html += '</ul>';
    const ts = res.tunnels || [];
    if (ts.length) {
      const tsm = res.tunnel_summary || {};
      const total = tsm.total != null ? tsm.total : ts.length;
      html += '<div class="selftest-tunnels-head">隧道链路概况<span>' +
        esc(tsm.running || 0) + '/' + esc(total) + ' 运行 · ' +
        esc(tsm.local_ok || 0) + '/' + esc(total) + ' 本机可达 · ' +
        esc(tsm.public_ok || 0) + ' 公网可达</span></div>';
      html += '<ul class="selftest-tunnels">';
      ts.forEach(function (t) {
        const localOk = t.local_ok === true;
        const pubOk = t.public_ok === true;
        const pubCls = t.public_ok === null ? 'skip' : (pubOk ? 'ok' : 'fail');
        const rowCls = (!t.running || !localOk || t.public_ok === false) ? 'warn' : 'ok';
        html += '<li class="selftest-tunnel ' + rowCls + '">' +
          '<div class="selftest-tunnel-name">' + esc(t.name) +
            ' <span class="type-chip ' + esc(t.type) + '">' + esc(String(t.type || '').toUpperCase()) + '</span></div>' +
          '<div class="selftest-tunnel-bits">' +
            '<span class="selftest-bit ' + (t.running ? 'ok' : 'fail') + '">' + (t.running ? '进程运行中' : '进程未运行') + '</span>' +
            '<span class="selftest-bit ' + (localOk ? 'ok' : 'fail') + '">本机 ' + esc(t.local_detail || (localOk ? '可连通' : '不可达')) + '</span>' +
            '<span class="selftest-bit ' + pubCls + '">公网 ' + esc(t.public_detail || (t.public_ok === null ? '无需探测' : (pubOk ? '可连通' : '不可达'))) + '</span>' +
          '</div>' +
        '</li>';
      });
      html += '</ul>';
    }
    return html;
  }

  // ------------------------------------------------------------------
  // 弹窗基础
  // ------------------------------------------------------------------

  function onModalKeydown(e) {
    if (e.key === 'Escape') {
      e.preventDefault();
      closeModal();
    }
  }

  function openModal(html, opts) {
    opts = opts || {};
    closeModal();
    const root = $('#modal-root');
    root.innerHTML = '<div class="modal-backdrop" data-backdrop="1"><div class="modal ' + (opts.size || '') + '" role="dialog" aria-modal="true">' + html + '</div></div>';
    state.modal = opts.name || 'modal';
    document.body.style.overflow = 'hidden';
    document.addEventListener('keydown', onModalKeydown);
    const backdrop = root.firstElementChild;
    backdrop.addEventListener('mousedown', function (e) {
      if (e.target === backdrop && opts.dismissable !== false) closeModal();
    });
    const focusEl = root.querySelector('[data-autofocus]') || root.querySelector('input:not([type=hidden]):not([disabled]), select, textarea, button');
    if (focusEl) setTimeout(function () { try { focusEl.focus(); } catch (e) {} }, 40);
  }

  function closeModal() {
    document.removeEventListener('keydown', onModalKeydown);
    if (state.logTimer) { clearInterval(state.logTimer); state.logTimer = null; }
    const root = $('#modal-root');
    if (root) root.innerHTML = '';
    document.body.style.overflow = '';
    state.modal = null;
    if (state.confirmResolve) {
      const resolve = state.confirmResolve;
      state.confirmResolve = null;
      resolve(false);
    }
  }

  function confirmDialog(opts) {
    return new Promise(function (resolve) {
      const html =
        '<div class="modal-head"><div><h3>' + esc(opts.title || '请确认') + '</h3></div>' +
          '<button class="icon-btn" type="button" data-close-modal aria-label="关闭">' + icon('close') + '</button></div>' +
        '<div class="modal-body"><p class="server-message">' + esc(opts.message || '') + '</p></div>' +
        '<div class="modal-foot">' +
          '<button class="btn ghost" type="button" data-close-modal>' + esc(opts.cancelText || '取消') + '</button>' +
          '<button class="btn ' + (opts.danger ? 'danger solid' : 'primary') + '" type="button" id="confirm-ok" data-autofocus>' + esc(opts.confirmText || '确认') + '</button>' +
        '</div>';
      openModal(html, { size: 'narrow', name: 'confirm' });
      state.confirmResolve = resolve;
      const ok = $('#confirm-ok');
      if (ok) ok.addEventListener('click', function () {
        const r = state.confirmResolve;
        state.confirmResolve = null;
        closeModal();
        if (r) r(true);
      });
    });
  }

  // ------------------------------------------------------------------
  // 隧道操作
  // ------------------------------------------------------------------

  function findTunnel(id) {
    if (!state.data) return null;
    return (state.data.tunnels || []).find(function (t) { return t.id === id; }) || null;
  }

  async function runTunnelAction(id, act) {
    if (state.busy.has(id)) return;
    const t = findTunnel(id);
    if (!t) return;
    state.busy.add(id);
    renderTunnels();
    try {
      const res = await api('/api/tunnels/' + encodeURIComponent(id) + '/' + act, { method: 'POST', body: {} });
      toast(res.message || '操作完成', 'ok');
    } catch (e) {
      toast(e.message || '操作失败', 'error');
    } finally {
      state.busy.delete(id);
      await loadState();
    }
  }

  async function bulkAction(action) {
    if (state.bulkBusy || !state.data || !state.data.tunnels.length) return;
    if (action === 'stop') {
      const ok = await confirmDialog({
        title: '全部停止隧道',
        message: '将停止本机所有 frpc 进程。开启「自启」的隧道不会自动拉起，直到你手动启动或重启面板。',
        confirmText: '全部停止',
        danger: true,
      });
      if (!ok) return;
    }
    state.bulkBusy = true;
    $$('[data-bulk]').forEach(function (b) { b.disabled = true; });
    try {
      const res = await api('/api/bulk', { method: 'POST', body: { action: action } });
      toast(res.message || '已完成', res.ok ? 'ok' : 'warn', res.ok ? 3600 : 5200);
    } catch (e) {
      toast(e.message || '批量操作失败', 'error');
    } finally {
      state.bulkBusy = false;
      $$('[data-bulk]').forEach(function (b) { b.disabled = false; });
      await loadState();
    }
  }

  async function toggleTunnelAutostart(id, input) {
    const enabled = input.checked;
    input.disabled = true;
    try {
      const res = await api('/api/tunnels/' + encodeURIComponent(id) + '/autostart', { method: 'POST', body: { enabled: enabled } });
      toast(res.message || '已更新', 'ok');
      if (enabled && state.data && state.data.autostart && !state.data.autostart.installed) {
        toast('面板开机自启尚未开启，点击右上角「开机自启」后才会随 Windows 登录自动运行', 'warn', 5600);
      }
    } catch (e) {
      input.checked = !enabled;
      toast(e.message || '设置失败', 'error');
    } finally {
      await loadState();
    }
  }

  async function toggleManagerAutostart() {
    if (!state.data || !state.data.autostart.supported) return;
    const installed = !!state.data.autostart.installed;
    try {
      const res = await api('/api/autostart', { method: 'POST', body: { enabled: !installed } });
      if (!installed && state.data.summary.auto_start === 0) {
        toast('已开启面板开机自启；但目前没有隧道勾选「自启」，登录后只会启动面板', 'warn', 5200);
      } else {
        toast(res.message || '已更新', 'ok', 4200);
      }
    } catch (e) {
      toast(e.message || '设置失败', 'error');
    }
    await loadState();
    if (state.modal === 'settings') updateSettingsAutostartBlock();
  }

  // ------------------------------------------------------------------
  // 新增 / 编辑隧道
  // ------------------------------------------------------------------

  function openTunnelModal(tunnel) {
    const isEdit = !!tunnel;
    const t = tunnel || { name: '', type: 'tcp', local_ip: '127.0.0.1', local_port: '', remote_port: '', custom_domains: [], host_header_rewrite: '', locations: [], auto_start: true, note: '' };
    const type = t.type || 'tcp';
    const running = isEdit ? !!t.running : false;
    const domains = Array.isArray(t.custom_domains) ? t.custom_domains.join(', ') : (t.custom_domains || '');
    const locations = Array.isArray(t.locations) ? t.locations.join(', ') : (t.locations || '');
    const s = state.data.settings;
    const hintHost = (s.public_host || s.server_addr || '服务器地址');

    const html =
      '<div class="modal-head">' +
        '<div><h3 id="modal-title">' + (isEdit ? '编辑隧道' : '新增隧道') + '</h3>' +
        '<p>' + (isEdit ? '保存后写入 frpc 配置，按需重启使新配置生效' : '创建一条从本机端口到服务器公网入口的映射') + '</p></div>' +
        '<button class="icon-btn" type="button" data-close-modal aria-label="关闭">' + icon('close') + '</button>' +
      '</div>' +
      '<form id="tunnel-form" autocomplete="off">' +
      '<div class="modal-body">' +
        '<div class="form-error" id="tunnel-form-error"></div>' +
        '<div class="form-grid">' +
          '<div class="field"><label for="f-name">隧道名称</label>' +
            '<input id="f-name" class="input mono" type="text" maxlength="64" required value="' + esc(t.name) + '" placeholder="例如 my-service" data-autofocus>' +
            '<span class="hint">frps 内唯一；字母、数字、点、下划线、短横线</span></div>' +
          '<div class="field"><span class="field-label">隧道类型</span>' +
            '<div class="seg" role="radiogroup" aria-label="隧道类型">' +
              '<label><input type="radio" name="f-type" value="tcp"' + (type === 'tcp' ? ' checked' : '') + '><span>TCP</span></label>' +
              '<label><input type="radio" name="f-type" value="udp"' + (type === 'udp' ? ' checked' : '') + '><span>UDP</span></label>' +
              '<label><input type="radio" name="f-type" value="http"' + (type === 'http' ? ' checked' : '') + '><span>HTTP</span></label>' +
            '</div></div>' +
          '<div class="field"><label for="f-local-ip">本机地址</label>' +
            '<input id="f-local-ip" class="input mono" type="text" value="' + esc(t.local_ip || '127.0.0.1') + '" placeholder="127.0.0.1"></div>' +
          '<div class="field"><label for="f-local-port">本机端口</label>' +
            '<input id="f-local-port" class="input mono" type="number" min="1" max="65535" required value="' + esc(t.local_port || '') + '" placeholder="例如 8080"></div>' +
          '<div class="field" data-type-only="tcp udp"><label for="f-remote-port">服务器入口端口</label>' +
            '<input id="f-remote-port" class="input mono" type="number" min="1" max="65535" value="' + esc(t.remote_port || '') + '" placeholder="例如 15220">' +
            '<span class="hint">公网通过 ' + esc(hintHost) + ':该端口 访问</span></div>' +
          '<div class="field full" data-type-only="http"><label for="f-domains">访问域名</label>' +
            '<input id="f-domains" class="input mono" type="text" value="' + esc(domains) + '" placeholder="' + esc(hintHost) + ' 或 example.com">' +
            '<span class="hint">多个用逗号分隔；必须与浏览器访问时的 Host 一致。直接暴露服务器 IP 时可填 ' + esc(hintHost) + '</span></div>' +
          '<div class="field" data-type-only="http"><label for="f-host-rewrite">Host 重写（可选）</label>' +
            '<input id="f-host-rewrite" class="input mono" type="text" value="' + esc(t.host_header_rewrite || '') + '" placeholder="127.0.0.1:8080">' +
            '<span class="hint">上游服务要求特定 Host 时填写</span></div>' +
          '<div class="field" data-type-only="http"><label for="f-locations">路径前缀（可选）</label>' +
            '<input id="f-locations" class="input mono" type="text" value="' + esc(locations) + '" placeholder="/api, /static">' +
            '<span class="hint">多个用逗号分隔；需要共用同一域名时设置</span></div>' +
          '<div class="field full"><label for="f-note">备注（可选）</label>' +
            '<input id="f-note" class="input" type="text" maxlength="200" value="' + esc(t.note || '') + '" placeholder="这条隧道对应的本机服务"></div>' +
          '<div class="field full"><label class="check-row"><input type="checkbox" id="f-autostart"' + (t.auto_start ? ' checked' : '') + '>' +
            '<span>开机自启动<span class="hint">面板启动时自动拉起这条隧道，并在 frpc 异常退出后自动重启</span></span></label></div>' +
          '<div class="field full"><label class="check-row"><input type="checkbox" id="f-after" checked>' +
            '<span>' + (running ? '保存后立即重启，使新配置生效' : (isEdit ? '保存后立即启动' : '创建后立即启动')) + '</span></label></div>' +
        '</div>' +
      '</div>' +
      '<div class="modal-foot">' +
        '<button class="btn ghost" type="button" data-close-modal>取消</button>' +
        '<button class="btn primary" type="submit" id="tunnel-save-btn">' + (isEdit ? '保存修改' : '创建隧道') + '</button>' +
      '</div>' +
      '</form>';

    openModal(html, { name: 'tunnel', size: '' });

    function currentType() {
      const checked = $('input[name="f-type"]:checked', $('#modal-root'));
      return checked ? checked.value : 'tcp';
    }
    function updateTypeFields() {
      const typeNow = currentType();
      $$('[data-type-only]', $('#modal-root')).forEach(function (el) {
        el.hidden = el.dataset.typeOnly.split(' ').indexOf(typeNow) === -1;
      });
    }
    $$('input[name="f-type"]', $('#modal-root')).forEach(function (r) { r.addEventListener('change', updateTypeFields); });
    updateTypeFields();

    const form = $('#tunnel-form');
    form.addEventListener('submit', async function (e) {
      e.preventDefault();
      const errBox = $('#tunnel-form-error');
      errBox.classList.remove('show');
      const payload = {
        name: $('#f-name').value.trim(),
        type: currentType(),
        local_ip: $('#f-local-ip').value.trim(),
        local_port: $('#f-local-port').value.trim(),
        remote_port: $('#f-remote-port').value.trim(),
        custom_domains: $('#f-domains').value,
        host_header_rewrite: $('#f-host-rewrite').value.trim(),
        locations: $('#f-locations').value,
        note: $('#f-note').value.trim(),
        auto_start: $('#f-autostart').checked,
      };
      const after = $('#f-after').checked;
      const btn = $('#tunnel-save-btn');
      btn.disabled = true;
      const oldText = btn.textContent;
      btn.textContent = '保存中…';
      try {
        if (isEdit) {
          payload.restart = after && running;
          const res = await api('/api/tunnels/' + encodeURIComponent(t.id), { method: 'PUT', body: payload });
          let message = res.message || '已保存';
          let kind = 'ok';
          if (after && !running) {
            try {
              const startRes = await api('/api/tunnels/' + encodeURIComponent(t.id) + '/start', { method: 'POST', body: {} });
              message = '已保存并启动「' + payload.name + '」' + (startRes.pid ? '（PID ' + startRes.pid + '）' : '');
            } catch (startErr) {
              kind = 'warn';
              message = '配置已保存，但启动失败：' + startErr.message;
            }
          }
          closeModal();
          toast(message, kind, kind === 'ok' ? 3600 : 5600);
        } else {
          payload.start_now = after;
          const res = await api('/api/tunnels', { method: 'POST', body: payload });
          closeModal();
          if (res.start && res.start.ok === false) {
            toast('隧道已创建，但启动失败：' + res.start.error, 'error', 6000);
          } else {
            toast(res.message || '隧道已创建', 'ok');
          }
        }
        await loadState();
      } catch (err) {
        let msg = err.message || '保存失败';
        if (err.payload && Array.isArray(err.payload.errors) && err.payload.errors.length > 1) {
          msg = err.payload.errors.join('\n');
        }
        errBox.textContent = msg;
        errBox.classList.add('show');
        btn.disabled = false;
        btn.textContent = oldText;
      }
    });
  }

  async function deleteTunnel(tunnel) {
    const ok = await confirmDialog({
      title: '删除隧道「' + tunnel.name + '」',
      message: '将先停止对应的 frpc 进程，再删除面板中的配置和生成的 frpc TOML 文件。此操作不可撤销。',
      confirmText: '删除隧道',
      danger: true,
    });
    if (!ok) return;
    state.busy.add(tunnel.id);
    renderTunnels();
    try {
      const res = await api('/api/tunnels/' + encodeURIComponent(tunnel.id), { method: 'DELETE' });
      toast(res.message || '已删除', 'ok');
    } catch (e) {
      toast(e.message || '删除失败', 'error');
    } finally {
      state.busy.delete(tunnel.id);
      await loadState();
    }
  }

  // ------------------------------------------------------------------
  // 日志弹窗
  // ------------------------------------------------------------------

  function severityClass(line) {
    const lower = line.toLowerCase();
    if (lower.indexOf('[e]') !== -1 || lower.indexOf(' error') !== -1 || lower.indexOf('failed') !== -1) return 'l-e';
    if (lower.indexOf('[w]') !== -1) return 'l-w';
    if (lower.indexOf('[i]') !== -1 || lower.indexOf('success') !== -1) return 'l-i';
    return '';
  }

  function renderLogLines(lines, emptyText) {
    if (!lines || !lines.length) return '<span class="log-empty">' + esc(emptyText || '暂无日志') + '</span>';
    return lines.map(function (line) {
      const cls = severityClass(line);
      return cls ? '<span class="' + cls + '">' + esc(line) + '</span>' : esc(line);
    }).join('\n');
  }

  function openLogModal(tunnel) {
    const html =
      '<div class="modal-head">' +
        '<div><h3 id="modal-title">日志 · ' + esc(tunnel.name) + '</h3><p>frpc 客户端日志，每 2.5 秒自动刷新</p></div>' +
        '<button class="icon-btn" type="button" data-close-modal aria-label="关闭">' + icon('close') + '</button>' +
      '</div>' +
      '<div class="modal-body">' +
        '<div class="log-meta">' +
          '<span class="log-path" id="tunnel-log-path">' + esc(tunnel.log ? tunnel.log.log_path : '') + '</span>' +
          '<span class="spacer"></span>' +
          '<select id="tunnel-log-lines" class="input" style="width:auto;height:28px;font-size:12px;padding:0 6px">' +
            '<option value="100">最近 100 行</option><option value="200" selected>最近 200 行</option><option value="500">最近 500 行</option>' +
          '</select>' +
          '<button class="btn small ghost" type="button" id="tunnel-log-refresh">' + icon('refresh') + '刷新</button>' +
        '</div>' +
        '<pre class="log-view" id="tunnel-log-view"><span class="log-empty">正在读取日志…</span></pre>' +
      '</div>' +
      '<div class="modal-foot"><span class="server-checked" style="margin-right:auto" id="tunnel-log-status"></span>' +
        '<button class="btn ghost" type="button" data-close-modal>关闭</button></div>';
    openModal(html, { name: 'tunnel-log', size: 'wide' });

    let firstLoad = true;
    async function refreshLog() {
      const pre = $('#tunnel-log-view');
      if (!pre) return;
      const linesSel = $('#tunnel-log-lines');
      const n = linesSel ? linesSel.value : 200;
      const atBottom = firstLoad || (pre.scrollHeight - pre.scrollTop - pre.clientHeight < 70);
      try {
        const r = await request('/api/tunnels/' + encodeURIComponent(tunnel.id) + '/log?lines=' + n);
        if (!$('#tunnel-log-view')) return;
        const json = r.json;
        if (!json.ok) {
          pre.innerHTML = '<span class="l-e">' + esc(json.error || json.message || '读取日志失败') + '</span>';
          return;
        }
        const pathEl = $('#tunnel-log-path');
        if (pathEl) pathEl.textContent = json.path || '';
        const emptyText = json.exists === false
          ? '日志文件还没有生成。启动这条隧道后，frpc 会把日志写到 ' + (json.path || 'data/logs/')
          : '日志文件为空，等待 frpc 写入…';
        pre.innerHTML = renderLogLines(json.lines, emptyText);
        if (atBottom) pre.scrollTop = pre.scrollHeight;
        const statusEl = $('#tunnel-log-status');
        if (statusEl) statusEl.textContent = '更新于 ' + fmtTime(new Date().toISOString()) + ' · 共显示 ' + (json.lines || []).length + ' 行';
        firstLoad = false;
      } catch (e) {
        if ($('#tunnel-log-view')) pre.innerHTML = '<span class="l-e">' + esc(e.message || '读取日志失败') + '</span>';
      }
    }
    const refreshBtn = $('#tunnel-log-refresh');
    if (refreshBtn) refreshBtn.addEventListener('click', refreshLog);
    const linesSel = $('#tunnel-log-lines');
    if (linesSel) linesSel.addEventListener('change', refreshLog);
    refreshLog();
    state.logTimer = setInterval(refreshLog, 2500);
  }

  async function openServerLogs() {
    const service = (state.server && state.server.service) || (state.data && state.data.settings.frps_service) || 'frps';
    const names = (state.data && state.data.tunnels || []).map(function (t) { return t.name; });
    const chips = '<button class="filter-chip" type="button" data-kw="">全部</button>' + names.map(function (n) {
      return '<button class="filter-chip" type="button" data-kw="' + esc(n) + '">' + esc(n) + '</button>';
    }).join('');

    const html =
      '<div class="modal-head">' +
        '<div><h3 id="modal-title">服务器日志 · ' + esc(service) + '</h3><p>通过 SSH 读取 journalctl -u ' + esc(service) + '</p></div>' +
        '<button class="icon-btn" type="button" data-close-modal aria-label="关闭">' + icon('close') + '</button>' +
      '</div>' +
      '<div class="modal-body">' +
        '<div class="filter-chips" id="server-log-chips">' + chips + '</div>' +
        '<div class="log-meta">' +
          '<input id="server-log-keyword" class="input" type="text" placeholder="按关键词筛选，例如隧道名或 error" style="width:220px;height:30px;font-size:12.5px" value="' + esc(state.serverLogKeyword) + '">' +
          '<select id="server-log-lines" class="input" style="width:auto;height:30px;font-size:12px;padding:0 6px">' +
            '<option value="100">最近 100 行</option><option value="200" selected>最近 200 行</option><option value="500">最近 500 行</option>' +
          '</select>' +
          '<button class="btn small primary" type="button" id="server-log-apply">' + icon('terminal') + '查询</button>' +
          '<button class="btn small ghost" type="button" id="server-log-refresh">' + icon('refresh') + '刷新</button>' +
          '<span class="spacer"></span>' +
          '<span id="server-log-status"></span>' +
        '</div>' +
        '<pre class="log-view" id="server-log-view"><span class="log-empty">正在通过 SSH 读取服务器日志…</span></pre>' +
      '</div>' +
      '<div class="modal-foot">' +
        '<span class="server-checked" style="margin-right:auto">高频刷新日志会增加 SSH 连接次数，按需查询即可</span>' +
        '<button class="btn ghost" type="button" data-close-modal>关闭</button>' +
      '</div>';
    openModal(html, { name: 'server-log', size: 'wide' });
    const linesSel = $('#server-log-lines');
    if (linesSel) linesSel.value = String(state.serverLogLines || 200);

    async function loadServerLogs() {
      const pre = $('#server-log-view');
      const statusEl = $('#server-log-status');
      if (!pre) return;
      const kwInput = $('#server-log-keyword');
      const kw = kwInput ? kwInput.value.trim() : '';
      const n = $('#server-log-lines') ? $('#server-log-lines').value : 200;
      state.serverLogKeyword = kw;
      state.serverLogLines = parseInt(n, 10) || 200;
      $$('#server-log-chips .filter-chip').forEach(function (c) {
        c.classList.toggle('active', (c.dataset.kw || '') === kw);
      });
      pre.innerHTML = '<span class="log-empty">正在通过 SSH 读取服务器日志…</span>';
      if (statusEl) statusEl.textContent = '';
      try {
        const r = await request('/api/server/logs?lines=' + encodeURIComponent(n) + '&q=' + encodeURIComponent(kw));
        if (!$('#server-log-view')) return;
        const json = r.json;
        if (!json.ok) {
          pre.innerHTML = '<span class="l-e">' + esc(json.message || json.error || '读取服务器日志失败') + '</span>';
          if ((json.code === 'no_paramiko' || json.code === 'no_credentials') && !$('[data-server-log-fix="1"]', $('#modal-root'))) {
            const box = document.createElement('div');
            box.className = 'server-actions';
            box.innerHTML = '<button class="btn small primary" type="button" data-server-log-fix="1">打开 SSH 设置</button>';
            pre.parentNode.insertBefore(box, pre);
            const fixBtn = $('[data-server-log-fix="1"]', $('#modal-root'));
            if (fixBtn) fixBtn.addEventListener('click', function () { closeModal(); openSettings('ssh'); });
          }
          return;
        }
        const lines = json.lines || [];
        pre.innerHTML = renderLogLines(lines, kw ? '最近日志中没有匹配「' + kw + '」的内容' : '服务器暂无日志');
        pre.scrollTop = pre.scrollHeight;
        if (statusEl) statusEl.textContent = '共 ' + lines.length + ' 行 · ' + (kw ? '筛选「' + kw + '」· ' : '') + fmtTime(json.checked_at);
      } catch (e) {
        if ($('#server-log-view')) pre.innerHTML = '<span class="l-e">' + esc(e.message || '读取服务器日志失败') + '</span>';
      }
    }

    $('#server-log-chips').addEventListener('click', function (e) {
      const chip = e.target.closest('.filter-chip');
      if (!chip) return;
      const kwInput = $('#server-log-keyword');
      if (kwInput) kwInput.value = chip.dataset.kw || '';
      loadServerLogs();
    });
    const applyBtn = $('#server-log-apply');
    if (applyBtn) applyBtn.addEventListener('click', loadServerLogs);
    const refreshBtn = $('#server-log-refresh');
    if (refreshBtn) refreshBtn.addEventListener('click', loadServerLogs);
    const kwInput = $('#server-log-keyword');
    if (kwInput) kwInput.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); loadServerLogs(); } });
    loadServerLogs();
  }

  function openDockerLogs(containerName) {
    const html =
      '<div class="modal-head">' +
        '<div><h3 id="modal-title">容器日志 · ' + esc(containerName) + '</h3><p>通过 SSH 读取 docker logs --tail N</p></div>' +
        '<button class="icon-btn" type="button" data-close-modal aria-label="关闭">' + icon('close') + '</button>' +
      '</div>' +
      '<div class="modal-body">' +
        '<div class="log-meta">' +
          '<select id="docker-log-lines" class="input" style="width:auto;height:30px;font-size:12px;padding:0 6px">' +
            '<option value="100">最近 100 行</option><option value="200" selected>最近 200 行</option><option value="500">最近 500 行</option>' +
          '</select>' +
          '<button class="btn small primary" type="button" id="docker-log-refresh">' + icon('refresh') + '刷新</button>' +
          '<span class="spacer"></span>' +
          '<span id="docker-log-status"></span>' +
        '</div>' +
        '<pre class="log-view" id="docker-log-view"><span class="log-empty">正在通过 SSH 读取容器日志…</span></pre>' +
      '</div>' +
      '<div class="modal-foot">' +
        '<span class="server-checked" style="margin-right:auto">docker logs 只显示容器主进程的标准输出 / 错误输出</span>' +
        '<button class="btn ghost" type="button" data-close-modal>关闭</button>' +
      '</div>';
    openModal(html, { name: 'docker-log', size: 'wide' });

    async function loadDockerLogs() {
      const pre = $('#docker-log-view');
      const statusEl = $('#docker-log-status');
      if (!pre) return;
      const n = $('#docker-log-lines') ? $('#docker-log-lines').value : 200;
      pre.innerHTML = '<span class="log-empty">正在通过 SSH 读取容器日志…</span>';
      if (statusEl) statusEl.textContent = '';
      try {
        const r = await request('/api/server/docker/logs?name=' + encodeURIComponent(containerName) + '&lines=' + encodeURIComponent(n));
        if (!$('#docker-log-view')) return;
        const json = r.json;
        if (!json.ok) {
          pre.innerHTML = '<span class="l-e">' + esc(json.message || json.error || '读取容器日志失败') + '</span>';
          return;
        }
        const lines = json.lines || [];
        pre.innerHTML = renderLogLines(lines, '容器暂无日志输出');
        pre.scrollTop = pre.scrollHeight;
        if (statusEl) statusEl.textContent = '共 ' + lines.length + ' 行 · ' + fmtTime(json.checked_at);
      } catch (e) {
        if ($('#docker-log-view')) pre.innerHTML = '<span class="l-e">' + esc(e.message || '读取容器日志失败') + '</span>';
      }
    }
    const refreshBtn = $('#docker-log-refresh');
    if (refreshBtn) refreshBtn.addEventListener('click', loadDockerLogs);
    const linesSel = $('#docker-log-lines');
    if (linesSel) linesSel.addEventListener('change', loadDockerLogs);
    loadDockerLogs();
  }

  // ------------------------------------------------------------------
  // 设置弹窗
  // ------------------------------------------------------------------

  function updateSettingsAutostartBlock() {
    const box = $('#settings-autostart-box');
    if (!box || !state.data) return;
    const a = state.data.autostart || {};
    box.innerHTML =
      '<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">' +
        '<span class="t-dot ' + (a.installed ? 'ok' : 'idle') + '"></span>' +
        '<span style="font-size:13px;color:var(--ink-2)">' + (a.supported ? (a.installed ? '已开启：登录 Windows 后自动在后台启动面板并拉起自启隧道' : '未开启：登录 Windows 后不会自动运行') : '当前系统不支持') + '</span>' +
        '<button class="btn small ' + (a.installed ? 'ghost' : 'primary') + '" type="button" data-settings-autostart="1">' + (a.installed ? '关闭开机自启' : '开启开机自启') + '</button>' +
      '</div>' +
      (a.path ? '<div class="hint" style="margin-top:6px">启动脚本：' + esc(a.path) + '</div>' : '');
  }

  function openSettings(focusSection) {
    if (!state.data) return;
    const s = state.data.settings;
    const a = state.data.autostart || {};
    const app = state.data.app || {};
    const d = state.data.paths || {};

    const html =
      '<div class="modal-head">' +
        '<div><h3 id="modal-title">设置</h3><p>全局连接参数、服务器 SSH 观测与面板自启动</p></div>' +
        '<button class="icon-btn" type="button" data-close-modal aria-label="关闭">' + icon('close') + '</button>' +
      '</div>' +
      '<form id="settings-form" autocomplete="off">' +
      '<div class="modal-body">' +
        '<div class="form-error" id="settings-form-error"></div>' +

        '<div class="form-section-title">frpc 连接与认证</div>' +
        '<div class="form-grid">' +
          '<div class="field full"><label for="s-frp-dir">frp 运行目录（frpc.exe 所在目录）</label>' +
            '<input id="s-frp-dir" class="input mono" type="text" value="' + esc(s.frp_dir || '') + '"></div>' +
          '<div class="field"><label for="s-frpc-bin">frpc 程序名或路径</label>' +
            '<input id="s-frpc-bin" class="input mono" type="text" value="' + esc(s.frpc_bin || '') + '"></div>' +
          '<div class="field"><label for="s-log-level">日志级别</label>' +
            '<select id="s-log-level">' + ['debug', 'info', 'warn', 'error'].map(function (lv) {
              return '<option value="' + lv + '"' + ((s.log_level || 'info') === lv ? ' selected' : '') + '>' + lv + '</option>';
            }).join('') + '</select></div>' +
          '<div class="field"><label for="s-server-addr">frps 服务器地址</label>' +
            '<input id="s-server-addr" class="input mono" type="text" value="' + esc(s.server_addr || '') + '"></div>' +
          '<div class="field"><label for="s-server-port">frps bindPort</label>' +
            '<input id="s-server-port" class="input mono" type="number" min="1" max="65535" value="' + esc(s.server_port) + '"></div>' +
          '<div class="field"><label for="s-public-host">公网访问地址</label>' +
            '<input id="s-public-host" class="input mono" type="text" value="' + esc(s.public_host || '') + '">' +
            '<span class="hint">用于生成公网访问链接和状态探测</span></div>' +
          '<div class="field"><label for="s-vhost-port">HTTP vhost 端口</label>' +
            '<input id="s-vhost-port" class="input mono" type="number" min="1" max="65535" value="' + esc(s.vhost_http_port) + '"></div>' +
          '<div class="field full"><label for="s-auth-token">认证 Token</label>' +
            '<input id="s-auth-token" class="input mono" type="password" value="" placeholder="' + (s.auth_token_set ? '已配置（' + esc(s.auth_token_hint || '') + '），留空保持不变' : '未配置，请输入与 frps 一致的 token') + '">' +
            '<span class="hint">必须与服务器 /opt/frp/frps.toml 中的 auth.token 一致</span></div>' +
          (s.auth_token_set ? '<div class="field full"><label class="check-row"><input type="checkbox" id="s-clear-token"><span>清除已保存的 Token（清空后所有隧道将无法通过认证）</span></label></div>' : '') +
          '<div class="field"><label class="check-row"><input type="checkbox" id="s-tls"' + (s.tls_enable ? ' checked' : '') + '><span>启用 TLS 传输加密<span class="hint">服务器 transport.tls.force=true 时必须开启</span></span></label></div>' +
          '<div class="field"><label for="s-log-days">日志保留天数</label>' +
            '<input id="s-log-days" class="input mono" type="number" min="1" max="365" value="' + esc(s.log_max_days || 3) + '"></div>' +
        '</div>' +

        '<div class="form-section-title" id="settings-ssh">服务器 SSH 观测（可选）</div>' +
        '<div class="form-note">' +
          (app.paramiko
            ? 'paramiko 已安装，可通过 SSH 查看 frps 服务状态、journalctl 日志并重启 frps。'
            : '尚未安装 paramiko，服务器状态与日志暂不可用。双击 scripts/install_deps.bat，或执行 pip install -r requirements.txt 后重启面板即可。') +
        '</div>' +
        '<div class="form-grid">' +
          '<div class="field"><label for="s-ssh-host">SSH 地址</label>' +
            '<input id="s-ssh-host" class="input mono" type="text" value="' + esc(s.ssh_host || '') + '" placeholder="例如 203.0.113.10"></div>' +
          '<div class="field"><label for="s-ssh-port">SSH 端口</label>' +
            '<input id="s-ssh-port" class="input mono" type="number" min="1" max="65535" value="' + esc(s.ssh_port || 22) + '"></div>' +
          '<div class="field"><label for="s-ssh-user">SSH 用户名</label>' +
            '<input id="s-ssh-user" class="input mono" type="text" value="' + esc(s.ssh_user || '') + '" placeholder="root"></div>' +
          '<div class="field"><label for="s-frps-service">systemd 服务名</label>' +
            '<input id="s-frps-service" class="input mono" type="text" value="' + esc(s.frps_service || 'frps') + '" placeholder="frps"></div>' +
          '<div class="field full"><label for="s-ssh-password">SSH 密码</label>' +
            '<input id="s-ssh-password" class="input mono" type="password" value="" placeholder="' + (s.ssh_password_set ? '已保存（Windows DPAPI 加密），留空保持不变' : '输入服务器 SSH 密码') + '">' +
            '<span class="hint">密码使用 Windows DPAPI 加密后保存在本机配置中，不会在页面或日志中回显</span></div>' +
          (s.ssh_password_set ? '<div class="field full"><label class="check-row"><input type="checkbox" id="s-clear-ssh-password"><span>清除已保存的 SSH 密码</span></label></div>' : '') +
          '<div class="field full"><label for="s-ssh-key">SSH 私钥路径（可选，填写后优先使用密钥）</label>' +
            '<input id="s-ssh-key" class="input mono" type="text" value="' + esc(s.ssh_key || '') + '" placeholder="例如 C:\\Users\\you\\.ssh\\id_rsa"></div>' +
          '<div class="field full"><label for="s-frps-config">服务器 frps 配置文件路径（记录用）</label>' +
            '<input id="s-frps-config" class="input mono" type="text" value="' + esc(s.frps_config || '') + '" placeholder="/opt/frp/frps.toml"></div>' +
        '</div>' +

        '<div class="form-section-title">管理面板</div>' +
        '<div class="form-grid">' +
          '<div class="field"><label for="s-panel-port">面板端口</label>' +
            '<input id="s-panel-port" class="input mono" type="number" min="1024" max="65535" value="' + esc(s.panel_port || 18765) + '">' +
            '<span class="hint">仅监听 127.0.0.1；修改后需重启面板生效</span></div>' +
          '<div class="field"><span class="field-label">开机自启动</span><div id="settings-autostart-box"></div></div>' +
          '<div class="field full"><span class="hint">数据目录：' + esc(d.data_dir || '') + ' · 面板日志：' + esc(d.manager_log || '') + '</span></div>' +
        '</div>' +

        '<div class="form-section-title">访问密钥</div>' +
        '<div class="form-grid">' +
          '<div class="field"><label for="s-new-key">新的访问密钥</label>' +
            '<input id="s-new-key" class="input mono" type="password" value="" placeholder="至少 6 位，留空不修改" autocomplete="new-password"></div>' +
          '<div class="field" style="justify-content:flex-end"><button class="btn ghost" type="button" id="change-key-btn">更新访问密钥</button></div>' +
          '<div class="field full"><span class="hint">访问密钥只保存 PBKDF2 哈希（data/access_key.json），不保存明文。更新后其他已登录设备需要用新密钥重新登录。</span></div>' +
        '</div>' +

        '<div id="settings-test-result" class="selftest-box" hidden></div>' +
      '</div>' +
      '<div class="modal-foot">' +
        '<button class="btn ghost selftest-trigger" type="button" id="settings-test-btn">' + icon('plug') + '测通</button>' +
        '<button class="btn ghost" type="button" data-close-modal>取消</button>' +
        '<button class="btn primary" type="submit" id="settings-save-btn">保存设置</button>' +
      '</div>' +
      '</form>';

    openModal(html, { name: 'settings', size: 'wide' });
    updateSettingsAutostartBlock();

    const autoBox = $('#settings-autostart-box');
    if (autoBox) autoBox.addEventListener('click', function (e) {
      if (e.target.closest('[data-settings-autostart]')) {
        e.preventDefault();
        toggleManagerAutostart();
      }
    });
    if (focusSection === 'ssh') {
      const ssh = $('#settings-ssh');
      if (ssh) setTimeout(function () { ssh.scrollIntoView({ block: 'start', behavior: 'smooth' }); }, 60);
    }

    const changeKeyBtn = $('#change-key-btn');
    if (changeKeyBtn) changeKeyBtn.addEventListener('click', async function () {
      const input = $('#s-new-key');
      const newKey = input ? input.value.trim() : '';
      if (newKey.length < 6) {
        toast('访问密钥至少需要 6 位', 'warn');
        if (input) input.focus();
        return;
      }
      changeKeyBtn.disabled = true;
      const oldText = changeKeyBtn.textContent;
      changeKeyBtn.textContent = '更新中…';
      try {
        const res = await api('/api/auth/key', { method: 'POST', body: { new_key: newKey } });
        if (input) input.value = '';
        toast(res.message || '访问密钥已更新', 'ok', 4600);
      } catch (err) {
        toast(err.message || '更新访问密钥失败', 'error');
      } finally {
        changeKeyBtn.disabled = false;
        changeKeyBtn.textContent = oldText;
      }
    });

    function collectSettingsPayload() {
      const payload = {
        frp_dir: $('#s-frp-dir').value.trim(),
        frpc_bin: $('#s-frpc-bin').value.trim(),
        log_level: $('#s-log-level').value,
        server_addr: $('#s-server-addr').value.trim(),
        server_port: $('#s-server-port').value.trim(),
        public_host: $('#s-public-host').value.trim(),
        vhost_http_port: $('#s-vhost-port').value.trim(),
        tls_enable: $('#s-tls').checked,
        log_max_days: $('#s-log-days').value.trim(),
        ssh_host: $('#s-ssh-host').value.trim(),
        ssh_port: $('#s-ssh-port').value.trim(),
        ssh_user: $('#s-ssh-user').value.trim(),
        frps_service: $('#s-frps-service').value.trim(),
        ssh_key: $('#s-ssh-key').value.trim(),
        frps_config: $('#s-frps-config').value.trim(),
        panel_port: $('#s-panel-port').value.trim(),
      };
      const tokenVal = $('#s-auth-token').value.trim();
      if (tokenVal) payload.auth_token = tokenVal;
      if ($('#s-clear-token') && $('#s-clear-token').checked) payload.clear_auth_token = true;
      const sshPass = $('#s-ssh-password').value;
      if (sshPass) payload.ssh_password = sshPass;
      if ($('#s-clear-ssh-password') && $('#s-clear-ssh-password').checked) payload.clear_ssh_password = true;
      return payload;
    }

    const testBtn = $('#settings-test-btn');
    if (testBtn) testBtn.addEventListener('click', async function () {
      if (testBtn.disabled) return;
      const box = $('#settings-test-result');
      testBtn.disabled = true;
      const oldHtml = testBtn.innerHTML;
      testBtn.innerHTML = '<span class="spinner"></span>测通中…';
      if (box) {
        box.hidden = false;
        box.innerHTML = '<div class="selftest-loading"><span class="spinner"></span><span>正在逐项测通，请稍候…</span></div>';
      }
      try {
        const res = await api('/api/server/test', { method: 'POST', body: collectSettingsPayload() });
        if (box) box.innerHTML = selftestHtml(res);
        if (res.passed) toast(res.message || '测通完成', (res.summary && res.summary.warn) ? 'warn' : 'ok', 3600);
        else toast(res.message || '测通未通过', 'warn', 4600);
        if (box) box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      } catch (err) {
        if (box) box.innerHTML = '<div class="form-error show" style="margin:0">' + esc(err.message || '测通请求失败') + '</div>';
      } finally {
        testBtn.disabled = false;
        testBtn.innerHTML = oldHtml;
      }
    });

    const form = $('#settings-form');
    form.addEventListener('submit', async function (e) {
      e.preventDefault();
      const errBox = $('#settings-form-error');
      errBox.classList.remove('show');
      const payload = collectSettingsPayload();

      const btn = $('#settings-save-btn');
      btn.disabled = true;
      const oldText = btn.textContent;
      btn.textContent = '保存中…';
      try {
        const res = await api('/api/settings', { method: 'PUT', body: payload });
        closeModal();
        toast(res.message || '设置已保存', 'ok', res.restart_required ? 5600 : 3600);
        await loadState();
        loadServer(true);
      } catch (err) {
        let msg = err.message || '保存失败';
        if (err.payload && Array.isArray(err.payload.errors) && err.payload.errors.length > 1) msg = err.payload.errors.join('\n');
        errBox.textContent = msg;
        errBox.classList.add('show');
        btn.disabled = false;
        btn.textContent = oldText;
      }
    });
  }

  // ------------------------------------------------------------------
  // 服务器操作
  // ------------------------------------------------------------------

  async function restartServer() {
    const ok = await confirmDialog({
      title: '重启服务器 frps',
      message: '将执行 systemctl restart frps。重启期间所有隧道会短暂断开，frpc 会在几秒内自动重连。',
      confirmText: '确认重启 frps',
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await api('/api/server/restart', { method: 'POST', body: {} });
      if (res.server) { state.server = res.server; renderServer(); }
      toast(res.message || '已重启 frps', 'ok', 4600);
      loadState();
    } catch (e) {
      toast(e.message || '重启 frps 失败', 'error');
      loadServer(true);
    }
  }

  function openServerTest() {
    const html =
      '<div class="modal-head">' +
        '<div><h3 id="modal-title">链路测通</h3><p>逐项检查 frpc 程序、控制端口、SSH、frps 服务与 Token / TLS 一致性</p></div>' +
        '<button class="icon-btn" type="button" data-close-modal aria-label="关闭">' + icon('close') + '</button>' +
      '</div>' +
      '<div class="modal-body">' +
        '<div id="server-test-result" class="selftest-box">' +
          '<div class="selftest-loading"><span class="spinner"></span><span>正在逐项测通，请稍候…</span></div>' +
        '</div>' +
      '</div>' +
      '<div class="modal-foot">' +
        '<button class="btn ghost" type="button" data-close-modal>关闭</button>' +
        '<button class="btn primary" type="button" id="server-test-rerun">' + icon('plug') + '重新测通</button>' +
      '</div>';
    openModal(html, { name: 'server-test', size: 'wide' });
    const run = async function () {
      const box = $('#server-test-result');
      const btn = $('#server-test-rerun');
      if (!box) return;
      if (btn) btn.disabled = true;
      box.innerHTML = '<div class="selftest-loading"><span class="spinner"></span><span>正在逐项测通，请稍候…</span></div>';
      try {
        const res = await api('/api/server/test', { method: 'POST', body: {} });
        if (!$('#server-test-result')) return;
        box.innerHTML = selftestHtml(res);
      } catch (err) {
        if ($('#server-test-result')) {
          box.innerHTML = '<div class="form-error show" style="margin:0">' + esc(err.message || '测通请求失败') + '</div>';
        }
      } finally {
        if (btn) btn.disabled = false;
      }
    };
    const rerun = $('#server-test-rerun');
    if (rerun) rerun.addEventListener('click', run);
    run();
  }

  // ------------------------------------------------------------------
  // 事件绑定 & 初始化
  // ------------------------------------------------------------------

  function bindEvents() {
    const loginForm = $('#login-form');
    if (loginForm) loginForm.addEventListener('submit', submitLogin);
    const loginToggle = $('#login-toggle');
    if (loginToggle) loginToggle.addEventListener('click', toggleLoginKeyVisibility);
    const logoutBtn = $('#logout-btn');
    if (logoutBtn) logoutBtn.addEventListener('click', logout);

    // 左侧工作区切换
    $$('.nav-item[data-view]').forEach(function (item) {
      item.addEventListener('click', function () { switchView(item.dataset.view); });
    });
    window.addEventListener('hashchange', function () {
      const hash = String(window.location.hash || '').replace(/^#/, '');
      if (VIEWS[hash] && hash !== state.view) switchView(hash, { silent: true });
    });

    // 搜索与状态筛选
    const searchInput = $('#global-search');
    if (searchInput) {
      searchInput.addEventListener('input', function () {
        state.searchQuery = searchInput.value.trim().toLowerCase();
        applyListFilter();
      });
      searchInput.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') {
          clearListFilter();
          searchInput.blur();
        }
      });
    }
    $$('[data-status-filter]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        state.statusFilter = btn.dataset.statusFilter;
        $$('[data-status-filter]').forEach(function (b) {
          b.classList.toggle('is-active', b === btn);
        });
        applyListFilter();
      });
    });
    const filterClear = $('#filter-clear');
    if (filterClear) filterClear.addEventListener('click', clearListFilter);

    // 快捷键：/ 聚焦搜索，Alt+1/2/3 切换工作区
    document.addEventListener('keydown', function (e) {
      if (!state.authenticated || state.modal) return;
      const target = e.target;
      const typing = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable);
      if (e.altKey && (e.key === '1' || e.key === '2' || e.key === '3')) {
        e.preventDefault();
        switchView(['tunnels', 'projects', 'server'][Number(e.key) - 1]);
      } else if (e.key === '/' && !typing) {
        e.preventDefault();
        const input = $('#global-search');
        if (input) input.focus();
      }
    });

    $('#refresh-btn').addEventListener('click', async function () {
      const btn = $('#refresh-btn');
      if (btn.disabled) return;
      btn.disabled = true;
      btn.classList.add('spinning');
      await loadState();
      await loadServer(true);
      btn.classList.remove('spinning');
      btn.disabled = false;
    });
    $('#add-btn').addEventListener('click', function () {
      if (state.view === 'projects') openProjectModal(null);
      else if (state.view === 'server') loadServer(true);
      else openTunnelModal(null);
    });
    const startDockerBtn = $('#start-docker-btn');
    if (startDockerBtn) startDockerBtn.addEventListener('click', startDocker);
    const addProjectBtn = $('#add-project-btn');
    if (addProjectBtn) addProjectBtn.addEventListener('click', function () { openProjectModal(null); });
    const projectListEl = $('#project-list');
    if (projectListEl) {
      projectListEl.addEventListener('click', function (e) {
        const btn = e.target.closest('[data-pact]');
        if (!btn) return;
        const act = btn.dataset.pact;
        const id = btn.dataset.id;
        if (act === 'add-empty') { openProjectModal(null); return; }
        const p = findProject(id);
        if (!p) return;
        if (act === 'start' || act === 'stop' || act === 'restart') runProjectAction(id, act);
        else if (act === 'log') openProjectLogs(p);
        else if (act === 'edit') openProjectModal(p);
        else if (act === 'delete') deleteProject(p);
      });
      projectListEl.addEventListener('change', function (e) {
        const input = e.target.closest('input[data-prole="autostart"]');
        if (!input) return;
        toggleProjectAutostart(input.dataset.id, input);
      });
    }
    $('#settings-btn').addEventListener('click', function () { openSettings(); });
    $('#autostart-chip').addEventListener('click', toggleManagerAutostart);
    $('#server-refresh-btn').addEventListener('click', function () { loadServer(true); });
    const dockerRefreshBtn = $('#docker-refresh-btn');
    if (dockerRefreshBtn) dockerRefreshBtn.addEventListener('click', function () { loadServer(true); });

    $$('[data-bulk]').forEach(function (btn) {
      btn.addEventListener('click', function () { bulkAction(btn.dataset.bulk); });
    });

    $('#tunnel-list').addEventListener('click', function (e) {
      const btn = e.target.closest('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      const id = btn.dataset.id;
      if (act === 'add-empty') { openTunnelModal(null); return; }
      if (act === 'retry-state') { loadState(); return; }
      const t = findTunnel(id);
      if (!t) return;
      if (act === 'start' || act === 'stop' || act === 'restart') runTunnelAction(id, act);
      else if (act === 'log') openLogModal(t);
      else if (act === 'edit') openTunnelModal(t);
      else if (act === 'delete') deleteTunnel(t);
    });

    $('#tunnel-list').addEventListener('change', function (e) {
      const input = e.target.closest('input[data-role="autostart"]');
      if (!input) return;
      toggleTunnelAutostart(input.dataset.id, input);
    });

    $('#server-panel').addEventListener('click', function (e) {
      const btn = e.target.closest('[data-server-act]');
      if (!btn) return;
      const act = btn.dataset.serverAct;
      if (act === 'logs') openServerLogs();
      else if (act === 'restart') restartServer();
      else if (act === 'retry') loadServer(true);
      else if (act === 'test') openServerTest();
      else if (act === 'fix') openSettings('ssh');
    });

    const dockerPanel = $('#docker-panel');
    if (dockerPanel) dockerPanel.addEventListener('click', function (e) {
      const btn = e.target.closest('[data-docker-log]');
      if (btn) openDockerLogs(btn.dataset.dockerLog);
    });

    document.addEventListener('click', function (e) {
      const copyBtn = e.target.closest('[data-copy]');
      if (copyBtn) {
        e.preventDefault();
        copyText(copyBtn.dataset.copy || '');
        return;
      }
      if (e.target.closest('[data-close-modal]')) {
        e.preventDefault();
        closeModal();
      }
    });

    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && state.authenticated) {
        loadState();
        if (Date.now() - state.serverLoadedAt > 15000) loadServer(false);
      }
    });
  }

  function startTimers() {
    setInterval(function () {
      if (state.authenticated && !document.hidden) loadState();
    }, 5000);
    setInterval(function () {
      if (!state.authenticated || document.hidden) return;
      if (Date.now() - state.serverLoadedAt >= 15000) loadServer(false);
    }, 5000);
  }

  function init() {
    $('#refresh-btn').innerHTML = icon('refresh');
    $('#add-btn').innerHTML = icon('plus') + '<span>新增隧道</span>';
    const startDockerBtnInit = $('#start-docker-btn');
    if (startDockerBtnInit) startDockerBtnInit.innerHTML = icon('play') + '<span>启动 Docker</span>';
    const addProjectBtnInit = $('#add-project-btn');
    if (addProjectBtnInit) addProjectBtnInit.innerHTML = icon('plus') + '<span>新增项目</span>';
    $('#server-refresh-btn').innerHTML = icon('refresh');
    const dockerRefreshBtnInit = $('#docker-refresh-btn');
    if (dockerRefreshBtnInit) dockerRefreshBtnInit.innerHTML = icon('refresh');
    $('#logout-btn').innerHTML = icon('logout');
    $('#login-toggle').innerHTML = icon('eye');
    bindEvents();
    switchView(initialView(), { silent: true });
    startTimers();
    checkAuth();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
