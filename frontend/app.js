(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const LOADERS = {
    fabric: {
      name: 'Fabric',
      emoji: '🧵',
      desc: '轻量、更新快，适合大多数优化与辅助模组。',
      note: '从 FabricMC 官方 Meta 服务获取配置，安装速度较快。',
      accent: 'fabric',
    },
    forge: {
      name: 'Forge',
      emoji: '⚒️',
      desc: '生态成熟，老牌整合包与大型模组的选择。',
      note: '下载官方安装器并执行客户端安装，首次安装可能需要几分钟。',
      accent: 'forge',
    },
    neoforge: {
      name: 'NeoForge',
      emoji: '🔶',
      desc: 'Forge 的现代分支，面向较新的 Minecraft 版本。',
      note: '安装器与依赖会通过 BMCLAPI 镜像获取，网络不稳时会自动重试。',
      accent: 'neoforge',
    },
  };

  const PHASE_LABEL = {
    prepare: '📋 准备清单',
    download: '📥 下载文件',
    extract: '🗜️ 解压原生库',
    natives: '🧩 原生库',
    loader: '🧵 加载器',
    mod: '🧩 模组文件',
    complete: '✅ 完成',
    done: '✅ 完成',
    java_lookup: '☕ 查询 Java',
    java_download: '☕ 下载 Java',
    java_extract: '📦 解压 Java',
  };

  const TASK_META = {
    install: { emoji: '📦', title: '安装版本' },
    loader: { emoji: '🧵', title: '安装模组加载器' },
    mod: { emoji: '🧩', title: '安装模组' },
    launch: { emoji: '🚀', title: '启动 Minecraft' },
    java: { emoji: '☕', title: '准备 Java' },
  };

  const TAG = { release: '🧱 正式版', snapshot: '🧪 快照', old_alpha: '🕰️ 远古', old_beta: '🕰️ 远古' };
  const SORT_LABEL = {
    relevance: '综合排序',
    downloads: '热门下载',
    follows: '最多关注',
    newest: '最新发布',
    updated: '最近更新',
  };

  const state = {
    mock: !window.ipc,
    init: null,
    config: {},
    paths: {},
    installed: [],
    versions: [],
    latest: null,
    details: new Map(),
    detailPromises: new Map(),
    page: 'home',
    filter: 'release',
    query: '',
    versionLimit: 60,
    javaRuntimes: [],
    sysinfo: {},
    task: null,
    game: { running: false, version: '' },
    stopping: false,
    logs: [],
    unread: 0,
    pendingLaunch: null,
    bootDone: false,
    manifestLoaded: false,
    saveTimer: 0,
    pendingPatch: {},
    saving: false,
    lastModalFocus: null,
    picks: new Map(),
    pickSeq: 1,
    mods: {
      mc: '',
      loader: 'fabric',
      query: '',
      sort: 'downloads',
      results: [],
      total: 0,
      offset: 0,
      limit: 12,
      searched: false,
      loading: false,
      error: '',
      searchSeq: 0,
      searchTimer: 0,
      installed: [],
      installedFor: '',
      installedLoaded: false,
      installedLoading: false,
      installedSeq: 0,
      loaderVersions: [],
      loaderVersionsFor: '',
      loaderSource: '',
      loaderLoading: false,
      loaderError: '',
      selectedVersion: '',
      busyLoader: false,
      busyProjects: new Set(),
    },
  };

  // ------------------------------------------------------------------ helpers
  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, ch => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function formatBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n <= 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let value = n;
    let idx = 0;
    while (value >= 1024 && idx < units.length - 1) { value /= 1024; idx += 1; }
    return idx === 0 ? `${Math.round(value)} ${units[idx]}` : `${value.toFixed(1)} ${units[idx]}`;
  }

  function formatSpeed(bps) {
    const n = Number(bps) || 0;
    return n > 0 ? `${formatBytes(n)}/s` : '';
  }

  function formatNumber(value) {
    const n = Number(value) || 0;
    return n.toLocaleString('zh-CN');
  }

  function compactNumber(value) {
    const n = Number(value) || 0;
    if (n >= 100000000) return `${(n / 100000000).toFixed(1)}亿`;
    if (n >= 10000) return `${(n / 10000).toFixed(1)}万`;
    return formatNumber(n);
  }

  function formatDate(iso) {
    if (!iso) return '—';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return '—';
    return date.toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' });
  }

  function formatPlaytime(seconds) {
    const sec = Number(seconds) || 0;
    if (sec < 60) return '0m';
    const minutes = Math.floor(sec / 60);
    if (minutes < 60) return `${minutes}m`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours}h ${minutes % 60}m`;
    return `${Math.floor(hours / 24)}d ${hours % 24}h`;
  }

  function maxJava() {
    return state.javaRuntimes.reduce((max, item) => Math.max(max, Number(item.major) || 0), 0);
  }

  function nowTime() {
    const d = new Date();
    return d.toTimeString().slice(0, 8);
  }

  function loaderInfo(name) {
    return LOADERS[name] || { name: name || '加载器', emoji: '🧵', desc: '', note: '', accent: 'fabric' };
  }

  function setEmoji(element, char) {
    if (!element) return;
    element.dataset.emoji = char;
    element.textContent = char;
  }

  // ------------------------------------------------------------------ emoji decoration
  const EMOJI_RE = /(?:[\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF]\uFE0F?|[\u{1F000}-\u{1FAFF}]\uFE0F?)(?:\u200D(?:[\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF]|[\u{1F000}-\u{1FAFF}])\uFE0F?)*/gu;
  const EMOJI_SKIP = 'input, textarea, select, option, script, style, .emoji, .console-output';
  let emojiQueued = false;
  const emojiNodes = new Set();

  function emojiifyTextNode(node) {
    const text = node.nodeValue || '';
    if (!text || !/[\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF\u{1F000}-\u{1FAFF}]/u.test(text)) return;
    const parent = node.parentElement;
    if (!parent || parent.closest(EMOJI_SKIP)) return;
    const fragment = document.createDocumentFragment();
    let last = 0;
    let changed = false;
    for (const match of text.matchAll(EMOJI_RE)) {
      const raw = match[0];
      if (!raw || !raw.trim()) continue;
      if (match.index > last) fragment.appendChild(document.createTextNode(text.slice(last, match.index)));
      const span = document.createElement('span');
      span.className = 'emoji';
      span.dataset.emoji = raw;
      span.setAttribute('aria-hidden', 'true');
      span.textContent = raw;
      fragment.appendChild(span);
      last = match.index + raw.length;
      changed = true;
    }
    if (!changed) return;
    if (last < text.length) fragment.appendChild(document.createTextNode(text.slice(last)));
    node.replaceWith(fragment);
  }

  function emojiify(root) {
    if (!root) return;
    if (root.nodeType === Node.TEXT_NODE) { emojiifyTextNode(root); return; }
    if (root.nodeType !== Node.ELEMENT_NODE && root.nodeType !== Node.DOCUMENT_FRAGMENT_NODE) return;
    if (root.nodeType === Node.ELEMENT_NODE && root.closest(EMOJI_SKIP)) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue || !/[\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF\u{1F000}-\u{1FAFF}]/u.test(node.nodeValue)) {
          return NodeFilter.FILTER_REJECT;
        }
        const parent = node.parentElement;
        if (!parent || parent.closest(EMOJI_SKIP)) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(emojiifyTextNode);
  }

  function queueEmoji(root) {
    if (!root) return;
    if (root.nodeType === Node.TEXT_NODE && root.parentElement) emojiNodes.add(root.parentElement);
    else if (root.nodeType === Node.ELEMENT_NODE) emojiNodes.add(root);
    if (emojiQueued) return;
    emojiQueued = true;
    requestAnimationFrame(() => {
      emojiQueued = false;
      const pending = Array.from(emojiNodes);
      emojiNodes.clear();
      pending.forEach(node => emojiify(node));
    });
  }

  function startEmojiObserver() {
    $$('.emoji[data-emoji]').forEach(element => {
      if (!element.textContent.trim()) element.textContent = element.dataset.emoji;
    });
    emojiify(document.body);
    const observer = new MutationObserver(records => {
      for (const record of records) {
        if (record.type === 'childList') {
          record.addedNodes.forEach(node => queueEmoji(node));
        } else if (record.type === 'characterData') {
          queueEmoji(record.target);
        }
      }
    });
    observer.observe(document.body, { childList: true, subtree: true, characterData: true });
  }

  // ------------------------------------------------------------------ bridge
  let seq = 1;
  const pending = new Map();

  function sendRaw(payload) {
    if (window.ipc && window.ipc.postMessage) {
      window.ipc.postMessage(JSON.stringify(payload));
    }
  }

  function rpc(method, params = {}) {
    if (state.mock) return mockRpc(method, params);
    const id = seq++;
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject });
      sendRaw({ type: 'rpc', id, method, params });
    });
  }

  function rejectPending(message) {
    for (const { reject } of pending.values()) {
      reject({ code: 'core_exit', message });
    }
    pending.clear();
  }

  window.__nbss = (message) => {
    if (!message || typeof message !== 'object') return;
    if (message.id !== undefined && Object.prototype.hasOwnProperty.call(message, 'ok')) {
      const waiter = pending.get(message.id);
      if (!waiter) return;
      pending.delete(message.id);
      if (message.ok) waiter.resolve(message.result);
      else waiter.reject(message.error || { code: 'unknown', message: '未知错误' });
      return;
    }
    if (message.event) handleEvent(message);
  };

  if (window.ipc && window.ipc.postMessage) {
    window.ipc.postMessage(JSON.stringify({ type: 'ui_ready' }));
  }

  async function pickPath(kind = 'file', title = '') {
    if (state.mock) {
      return kind === 'folder'
        ? 'C:\\Games\\NBSS67\\data\\minecraft'
        : 'C:\\Program Files\\Eclipse Adoptium\\jdk-21\\bin\\java.exe';
    }
    const id = `pick-${state.pickSeq++}`;
    return new Promise(resolve => {
      state.picks.set(id, resolve);
      sendRaw({ type: 'pick', id, kind, title });
    });
  }

  // ------------------------------------------------------------------ events
  function handleEvent(message) {
    switch (message.event) {
      case 'runtime':
        if (!state.bootDone) {
          setBoot(message.message || '正在准备运行时…', Number(message.percent) || 10);
        }
        break;
      case 'shell':
        if (message.version) {
          $('#app-version').textContent = message.version;
          const about = $('#about-version');
          if (about) about.textContent = message.version;
        }
        break;
      case 'hello':
        setBoot('运行时已就绪，正在打开界面…', 82);
        break;
      case 'core_exit':
        rejectPending('核心运行时已退出');
        if (!state.bootDone) {
          setBoot('核心运行时意外退出', 100, `退出代码：${message.code ?? '未知'}`);
          showBootError('启动器核心已退出，请点击重试。');
        } else {
          toast('启动器核心已退出，请重新打开启动器', 'error', '核心退出');
          setLaunchBusy(false);
        }
        break;
      case 'runtime_error':
        if (!state.bootDone) {
          setBoot('运行时准备失败', 100, message.message || '未知错误');
          showBootError(message.message || '运行时准备失败，请点击重试。');
        } else {
          toast(message.message || '运行时准备失败', 'error', '运行时');
        }
        break;
      case 'task':
        handleTaskEvent(message);
        break;
      case 'progress':
        handleProgress(message);
        break;
      case 'toast':
        toast(message.message, message.level || 'info', message.title || '');
        break;
      case 'log':
        appendLog(message.source || 'launcher', message.line || '', message.level || 'info');
        break;
      case 'state':
        handleStateEvent(message);
        break;
      case 'java_installed':
        refreshJava(false);
        if (state.pendingLaunch) {
          const version = state.pendingLaunch;
          state.pendingLaunch = null;
          toast(`Java ${message.major} 已就绪，继续启动…`, 'success', 'Java 已安装');
          setTimeout(() => launchVersion(version), 500);
        }
        break;
      case 'pick_result': {
        const resolver = state.picks.get(message.id);
        if (resolver) {
          state.picks.delete(message.id);
          resolver(message.cancelled ? '' : (message.path || ''));
        }
        break;
      }
      default:
        break;
    }
  }

  function handleTaskEvent(message) {
    const kind = message.kind || 'install';
    const meta = TASK_META[kind] || TASK_META.install;
    if (message.status === 'started') {
      let title = meta.title;
      if (kind === 'loader') {
        const info = loaderInfo(message.loader);
        title = `安装 ${info.name}${message.version ? ` · ${message.version}` : ''}`;
      } else {
        title = `${meta.title}${message.version ? ` · ${message.version}` : ''}`;
      }
      state.task = {
        id: message.task_id,
        kind,
        version: message.version || '',
        title,
        emoji: kind === 'loader' ? loaderInfo(message.loader).emoji : meta.emoji,
        phase: '准备中…',
        progress: 0,
        stats: '—',
      };
      showTask();
      setLaunchBusy(true);
    } else if (message.status === 'done') {
      if (state.task) {
        state.task.progress = 100;
        state.task.phase = '任务完成';
        updateTaskUI();
      }
      setTimeout(() => hideTask(), 900);
    }
  }

  function handleProgress(message) {
    const phase = message.phase || 'download';
    const isJava = phase.startsWith('java');
    if (!state.task || (message.task_id && state.task.id && message.task_id !== state.task.id)) {
      if (isJava && state.task && state.task.kind !== 'java') return;
      const kind = isJava ? 'java' : (state.task ? state.task.kind : 'install');
      const meta = TASK_META[kind] || TASK_META.install;
      state.task = {
        id: message.task_id || '',
        kind,
        version: '',
        title: meta.title,
        emoji: meta.emoji,
        phase: '',
        progress: 0,
        stats: '—',
      };
      showTask();
      setLaunchBusy(true);
    }
    if (message.task_id) state.task.id = message.task_id;
    const label = PHASE_LABEL[phase] || phase;
    state.task.phase = `${label}${message.message ? ` · ${message.message}` : ''}`;
    const bytesTotal = Number(message.totalBytes) || 0;
    const bytes = Number(message.bytes) || 0;
    const total = Number(message.total) || 0;
    const done = Number(message.done) || 0;
    let pct = 0;
    if (bytesTotal > 0) pct = Math.min(100, (bytes / bytesTotal) * 100);
    else if (total > 0) pct = Math.min(100, (done / total) * 100);
    if (phase === 'complete' || phase === 'done') pct = 100;
    state.task.progress = Math.max(state.task.progress || 0, pct);
    const parts = [];
    if (total > 0) parts.push(`${done.toLocaleString()} / ${total.toLocaleString()} 个文件`);
    if (bytesTotal > 0) parts.push(`${formatBytes(bytes)} / ${formatBytes(bytesTotal)}`);
    const speed = formatSpeed(message.speed);
    if (speed) parts.push(speed);
    state.task.stats = parts.join(' · ') || '—';
    updateTaskUI();
  }

  function handleStateEvent(message) {
    if (message.game === 'running') {
      state.game = { running: true, version: message.version || '' };
      hideTask();
      setLaunchBusy(false);
      renderGameState();
    } else if (message.game === 'stopped') {
      const wasStopping = state.stopping;
      state.stopping = false;
      state.game = { running: false, version: message.version || '' };
      if (message.launchCount !== undefined) state.config.launch_count = Number(message.launchCount) || 0;
      if (message.playTimeSeconds !== undefined) state.config.play_time_seconds = Number(message.playTimeSeconds) || 0;
      setLaunchBusy(false);
      renderGameState();
      renderStats();
      if (message.code && message.code !== 0 && !wasStopping) {
        switchPage('console');
      }
    }
  }

  // ------------------------------------------------------------------ boot
  function setBoot(text, percent, hint) {
    const label = $('#boot-text');
    if (label) label.textContent = text;
    const clamped = Math.max(4, Math.min(100, percent));
    const bar = $('#boot-bar');
    if (bar) bar.style.width = `${clamped}%`;
    const progress = $('#boot-progress');
    if (progress) {
      progress.setAttribute('aria-valuenow', String(Math.round(clamped)));
      progress.setAttribute('aria-valuetext', `${Math.round(clamped)}%`);
    }
    if (hint) {
      const hintNode = $('#boot-hint');
      if (hintNode) hintNode.textContent = hint;
    }
  }

  function showBootError(message) {
    const retry = $('#boot-retry');
    if (retry) retry.classList.remove('hidden');
    const label = $('#boot-text');
    if (label) label.textContent = message;
    const hint = $('#boot-hint');
    if (hint) hint.textContent = '若持续失败，请关闭启动器后重新打开。';
  }

  function hideBoot() {
    state.bootDone = true;
    const boot = $('#boot');
    if (boot) {
      setBoot('✨ 准备就绪', 100);
      setTimeout(() => boot.classList.add('hidden'), 260);
    }
  }

  async function initialize() {
    const retry = $('#boot-retry');
    if (retry) retry.classList.add('hidden');
    setBoot('正在准备运行时…', 7, '正在解压 Python / Go / Java / C++ 组件');
    try {
      const data = await rpc('init');
      applyInit(data);
      hideBoot();
      renderAll();
      if (state.mods.mc) loadInstalledMods(false);
      loadManifest(false);
    } catch (err) {
      console.error(err);
      showBootError(err && err.message ? err.message : '启动器初始化失败');
      setBoot('初始化失败', 100);
    }
  }

  function applyInit(data) {
    state.init = data;
    state.config = data.config || {};
    state.paths = data.paths || {};
    state.installed = data.installed || [];
    state.javaRuntimes = (data.java && data.java.runtimes) || [];
    state.sysinfo = data.sysinfo || {};
    state.latest = data.latest || null;
    state.game = { running: false, version: '' };
    state.logs = [];
    state.mods.mc = baseVersionFor(state.config.selected_version) || '';
    const selectedInstall = state.installed.find(item => item.id === state.config.selected_version);
    if (selectedInstall && selectedInstall.loader) state.mods.loader = selectedInstall.loader;

    const version = data.appVersion || '0.1.1';
    $$('#app-version').forEach(node => { node.textContent = version; });
    const aboutVersion = $('#about-version');
    if (aboutVersion) aboutVersion.textContent = version;

    if (data.latestLog) {
      data.latestLog.split(/\r?\n/).slice(-260).forEach(line => {
        if (line.trim()) appendLog('game', line, 'game', nowTime(), false);
      });
    }
    hydrateForms();
    renderStats();
    renderEnv();
    renderJavaList();
    renderGameState();
    renderProfile();
    renderHomeVersionOptions();
    renderModsSelects();
    renderLoaderCard();
    renderModsResults();
    renderInstalledMods();
    renderConsole();
    updateSideLoader();
    if (data.manifestError) {
      toast(data.manifestError, 'warning', '版本清单');
    }
    if (data.warning) {
      toast(data.warning, 'warning', '游戏目录');
    }
  }

  // ------------------------------------------------------------------ router
  function switchPage(name) {
    if (!name) return;
    state.page = name;
    $$('.nav-item').forEach(btn => {
      const active = btn.dataset.page === name;
      btn.classList.toggle('active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });
    $$('.page').forEach(page => page.classList.toggle('active', page.id === `page-${name}`));
    const content = $('#content');
    if (content) content.scrollTop = 0;
    if (name === 'console') {
      state.unread = 0;
      const badge = $('#console-badge');
      if (badge) badge.classList.add('hidden');
      renderConsole();
      setTimeout(scrollConsole, 30);
    }
    if (name === 'mods') ensureModsPage();
    if (name === 'versions' && !state.manifestLoaded) loadManifest(false);
    if (name === 'home') updateHomeMeta();
  }

  // ------------------------------------------------------------------ home
  function baseVersionFor(versionId) {
    if (!versionId) return '';
    const item = state.installed.find(v => v.id === versionId);
    if (item && item.loader && item.minecraft) return item.minecraft;
    const known = state.versions.find(v => v.id === versionId);
    if (known) return known.id;
    return versionId;
  }

  function currentSelectedVersion() {
    const select = $('#home-version');
    return select ? select.value : (state.config.selected_version || '');
  }

  function selectedInstalled() {
    const id = currentSelectedVersion();
    return state.installed.find(v => v.id === id) || null;
  }

  function installedLoaderFor(mcVersion, loader) {
    if (!mcVersion || !loader) return null;
    const rows = state.installed.filter(item => {
      if (!item.loader || item.loader !== loader) return false;
      const base = item.minecraft || baseVersionFor(item.id);
      return !base || base === mcVersion;
    });
    rows.sort((a, b) => String(b.installedAt || '').localeCompare(String(a.installedAt || '')));
    return rows[0] || null;
  }

  function renderProfile() {
    const name = state.config.username || 'Steve';
    const hour = new Date().getHours();
    const greeting = hour < 5 ? '夜深了' : hour < 11 ? '早上好' : hour < 13 ? '中午好' : hour < 18 ? '下午好' : '晚上好';
    const greetingNode = $('#home-greeting');
    if (greetingNode) greetingNode.textContent = greeting;
    const nameNode = $('#home-name');
    if (nameNode) nameNode.textContent = name;
    const profileName = $('#profile-name');
    if (profileName) profileName.textContent = name;
    const homeUser = $('#home-username');
    if (homeUser) homeUser.value = name;
    const setUser = $('#set-username');
    if (setUser) setUser.value = name;
  }

  function renderStats() {
    const installed = $('#stat-installed');
    if (installed) installed.textContent = String(state.installed.length);
    const mods = $('#stat-mods');
    if (mods) mods.textContent = state.mods.installedLoaded ? String(state.mods.installed.length) : '—';
    const playtime = $('#stat-playtime');
    if (playtime) playtime.textContent = formatPlaytime(state.config.play_time_seconds);
    const launches = $('#stat-launches');
    if (launches) launches.textContent = String(state.config.launch_count || 0);
  }

  function renderEnv() {
    const max = maxJava();
    const java = $('#env-java');
    if (java) java.textContent = max ? `${max} · ${state.javaRuntimes.length} 个` : '未找到 Java';
    const mem = Number(state.config.memory_mb) || 2048;
    const total = Number(state.sysinfo.memoryTotalMB) || 0;
    const memory = $('#env-memory');
    if (memory) memory.textContent = total ? `${(mem / 1024).toFixed(1)} / ${(total / 1024).toFixed(0)} GB` : `${(mem / 1024).toFixed(1)} GB`;
    const os = $('#env-os');
    if (os) {
      os.textContent = state.sysinfo.os || 'Windows';
      os.title = state.sysinfo.os || 'Windows';
    }
    const data = $('#env-data');
    if (data) {
      data.textContent = state.paths.dataDir || '—';
      data.title = state.paths.dataDir || '';
    }
    const bar = $('#env-mem-bar');
    if (bar) bar.style.width = total ? `${Math.min(100, (mem / total) * 100)}%` : '35%';
    const status = $('#mini-status');
    if (status) {
      const emoji = $('#mini-status-emoji');
      const title = $('#mini-status-title');
      const sub = $('#mini-status-sub');
      if (max) {
        setEmoji(emoji, '☕');
        if (title) title.textContent = `Java ${max} 就绪`;
        if (sub) sub.textContent = `${state.javaRuntimes.length} 个运行时 · 自动选择`;
      } else {
        setEmoji(emoji, '⚠️');
        if (title) title.textContent = '未找到 Java';
        if (sub) sub.textContent = '请到设置中指定';
      }
    }
    const memTotal = $('#mem-total');
    if (memTotal) memTotal.textContent = total ? `本机 ${(total / 1024).toFixed(0)} GB` : '本机 —';
    updateTitlebarStatus();
  }

  function renderHomeVersionOptions() {
    const select = $('#home-version');
    if (!select) return;
    const current = select.value || state.config.selected_version;
    const releases = state.versions.filter(v => v.type === 'release');
    const installedIds = new Set(state.installed.map(v => v.id));
    const known = new Set();
    select.innerHTML = '';

    const addGroup = (label, items) => {
      const valid = items.filter(item => item && item.id && !known.has(item.id));
      if (!valid.length) return;
      const group = document.createElement('optgroup');
      group.label = label;
      valid.forEach(item => {
        known.add(item.id);
        const opt = document.createElement('option');
        opt.value = item.id;
        const meta = state.installed.find(entry => entry.id === item.id);
        let prefix = installedIds.has(item.id) ? '✅ ' : '';
        if (meta && meta.loader) prefix = `${loaderInfo(meta.loader).emoji} `;
        const suffix = meta && meta.loader
          ? `${meta.loaderVersion || ''} · ${meta.minecraft || ''}`.replace(/^ · /, '')
          : '';
        opt.textContent = `${prefix}${item.id}${suffix ? `  ${suffix}` : ''}`;
        group.appendChild(opt);
      });
      select.appendChild(group);
    };

    const installedLoaders = state.installed.filter(v => v.loader);
    const installedVanilla = state.installed.filter(v => !v.loader);
    addGroup('已安装的模组版本', installedLoaders);
    addGroup('已安装的原版', installedVanilla);
    addGroup('Mojang 正式版', releases);

    if (!select.options.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = '暂无版本，请刷新版本清单';
      select.appendChild(opt);
    }
    let target = current;
    if (!target || !Array.from(select.options).some(o => o.value === target)) {
      const firstInstalled = state.installed.find(v => v.loader) || state.installed[0];
      if (firstInstalled && Array.from(select.options).some(o => o.value === firstInstalled.id)) {
        target = firstInstalled.id;
      } else if (state.latest && state.latest.release && Array.from(select.options).some(o => o.value === state.latest.release)) {
        target = state.latest.release;
      } else {
        target = select.options[0] ? select.options[0].value : '';
      }
    }
    select.value = target;
    if (target && target !== state.config.selected_version) {
      state.config.selected_version = target;
    }
    updateHomeMeta();
    updateSideLoader();
    renderRecent();
  }

  function updateHomeMeta() {
    const id = currentSelectedVersion();
    const meta = $('#home-version-meta');
    if (!meta) return;
    if (!id) {
      meta.textContent = '还没有可用的版本';
      setLaunchBusy(false, true);
      return;
    }
    const installed = state.installed.find(v => v.id === id);
    if (installed && installed.loader) {
      const info = loaderInfo(installed.loader);
      meta.innerHTML = [
        '✅ 已安装',
        `${info.emoji} ${escapeHtml(info.name)} ${escapeHtml(installed.loaderVersion || '')}`,
        `🧱 Minecraft ${escapeHtml(installed.minecraft || '')}`,
        installed.javaMajor ? `☕ Java ${installed.javaMajor}` : '',
      ].filter(Boolean).join(' · ');
      updateHeroLoader(installed);
      setLaunchBusy(false);
      return;
    }
    const detail = state.details.get(id);
    if (!detail) {
      meta.innerHTML = `${installed ? '✅ 已安装' : '📦 未安装'} · 正在读取详细信息…`;
      updateHeroLoader(installed || null);
      return;
    }
    if (detail.error) {
      meta.innerHTML = `${installed ? '✅ 已安装' : '📦 未安装'} · <span class="warn">详情获取失败</span>`;
      updateHeroLoader(installed || null);
      return;
    }
    const java = Number(detail.javaMajor) || 0;
    const warn = java && java > maxJava();
    meta.innerHTML = [
      installed ? '✅ 已安装' : '📦 未安装',
      `🧱 ${detail.type === 'snapshot' ? '快照' : '正式版'}`,
      `☕ Java ${java}`,
      `💾 ${formatBytes(detail.totalDownload)}`,
      warn ? `<span class="warn">⚠️ 本机 Java ${maxJava() || '无'} 版本不足，首次启动会提示下载</span>` : '',
    ].filter(Boolean).join(' · ');
    updateHeroLoader(null);
  }

  function updateHeroLoader(installed) {
    const pill = $('#hero-loader-pill');
    if (!pill) return;
    if (installed && installed.loader) {
      const info = loaderInfo(installed.loader);
      pill.textContent = `${info.emoji} ${info.name} ${installed.loaderVersion || ''}`.trim();
      pill.classList.remove('dim');
    } else {
      pill.textContent = '🧱 原版';
      pill.classList.add('dim');
    }
  }

  function updateSideLoader() {
    const emoji = $('#side-loader-emoji');
    const title = $('#side-loader-title');
    const sub = $('#side-loader-sub');
    if (!title || !sub) return;
    const mc = state.mods.mc || baseVersionFor(state.config.selected_version);
    const loader = state.mods.loader || 'fabric';
    const info = loaderInfo(loader);
    const installed = mc ? installedLoaderFor(mc, loader) : null;
    setEmoji(emoji, info.emoji);
    if (installed) {
      title.textContent = `${info.name} ${installed.loaderVersion || ''}`.trim();
      sub.textContent = `${mc} · 加载器就绪`;
    } else if (mc) {
      title.textContent = `${info.name} · ${mc}`;
      sub.textContent = '尚未安装 · 去模组工坊';
    } else {
      title.textContent = '模组环境';
      sub.textContent = '正在检查…';
    }
  }

  function updateTitlebarStatus() {
    const node = $('#titlebar-status-text');
    if (!node) return;
    node.textContent = state.game.running
      ? `游戏运行中 · ${state.game.version || ''}`.trim()
      : '本地 · 离线模式';
  }

  function renderRecent() {
    const root = $('#recent-list');
    if (!root) return;
    const releases = state.versions.filter(v => v.type === 'release').slice(0, 5);
    if (!releases.length) {
      root.innerHTML = '<div class="skeleton-row"></div><div class="skeleton-row"></div><div class="skeleton-row"></div><div class="skeleton-row"></div><div class="skeleton-row"></div>';
      return;
    }
    const installed = new Set(state.installed.map(v => v.id));
    const loaders = new Map();
    state.installed.filter(v => v.loader).forEach(v => {
      const base = v.minecraft || '';
      if (!loaders.has(base)) loaders.set(base, []);
      loaders.get(base).push(v);
    });
    root.innerHTML = releases.map(v => {
      const loaderRows = loaders.get(v.id) || [];
      const loaderTag = loaderRows.length ? `<span class="installed-tag">${loaderInfo(loaderRows[0].loader).emoji}</span>` : '';
      return `
        <button class="recent-item" data-recent="${escapeHtml(v.id)}">
          <span class="ri-top">🧱${installed.has(v.id) ? '<span class="installed-tag">✅</span>' : ''}${loaderTag}</span>
          <b>${escapeHtml(v.id)}</b>
          <small>${formatDate(v.releaseTime)}</small>
        </button>`;
    }).join('');
    $$('[data-recent]', root).forEach(item => {
      item.addEventListener('click', () => {
        const id = item.dataset.recent;
        const select = $('#home-version');
        if (select) select.value = id;
        state.config.selected_version = id;
        queueSave({ selected_version: id });
        loadDetail(id);
        switchPage('home');
        updateHomeMeta();
        updateSideLoader();
      });
    });
  }

  function renderPromo() {
    const node = $('#promo-sub');
    if (!node) return;
    const loaderCount = state.installed.filter(v => v.loader).length;
    const modCount = state.mods.installedLoaded ? state.mods.installed.length : 0;
    if (state.installed.length) {
      node.textContent = `已安装 ${loaderCount} 个加载器版本 · ${modCount} 个模组。在线挑选适配模组，一键加入世界。`;
    } else {
      node.textContent = 'Fabric / Forge / NeoForge 一键安装，在线挑选适配模组。';
    }
    const modsStat = $('#stat-mods');
    if (modsStat && !state.mods.installedLoaded) modsStat.textContent = '—';
  }

  // ------------------------------------------------------------------ manifest
  async function loadManifest(force = false) {
    if (state.mock) {
      const data = await mockRpc('manifest', { force });
      applyManifest(data);
      return;
    }
    try {
      const data = await rpc('manifest', { force });
      applyManifest(data);
    } catch (err) {
      state.manifestLoaded = false;
      const list = $('#version-list');
      if (list && state.page === 'versions') {
        list.innerHTML = `<div class="empty-state"><span>📡</span><b>版本清单获取失败</b><p>${escapeHtml(err.message || '请检查网络')}</p></div>`;
      }
      toast(err.message || '版本清单获取失败', 'warning', '网络');
    }
  }

  function applyManifest(data) {
    state.manifestLoaded = true;
    state.versions = (data.versions || []).slice().sort((a, b) => String(b.releaseTime || '').localeCompare(String(a.releaseTime || '')));
    state.latest = data.latest || state.latest;
    state.installed = state.installed.map(item => {
      const found = state.versions.find(v => v.id === item.id);
      return found ? { ...item, type: found.type } : item;
    });
    const target = baseVersionFor(state.config.selected_version) || state.latest?.release || '';
    if (!state.mods.mc) state.mods.mc = target;
    renderHomeVersionOptions();
    renderRecent();
    renderVersions();
    renderModsSelects();
    const selected = currentSelectedVersion();
    if (selected) loadDetail(selected);
    if (data.warning) toast(data.warning, 'warning', '版本清单');
    if (data.source === 'network') toast('版本清单已更新', 'success', 'Mojang 官方源');
  }

  // ------------------------------------------------------------------ details
  async function loadDetail(versionId) {
    if (!versionId) return null;
    if (state.details.has(versionId)) return state.details.get(versionId);
    if (state.detailPromises.has(versionId)) return state.detailPromises.get(versionId);
    const promise = rpc('version_detail', { version_id: versionId })
      .then(detail => {
        state.details.set(versionId, detail);
        if (detail.installed) markInstalled(versionId, false);
        updateHomeMeta();
        updateVersionRow(versionId);
        return detail;
      })
      .catch(err => {
        const detail = { id: versionId, error: err.message || '详情获取失败' };
        state.details.set(versionId, detail);
        updateHomeMeta();
        updateVersionRow(versionId);
        return detail;
      })
      .finally(() => state.detailPromises.delete(versionId));
    state.detailPromises.set(versionId, promise);
    return promise;
  }

  function markInstalled(versionId, reRender = true) {
    if (!state.installed.some(v => v.id === versionId)) {
      const meta = state.versions.find(v => v.id === versionId) || { id: versionId, type: 'release' };
      state.installed.unshift({ id: versionId, type: meta.type, installedAt: new Date().toISOString() });
    }
    if (reRender) {
      renderStats();
      renderHomeVersionOptions();
      renderVersions();
      renderRecent();
      renderPromo();
      updateHomeMeta();
    }
  }

  // ------------------------------------------------------------------ versions page
  function renderLoaderStrip() {
    const root = $('#loader-strip');
    if (!root) return;
    root.innerHTML = Object.entries(LOADERS).map(([key, info]) => {
      const rows = state.installed.filter(v => v.loader === key);
      const cta = rows.length ? `已安装 ${rows.length} 个` : '去安装 →';
      return `
        <button class="loader-tile" data-loader="${key}" type="button">
          <span class="lt-ico">${info.emoji}</span>
          <span class="lt-copy"><b>${info.name}</b><small>${rows.length ? rows.map(v => v.loaderVersion || v.id).slice(0, 2).join(' · ') : info.desc}</small></span>
          <span class="lt-cta">${cta}</span>
        </button>`;
    }).join('');
    $$('.loader-tile', root).forEach(tile => {
      tile.addEventListener('click', () => {
        const loader = tile.dataset.loader;
        const mc = baseVersionFor(currentSelectedVersion()) || state.latest?.release || '';
        changeModsTarget({ mc, loader });
        switchPage('mods');
      });
    });
  }

  function allVersionEntries() {
    const map = new Map();
    state.versions.forEach(v => map.set(v.id, { ...v }));
    state.installed.forEach(item => {
      if (map.has(item.id)) {
        map.set(item.id, { ...map.get(item.id), ...item });
      } else {
        map.set(item.id, {
          id: item.id,
          type: item.type || 'release',
          releaseTime: item.installedAt || '',
          loader: item.loader || '',
          loaderVersion: item.loaderVersion || '',
          minecraft: item.minecraft || '',
          javaMajor: item.javaMajor || 0,
          installedAt: item.installedAt || '',
          pseudo: true,
        });
      }
    });
    return Array.from(map.values()).sort((a, b) => {
      const aLoader = a.loader ? 1 : 0;
      const bLoader = b.loader ? 1 : 0;
      if (aLoader !== bLoader) return bLoader - aLoader;
      return String(b.releaseTime || b.installedAt || '').localeCompare(String(a.releaseTime || a.installedAt || ''));
    });
  }

  function filteredVersions() {
    let list = allVersionEntries();
    if (state.filter === 'installed') {
      const ids = new Set(state.installed.map(v => v.id));
      list = list.filter(v => ids.has(v.id));
    } else {
      list = list.filter(v => !v.pseudo && v.type === state.filter);
    }
    const q = state.query.trim().toLowerCase();
    if (q) list = list.filter(v => `${v.id} ${v.minecraft || ''} ${v.loaderVersion || ''}`.toLowerCase().includes(q));
    return list;
  }

  function renderVersions() {
    const root = $('#version-list');
    if (!root) return;
    renderLoaderStrip();
    if (!state.manifestLoaded && !state.versions.length && !state.installed.length) {
      root.innerHTML = `<div class="empty-state"><span>📦</span><b>版本清单还没准备好</b><p>点击右上角“刷新”获取 Mojang 官方版本</p></div>`;
      const count = $('#version-count');
      if (count) count.textContent = '—';
      $('#version-more')?.classList.add('hidden');
      return;
    }
    const list = filteredVersions();
    const count = $('#version-count');
    if (count) count.textContent = `${list.length} 个版本`;
    const installedIds = new Set(state.installed.map(v => v.id));
    if (!list.length) {
      root.innerHTML = `<div class="empty-state"><span>🔍</span><b>没有找到匹配的版本</b><p>换个关键词，或者切换筛选条件</p></div>`;
      $('#version-more')?.classList.add('hidden');
      return;
    }
    const visible = list.slice(0, state.versionLimit);
    root.innerHTML = visible.map(v => versionRowHtml(v, installedIds)).join('');
    $('#version-more')?.classList.toggle('hidden', visible.length >= list.length);
  }

  function versionRowHtml(v, installedIds) {
    const detail = state.details.get(v.id);
    const installed = installedIds.has(v.id) || (detail && detail.installed);
    const loader = v.loader || '';
    const info = loaderInfo(loader);
    const java = detail && !detail.error ? Number(detail.javaMajor) || 0 : Number(v.javaMajor) || 0;
    const size = detail && !detail.error ? formatBytes(detail.totalDownload) : '';
    const icon = loader ? info.emoji : v.type === 'snapshot' ? '🧪' : (v.type.startsWith('old') ? '🕰️' : '🧱');
    const loaderTag = loader ? `<span class="tag loader">${info.emoji} ${info.name} ${escapeHtml(v.loaderVersion || '')}</span>` : '';
    const baseTag = loader && v.minecraft ? `<span class="tag">🧱 ${escapeHtml(v.minecraft)}</span>` : '';
    return `
      <div class="version-row" data-version="${escapeHtml(v.id)}">
        <div class="version-icon">${icon}</div>
        <div class="version-main" role="button" tabindex="0" data-detail="${escapeHtml(v.id)}" aria-label="查看版本 ${escapeHtml(v.id)} 详情">
          <div class="version-title">
            <b>${escapeHtml(v.id)}</b>
            ${loader ? '' : `<span class="tag">${escapeHtml(TAG[v.type] || v.type || '')}</span>`}
            ${loaderTag}
            ${baseTag}
            ${installed ? '<span class="tag installed">✅ 已安装</span>' : ''}
            ${java ? `<span class="tag java">☕ Java ${java}</span>` : ''}
          </div>
          <div class="version-sub">
            <span>📅 ${formatDate(v.releaseTime || v.installedAt)}</span>
            ${size ? `<span>💾 ${size}</span>` : '<span>👆 点击查看详情</span>'}
            ${!loader && v.id === (state.latest && state.latest.release) ? '<span>✨ 最新正式版</span>' : ''}
          </div>
        </div>
        <div class="version-actions">
          ${installed || loader
            ? `<button class="btn sm" data-act="launch" data-id="${escapeHtml(v.id)}">🚀 启动</button>`
            : `<button class="btn sm" data-act="install" data-id="${escapeHtml(v.id)}">📥 安装</button>`}
        </div>
      </div>`;
  }

  function updateVersionRow(id) {
    const rows = $$('.version-row');
    const row = rows.find(item => item.dataset.version === id);
    if (!row) return;
    const v = allVersionEntries().find(item => item.id === id);
    if (!v) return;
    const installed = new Set(state.installed.map(item => item.id));
    const temp = document.createElement('div');
    temp.innerHTML = versionRowHtml(v, installed).trim();
    const replacement = temp.firstElementChild;
    if (replacement) row.replaceWith(replacement);
  }

  // ------------------------------------------------------------------ mods page
  const loaderVersionCache = new Map();

  function modsKey() {
    return `${state.mods.loader}@${state.mods.mc}`;
  }

  function ensureModsPage() {
    const selected = state.installed.find(v => v.id === state.config.selected_version);
    if (!state.mods.mc) {
      state.mods.mc = (selected && selected.loader ? selected.minecraft : baseVersionFor(state.config.selected_version))
        || state.latest?.release || state.installed[0]?.id || '';
    }
    if (selected && selected.loader && !state.mods.loader) state.mods.loader = selected.loader;
    renderModsSelects();
    renderModsContext();
    renderLoaderCard();
    renderModsResults();
    renderInstalledMods();
    updateSideLoader();
    ensureLoaderVersions(false);
    loadInstalledMods(false);
    if (!state.mods.searched && !state.mods.loading && state.mods.mc) {
      setTimeout(() => { if (state.page === 'mods') searchMods(true); }, 120);
    }
  }

  function renderModsSelects() {
    const select = $('#mods-mc');
    if (!select) return;
    const current = state.mods.mc || baseVersionFor(state.config.selected_version) || state.latest?.release || '';
    const installedBases = new Set();
    state.installed.forEach(item => {
      if (item.loader) {
        if (item.minecraft) installedBases.add(item.minecraft);
      } else {
        installedBases.add(item.id);
      }
    });
    const known = new Set();
    select.innerHTML = '';
    const addGroup = (label, items) => {
      const valid = items.filter(item => item && !known.has(item));
      if (!valid.length) return;
      const group = document.createElement('optgroup');
      group.label = label;
      valid.forEach(id => {
        known.add(id);
        const opt = document.createElement('option');
        opt.value = id;
        opt.textContent = `${installedBases.has(id) ? '✅ ' : ''}${id}`;
        group.appendChild(opt);
      });
      select.appendChild(group);
    };
    addGroup('已安装的游戏版本', Array.from(installedBases));
    addGroup('Mojang 正式版', state.versions.filter(v => v.type === 'release').slice(0, 80).map(v => v.id));
    if (current && !known.has(current)) {
      const opt = document.createElement('option');
      opt.value = current;
      opt.textContent = current;
      select.appendChild(opt);
    }
    if (!select.options.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = '请先刷新版本清单';
      select.appendChild(opt);
    }
    select.value = current;

    $$('#mods-loader button').forEach(btn => {
      const active = btn.dataset.loader === state.mods.loader;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    const sort = $('#mod-sort');
    if (sort) sort.value = state.mods.sort;
  }

  function renderModsContext() {
    const root = $('#mods-context-state');
    if (!root) return;
    const mc = state.mods.mc;
    const loader = state.mods.loader;
    const info = loaderInfo(loader);
    if (!mc) {
      root.innerHTML = '🎯 先选择一个 Minecraft 版本，再挑选加载器。';
      return;
    }
    const installed = installedLoaderFor(mc, loader);
    const mods = state.mods.installedLoaded ? state.mods.installed.length : null;
    const compatible = state.mods.installedLoaded
      ? state.mods.installed.filter(item => item.compatible).length
      : null;
    const loaderChip = installed
      ? `<span class="tag installed">✅ ${escapeHtml(info.name)} ${escapeHtml(installed.loaderVersion || '')}</span>`
      : `<span class="tag warn">⚠️ ${escapeHtml(info.name)} 尚未安装</span>`;
    root.innerHTML = [
      `🎯 目标：<b>Minecraft ${escapeHtml(mc)}</b> + <b>${info.emoji} ${escapeHtml(info.name)}</b>`,
      loaderChip,
      mods === null ? '<span class="tag">正在统计模组…</span>' : `<span class="tag">🧩 ${mods} 个模组 · ${compatible} 个匹配</span>`,
    ].join(' ');
  }

  function ensureLoaderVersions(force = false) {
    const mc = state.mods.mc;
    const loader = state.mods.loader;
    if (!mc) {
      renderLoaderCard();
      return;
    }
    const key = `${loader}@${mc}`;
    if (!force && state.mods.loaderVersionsFor === key && (state.mods.loaderVersions.length || state.mods.loaderLoading || state.mods.loaderError)) {
      return;
    }
    const cached = loaderVersionCache.get(key);
    if (!force && cached) {
      state.mods.loaderVersions = cached.versions;
      state.mods.loaderSource = cached.source || '';
      state.mods.loaderError = '';
      state.mods.loaderVersionsFor = key;
      state.mods.selectedVersion = cached.recommended || cached.versions[0]?.version || '';
      renderLoaderCard();
      renderModsContext();
      return;
    }
    state.mods.loaderVersionsFor = key;
    state.mods.loaderLoading = true;
    state.mods.loaderError = '';
    state.mods.loaderVersions = [];
    state.mods.loaderSource = '';
    state.mods.selectedVersion = '';
    renderLoaderCard();
    rpc('loader_versions', { mc_version: mc, loader, force })
      .then(data => {
        if (state.mods.loaderVersionsFor !== key) return;
        const versions = data.versions || [];
        const recommended = data.recommended || versions.find(v => v.recommended)?.version || versions[0]?.version || '';
        loaderVersionCache.set(key, { versions, recommended, source: data.source || '' });
        state.mods.loaderVersions = versions;
        state.mods.loaderSource = data.source || '';
        state.mods.selectedVersion = recommended;
        state.mods.loaderLoading = false;
        renderLoaderCard();
        renderModsContext();
      })
      .catch(err => {
        if (state.mods.loaderVersionsFor !== key) return;
        state.mods.loaderLoading = false;
        state.mods.loaderError = (err && err.message) || '加载器版本获取失败';
        renderLoaderCard();
        renderModsContext();
      });
  }

  function renderLoaderCard() {
    const info = loaderInfo(state.mods.loader);
    const badge = $('#loader-badge');
    setEmoji(badge, info.emoji);
    const name = $('#loader-name');
    if (name) name.textContent = info.name;
    const desc = $('#loader-desc');
    if (desc) desc.textContent = info.desc;

    const mc = state.mods.mc;
    const installed = installedLoaderFor(mc, state.mods.loader);
    const chip = $('#loader-state');
    if (chip) {
      chip.className = 'chip';
      if (state.mods.loaderLoading) {
        chip.textContent = '读取中…';
      } else if (state.mods.loaderError) {
        chip.textContent = '获取失败';
        chip.classList.add('warn');
      } else if (installed) {
        chip.textContent = '✅ 已安装';
        chip.classList.add('good');
      } else {
        chip.textContent = '未安装';
      }
    }

    const select = $('#loader-version');
    if (select) {
      const current = state.mods.selectedVersion;
      select.innerHTML = '<option value="">推荐版本（自动选择）</option>' + state.mods.loaderVersions.map(row => {
        const suffix = row.recommended ? ' · 推荐' : '';
        return `<option value="${escapeHtml(row.version)}">${escapeHtml(row.version)}${suffix}</option>`;
      }).join('');
      const values = Array.from(select.options).map(opt => opt.value);
      if (current && values.includes(current)) select.value = current;
      else if (!state.mods.selectedVersion && installed && values.includes(installed.loaderVersion)) select.value = installed.loaderVersion;
    }

    const note = $('#loader-note');
    if (note) {
      if (!mc) {
        note.innerHTML = '先在“目标环境”选择一个 Minecraft 版本。';
      } else if (state.mods.loaderLoading) {
        note.innerHTML = `正在获取 <b>${escapeHtml(info.name)}</b> 可用版本…`;
      } else if (state.mods.loaderError) {
        note.innerHTML = `<b class="warn">⚠️ ${escapeHtml(state.mods.loaderError)}</b><br>点击右侧刷新按钮重试；已缓存的安装仍可正常使用。`;
      } else if (installed) {
        note.innerHTML = `✅ 已安装 <b>${escapeHtml(installed.id)}</b><br>加载器版本 ${escapeHtml(installed.loaderVersion || '—')} · ${escapeHtml(info.note)}`;
      } else if (!state.mods.loaderVersions.length) {
        note.innerHTML = `该 Minecraft 版本暂时没有可用的 <b>${escapeHtml(info.name)}</b> 版本。`;
      } else {
        const source = state.mods.loaderSource === 'bmclapi' ? 'BMCLAPI 镜像' : '官方源';
        note.innerHTML = `目标：<b>Minecraft ${escapeHtml(mc)}</b> + <b>${escapeHtml(info.name)}</b><br>${escapeHtml(info.note)} 当前版本列表来自 ${source}。`;
      }
    }

    const install = $('#btn-loader-install');
    if (install) {
      install.disabled = Boolean(state.mods.busyLoader || state.mods.loaderLoading || !mc || state.mods.loaderVersions.length === 0 && !state.mods.loaderError);
      const chosen = select && select.value ? ` ${select.value}` : '';
      if (state.mods.busyLoader) install.textContent = '🔄 正在安装…';
      else if (installed) install.textContent = `🔄 重新安装${chosen || ` ${installed.loaderVersion || ''}`}`.trim();
      else install.textContent = `📥 下载并安装${chosen || ''}`;
    }
    const refresh = $('#btn-loader-versions');
    if (refresh) refresh.classList.toggle('spinning', Boolean(state.mods.loaderLoading));
  }

  async function installLoader() {
    if (state.mods.busyLoader) return;
    const mc = state.mods.mc;
    const loader = state.mods.loader;
    if (!mc) {
      toast('请先选择目标 Minecraft 版本', 'warning', '目标环境');
      return;
    }
    const select = $('#loader-version');
    const loaderVersion = select ? select.value : (state.mods.selectedVersion || '');
    state.mods.busyLoader = true;
    renderLoaderCard();
    setLaunchBusy(true);
    try {
      const result = await rpc('loader_install', {
        mc_version: mc,
        loader,
        loader_version: loaderVersion,
      });
      if (result && result.installed) state.installed = result.installed;
      else markInstalled(result.version, false);
      if (result && result.version) {
        state.config.selected_version = result.version;
        state.details.delete(result.version);
      }
      if (result && result.loaderVersion) state.mods.selectedVersion = result.loaderVersion;
      loaderVersionCache.delete(`${loader}@${mc}`);
      state.mods.installedLoaded = false;
      state.mods.installedFor = '';
      renderStats();
      renderHomeVersionOptions();
      renderRecent();
      renderLoaderStrip();
      renderVersions();
      renderLoaderCard();
      renderModsContext();
      renderPromo();
      updateSideLoader();
      const homeSelect = $('#home-version');
      if (homeSelect && result && result.version) homeSelect.value = result.version;
      updateHomeMeta();
      await loadInstalledMods(true);
    } catch (err) {
      toastError(err);
    } finally {
      state.mods.busyLoader = false;
      renderLoaderCard();
      if (!state.task) setLaunchBusy(false);
      scheduleHideTask();
    }
  }

  async function searchMods(reset = true) {
    const mc = state.mods.mc;
    if (!mc) {
      state.mods.error = '请先选择目标 Minecraft 版本';
      state.mods.loading = false;
      renderModsResults();
      return;
    }
    const seq = ++state.mods.searchSeq;
    state.mods.loading = true;
    state.mods.error = '';
    if (reset) {
      state.mods.offset = 0;
      state.mods.results = [];
    }
    renderModsResults();
    try {
      const data = await rpc('mods_search', {
        query: state.mods.query.trim(),
        mc_version: mc,
        loader: state.mods.loader,
        offset: reset ? 0 : state.mods.results.length,
        limit: state.mods.limit,
        sort: state.mods.sort,
      });
      if (seq !== state.mods.searchSeq) return;
      const hits = data.hits || [];
      state.mods.results = reset ? hits : state.mods.results.concat(hits);
      state.mods.total = Number(data.total) || state.mods.results.length;
      state.mods.searched = true;
    } catch (err) {
      if (seq !== state.mods.searchSeq) return;
      state.mods.error = (err && err.message) || 'Modrinth 搜索失败';
    } finally {
      if (seq === state.mods.searchSeq) {
        state.mods.loading = false;
        renderModsResults();
      }
    }
  }

  function modCardHtml(hit) {
    const installed = state.mods.installed.find(item => item.projectId === hit.projectId);
    const busy = state.mods.busyProjects.has(hit.projectId);
    const icon = hit.iconUrl
      ? `<span class="mod-icon">🧩<img src="${escapeHtml(hit.iconUrl)}" alt="" loading="lazy"></span>`
      : '<span class="mod-icon">🧩</span>';
    const categories = (hit.categories || []).filter(c => !['fabric', 'forge', 'neoforge', 'quilt'].includes(c)).slice(0, 3);
    const tags = [
      ...categories.map(c => `<span class="tag">${escapeHtml(c)}</span>`),
      hit.clientSide === 'required' || hit.clientSide === 'optional' ? '<span class="tag">客户端</span>' : '',
    ].filter(Boolean).join('');
    const buttonLabel = busy ? '下载中…' : (installed ? '✅ 已安装' : '📥 安装');
    const disabled = busy || installed ? 'disabled' : '';
    return `
      <article class="mod-card ${installed ? 'is-installed' : ''}">
        <div class="mod-head">
          ${icon}
          <div class="mod-title"><b title="${escapeHtml(hit.title)}">${escapeHtml(hit.title)}</b><small>${escapeHtml(hit.author || hit.slug || 'Modrinth')}</small></div>
        </div>
        <p class="mod-desc" title="${escapeHtml(hit.description)}">${escapeHtml(hit.description || '暂无简介')}</p>
        <div class="mod-tags">${tags || '<span class="tag">🧩 模组</span>'}</div>
        <div class="mod-foot">
          <div class="mod-stats"><span>⬇️ ${compactNumber(hit.downloads)}</span><span>⭐ ${compactNumber(hit.follows)}</span></div>
          <button class="btn sm ${installed ? 'installed' : ''} ${busy ? 'loading' : ''}" data-install-project="${escapeHtml(hit.projectId)}" ${disabled}>${buttonLabel}</button>
        </div>
      </article>`;
  }

  function renderModsResults() {
    const root = $('#mod-results');
    if (!root) return;
    const meta = $('#mod-search-meta');
    const total = $('#mod-total');
    if (meta) {
      if (state.mods.loading && !state.mods.results.length) meta.textContent = '正在搜索 Modrinth…';
      else if (state.mods.error && !state.mods.results.length) meta.textContent = state.mods.error;
      else if (!state.mods.searched) meta.textContent = '选择目标环境后搜索在线模组';
      else meta.textContent = `找到 ${formatNumber(state.mods.total)} 个匹配模组${state.mods.query ? ` · “${state.mods.query}”` : ''}`;
    }
    if (total) total.textContent = state.mods.mc ? `${state.mods.mc} · ${loaderInfo(state.mods.loader).name}` : '';
    const more = $('#mod-more');
    if (!root) return;
    if (state.mods.loading && !state.mods.results.length) {
      root.innerHTML = '<div class="skeleton-row"></div><div class="skeleton-row"></div><div class="skeleton-row"></div><div class="skeleton-row"></div><div class="skeleton-row"></div><div class="skeleton-row"></div>';
      more?.classList.add('hidden');
      return;
    }
    if (state.mods.error && !state.mods.results.length) {
      root.innerHTML = `<div class="empty-state mod-empty mod-error"><span>📡</span><b>模组搜索失败</b><p>${escapeHtml(state.mods.error)}</p><button class="btn ghost sm" data-mod-retry>🔄 重试</button></div>`;
      more?.classList.add('hidden');
      return;
    }
    if (!state.mods.results.length) {
      root.innerHTML = '<div class="empty-state mod-empty"><span>🔍</span><b>没有找到匹配的模组</b><p>换个关键词，或确认目标环境已安装对应加载器</p></div>';
      more?.classList.add('hidden');
      return;
    }
    root.innerHTML = state.mods.results.map(modCardHtml).join('');
    $$('.mod-icon img', root).forEach(img => img.addEventListener('error', () => img.remove()));
    more?.classList.toggle('hidden', state.mods.results.length >= state.mods.total);
  }

  async function installMod(projectId) {
    if (!projectId || state.mods.busyProjects.has(projectId)) return;
    const mc = state.mods.mc;
    const loader = state.mods.loader;
    if (!mc) return;
    const hit = state.mods.results.find(item => item.projectId === projectId);
    state.mods.busyProjects.add(projectId);
    renderModsResults();
    try {
      const result = await rpc('mod_install', { project_id: projectId, mc_version: mc, loader });
      if (result && Array.isArray(result.mods)) {
        state.mods.installed = result.mods;
        state.mods.installedLoaded = true;
        state.mods.installedFor = modsKey();
      }
      const count = result && result.count ? result.count : 1;
      toast(`${hit ? `「${hit.title}」` : ''}已安装 ${count} 个模组文件`, 'success', '🧩 模组安装');
      renderModsResults();
      renderInstalledMods();
      renderStats();
      renderPromo();
      renderModsContext();
      updateSideLoader();
    } catch (err) {
      toastError(err);
    } finally {
      state.mods.busyProjects.delete(projectId);
      renderModsResults();
      scheduleHideTask();
    }
  }

  async function loadInstalledMods(force = false) {
    const mc = state.mods.mc;
    if (!mc) return;
    const key = modsKey();
    if (!force && state.mods.installedLoaded && state.mods.installedFor === key) return;
    if (state.mods.installedLoading && state.mods.installedFor === key) return;
    const seq = ++state.mods.installedSeq;
    state.mods.installedLoading = true;
    state.mods.installedFor = key;
    state.mods.installedLoaded = false;
    renderInstalledMods();
    renderModsContext();
    try {
      const data = await rpc('mods_list', { mc_version: mc, loader: state.mods.loader });
      if (seq !== state.mods.installedSeq || key !== modsKey()) return;
      state.mods.installed = data.mods || [];
      state.mods.installedLoaded = true;
      renderModsResults();
      renderInstalledMods();
      renderStats();
      renderPromo();
      renderModsContext();
      updateSideLoader();
    } catch (err) {
      if (seq !== state.mods.installedSeq) return;
      state.mods.installedLoaded = true;
      state.mods.installed = [];
      if (state.page === 'mods') toastError(err);
    } finally {
      if (seq === state.mods.installedSeq) {
        state.mods.installedLoading = false;
        renderInstalledMods();
        renderModsContext();
      }
    }
  }

  function renderInstalledMods() {
    const root = $('#installed-list');
    if (!root) return;
    const count = $('#installed-count');
    if (count) count.textContent = String(state.mods.installed.length);
    if (state.mods.installedLoading && !state.mods.installed.length) {
      root.innerHTML = '<div class="skeleton-row"></div><div class="skeleton-row"></div>';
      return;
    }
    if (!state.mods.installed.length) {
      root.innerHTML = '<div class="empty-state empty-state-compact"><span>🧩</span><b>还没有已安装的模组</b><p>从上面的在线目录挑一个，或把 .jar 放进模组目录。</p></div>';
      return;
    }
    const mc = state.mods.mc;
    const loader = state.mods.loader;
    root.innerHTML = state.mods.installed.map(row => {
      const tags = [];
      if (row.loaders && row.loaders.length) tags.push(`<span class="tag loader">${row.loaders.map(l => loaderInfo(l).emoji).join('')} ${escapeHtml(row.loaders.join(' / '))}</span>`);
      if (mc) tags.push(`<span class="tag">🧱 ${escapeHtml(mc)}</span>`);
      if (!row.compatible) tags.push('<span class="tag warn">⚠️ 目标不匹配</span>');
      if (!row.known) tags.push('<span class="tag">📂 本地文件</span>');
      return `
        <div class="mod-row ${row.enabled ? '' : 'is-disabled'}">
          <div class="mod-row-icon">🧩</div>
          <div class="mod-row-main">
            <b title="${escapeHtml(row.title)}">${escapeHtml(row.title)}</b>
            <small title="${escapeHtml(row.file)}">${escapeHtml(row.versionNumber || row.file)} · ${formatBytes(row.size)}${row.installedAt ? ` · ${formatDate(row.installedAt)}` : ''}</small>
          </div>
          <div class="mod-row-tags">${tags.join('')}</div>
          <label class="switch" title="${row.enabled ? '禁用模组' : '启用模组'}">
            <input type="checkbox" data-toggle-file="${escapeHtml(row.file)}" aria-label="${row.enabled ? '禁用' : '启用'} ${escapeHtml(row.title)}" ${row.enabled ? 'checked' : ''}>
            <i></i>
          </label>
          <button class="icon-btn" data-remove-file="${escapeHtml(row.file)}" title="删除模组" aria-label="删除 ${escapeHtml(row.title)}">🗑️</button>
        </div>`;
    }).join('');
  }

  async function toggleMod(filename, enabled) {
    try {
      const result = await rpc('mod_toggle', {
        filename,
        enabled,
        mc_version: state.mods.mc,
        loader: state.mods.loader,
      });
      if (result && Array.isArray(result.mods)) {
        state.mods.installed = result.mods;
        state.mods.installedLoaded = true;
        state.mods.installedFor = modsKey();
      } else {
        state.mods.installed = state.mods.installed.map(row => row.file === filename ? { ...row, enabled } : row);
      }
      renderInstalledMods();
      renderStats();
      renderModsContext();
      toast(enabled ? '模组已启用，下次启动生效' : '模组已禁用，下次启动生效', 'success', '🧩 模组状态');
    } catch (err) {
      toastError(err);
      loadInstalledMods(true);
    }
  }

  function removeMod(filename, title) {
    confirmModal({
      emoji: '🗑️',
      title: '删除这个模组？',
      message: `将从全局 mods 目录永久删除 ${title || filename}（${filename}）。\n删除后无法撤销，但可以重新在线安装。`,
      confirmText: '🗑️ 删除',
      danger: true,
      onConfirm: async () => {
        try {
          const result = await rpc('mod_remove', {
            filename,
            mc_version: state.mods.mc,
            loader: state.mods.loader,
          });
          if (result && Array.isArray(result.mods)) {
            state.mods.installed = result.mods;
            state.mods.installedLoaded = true;
            state.mods.installedFor = modsKey();
          } else {
            state.mods.installed = state.mods.installed.filter(row => row.file !== filename);
          }
          renderInstalledMods();
          renderModsResults();
          renderStats();
          renderPromo();
          renderModsContext();
          toast('模组文件已删除', 'success', '🧹 清理完成');
        } catch (err) {
          toastError(err);
        }
      },
    });
  }

  function openModsDir() {
    openPath('mods');
  }

  // ------------------------------------------------------------------ launch
  function setLaunchBusy(busy, disabled = false) {
    const btn = $('#btn-launch');
    if (!btn) return;
    btn.disabled = Boolean(busy || disabled || state.game.running);
    const text = btn.querySelector('.launch-text b');
    const small = btn.querySelector('.launch-text small');
    if (!text || !small) return;
    if (state.game.running) {
      text.textContent = '游戏运行中';
      small.textContent = 'GOOD LUCK, HAVE FUN';
    } else if (busy) {
      text.textContent = '准备中…';
      small.textContent = 'PLEASE WAIT';
    } else {
      text.textContent = '启动游戏';
      small.textContent = 'LAUNCH MINECRAFT';
    }
  }

  async function launchSelected() {
    const versionId = currentSelectedVersion();
    if (!versionId) {
      toast('请先在版本库安装一个版本', 'warning', '没有版本');
      return;
    }
    const input = $('#home-username');
    const username = (input ? input.value : state.config.username) || 'Steve';
    const memory = Number(state.config.memory_mb) || 2048;
    await launchVersion(versionId, username.trim(), memory);
  }

  async function launchVersion(versionId, username = '', memory = 0) {
    if (!versionId || state.game.running) return;
    state.pendingLaunch = versionId;
    const select = $('#home-version');
    if (select && Array.from(select.options).some(o => o.value === versionId)) select.value = versionId;
    state.config.selected_version = versionId;
    queueSave({ selected_version: versionId, ...(username ? { username } : {}), ...(memory ? { memory_mb: memory } : {}) });
    setLaunchBusy(true);
    try {
      const result = await rpc('launch', {
        version_id: versionId,
        username,
        memory_mb: memory,
      });
      state.pendingLaunch = null;
      markInstalled(versionId, false);
      setLaunchBusy(false);
      if (result && result.started) {
        state.game = { running: true, version: versionId };
        renderGameState();
        renderStats();
      }
    } catch (err) {
      setLaunchBusy(false);
      if (err && ['java_missing', 'java_too_old', 'java_invalid'].includes(err.code)) {
        showJavaModal(err.details || {}, versionId, err.message);
      } else if (err && err.code === 'cancelled') {
        toast('已取消本次操作', 'info', '取消');
        state.pendingLaunch = null;
      } else if (err && err.code === 'game_running') {
        toast('游戏已经在运行了', 'warning', '别急');
      } else {
        toastError(err);
      }
    } finally {
      scheduleHideTask();
    }
  }

  function showJavaModal(details, versionId, message) {
    const required = Number(details.required_major) || 21;
    const current = Number(details.current_major) || maxJava() || 0;
    const canDownload = details.auto_download_java !== false;
    const size = required >= 25 ? '约 59 MB' : '约 50 MB';
    const intro = message
      ? `${escapeHtml(message)}。`
      : `这个 Minecraft 版本需要 Java ${required}，当前检测到的最高版本是 <b>${current ? `Java ${current}` : '无'}</b>。`;
    const root = $('#modal-root');
    if (!root) return;
    rememberModalFocus();
    root.classList.remove('hidden');
    root.innerHTML = `
      <div class="modal" role="dialog" aria-modal="true" aria-label="还需要 Java ${required}">
        <button class="icon-btn m-close" data-close aria-label="关闭对话框">✖</button>
        <span class="m-emoji">☕</span>
        <h2>还需要 Java ${required}</h2>
        <p>${intro}
        ${canDownload ? `可以从 Adoptium 官方源下载 Temurin JRE ${required}（${size}）。` : '自动下载已在设置中关闭，请手动指定 Java。'}</p>
        <div class="m-actions">
          <button class="btn" id="java-download" ${canDownload ? '' : 'disabled'}>📥 下载 Java ${required}</button>
          <button class="btn ghost" id="java-manual">📂 手动选择</button>
        </div>
        <p class="m-note">💡 下载源：Adoptium / Eclipse Temurin JRE。点击下载后才会开始传输，文件会保存在启动器 data 目录。Minecraft 26.x 需要 Java 25，1.21.x 通常需要 Java 21。</p>
      </div>`;
    $('#java-download')?.addEventListener('click', async () => {
      closeModal();
      state.pendingLaunch = versionId || state.pendingLaunch;
      await installJavaFromUI(required);
    });
    $('#java-manual')?.addEventListener('click', async () => {
      closeModal();
      const path = await pickPath('file', '选择 java.exe');
      if (!path) return;
      await queueSave({ java_mode: 'manual', java_path: path }, true);
      await refreshJava(true);
      if (versionId) {
        toast('Java 路径已更新，重新尝试启动…', 'info', 'Java');
        setTimeout(() => launchVersion(versionId), 400);
      }
    });
    $$('[data-close]', root).forEach(btn => btn.addEventListener('click', closeModal));
    $('#java-download')?.focus();
    setModalOpen(true);
  }

  async function installJavaFromUI(major) {
    showTaskLocal('java', `准备 Java ${major}`, '☕', '正在从 Adoptium 查询下载信息…');
    try {
      const runtime = await rpc('java_install', { major });
      hideTask();
      await refreshJava(true);
      toast(`Java ${runtime.major} 已就绪`, 'success', 'Java 运行时');
    } catch (err) {
      hideTask();
      if (err && err.code === 'cancelled') toast('已取消 Java 下载', 'info', '取消');
      else toastError(err);
    }
  }

  function showTaskLocal(kind, title, emoji, phase) {
    state.task = {
      id: '', kind, version: '', title, emoji, phase,
      progress: 0, stats: '—',
    };
    showTask();
    setLaunchBusy(true);
  }

  function scheduleHideTask() {
    setTimeout(() => {
      if (state.task) hideTask();
    }, 700);
  }

  // ------------------------------------------------------------------ game state
  function renderGameState() {
    const running = Boolean(state.game.running);
    const version = state.game.version || state.config.selected_version || '';
    $('#btn-stop')?.classList.toggle('hidden', !running);
    $('#console-dot')?.classList.toggle('on', running);
    const consoleState = $('#console-state');
    if (consoleState) consoleState.textContent = running ? '游戏运行中' : '游戏未运行';
    const consoleVersion = $('#console-version');
    if (consoleVersion) consoleVersion.textContent = running ? `版本 ${version}` : '等待启动';
    $('#btn-console-stop')?.classList.toggle('hidden', !running);
    updateTitlebarStatus();
    setLaunchBusy(Boolean(state.task), false);
  }

  async function stopGame() {
    state.stopping = true;
    try {
      const result = await rpc('stop_game');
      if (result && result.stopped) toast('正在停止游戏…', 'info', '停止');
      else state.stopping = false;
    } catch (err) {
      state.stopping = false;
      toastError(err);
    }
  }

  // ------------------------------------------------------------------ console
  function appendLog(source, line, level = 'info', time = nowTime(), render = true) {
    const entry = { source, line, level, time };
    state.logs.push(entry);
    if (state.logs.length > 2600) state.logs.splice(0, 400);
    if (state.page !== 'console' && source !== 'init') {
      state.unread += 1;
      $('#console-badge')?.classList.remove('hidden');
    }
    if (render && state.page === 'console') appendConsoleDom(entry);
    if (render && state.page !== 'console' && ($('#console-output')?.children.length || 0) < 40) {
      appendConsoleDom(entry);
    }
  }

  function logClass(entry) {
    const line = entry.line || '';
    if (entry.level === 'error' || /(^|\s)(ERROR|FATAL)(\s|:)/i.test(line) || /Exception|Caused by:/i.test(line)) return 'log-error';
    if (entry.level === 'warning' || /\bWARN(ING)?\b/i.test(line)) return 'log-warn';
    if (line.startsWith('[NBSS]')) return 'log-nbss';
    if (entry.source === 'launcher') return 'log-launcher';
    if (/Done \(|OpenAL initialized|Environment:/.test(line)) return 'log-success';
    return 'log-game';
  }

  function appendConsoleDom(entry) {
    const out = $('#console-output');
    if (!out) return;
    const span = document.createElement('span');
    span.className = `log-line ${logClass(entry)}`;
    if (!/^\[\d{2}:\d{2}:\d{2}\]/.test(entry.line || '')) {
      const time = document.createElement('span');
      time.className = 'log-time';
      time.textContent = entry.time || nowTime();
      span.appendChild(time);
    }
    span.appendChild(document.createTextNode(entry.line || ''));
    out.appendChild(span);
    while (out.children.length > 1800) out.removeChild(out.firstChild);
    if ($('#console-autoscroll')?.checked) out.scrollTop = out.scrollHeight;
  }

  function renderConsole() {
    const out = $('#console-output');
    if (!out) return;
    out.innerHTML = '';
    if (!state.logs.length) {
      out.innerHTML = '<span class="log-line log-dim">启动器控制台已就绪，启动游戏后将在这里显示日志。</span>';
    } else {
      state.logs.slice(-500).forEach(entry => {
        const span = document.createElement('span');
        span.className = `log-line ${logClass(entry)}`;
        if (!/^\[\d{2}:\d{2}:\d{2}\]/.test(entry.line || '')) {
          const time = document.createElement('span');
          time.className = 'log-time';
          time.textContent = entry.time || '';
          span.appendChild(time);
        }
        span.appendChild(document.createTextNode(entry.line || ''));
        out.appendChild(span);
      });
    }
    scrollConsole();
  }

  function scrollConsole() {
    const out = $('#console-output');
    if (out && $('#console-autoscroll')?.checked) out.scrollTop = out.scrollHeight;
  }

  async function copyConsole() {
    const text = state.logs.map(entry => `[${entry.time}] ${entry.line}`).join('\n');
    try {
      await navigator.clipboard.writeText(text || '（空）');
      toast('日志已复制到剪贴板', 'success', '复制成功');
    } catch {
      const area = document.createElement('textarea');
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand('copy');
      area.remove();
      toast('日志已复制', 'success', '复制成功');
    }
  }

  // ------------------------------------------------------------------ settings
  function hydrateForms() {
    const cfg = state.config;
    const homeUser = $('#home-username');
    if (homeUser) homeUser.value = cfg.username || 'Steve';
    const setUser = $('#set-username');
    if (setUser) setUser.value = cfg.username || 'Steve';
    const gameDir = $('#set-gamedir');
    if (gameDir) gameDir.value = state.paths.gameDir || cfg.game_dir || '';
    const note = $('#gamedir-note');
    if (note) note.textContent = `当前游戏目录：${state.paths.gameDir || '—'}。路径只读，请使用“选择文件夹”更改。`;
    const javaPath = $('#set-javapath');
    if (javaPath) javaPath.value = cfg.java_path || '';
    $$('#java-mode button').forEach(btn => {
      const active = btn.dataset.mode === (cfg.java_mode || 'auto');
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    $('#java-manual-row')?.classList.toggle('hidden', (cfg.java_mode || 'auto') !== 'manual');
    const autoJava = $('#set-auto-java');
    if (autoJava) autoJava.checked = cfg.auto_download_java !== false;
    const memory = Number(cfg.memory_mb) || 2048;
    const slider = $('#mem-slider');
    if (slider) {
      slider.value = String(memory);
      slider.setAttribute('aria-valuetext', `${(memory / 1024).toFixed(1)} GB`);
    }
    const memValue = $('#mem-value');
    if (memValue) memValue.textContent = (memory / 1024).toFixed(1);
    const version = state.init?.appVersion || '0.1.1';
    const aboutVersion = $('#about-version');
    if (aboutVersion) aboutVersion.textContent = version;
    const appVersion = $('#app-version');
    if (appVersion) appVersion.textContent = version;
    const total = Number(state.sysinfo.memoryTotalMB) || 0;
    if (total && slider) {
      const max = Math.max(2048, Math.min(16384, total - 1024));
      slider.max = String(max);
      const memTotal = $('#mem-total');
      if (memTotal) memTotal.textContent = `本机 ${(total / 1024).toFixed(0)} GB`;
      const envMemory = $('#env-memory');
      if (envMemory) envMemory.textContent = `${(memory / 1024).toFixed(1)} / ${(total / 1024).toFixed(0)} GB`;
      const bar = $('#env-mem-bar');
      if (bar) bar.style.width = `${Math.min(100, (memory / total) * 100)}%`;
    }
  }

  function renderJavaList() {
    const root = $('#java-list');
    if (!root) return;
    if (!state.javaRuntimes.length) {
      root.innerHTML = '<div class="empty-state empty-state-tight"><span>☕</span><b>还没有检测到 Java</b><p>点击右上角刷新，或手动选择 java.exe</p></div>';
      return;
    }
    const selected = state.config.java_path || '';
    root.innerHTML = state.javaRuntimes.map(rt => `
      <div class="java-row ${selected && selected.toLowerCase() === String(rt.path).toLowerCase() ? 'active' : ''}" data-java="${escapeHtml(rt.path)}" role="button" tabindex="0" aria-pressed="${selected && selected.toLowerCase() === String(rt.path).toLowerCase() ? 'true' : 'false'}" aria-label="选择 Java ${rt.major}：${escapeHtml(rt.path)}">
        <span class="jr-ico">☕</span>
        <div class="jr-main"><b>Java ${rt.major}</b><small>${escapeHtml(rt.path)}</small></div>
        <span class="jr-ver">${escapeHtml(rt.source === 'downloaded' ? '已下载' : '本机')}</span>
        <span class="jr-check">✅</span>
      </div>
    `).join('');
    $$('.java-row', root).forEach(row => {
      row.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          row.click();
        }
      });
      row.addEventListener('click', async () => {
        const path = row.dataset.java;
        state.config.java_path = path;
        state.config.java_mode = 'manual';
        const input = $('#set-javapath');
        if (input) input.value = path;
        $('#java-manual-row')?.classList.remove('hidden');
        $$('#java-mode button').forEach(btn => {
        const active = btn.dataset.mode === 'manual';
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
        renderJavaList();
        await queueSave({ java_mode: 'manual', java_path: path }, true);
      });
    });
  }

  async function refreshJava(showToast = true) {
    try {
      const data = await rpc('java_detect', { refresh: true });
      state.javaRuntimes = data.runtimes || [];
      renderJavaList();
      renderEnv();
      if (showToast) toast('Java 检测已更新', 'success', 'Java');
      return true;
    } catch (err) {
      if (showToast) toastError(err);
      return false;
    }
  }

  function queueSave(patch, immediate = false) {
    Object.assign(state.pendingPatch, patch);
    setSaveState('saving');
    clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(flushSave, immediate ? 0 : 420);
  }

  async function flushSave() {
    if (state.saving) {
      state.saveTimer = setTimeout(flushSave, 220);
      return false;
    }
    const patch = state.pendingPatch;
    state.pendingPatch = {};
    if (!Object.keys(patch).length) {
      setSaveState('ok');
      return true;
    }
    const previousConfig = state.config;
    const previousPaths = state.paths;
    state.saving = true;
    try {
      const data = await rpc('settings_save', { patch });
      state.config = data.config || state.config;
      if (data.paths) state.paths = data.paths;
      if (data.installed) state.installed = data.installed;
      hydrateForms();
      renderProfile();
      renderStats();
      renderEnv();
      renderHomeVersionOptions();
      renderVersions();
      renderLoaderStrip();
      renderModsSelects();
      updateSideLoader();
      setSaveState('ok');
      return true;
    } catch (err) {
      // The backend rolled the config back; mirror that in the UI instead of
      // leaving the failed value visible.
      state.config = previousConfig;
      state.paths = previousPaths;
      hydrateForms();
      setSaveState('error');
      toastError(err);
      return false;
    } finally {
      state.saving = false;
      if (Object.keys(state.pendingPatch).length) {
        state.saveTimer = setTimeout(flushSave, 250);
      }
    }
  }

  async function saveSettingsNow(patch) {
    Object.assign(state.pendingPatch, patch);
    clearTimeout(state.saveTimer);
    setSaveState('saving');
    return flushSave();
  }

  function setSaveState(kind) {
    const el = $('#save-state');
    if (!el) return;
    el.classList.toggle('saving', kind === 'saving');
    if (kind === 'saving') el.textContent = '🔄 正在保存…';
    else if (kind === 'error') el.textContent = '⚠️ 保存失败';
    else el.textContent = '✅ 设置已同步';
  }

  // ------------------------------------------------------------------ task dock
  function showTask() {
    const dock = $('#task-dock');
    if (!dock) return;
    dock.classList.remove('hidden');
    setTaskCancelEnabled(true);
    updateTaskUI();
  }

  function updateTaskUI() {
    const task = state.task;
    if (!task) return;
    const title = $('#task-title');
    if (title) title.textContent = task.title || '任务进行中';
    const phase = $('#task-phase');
    if (phase) phase.textContent = task.phase || '准备中…';
    const emoji = $('#task-emoji');
    if (emoji) {
      emoji.dataset.emoji = task.emoji || '📥';
      emoji.textContent = task.emoji || '📥';
    }
    const bar = $('#task-bar');
    if (bar) bar.style.width = `${Math.max(2, Math.min(100, task.progress || 0))}%`;
    const progress = $('#task-progress');
    if (progress) {
      progress.setAttribute('aria-valuenow', String(Math.round(task.progress || 0)));
      progress.setAttribute('aria-valuetext', `${Math.round(task.progress || 0)}% ${task.phase || ''}`.trim());
    }
    const stats = $('#task-stats');
    if (stats) stats.textContent = task.stats || '—';
    const pct = $('#task-pct');
    if (pct) pct.textContent = `${Math.round(task.progress || 0)}%`;
  }

  function hideTask() {
    state.task = null;
    $('#task-dock')?.classList.add('hidden');
    setLaunchBusy(false);
  }

  function setTaskCancelEnabled(enabled) {
    const btn = $('#task-cancel');
    if (btn) {
      btn.disabled = !enabled;
      btn.style.opacity = enabled ? '1' : '.35';
    }
  }

  async function cancelTask() {
    if (!state.task) return;
    setTaskCancelEnabled(false);
    try {
      await rpc('cancel', { task_id: state.task.id || '' });
      toast('正在取消任务…', 'info', '取消');
    } catch (err) {
      toastError(err);
      setTaskCancelEnabled(true);
    }
  }

  function toastError(err) {
    const message = (err && err.message) || '操作失败';
    const code = err && err.code ? `（${err.code}）` : '';
    toast(`${message}${code}`, 'error', '出错了');
    if (err && err.details && err.details.stderr) {
      appendLog('launcher', err.details.stderr, 'error');
    }
  }

  // ------------------------------------------------------------------ toast
  function toast(message, level = 'info', title = '') {
    const stack = $('#toast-stack');
    if (!stack || !message) return;
    const icons = { success: '✅', error: '💥', warning: '⚠️', info: '💡' };
    const el = document.createElement('div');
    el.className = `toast ${level}`;
    el.setAttribute('role', level === 'error' ? 'alert' : 'status');
    el.setAttribute('aria-live', level === 'error' ? 'assertive' : 'polite');
    el.innerHTML = `
      <span class="toast-ico">${icons[level] || '💡'}</span>
      <div class="toast-copy"><b>${escapeHtml(title || '提示')}</b><p>${escapeHtml(message)}</p></div>`;
    stack.appendChild(el);
    setTimeout(() => {
      el.classList.add('out');
      setTimeout(() => el.remove(), 260);
    }, level === 'error' ? 5200 : 3600);
  }

  // ------------------------------------------------------------------ modal
  function setModalOpen(open) {
    const app = $('#app');
    if (!app) return;
    if (open) {
      app.setAttribute('inert', '');
      app.setAttribute('aria-hidden', 'true');
    } else {
      app.removeAttribute('inert');
      app.removeAttribute('aria-hidden');
    }
  }

  function closeModal() {
    const root = $('#modal-root');
    if (!root) return;
    const hadModal = !root.classList.contains('hidden');
    root.classList.add('hidden');
    root.innerHTML = '';
    setModalOpen(false);
    if (hadModal && state.lastModalFocus && document.contains(state.lastModalFocus)) {
      try {
        state.lastModalFocus.focus();
      } catch (_) {
        // Focus target may have been re-rendered while the modal was open.
      }
    }
    state.lastModalFocus = null;
  }

  function rememberModalFocus() {
    const active = document.activeElement;
    if (active && active !== document.body && active !== document.documentElement) {
      state.lastModalFocus = active;
    }
  }

  function trapModalFocus(event) {
    const root = $('#modal-root');
    if (!root || root.classList.contains('hidden')) return;
    const focusable = Array.from(root.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )).filter(el => el.offsetParent !== null);
    if (!focusable.length) {
      event.preventDefault();
      return;
    }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function confirmModal(options) {
    const root = $('#modal-root');
    if (!root) return;
    options = options || {};
    const danger = Boolean(options.danger);
    rememberModalFocus();
    root.classList.remove('hidden');
    root.innerHTML = '';
    const modal = document.createElement('div');
    modal.className = 'modal';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    if (options.title) modal.setAttribute('aria-label', String(options.title));

    const close = document.createElement('button');
    close.className = 'icon-btn m-close';
    close.dataset.close = '';
    close.textContent = '✖';
    close.setAttribute('aria-label', '关闭对话框');
    modal.appendChild(close);

    const emoji = document.createElement('span');
    emoji.className = 'm-emoji';
    emoji.textContent = options.emoji || '💡';
    modal.appendChild(emoji);

    const heading = document.createElement('h2');
    heading.textContent = String(options.title || '确认操作');
    modal.appendChild(heading);

    const message = document.createElement('p');
    message.textContent = String(options.message || '');
    modal.appendChild(message);

    const actions = document.createElement('div');
    actions.className = 'm-actions';
    const confirm = document.createElement('button');
    confirm.className = `btn ${danger ? 'danger' : ''}`.trim();
    confirm.id = 'modal-confirm';
    confirm.textContent = String(options.confirmText || '确认');
    const cancel = document.createElement('button');
    cancel.className = 'btn ghost';
    cancel.id = 'modal-cancel';
    cancel.textContent = '取消';
    actions.append(confirm, cancel);
    modal.appendChild(actions);

    if (options.note) {
      const note = document.createElement('p');
      note.className = 'm-note';
      note.textContent = String(options.note);
      modal.appendChild(note);
    }
    root.appendChild(modal);

    close.addEventListener('click', closeModal);
    cancel.addEventListener('click', closeModal);
    confirm.addEventListener('click', async () => {
      confirm.disabled = true;
      try {
        if (options.onConfirm) await options.onConfirm();
        closeModal();
      } catch (err) {
        confirm.disabled = false;
        toastError(err);
      }
    });
    root.addEventListener('click', event => {
      if (event.target === root) closeModal();
    }, { once: true });
    confirm.focus();
    setModalOpen(true);
  }

  // ------------------------------------------------------------------ demo preview
  const demoVersions = [
    { id: '26.3', type: 'release', releaseTime: '2026-12-01T12:00:00+00:00' },
    { id: '1.21.11', type: 'release', releaseTime: '2025-12-09T12:23:30+00:00' },
    { id: '1.21.10', type: 'release', releaseTime: '2025-10-21T12:00:00+00:00' },
    { id: '1.21.9', type: 'release', releaseTime: '2025-09-30T12:00:00+00:00' },
    { id: '1.21.8', type: 'release', releaseTime: '2025-07-17T12:00:00+00:00' },
    { id: '1.21.5', type: 'release', releaseTime: '2025-03-25T12:00:00+00:00' },
    { id: '1.21.4', type: 'release', releaseTime: '2024-12-03T10:12:57+00:00' },
    { id: '1.21.1', type: 'release', releaseTime: '2024-08-08T12:00:00+00:00' },
    { id: '1.20.6', type: 'release', releaseTime: '2024-04-29T12:40:45+00:00' },
    { id: '1.20.4', type: 'release', releaseTime: '2023-12-07T12:00:00+00:00' },
    { id: '1.20.1', type: 'release', releaseTime: '2023-06-12T12:00:00+00:00' },
    { id: '1.19.4', type: 'release', releaseTime: '2023-03-14T12:00:00+00:00' },
    { id: '1.18.2', type: 'release', releaseTime: '2022-02-28T12:00:00+00:00' },
    { id: '1.16.5', type: 'release', releaseTime: '2021-01-14T12:00:00+00:00' },
    { id: '1.12.2', type: 'release', releaseTime: '2017-09-18T12:00:00+00:00' },
    { id: '26.4-rc-1', type: 'snapshot', releaseTime: '2026-12-03T12:29:10+00:00' },
  ];
  const demoJava = [
    { path: 'C:\\Program Files\\Eclipse Adoptium\\jdk-21.0.5\\bin\\java.exe', version: '21.0.5', major: 21, arch: 'x64', vendor: 'Eclipse Adoptium', source: 'detected' },
    { path: 'D:\\Games\\NBSS67\\data\\java\\jre-25.0.1\\bin\\java.exe', version: '25.0.1', major: 25, arch: 'x64', vendor: 'Eclipse Adoptium', source: 'downloaded' },
  ];
  const demoInit = {
    appName: 'NBSS67 Launcher', appVersion: '0.1.1',
    config: {
      username: 'Steve',
      game_dir: 'C:\\Games\\NBSS67\\data\\minecraft',
      java_mode: 'auto',
      java_path: '',
      memory_mb: 4096,
      selected_version: 'fabric-loader-0.20.1-1.21.11',
      auto_download_java: true,
      show_snapshots: false,
      launch_count: 12,
      play_time_seconds: 8830,
      last_log: '',
      window: {},
    },
    paths: {
      dataDir: 'C:\\Games\\NBSS67\\data',
      runtimeDir: 'C:\\Games\\NBSS67\\data\\runtime\\a1b2c3',
      gameDir: 'C:\\Games\\NBSS67\\data\\minecraft',
      logsDir: 'C:\\Games\\NBSS67\\data\\logs',
      assetsDir: 'C:\\Games\\NBSS67\\data\\minecraft\\assets',
      librariesDir: 'C:\\Games\\NBSS67\\data\\minecraft\\libraries',
      versionsDir: 'C:\\Games\\NBSS67\\data\\minecraft\\versions',
      modsDir: 'C:\\Games\\NBSS67\\data\\minecraft\\mods',
      javaDir: 'C:\\Games\\NBSS67\\data\\java',
    },
    installed: [
      { id: 'fabric-loader-0.20.1-1.21.11', type: 'release', installedAt: '2025-12-20T10:00:00Z', loader: 'fabric', loaderVersion: '0.20.1', minecraft: '1.21.11', javaMajor: 21 },
      { id: 'neoforge-21.11.48', type: 'release', installedAt: '2025-12-18T09:30:00Z', loader: 'neoforge', loaderVersion: '21.11.48', minecraft: '1.21.11', javaMajor: 21 },
      { id: '1.21.11', type: 'release', installedAt: '2025-12-09T14:00:00Z', loader: '', loaderVersion: '', minecraft: '', javaMajor: 21 },
      { id: '1.20.6', type: 'release', installedAt: '2025-11-01T09:00:00Z', loader: '', loaderVersion: '', minecraft: '', javaMajor: 21 },
    ],
    java: { runtimes: demoJava },
    sysinfo: {
      ok: true, os: 'Windows 11 Pro 24H2 (build 26100)', arch: 'x64',
      cpu: 'AMD Ryzen 9 7950X 16-Core Processor', cores: 32,
      memoryTotalMB: 32768, memoryAvailMB: 16800,
      diskFreeBytes: 512000000000, diskTotalBytes: 1000000000000, source: 'native',
    },
    latest: { release: '26.3', snapshot: '26.4-rc-1' },
    manifestError: '',
    latestLog: '[12:00:01] [main/INFO]: Loading Minecraft 1.21.11 with Fabric Loader 0.20.1\n[12:00:02] [main/INFO]: Environment: authHost=https://authserver.mojang.com\n[12:00:03] [Render thread/INFO]: Backend library: LWJGL version 3.3.3\n[12:00:04] [Render thread/INFO]: OpenAL initialized on device OpenAL Soft\n[12:00:05] [Render thread/INFO]: Sound engine started\n[12:00:06] [Render thread/INFO]: Created: 1024x512x4 minecraft:textures/atlas/blocks.png\n[12:00:07] [Render thread/INFO]: Started 10 worker threads\n[12:00:08] [Render thread/INFO]: Done (7.245s)! For help, type "help"',
  };
  const demoManifest = {
    latest: { release: '26.3', snapshot: '26.4-rc-1' },
    versions: demoVersions.map(v => ({ ...v, installed: demoInit.installed.some(i => i.id === v.id) })),
    source: 'cache', warning: null,
  };
  const demoDetails = {
    '26.3': { id: '26.3', type: 'release', releaseTime: '2026-12-01T12:00:00+00:00', javaMajor: 25, assetIndex: '34', assetSize: 487896637, clientSize: 41483720, libraries: 114, natives: 12, totalDownload: 602000000, installed: false },
    '1.21.11': { id: '1.21.11', type: 'release', releaseTime: '2025-12-09T12:23:30+00:00', javaMajor: 21, assetIndex: '29', assetSize: 455745317, clientSize: 31152600, libraries: 112, natives: 10, totalDownload: 521000000, installed: true },
    '1.21.10': { id: '1.21.10', type: 'release', releaseTime: '2025-10-21T12:00:00+00:00', javaMajor: 21, assetIndex: '28', assetSize: 451000000, clientSize: 31000000, libraries: 110, natives: 10, totalDownload: 517000000, installed: false },
    '1.21.4': { id: '1.21.4', type: 'release', releaseTime: '2024-12-03T10:12:57+00:00', javaMajor: 21, assetIndex: '27', assetSize: 425714771, clientSize: 28335587, libraries: 108, natives: 10, totalDownload: 490000000, installed: false },
    '1.20.6': { id: '1.20.6', type: 'release', releaseTime: '2024-04-29T12:40:45+00:00', javaMajor: 21, assetIndex: '26', assetSize: 661528154, clientSize: 26565641, libraries: 104, natives: 10, totalDownload: 716000000, installed: true },
    '1.20.1': { id: '1.20.1', type: 'release', releaseTime: '2023-06-12T12:00:00+00:00', javaMajor: 17, assetIndex: '5', assetSize: 400000000, clientSize: 25000000, libraries: 100, natives: 10, totalDownload: 455000000, installed: false },
    '26.4-rc-1': { id: '26.4-rc-1', type: 'snapshot', releaseTime: '2026-12-03T12:29:10+00:00', javaMajor: 25, assetIndex: '35', assetSize: 490000000, clientSize: 41000000, libraries: 114, natives: 12, totalDownload: 606000000, installed: false },
    'fabric-loader-0.20.1-1.21.11': { id: 'fabric-loader-0.20.1-1.21.11', type: 'release', releaseTime: '2025-12-20T10:00:00Z', javaMajor: 21, loader: 'fabric', loaderVersion: '0.20.1', minecraft: '1.21.11', installed: true, totalDownload: 0 },
    'neoforge-21.11.48': { id: 'neoforge-21.11.48', type: 'release', releaseTime: '2025-12-18T09:30:00Z', javaMajor: 21, loader: 'neoforge', loaderVersion: '21.11.48', minecraft: '1.21.11', installed: true, totalDownload: 0 },
  };

  const demoLoaderVersions = {
    fabric: [
      { version: '0.20.1', stable: true, recommended: true },
      { version: '0.19.3', stable: true, recommended: false },
      { version: '0.18.4', stable: true, recommended: false },
      { version: '0.17.2', stable: true, recommended: false },
    ],
    forge: [
      { version: '61.2.5', stable: true, recommended: true },
      { version: '61.1.0', stable: true, recommended: false },
      { version: '61.0.8', stable: true, recommended: false },
    ],
    neoforge: [
      { version: '21.11.48', stable: true, recommended: true },
      { version: '21.11.37', stable: true, recommended: false },
      { version: '21.11.20', stable: true, recommended: false },
    ],
  };

  const demoHits = [
    {
      projectId: 'AANobbMI', slug: 'sodium', title: 'Sodium', author: 'CaffeineMC',
      description: '现代化的渲染优化模组，大幅提升帧率，减少卡顿与画面撕裂。',
      downloads: 44823100, follows: 9821, iconUrl: 'https://cdn.modrinth.com/data/AANobbMI/icon.png',
      categories: ['optimization', 'fabric', 'neoforge'], versions: ['1.21.11', '1.21.10', '1.21.9'],
      latestVersion: 'mc1.21.11-0.8.15', license: 'LGPL-3.0', clientSide: 'required',
    },
    {
      projectId: 'gvQqBUqZ', slug: 'lithium', title: 'Lithium', author: 'CaffeineMC',
      description: '通用游戏逻辑优化，改善实体、方块与区块更新性能。',
      downloads: 21654300, follows: 5432, iconUrl: 'https://cdn.modrinth.com/data/gvQqBUqZ/icon.png',
      categories: ['optimization', 'fabric'], versions: ['1.21.11', '1.21.10', '1.21.9'],
      latestVersion: 'mc1.21.11-0.15.3', license: 'LGPL-3.0', clientSide: 'required',
    },
    {
      projectId: 'YL57xq9U', slug: 'iris', title: 'Iris Shaders', author: 'IrisShaders',
      description: '基于 Sodium 的光影加载器，兼容热门光影包，兼顾画质与性能。',
      downloads: 18765400, follows: 7610, iconUrl: 'https://cdn.modrinth.com/data/YL57xq9U/icon.png',
      categories: ['graphics', 'fabric', 'neoforge'], versions: ['1.21.11', '1.21.10', '1.21.9'],
      latestVersion: 'mc1.21.11-1.9.6', license: 'LGPL-3.0', clientSide: 'required',
    },
    {
      projectId: 'u6dRKJwZ', slug: 'jei', title: 'Just Enough Items', author: 'mezz',
      description: '查看物品配方与用途，模组生存与整合包必备的百科工具。',
      downloads: 39128400, follows: 8890, iconUrl: 'https://cdn.modrinth.com/data/u6dRKJwZ/icon.png',
      categories: ['utility', 'fabric', 'forge', 'neoforge'], versions: ['1.21.11', '1.21.10', '1.21.9'],
      latestVersion: '1.21.11', license: 'MIT', clientSide: 'required',
    },
    {
      projectId: 'LNytGWDc', slug: 'create', title: 'Create', author: 'simibubi',
      description: '机械动力：用齿轮、传送带与蒸汽建造自动化工厂，重新定义工程玩法。',
      downloads: 15892300, follows: 12430, iconUrl: 'https://cdn.modrinth.com/data/LNytGWDc/icon.png',
      categories: ['technology', 'fabric', 'forge', 'neoforge'], versions: ['1.21.11', '1.21.10', '1.21.9'],
      latestVersion: 'mc1.21.11-6.0.4', license: 'MIT', clientSide: 'required',
    },
    {
      projectId: '1bokaNcj', slug: 'xaeros-minimap', title: "Xaero's Minimap", author: 'Xaero96',
      description: '轻量小地图，标记坐标、路径点与生物群系，探险不再迷路。',
      downloads: 12458700, follows: 4320, iconUrl: 'https://cdn.modrinth.com/data/1bokaNcj/icon.png',
      categories: ['adventure', 'fabric', 'forge', 'neoforge'], versions: ['1.21.11', '1.21.10', '1.21.9'],
      latestVersion: 'mc1.21.11-25.3.0', license: 'Custom', clientSide: 'required',
    },
    {
      projectId: 'P7dR8mSH', slug: 'fabric-api', title: 'Fabric API', author: 'FabricMC',
      description: 'Fabric 模组运行所需的基础 API，安装大多数 Fabric 模组时都需要它。',
      downloads: 87234100, follows: 15320, iconUrl: 'https://cdn.modrinth.com/data/P7dR8mSH/icon.png',
      categories: ['library', 'fabric'], versions: ['1.21.11', '1.21.10', '1.21.9'],
      latestVersion: '0.135.0+1.21.11', license: 'Apache-2.0', clientSide: 'required',
    },
  ];

  const demoInstalledMods = [
    {
      file: 'sodium-fabric-0.8.15-beta.2+mc1.21.11.jar', projectId: 'AANobbMI',
      title: 'Sodium', versionNumber: '0.8.15-beta.2', versionId: 'demo-sodium',
      gameVersions: ['1.21.11'], loaders: ['fabric'], enabled: true, compatible: true,
      size: 1915380, installedAt: '2025-12-20T10:10:00Z', known: true,
    },
    {
      file: 'lithium-fabric-0.15.3+mc1.21.11.jar.disabled', projectId: 'gvQqBUqZ',
      title: 'Lithium', versionNumber: '0.15.3', versionId: 'demo-lithium',
      gameVersions: ['1.21.11'], loaders: ['fabric'], enabled: false, compatible: true,
      size: 678320, installedAt: '2025-12-19T18:40:00Z', known: true,
    },
  ];

  function demoModsFor(mc, loader) {
    return demoInstalledMods.map(row => {
      const gameVersions = row.gameVersions || [];
      const loaders = row.loaders || [];
      const compatible = (!mc || !gameVersions.length || gameVersions.includes(mc))
        && (!loader || !loaders.length || loaders.includes(loader));
      return { ...row, compatible, enabled: !row.file.endsWith('.disabled') };
    });
  }

  function demoInstalledList() {
    return JSON.parse(JSON.stringify(demoInit.installed));
  }

  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

  async function mockTask(kind, params, work) {
    const taskId = `demo-${kind}-${Date.now()}`;
    handleTaskEvent({
      kind,
      status: 'started',
      task_id: taskId,
      version: params.mc_version || params.version_id || '',
      loader: params.loader || '',
    });
    const phases = kind === 'mod'
      ? [['mod', '正在解析依赖并下载模组文件…', 1, 3], ['mod', '正在校验 SHA-1…', 2, 3]]
      : kind === 'loader'
        ? [['loader', '正在下载加载器文件…', 2, 12], ['natives', '正在整理库文件…', 9, 12]]
        : [['download', '正在下载游戏文件…', 4, 8], ['natives', '正在解压原生库…', 7, 8]];
    for (const [phase, message, done, total] of phases) {
      await delay(420);
      handleProgress({ phase, message, done, total, task_id: taskId });
    }
    await delay(380);
    const result = await work();
    handleProgress({ phase: 'done', message: '任务完成', done: 1, total: 1, task_id: taskId });
    handleTaskEvent({ kind, status: 'done', task_id: taskId, version: params.mc_version || params.version_id || '', loader: params.loader || '' });
    return result;
  }

  async function mockRpc(method, params) {
    const wrap = value => delay(120).then(() => JSON.parse(JSON.stringify(value)));
    switch (method) {
      case 'init':
        return wrap(demoInit);
      case 'manifest':
        return delay(280).then(() => JSON.parse(JSON.stringify(demoManifest)));
      case 'version_detail':
        return wrap(demoDetails[params.version_id] || {
          ...demoDetails['1.21.11'],
          id: params.version_id,
          installed: demoInit.installed.some(item => item.id === params.version_id),
        });
      case 'settings_save': {
        Object.assign(demoInit.config, params.patch || {});
        return wrap({ config: demoInit.config, paths: demoInit.paths, installed: demoInstalledList() });
      }
      case 'java_detect':
        return wrap({ runtimes: demoJava });
      case 'java_install':
        return delay(900).then(() => demoJava[0]);
      case 'install':
        return mockTask('install', params, async () => {
          if (!demoInit.installed.some(item => item.id === params.version_id)) {
            demoInit.installed.unshift({ id: params.version_id, type: 'release', installedAt: new Date().toISOString(), loader: '', loaderVersion: '', minecraft: '', javaMajor: 21 });
          }
          return { id: params.version_id, installed: demoInstalledList() };
        });
      case 'loader_versions': {
        const rows = demoLoaderVersions[params.loader] || demoLoaderVersions.fabric;
        return delay(260).then(() => JSON.parse(JSON.stringify({
          loader: params.loader,
          loaderLabel: loaderInfo(params.loader).name,
          minecraft: params.mc_version,
          versions: rows,
          recommended: rows[0].version,
          source: 'network',
          fetchedAt: new Date().toISOString(),
        })));
      }
      case 'loader_install':
        return mockTask('loader', params, async () => {
          const loader = params.loader || 'fabric';
          const version = params.loader_version || (demoLoaderVersions[loader] || demoLoaderVersions.fabric)[0].version;
          const mc = params.mc_version || '1.21.11';
          const id = loader === 'fabric'
            ? `fabric-loader-${version}-${mc}`
            : loader === 'forge'
              ? `${mc}-forge-${version}`
              : `neoforge-${version}`;
          const existing = demoInit.installed.findIndex(item => item.id === id);
          const entry = { id, type: 'release', installedAt: new Date().toISOString(), loader, loaderVersion: version, minecraft: mc, javaMajor: 21 };
          if (existing >= 0) demoInit.installed[existing] = entry;
          else demoInit.installed.unshift(entry);
          demoInit.config.selected_version = id;
          return { version: id, loader, loaderVersion: version, minecraft: mc, installed: demoInstalledList(), installedAt: entry.installedAt };
        });
      case 'mods_search': {
        const query = String(params.query || '').toLowerCase();
        const loader = params.loader || '';
        const mc = params.mc_version || '';
        let hits = demoHits.filter(hit => (!loader || hit.categories.includes(loader)) && (!mc || hit.versions.includes(mc) || mc === '1.21.11'));
        if (query) {
          hits = hits.filter(hit => `${hit.title} ${hit.description} ${hit.slug}`.toLowerCase().includes(query));
        }
        const offset = Number(params.offset) || 0;
        const limit = Number(params.limit) || 12;
        return delay(360).then(() => JSON.parse(JSON.stringify({
          hits: hits.slice(offset, offset + limit),
          total: hits.length,
          offset,
          limit,
          query: params.query || '',
          minecraft: mc,
          loader,
        })));
      }
      case 'mods_list': {
        const rows = demoModsFor(params.mc_version || '', params.loader || '');
        return wrap({
          mods: rows,
          count: rows.length,
          enabled: rows.filter(row => row.enabled).length,
          modsDir: demoInit.paths.modsDir,
          minecraft: params.mc_version || '',
          loader: params.loader || '',
        });
      }
      case 'mod_install':
        return mockTask('mod', params, async () => {
          const hit = demoHits.find(item => item.projectId === params.project_id) || demoHits[0];
          const filename = `${hit.slug}-${hit.latestVersion || '1.0.0'}.jar`;
          if (!demoInstalledMods.some(row => row.projectId === hit.projectId)) {
            demoInstalledMods.unshift({
              file: filename,
              projectId: hit.projectId,
              title: hit.title,
              versionNumber: hit.latestVersion || '1.0.0',
              versionId: `demo-${hit.projectId}`,
              gameVersions: [params.mc_version || '1.21.11'],
              loaders: [params.loader || 'fabric'],
              enabled: true,
              compatible: true,
              size: 1260000,
              installedAt: new Date().toISOString(),
              known: true,
            });
          }
          const rows = demoModsFor(params.mc_version || '', params.loader || '');
          return { installed: [{ file: filename, projectId: hit.projectId, title: hit.title, versionNumber: hit.latestVersion || '', dependencies: 0 }], count: 1, warnings: [], modsDir: demoInit.paths.modsDir, mods: rows };
        });
      case 'mod_toggle': {
        const row = demoInstalledMods.find(item => item.file === params.filename || item.file.replace(/\.disabled$/, '') === String(params.filename || '').replace(/\.disabled$/, ''));
        if (row) {
          if (params.enabled) row.file = row.file.replace(/\.disabled$/, '');
          else if (!row.file.endsWith('.disabled')) row.file += '.disabled';
        }
        const rows = demoModsFor(params.mc_version || '', params.loader || '');
        return wrap({ mods: rows, count: rows.length, enabled: rows.filter(item => item.enabled).length });
      }
      case 'mod_remove': {
        const index = demoInstalledMods.findIndex(item => item.file === params.filename);
        if (index >= 0) demoInstalledMods.splice(index, 1);
        const rows = demoModsFor(params.mc_version || '', params.loader || '');
        return wrap({ mods: rows, count: rows.length, enabled: rows.filter(item => item.enabled).length });
      }
      case 'launch':
        return mockTask('launch', params, async () => {
          if (!demoInit.installed.some(item => item.id === params.version_id)) {
            demoInit.installed.unshift({ id: params.version_id, type: 'release', installedAt: new Date().toISOString(), loader: '', loaderVersion: '', minecraft: '', javaMajor: 21 });
          }
          return { started: true, version: params.version_id, pid: 4242 };
        });
      case 'stop_game':
        handleStateEvent({ game: 'stopped', version: demoInit.config.selected_version, code: 0 });
        return wrap({ stopped: true });
      case 'open_path':
        toast(`已打开：${params.kind || params.path || '目录'}`, 'info', '本地目录');
        return wrap({ opened: params.path || params.kind || '' });
      case 'cancel':
        return wrap({ cancelled: true });
      default:
        return wrap({});
    }
  }

  // ------------------------------------------------------------------ render all
  function renderAll() {
    hydrateForms();
    renderProfile();
    renderStats();
    renderEnv();
    renderJavaList();
    renderHomeVersionOptions();
    renderRecent();
    renderLoaderStrip();
    renderVersions();
    renderGameState();
    renderConsole();
    renderModsSelects();
    renderLoaderCard();
    renderModsResults();
    renderInstalledMods();
    renderPromo();
    updateHomeMeta();
    updateSideLoader();
  }

  async function openPath(kind, path = '') {
    try {
      await rpc('open_path', { kind, path });
    } catch (err) {
      toastError(err);
    }
  }

  function changeModsTarget({ mc, loader }) {
    if (mc !== undefined) state.mods.mc = mc;
    if (loader !== undefined) state.mods.loader = loader;
    state.mods.loaderVersions = [];
    state.mods.loaderVersionsFor = '';
    state.mods.loaderSource = '';
    state.mods.loaderError = '';
    state.mods.loaderLoading = false;
    state.mods.selectedVersion = '';
    state.mods.results = [];
    state.mods.total = 0;
    state.mods.offset = 0;
    state.mods.searched = false;
    state.mods.loading = false;
    state.mods.error = '';
    state.mods.searchSeq += 1;
    clearTimeout(state.mods.searchTimer);
    state.mods.installed = [];
    state.mods.installedLoaded = false;
    state.mods.installedFor = '';
    state.mods.installedLoading = false;
    state.mods.installedSeq += 1;
    renderModsSelects();
    renderModsContext();
    renderLoaderCard();
    renderModsResults();
    renderInstalledMods();
    updateSideLoader();
    ensureLoaderVersions(false);
    loadInstalledMods(false);
    if (state.page === 'mods' && state.mods.mc) searchMods(true);
  }

  // ------------------------------------------------------------------ wiring
  function wire() {
    $$('.nav-item').forEach(btn => btn.addEventListener('click', () => switchPage(btn.dataset.page)));
    $('#side-loader')?.addEventListener('click', () => switchPage('mods'));
    $('#btn-all-versions')?.addEventListener('click', () => switchPage('versions'));
    $('#btn-home-refresh')?.addEventListener('click', () => loadManifest(true));
    $('#btn-manifest-refresh')?.addEventListener('click', () => loadManifest(true));
    $('#btn-launch')?.addEventListener('click', launchSelected);
    $('#btn-stop')?.addEventListener('click', stopGame);
    $('#btn-console-stop')?.addEventListener('click', stopGame);
    $('#btn-open-logs')?.addEventListener('click', () => openPath('logs'));
    $('#btn-open-game')?.addEventListener('click', () => openPath('game'));
    $('#btn-open-data')?.addEventListener('click', () => openPath('data'));
    $('#btn-open-mods')?.addEventListener('click', openModsDir);
    $('#btn-open-mods-2')?.addEventListener('click', openModsDir);
    $('#btn-open-mods-settings')?.addEventListener('click', openModsDir);
    $('#btn-console-open')?.addEventListener('click', () => openPath('lastlog'));
    $('#btn-console-clear')?.addEventListener('click', () => {
      state.logs = [];
      renderConsole();
      toast('控制台已清空', 'info', '清空');
    });
    $('#btn-console-copy')?.addEventListener('click', copyConsole);
    $('#task-cancel')?.addEventListener('click', cancelTask);
    $('#console-autoscroll')?.addEventListener('change', scrollConsole);
    $('#btn-home-mods')?.addEventListener('click', () => switchPage('mods'));

    $('#home-version')?.addEventListener('change', () => {
      const id = currentSelectedVersion();
      state.config.selected_version = id;
      queueSave({ selected_version: id });
      updateHomeMeta();
      updateSideLoader();
      loadDetail(id);
    });

    const usernameInputs = ['#home-username', '#set-username'];
    usernameInputs.forEach(selector => {
      const input = $(selector);
      input?.addEventListener('input', () => {
        const value = input.value.replace(/[^A-Za-z0-9_]/g, '').slice(0, 16);
        if (input.value !== value) input.value = value;
        state.config.username = value || 'Steve';
        usernameInputs.forEach(other => {
          const el = $(other);
          if (el && el !== input) el.value = state.config.username;
        });
        renderProfile();
        queueSave({ username: state.config.username });
      });
    });

    $('#btn-gamedir-pick')?.addEventListener('click', async () => {
      const path = await pickPath('folder', '选择 Minecraft 游戏目录');
      if (!path) return;
      const ok = await saveSettingsNow({ game_dir: path });
      if (ok) toast('游戏目录已更新', 'success', '设置');
    });
    $('#btn-gamedir-reset')?.addEventListener('click', async () => {
      const dataDir = state.paths.dataDir || '';
      if (!dataDir) return;
      const defaultPath = `${dataDir.replace(/[\\/]+$/, '')}\\minecraft`;
      const ok = await saveSettingsNow({ game_dir: defaultPath });
      if (ok) toast('已恢复默认游戏目录', 'success', '设置');
    });

    $$('#java-mode button').forEach(btn => btn.addEventListener('click', () => {
      const mode = btn.dataset.mode;
      state.config.java_mode = mode;
      $$('#java-mode button').forEach(item => {
        item.classList.toggle('active', item === btn);
        item.setAttribute('aria-pressed', item === btn ? 'true' : 'false');
      });
      $('#java-manual-row')?.classList.toggle('hidden', mode !== 'manual');
      queueSave({ java_mode: mode }, true);
    }));
    $('#set-javapath')?.addEventListener('change', event => queueSave({ java_path: event.target.value, java_mode: 'manual' }, true));
    $('#btn-java-pick')?.addEventListener('click', async () => {
      const path = await pickPath('file', '选择 java.exe');
      if (!path) return;
      const input = $('#set-javapath');
      if (input) input.value = path;
      state.config.java_path = path;
      state.config.java_mode = 'manual';
      $$('#java-mode button').forEach(btn => {
        const active = btn.dataset.mode === 'manual';
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
      $('#java-manual-row')?.classList.remove('hidden');
      await queueSave({ java_path: path, java_mode: 'manual' }, true);
      await refreshJava(true);
    });
    $('#btn-java-refresh')?.addEventListener('click', () => refreshJava(true));
    $('#set-auto-java')?.addEventListener('change', event => queueSave({ auto_download_java: event.target.checked }, true));

    $('#mem-slider')?.addEventListener('input', event => {
      const value = Number(event.target.value);
      state.config.memory_mb = value;
      event.target.setAttribute('aria-valuetext', `${(value / 1024).toFixed(1)} GB`);
      const memValue = $('#mem-value');
      if (memValue) memValue.textContent = (value / 1024).toFixed(1);
      renderEnv();
    });
    $('#mem-slider')?.addEventListener('change', event => queueSave({ memory_mb: Number(event.target.value) }, true));

    $('#version-search')?.addEventListener('input', event => {
      state.query = event.target.value;
      state.versionLimit = 60;
      renderVersions();
    });
    $$('#version-filters .chip').forEach(chip => chip.addEventListener('click', () => {
      state.filter = chip.dataset.filter;
      state.versionLimit = 60;
      $$('#version-filters .chip').forEach(item => {
        const active = item === chip;
        item.classList.toggle('active', active);
        item.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
      renderVersions();
    }));
    $('#version-more')?.addEventListener('click', () => {
      state.versionLimit += 60;
      renderVersions();
    });
    $('#version-list')?.addEventListener('click', event => {
      const action = event.target.closest('[data-act]');
      const row = event.target.closest('.version-row');
      if (!row) return;
      const id = row.dataset.version;
      if (action) {
        event.stopPropagation();
        if (action.dataset.act === 'install') installVersion(id);
        else if (action.dataset.act === 'launch') launchVersion(id);
        return;
      }
      loadDetail(id);
    });
    $('#version-list')?.addEventListener('keydown', event => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      const main = event.target.closest('.version-main');
      if (!main) return;
      event.preventDefault();
      loadDetail(main.dataset.detail);
    });

    $('#mods-mc')?.addEventListener('change', event => {
      changeModsTarget({ mc: event.target.value, loader: state.mods.loader });
    });
    $$('#mods-loader button').forEach(btn => btn.addEventListener('click', () => {
      if (btn.dataset.loader === state.mods.loader) return;
      changeModsTarget({ mc: state.mods.mc, loader: btn.dataset.loader });
    }));
    $('#btn-loader-versions')?.addEventListener('click', () => ensureLoaderVersions(true));
    $('#btn-loader-install')?.addEventListener('click', installLoader);
    $('#loader-version')?.addEventListener('change', event => {
      state.mods.selectedVersion = event.target.value;
      renderLoaderCard();
    });
    $('#btn-mod-search')?.addEventListener('click', () => searchMods(true));
    $('#mod-search')?.addEventListener('input', event => {
      state.mods.query = event.target.value;
      clearTimeout(state.mods.searchTimer);
      state.mods.searchTimer = setTimeout(() => searchMods(true), 650);
    });
    $('#mod-search')?.addEventListener('keydown', event => {
      if (event.key === 'Enter') {
        clearTimeout(state.mods.searchTimer);
        searchMods(true);
      }
    });
    $('#mod-sort')?.addEventListener('change', event => {
      state.mods.sort = event.target.value;
      searchMods(true);
    });
    $('#mod-more')?.addEventListener('click', () => searchMods(false));
    $('#mod-results')?.addEventListener('click', event => {
      if (event.target.closest('[data-mod-retry]')) {
        searchMods(true);
        return;
      }
      const button = event.target.closest('[data-install-project]');
      if (button && !button.disabled) installMod(button.dataset.installProject);
    });
    $('#btn-refresh-mods')?.addEventListener('click', async () => {
      await loadInstalledMods(true);
      const count = state.mods.installed.length;
      toast(`已刷新，共 ${count} 个模组文件`, 'success', '🧩 模组列表');
    });
    $('#installed-list')?.addEventListener('change', event => {
      const input = event.target.closest('[data-toggle-file]');
      if (!input) return;
      toggleMod(input.dataset.toggleFile, input.checked);
    });
    $('#installed-list')?.addEventListener('click', event => {
      const button = event.target.closest('[data-remove-file]');
      if (!button) return;
      const file = button.dataset.removeFile;
      const row = state.mods.installed.find(item => item.file === file);
      removeMod(file, row ? row.title : file);
    });

    $$('[data-win]').forEach(btn => btn.addEventListener('click', event => {
      event.stopPropagation();
      sendRaw({ type: 'window', action: btn.dataset.win });
    }));
    const titlebar = $('#titlebar');
    titlebar?.addEventListener('pointerdown', event => {
      if (event.button !== 0 || event.target.closest('button')) return;
      sendRaw({ type: 'window', action: 'drag' });
    });
    titlebar?.addEventListener('dblclick', event => {
      if (event.target.closest('button')) return;
      sendRaw({ type: 'window', action: 'maximize' });
    });
    $$('.resize-handle').forEach(handle => handle.addEventListener('pointerdown', event => {
      event.preventDefault();
      sendRaw({ type: 'window', action: 'resize', dir: handle.dataset.resize });
    }));

    $('#boot-retry')?.addEventListener('click', () => {
      $('#boot-retry')?.classList.add('hidden');
      if (window.ipc) sendRaw({ type: 'restart_core' });
      setBoot('正在重新连接运行时…', 12);
      setTimeout(() => initialize(), 900);
    });

    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        const root = $('#modal-root');
        if (root && !root.classList.contains('hidden')) {
          event.preventDefault();
          closeModal();
        }
      } else if (event.key === 'Tab') {
        trapModalFocus(event);
      }
    });

    window.addEventListener('error', event => {
      appendLog('launcher', `UI 错误：${event.message}`, 'error');
    });
  }

  async function installVersion(versionId) {
    if (!versionId) return;
    try {
      const result = await rpc('install', { version_id: versionId });
      if (result && Array.isArray(result.installed)) state.installed = result.installed;
      else markInstalled(versionId, false);
      const detail = state.details.get(versionId);
      if (detail) detail.installed = true;
      state.details.delete(versionId);
      renderStats();
      renderHomeVersionOptions();
      renderRecent();
      renderVersions();
      renderPromo();
      await loadDetail(versionId);
    } catch (err) {
      toastError(err);
    } finally {
      scheduleHideTask();
    }
  }

  // ------------------------------------------------------------------ startup
  function start() {
    startEmojiObserver();
    wire();
    initialize();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
